"""隔离替身测试：不依赖真实 AstrBot 环境，只用标准库与临时目录。

覆盖：store 会话/随手记/统计/热力图/修正、lifecycle 单边事件与重复策略、
greeting 随机窗口/过期/重试、linker 只读红线、面板接口与口令、
主入口白名单迁移/LLM 回复/命令、面板静态资源与更新日志规则。
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _install_astrbot_stubs():
    """始终安装最小 astrbot 替身，隔离本机真实 AstrBot 包。"""
    if str(ROOT.parent) not in sys.path:
        sys.path.insert(0, str(ROOT.parent))
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None,
        error=lambda *a: None, debug=lambda *a: None)
    event = types.ModuleType("astrbot.api.event")

    class AstrMessageEvent:
        pass

    class MessageChain:
        def __init__(self):
            self.msg = None

        def message(self, text):
            self.msg = text
            return self

    class _Filter:
        class EventMessageType:
            ALL = "all"
            GROUP_MESSAGE = "group"
            PRIVATE_MESSAGE = "private"

        def event_message_type(self, *a, **k):
            return lambda f: f

        def command(self, *a, **k):
            return lambda f: f

        def on_llm_request(self, *a, **k):
            return lambda f: f

        def on_llm_response(self, *a, **k):
            return lambda f: f

        def custom_filter(self, *a, **k):
            return lambda f: f

    event.AstrMessageEvent = AstrMessageEvent
    event.MessageChain = MessageChain
    event.filter = _Filter()
    star = types.ModuleType("astrbot.api.star")

    class Context:
        pass

    class Star:
        def __init__(self, context):
            self.context = context

    star.Context = Context
    star.Star = Star
    web = types.ModuleType("astrbot.api.web")
    web.json_response = None
    web.request = None
    api.event = event
    api.star = star
    api.web = web
    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event
    sys.modules["astrbot.api.star"] = star
    sys.modules["astrbot.api.web"] = web


_install_astrbot_stubs()

from mingzao.store import LifeStore, _day_key  # noqa: E402
from mingzao.lifecycle import PatternMatcher, Lifecycle, slot_of_hour  # noqa: E402
from mingzao import greeting as mg  # noqa: E402
from mingzao import panel_api as pa  # noqa: E402
from mingzao.config import cfg_get, migrate_config_layout  # noqa: E402
from mingzao.linker import Linker  # noqa: E402


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LifeStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_open_and_close_session(self):
        now = time.time()
        s = self.store.open_night("group:1", "u1", now)
        self.assertEqual(s["state"], "open")
        c = self.store.close_with_morning("group:1", "u1", now + 8 * 3600)
        self.assertEqual(c["state"], "closed")
        self.assertAlmostEqual(c["sleep_hours"], 8.0, places=1)

    def test_orphan_warn_only(self):
        r = self.store.close_with_morning("group:1", "u9", time.time(), orphan_policy="warn_only")
        self.assertIsNone(r)

    def test_orphan_autofill(self):
        r = self.store.close_with_morning("group:1", "u9", time.time(),
                                         hours=7.0, orphan_policy="create_closed_session")
        self.assertIsNotNone(r)
        self.assertEqual(r["source"], "auto_fill")
        self.assertAlmostEqual(r["sleep_hours"], 7.0, places=1)

    def test_abandon(self):
        now = time.time()
        self.store.open_night("g", "u", now - 30 * 3600)
        n = self.store.mark_abandoned("g", "u", 24, now)
        self.assertEqual(n, 1)

    def test_global_sweep(self):
        now = time.time()
        self.store.open_night("g1", "u1", now - 30 * 3600)
        self.store.open_night("g2", "u2", now - 25 * 3600)
        self.store.open_night("g3", "u3", now - 1 * 3600)
        self.assertEqual(self.store.sweep_abandoned(24, now), 2)
        self.assertEqual(self.store.counts()["sessions"], 3)

    def test_stale_open_not_closed_with_huge_sleep(self):
        now = time.time()
        self.store.open_night("g", "u", now - 72 * 3600)
        r = self.store.close_with_morning(
            "g", "u", now, orphan_policy="warn_only", max_open_hours=24
        )
        self.assertIsNone(r)
        self.assertEqual(self.store.list_sessions(scope="g")[0]["state"], "abandoned")

    def test_notes_and_heatmap(self):
        now = time.time()
        self.store.add_note("g", "u", "今天很开心", "good", now)
        self.store.add_note("g", "u", "读了一本书", "", now - 3600)
        self.assertEqual(len(self.store.list_notes(scope="g")), 2)
        hm = self.store.heatmap(days=7)
        self.assertGreaterEqual(sum(x["score"] for x in hm), 2)

    def test_heatmap_past_month(self):
        ts = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc).timestamp()
        self.store.add_note("g", "u", "旧月份", "", ts)
        rows = self.store.heatmap(year=2026, month=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["notes"], 1)
        self.assertEqual(self.store.heatmap(year=2026, month=2), [])

    def test_send_once_dedup(self):
        day = self.store.day_key()
        self.assertTrue(self.store.send_once("g", "早安", day))
        self.assertFalse(self.store.send_once("g", "早安", day))
        self.assertTrue(self.store.send_once("g", "晚安", day))

    def test_stats_and_capsule(self):
        now = time.time()
        s = self.store.open_night("g", "u", now - 10 * 86400)
        self.store.close_with_morning("g", "u", now - 10 * 86400 + 7 * 3600)
        st = self.store.stats(days=30)
        self.assertEqual(st["closed"], 1)
        dt = time.localtime(now)
        cap = self.store.monthly_capsule(dt.tm_year, dt.tm_mon)
        self.assertGreaterEqual(cap["sessions"], 1)

    def test_day_key_boundary(self):
        # 凌晨 3 点算前一天
        ts = time.mktime(time.strptime("2026-03-10 03:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(_day_key(ts, 4), "2026-03-09")

    def test_day_key_timezone(self):
        tz8 = timezone(timedelta(hours=8))
        ts = datetime(2026, 3, 10, 20, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(_day_key(ts, 4, tz8), "2026-03-11")
        self.assertEqual(_day_key(ts, 4, timezone.utc), "2026-03-10")

    def test_set_session_updates_right_row(self):
        s = self.store.open_night("g", "u", time.time() - 3600)
        updated = self.store.set_session(s["id"], sleep_hours=6.5)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["id"], s["id"])
        self.assertAlmostEqual(updated["sleep_hours"], 6.5, places=2)
        self.assertAlmostEqual(updated["updated_at"], time.time(), delta=5)

    def test_overview_counts(self):
        now = time.time()
        self.store.open_night("g", "u", now - 8 * 3600)
        self.store.close_with_morning("g", "u", now)
        self.store.add_note("g", "u", "记一笔", "", now)
        ov = self.store.overview()
        self.assertEqual(ov["morning"], 1)
        self.assertEqual(ov["night"], 1)
        self.assertEqual(ov["closed"], 1)
        self.assertEqual(ov["notes"], 1)

    def test_streak_and_recorded_days(self):
        now = time.time()
        today = self.store.day_key(now)
        d0 = datetime.strptime(today, "%Y-%m-%d")
        for i in range(3):
            day = (d0 - timedelta(days=i)).strftime("%Y-%m-%d")
            ts = datetime.strptime(day + " 10:00", "%Y-%m-%d %H:%M").timestamp()
            self.store.add_note("g", "u", f"n{i}", "", ts)
        self.assertEqual(self.store.streak("g", "u", now), 3)
        self.assertEqual(self.store.recorded_days("g", "u"), 3)
        yday = (d0 - timedelta(days=1)).strftime("%Y-%m-%d")
        ts = datetime.strptime(yday + " 10:00", "%Y-%m-%d %H:%M").timestamp()
        self.store.add_note("g2", "u2", "昨天", "", ts)
        self.assertEqual(self.store.streak("g2", "u2", now), 1)
        self.store.add_note("g3", "u3", "很久前", "", ts - 10 * 86400)
        self.assertEqual(self.store.streak("g3", "u3", now), 0)

    def test_daily_summary(self):
        now = time.time()
        self.store.open_night("g", "u", now - 8 * 3600)
        self.store.close_with_morning("g", "u", now)
        self.store.add_note("g", "u", "x", "", now)
        rows = self.store.daily_summary(days=7, scope="g")
        self.assertGreaterEqual(len(rows), 1)
        self.assertEqual(rows[0]["sessions"], 1)
        self.assertEqual(rows[0]["notes"], 1)
        self.assertAlmostEqual(rows[0]["avg_sleep_hours"], 8.0, places=1)

    def test_delete_note(self):
        row = self.store.add_note("g", "u", "待删", "")
        self.assertTrue(self.store.delete_note(row["id"]))
        self.assertFalse(self.store.delete_note(row["id"]))

    def test_targets_discovery_and_filters(self):
        now = time.time()
        self.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一", ts=now
        )
        self.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一", ts=now + 1
        )
        self.store.touch_target(
            "aiocqhttp:FriendMessage:2", "aiocqhttp", "private", "", "u2", "私聊",
            ts=now - 40 * 86400,
        )
        row = self.store.get_target("aiocqhttp:GroupMessage:1")
        self.assertEqual(row["message_count"], 2)
        self.assertEqual(
            self.store.list_targets(scope_type="group")[0]["umo"],
            "aiocqhttp:GroupMessage:1",
        )
        self.assertEqual(len(self.store.list_targets(active_days=14, ts=now + 2)), 1)
        self.assertEqual(len(self.store.list_targets(min_messages=2, ts=now + 2)), 1)
        self.assertTrue(self.store.set_target_enabled("aiocqhttp:GroupMessage:1", False))
        self.assertEqual(len(self.store.list_targets(enabled=True, ts=now + 2)), 1)
        counts = self.store.target_counts()
        self.assertEqual(
            (counts["total"], counts["enabled"], counts["groups"], counts["private"]),
            (2, 1, 1, 1),
        )

    def test_send_logs_and_outbox(self):
        now = time.time()
        day = self.store.day_key(now)
        self.store.add_send_log("g", "早安", day, status="success", message="hi", ts=now)
        self.store.add_send_log("g", "早安", day, status="failed", error="down", ts=now)
        counts = self.store.send_log_counts(days=1, ts=now + 1)
        self.assertEqual((counts["success"], counts["failed"]), (1, 1))
        self.assertEqual(len(self.store.list_send_logs(status="failed")), 1)
        row = self.store.enqueue_greeting("g", "早安", day, now, now + 3600)
        self.assertEqual(row["status"], "pending")
        again = self.store.enqueue_greeting("g", "早安", day, now + 10, now + 3600)
        self.assertEqual(again["id"], row["id"])
        self.assertTrue(self.store.mark_outbox_sending(row["id"]))
        self.assertTrue(self.store.mark_outbox_failed(row["id"], "down", now + 60))
        pending = self.store.get_outbox("g", "早安", day)
        self.assertEqual((pending["status"], pending["attempts"]), ("pending", 1))
        self.assertTrue(self.store.mark_outbox_sent(row["id"]))
        self.assertEqual(self.store.get_outbox("g", "早安", day)["status"], "sent")
        self.assertEqual(self.store.outbox_counts()["sent"], 1)
        manual = self.store.enqueue_greeting("g", "早安", day, now, 0, trigger="manual")
        self.assertNotEqual(manual["id"], row["id"])
        self.store.enqueue_greeting("g2", "晚安", day, now, now + 10)
        self.assertTrue(self.store.expire_outbox(now + 7200))
        self.assertEqual(self.store.get_outbox("g2", "晚安", day)["status"], "failed")
        self.assertEqual(self.store.requeue_failed_outbox(day, now + 5), 1)
        self.assertEqual(self.store.get_outbox("g2", "晚安", day)["status"], "pending")


class MatcherTest(unittest.TestCase):
    def test_detect(self):
        m = PatternMatcher("早安\n早上好", "晚安\n睡啦", True)
        self.assertEqual(m.detect("大家早上好呀").kind, "none")
        self.assertEqual(m.detect("我睡啦").kind, "none")
        self.assertEqual(m.detect("早上好").kind, "morning")
        self.assertEqual(m.detect("睡啦").kind, "night")
        self.assertEqual(m.detect("今天天气不错").kind, "none")

    def test_exact_match_ignores_edge_punctuation(self):
        m = PatternMatcher("早安\n早上好", "晚安\n睡啦", True)
        self.assertEqual(m.detect("晚安！").kind, "night")
        self.assertEqual(m.detect("“早上好”").kind, "morning")
        self.assertEqual(m.detect("  晚安~  ").kind, "night")
        self.assertEqual(m.detect("我昨天说了晚安").kind, "none")
        self.assertEqual(m.detect("晚安，明天见").kind, "none")
        self.assertEqual(m.detect("早安晚安").kind, "none")
        self.assertEqual(m.detect("早").kind, "none")
        self.assertEqual(m.detect("！！！").kind, "none")

    def test_fullwidth(self):
        m = PatternMatcher("good morning", "晚安", True)
        self.assertEqual(m.detect("ｇｏｏｄ　ｍｏｒｎｉｎｇ").kind, "morning")
        self.assertEqual(m.detect("晚安！").kind, "night")

    def test_default_patterns_split(self):
        m = PatternMatcher("", "", True)
        self.assertEqual(m.detect("晚安啦").kind, "night")
        self.assertEqual(m.detect("早上好呀").kind, "morning")
        self.assertEqual(m.detect("晚安好梦").kind, "night")
        self.assertEqual(m.detect("good night").kind, "night")
        self.assertEqual(m.detect("good morning").kind, "morning")
        self.assertEqual(m.detect("goodmorning").kind, "morning")

    def test_slot(self):
        self.assertEqual(slot_of_hour(7), "morning")
        self.assertEqual(slot_of_hour(12), "noon")
        self.assertEqual(slot_of_hour(22), "evening")


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LifeStore(Path(self.tmp.name))
        self.cfg = {"duplicate_night_policy": "update_open",
                    "orphan_morning_policy": "warn_only"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_flow(self):
        lc = Lifecycle(self.store, self.cfg)
        now = time.time()
        self.assertEqual(lc.on_night("g", "u", now).action, "opened")
        self.assertEqual(lc.on_morning("g", "u", now + 7 * 3600).action, "closed")

    def test_duplicate_night_ignore(self):
        lc = Lifecycle(self.store, {"duplicate_night_policy": "ignore"})
        now = time.time()
        first = lc.on_night("g", "u", now)
        second = lc.on_night("g", "u", now + 600)
        self.assertEqual(second.action, "ignored")
        self.assertEqual(first.session["night_at"], second.session["night_at"])

    def test_duplicate_night_create_new(self):
        lc = Lifecycle(self.store, {"duplicate_night_policy": "create_new"})
        now = time.time()
        lc.on_night("g", "u", now)
        lc.on_night("g", "u", now + 600)
        opens = self.store.list_sessions(scope="g", user_id="u", state="open")
        self.assertEqual(len(opens), 2)

    def test_duplicate_night_update_open(self):
        lc = Lifecycle(self.store, {"duplicate_night_policy": "update_open"})
        now = time.time()
        first = lc.on_night("g", "u", now)
        res = lc.on_night("g", "u", now + 600)
        self.assertEqual(first.action, "opened")
        self.assertEqual(res.action, "updated")
        self.assertAlmostEqual(res.session["night_at"], now + 600, places=1)
        self.assertEqual(len(self.store.list_sessions(scope="g", user_id="u", state="open")), 1)

    def test_stale_open_autofill(self):
        lc = Lifecycle(self.store, {
            "duplicate_night_policy": "update_open",
            "orphan_morning_policy": "create_closed_session",
            "auto_fill_default_hours": 7.5,
            "max_open_session_hours": 24,
        })
        now = time.time()
        lc.on_night("g", "u", now - 72 * 3600)
        res = lc.on_morning("g", "u", now)
        self.assertEqual(res.action, "auto_filled")
        self.assertAlmostEqual(res.session["sleep_hours"], 7.5, places=1)


class GreetingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LifeStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _cfg(self, **extra):
        cfg = {"greeting_enabled": True, "greeting_whitelist": ["g1"],
               "timezone": "Asia/Shanghai"}
        cfg.update(extra)
        return cfg

    def test_rules_default(self):
        sch = mg.GreetingScheduler(self._cfg(), self.store)
        names = [x["name"] for x in sch.rules()]
        self.assertEqual(names, ["早安", "午安", "晚安"])
        self.assertEqual(sch.rule_of("午安")["slot"], "noon")
        self.assertEqual(sch.rule_of("不存在"), None)

    def test_due_once(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "早安", "base": "08:00", "before": 0, "after": 0, "enabled": True}
        ])
        sch = mg.GreetingScheduler(cfg, self.store)
        ts = time.mktime(time.strptime(
            time.strftime("%Y-%m-%d", time.localtime()) + " 09:00:00", "%Y-%m-%d %H:%M:%S"))
        # 09:00 已过 08:00 窗口，不应补发
        sch.rebuild(ts)
        self.assertEqual(len(sch.due(ts)), 0)

    def test_due_and_mark_sent(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "早安", "base": "08:00", "before": 0, "after": 30, "enabled": True}
        ])
        now = time.time()
        day = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        base = datetime.strptime(day + " 08:00", "%Y-%m-%d %H:%M").replace(
            tzinfo=timezone(timedelta(hours=8))).timestamp()
        sch = mg.GreetingScheduler(cfg, self.store)
        sch.rebuild(base - 60)
        plan = list(sch._plans.values())[0]
        self.assertGreaterEqual(plan.fire_at, base)
        self.assertLessEqual(plan.fire_at, base + 30 * 60)
        self.assertEqual(len(sch.due(plan.fire_at - 1)), 0)
        due = sch.due(plan.fire_at + 1)
        self.assertEqual(len(due), 1)
        self.assertTrue(sch.mark_sent(due[0]))
        self.assertEqual(len(sch.due(plan.fire_at + 60)), 0)
        # 新实例重建同一天也不能重发
        sch2 = mg.GreetingScheduler(cfg, self.store)
        sch2.rebuild(plan.fire_at + 60)
        self.assertEqual(len(sch2.due(plan.fire_at + 120)), 0)

    def test_due_skips_when_target_already_said(self):
        tz = timezone(timedelta(hours=8))
        day = datetime.now(tz).strftime("%Y-%m-%d")
        night_base = datetime.strptime(day + " 23:00", "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp()
        sch = mg.GreetingScheduler(self._cfg(greeting_rules=[
            {"name": "晚安", "slot": "evening", "base": "23:00",
             "before": 0, "after": 60, "enabled": True},
        ]), self.store)
        sch.rebuild(night_base - 60)
        night = sch._plans["g1|晚安"]
        self.assertEqual(len(sch.due(night.fire_at + 1)), 1)
        self.store.open_night("g1", "u1", night.fire_at - 600)
        self.assertEqual(sch.due(night.fire_at + 2), [])

        morning_base = datetime.strptime(day + " 08:00", "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp()
        sch2 = mg.GreetingScheduler(self._cfg(greeting_rules=[
            {"name": "早安", "slot": "morning", "base": "08:00",
             "before": 0, "after": 60, "enabled": True},
        ]), self.store)
        sch2.rebuild(morning_base - 60)
        morning = sch2._plans["g1|早安"]
        self.assertEqual(len(sch2.due(morning.fire_at + 1)), 1)
        self.store.open_night("g1", "u1", morning_base - 3600)
        self.store.close_with_morning("g1", "u1", morning_base - 600)
        self.assertEqual(sch2.due(morning.fire_at + 2), [])

    def test_failure_retry_then_give_up(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "早安", "base": "08:00", "before": 0, "after": 60, "enabled": True}
        ])
        now = time.time()
        day = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        base = datetime.strptime(day + " 08:00", "%Y-%m-%d %H:%M").replace(
            tzinfo=timezone(timedelta(hours=8))).timestamp()
        sch = mg.GreetingScheduler(cfg, self.store)
        sch.rebuild(base - 60)
        plan = list(sch._plans.values())[0]
        due = sch.due(plan.fire_at + 1)
        self.assertEqual(len(due), 1)
        plan = due[0]
        sch.mark_failed(plan, plan.fire_at + 1)
        self.assertEqual(sch.due(plan.fire_at + 30), [])
        retry_ts = plan.fire_at + 1 + mg.RETRY_DELAY_SEC + 1
        self.assertEqual(len(sch.due(retry_ts)), 1)
        sch.mark_failed(plan, retry_ts)
        sch.mark_failed(plan, retry_ts + 1)
        self.assertTrue(plan.used)
        self.assertEqual(sch.due(retry_ts + 10), [])

    def test_schedule_deterministic(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "早安", "base": "08:00", "before": 30, "after": 30, "enabled": True}
        ])
        sch = mg.GreetingScheduler(cfg, self.store)
        ts = time.time()
        sch.rebuild(ts)
        first = list(sch._plans.values())[0].fire_at
        sch.rebuild(ts)
        self.assertEqual(list(sch._plans.values())[0].fire_at, first)

    def test_cross_midnight_clamped(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "晚安安", "base": "23:50", "before": 0, "after": 30, "enabled": True}
        ])
        sch = mg.GreetingScheduler(cfg, self.store)
        ts = time.mktime(time.strptime(
            time.strftime("%Y-%m-%d", time.localtime()) + " 12:00:00", "%Y-%m-%d %H:%M:%S"))
        sch.rebuild(ts)
        plan = list(sch._plans.values())[0]
        day = datetime.fromtimestamp(plan.fire_at, sch.tz)
        self.assertEqual(day.strftime("%Y-%m-%d"), sch._plan_day)
        self.assertLessEqual(day.hour * 3600 + day.minute * 60 + day.second, 23 * 3600 + 59 * 60 + 59)

    def test_rules_dedupe_and_invalid_name(self):
        cfg = self._cfg(greeting_rules=[
            {"name": "早安", "base": "08:00"},
            {"name": "早安", "base": "09:00"},
            {"name": "带 空格", "base": "08:00"},
            "not-a-dict",
        ])
        sch = mg.GreetingScheduler(cfg, self.store)
        names = [r["name"] for r in sch.rules()]
        self.assertEqual(names, ["早安"])

    def test_whitelist_dedupe(self):
        sch = mg.GreetingScheduler(
            {"greeting_enabled": True, "greeting_whitelist": ["a", "a", " b ", ""]},
            self.store,
        )
        self.assertEqual(sch.whitelist(), ["a", "b"])

    def test_whitelist_legacy_fallback(self):
        sch = mg.GreetingScheduler(
            {"greeting_enabled": True, "note_whitelist": ["old"]},
            self.store,
        )
        self.assertEqual(sch.whitelist(), ["old"])
        empty = mg.GreetingScheduler(
            {"greeting_enabled": True, "greeting_whitelist": [], "note_whitelist": ["old"]},
            self.store,
        )
        self.assertEqual(empty.whitelist(), [])

    def test_auto_targets_without_whitelist(self):
        now = time.time()
        self.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一", ts=now
        )
        self.store.touch_target(
            "aiocqhttp:FriendMessage:2", "aiocqhttp", "private", "", "u2", "私聊", ts=now
        )
        cfg = {"greeting": {
            "enabled": True, "auto_enabled": True, "whitelist": [],
            "auto": {"include_groups": True, "include_private": True,
                     "active_days": 14, "max_targets": 20, "min_messages": 1},
        }}
        sch = mg.GreetingScheduler(cfg, self.store)
        self.assertEqual(
            set(sch.targets()),
            {"aiocqhttp:GroupMessage:1", "aiocqhttp:FriendMessage:2"},
        )
        cfg["greeting"]["auto"]["include_groups"] = False
        self.assertEqual(sch.targets(), ["aiocqhttp:FriendMessage:2"])
        cfg["greeting"]["blacklist"] = ["aiocqhttp:FriendMessage:2"]
        self.assertEqual(sch.targets(), [])
        cfg["greeting"]["blacklist"] = []
        cfg["greeting"]["auto_enabled"] = False
        self.assertEqual(sch.targets(), [])
        cfg["greeting"]["whitelist"] = ["manual"]
        self.assertEqual(sch.targets(), ["manual"])

    def test_rebuild_auto_plan_and_outbox_retry(self):
        now = time.time()
        self.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一", ts=now
        )
        cfg = {"greeting": {
            "enabled": True, "auto_enabled": True, "whitelist": [],
            "auto": {"include_groups": True, "include_private": True,
                     "active_days": 14, "max_targets": 20, "min_messages": 1},
            "rules": [{"name": "早安", "base": "08:00", "before": 0,
                       "after": 30, "enabled": True}],
            "retry": {"max_attempts": 3, "interval_sec": 120},
        }}
        day = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        base = datetime.strptime(day + " 08:00", "%Y-%m-%d %H:%M").replace(
            tzinfo=timezone(timedelta(hours=8))).timestamp()
        sch = mg.GreetingScheduler(cfg, self.store)
        sch._fire_ts = lambda *a, **k: (base, base + 3600)
        sch.rebuild(base - 60)
        self.assertEqual(len(sch._plans), 1)
        plan = list(sch._plans.values())[0]
        self.assertEqual(plan.scope, "aiocqhttp:GroupMessage:1")
        self.assertGreater(plan.outbox_id, 0)
        due = sch.due(plan.fire_at + 1)
        self.assertEqual(len(due), 1)
        sch.mark_failed(due[0], plan.fire_at + 1, error="down")
        self.assertEqual(sch.due(plan.fire_at + 30), [])
        sch2 = mg.GreetingScheduler(cfg, self.store)
        sch2._fire_ts = lambda *a, **k: (base, base + 3600)
        sch2.rebuild(plan.fire_at + 2)
        restored = list(sch2._plans.values())[0]
        self.assertEqual(restored.attempts, 1)
        self.assertGreater(restored.next_try, plan.fire_at)
        self.assertEqual(len(sch2.due(plan.fire_at + 30)), 0)
        self.assertEqual(len(sch2.due(restored.next_try + 1)), 1)

    def test_resolve_tz(self):
        self.assertIsNotNone(mg.resolve_tz("Asia/Shanghai"))
        self.assertIsNotNone(mg.resolve_tz("UTC+8"))
        self.assertIsNotNone(mg.resolve_tz("UTC+08:00"))
        self.assertIsNotNone(mg.resolve_tz("gmt-5"))
        self.assertIsNotNone(mg.resolve_tz("UTC"))
        self.assertIsNone(mg.resolve_tz("Not/AZone"))


class LinkerTest(unittest.TestCase):
    def test_readonly_redline(self):
        lk = Linker(True)
        d = lk.probe()
        self.assertTrue(d["readonly"])
        self.assertFalse(d["writes_to_memory"])
        self.assertTrue(all("installed" in it for it in d["items"]))

    def test_no_write_api(self):
        # 源码里绝不能出现记忆写入桥接调用
        src = (ROOT / "mingzao" / "linker.py").read_text(encoding="utf-8")
        self.assertNotIn("record_external_memory", src)
        self.assertNotIn(".remember(", src)


class FakeRequest:
    def __init__(self, args=None, headers=None, body=None):
        self.args = args or {}
        self.headers = headers or {}
        self._body = body or {}

    async def get_json(self, silent=True):
        return dict(self._body)


class PanelApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LifeStore(Path(self.tmp.name))
        self.scheduler = None
        self.plugin = types.SimpleNamespace(
            config={"panel_token": ""}, store=self.store, version="0.5.1",
            scheduler=None, linker=None, plugin_name="astrbot_plugin_mingzao_miao",
        )
        self.api = pa.PanelApi(self.plugin, None)
        self.req = FakeRequest()

    async def _call(self, coro):
        with mock.patch.object(pa, "_web_request", self.req):
            return await coro

    async def test_overview(self):
        now = time.time()
        self.store.open_night("g", "u", now - 3600)
        self.store.add_note("g", "u", "x", "", now)
        res = await self._call(self.api.h_overview())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["notes"], 1)
        self.assertEqual(res["data"]["version"], "0.5.1")

    async def test_heatmap_past_month(self):
        ts = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc).timestamp()
        self.store.add_note("g", "u", "旧月份", "", ts)
        self.req = FakeRequest({"year": "2026", "month": "1"})
        res = await self._call(self.api.h_heatmap())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["days"][0]["notes"], 1)

    async def test_invalid_limit_uses_default(self):
        self.req = FakeRequest({"limit": "abc"})
        res = await self._call(self.api.h_notes())
        self.assertTrue(res["ok"])

    async def test_invalid_capsule_month(self):
        self.req = FakeRequest({"year": "2026", "month": "13"})
        res = await self._call(self.api.h_capsule())
        self.assertFalse(res["ok"])

    async def test_token_required_for_writes(self):
        self.plugin.config["panel_token"] = "secret"
        self.req = FakeRequest(body={"content": "无口令"})
        res = await self._call(self.api.h_note_add())
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], 401)
        self.req = FakeRequest(body={"content": "有口令", "token": "secret"})
        res = await self._call(self.api.h_note_add())
        self.assertTrue(res["ok"])

    async def test_token_via_header(self):
        self.plugin.config["panel_token"] = "secret"
        self.req = FakeRequest(headers={"X-Panel-Token": "secret"},
                               body={"content": "头口令"})
        res = await self._call(self.api.h_note_add())
        self.assertTrue(res["ok"])

    async def test_session_update_and_delete(self):
        s = self.store.open_night("g", "u", time.time() - 8 * 3600)
        self.req = FakeRequest(body={"id": s["id"], "sleep_hours": 8})
        res = await self._call(self.api.h_session_update())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["state"], "closed")
        self.assertAlmostEqual(res["data"]["sleep_hours"], 8.0, places=2)
        self.assertIsNotNone(res["data"]["morning_at"])
        self.req = FakeRequest(body={"id": s["id"]})
        res = await self._call(self.api.h_session_delete())
        self.assertTrue(res["ok"])
        self.assertIsNone(self.store.get_session(s["id"]))

    async def test_session_update_bad_hours(self):
        s = self.store.open_night("g", "u", time.time() - 8 * 3600)
        self.req = FakeRequest(body={"id": s["id"], "sleep_hours": 99})
        res = await self._call(self.api.h_session_update())
        self.assertFalse(res["ok"])

    async def test_note_delete(self):
        row = self.store.add_note("g", "u", "待删", "")
        self.req = FakeRequest(body={"id": row["id"]})
        res = await self._call(self.api.h_note_delete())
        self.assertTrue(res["ok"])
        self.assertIsNone(self.store.get_note(row["id"]))

    async def test_targets_and_send_logs_api(self):
        now = time.time()
        self.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一", ts=now
        )
        self.store.add_send_log(
            "aiocqhttp:GroupMessage:1", "早安", self.store.day_key(now),
            status="success", message="hi", ts=now,
        )
        self.req = FakeRequest({"scope_type": "group"})
        res = await self._call(self.api.h_targets())
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["data"]["targets"]), 1)
        self.req = FakeRequest({"days": "1"})
        res = await self._call(self.api.h_send_logs())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["counts"]["success"], 1)

    async def test_target_add_toggle_delete(self):
        self.plugin.config["panel_token"] = "secret"
        self.req = FakeRequest(body={
            "umo": "aiocqhttp:GroupMessage:9", "token": "secret"
        })
        res = await self._call(self.api.h_target_add())
        self.assertTrue(res["ok"])
        self.assertIsNotNone(self.store.get_target("aiocqhttp:GroupMessage:9"))
        self.req = FakeRequest(body={
            "umo": "aiocqhttp:GroupMessage:9", "enabled": False, "token": "secret"
        })
        res = await self._call(self.api.h_target_toggle())
        self.assertTrue(res["ok"])
        self.assertEqual(
            self.store.get_target("aiocqhttp:GroupMessage:9")["enabled"], 0
        )
        self.req = FakeRequest(body={
            "umo": "aiocqhttp:GroupMessage:9", "token": "secret"
        })
        res = await self._call(self.api.h_target_delete())
        self.assertTrue(res["ok"])
        self.assertIsNone(self.store.get_target("aiocqhttp:GroupMessage:9"))

    async def test_target_write_requires_token(self):
        self.plugin.config["panel_token"] = "secret"
        self.req = FakeRequest(body={"umo": "u"})
        res = await self._call(self.api.h_target_toggle())
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], 401)

    async def test_diagnose_and_broadcast_preview(self):
        self.plugin.diagnose = lambda: {"enabled": True}
        res = await self._call(self.api.h_diagnose())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["enabled"], True)
        self.plugin.scheduler = types.SimpleNamespace(targets=lambda: ["u1", "u2"])
        self.req = FakeRequest(body={"kind": "morning", "confirm": False})
        res = await self._call(self.api.h_broadcast())
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["count"], 2)

    async def test_target_test_api(self):
        self.store.touch_target("umo:1", "", "private", "", "u", "n")
        called = []

        async def fake_send(plan):
            called.append(plan)
            return True

        self.plugin._send_greeting = fake_send
        self.req = FakeRequest(body={"umo": "umo:1", "kind": "night"})
        res = await self._call(self.api.h_target_test())
        self.assertTrue(res["ok"])
        self.assertEqual(called[0].rule, "晚安")

    async def test_register_and_unregister(self):
        registered = []

        class Ctx:
            def __init__(self):
                self.registered_web_apis = registered

            def register_web_api(self, path, handler, methods, desc):
                registered.append((path, handler, methods, desc))

        ctx = Ctx()
        done = self.api.register(ctx)
        self.assertEqual(len(done), len(self.api.routes()))
        self.assertTrue(all(r[0].startswith("astrbot_plugin_mingzao_miao/panel/")
                            for r in registered))
        removed = self.api.unregister(ctx)
        self.assertGreater(removed, 0)
        self.assertEqual(registered, [])


class PluginUnitTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        _install_astrbot_stubs()
        import importlib
        cls.pkg = importlib.import_module("astrbot_plugin_mingzao_miao")

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.Ming = self.pkg.MingzaoMiaoPlugin
        self.patcher = mock.patch.object(
            self.Ming, "_resolve_data_dir",
            staticmethod(lambda: Path(self.tmp.name)),
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def _cfg(self, **extra):
        cfg = FakeConfig(extra)
        return cfg

    async def test_migration_from_note_whitelist(self):
        LifeStore(Path(self.tmp.name))  # 模拟 v0.1.0 已存在的数据库
        cfg = self._cfg(note_whitelist=["aiocqhttp:GroupMessage:1"],
                        greeting_whitelist=[])
        p = self.Ming(FakeContext(), cfg)
        self.assertEqual(cfg["greeting_whitelist"], ["aiocqhttp:GroupMessage:1"])
        self.assertEqual(cfg["note_whitelist"], [])
        self.assertGreaterEqual(cfg.saved, 1)
        self.assertIsNotNone(p)

    async def test_static_and_llm_reply(self):
        p = self.Ming(FakeContext(), self._cfg(
            reply_mode="static", static_morning="早呀 {name}"))
        self.assertEqual(await p._compose_reply("morning", "小明"), "早呀 小明")

        ctx = FakeContext(FakeProvider(text="LLM早安"))
        p2 = self.Ming(ctx, self._cfg(reply_mode="llm"))
        self.assertEqual(await p2._compose_reply("morning", "小明"), "LLM早安")
        self.assertEqual(ctx.provider.calls[0][1], p2._llm_system_prompt())
        self.assertIn("小明", ctx.provider.calls[0][0])

        ctx2 = FakeContext(FakeProvider(fail=True))
        p3 = self.Ming(ctx2, self._cfg(reply_mode="llm"))
        fallback = await p3._compose_reply("night", "")
        values = p3._template_values("night", name="你")
        rendered = [p3._render_template(t, values) for t in p3._template_pool("night")]
        self.assertIn(fallback, rendered)

    async def test_template_pool_and_no_repeat(self):
        p = self.Ming(FakeContext(), self._cfg(
            reply_mode="static",
            static_morning="甲 {name}\n# 注释行\n乙 {name}\n丙 {name}",
        ))
        self.assertEqual(p._template_pool("morning"), ["甲 {name}", "乙 {name}", "丙 {name}"])
        picks = [await p._compose_reply("morning", "小明") for _ in range(6)]
        self.assertTrue(all(x in ("甲 小明", "乙 小明", "丙 小明") for x in picks))
        for a, b in zip(picks, picks[1:]):
            self.assertNotEqual(a, b)

    async def test_custom_template_preserved_and_migrated(self):
        p = self.Ming(FakeContext(), self._cfg(static_morning="自定义早安 {name}"))
        self.assertEqual(p._template_pool("morning"), ["自定义早安 {name}"])
        LifeStore(Path(self.tmp.name) / "mig")
        self.mig_patcher = mock.patch.object(
            self.Ming, "_resolve_data_dir",
            staticmethod(lambda: Path(self.tmp.name) / "mig"),
        )
        self.mig_patcher.start()
        self.addCleanup(self.mig_patcher.stop)
        cfg = self._cfg(
            static_morning="早上好~ 今天也要顺顺利利哦",
            static_night="晚安~ 好好睡，明天见",
        )
        p2 = self.Ming(FakeContext(), cfg)
        self.assertGreater(len(p2._template_pool("morning")), 5)
        self.assertGreater(len(p2._template_pool("night")), 5)
        self.assertGreaterEqual(cfg.saved, 1)

    async def test_template_variables_and_goal(self):
        p = self.Ming(FakeContext(), self._cfg(
            sleep_goal_hours=8,
            static_morning="睡{sleep_hours}/目标{goal}/差{goal_diff}/平均{avg_sleep}/连{streak}天/累计{days}天/{weekday}/{name}",
        ))
        now = time.time()
        self.store = p.store
        s = p.store.open_night("group:g", "u", now - 8 * 3600)
        row = p.store.close_with_morning("group:g", "u", now)
        self.assertIsNotNone(row)
        ev = types.SimpleNamespace(
            unified_msg_origin="umo:1", get_group_id=lambda: "g",
            get_session_id=lambda: "s1", get_sender_id=lambda: "u",
            get_sender_name=lambda: "小明",
        )
        text = await p._compose_reply("morning", "小明", event=ev, session=row)
        self.assertIn("睡8/目标8/差+0.0/平均8/连1天/累计1天/", text)
        self.assertIn("小明", text)
        self.assertEqual(s["state"], "open")

    async def test_mixed_mode(self):
        ctx = FakeContext(FakeProvider(text="混合LLM"))
        p = self.Ming(ctx, self._cfg(
            reply_mode="mixed", mixed_llm_chance=1, static_morning="模板{name}"))
        self.assertEqual(await p._compose_reply("morning", "小明"), "混合LLM")
        ctx2 = FakeContext(FakeProvider(text="不该调用"))
        p0 = self.Ming(ctx2, self._cfg(
            reply_mode="mixed", mixed_llm_chance=0, static_morning="模板{name}"))
        self.assertEqual(await p0._compose_reply("morning", "小明"), "模板小明")
        self.assertEqual(ctx2.provider.calls, [])

    async def test_custom_llm_prompts(self):
        ctx = FakeContext(FakeProvider(text="OK"))
        p = self.Ming(ctx, self._cfg(
            reply_mode="llm", llm_system_prompt="SYS",
            llm_reply_prompt="PROMPT {label} {name} {time}",
            llm_analysis_prompt="分析 {days} {closed} {avg_sleep_hours} {goal_hours}",
        ))
        out = await p._compose_reply("night", "小明")
        self.assertEqual(out, "OK")
        prompt, system, _kwargs = ctx.provider.calls[0]
        self.assertEqual(system, "SYS")
        self.assertTrue(prompt.startswith("PROMPT 晚安 小明 "))
        analysis = await p._analysis_text(
            {"closed": 2, "avg_sleep_hours": 7.5, "top_users": []}, 7
        )
        self.assertEqual(analysis, "OK")
        self.assertEqual(ctx.provider.calls[1][0], "分析 7 2 7.5 未设置")

    async def test_record_and_goal_commands(self):
        p = self.Ming(FakeContext(), self._cfg(sleep_goal_hours=8))
        now = time.time()
        p.store.open_night("group:g", "u", now - 8 * 3600)
        p.store.close_with_morning("group:g", "u", now)
        p.store.add_note("group:g", "u", "今天不错", "", now)
        ev = types.SimpleNamespace(
            unified_msg_origin="umo:1", is_admin=lambda: True,
            get_group_id=lambda: "g", get_session_id=lambda: "s1",
            get_sender_id=lambda: "u", plain_result=lambda text: text,
        )
        out = []
        async for item in p._dispatch(ev, "统计"):
            out.append(item)
        self.assertIn("睡眠目标 8h", out[0])
        out = []
        async for item in p._dispatch(ev, "记录 7"):
            out.append(item)
        self.assertIn("近 7 天记录", out[0])
        self.assertIn("平均睡眠", out[0])
        self.assertIn("连续记录", out[0])
        out = []
        async for item in p._dispatch(ev, "状态"):
            out.append(item)
        self.assertIn("连续记录 1 天", out[0])

    async def test_rule_fallback_uses_fallback_template(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg(
            greeting_enabled=True,
            greeting_rules=[{
                "name": "午安", "slot": "noon", "base": "12:00",
                "before": 0, "after": 0, "enabled": True,
                "prompt": "发午间问候", "fallback": "自定义午安 {name}",
            }],
        ))
        day = p.store.day_key()
        plan = mg.Plan(scope="umo:1", rule="午安", fire_at=0,
                       window_end=time.time() + 60, day=day)
        await p._send_greeting(plan)
        self.assertEqual(ctx.sent_messages[0][1], "自定义午安 你")
        self.assertTrue(p.store.has_sent("umo:1", "午安", day))

    async def test_provider_by_id(self):
        ctx = FakeContext(FakeProvider(text="OK"))
        p = self.Ming(ctx, self._cfg(llm_provider_id="p1"))
        self.assertEqual(await p._llmText("hi"), "OK")
        self.assertEqual(ctx.by_id_calls, ["p1"])

    async def test_on_message_records_and_replies(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg(reply_mode="static", static_night="晚安 {name}"))
        sent = []

        async def send(chain):
            sent.append(chain.msg)

        ev = types.SimpleNamespace(
            message_str="晚安啦", unified_msg_origin="umo:1",
            get_group_id=lambda: "", get_session_id=lambda: "s1",
            get_sender_id=lambda: "u1", get_sender_name=lambda: "小明",
            send=send,
        )
        await p.on_message(ev)
        self.assertEqual(p.store.counts()["sessions"], 1)
        self.assertEqual(sent, ["晚安 小明"])

    async def test_on_message_ignores_self_command_and_long_text(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg(reply_mode="static", static_night="晚安 {name}"))
        sent = []

        def make_event(text, sender="u1", self_id=""):
            async def send(chain):
                sent.append(chain.msg)

            return types.SimpleNamespace(
                message_str=text, unified_msg_origin="umo:1",
                get_group_id=lambda: "", get_session_id=lambda: "s1",
                get_sender_id=lambda: sender, get_sender_name=lambda: "小明",
                get_self_id=lambda: self_id,
                send=send,
            )

        await p.on_message(make_event("我昨天说了晚安"))
        await p.on_message(make_event("/早晚安 广播 晚安"))
        await p.on_message(make_event("晚安", sender="u1", self_id="u1"))
        self.assertEqual(p.store.counts()["sessions"], 0)
        self.assertEqual(sent, [])

        await p.on_message(make_event("晚安！"))
        self.assertEqual(p.store.counts()["sessions"], 1)
        self.assertEqual(sent, ["晚安 小明"])

        await p.on_message(make_event("晚安"))
        self.assertEqual(p.store.counts()["sessions"], 1)
        self.assertEqual(sent, ["晚安 小明"])

    async def test_note_whitelist(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg(note_whitelist=["umo:1"]))
        allowed = types.SimpleNamespace(unified_msg_origin="umo:1")
        denied = types.SimpleNamespace(unified_msg_origin="umo:2")
        self.assertTrue(p._note_allowed(allowed))
        self.assertFalse(p._note_allowed(denied))
        p2 = self.Ming(ctx, self._cfg(note_whitelist=[]))
        self.assertTrue(p2._note_allowed(denied))

    async def test_toggle_whitelist(self):
        ctx = FakeContext()
        cfg = self._cfg(greeting_enabled=True)
        p = self.Ming(ctx, cfg)
        ev = types.SimpleNamespace(unified_msg_origin="umo:1")
        msg = p._toggle_whitelist(ev, True)
        self.assertIn("umo:1", cfg["greeting_whitelist"])
        self.assertIn("加入", msg)
        self.assertEqual(p.scheduler.whitelist(), ["umo:1"])
        self.assertGreaterEqual(cfg.saved, 1)
        p._toggle_whitelist(ev, False)
        self.assertEqual(cfg["greeting_whitelist"], [])

    async def test_edit_session_command(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg())
        s = p.store.open_night("g", "u", time.time() - 8 * 3600)
        ev = types.SimpleNamespace(
            unified_msg_origin="umo:1", is_admin=lambda: True,
            get_group_id=lambda: "g", get_session_id=lambda: "s1",
            get_sender_id=lambda: "u", plain_result=lambda text: text,
        )
        out = []
        async for r in p._dispatch(ev, f"修正 {s['id']} 7.5"):
            out.append(r)
        self.assertIn("已修正会话", out[0])
        row = p.store.get_session(s["id"])
        self.assertEqual(row["state"], "closed")
        self.assertAlmostEqual(row["sleep_hours"], 7.5, places=2)

    async def test_send_greeting_success_and_failure(self):
        ctx = FakeContext()
        p = self.Ming(ctx, self._cfg(reply_mode="static"))
        day = p.store.day_key()
        plan = mg.Plan(scope="umo:1", rule="早安", fire_at=0, window_end=time.time() + 60,
                       day=day)
        await p._send_greeting(plan)
        self.assertEqual(len(ctx.sent_messages), 1)
        self.assertTrue(p.store.has_sent("umo:1", "早安", day))
        self.assertTrue(plan.used)

        ctx2 = FakeContext(FakeProvider(fail=True), send_fail=True)
        p2 = self.Ming(ctx2, self._cfg(reply_mode="static"))
        plan2 = mg.Plan(scope="umo:2", rule="早安", fire_at=0, window_end=time.time() + 60,
                        day=day)
        await p2._send_greeting(plan2)
        self.assertEqual(plan2.attempts, 1)
        self.assertFalse(plan2.used)

    async def test_config_layout_migration(self):
        cfg = self._cfg(
            greeting_enabled=True, greeting_whitelist=["u1"],
            reply_mode="llm", static_morning="custom {name}",
            panel_token="secret", sleep_goal_hours=8,
        )
        p = self.Ming(FakeContext(), cfg)
        self.assertTrue(cfg["greeting"]["enabled"])
        self.assertFalse(cfg["greeting"]["auto_enabled"])
        self.assertEqual(cfg["greeting"]["whitelist"], ["u1"])
        self.assertEqual(cfg["reply"]["mode"], "llm")
        self.assertEqual(cfg["reply"]["static_morning"], "custom {name}")
        self.assertEqual(cfg["advanced"]["panel_token"], "secret")
        self.assertEqual(cfg["stats"]["sleep_goal_hours"], 8)
        self.assertTrue(cfg["greeting_enabled"])
        self.assertGreaterEqual(cfg.saved, 1)
        self.assertEqual(p._cfg("reply.mode"), "llm")
        self.assertEqual(p._cfg("advanced.panel_token"), "secret")

    async def test_auto_discovery_and_send_without_whitelist(self):
        cfg = self._cfg()
        cfg["greeting"] = {
            "enabled": True, "auto_enabled": True, "whitelist": [],
            "auto": {"include_groups": True, "include_private": True,
                     "active_days": 14, "max_targets": 20, "min_messages": 1},
            "rules": [{"name": "早安", "slot": "morning", "base": "08:00",
                       "before": 0, "after": 0, "prompt": "", "fallback": "",
                       "enabled": True}],
            "send_interval_ms": 0,
        }
        ctx = FakeContext()
        p = self.Ming(ctx, cfg)
        ev = types.SimpleNamespace(
            message_str="随便聊聊", unified_msg_origin="aiocqhttp:GroupMessage:1",
            get_group_id=lambda: "1", get_session_id=lambda: "s1",
            get_sender_id=lambda: "u1", get_sender_name=lambda: "小明",
        )
        await p.on_message(ev)
        target = p.store.get_target("aiocqhttp:GroupMessage:1")
        self.assertIsNotNone(target)
        self.assertEqual(target["scope_type"], "group")
        self.assertIn("aiocqhttp:GroupMessage:1", p.scheduler.targets())
        p.scheduler.rebuild(time.time())
        self.assertIn("aiocqhttp:GroupMessage:1|早安", p.scheduler._plans)
        plan = p.scheduler._plans["aiocqhttp:GroupMessage:1|早安"]
        plan.fire_at = time.time() - 1
        plan.window_end = time.time() + 60
        plan.used = False
        self.assertTrue(await p._send_greeting(plan))
        self.assertEqual(ctx.sent_messages[0][0], "aiocqhttp:GroupMessage:1")
        logs = p.store.list_send_logs(limit=5)
        self.assertEqual(logs[0]["status"], "success")
        self.assertEqual(logs[0]["trigger"], "scheduled")

    async def test_send_logs_and_diagnose(self):
        ctx = FakeContext(send_fail=True)
        p = self.Ming(ctx, self._cfg(greeting_enabled=True))
        day = p.store.day_key()
        plan = mg.Plan(scope="umo:1", rule="早安", fire_at=0,
                       window_end=time.time() + 60, day=day)
        self.assertFalse(await p._send_greeting(plan))
        self.assertEqual(plan.attempts, 1)
        logs = p.store.list_send_logs(status="failed")
        self.assertEqual(len(logs), 1)
        self.assertIn("platform down", logs[0]["error"])
        d = p.diagnose()
        self.assertTrue(d["send_message"])
        self.assertEqual(d["recent"]["failed"], 1)
        self.assertIn("诊断", p.diagnose_text())

    async def test_broadcast_two_step(self):
        cfg = self._cfg()
        cfg["greeting"] = {
            "enabled": True, "auto_enabled": True, "whitelist": [],
            "auto": {"include_groups": True, "include_private": True,
                     "active_days": 14, "max_targets": 20, "min_messages": 1},
            "send_interval_ms": 0,
        }
        ctx = FakeContext()
        p = self.Ming(ctx, cfg)
        p.store.touch_target("aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一")
        p.store.touch_target("aiocqhttp:GroupMessage:2", "aiocqhttp", "group", "2", "u2", "群二")
        ev = types.SimpleNamespace(
            unified_msg_origin="umo:admin", is_admin=lambda: True,
            plain_result=lambda text: text,
        )
        out = []
        async for r in p._dispatch(ev, "广播 早"):
            out.append(r)
        self.assertIn("2 个目标", out[0])
        self.assertEqual(ctx.sent_messages, [])
        out = []
        async for r in p._dispatch(ev, "广播 早 确认"):
            out.append(r)
        self.assertIn("成功 2", out[0])
        self.assertEqual(len(ctx.sent_messages), 2)
        out = []
        async for r in p._dispatch(ev, "广播 早 确认"):
            out.append(r)
        self.assertIn("跳过 2", out[0])

    async def test_toggle_target_disables_auto(self):
        cfg = self._cfg(greeting_enabled=True)
        p = self.Ming(FakeContext(), cfg)
        p.store.touch_target(
            "aiocqhttp:GroupMessage:1", "aiocqhttp", "group", "1", "u1", "群一"
        )
        ev = types.SimpleNamespace(
            unified_msg_origin="aiocqhttp:GroupMessage:1",
            get_group_id=lambda: "1", get_session_id=lambda: "s1",
            get_sender_id=lambda: "u1", get_sender_name=lambda: "小明",
        )
        msg = p._toggle_whitelist(ev, False)
        self.assertIn("关闭", msg)
        self.assertEqual(
            p.store.get_target("aiocqhttp:GroupMessage:1")["enabled"], 0
        )
        self.assertEqual(p.scheduler.targets(), [])


class FakeConfig(dict):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.saved = 0

    def save_config(self):
        self.saved += 1


class FakeProvider:
    def __init__(self, text=None, fail=False):
        self.text = text
        self.fail = fail
        self.calls = []

    async def text_chat(self, prompt=None, system_prompt=None, **kwargs):
        self.calls.append((prompt, system_prompt, kwargs))
        if self.fail:
            raise RuntimeError("provider down")
        return types.SimpleNamespace(completion_text=self.text)


class FakeContext:
    def __init__(self, provider=None, send_fail=False):
        self.provider = provider
        self.send_fail = send_fail
        self.sent_messages = []
        self.by_id_calls = []

    def get_using_provider(self, *a):
        return self.provider

    def get_provider_by_id(self, pid):
        self.by_id_calls.append(pid)
        return self.provider if pid == "p1" else None

    async def send_message(self, session, chain):
        if self.send_fail:
            raise RuntimeError("platform down")
        self.sent_messages.append((session, chain.msg))
        return True


class IntegrityTest(unittest.TestCase):
    def test_metadata(self):
        meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
        self.assertIn("name: astrbot_plugin_mingzao_miao", meta)
        self.assertIn("target: plugin_page", meta)
        self.assertIn("version: 0.5.1", meta)

    def test_author_and_repo(self):
        import yaml
        m = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf-8"))
        self.assertEqual(m["author"], "娜莉灵")
        self.assertEqual(m["repo"], "https://github.com/AshCond/astrbot_plugin_mingzao_miao")
        self.assertNotIn("maopao", m["repo"])

    def test_conf_schema(self):
        conf = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
        self.assertIn("good_morning_patterns", conf)
        self.assertIn("greeting_enabled", conf)
        self.assertIn("greeting_whitelist", conf)
        self.assertIn("note_whitelist", conf)
        self.assertIn("linker_enabled", conf)
        self.assertIn("mixed_llm_chance", conf)
        self.assertIn("sleep_goal_hours", conf)
        self.assertIn("llm_system_prompt", conf)
        self.assertIn("llm_reply_prompt", conf)
        self.assertIn("llm_analysis_prompt", conf)
        self.assertIn("static_noon", conf)
        self.assertIn("mixed", conf["reply_mode"]["options"])
        self.assertGreaterEqual(len(conf["static_morning"]["default"].splitlines()), 5)
        self.assertGreaterEqual(len(conf["static_night"]["default"].splitlines()), 5)
        self.assertEqual(len(conf["greeting_rules"]["default"]), 3)
        self.assertNotIn("llm_temperature", conf)
        self.assertNotIn("llm_max_tokens", conf)
        self.assertEqual(conf["greeting"]["type"], "object")
        auto = conf["greeting"]["items"]["auto"]
        self.assertEqual(auto["type"], "object")
        self.assertTrue(auto["collapsed"])
        self.assertEqual(auto["condition"], {"enabled": True, "auto_enabled": True})
        self.assertTrue(conf["greeting_enabled"]["invisible"])
        self.assertIn("auto_enabled", conf["greeting"]["items"])
        self.assertIn("quiet_hours", conf["greeting"]["items"])
        self.assertEqual(conf["advanced"]["items"]["log_retention_days"]["default"], 30)
        provider = conf["reply"]["items"]["llm"]["items"]["provider_id"]
        self.assertEqual(provider["type"], "string")
        self.assertEqual(provider.get("_special"), "select_provider")

    def test_conf_types_supported(self):
        allowed = {"int", "float", "bool", "string", "text", "list",
                   "file", "object", "template_list", "dict"}
        conf = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

        def walk(items, path=""):
            for key, item in items.items():
                self.assertIn(item["type"], allowed,
                              f"{path}{key} 用了不支持的类型 {item['type']}")
                if item["type"] == "object":
                    self.assertIn("items", item, f"{path}{key} 缺少 items")
                    walk(item["items"], path + key + ".")

        walk(conf)
        self.assertNotIn('"type": "select"', (ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

    def test_panel_views_assets(self):
        view = ROOT / "views" / "panel"
        html = (view / "index.html").read_text(encoding="utf-8")
        css = (view / "style.css").read_text(encoding="utf-8")
        js = (view / "panel.js").read_text(encoding="utf-8")
        self.assertIn("introFade 3s", css)
        self.assertIn("backdrop-filter", css)
        self.assertIn('id="intro"', html)
        self.assertIn("时光胶囊", html)
        self.assertIn("/api/plugin/page/bridge-sdk.js", html)
        self.assertIn("AstrBotPluginView", js)
        self.assertIn('"panel"', js)
        self.assertFalse((ROOT / "web").exists())

    def test_readme_and_changelog(self):
        rd = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("<details>", rd)
        self.assertIn("已失效", rd)
        self.assertIn("时光胶囊", rd)
        self.assertIn("CHANGELOG.md", rd)
        self.assertIn("logo.png", rd)
        cl = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("给后续改这个仓库的 AI 看", cl)
        self.assertIn("## v0.3.0", cl)
        self.assertIn("## v0.4.0", cl)
        self.assertIn("## v0.4.1", cl)
        self.assertIn("## v0.5.0", cl)
        self.assertIn("## v0.5.1", cl)
        self.assertIn("用户可观察", cl)
        self.assertIn("测试", cl)

    def test_logo_png(self):
        import struct
        path = ROOT / "logo.png"
        data = path.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual((width, height), (512, 512))
        self.assertLess(len(data), 500 * 1024)

    def test_no_memory_import_in_code(self):
        for p in (ROOT / "main.py", ROOT / "mingzao" / "store.py"):
            src = p.read_text(encoding="utf-8")
            self.assertNotIn("record_external_memory", src)

    def test_version_consistency(self):
        self.assertIn('__version__ = "0.5.1"', (ROOT / "__init__.py").read_text(encoding="utf-8"))
        self.assertIn('CORE_VERSION = "0.5.1"',
                      (ROOT / "mingzao" / "__init__.py").read_text(encoding="utf-8"))


class ImportTest(unittest.TestCase):
    def test_package_import_no_circular(self):
        """复现 AstrBot 加载路径：注入最小 astrbot 替身后 import 整个包。"""
        import subprocess
        script = r'''
import sys, types
astrbot = types.ModuleType("astrbot")
api = types.ModuleType("astrbot.api")
api.logger = types.SimpleNamespace(
    info=lambda *a: None, warning=lambda *a: None,
    error=lambda *a: None, debug=lambda *a: None)
event = types.ModuleType("astrbot.api.event")
class AstrMessageEvent: pass
class MessageChain:
    def message(self, *a): return self
class _Filter:
    class EventMessageType:
        ALL = "all"; GROUP_MESSAGE = "group"; PRIVATE_MESSAGE = "private"
    def event_message_type(self, *a, **k): return lambda f: f
    def command(self, *a, **k): return lambda f: f
    def on_llm_request(self, *a, **k): return lambda f: f
    def on_llm_response(self, *a, **k): return lambda f: f
    def custom_filter(self, *a, **k): return lambda f: f
event.AstrMessageEvent = AstrMessageEvent
event.MessageChain = MessageChain
event.filter = _Filter()
star = types.ModuleType("astrbot.api.star")
class Context: pass
class Star:
    def __init__(self, context): self.context = context
star.Context = Context
star.Star = Star
web = types.ModuleType("astrbot.api.web")
web.json_response = None
web.request = None
astrbot.api = api
api.event = event
api.star = star
api.web = web
sys.modules["astrbot"] = astrbot
sys.modules["astrbot.api"] = api
sys.modules["astrbot.api.event"] = event
sys.modules["astrbot.api.star"] = star
sys.modules["astrbot.api.web"] = web
sys.path.insert(0, r"ROOTPATH")
import astrbot_plugin_mingzao_miao as pkg
assert pkg.__version__ == "0.5.1", pkg.__version__
assert pkg.MingzaoMiaoPlugin is not None
print("IMPORT_OK", pkg.__version__)
'''.replace("ROOTPATH", str(ROOT.parent))
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"import 失败:\n{r.stdout}\n{r.stderr}")
        self.assertIn("IMPORT_OK", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
