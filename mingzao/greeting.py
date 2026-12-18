"""定时主动问候：早/中/晚三段随机窗口 + 白名单 + 每会话每段每天一次。

从 easygreeting 提炼随机窗口与白名单，从 maopao 提炼分时段语义与
「每群每段每天只发一次、每日零点重置」的去重思路，均独立实现。
"""
from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

DEFAULT_RULES = [
    {"name": "早安", "slot": "morning", "base": "08:00", "before": 30, "after": 30,
     "prompt": "发一条温暖的早安问候，不超过40字，只输出正文。", "fallback": "", "enabled": True},
    {"name": "午安", "slot": "noon", "base": "12:30", "before": 20, "after": 20,
     "prompt": "发一条轻松的午间问候，提醒吃午饭和休息，不超过40字，只输出正文。",
     "fallback": "", "enabled": True},
    {"name": "晚安", "slot": "evening", "base": "23:00", "before": 30, "after": 30,
     "prompt": "发一条温柔的晚安问候，不超过40字，只输出正文。", "fallback": "", "enabled": True},
]

MAX_ATTEMPTS = 3
RETRY_DELAY_SEC = 120.0


def resolve_tz(name: str):
    """把 Asia/Shanghai / UTC+8 / GMT+08:00 字符串变成 tzinfo，失败回退本地时区。"""
    name = (name or "").strip()
    if not name or name.lower() == "auto":
        return None
    upper = name.upper()
    offset = re.fullmatch(r"(?:UTC|GMT)?([+-])(\d{1,2})(?::?(\d{2}))?", upper)
    if offset:
        sign = 1 if offset.group(1) == "+" else -1
        hours = int(offset.group(2))
        minutes = int(offset.group(3) or 0)
        if hours <= 14 and minutes < 60:
            return timezone(sign * timedelta(hours=hours, minutes=minutes))
        return None
    if upper in ("UTC", "GMT", "Z"):
        return timezone.utc
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            return None
    return None


def _parse_hhmm(text: str) -> tuple:
    try:
        hh, mm = str(text).split(":")[:2]
        return int(hh) % 24, int(mm) % 60
    except Exception:
        return 8, 0


@dataclass
class Plan:
    scope: str
    rule: str
    fire_at: float
    window_end: float = 0.0
    day: str = ""
    used: bool = False
    attempts: int = 0
    next_try: float = 0.0


