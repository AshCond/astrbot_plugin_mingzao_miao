"""面板 HTTP 接口：面板数据读取 + 受控写入（随手记 / 会话修正）。

所有写入口都要求 `panel_token`（若配置了）；只写本插件自己的 SQLite。
联想接口只读。所有接口都不触碰记忆插件。

路由以插件名开头注册为 <plugin_name>/panel/<sub>，宿主 4.30 的
/api/v1/plugins/extensions/<plugin_name>/panel/<sub> 与面板 bridge 的
apiGet/apiPost("panel/<sub>") 都匹配这一前缀。
"""
from __future__ import annotations

import hmac
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from astrbot.api.web import json_response as _json_response
except Exception:
    _json_response = None
try:
    from astrbot.api.web import request as _web_request
except Exception:
    _web_request = None

PLUGIN_NAME = "astrbot_plugin_mingzao_miao"
SESSION_STATES = ("open", "closed", "abandoned")

RECOMMEND = [
    {"name": "关系档案", "category": "关系", "why": "说一句「设置关系 恋人」，下一句她就按这个关系说话。和生活年轮按人分记录的思路互补。"},
    {"name": "指令速查手册", "category": "工具", "why": "一条指令把机器人会的一切画成一张图鉴，群里一发就有。适合把早晚安~ 的用法也收进去。"},
    {"name": "上下文闹钟", "category": "定时", "why": "到点注入上下文、过点自动撤下。和早晚安~ 的主动问候搭配，可做早晚的临时提醒。"},
    {"name": "拟人生活伴侣 Pro", "category": "陪伴", "why": "身体、日程、情绪随时间起伏。早晚安~ 记作息，它负责当下表现，两者拼成完整的一天。"},
    {"name": "我会牢牢记住你", "category": "记忆", "why": "长期记忆中枢。开启面板的只读联想后可看它是否安装；早晚安~ 不写它、不污染它。"},
    {"name": "LivingMemory", "category": "记忆", "why": "带生命周期的长期记忆。同样只在联想里显示安装状态，绝不读写它的库。"},
    {"name": "astr接力", "category": "运维", "why": "按配置文件轮换模型，带 3 秒开屏与 CSV 对账。早晚安~ 的面板风格与它一致，可一起部署。"},
    {"name": "GitHub仓库卡片", "category": "工具", "why": "发个仓库链接出卡片。适合在群里分享早晚安~ 的年轮卡或版本更新。"},
]


