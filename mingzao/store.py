"""早晚安~ 独立生活记录存储。

红线：本模块只用 Python 标准库 sqlite3，连接只指向本插件自己的 DB 文件。
绝不 import 任何记忆插件，绝不打开它们的库，绝不调用任何外部记忆写入桥接。
没有记忆插件时本模块照常工作。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_NAME = "mingzao_miao.db"


def _now() -> float:
    return time.time()


def _day_key(ts: float, boundary_hour: int = 4, tz: Optional[tzinfo] = None) -> str:
    """按统计日界线计算日期键 YYYY-MM-DD。tz 为空时用运行环境本地时区。"""
    dt = datetime.fromtimestamp(ts, tz) if tz is not None else datetime.fromtimestamp(ts)
    if dt.hour < boundary_hour:
        dt -= timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


class LifeStore:
    """生活记录本 + 早晚安会话 + 随手记 + 时光胶囊，全部落在自己的 DB。"""

    def __init__(self, data_dir: Path, boundary_hour: int = 4,
                 tz: Optional[tzinfo] = None) -> None:
        self.data_dir = Path(data_dir)
        self.boundary_hour = int(boundary_hour)
        self.tz = tz
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / DB_NAME
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    @contextmanager
    def _open(self):
        """每次操作真正关闭连接，避免 Windows 下 WAL 文件被占用。"""
        conn = self._connect()
        try:
            with closing(conn):
                with conn:
                    yield conn
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _init_db(self) -> None:
        with self._lock, self._open() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    night_at REAL,
                    morning_at REAL,
                    day_key TEXT NOT NULL,
                    state TEXT NOT NULL,
                    sleep_hours REAL,
                    source TEXT NOT NULL DEFAULT 'event',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_scope_day
                    ON sessions(scope, day_key);
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    mood TEXT NOT NULL DEFAULT '',
                    day_key TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_notes_scope_day
                    ON notes(scope, day_key);
                CREATE TABLE IF NOT EXISTS sends (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    day_key TEXT NOT NULL,
                    sent_at REAL NOT NULL,
                    UNIQUE(scope, rule, day_key)
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS targets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    umo TEXT NOT NULL UNIQUE,
                    platform TEXT NOT NULL DEFAULT '',
                    scope_type TEXT NOT NULL DEFAULT 'unknown',
                    group_id TEXT NOT NULL DEFAULT '',
                    user_id TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'discovered',
                    last_greet_at REAL,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_targets_last_seen
                    ON targets(last_seen);
                CREATE TABLE IF NOT EXISTS send_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    day_key TEXT NOT NULL,
                    trigger TEXT NOT NULL DEFAULT 'scheduled',
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    error TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    latency_ms INTEGER,
                    provider TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    sent_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_send_logs_created
                    ON send_logs(created_at);
                CREATE INDEX IF NOT EXISTS idx_send_logs_scope_day
                    ON send_logs(scope, day_key);
                CREATE TABLE IF NOT EXISTS greeting_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    day_key TEXT NOT NULL,
                    trigger TEXT NOT NULL DEFAULT 'scheduled',
                    fire_at REAL NOT NULL,
                    window_end REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    sent_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_status
                    ON greeting_outbox(status, next_retry_at);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_scheduled_unique
                    ON greeting_outbox(scope, rule, day_key)
                    WHERE trigger='scheduled';
                """
            )

    # ── 元信息 ──────────────────────────────────────────────────────
    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock, self._open() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._open() as conn:
            conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    # ── 会话 ────────────────────────────────────────────────────────
    def day_key(self, ts: Optional[float] = None) -> str:
        return _day_key(_now() if ts is None else ts, self.boundary_hour, self.tz)

    def open_night(self, scope: str, user_id: str, ts: Optional[float] = None,
                   new_session: bool = False) -> Dict[str, Any]:
        """晚安：创建或更新进行中会话。new_session=True 时无视已有会话另起一条。"""
        ts = _now() if ts is None else ts
        day = self.day_key(ts)
        with self._lock, self._open() as conn:
            row = None
            if not new_session:
                row = conn.execute(
                    "SELECT * FROM sessions WHERE scope=? AND user_id=? AND day_key=? "
                    "AND state='open' ORDER BY id DESC LIMIT 1",
                    (scope, user_id, day),
                ).fetchone()
            if row:
                conn.execute(
                    "UPDATE sessions SET night_at=?, updated_at=? WHERE id=?",
                    (ts, ts, row["id"]),
                )
                sid = row["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO sessions(scope,user_id,night_at,morning_at,day_key,state,"
                    "sleep_hours,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (scope, user_id, ts, None, day, "open", None, "event", ts, ts),
                )
                sid = cur.lastrowid
            return dict(conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())

    def close_with_morning(
        self, scope: str, user_id: str, ts: Optional[float] = None,
        hours: float = 7.5, orphan_policy: str = "warn_only",
        max_open_hours: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """早安：闭合最近的 open 会话。没有 open 会话时按策略处理。

        超过 max_open_hours 的进行中会话先记为 abandoned，不再算出离谱的睡眠时长，
        然后按孤立早安策略处理。返回闭合后的会话字典；warn_only 且无可用会话时返回 None。
        """
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE scope=? AND user_id=? AND state='open' "
                "ORDER BY night_at DESC LIMIT 1",
                (scope, user_id),
            ).fetchone()
            if row:
                night = float(row["night_at"] or ts)
                sleep_hours = round(max(0.0, (ts - night) / 3600.0), 2)
                if max_open_hours and max_open_hours > 0 and sleep_hours > max_open_hours:
                    conn.execute(
                        "UPDATE sessions SET state='abandoned', updated_at=? WHERE id=?",
                        (ts, row["id"]),
                    )
                    row = None
                else:
                    conn.execute(
                        "UPDATE sessions SET morning_at=?, state='closed', sleep_hours=?, updated_at=? "
                        "WHERE id=?",
                        (ts, sleep_hours, ts, row["id"]),
                    )
                    return dict(conn.execute("SELECT * FROM sessions WHERE id=?", (row["id"],)).fetchone())
            if orphan_policy == "create_closed_session":
                night = ts - float(hours) * 3600.0
                prev_day = self.day_key(night)
                cur = conn.execute(
                    "INSERT INTO sessions(scope,user_id,night_at,morning_at,day_key,state,"
                    "sleep_hours,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (scope, user_id, night, ts, prev_day, "closed", float(hours), "auto_fill", ts, ts),
                )
                return dict(conn.execute("SELECT * FROM sessions WHERE id=?", (cur.lastrowid,)).fetchone())
            return None

    def mark_abandoned(self, scope: str, user_id: str, max_hours: int,
                       ts: Optional[float] = None) -> int:
        """把某个会话里超时的 open 标记为 abandoned，返回处理条数。"""
        ts = _now() if ts is None else ts
        cutoff = ts - float(max_hours) * 3600.0
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE sessions SET state='abandoned', updated_at=? "
                "WHERE scope=? AND user_id=? AND state='open' AND night_at < ?",
                (ts, scope, user_id, cutoff),
            )
            return cur.rowcount

    def sweep_abandoned(self, max_hours: int, ts: Optional[float] = None) -> int:
        """全局巡检：把所有超过阈值的 open 会话标记为 abandoned，返回处理条数。"""
        ts = _now() if ts is None else ts
        cutoff = ts - float(max_hours) * 3600.0
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE sessions SET state='abandoned', updated_at=? "
                "WHERE state='open' AND night_at < ?",
                (ts, cutoff),
            )
            return cur.rowcount

    def get_session(self, sid: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._open() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id=?", (int(sid),)).fetchone()
            return dict(row) if row else None

    def set_session(self, sid: int, **fields: Any) -> Optional[Dict[str, Any]]:
        """修正会话字段（管理员）。仅允许白名单列。"""
        allowed = {"night_at", "morning_at", "day_key", "state", "sleep_hours", "source"}
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return None
        with self._lock, self._open() as conn:
            cur = conn.execute(
                f"UPDATE sessions SET {', '.join(sets)}, updated_at=? WHERE id=?",
                [*vals, _now(), int(sid)],
            )
            if cur.rowcount <= 0:
                return None
            row = conn.execute("SELECT * FROM sessions WHERE id=?", (int(sid),)).fetchone()
            return dict(row) if row else None

    def delete_session(self, sid: int) -> bool:
        with self._lock, self._open() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (int(sid),))
            return cur.rowcount > 0

    def list_sessions(self, scope: Optional[str] = None, user_id: Optional[str] = None,
                      state: Optional[str] = None, limit: int = 50,
                      day: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM sessions WHERE 1=1", []
        if scope:
            sql += " AND scope=?"; args.append(scope)
        if user_id:
            sql += " AND user_id=?"; args.append(user_id)
        if state:
            sql += " AND state=?"; args.append(state)
        if day:
            sql += " AND day_key=?"; args.append(day)
        sql += " ORDER BY COALESCE(morning_at, night_at, created_at) DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock, self._open() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def stats(self, days: int = 30, scope: Optional[str] = None,
              user_id: Optional[str] = None) -> Dict[str, Any]:
        """统计：闭合会话数、平均睡眠、按用户排行、近 N 天每日闭合数。"""
        since = _now() - float(days) * 86400.0
        sql = "SELECT * FROM sessions WHERE state='closed' AND COALESCE(morning_at, night_at, 0) >= ?"
        args: List[Any] = [since]
        if scope:
            sql += " AND scope=?"; args.append(scope)
        if user_id:
            sql += " AND user_id=?"; args.append(user_id)
        with self._lock, self._open() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        closed = len(rows)
        hours = [r["sleep_hours"] for r in rows if r.get("sleep_hours") is not None]
        avg = round(sum(hours) / len(hours), 2) if hours else 0.0
        per_user: Dict[str, int] = {}
        per_day: Dict[str, int] = {}
        for r in rows:
            u = r.get("user_id") or "未知"
            per_user[u] = per_user.get(u, 0) + 1
            d = r.get("day_key") or ""
            per_day[d] = per_day.get(d, 0) + 1
        top = sorted(per_user.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        return {
            "closed": closed,
            "avg_sleep_hours": avg,
            "top_users": [{"user_id": u, "count": c} for u, c in top],
            "per_day": per_day,
            "days": days,
        }

    def overview(self) -> Dict[str, int]:
        """总览计数，全部在 SQL 里聚合一趟，不再把全表拉进 Python。"""
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT COUNT(*) total, "
                "COALESCE(SUM(CASE WHEN morning_at IS NOT NULL THEN 1 ELSE 0 END), 0) morning, "
                "COALESCE(SUM(CASE WHEN night_at IS NOT NULL THEN 1 ELSE 0 END), 0) night, "
                "COALESCE(SUM(CASE WHEN state='closed' THEN 1 ELSE 0 END), 0) closed, "
                "COALESCE(SUM(CASE WHEN state='open' THEN 1 ELSE 0 END), 0) open, "
                "COALESCE(SUM(CASE WHEN state='abandoned' THEN 1 ELSE 0 END), 0) abandoned, "
                "(SELECT COUNT(*) FROM notes) notes "
                "FROM sessions"
            ).fetchone()
        return {k: int(row[k] or 0) for k in (
            "total", "morning", "night", "closed", "open", "abandoned", "notes")}

    # ── 随手记 ──────────────────────────────────────────────────────
    def add_note(self, scope: str, user_id: str, content: str,
                 mood: str = "", ts: Optional[float] = None) -> Dict[str, Any]:
        ts = _now() if ts is None else ts
        day = self.day_key(ts)
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "INSERT INTO notes(scope,user_id,content,mood,day_key,created_at) VALUES(?,?,?,?,?,?)",
                (scope, user_id, content[:2000], mood[:40], day, ts),
            )
            row = conn.execute("SELECT * FROM notes WHERE id=?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_note(self, nid: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._open() as conn:
            row = conn.execute("SELECT * FROM notes WHERE id=?", (int(nid),)).fetchone()
            return dict(row) if row else None

    def delete_note(self, nid: int) -> bool:
        with self._lock, self._open() as conn:
            return conn.execute("DELETE FROM notes WHERE id=?", (int(nid),)).rowcount > 0

    def list_notes(self, scope: Optional[str] = None, user_id: Optional[str] = None,
                   day: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM notes WHERE 1=1", []
        if scope:
            sql += " AND scope=?"; args.append(scope)
        if user_id:
            sql += " AND user_id=?"; args.append(user_id)
        if day:
            sql += " AND day_key=?"; args.append(day)
        sql += " ORDER BY created_at DESC LIMIT ?"; args.append(max(1, int(limit)))
        with self._lock, self._open() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    # ── 主动问候发送去重 ────────────────────────────────────────────
    def send_once(self, scope: str, rule: str, day: Optional[str] = None) -> bool:
        """同一 scope+rule+day 只成功一次。返回 True 表示本轮可以发送。"""
        day = day or self.day_key()
        with self._lock, self._open() as conn:
            try:
                conn.execute(
                    "INSERT INTO sends(scope,rule,day_key,sent_at) VALUES(?,?,?,?)",
                    (scope, rule, day, _now()),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def has_sent(self, scope: str, rule: str, day: Optional[str] = None) -> bool:
        day = day or self.day_key()
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT 1 FROM sends WHERE scope=? AND rule=? AND day_key=?",
                (scope, rule, day),
            ).fetchone()
            return row is not None

    # ── 发送目标发现 ────────────────────────────────────────────────
    def touch_target(self, umo: str, platform: str = "", scope_type: str = "unknown",
                     group_id: str = "", user_id: str = "", display_name: str = "",
                     source: str = "discovered", ts: Optional[float] = None) -> Dict[str, Any]:
        """记录/更新一个可发送会话。每条消息调用一次，不依赖早晚安关键词。"""
        ts = _now() if ts is None else ts
        umo = str(umo or "").strip()
        if not umo:
            return {}
        with self._lock, self._open() as conn:
            conn.execute(
                "INSERT INTO targets(umo,platform,scope_type,group_id,user_id,display_name,"
                "first_seen,last_seen,message_count,enabled,source,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,1,1,?,?,?) "
                "ON CONFLICT(umo) DO UPDATE SET "
                "platform=CASE WHEN excluded.platform!='' THEN excluded.platform ELSE targets.platform END, "
                "scope_type=CASE WHEN excluded.scope_type!='unknown' THEN excluded.scope_type ELSE targets.scope_type END, "
                "group_id=CASE WHEN excluded.group_id!='' THEN excluded.group_id ELSE targets.group_id END, "
                "user_id=CASE WHEN excluded.user_id!='' THEN excluded.user_id ELSE targets.user_id END, "
                "display_name=CASE WHEN excluded.display_name!='' THEN excluded.display_name ELSE targets.display_name END, "
                "last_seen=MAX(targets.last_seen, excluded.last_seen), "
                "message_count=targets.message_count+1, updated_at=excluded.updated_at",
                (umo, str(platform or ""), str(scope_type or "unknown"),
                 str(group_id or ""), str(user_id or ""), str(display_name or ""),
                 ts, ts, str(source or "discovered"), ts, ts),
            )
            row = conn.execute("SELECT * FROM targets WHERE umo=?", (umo,)).fetchone()
            return dict(row) if row else {}

    def get_target(self, umo: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._open() as conn:
            row = conn.execute("SELECT * FROM targets WHERE umo=?", (str(umo),)).fetchone()
            return dict(row) if row else None

    def list_targets(self, scope_type: Optional[str] = None, enabled: Optional[bool] = None,
                     active_days: Optional[int] = None, min_messages: Optional[int] = None,
                     search: Optional[str] = None, limit: int = 100,
                     ts: Optional[float] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM targets WHERE 1=1", []
        if scope_type:
            sql += " AND scope_type=?"; args.append(scope_type)
        if enabled is not None:
            sql += " AND enabled=?"; args.append(1 if enabled else 0)
        if active_days and int(active_days) > 0:
            sql += " AND last_seen>=?"
            args.append((_now() if ts is None else ts) - int(active_days) * 86400.0)
        if min_messages and int(min_messages) > 0:
            sql += " AND message_count>=?"; args.append(int(min_messages))
        if search:
            like = f"%{search}%"
            sql += " AND (umo LIKE ? OR display_name LIKE ? OR group_id LIKE ? OR user_id LIKE ?)"
            args.extend([like, like, like, like])
        sql += " ORDER BY last_seen DESC, message_count DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock, self._open() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def set_target_enabled(self, umo: str, enabled: bool) -> bool:
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE targets SET enabled=?, updated_at=? WHERE umo=?",
                (1 if enabled else 0, _now(), str(umo)),
            )
            return cur.rowcount > 0

    def delete_target(self, umo: str) -> bool:
        with self._lock, self._open() as conn:
            return conn.execute("DELETE FROM targets WHERE umo=?", (str(umo),)).rowcount > 0

    def mark_target_greeted(self, umo: str, ts: Optional[float] = None) -> bool:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE targets SET last_greet_at=?, last_error='', updated_at=? WHERE umo=?",
                (ts, ts, str(umo)),
            )
            return cur.rowcount > 0

    def mark_target_error(self, umo: str, error: str) -> bool:
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE targets SET last_error=?, updated_at=? WHERE umo=?",
                (str(error)[:1000], _now(), str(umo)),
            )
            return cur.rowcount > 0

    def target_counts(self) -> Dict[str, int]:
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT COUNT(*) total, "
                "COALESCE(SUM(CASE WHEN enabled=1 THEN 1 ELSE 0 END), 0) enabled, "
                "COALESCE(SUM(CASE WHEN scope_type='group' THEN 1 ELSE 0 END), 0) groups, "
                "COALESCE(SUM(CASE WHEN scope_type='private' THEN 1 ELSE 0 END), 0) private "
                "FROM targets"
            ).fetchone()
        return {k: int(row[k] or 0) for k in ("total", "enabled", "groups", "private")}

    # ── 发送审计日志 ────────────────────────────────────────────────
    def add_send_log(self, scope: str, rule: str, day_key: str, trigger: str = "scheduled",
                     status: str = "success", attempt: int = 1, error: str = "",
                     message: str = "", latency_ms: Optional[int] = None,
                     provider: str = "", sent_at: Optional[float] = None,
                     ts: Optional[float] = None) -> int:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "INSERT INTO send_logs(scope,rule,day_key,trigger,status,attempt,error,"
                "message,latency_ms,provider,created_at,sent_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (scope, rule, day_key, trigger, status, int(attempt), str(error)[:1000],
                 str(message)[:2000], None if latency_ms is None else int(latency_ms),
                 str(provider or ""), ts,
                 sent_at if sent_at is not None else (ts if status == "success" else None)),
            )
            return int(cur.lastrowid)

    def list_send_logs(self, days: Optional[int] = None, status: Optional[str] = None,
                       scope: Optional[str] = None, limit: int = 100,
                       ts: Optional[float] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM send_logs WHERE 1=1", []
        if days and int(days) > 0:
            sql += " AND created_at>=?"
            args.append((_now() if ts is None else ts) - int(days) * 86400.0)
        if status:
            sql += " AND status=?"; args.append(status)
        if scope:
            sql += " AND scope=?"; args.append(scope)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock, self._open() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def send_log_counts(self, days: int = 1, ts: Optional[float] = None) -> Dict[str, int]:
        since = (_now() if ts is None else ts) - max(0, int(days)) * 86400.0
        with self._lock, self._open() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) c FROM send_logs WHERE created_at>=? GROUP BY status",
                (since,),
            ).fetchall()
        out = {"success": 0, "failed": 0, "skipped": 0, "total": 0}
        for row in rows:
            key = str(row["status"])
            out[key] = int(row["c"] or 0)
            out["total"] += int(row["c"] or 0)
        return out

    def prune_send_logs(self, days: int) -> int:
        days = int(days)
        if days <= 0:
            return 0
        cutoff = _now() - days * 86400.0
        with self._lock, self._open() as conn:
            return conn.execute("DELETE FROM send_logs WHERE created_at<?", (cutoff,)).rowcount

    def count_successful_sends(self, day_key: Optional[str] = None) -> int:
        day_key = day_key or self.day_key()
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM send_logs WHERE day_key=? AND status='success'",
                (day_key,),
            ).fetchone()
            return int(row[0] or 0)

    # ── 持久化发送队列 ──────────────────────────────────────────────
    def enqueue_greeting(self, scope: str, rule: str, day_key: str, fire_at: float,
                         window_end: float, trigger: str = "scheduled",
                         message: str = "", ts: Optional[float] = None) -> Dict[str, Any]:
        """写入发送队列。scheduled 同一 scope+rule+day 只建一条；manual 可重复。"""
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            if trigger == "scheduled":
                conn.execute(
                    "INSERT OR IGNORE INTO greeting_outbox(scope,rule,day_key,trigger,fire_at,"
                    "window_end,status,attempts,next_retry_at,last_error,message,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,'pending',0,0,'',?,?,?)",
                    (scope, rule, day_key, trigger, fire_at, window_end, message, ts, ts),
                )
                row = conn.execute(
                    "SELECT * FROM greeting_outbox WHERE scope=? AND rule=? AND day_key=? "
                    "AND trigger='scheduled' ORDER BY id LIMIT 1",
                    (scope, rule, day_key),
                ).fetchone()
            else:
                cur = conn.execute(
                    "INSERT INTO greeting_outbox(scope,rule,day_key,trigger,fire_at,window_end,"
                    "status,attempts,next_retry_at,last_error,message,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,'pending',0,0,'',?,?,?)",
                    (scope, rule, day_key, trigger, fire_at, window_end, message, ts, ts),
                )
                row = conn.execute(
                    "SELECT * FROM greeting_outbox WHERE id=?", (cur.lastrowid,)
                ).fetchone()
            return dict(row) if row else {}

    def get_outbox(self, scope: str, rule: str, day_key: str,
                   trigger: str = "scheduled") -> Optional[Dict[str, Any]]:
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT * FROM greeting_outbox WHERE scope=? AND rule=? AND day_key=? "
                "AND trigger=? ORDER BY id LIMIT 1",
                (scope, rule, day_key, trigger),
            ).fetchone()
            return dict(row) if row else None

    def list_outbox(self, status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM greeting_outbox WHERE 1=1", []
        if status:
            sql += " AND status=?"; args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"; args.append(max(1, int(limit)))
        with self._lock, self._open() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def mark_outbox_sending(self, outbox_id: int, ts: Optional[float] = None) -> bool:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE greeting_outbox SET status='sending', updated_at=? WHERE id=?",
                (ts, int(outbox_id)),
            )
            return cur.rowcount > 0

    def mark_outbox_sent(self, outbox_id: int, ts: Optional[float] = None) -> bool:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE greeting_outbox SET status='sent', sent_at=?, updated_at=? WHERE id=?",
                (ts, ts, int(outbox_id)),
            )
            return cur.rowcount > 0

    def mark_outbox_failed(self, outbox_id: int, error: str,
                           next_retry_at: float = 0.0, final: bool = False,
                           ts: Optional[float] = None) -> bool:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            row = conn.execute(
                "SELECT attempts FROM greeting_outbox WHERE id=?", (int(outbox_id),)
            ).fetchone()
            if not row:
                return False
            attempts = int(row["attempts"] or 0) + 1
            conn.execute(
                "UPDATE greeting_outbox SET status=?, attempts=?, next_retry_at=?, "
                "last_error=?, updated_at=? WHERE id=?",
                ("failed" if final else "pending", attempts,
                 0.0 if final else float(next_retry_at), str(error)[:1000], ts, int(outbox_id)),
            )
            return True

    def expire_outbox(self, ts: Optional[float] = None) -> int:
        ts = _now() if ts is None else ts
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE greeting_outbox SET status='failed', last_error='窗口已过期', "
                "updated_at=? WHERE status='pending' AND window_end>0 AND window_end<?",
                (ts, ts),
            )
            return cur.rowcount

    def recover_outbox(self, stale_seconds: float = 300.0,
                       ts: Optional[float] = None) -> int:
        ts = _now() if ts is None else ts
        cutoff = ts - max(1.0, float(stale_seconds))
        with self._lock, self._open() as conn:
            cur = conn.execute(
                "UPDATE greeting_outbox SET status='pending', next_retry_at=0, updated_at=? "
                "WHERE status='sending' AND updated_at<?",
                (ts, cutoff),
            )
            return cur.rowcount

    def requeue_failed_outbox(self, day_key: Optional[str] = None,
                              ts: Optional[float] = None) -> int:
        ts = _now() if ts is None else ts
        sql = ("UPDATE greeting_outbox SET status='pending', attempts=0, next_retry_at=0, "
               "last_error='', updated_at=? WHERE status='failed' "
               "AND (window_end=0 OR window_end>=?)")
        args: List[Any] = [ts, ts]
        if day_key:
            sql += " AND day_key=?"; args.append(day_key)
        with self._lock, self._open() as conn:
            return conn.execute(sql, args).rowcount

    def outbox_counts(self) -> Dict[str, int]:
        with self._lock, self._open() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) c FROM greeting_outbox GROUP BY status"
            ).fetchall()
        out = {"pending": 0, "sending": 0, "sent": 0, "failed": 0, "total": 0}
        for row in rows:
            key = str(row["status"])
            out[key] = int(row["c"] or 0)
            out["total"] += int(row["c"] or 0)
        return out

    # ── 时光胶囊 / 生活年轮 ─────────────────────────────────────────
    def heatmap(self, days: int = 90, scope: Optional[str] = None,
                user_id: Optional[str] = None,
                year: Optional[int] = None, month: Optional[int] = None) -> List[Dict[str, Any]]:
        """一天一页：每天的早晚安数 + 随手记条数。

        传 year/month 时按该自然月取数（面板翻历史月份靠它），否则取最近 days 天。
        """
        sargs: List[Any] = []
        nargs: List[Any] = []
        ssql = "SELECT day_key, COUNT(*) c FROM sessions WHERE 1=1"
        nsql = "SELECT day_key, COUNT(*) c FROM notes WHERE 1=1"
        if year and month:
            prefix = f"{int(year):04d}-{int(month):02d}-"
            ssql += " AND day_key LIKE ?"; sargs.append(prefix + "%")
            nsql += " AND day_key LIKE ?"; nargs.append(prefix + "%")
        else:
            since = _now() - float(days) * 86400.0
            ssql += " AND COALESCE(morning_at,night_at,0)>=?"; sargs.append(since)
            nsql += " AND created_at>=?"; nargs.append(since)
        if scope:
            ssql += " AND scope=?"; sargs.append(scope)
            nsql += " AND scope=?"; nargs.append(scope)
        if user_id:
            ssql += " AND user_id=?"; sargs.append(user_id)
            nsql += " AND user_id=?"; nargs.append(user_id)
        ssql += " GROUP BY day_key"
        nsql += " GROUP BY day_key"
        with self._lock, self._open() as conn:
            smap = {r["day_key"]: r["c"] for r in conn.execute(ssql, sargs).fetchall()}
            nmap = {r["day_key"]: r["c"] for r in conn.execute(nsql, nargs).fetchall()}
        keys = sorted(set(smap) | set(nmap))
        return [
            {"day": k, "sessions": smap.get(k, 0), "notes": nmap.get(k, 0),
             "score": smap.get(k, 0) + nmap.get(k, 0)}
            for k in keys
        ]

    def monthly_capsule(self, year: int, month: int, scope: Optional[str] = None,
                        user_id: Optional[str] = None) -> Dict[str, Any]:
        """月度年轮卡数据：活跃天数、早晚安数、随手记数、每日分数。"""
        prefix = f"{year:04d}-{month:02d}-"
        ssql = "SELECT day_key, COUNT(*) c FROM sessions WHERE day_key LIKE ?"
        nsql = "SELECT day_key, COUNT(*) c FROM notes WHERE day_key LIKE ?"
        sargs: List[Any] = [prefix + "%"]
        nargs: List[Any] = [prefix + "%"]
        if scope:
            ssql += " AND scope=?"; sargs.append(scope)
            nsql += " AND scope=?"; nargs.append(scope)
        if user_id:
            ssql += " AND user_id=?"; sargs.append(user_id)
            nsql += " AND user_id=?"; nargs.append(user_id)
        ssql += " GROUP BY day_key"; nsql += " GROUP BY day_key"
        with self._lock, self._open() as conn:
            smap = {r["day_key"]: r["c"] for r in conn.execute(ssql, sargs).fetchall()}
            nmap = {r["day_key"]: r["c"] for r in conn.execute(nsql, nargs).fetchall()}
        days = sorted(set(smap) | set(nmap))
        total_sessions = sum(smap.values())
        total_notes = sum(nmap.values())
        return {
            "year": year,
            "month": month,
            "active_days": len(days),
            "sessions": total_sessions,
            "notes": total_notes,
            "score": total_sessions + total_notes,
            "days": [{"day": k, "sessions": smap.get(k, 0), "notes": nmap.get(k, 0)} for k in days],
        }


    # ── 连续记录 / 每日摘要 ─────────────────────────────────────────
    def _recorded_day_keys(self, conn: Any, scope: Optional[str] = None,
                           user_id: Optional[str] = None) -> set:
        keys: set = set()
        for table in ("sessions", "notes"):
            sql = f"SELECT DISTINCT day_key FROM {table} WHERE 1=1"
            args: List[Any] = []
            if scope:
                sql += " AND scope=?"; args.append(scope)
            if user_id:
                sql += " AND user_id=?"; args.append(user_id)
            keys.update(
                str(r["day_key"]) for r in conn.execute(sql, args).fetchall()
                if r["day_key"]
            )
        return keys

    def recorded_days(self, scope: Optional[str] = None,
                      user_id: Optional[str] = None) -> int:
        """有早晚安或随手记的不重复天数。"""
        with self._lock, self._open() as conn:
            return len(self._recorded_day_keys(conn, scope, user_id))

    def streak(self, scope: Optional[str] = None, user_id: Optional[str] = None,
               ts: Optional[float] = None) -> int:
        """连续记录天数：从今天（今天还没记录则从昨天）往前数连续有记录的天。"""
        with self._lock, self._open() as conn:
            keys = self._recorded_day_keys(conn, scope, user_id)
        if not keys:
            return 0
        today = self.day_key(ts)
        if today in keys:
            anchor = today
        else:
            prev = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
            if prev not in keys:
                return 0
            anchor = prev
        count = 0
        cur = datetime.strptime(anchor, "%Y-%m-%d")
        while cur.strftime("%Y-%m-%d") in keys:
            count += 1
            cur -= timedelta(days=1)
        return count

    def daily_summary(self, days: int = 7, scope: Optional[str] = None,
                      user_id: Optional[str] = None,
                      ts: Optional[float] = None) -> List[Dict[str, Any]]:
        """最近 N 天（天然日）的每日摘要，按日期倒序；只返回有数据的日期。"""
        days = max(1, min(366, int(days)))
        today = self.day_key(ts)
        start = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        ssql = ("SELECT day_key, COUNT(*) c, "
                "AVG(CASE WHEN state='closed' THEN sleep_hours END) avg_sleep "
                "FROM sessions WHERE day_key >= ?")
        nsql = "SELECT day_key, COUNT(*) c FROM notes WHERE day_key >= ?"
        sargs: List[Any] = [start]
        nargs: List[Any] = [start]
        if scope:
            ssql += " AND scope=?"; sargs.append(scope)
            nsql += " AND scope=?"; nargs.append(scope)
        if user_id:
            ssql += " AND user_id=?"; sargs.append(user_id)
            nsql += " AND user_id=?"; nargs.append(user_id)
        ssql += " GROUP BY day_key"
        nsql += " GROUP BY day_key"
        with self._lock, self._open() as conn:
            smap = {r["day_key"]: r for r in conn.execute(ssql, sargs).fetchall()}
            nmap = {r["day_key"]: r["c"] for r in conn.execute(nsql, nargs).fetchall()}
        keys = sorted(set(smap) | set(nmap), reverse=True)
        out: List[Dict[str, Any]] = []
        for k in keys:
            srow = smap.get(k)
            avg = srow["avg_sleep"] if srow is not None else None
            out.append({
                "day": k,
                "sessions": int(srow["c"]) if srow is not None else 0,
                "notes": int(nmap.get(k, 0)),
                "avg_sleep_hours": round(float(avg), 2) if avg is not None else None,
            })
        return out

    # ── 维护 ────────────────────────────────────────────────────────
    def counts(self) -> Dict[str, int]:
        with self._lock, self._open() as conn:
            return {
                "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "notes": conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0],
                "sends": conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0],
                "targets": conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0],
                "send_logs": conn.execute("SELECT COUNT(*) FROM send_logs").fetchone()[0],
                "outbox": conn.execute("SELECT COUNT(*) FROM greeting_outbox").fetchone()[0],
            }

    def export_all(self) -> Dict[str, Any]:
        with self._lock, self._open() as conn:
            return {
                "sessions": [dict(r) for r in conn.execute("SELECT * FROM sessions").fetchall()],
                "notes": [dict(r) for r in conn.execute("SELECT * FROM notes").fetchall()],
                "sends": [dict(r) for r in conn.execute("SELECT * FROM sends").fetchall()],
                "targets": [dict(r) for r in conn.execute("SELECT * FROM targets").fetchall()],
                "send_logs": [dict(r) for r in conn.execute("SELECT * FROM send_logs").fetchall()],
                "outbox": [dict(r) for r in conn.execute("SELECT * FROM greeting_outbox").fetchall()],
                "exported_at": _now(),
            }
