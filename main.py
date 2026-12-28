"""早晚安~ —— AstrBot 适配层。

早晚安正则识别 + 会话状态机 + 定时主动问候 + 生活记录本 + 时光胶囊。
联想记忆插件仅做只读存在性探测，不导入、不写库、不污染记忆。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

from . import __version__
from .mingzao import greeting as m_greeting
from .mingzao import lifecycle as m_lifecycle
from .mingzao.config import cfg_get, cfg_set, migrate_config_layout
from .mingzao.linker import Linker
from .mingzao.panel_api import PanelApi
from .mingzao.store import LifeStore

PLUGIN_NAME = "astrbot_plugin_mingzao_miao"
DATA_DIR_NAME = "mingzao_miao"
OLD_DEFAULT_MORNING = "早上好~ 今天也要顺顺利利哦"
OLD_DEFAULT_NIGHT = "晚安~ 好好睡，明天见"
DEFAULT_MORNING_POOL = [
    "早安呀，{name}～新的一天也要元气满满。",
    "早上好，{name}！今天的太阳也在等你起床呢。",
    "早呀，{name}，{weekday}也要顺顺利利。",
    "醒啦？早上好，{name}，记得先喝口水再忙。",
    "早安，{name}，愿你今天遇到的人都温柔。",
    "新的一天开始啦，{name}，慢慢来，不着急。",
    "早上好～{name}，今天也辛苦你好好照顾自己。",
    "早呀，{name}，希望今天的好消息比闹钟先到。",
]
DEFAULT_NIGHT_POOL = [
    "晚安，{name}，今天辛苦了，好好睡一觉。",
    "晚安啦，{name}，把烦心事都留在今天吧。",
    "该睡啦，{name}，明天醒来又是新的一天。",
    "晚安，{name}，愿你好梦一整晚。",
    "睡个好觉，{name}，今晚的星星替你值班。",
    "晚安呀，{name}，记得关灯盖好被子。",
    "一天结束啦，晚安，{name}，明天见。",
    "{name}，晚安，今晚什么都不用想，好好休息。",
]
DEFAULT_NOON_POOL = [
    "午安，{name}，记得吃午饭，也记得歇一会儿。",
    "中午好呀，{name}，忙到这儿就先停一停吧。",
    "午安～{name}，下午也请慢慢来。",
    "中午好，{name}，吃了吗？别饿着自己。",
    "午安，{name}，偷偷眯一会儿也不错。",
]
DEFAULT_LLM_SYSTEM = "你是温柔的陪伴者，只输出要发送的消息正文，不要解释，不要加引号。"
DEFAULT_LLM_REPLY = (
    "用户刚刚对你说了一句{label}。当前称呼：{name}，现在时间：{time}。\n"
    "请用温柔、简短的话回一句{label}问候，不超过40字，只输出正文。"
)
DEFAULT_LLM_ANALYSIS = (
    "以下是某个会话近 {days} 天的作息统计：闭合会话 {closed} 次，平均睡眠 {avg_sleep_hours} 小时，"
    "睡眠目标 {goal_hours} 小时，最活跃用户 {top_users}。\n"
    "请用温暖简短的话做一句个性化点评，不超过60字，只输出点评正文。"
)
WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
MIGRATION_FLAG = "whitelist_migrated_v2"
REPLY_MIGRATION_FLAG = "reply_pool_migrated_v3"

try:
    from astrbot.api.event.filter import GreedyStr
except Exception:
    try:
        from astrbot.core.star.filter.command import GreedyStr
    except Exception:
        GreedyStr = str  # type: ignore


def _response_text(resp: Any) -> str:
    for attr in ("completion_text", "text", "result"):
        val = getattr(resp, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


class MingzaoMiaoPlugin(Star):
    def __init__(self, context: Context, config: Optional[dict] = None) -> None:
        super().__init__(context)
        self.context = context
        if isinstance(config, dict):
            # 保留宿主传入的 AstrBotConfig 对象（dict 子类，带 save_config）
            self.config: Dict[str, Any] = config
        elif config is not None:
            try:
                self.config = dict(config)
            except Exception:
                self.config = {}
        else:
            self.config = {}
        self.plugin_name = PLUGIN_NAME
        self.version = __version__
        self.tz = m_greeting.resolve_tz(str(self._cfg("basic.timezone", "Asia/Shanghai")))
        self.data_dir = self._resolve_data_dir()
        self._db_existed = (self.data_dir / "mingzao_miao.db").exists()
        self.store = LifeStore(self.data_dir, self._boundary_hour(), tz=self.tz)
        if migrate_config_layout(self.config, self.store, logger):
            self._save_config()
        self.tz = m_greeting.resolve_tz(str(self._cfg("basic.timezone", "Asia/Shanghai")))
        self.matcher = m_lifecycle.PatternMatcher(
            str(self._cfg("trigger.good_morning_patterns", "")),
            str(self._cfg("trigger.good_night_patterns", "")),
            bool(self._cfg("trigger.ignore_case", True)),
        )
        self.lifecycle = m_lifecycle.Lifecycle(self.store, self.config)
        self.scheduler = m_greeting.GreetingScheduler(self.config, self.store)
        self.linker = Linker(bool(self._cfg("advanced.linker_enabled", False)))
        self.panel = PanelApi(self, logger)
        self._task: Optional[asyncio.Task] = None
        self._registered: List[str] = []
        self._migrate_config()
        self._migrate_reply_pools()

    # ── 配置辅助 ──────────────────────────────────────────────────
    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            return cfg_get(self.config, key, default)
        except Exception:
            return default

    def _cfg_set(self, key: str, value: Any) -> None:
        try:
            cfg_set(self.config, key, value)
        except Exception as exc:
            logger.warning(f"[早晚安~] 配置写入失败 {key}: {exc}")

    def _save_config(self) -> None:
        save = getattr(self.config, "save_config", None)
        if not callable(save):
            return
        try:
            res = save()
            if inspect.isawaitable(res):
                try:
                    asyncio.get_running_loop().create_task(res)
                except Exception:
                    pass
        except Exception as exc:
            logger.warning(f"[早晚安~] 配置保存失败: {exc}")

    def _migrate_config(self) -> None:
        """v0.1.0 的 /早晚安 开启|关闭 把问候白名单写进了 note_whitelist。

        升级后首次启动把旧值搬到 greeting_whitelist，并清空 note_whitelist
        （旧版从不限制随手记，清空才不改变原有行为）。只迁移一次。
        """
        try:
            if self.store.get_meta(MIGRATION_FLAG) == "1":
                return
            if not self._db_existed:
                # 全新安装没有 v0.1.0 旧数据，用户填的 note_whitelist 是新的随手记白名单，不能搬走
                self.store.set_meta(MIGRATION_FLAG, "1")
                return
            greeting = [
                str(x).strip() for x in (self._cfg("greeting.whitelist", []) or [])
                if str(x).strip()
            ]
            legacy = [
                str(x).strip() for x in (self._cfg("advanced.note_whitelist", []) or [])
                if str(x).strip()
            ]
            if not greeting and legacy:
                self._cfg_set("greeting.whitelist", legacy)
                self._cfg_set("advanced.note_whitelist", [])
                self._save_config()
                logger.info(f"[早晚安~] 已迁移旧白名单 {len(legacy)} 条到 greeting_whitelist")
            self.store.set_meta(MIGRATION_FLAG, "1")
        except Exception as exc:
            logger.warning(f"[早晚安~] 白名单迁移失败: {exc}")

    def _migrate_reply_pools(self) -> None:
        """v0.2.0 的 static_morning / static_night 是单句默认值。

        升级到模板池后，如果配置里仍是旧默认单句，就替换成多句默认池；
        用户自己改过的模板原样保留。只迁移一次。
        """
        try:
            if self.store.get_meta(REPLY_MIGRATION_FLAG) == "1":
                return
            changed = False
            if str(self._cfg("reply.static_morning", "") or "").strip() == OLD_DEFAULT_MORNING:
                self._cfg_set("reply.static_morning", "\n".join(DEFAULT_MORNING_POOL))
                changed = True
            if str(self._cfg("reply.static_night", "") or "").strip() == OLD_DEFAULT_NIGHT:
                self._cfg_set("reply.static_night", "\n".join(DEFAULT_NIGHT_POOL))
                changed = True
            if changed:
                self._save_config()
                logger.info("[早晚安~] 旧版单句默认回复已升级为多句模板池")
            self.store.set_meta(REPLY_MIGRATION_FLAG, "1")
        except Exception as exc:
            logger.warning(f"[早晚安~] 回复模板迁移失败: {exc}")

    def _enabled(self) -> bool:
        return bool(self._cfg("basic.enable", True))

    def _boundary_hour(self) -> int:
        try:
            return min(12, max(0, int(self._cfg("basic.day_boundary_hour", 4))))
        except Exception:
            return 4

    def _tz_label(self) -> str:
        name = str(self._cfg("basic.timezone", "Asia/Shanghai") or "").strip()
        return name or "本地"

    @staticmethod
    def _resolve_data_dir() -> Path:
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path
            base = Path(get_astrbot_data_path())
        except Exception:
            base = Path("data")
        path = base / "plugin_data" / DATA_DIR_NAME
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return path

    @staticmethod
    def _umo(event: Any) -> str:
        """统一会话标识，用于主动发送和拿 provider。"""
        for attr in ("unified_msg_origin", "unified_message_origin", "session_id", "umo"):
            val = getattr(event, attr, None)
            if isinstance(val, str) and val:
                return val
            if callable(val):
                try:
                    got = val()
                    if isinstance(got, str) and got:
                        return got
                except Exception:
                    pass
        return ""

    @staticmethod
    def _scope(event: Any) -> str:
        try:
            gid = event.get_group_id()
            if gid:
                return f"group:{gid}"
        except Exception:
            pass
        try:
            sid = event.get_session_id()
            if sid:
                return str(sid)
        except Exception:
            pass
        return MingzaoMiaoPlugin._umo(event) or "global"

    @staticmethod
    def _user(event: Any) -> str:
        for meth in ("get_sender_id", "get_sender_user_id"):
            try:
                val = getattr(event, meth)()
                if val:
                    return str(val)
            except Exception:
                continue
        try:
            return str(getattr(event, "sender", None) or "")
        except Exception:
            return ""

    @staticmethod
    def _display_name(event: Any, fallback: str = "") -> str:
        try:
            name = event.get_sender_name()
            if name:
                return str(name)
        except Exception:
            pass
        return fallback

    @staticmethod
    def _is_admin(event: Any) -> bool:
        for meth in ("is_admin", "is_owner"):
            try:
                if bool(getattr(event, meth)()):
                    return True
            except Exception:
                continue
        try:
            role = str(getattr(event, "sender", None).role or "")  # type: ignore
            return role.lower() in ("admin", "owner")
        except Exception:
            return False

    # ── 目标发现 ──────────────────────────────────────────────────
    @classmethod
    def _target_info(cls, event: Any) -> Dict[str, str]:
        umo = cls._umo(event)
        if not umo:
            return {}
        gid = ""
        try:
            gid = str(event.get_group_id() or "")
        except Exception:
            gid = ""
        user_id = cls._user(event)
        parts = umo.split(":")
        platform = parts[0] if len(parts) >= 2 else ""
        msg_type = parts[1] if len(parts) >= 3 else ""
        if gid or "Group" in msg_type:
            scope_type = "group"
        elif "Friend" in msg_type or "Private" in msg_type:
            scope_type = "private"
        else:
            scope_type = "unknown"
        return {
            "umo": umo,
            "platform": platform,
            "scope_type": scope_type,
            "group_id": gid,
            "user_id": user_id,
            "display_name": cls._display_name(event, user_id),
        }

    @classmethod
    def _is_self_event(cls, event: Any) -> bool:
        try:
            sender = cls._user(event)
            getter = getattr(event, "get_self_id", None)
            if callable(getter):
                me = str(getter() or "")
                if me and sender and me == sender:
                    return True
        except Exception:
            pass
        return False

    def _touch_target(self, event: Any) -> None:
        if self._is_self_event(event):
            return
        info = self._target_info(event)
        if not info:
            return
        try:
            self.store.touch_target(**info)
        except Exception as exc:
            logger.debug(f"[早晚安~] 记录发送目标失败: {exc}")

    # ── 生命周期 ──────────────────────────────────────────────────
    async def initialize(self) -> None:
        try:
            self.store.recover_outbox()
            self.store.expire_outbox()
        except Exception:
            pass
        try:
            self.store.prune_send_logs(int(self._cfg("advanced.log_retention_days", 30) or 0))
        except Exception:
            pass
        self.scheduler.rebuild()
        self._registered = self.panel.register(self.context)
        self._task = asyncio.create_task(self._loop())
        logger.info(f"[早晚安~] 已启动 v{self.version}，面板接口 {len(self._registered)} 个")

    async def terminate(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        try:
            self.panel.unregister(self.context)
        except Exception:
            pass
        logger.info("[早晚安~] 已停止")

    async def _loop(self) -> None:
        """定时问候 + 超时会话巡检，每 15 秒一次。"""
        while True:
            try:
                await asyncio.sleep(15)
                if not self._enabled():
                    continue
                try:
                    swept = self.lifecycle.sweep_abandoned()
                    if swept:
                        logger.info(f"[早晚安~] 已标记 {swept} 条超时会话为 abandoned")
                except Exception as exc:
                    logger.warning(f"[早晚安~] 超时会话巡检出错: {exc}")
                if not self.scheduler.enabled:
                    continue
                if self.scheduler.in_quiet_hours():
                    continue
                try:
                    self.store.expire_outbox()
                except Exception:
                    pass
                due = self.scheduler.due()
                if not due:
                    continue
                limit = self.scheduler.daily_max_sends()
                sent_today = 0
                if limit > 0:
                    try:
                        sent_today = self.store.count_successful_sends(self.store.day_key())
                    except Exception:
                        sent_today = 0
                    if sent_today >= limit:
                        logger.info(f"[早晚安~] 今日发送已达上限 {limit}，跳过本轮")
                        continue
                for plan in due:
                    if limit > 0 and sent_today >= limit:
                        break
                    if await self._send_greeting(plan):
                        sent_today += 1
                    interval = self.scheduler.send_interval_ms()
                    if interval > 0:
                        await asyncio.sleep(interval / 1000.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"[早晚安~] 定时巡检出错: {exc}")

    def _default_pool(self, kind: str) -> List[str]:
        if kind == "night":
            return list(DEFAULT_NIGHT_POOL)
        if kind == "noon":
            return list(DEFAULT_NOON_POOL)
        return list(DEFAULT_MORNING_POOL)

    def _template_pool(self, kind: str) -> List[str]:
        """从配置读取模板池：每行一条，# 开头忽略；为空时用内置默认池。"""
        key = {"morning": "reply.static_morning", "night": "reply.static_night",
               "noon": "reply.static_noon"}.get(kind, "reply.static_morning")
        raw = str(self._cfg(key, "") or "")
        out: List[str] = []
        for line in raw.splitlines():
            tpl = line.strip()
            if not tpl or tpl.startswith("#"):
                continue
            if tpl not in out:
                out.append(tpl)
        return out or self._default_pool(kind)

    @staticmethod
    def _render_template(template: str, values: Dict[str, Any]) -> str:
        out = str(template or "")
        for key, val in (values or {}).items():
            out = out.replace("{" + str(key) + "}", str(val))
        return out

    @staticmethod
    def _fmt_hours(value: Any) -> str:
        if value is None:
            return "—"
        try:
            num = float(value)
        except Exception:
            return "—"
        if num == int(num):
            return str(int(num))
        return f"{num:.1f}"

    def _goal_hours(self) -> float:
        try:
            val = float(self._cfg("stats.sleep_goal_hours", 0) or 0)
        except Exception:
            return 0.0
        if val != val:  # NaN
            return 0.0
        return max(0.0, min(24.0, val))

    def _llm_system_prompt(self) -> str:
        return str(self._cfg("reply.llm.system_prompt", DEFAULT_LLM_SYSTEM) or DEFAULT_LLM_SYSTEM)

    def _use_llm_now(self) -> bool:
        mode = str(self._cfg("reply.mode", "static")).lower()
        if mode == "llm":
            return True
        if mode == "mixed":
            try:
                chance = float(self._cfg("reply.mixed_llm_chance", 0.5))
            except Exception:
                chance = 0.5
            chance = max(0.0, min(1.0, chance))
            return random.random() < chance
        return False

    def _template_values(self, kind: str = "morning", event: Any = None,
                         session: Optional[Dict[str, Any]] = None,
                         name: str = "") -> Dict[str, str]:
        now = datetime.now(self.tz) if self.tz else datetime.now()
        scope, user = "", ""
        if event is not None:
            scope, user = self._scope(event), self._user(event)
            if not name:
                name = self._display_name(event, user)
        name = name or "你"
        session = session or {}
        sleep = session.get("sleep_hours")
        if sleep is None and scope:
            try:
                rows = self.store.list_sessions(
                    scope=scope, user_id=user or None, state="closed", limit=1
                )
                if rows:
                    sleep = rows[0].get("sleep_hours")
            except Exception:
                pass
        avg, streak, days = 0.0, 0, 0
        try:
            avg = float(self.store.stats(
                days=30, scope=scope or None, user_id=user or None
            ).get("avg_sleep_hours") or 0.0)
            streak = self.store.streak(scope=scope or None, user_id=user or None)
            days = self.store.recorded_days(scope=scope or None, user_id=user or None)
        except Exception:
            pass
        goal = self._goal_hours()
        goal_text = self._fmt_hours(goal) if goal > 0 else "—"
        diff = "—"
        if goal > 0 and sleep is not None:
            try:
                diff = f"{float(sleep) - goal:+.1f}"
            except Exception:
                diff = "—"
        return {
            "name": name,
            "time": now.strftime("%H:%M"),
            "date": now.strftime("%Y-%m-%d"),
            "weekday": WEEKDAYS[now.weekday()],
            "sleep_hours": self._fmt_hours(sleep),
            "goal": goal_text,
            "goal_diff": diff,
            "avg_sleep": self._fmt_hours(avg),
            "streak": str(streak),
            "days": str(days),
            "scope": scope or "全部",
            "kind": kind,
        }

    def _pick_template(self, kind: str, values: Dict[str, Any]) -> str:
        """从模板池随机取一条，尽量避开最近用过的（持久化在 meta）。"""
        pool = self._template_pool(kind)
        meta_key = f"reply_recent_{kind}"
        recent: List[str] = []
        try:
            raw = self.store.get_meta(meta_key, "") or ""
            if raw:
                loaded = json.loads(raw)
                if isinstance(loaded, list):
                    recent = [str(x) for x in loaded if str(x) in pool]
        except Exception:
            recent = []
        candidates = [tpl for tpl in pool if tpl not in recent]
        if not candidates:
            recent = []
            candidates = list(pool)
        pick = random.choice(candidates)
        if len(pool) > 1:
            keep = max(0, min(5, len(pool) - 1))
            recent.append(pick)
            recent = recent[-keep:] if keep else []
            try:
                self.store.set_meta(meta_key, json.dumps(recent, ensure_ascii=False))
            except Exception:
                pass
        return self._render_template(pick, values)

    def _fallback_text(self, kind: str, name: str = "", event: Any = None,
                       session: Optional[Dict[str, Any]] = None) -> str:
        if kind in ("night", "晚安"):
            kind = "night"
        elif kind == "noon":
            kind = "noon"
        else:
            kind = "morning"
        values = self._template_values(kind, event=event, session=session, name=name)
        return self._pick_template(kind, values)

    async def _compose_reply(self, kind: str, name: str, umo: Optional[str] = None,
                             event: Any = None,
                             session: Optional[Dict[str, Any]] = None) -> str:
        """按 reply_mode（static / llm / mixed）生成一条早晚安回复。"""
        kind = "night" if str(kind) in ("night", "晚安") else "morning"
        values = self._template_values(kind, event=event, session=session, name=name)
        if not self._use_llm_now():
            return self._pick_template(kind, values)
        label = "晚安" if kind == "night" else "早安"
        pvals = dict(values)
        pvals["label"] = label
        prompt_tpl = str(self._cfg("reply.llm.reply_prompt", DEFAULT_LLM_REPLY) or DEFAULT_LLM_REPLY)
        prompt = self._render_template(prompt_tpl, pvals)
        try:
            timeout = min(float(self._cfg("reply.llm.timeout_sec", 60)), 15.0)
            text = await self._llmText(
                prompt,
                system_prompt=self._llm_system_prompt(),
                umo=umo,
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning(f"[早晚安~] LLM 回复生成失败: {exc}")
            text = ""
        return text or self._pick_template(kind, values)

    async def _send_greeting(self, plan: Any) -> bool:
        """主动发送一条问候；生成失败回退模板；结果写审计日志与持久化队列。"""
        trigger = str(getattr(plan, "trigger", "scheduled") or "scheduled")
        day = str(getattr(plan, "day", "") or self.store.day_key())
        force = bool(getattr(plan, "force", False))
        if not force:
            try:
                if self.store.has_sent(plan.scope, plan.rule, day):
                    plan.used = True
                    if trigger != "scheduled":
                        self.store.add_send_log(
                            plan.scope, plan.rule, day, trigger, "skipped",
                            attempt=max(1, int(getattr(plan, "attempts", 0)) + 1),
                            error="今日已发送",
                        )
                    return trigger == "scheduled"
            except Exception:
                pass
        text = ""
        rule_cfg = self.scheduler.rule_of(plan.rule) or {}
        try:
            prompt = self.scheduler.rule_prompt(plan.rule)
            text = await self._llmText(
                prompt,
                system_prompt=self._llm_system_prompt(),
                umo=plan.scope,
            )
        except Exception as exc:
            logger.warning(f"[早晚安~] 问候生成失败: {exc}")
            text = ""
        if not text:
            slot = str(rule_cfg.get("slot") or "")
            if slot == "evening":
                kind = "night"
            elif slot == "noon":
                kind = "noon"
            elif slot == "morning":
                kind = "morning"
            else:
                kind = "night" if (
                    plan.rule in ("晚安", "good night") or "晚" in plan.rule
                ) else "morning"
            values = self._template_values(kind)
            fb = str(rule_cfg.get("fallback") or "").strip()
            text = self._render_template(fb, values) if fb else self._pick_template(kind, values)
        ok = False
        error = ""
        attempt = max(1, int(getattr(plan, "attempts", 0)) + 1)
        started = time.time()
        sender = getattr(self.context, "send_message", None)
        if callable(sender):
            try:
                result = await sender(plan.scope, MessageChain().message(text))
                ok = result is not False
                if not ok:
                    error = "send_message 返回 False"
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
                logger.warning(f"[早晚安~] 主动发送失败 {plan.scope}: {error}")
        else:
            error = "宿主没有 send_message"
            logger.warning("[早晚安~] 宿主没有 send_message，无法主动发送")
        latency_ms = int((time.time() - started) * 1000)
        if ok:
            dedup = False
            try:
                dedup = self.scheduler.mark_sent(plan)
            except Exception as exc:
                logger.warning(f"[早晚安~] 发送成功但写去重失败: {exc}")
            try:
                self.store.add_send_log(
                    plan.scope, plan.rule, day, trigger, "success",
                    attempt=attempt, message=text, latency_ms=latency_ms,
                    provider=str(self._cfg("reply.llm.provider_id", "") or ""),
                )
            except Exception as exc:
                logger.warning(f"[早晚安~] 写发送日志失败: {exc}")
            try:
                self.store.mark_target_greeted(plan.scope)
            except Exception:
                pass
            if not dedup:
                logger.info(f"[早晚安~] {plan.rule} 今日已发送过 {plan.scope}，不再重复记录")
            return True
        try:
            self.store.add_send_log(
                plan.scope, plan.rule, day, trigger, "failed",
                attempt=attempt, error=error, message=text, latency_ms=latency_ms,
            )
        except Exception as exc:
            logger.warning(f"[早晚安~] 写失败日志失败: {exc}")
        try:
            self.store.mark_target_error(plan.scope, error)
        except Exception:
            pass
        self.scheduler.mark_failed(plan, error=error)
        return False

    # ── LLM ───────────────────────────────────────────────────────
    async def _llmText(self, prompt: str, system_prompt: str = "",
                       umo: Optional[str] = None,
                       timeout: Optional[float] = None) -> str:
        """取指定 Provider（llm_provider_id）或当前会话 Provider 生成文本。"""
        provider = None
        provider_id = str(self._cfg("reply.llm.provider_id", "") or "").strip()
        if provider_id:
            getter = getattr(self.context, "get_provider_by_id", None)
            if callable(getter):
                try:
                    provider = getter(provider_id)
                except Exception as exc:
                    logger.warning(f"[早晚安~] 找不到 Provider {provider_id}: {exc}")
        if provider is None:
            getter = getattr(self.context, "get_using_provider", None)
            if not callable(getter):
                return ""
            if umo:
                try:
                    provider = getter(umo)
                except Exception:
                    provider = None
            if provider is None:
                try:
                    provider = getter()
                except Exception:
                    provider = None
        if provider is None or not callable(getattr(provider, "text_chat", None)):
            return ""
        kwargs: Dict[str, Any] = {}
        if system_prompt:
            try:
                sig = inspect.signature(provider.text_chat)
                accepts = "system_prompt" in sig.parameters or any(
                    p.kind == p.VAR_KEYWORD for p in sig.parameters.values()
                )
            except Exception:
                accepts = False
            if accepts:
                kwargs["system_prompt"] = system_prompt
            else:
                prompt = f"{system_prompt}\n\n{prompt}"
        try:
            total = float(self._cfg("reply.llm.timeout_sec", 60))
        except Exception:
            total = 60.0
        if timeout is not None:
            total = min(total, float(timeout))
        resp = await asyncio.wait_for(
            provider.text_chat(prompt=prompt, **kwargs), timeout=max(1.0, total)
        )
        return _response_text(resp)

    # ── 早晚安事件识别 ────────────────────────────────────────────
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent) -> None:
        if not self._enabled():
            return
        if self._is_self_event(event):
            return
        text = str(getattr(event, "message_str", "") or "")
        if text.lstrip().startswith(("/", "／")):
            return
        self._touch_target(event)
        try:
            det = self.matcher.detect(text)
            if det.kind == "none":
                return
            scope, user = self._scope(event), self._user(event)
            if det.kind == "night":
                result = self.lifecycle.on_night(scope, user)
            else:
                result = self.lifecycle.on_morning(scope, user)
            # 主动问候后用户回的早晚安，与 event 记录的是同一套数据，无需额外桥接
            if result.action in ("opened", "closed", "auto_filled"):
                reply = await self._compose_reply(
                    det.kind, self._display_name(event, user), self._umo(event),
                    event=event, session=result.session,
                )
                if reply:
                    await event.send(MessageChain().message(reply))
        except Exception as exc:
            logger.warning(f"[早晚安~] 事件处理出错: {exc}")

    # ── 命令 ──────────────────────────────────────────────────────
    @filter.command("早晚安")
    async def cmd_help(self, event: AstrMessageEvent, arg: GreedyStr = ""):
        """早晚安~ 帮助与子命令入口"""
        sub = str(arg or "").strip()
        if sub:
            async for r in self._dispatch(event, sub):
                yield r
            return
        yield event.plain_result(self._help_text())

    @filter.command("za")
    async def cmd_help_short(self, event: AstrMessageEvent, arg: GreedyStr = ""):
        """早晚安~ 短别名，行为与 /早晚安 相同"""
        sub = str(arg or "").strip()
        if sub:
            async for r in self._dispatch(event, sub):
                yield r
            return
        yield event.plain_result(self._help_text())

    @filter.command("早晚安记")
    async def cmd_note(self, event: AstrMessageEvent, arg: GreedyStr = ""):
        """随手记一笔"""
        content = str(arg or "").strip()
        if not content:
            yield event.plain_result("用法：/早晚安记 今天想记的一句话")
            return
        if not self._note_allowed(event):
            yield event.plain_result("这个会话不在随手记白名单里（配置项 高级 → 随手记白名单）。")
            return
        row = self.store.add_note(self._scope(event), self._user(event), content)
        yield event.plain_result(f"记下了（{row['day_key']}）：{content}")

    def _note_allowed(self, event: Any) -> bool:
        raw = self._cfg("advanced.note_whitelist", [])
        items = [str(x).strip() for x in (raw or []) if str(x).strip()]
        if not items:
            return True
        umo = self._umo(event)
        return bool(umo and umo in items)

    @staticmethod
    def _parse_days(rest: str, default: int = 30) -> int:
        text = (rest or "").strip()
        if text.isdigit():
            return max(1, min(3650, int(text)))
        return default

    def _targets_text(self, page: int = 1, page_size: int = 15) -> str:
        rows = self.store.list_targets(limit=500)
        counts = self.store.target_counts()
        total = len(rows)
        page = max(1, int(page))
        start = (page - 1) * page_size
        lines = [
            f"发送目标 {counts['total']} 个（启用 {counts['enabled']}，群 {counts['groups']}，私聊 {counts['private']}）"
        ]
        if not rows:
            lines.append("还没有记录到会话。任意群或私聊发一条消息后会自动出现。")
            return "\n".join(lines)
        for idx, row in enumerate(rows[start:start + page_size], start=start + 1):
            kind = {"group": "群", "private": "私聊"}.get(str(row.get("scope_type")), "未知")
            state = "开" if row.get("enabled") else "关"
            try:
                last = datetime.fromtimestamp(float(row.get("last_seen") or 0), self.tz).strftime("%m-%d %H:%M")
            except Exception:
                last = "—"
            name = row.get("display_name") or row.get("user_id") or "-"
            lines.append(
                f"{idx}. [{state}] {kind} {name} · 消息 {row.get('message_count', 0)} · 最近 {last}\n"
                f"   {row.get('umo', '')}"
            )
        if total > start + page_size:
            lines.append(f"还有 {total - start - page_size} 个，用 /早晚安 目标 {page + 1} 翻页，或打开面板查看。")
        return "\n".join(lines)

    def diagnose(self) -> Dict[str, Any]:
        sender = getattr(self.context, "send_message", None)
        provider_ok = False
        try:
            getter = getattr(self.context, "get_using_provider", None)
            provider_ok = bool(callable(getter) and getter())
        except Exception:
            provider_ok = False
        data: Dict[str, Any] = {
            "version": self.version,
            "enabled": self._enabled(),
            "greeting_enabled": bool(self.scheduler.enabled),
            "auto_enabled": bool(self.scheduler.auto_enabled()),
            "targets": self.store.target_counts(),
            "outbox": self.store.outbox_counts(),
            "recent": self.store.send_log_counts(days=1),
            "send_message": callable(sender),
            "provider": provider_ok,
            "quiet_hours": self.scheduler.quiet_hours(),
            "daily_max_sends": self.scheduler.daily_max_sends(),
            "send_interval_ms": self.scheduler.send_interval_ms(),
            "next_greeting": self.scheduler.next_plan_text() if self.scheduler.enabled else "未开启",
            "last_errors": self.store.list_send_logs(status="failed", limit=5),
        }
        return data

    def diagnose_text(self) -> str:
        d = self.diagnose()
        t = d["targets"]
        o = d["outbox"]
        r = d["recent"]
        lines = [
            f"早晚安~ 诊断 v{d['version']}",
            f"插件总开关：{'开' if d['enabled'] else '关'}",
            f"定时问候：{'开' if d['greeting_enabled'] else '关'}（自动发现：{'开' if d['auto_enabled'] else '关'}）",
            f"目标：{t['total']}（启用 {t['enabled']}，群 {t['groups']}，私聊 {t['private']}）",
            f"下一条：{d['next_greeting']}",
            f"发送间隔：{d['send_interval_ms']}ms · 每日上限：{d['daily_max_sends'] or '不限'} · 静默时段：{d['quiet_hours'] or '未设置'}",
            f"宿主 send_message：{'可用' if d['send_message'] else '不可用'}",
            f"Provider：{'可用' if d['provider'] else '不可用'}",
            f"今日发送：成功 {r['success']} · 失败 {r['failed']} · 跳过 {r['skipped']}",
            f"队列：待发 {o['pending']} · 发送中 {o['sending']} · 失败 {o['failed']} · 已发 {o['sent']}",
        ]
        errors = d.get("last_errors") or []
        if errors:
            lines.append("最近失败：")
            for row in errors[:3]:
                lines.append(f"  {row.get('rule')} → {row.get('scope')} · {row.get('error') or '未知错误'}")
        return "\n".join(lines)

    def set_target_enabled(self, umo: str, enabled: bool) -> bool:
        umo = str(umo or "").strip()
        if not umo:
            return False
        changed = False
        try:
            changed = self.store.set_target_enabled(umo, enabled)
        except Exception:
            changed = False
        cur = [str(x).strip() for x in (self._cfg("greeting.whitelist", []) or []) if str(x).strip()]
        if enabled:
            if umo not in cur:
                cur.append(umo)
                changed = True
        else:
            if umo in cur:
                cur.remove(umo)
                changed = True
        self._cfg_set("greeting.whitelist", cur)
        if changed:
            self._save_config()
        try:
            self.scheduler.rebuild()
        except Exception:
            pass
        return changed

    async def _broadcast_greetings(self, kind: str, force: bool = False) -> Dict[str, int]:
        rule = "晚安" if kind == "night" else "早安"
        day = self.store.day_key()
        targets = self.scheduler.targets()
        result = {"total": len(targets), "sent": 0, "skipped": 0, "failed": 0}
        interval = self.scheduler.send_interval_ms()
        for umo in targets:
            if not force:
                try:
                    if self.store.has_sent(umo, rule, day):
                        result["skipped"] += 1
                        continue
                except Exception:
                    pass
            plan = m_greeting.Plan(
                scope=umo, rule=rule, fire_at=time.time(), window_end=0,
                day=day, trigger="manual", force=bool(force),
            )
            ok = await self._send_greeting(plan)
            if ok:
                result["sent"] += 1
            else:
                result["failed"] += 1
            if interval > 0:
                await asyncio.sleep(interval / 1000.0)
        return result

    def retry_failed(self) -> int:
        try:
            count = self.store.requeue_failed_outbox(day_key=self.store.day_key())
        except Exception:
            count = 0
        try:
            self.scheduler.rebuild()
        except Exception:
            pass
        return count

    async def _dispatch(self, event: AstrMessageEvent, sub: str):
        parts = sub.split()
        cmd = parts[0]
        rest = " ".join(parts[1:])
        if cmd in ("会话", "session"):
            yield event.plain_result("当前会话标识：\n" + self._umo(event))
        elif cmd in ("记", "note"):
            content = rest.strip()
            if not content:
                yield event.plain_result("用法：/早晚安记 今天想记的一句话")
                return
            if not self._note_allowed(event):
                yield event.plain_result("这个会话不在随手记白名单里（配置项 高级 → 随手记白名单）。")
                return
            row = self.store.add_note(self._scope(event), self._user(event), content)
            yield event.plain_result(f"记下了（{row['day_key']}）：{content}")
        elif cmd in ("状态", "status"):
            c = self.store.counts()
            next_text = (
                self.scheduler.next_plan_text() if self.scheduler.enabled else "未开启"
            )
            streak = self.store.streak(scope=self._scope(event))
            total_days = self.store.recorded_days(scope=self._scope(event))
            goal = self._goal_hours()
            goal_text = f"{self._fmt_hours(goal)}h" if goal > 0 else "未设置"
            yield event.plain_result(
                f"早晚安~ v{self.version}\n会话 {c['sessions']} 条 · 随手记 {c['notes']} 条\n"
                f"连续记录 {streak} 天 · 累计 {total_days} 天 · 睡眠目标 {goal_text}\n"
                f"时区：{self._tz_label()} · 日界线：{self._boundary_hour()} 点\n"
                f"定时问候：{'开' if self.scheduler.enabled else '关'}（{next_text}）\n"
                f"自动发现：{'开' if self.scheduler.auto_enabled() else '关'} · 目标 {self.store.target_counts()['enabled']} 个\n"
                f"回复模式：{self._cfg('reply.mode', 'static')}\n"
                f"联想探测：{'开（只读）' if self.linker.enabled else '关'}"
            )
        elif cmd in ("统计", "stats"):
            days = self._parse_days(rest)
            s = self.store.stats(days=days, scope=self._scope(event))
            lines = [f"近 {days} 天闭合 {s['closed']} 次 · 平均睡眠 {s['avg_sleep_hours']}h"]
            goal = self._goal_hours()
            if goal > 0:
                diff = float(s["avg_sleep_hours"] or 0) - goal
                lines.append(
                    f"  睡眠目标 {self._fmt_hours(goal)}h · 平均相差 {diff:+.1f}h"
                )
            if not s["closed"]:
                lines.append("  还没有闭合的作息记录")
            for u in s["top_users"][:5]:
                lines.append(f"  {u['user_id']}: {u['count']} 次")
            yield event.plain_result("\n".join(lines))
        elif cmd in ("分析", "analysis"):
            days = self._parse_days(rest)
            s = self.store.stats(days=days, scope=self._scope(event))
            yield event.plain_result(await self._analysis_text(s, days, self._umo(event)))
        elif cmd in ("开启", "on"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            yield event.plain_result(self._toggle_whitelist(event, True))
        elif cmd in ("关闭", "off"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            yield event.plain_result(self._toggle_whitelist(event, False))
        elif cmd in ("目标", "targets"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            page = int(rest) if rest.strip().isdigit() else 1
            yield event.plain_result(self._targets_text(page))
        elif cmd in ("广播", "broadcast"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            kind = "night" if "晚" in rest else "morning"
            force = "强制" in rest
            confirmed = "确认" in rest
            targets = self.scheduler.targets()
            label = "晚安" if kind == "night" else "早安"
            if not targets:
                yield event.plain_result("没有可发送的目标。先在群里或私聊里说句话，让插件记录会话。")
                return
            if not confirmed:
                yield event.plain_result(
                    f"将向 {len(targets)} 个目标发送{label}（今日已发过的默认跳过"
                    f"{'，已选择强制重发' if force else ''}）。\n"
                    f"回复 /早晚安 广播 {'晚' if kind == 'night' else '早'} 确认 执行。"
                )
                return
            result = await self._broadcast_greetings(kind, force=force)
            yield event.plain_result(
                f"广播完成：目标 {result['total']} · 成功 {result['sent']} · "
                f"跳过 {result['skipped']} · 失败 {result['failed']}"
            )
        elif cmd in ("发送记录", "sendlogs", "logs"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            days = self._parse_days(rest, default=1)
            logs = self.store.list_send_logs(days=days, limit=20)
            counts = self.store.send_log_counts(days=days)
            if not logs:
                yield event.plain_result(f"近 {days} 天没有发送记录。")
                return
            lines = [
                f"近 {days} 天发送：成功 {counts['success']} · 失败 {counts['failed']} · 跳过 {counts['skipped']}"
            ]
            for row in logs:
                try:
                    when = datetime.fromtimestamp(float(row.get("created_at") or 0), self.tz).strftime("%m-%d %H:%M")
                except Exception:
                    when = "—"
                state = {"success": "成功", "failed": "失败", "skipped": "跳过"}.get(
                    str(row.get("status")), str(row.get("status"))
                )
                line = f"  {when} {state} {row.get('rule')} → {row.get('scope')}"
                if row.get("error"):
                    line += f" · {row.get('error')}"
                lines.append(line)
            yield event.plain_result("\n".join(lines))
        elif cmd in ("诊断", "diagnose", "doctor"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            yield event.plain_result(self.diagnose_text())
        elif cmd in ("重试", "retry"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            count = self.retry_failed()
            yield event.plain_result(f"已把 {count} 条失败任务放回队列。")
        elif cmd in ("年轮卡", "capsule"):
            now = datetime.now(self.tz) if self.tz else datetime.now()
            c = self.store.monthly_capsule(now.year, now.month, scope=self._scope(event))
            streak = self.store.streak(scope=self._scope(event))
            yield event.plain_result(
                f"◈ {now.year}年{now.month}月 生活年轮卡\n"
                f"活跃 {c['active_days']} 天 · 早晚安 {c['sessions']} 次 · "
                f"随手记 {c['notes']} 条 · 总记录值 {c['score']}\n"
                f"连续记录 {streak} 天"
            )
        elif cmd in ("记录", "history", "record"):
            days = self._parse_days(rest, default=7)
            rows = self.store.daily_summary(days=days, scope=self._scope(event))
            if not rows:
                yield event.plain_result(f"近 {days} 天还没有记录。")
                return
            lines = [f"近 {days} 天记录："]
            for row in rows[:days]:
                avg = row.get("avg_sleep_hours")
                sleep = f"{self._fmt_hours(avg)}h" if avg is not None else "—"
                lines.append(
                    f"  {row['day']} · 早晚安 {row['sessions']} 次 · "
                    f"平均睡眠 {sleep} · 随手记 {row['notes']} 条"
                )
            lines.append(f"连续记录 {self.store.streak(scope=self._scope(event))} 天")
            yield event.plain_result("\n".join(lines))
        elif cmd in ("修正", "fix"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            args = rest.split()
            if len(args) != 2 or not args[0].isdigit():
                yield event.plain_result("用法：/早晚安 修正 <会话ID> <睡眠小时>，如 /早晚安 修正 12 7.5")
                return
            try:
                sid = int(args[0])
                hours = float(args[1])
            except ValueError:
                yield event.plain_result("会话ID 与睡眠小时必须是数字")
                return
            if not 0 <= hours <= 48:
                yield event.plain_result("睡眠小时需在 0 到 48 之间")
                return
            row = self.store.get_session(sid)
            if not row:
                yield event.plain_result(f"找不到会话 #{sid}")
                return
            updates: Dict[str, Any] = {"sleep_hours": round(hours, 2), "state": "closed"}
            if row.get("morning_at") is None:
                night = row.get("night_at")
                updates["morning_at"] = (
                    float(night) + hours * 3600.0 if night else time.time()
                )
            updated = self.store.set_session(sid, **updates)
            if not updated:
                yield event.plain_result(f"修正会话 #{sid} 失败")
                return
            yield event.plain_result(f"已修正会话 #{sid}：睡眠 {updated['sleep_hours']}h")
        elif cmd in ("删除会话", "delsession"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            if not rest.strip().isdigit():
                yield event.plain_result("用法：/早晚安 删除会话 <会话ID>")
                return
            ok = self.store.delete_session(int(rest.strip()))
            yield event.plain_result(f"已删除会话 #{rest.strip()}" if ok else "找不到该会话")
        elif cmd in ("删除记录", "delnote"):
            if not self._is_admin(event):
                yield event.plain_result("需要管理员权限")
                return
            if not rest.strip().isdigit():
                yield event.plain_result("用法：/早晚安 删除记录 <记录ID>")
                return
            ok = self.store.delete_note(int(rest.strip()))
            yield event.plain_result(f"已删除记录 #{rest.strip()}" if ok else "找不到该记录")
        elif cmd in ("测试", "test"):
            kind = "night" if "晚" in rest else "morning"
            text = await self._compose_reply(
                kind, self._display_name(event, self._user(event)), self._umo(event),
                event=event,
            )
            yield event.plain_result(text or "（空回复）")
        else:
            yield event.plain_result("未知子命令。发送 /早晚安 查看帮助。")

    def _toggle_whitelist(self, event: Any, add: bool) -> str:
        umo = self._umo(event)
        if not umo:
            return "拿不到会话标识，无法加入白名单"
        cur = [
            str(x).strip() for x in (self._cfg("greeting.whitelist", []) or [])
            if str(x).strip()
        ]
        changed = False
        if add:
            if umo not in cur:
                cur.append(umo)
                changed = True
            info = self._target_info(event)
            if info:
                try:
                    self.store.touch_target(**info)
                except Exception:
                    pass
            try:
                if self.store.get_target(umo):
                    changed = self.store.set_target_enabled(umo, True) or changed
            except Exception:
                pass
            if not bool(self._cfg("greeting.enabled", False)):
                self._cfg_set("greeting.enabled", True)
                changed = True
        else:
            if umo in cur:
                cur.remove(umo)
                changed = True
            try:
                if self.store.get_target(umo):
                    changed = self.store.set_target_enabled(umo, False) or changed
            except Exception:
                pass
        self._cfg_set("greeting.whitelist", cur)
        if changed:
            self._save_config()
        self.scheduler.rebuild()
        return f"已{'加入' if add else '移出'}问候白名单{'并开启定时问候' if add else '并关闭该目标'}：{umo}"

    async def _analysis_text(self, stats: Dict[str, Any], days: int,
                             umo: Optional[str] = None) -> str:
        goal = self._goal_hours()
        avg = float(stats.get("avg_sleep_hours") or 0)
        fallback = (f"近 {days} 天你记录了 {stats['closed']} 次完整作息，"
                    f"平均睡眠 {avg} 小时。")
        if goal > 0:
            fallback += f"睡眠目标是 {self._fmt_hours(goal)} 小时，平均相差 {avg - goal:+.1f} 小时。"
        fallback += "继续保持就好~"
        if not self._use_llm_now():
            return fallback
        try:
            goal_hours = self._fmt_hours(goal) if goal > 0 else "未设置"
            pvals = {
                "days": days,
                "closed": stats.get("closed", 0),
                "avg_sleep_hours": avg,
                "goal_hours": goal_hours,
                "top_users": stats.get("top_users", [])[:3],
            }
            prompt_tpl = str(
                self._cfg("reply.llm.analysis_prompt", DEFAULT_LLM_ANALYSIS)
                or DEFAULT_LLM_ANALYSIS
            )
            prompt = self._render_template(prompt_tpl, pvals)
            return await self._llmText(
                prompt, system_prompt=self._llm_system_prompt(), umo=umo
            ) or fallback
        except Exception as exc:
            logger.warning(f"[早晚安~] 统计分析失败: {exc}")
            return fallback

    def _help_text(self) -> str:
        return (
            "早晚安~ · 生活年轮\n"
            "  /早晚安记 <内容>   随手记一笔（也可 /早晚安 记 <内容>）\n"
            "  /早晚安 会话        查看当前会话标识\n"
            "  /早晚安 状态        插件状态\n"
            "  /早晚安 统计 [天]   作息统计（默认30天）\n"
            "  /早晚安 分析 [天]   LLM 个性化分析\n"
            "  /早晚安 记录 [天]   最近 N 天每日摘要（默认7天）\n"
            "  /早晚安 年轮卡      本月生活年轮卡\n"
            "  /早晚安 开启|关闭   管理员：加入/移出问候白名单并开关当前目标\n"
            "  /早晚安 目标 [页]   管理员：查看自动发现的发送目标\n"
            "  /早晚安 广播 早|晚 [强制] 管理员：向全部目标群发（需再发 确认）\n"
            "  /早晚安 发送记录 [天]     管理员：查看发送成功/失败记录\n"
            "  /早晚安 诊断        管理员：检查开关、目标、Provider 和队列\n"
            "  /早晚安 重试        管理员：把今日失败任务放回队列\n"
            "  /早晚安 修正 <ID> <小时>   管理员：修正会话睡眠时长\n"
            "  /早晚安 删除会话 <ID>      管理员：删除一条会话\n"
            "  /早晚安 删除记录 <ID>      管理员：删除一条随手记\n"
            "  /早晚安 测试 早|晚  试发一条问候\n"
            "别名：/za\n"
            "面板：AstrBot → 插件 → 早晚安~ → 面板（黑灰毛玻璃）"
        )