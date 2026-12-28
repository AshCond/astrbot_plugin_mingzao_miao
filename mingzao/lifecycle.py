"""早晚安会话状态机：正则识别 + 单边事件 + 会话闭合。

从 oyasumi 提炼会话模型（open/closed/abandoned），从 maopao 提炼分时段
（morning/noon/evening）语义，但完全不依赖原插件。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .config import cfg_get

NIGHT_POLICIES = ("ignore", "update_open", "create_new")
MORNING_POLICIES = ("warn_only", "create_closed_session")
DEFAULT_MORNING_PATTERNS = "早安\n早上好\n早呀\n早上好呀\n早安呀\n早哦\n早晨好\n起床啦\n醒啦\ngood\\s*morning"
DEFAULT_NIGHT_PATTERNS = "晚安\n晚安啦\n晚安呀\n睡觉啦\n睡啦\n睡了\n去睡了\n准备睡了\ngood\\s*night\n晚安好梦"


@dataclass
class Detection:
    kind: str                 # morning / night / none
    matched: str = ""


class PatternMatcher:
    """可配置正则识别，支持忽略大小写与全角半角归一化。"""

    def __init__(self, morning_patterns: str = "", night_patterns: str = "",
                 ignore_case: bool = True) -> None:
        self.ignore_case = bool(ignore_case)
        self.morning = self._compile(morning_patterns) or self._compile(DEFAULT_MORNING_PATTERNS)
        self.night = self._compile(night_patterns) or self._compile(DEFAULT_NIGHT_PATTERNS)

    def _compile(self, text: str) -> List[re.Pattern]:
        flags = re.IGNORECASE if self.ignore_case else 0
        out: List[re.Pattern] = []
        for line in (text or "").splitlines():
            p = line.strip()
            if not p or p.startswith("#"):
                continue
            try:
                out.append(re.compile(p, flags))
            except re.error:
                continue
        return out

    @staticmethod
    def normalize(text: str) -> str:
        """全角转半角，去掉多余空白。"""
        out = []
        for ch in text or "":
            code = ord(ch)
            if code == 0x3000:
                out.append(" ")
            elif 0xFF01 <= code <= 0xFF5E:
                out.append(chr(code - 0xFEE0))
            else:
                out.append(ch)
        return "".join(out)

    @staticmethod
    def _strip_edges(text: str) -> str:
        """只去掉首尾的空白、标点、符号和控制字符，保留正文中间的字符。"""
        def is_edge(ch: str) -> bool:
            return ch.isspace() or unicodedata.category(ch)[0] in ("P", "S", "C")

        start, end = 0, len(text)
        while start < end and is_edge(text[start]):
            start += 1
        while end > start and is_edge(text[end - 1]):
            end -= 1
        return text[start:end]

    @classmethod
    def clean(cls, text: str) -> str:
        return cls._strip_edges(cls.normalize(text))

    def detect(self, text: str) -> Detection:
        """整句精确匹配：去掉首尾空白与标点后，整条消息必须等于触发词。"""
        norm = self.clean(text)
        if not norm:
            return Detection("none")
        for p in self.morning:
            m = p.fullmatch(norm)
            if m:
                return Detection("morning", m.group(0))
        for p in self.night:
            m = p.fullmatch(norm)
            if m:
                return Detection("night", m.group(0))
        return Detection("none")


def slot_of_hour(hour: int) -> str:
    """按 maopao 的三段语义判断当前属于哪个时段。"""
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 17:
        return "noon"
    return "evening"


@dataclass
class LifecycleResult:
    action: str                       # opened / updated / closed / auto_filled / abandoned / ignored / none
    session: Optional[Dict[str, Any]] = None
    message: str = ""


class Lifecycle:
    """把识别结果落到 store，返回该轮应发生什么。"""

    def __init__(self, store: Any, config: Dict[str, Any]) -> None:
        self.store = store
        self.config = config

    def _cfg(self, key: str, default: Any) -> Any:
        try:
            return cfg_get(self.config, key, default)
        except Exception:
            return default

    def on_night(self, scope: str, user_id: str,
                 ts: Optional[float] = None) -> LifecycleResult:
        policy = str(self._cfg("trigger.duplicate_night_policy", "update_open"))
        if policy not in NIGHT_POLICIES:
            policy = "update_open"
        existing = self.store.list_sessions(
            scope=scope, user_id=user_id, state="open", limit=1
        )
        if existing and policy == "ignore":
            return LifecycleResult("ignored", existing[0], "今晚已经说过晚安啦")
        duplicate = bool(existing) and policy == "update_open"
        session = self.store.open_night(
            scope, user_id, ts, new_session=bool(existing) and policy == "create_new"
        )
        if duplicate:
            return LifecycleResult("updated", session, "晚安时间已更新")
        return LifecycleResult("opened", session, "晚安记录已开启")

    def on_morning(self, scope: str, user_id: str,
                   ts: Optional[float] = None) -> LifecycleResult:
        orphan = str(self._cfg("trigger.orphan_morning_policy", "warn_only"))
        if orphan not in MORNING_POLICIES:
            orphan = "warn_only"
        hours = float(self._cfg("trigger.auto_fill_default_hours", 7.5))
        max_open = float(self._cfg("trigger.max_open_session_hours", 24))
        session = self.store.close_with_morning(
            scope, user_id, ts, hours=hours, orphan_policy=orphan,
            max_open_hours=max_open,
        )
        if session is None:
            return LifecycleResult("none", None, "还没看到昨晚的晚安记录")
        action = "auto_filled" if session.get("source") == "auto_fill" else "closed"
        return LifecycleResult(action, session, "早安，昨晚的作息已记下")

    def sweep_abandoned(self, ts: Optional[float] = None) -> int:
        """按 max_open_session_hours 清理全部超时的进行中会话。"""
        max_h = int(self._cfg("trigger.max_open_session_hours", 24))
        return self.store.sweep_abandoned(max_h, ts)
