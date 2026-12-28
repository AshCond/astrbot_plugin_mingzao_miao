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

from .config import cfg_get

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
    outbox_id: int = 0
    trigger: str = "scheduled"
    force: bool = False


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
            return cfg_get(self.config, key, default)
        except Exception:
            return default

    @property
    def enabled(self) -> bool:
        return bool(self._cfg("greeting.enabled", False))

    def rules(self) -> List[Dict[str, Any]]:
        raw = self._cfg("greeting.rules", None)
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
        raw = self._cfg("greeting.whitelist", None)
        if raw is None:
            # 只有旧配置里完全没有 greeting_whitelist 键时才兜底；空的 [] 表示不发
            raw = self._cfg("advanced.note_whitelist", [])
        out: List[str] = []
        for item in raw or []:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out

    def auto_enabled(self) -> bool:
        return bool(self._cfg("greeting.auto_enabled", True))

    def blacklist(self) -> List[str]:
        raw = self._cfg("greeting.blacklist", []) or []
        out: List[str] = []
        for item in raw:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out

    def targets(self) -> List[str]:
        """本次要发送的会话：白名单 + 自动发现的活跃会话，再扣掉黑名单。"""
        out = list(self.whitelist())
        blocked = set(self.blacklist())
        if self.auto_enabled():
            try:
                include_groups = bool(self._cfg("greeting.auto.include_groups", True))
                include_private = bool(self._cfg("greeting.auto.include_private", True))
                active_days = int(self._cfg("greeting.auto.active_days", 14))
                max_targets = int(self._cfg("greeting.auto.max_targets", 20))
                min_messages = int(self._cfg("greeting.auto.min_messages", 1))
            except Exception:
                include_groups, include_private = True, True
                active_days, max_targets, min_messages = 14, 20, 1
            allowed = []
            if include_groups:
                allowed.append("group")
            if include_private:
                allowed.append("private")
            if allowed:
                try:
                    rows = self.store.list_targets(
                        enabled=True, active_days=max(1, active_days),
                        min_messages=max(1, min_messages),
                        limit=max(1, max_targets) * 2,
                    )
                except Exception:
                    rows = []
                added = 0
                for row in rows:
                    umo = str(row.get("umo") or "").strip()
                    if not umo or umo in blocked or umo in out:
                        continue
                    if str(row.get("scope_type") or "") not in allowed:
                        continue
                    out.append(umo)
                    added += 1
                    if added >= max(1, max_targets):
                        break
        return [x for x in out if x not in blocked]

    def max_attempts(self) -> int:
        try:
            return max(1, min(10, int(self._cfg("greeting.retry.max_attempts", MAX_ATTEMPTS))))
        except Exception:
            return MAX_ATTEMPTS

    def retry_delay(self) -> float:
        try:
            return float(max(5, min(3600, int(self._cfg("greeting.retry.interval_sec", RETRY_DELAY_SEC)))))
        except Exception:
            return RETRY_DELAY_SEC

    def send_interval_ms(self) -> int:
        try:
            return max(0, min(60000, int(self._cfg("greeting.send_interval_ms", 1500))))
        except Exception:
            return 1500

    def daily_max_sends(self) -> int:
        try:
            return max(0, min(10000, int(self._cfg("greeting.daily_max_sends", 100))))
        except Exception:
            return 100

    def quiet_hours(self) -> str:
        return str(self._cfg("greeting.quiet_hours", "") or "").strip()

    def in_quiet_hours(self, ts: Optional[float] = None) -> bool:
        spec = self.quiet_hours()
        if not spec or "-" not in spec:
            return False
        try:
            start_text, end_text = [x.strip() for x in spec.split("-", 1)]
            sh, sm = [int(x) for x in start_text.split(":")[:2]]
            eh, em = [int(x) for x in end_text.split(":")[:2]]
            if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
                return False
        except Exception:
            return False
        ts = self.now_fn() if ts is None else ts
        dt = datetime.fromtimestamp(ts, self.tz) if self.tz else datetime.fromtimestamp(ts)
        now_m = dt.hour * 60 + dt.minute
        start_m, end_m = sh * 60 + sm, eh * 60 + em
        if start_m == end_m:
            return False
        if start_m < end_m:
            return start_m <= now_m < end_m
        return now_m >= start_m or now_m < end_m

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
        """（重新）生成当天所有计划，并把计划写入持久化队列。"""
        ts = self.now_fn() if ts is None else ts
        day = self._today_str(ts)
        self._plans.clear()
        self._plan_day = day
        if not self.enabled:
            return
        for scope in self.targets():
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
                row: Dict[str, Any] = {}
                try:
                    row = self.store.enqueue_greeting(scope, name, day, fire, end) or {}
                except Exception:
                    row = {}
                plan = Plan(
                    scope, name, fire, window_end=end, day=day,
                    outbox_id=int(row.get("id") or 0),
                )
                if row:
                    plan.attempts = int(row.get("attempts") or 0)
                    plan.next_try = float(row.get("next_retry_at") or 0)
                    if row.get("status") in ("sent", "failed"):
                        plan.used = True
                self._plans[f"{scope}|{name}"] = plan

    def _already_said(self, scope: str, rule: Dict[str, Any], day: str) -> bool:
        """目标会话当天已有人说过对应早晚安时，定时问候不再补发。"""
        slot = str(rule.get("slot") or "")
        if not slot:
            name = str(rule.get("name") or "")
            if "晚" in name:
                slot = "evening"
            elif "早" in name:
                slot = "morning"
        if slot == "morning":
            field = "morning_at"
        elif slot == "evening":
            field = "night_at"
        else:
            return False
        try:
            rows = self.store.list_sessions(scope=scope, limit=200)
        except Exception:
            return False
        for row in rows:
            ts = row.get(field)
            if ts is None:
                continue
            try:
                if self._today_str(float(ts)) == day:
                    return True
            except Exception:
                continue
        return False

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
            if self._already_said(plan.scope, self.rule_of(plan.rule) or {}, day):
                plan.used = True
                continue
            due.append(plan)
        return due

    def mark_sent(self, plan: Plan) -> bool:
        """发送成功后落库去重；返回 False 说明同键已记录过。"""
        plan.used = True
        if plan.outbox_id:
            try:
                self.store.mark_outbox_sent(plan.outbox_id)
            except Exception:
                pass
        return bool(self.store.send_once(plan.scope, plan.rule, plan.day))

    def mark_failed(self, plan: Plan, ts: Optional[float] = None,
                    error: str = "") -> None:
        """发送失败：窗口内按配置重试，队列状态落库，重启不丢。"""
        ts = self.now_fn() if ts is None else ts
        plan.attempts += 1
        final = (
            plan.attempts >= self.max_attempts()
            or (plan.window_end and ts >= plan.window_end)
            or plan.trigger != "scheduled"
        )
        if final:
            plan.used = True
        else:
            plan.next_try = ts + self.retry_delay()
        if plan.outbox_id:
            try:
                self.store.mark_outbox_failed(
                    plan.outbox_id, error or "发送失败",
                    plan.next_try, final=bool(final), ts=ts,
                )
            except Exception:
                pass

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