class PanelApi:
    def __init__(self, plugin: Any, logger: Any = None) -> None:
        self.plugin = plugin
        self.log = logger
        self.web_dir = Path(__file__).resolve().parent.parent / "views" / "panel"
        self._registered: List[str] = []

    @property
    def plugin_name(self) -> str:
        return getattr(self.plugin, "plugin_name", PLUGIN_NAME)

    def routes(self) -> List[Tuple[str, str, List[str]]]:
        return [
            ("h_page", "page", ["GET"]),
            ("h_style", "style.css", ["GET"]),
            ("h_js", "panel.js", ["GET"]),
            ("h_overview", "overview", ["GET"]),
            ("h_notes", "notes", ["GET"]),
            ("h_sessions", "sessions", ["GET"]),
            ("h_stats", "stats", ["GET"]),
            ("h_heatmap", "heatmap", ["GET"]),
            ("h_capsule", "capsule", ["GET"]),
            ("h_linker", "linker", ["GET"]),
            ("h_recommend", "recommend", ["GET"]),
            ("h_note_add", "note/add", ["POST"]),
            ("h_note_delete", "note/delete", ["POST"]),
            ("h_session_update", "session/update", ["POST"]),
            ("h_session_delete", "session/delete", ["POST"]),
        ]

    def register(self, context: Any) -> List[str]:
        register = getattr(context, "register_web_api", None)
        if not callable(register):
            if self.log:
                self.log.info("[早晚安~] 宿主没有 register_web_api，面板接口未注册")
            return []
        done: List[str] = []
        for name, sub, methods in self.routes():
            handler = getattr(self, name, None)
            if handler is None:
                continue
            route = f"{self.plugin_name}/panel/{sub}"
            try:
                register(route, self._guard(handler), methods, f"早晚安~ 面板: {sub}")
                done.append(sub)
            except Exception as exc:
                if self.log:
                    self.log.warning(f"[早晚安~] 注册面板 {sub} 失败: {exc}")
        self._registered = done
        return done

    def _guard(self, handler: Any) -> Any:
        api = self

        async def guarded(*args: Any, **kwargs: Any) -> Any:
            try:
                return await handler(*args, **kwargs)
            except Exception as exc:
                if api.log:
                    api.log.warning(
                        f"[早晚安~] 面板接口 {getattr(handler, '__name__', '?')} 出错: {exc}"
                    )
                return api._fail(f"内部错误：{exc}", 500)

        guarded.__mz_owner__ = self  # type: ignore[attr-defined]
        return guarded

    def unregister(self, context: Any) -> int:
        """停用插件时尽量摘掉本实例注册的路由，避免旧 handler 残留。"""
        removed = 0
        for name in ("unregister_web_api", "remove_web_api", "unregister_route"):
            remover = getattr(context, name, None)
            if callable(remover):
                for sub in self._registered:
                    try:
                        remover(f"{self.plugin_name}/panel/{sub}")
                        removed += 1
                    except Exception:
                        pass
                break
        apis = getattr(context, "registered_web_apis", None)
        if isinstance(apis, list):
            keep = []
            for item in apis:
                route = item[0] if isinstance(item, (tuple, list)) and len(item) >= 2 else None
                handler = item[1] if isinstance(item, (tuple, list)) and len(item) >= 2 else None
                owner = getattr(handler, "__mz_owner__", None)
                mine = owner is self
                legacy = owner is None and bool(route) and str(route).strip("/").startswith(
                    f"{self.plugin_name}/panel/"
                )
                if mine or legacy:
                    removed += 1
                    continue
                keep.append(item)
            if len(keep) != len(apis):
                try:
                    apis[:] = keep
                except Exception:
                    pass
        self._registered = []
        return removed

    def _ok(self, data: Any = None, **extra: Any) -> Any:
        body: Dict[str, Any] = {"ok": True}
        if data is not None:
            body["data"] = data
        body.update(extra)
        return self._respond(body)

    def _fail(self, message: str, code: int = 400) -> Any:
        return self._respond({"ok": False, "error": str(message), "code": code}, code)

    def _respond(self, payload: Any, code: int = 200) -> Any:
        if _json_response is not None:
            try:
                return _json_response(payload, status_code=code)
            except TypeError:
                return _json_response(payload)
        return payload

    @staticmethod
    def _arg(name: str, default: str = "") -> str:
        if _web_request is None:
            return default
        try:
            return str(_web_request.args.get(name, default))
        except Exception:
            try:
                return str(_web_request.query.get(name, default))
            except Exception:
                return default

    def _int_arg(self, name: str, default: int, lo: int, hi: int) -> int:
        raw = self._arg(name, "")
        try:
            value = int(str(raw).strip()) if str(raw).strip() else default
        except Exception:
            value = default
        return max(lo, min(hi, value))

    def _filters(self) -> Tuple[Optional[str], Optional[str]]:
        scope = self._arg("scope", "").strip() or None
        user = self._arg("user_id", "").strip() or None
        return scope, user

    async def _body(self) -> Dict[str, Any]:
        if _web_request is None:
            return {}
        try:
            data = await _web_request.get_json(silent=True)
        except Exception:
            try:
                data = await _web_request.json(default={})
            except Exception:
                return {}
        return data if isinstance(data, dict) else {}

    def _check_token(self, body: Optional[Dict[str, Any]] = None) -> bool:
        token = str((getattr(self.plugin, "config", {}) or {}).get("panel_token", "") or "").strip()
        if not token:
            return True
        given = ""
        if _web_request is not None:
            try:
                given = str(_web_request.headers.get("X-Panel-Token", "") or "")
            except Exception:
                given = ""
        if not given:
            given = self._arg("token", "")
        if not given and body:
            given = str(body.get("token", "") or "")
        try:
            return bool(given) and hmac.compare_digest(
                given.strip().encode("utf-8"), token.encode("utf-8")
            )
        except Exception:
            return False

    def _store(self):
        return getattr(self.plugin, "store", None)

    # ── 静态页面 ──────────────────────────────────────────────────
    def _file(self, filename: str, media: str) -> Any:
        path = self.web_dir / filename
        if not path.exists():
            return self._fail(f"找不到面板文件 {filename}", 404)
        try:
            from starlette.responses import Response as _Resp
            return _Resp(content=path.read_bytes(), media_type=media)
        except Exception:
            return path.read_text(encoding="utf-8")

    async def h_page(self, *a: Any, **k: Any) -> Any:
        return self._file("index.html", "text/html; charset=utf-8")

    async def h_style(self, *a: Any, **k: Any) -> Any:
        return self._file("style.css", "text/css; charset=utf-8")

    async def h_js(self, *a: Any, **k: Any) -> Any:
        return self._file("panel.js", "application/javascript; charset=utf-8")

    # ── 数据 ──────────────────────────────────────────────────────
    async def h_overview(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        data: Dict[str, Any] = {
            "version": getattr(self.plugin, "version", "0.2.0"),
            "server_time": time.time(),
        }
        if store:
            data.update(store.overview())
            try:
                data["streak"] = store.streak()
                data["recorded_days"] = store.recorded_days()
            except Exception:
                pass
        goal_fn = getattr(self.plugin, "_goal_hours", None)
        if callable(goal_fn):
            try:
                data["sleep_goal_hours"] = goal_fn()
            except Exception:
                data["sleep_goal_hours"] = 0
        scheduler = getattr(self.plugin, "scheduler", None)
        if scheduler is not None:
            data["greeting_enabled"] = bool(scheduler.enabled)
            try:
                data["next_greeting"] = (
                    scheduler.next_plan_text() if scheduler.enabled else ""
                )
            except Exception:
                data["next_greeting"] = ""
        return self._ok(data)

    async def h_notes(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        limit = self._int_arg("limit", 100, 1, 500)
        scope, user = self._filters()
        day = self._arg("day", "").strip() or None
        rows = store.list_notes(scope=scope, user_id=user, day=day, limit=limit) if store else []
        return self._ok({"notes": rows})

    async def h_sessions(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        limit = self._int_arg("limit", 50, 1, 500)
        scope, user = self._filters()
        state = self._arg("state", "").strip() or None
        if state and state not in SESSION_STATES:
            return self._fail("state 只能是 open / closed / abandoned")
        rows = store.list_sessions(
            scope=scope, user_id=user, state=state, limit=limit
        ) if store else []
        return self._ok({"sessions": rows})

    async def h_stats(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        days = self._int_arg("days", 30, 1, 3650)
        scope, user = self._filters()
        return self._ok(
            store.stats(days=days, scope=scope, user_id=user) if store else {}
        )

    async def h_heatmap(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        scope, user = self._filters()
        raw_year = self._arg("year", "").strip()
        raw_month = self._arg("month", "").strip()
        if raw_year or raw_month:
            try:
                year, month = int(raw_year), int(raw_month)
            except Exception:
                return self._fail("year/month 参数错误")
            if not 1970 <= year <= 9999 or not 1 <= month <= 12:
                return self._fail("year/month 参数错误")
            rows = store.heatmap(
                scope=scope, user_id=user, year=year, month=month
            ) if store else []
        else:
            days = self._int_arg("days", 365, 1, 3650)
            rows = store.heatmap(days=days, scope=scope, user_id=user) if store else []
        return self._ok({"days": rows})

    async def h_capsule(self, *a: Any, **k: Any) -> Any:
        store = self._store()
        try:
            year = int(self._arg("year", "0"))
            month = int(self._arg("month", "0"))
        except ValueError:
            return self._fail("year/month 参数错误")
        if not year or not month:
            return self._fail("需要 year 与 month 参数")
        if not 1970 <= year <= 9999 or not 1 <= month <= 12:
            return self._fail("year/month 参数错误")
        scope, user = self._filters()
        data = store.monthly_capsule(year, month, scope=scope, user_id=user) if store else {}
        return self._ok(data)

    async def h_linker(self, *a: Any, **k: Any) -> Any:
        linker = getattr(self.plugin, "linker", None)
        return self._ok(linker.probe() if linker else {"enabled": False, "items": []})

    async def h_recommend(self, *a: Any, **k: Any) -> Any:
        return self._ok({"items": RECOMMEND})

    async def h_note_add(self, *a: Any, **k: Any) -> Any:
        body = await self._body()
        if not self._check_token(body):
            return self._fail("口令错误（配置项 panel_token）", 401)
        content = str(body.get("content", "") or "").strip()
        if not content:
            return self._fail("内容不能为空")
        store = self._store()
        if not store:
            return self._fail("存储未就绪")
        row = store.add_note(
            scope=str(body.get("scope", "") or "global"),
            user_id=str(body.get("user_id", "") or ""),
            content=content,
            mood=str(body.get("mood", "") or ""),
        )
        return self._ok(row)

    async def h_note_delete(self, *a: Any, **k: Any) -> Any:
        body = await self._body()
        if not self._check_token(body):
            return self._fail("口令错误（配置项 panel_token）", 401)
        try:
            nid = int(body.get("id"))
        except Exception:
            return self._fail("缺少有效的记录 id")
        store = self._store()
        if not store:
            return self._fail("存储未就绪")
        if not store.delete_note(nid):
            return self._fail(f"找不到记录 #{nid}", 404)
        return self._ok({"deleted": nid})

    async def h_session_update(self, *a: Any, **k: Any) -> Any:
        body = await self._body()
        if not self._check_token(body):
            return self._fail("口令错误（配置项 panel_token）", 401)
        try:
            sid = int(body.get("id"))
        except Exception:
            return self._fail("缺少有效的会话 id")
        store = self._store()
        if not store:
            return self._fail("存储未就绪")
        row = store.get_session(sid)
        if not row:
            return self._fail(f"找不到会话 #{sid}", 404)
        updates: Dict[str, Any] = {}
        if "sleep_hours" in body and body.get("sleep_hours") not in (None, ""):
            try:
                hours = float(body.get("sleep_hours"))
            except Exception:
                return self._fail("sleep_hours 必须是数字")
            if not 0 <= hours <= 48:
                return self._fail("睡眠小时需在 0 到 48 之间")
            updates["sleep_hours"] = round(hours, 2)
        state = body.get("state")
        if state not in (None, ""):
            if state not in SESSION_STATES:
                return self._fail("state 只能是 open / closed / abandoned")
            updates["state"] = state
        elif "sleep_hours" in updates:
            updates["state"] = "closed"
        for key in ("night_at", "morning_at"):
            if key in body:
                val = body.get(key)
                if val in (None, ""):
                    updates[key] = None
                else:
                    try:
                        updates[key] = float(val)
                    except Exception:
                        return self._fail(f"{key} 必须是时间戳或空")
        if not updates:
            return self._fail("没有可更新的字段")
        if updates.get("state") == "open":
            updates["morning_at"] = None
            updates["sleep_hours"] = None
        elif updates.get("state") == "closed" and "morning_at" not in updates:
            morning = row.get("morning_at")
            if morning is None:
                night = updates.get("night_at", row.get("night_at"))
                hours = updates.get("sleep_hours", row.get("sleep_hours"))
                if night is not None and hours is not None:
                    updates["morning_at"] = float(night) + float(hours) * 3600.0
                elif night is not None:
                    updates["morning_at"] = time.time()
                else:
                    updates["morning_at"] = time.time()
        updated = store.set_session(sid, **updates)
        if not updated:
            return self._fail(f"更新会话 #{sid} 失败", 500)
        return self._ok(updated)

    async def h_session_delete(self, *a: Any, **k: Any) -> Any:
        body = await self._body()
        if not self._check_token(body):
            return self._fail("口令错误（配置项 panel_token）", 401)
        try:
            sid = int(body.get("id"))
        except Exception:
            return self._fail("缺少有效的会话 id")
        store = self._store()
        if not store:
            return self._fail("存储未就绪")
        if not store.delete_session(sid):
            return self._fail(f"找不到会话 #{sid}", 404)
        return self._ok({"deleted": sid})
