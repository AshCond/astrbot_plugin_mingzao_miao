"""配置读取与 v0.4.0 分组迁移。

AstrBot 4.30.5 的配置页支持 object 分组折叠和字段 condition，
但配置加载器会删除 schema 里不存在的旧键。因此旧平铺键继续留在
schema 中并标记 invisible，插件启动时把它们一次性搬进新分组。
之后所有代码优先读新路径，旧键只作为兜底。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

_MISSING = object()

# 新分组路径 -> v0.3.0 及以前的平铺键
LEGACY_PATHS: Dict[str, str] = {
    "basic.enable": "enable",
    "basic.timezone": "timezone",
    "basic.day_boundary_hour": "day_boundary_hour",
    "trigger.good_morning_patterns": "good_morning_patterns",
    "trigger.good_night_patterns": "good_night_patterns",
    "trigger.ignore_case": "ignore_case",
    "trigger.duplicate_night_policy": "duplicate_night_policy",
    "trigger.orphan_morning_policy": "orphan_morning_policy",
    "trigger.auto_fill_default_hours": "auto_fill_default_hours",
    "trigger.max_open_session_hours": "max_open_session_hours",
    "reply.mode": "reply_mode",
    "reply.mixed_llm_chance": "mixed_llm_chance",
    "reply.static_morning": "static_morning",
    "reply.static_night": "static_night",
    "reply.static_noon": "static_noon",
    "reply.llm.provider_id": "llm_provider_id",
    "reply.llm.timeout_sec": "llm_timeout_sec",
    "reply.llm.system_prompt": "llm_system_prompt",
    "reply.llm.reply_prompt": "llm_reply_prompt",
    "reply.llm.analysis_prompt": "llm_analysis_prompt",
    "greeting.enabled": "greeting_enabled",
    "greeting.rules": "greeting_rules",
    "greeting.whitelist": "greeting_whitelist",
    "stats.sleep_goal_hours": "sleep_goal_hours",
    "advanced.note_whitelist": "note_whitelist",
    "advanced.linker_enabled": "linker_enabled",
    "advanced.panel_token": "panel_token",
}

LAYOUT_FLAG = "config_layout_v2"


def _get_nested(config: Any, path: str, default: Any = _MISSING) -> Any:
    cur = config
    for part in str(path).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def cfg_get(config: Any, path: str, default: Any = None) -> Any:
    """按点号路径读配置；新路径没有值时回退到旧平铺键。"""
    if not isinstance(config, dict):
        return default
    value = _get_nested(config, path, _MISSING)
    if value is not _MISSING and value is not None:
        return value
    legacy = LEGACY_PATHS.get(path)
    if legacy and legacy in config:
        old = config.get(legacy)
        if old is not None:
            return old
    return default


def cfg_set(config: Any, path: str, value: Any) -> None:
    """写新路径，并同步旧的隐藏键，保证降级或旧代码还能读到值。"""
    if not isinstance(config, dict):
        return
    parts = str(path).split(".")
    cur = config
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value
    legacy = LEGACY_PATHS.get(path)
    if legacy:
        config[legacy] = value


def migrate_config_layout(config: Any, store: Any = None,
                          logger: Any = None) -> bool:
    """把旧平铺配置搬进分组，只执行一次。

    AstrBot 加载配置时会先按新 schema 补齐嵌套默认值，同时保留
    schema 里声明过的旧键。这里无条件用旧键覆盖对应的新路径：
    旧版本没有分组，新路径里的值只可能是刚补的默认值；真正属于
    用户的值在旧键里。迁移后写入 meta 标记，之后不再覆盖。
    """
    if not isinstance(config, dict):
        return False
    try:
        if store is not None and store.get_meta(LAYOUT_FLAG) == "1":
            return False
    except Exception:
        pass
    changed = False
    for path, legacy in LEGACY_PATHS.items():
        if legacy not in config:
            continue
        old = config.get(legacy)
        if old is None:
            continue
        if _get_nested(config, path, _MISSING) != old:
            cfg_set(config, path, old)
            changed = True
    # 自动发现默认策略：旧配置白名单为空就自动接管，非空则保持旧的纯白名单行为。
    # 全新配置里旧键只是 schema 默认值，也按白名单是否为空决定；已有分组配置不覆盖。
    try:
        if "greeting_whitelist" in config:
            whitelist = config.get("greeting_whitelist") or []
            if not isinstance(whitelist, list):
                whitelist = [whitelist]
            has_fixed = any(str(x).strip() for x in whitelist)
            desired_auto = not has_fixed
            if _get_nested(config, "greeting.auto_enabled", _MISSING) != desired_auto:
                cfg_set(config, "greeting.auto_enabled", desired_auto)
                changed = True
    except Exception as exc:
        if logger:
            logger.warning(f"[早晚安~] 自动发现默认值迁移失败: {exc}")
    if store is not None:
        try:
            store.set_meta(LAYOUT_FLAG, "1")
        except Exception:
            pass
    return changed