class GreetingScheduler:
    """为每个白名单会话 × 规则生成当日随机发送计划。"""

    def __init__(self, config: Dict[str, Any], store: Any,
                 now_fn: Optional[Callable[[], float]] = None) -> None:
        self.config = config or {}
        self.store = store
        self.now_fn = now_fn or time.time
        self.tz = resolve_tz(str(self.config.get("timezone", "Asia/Shanghai")))
        self._plans: Dict[str, Plan] = {}
        self._plan_day: str = ""

    def _cfg(self, key: str, default: Any) -> Any:
        try:
            val = self.config.get(key, default)
            return default if val is None else val
        except Exception:
            return default

    @property
    def enabled(self) -> bool:
        return bool(self._cfg("greeting_enabled", False))

    def rules(self) -> List[Dict[str, Any]]:
        raw = self._cfg("greeting_rules", None)
        if not raw:
            return [dict(r) for r in DEFAULT_RULES]
        out: List[Dict[str, Any]] = []
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or any(ch.isspace() for ch in name) or name in seen:
                continue
            seen.add(name)
            out.append({
                "name": name,
                "slot": str(item.get("slot") or ""),
                "base": str(item.get("base") or "08:00"),
                "before": max(0, self._to_int(item.get("before"), 0)),
                "after": max(0, self._to_int(item.get("after"), 0)),
                "prompt": str(item.get("prompt") or ""),
                "fallback": str(item.get("fallback") or ""),
                "enabled": bool(item.get("enabled", True)),
            })
        return out

    def rule_of(self, name: str) -> Optional[Dict[str, Any]]:
        for r in self.rules():
            if str(r.get("name")) == str(name):
                return r
        return None

    @staticmethod
    def _to_int(value: Any, default: int) -> int:
        try:
            return int(value)
        except Exception:
            return default

    def whitelist(self) -> List[str]:
        raw = self._cfg("greeting_whitelist", None)
        if raw is None:
            # 只有旧配置里完全没有 greeting_whitelist 键时才兜底；空的 [] 表示不发
            raw = self._cfg("note_whitelist", [])
        out: List[str] = []
        for item in raw or []:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out

    def _today_str(self, ts: float) -> str:
        dt = datetime.fromtimestamp(ts, self.tz) if self.tz else datetime.fromtimestamp(ts)
        return dt.strftime("%Y-%m-%d")

    def _fire_ts(self, base: str, before: int, after: int, day: str,
                 scope: str = "", rule: str = "") -> tuple:
        """在 [base-before, base+after] 区间内按 (day, scope, rule) 确定性取一点。

        窗口跨零点时收在该日 00:00:00~23:59:59 内，避免同一计划被跨日重建丢掉。
        返回 (fire_ts, window_end_ts)。
        """
        hh, mm = _parse_hhmm(base)
        base_dt = datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M")
        before, after = max(0, int(before)), max(0, int(after))
        day_start = base_dt.replace(hour=0, minute=0, second=0)
        day_end = base_dt.replace(hour=23, minute=59, second=59)
        end_dt = min(base_dt + timedelta(minutes=after), day_end)
        if before + after == 0:
            chosen = base_dt
        else:
            rng = random.Random(f"{day}|{scope}|{rule}")
            chosen = base_dt + timedelta(minutes=rng.randint(-before, after))
        chosen = max(day_start, min(chosen, day_end))
        if self.tz:
            return chosen.replace(tzinfo=self.tz).timestamp(), end_dt.replace(tzinfo=self.tz).timestamp()
        return chosen.timestamp(), end_dt.timestamp()

    def rebuild(self, ts: Optional[float] = None) -> None:
        """（重新）生成当天所有计划。已发送过的由 store 去重，不重复发。"""
        ts = self.now_fn() if ts is None else ts
        day = self._today_str(ts)
        self._plans.clear()
        self._plan_day = day
        if not self.enabled:
            return
        for scope in self.whitelist():
            for rule in self.rules():
                if not bool(rule.get("enabled", True)):
                    continue
                name = str(rule.get("name") or "")
                if not name:
                    continue
                fire, end = self._fire_ts(
                    str(rule.get("base", "08:00")),
                    self._to_int(rule.get("before"), 0),
                    self._to_int(rule.get("after"), 0),
                    day, scope, name,
                )
                self._plans[f"{scope}|{name}"] = Plan(
                    scope, name, fire, window_end=end, day=day
                )

    def due(self, ts: Optional[float] = None) -> List[Plan]:
        """返回窗口内到点且尚未成功发送的计划；成功与否由 mark_sent/mark_failed 回写。"""
        ts = self.now_fn() if ts is None else ts
        day = self._today_str(ts)
        if day != self._plan_day:
            self.rebuild(ts)
        due: List[Plan] = []
        for plan in self._plans.values():
            if plan.used:
                continue
            if plan.window_end and ts > plan.window_end:
                plan.used = True
                continue
            if ts < plan.fire_at or ts < plan.next_try:
                continue
            if self.store.has_sent(plan.scope, plan.rule, plan.day or day):
                plan.used = True
                continue
            due.append(plan)
        return due

    def mark_sent(self, plan: Plan) -> bool:
        """发送成功后落库去重；返回 False 说明同键已记录过。"""
        plan.used = True
        return bool(self.store.send_once(plan.scope, plan.rule, plan.day))

    def mark_failed(self, plan: Plan, ts: Optional[float] = None) -> None:
        """发送失败：窗口内最多重试 MAX_ATTEMPTS 次，之后本日放弃。"""
        ts = self.now_fn() if ts is None else ts
        plan.attempts += 1
        if plan.attempts >= MAX_ATTEMPTS or (plan.window_end and ts >= plan.window_end):
            plan.used = True
            return
        plan.next_try = ts + RETRY_DELAY_SEC

    def next_plan_text(self, ts: Optional[float] = None) -> str:
        ts = self.now_fn() if ts is None else ts
        day = self._today_str(ts)
        if day != self._plan_day:
            self.rebuild(ts)
        upcoming = [
            p for p in self._plans.values()
            if not p.used and p.fire_at > ts and (not p.window_end or p.window_end >= ts)
        ]
        if not upcoming:
            return "今天没有待发送的问候计划"
        p = min(upcoming, key=lambda x: x.fire_at)
        when = datetime.fromtimestamp(p.fire_at, self.tz).strftime("%H:%M") if self.tz \
            else datetime.fromtimestamp(p.fire_at).strftime("%H:%M")
        return f"下次：{p.rule} 约 {when} → {p.scope}"

    def rule_prompt(self, name: str) -> str:
        for r in self.rules():
            if str(r.get("name")) == name:
                return str(r.get("prompt") or "发一条问候，不超过40字，只输出正文。")
        return "发一条问候，不超过40字，只输出正文。"
