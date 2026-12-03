"""Tests for the team-manager roles (scout/TEAM.md): analyst, comment
manager, photo manager, coordinator. Stdlib unittest, no network, no
Threads API calls."""
import datetime
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="threads_team_test_", ignore_cleanup_errors=True)
os.environ["DATA_DIR"] = _TMP.name
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["CLAUDE_API_KEY"] = "test-claude-key"
os.environ["THREADS_ACCESS_TOKEN"] = "test-threads-token"
os.environ["THREADS_USER_ID"] = "123456"

import analyst  # noqa: E402
import bot  # noqa: E402
import comment_manager as cm  # noqa: E402
import coordinator  # noqa: E402
import photo_manager as pm  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def _post(pid, ts, kind="trend", topic="t", views=100, likes=5, replies=2,
          reposts=1, stats_ts=None, deleted=0):
    return {"id": pid, "ts": ts, "kind": kind, "topic": topic, "text": "x",
            "views": views, "likes": likes, "replies": replies,
            "reposts": reposts, "quotes": 0, "shares": 0,
            "stats_ts": stats_ts if stats_ts is not None else ts + 3600,
            "deleted": deleted}


class TestAnalyst(unittest.TestCase):
    def test_engagement_rate(self):
        self.assertEqual(analyst.engagement_rate(0, 5, 2, 1), 0.0)
        self.assertAlmostEqual(analyst.engagement_rate(100, 5, 2, 1), 0.08)
        self.assertEqual(analyst.engagement_rate(None), 0.0)

    def test_classify_against_own_median(self):
        self.assertEqual(analyst.classify_post(0.20, 0.05), "хит")
        self.assertEqual(analyst.classify_post(0.02, 0.05), "әлсіз")
        self.assertEqual(analyst.classify_post(0.05, 0.05), "орташа")
        self.assertEqual(analyst.classify_post(0.06, 0.0), "хит")

    def test_summarize_excludes_unmeasured(self):
        now = int(datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY).timestamp())
        rows = [
            _post("p1", now - 86400, views=1000, likes=50, replies=20, reposts=10),
            _post("p2", now - 2 * 86400, views=100, likes=1, replies=0, reposts=0),
            _post("p3", now - 3 * 86400, views=0, likes=0, replies=0, reposts=0, stats_ts=0),
            _post("p4", now - 40 * 86400, views=5000, likes=500, replies=100, reposts=50),  # outside 7d
        ]
        s = analyst.summarize_posts(rows, days=7, now_ts=now)
        self.assertEqual(s["posts_total"], 3)          # p4 outside the window
        self.assertEqual(s["posts_measured"], 2)       # p3 unmeasured
        self.assertAlmostEqual(s["coverage"], 2 / 3)
        self.assertEqual(s["total_views"], 1100)
        self.assertFalse(s["ranked_enough"])          # <3 measured posts
        self.assertEqual(s["best"], [])

    def test_summarize_ranks_hits_and_worst(self):
        now = int(datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY).timestamp())
        rows = [
            _post("hit", now - 86400, kind="useful", topic="хит", views=1000,
                  likes=200, replies=50, reposts=30),
            _post("mid", now - 2 * 86400, kind="trend", topic="орта", views=500,
                  likes=10, replies=5, reposts=2),
            _post("flop", now - 3 * 86400, kind="service", topic="әлсіз", views=800,
                  likes=2, replies=0, reposts=0),
            _post("mid2", now - 4 * 86400, kind="trend", topic="орта2", views=400,
                  likes=8, replies=4, reposts=1),
        ]
        s = analyst.summarize_posts(rows, days=7, now_ts=now)
        self.assertTrue(s["ranked_enough"])
        self.assertEqual(s["best"][0]["id"], "hit")
        self.assertEqual(s["best"][0]["verdict"], "хит")
        self.assertEqual(s["worst"][0]["id"], "flop")
        self.assertIn("useful", s["by_kind"])
        self.assertAlmostEqual(s["by_kind"]["useful"]["avg_er"], 0.28)

    def test_analyze_db_and_digest(self):
        db = os.path.join(_TMP.name, "agent_studentswork.kz.db")
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT,"
                  " views INTEGER, likes INTEGER, replies INTEGER, reposts INTEGER, quotes INTEGER,"
                  " shares INTEGER, stats_ts INTEGER, deleted INTEGER)")
        c.execute("CREATE TABLE replies(id TEXT PRIMARY KEY, ts INTEGER, post_id TEXT, username TEXT,"
                  " comment TEXT, answer TEXT, reply_id TEXT)")
        day = datetime.date.today()
        day_s = day.isoformat()
        start = int(datetime.datetime(day.year, day.month, day.day, tzinfo=ALMATY).timestamp())
        c.execute("INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("p1", start + 3600, "trend", "t1", "x", 300, 15, 6, 3, 0, 0, start + 7200, 0))
        c.execute("INSERT INTO replies VALUES(?,?,?,?,?,?,?)",
                  ("c1", start + 4000, "p1", "u", "?", "a", "r1"))
        c.commit()
        c.close()
        plan = {"slots": [start + 3600, start + 7200], "done": [start + 3600],
                "skipped": [], "failed": []}
        s = analyst.analyze_account_db(db, plan, day_s, days=7)
        self.assertEqual(s["plan"]["slots"], 2)
        self.assertEqual(s["plan"]["done"], 1)
        self.assertEqual(s["posts"]["posts_total"], 1)
        self.assertEqual(s["replies_7d"], 1)
        d = analyst.daily_digest(db, plan, day_s)
        self.assertEqual(d["posts_today"], 1)
        self.assertEqual(d["measured_today"], 1)
        self.assertEqual(d["best_today"]["id"], "p1")
        self.assertIsNone(analyst.analyze_account_db("/nonexistent/x.db", {}, "2026-11-21").get("posts"))

    def test_weekly_markdown_states_limits(self):
        s = {"plan": {"slots": 5, "done": 4, "skipped": 1, "failed": 0},
             "posts": analyst.summarize_posts([], days=7),
             "replies_7d": 0}
        md = analyst.render_weekly_markdown(s, "studentswork.kz", "2026-11-21")
        self.assertIn("@studentswork.kz", md)
        self.assertIn("рейтингі жоқ", md)
        self.assertIn("Не істеу керек", md)
        path = analyst.write_weekly_report(_TMP.name, "studentswork.kz", "2026-11-21", md)
        self.assertTrue(os.path.exists(path))
        self.assertIn("analytics-2026-11-21-studentswork.kz.md", path)


class FakeBot:
    """Minimal stand-in for the bot module (comment manager never imports bot)."""

    def __init__(self):
        self.MY_USERNAME = "studentswork.kz"
        self.calls = []
        self.events = []
        self.state = {"pending": {}, "scout": {"day": "2026-11-21", "n": 2},
                      "outreach": {"day": "2026-11-21", "n": 3}, "replied": []}
        self.replies_today = 4
        self.approvals = (1, 0)          # (count, oldest ts)
        self.last_reply_ts = None
        self.posts_today = 5
        self.kv = {}

    def kv_get(self, k, default=None):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v

    def cmd_reply(self, dry=False):
        self.calls.append(("reply", dry))

    def cmd_followups(self):
        self.calls.append(("followups",))

    def cmd_outreach(self):
        self.calls.append(("outreach",))

    def cmd_scout(self, dry=False):
        self.calls.append(("scout", dry))
        return {"scout": "drafted", "to": "someone", "n": 3}

    def db_rows(self, sql, args=()):
        if "FROM replies WHERE ts>=" in sql and "COUNT" in sql:
            return [(self.replies_today,)]
        if "FROM approvals" in sql:
            return [self.approvals]
        if "MAX(ts) FROM replies" in sql:
            return [(self.last_reply_ts,)]
        if "FROM posts WHERE ts>=" in sql:
            return [(self.posts_today,)]
        return []

    def load_state(self):
        return self.state

    def log_event(self, level, kind, msg):
        self.events.append((level, kind, msg))


class TestCommentManager(unittest.TestCase):
    def test_direct_ask_and_turns(self):
        self.assertTrue(cm.is_direct_ask("қанша тұрады?"))
        self.assertTrue(cm.is_direct_ask("whatsapp-қа жазайын"))
        self.assertTrue(cm.is_direct_ask("+"))
        self.assertFalse(cm.is_direct_ask("керемет!"))
        self.assertEqual(cm.max_turns_for(True, True), 6)
        self.assertEqual(cm.max_turns_for(False, True), 4)
        self.assertEqual(cm.max_turns_for(True, False), 3)

    def test_first_hour_priority_order(self):
        now = 100000
        fresh_q = cm.first_hour_reply_priority(now - 600, "қанша тұрады?", now)
        fresh_plain = cm.first_hour_reply_priority(now - 600, "керемет!", now)
        old_q = cm.first_hour_reply_priority(now - 7200, "қанша тұрады?", now)
        self.assertLess(fresh_q, fresh_plain)
        self.assertLess(fresh_plain, old_q)

    def test_parse_post_ts(self):
        ts = cm._parse_post_ts({"timestamp": "2026-11-21T10:00:00+05:00"})
        self.assertIsNotNone(ts)
        self.assertEqual(datetime.datetime.fromtimestamp(ts, ALMATY).hour, 10)
        self.assertIsNone(cm._parse_post_ts({"timestamp": "garbage"}))
        self.assertIsNone(cm._parse_post_ts({}))

    def test_run_cycle_calls_bot_and_reports(self):
        bot = FakeBot()
        res = cm.run_reply_cycle(bot, dry=False)
        self.assertIn(("reply", False), bot.calls)
        self.assertEqual(res["replies_today"], 4)
        cm.run_followups(bot)
        cm.run_outreach(bot)
        self.assertIn(("followups",), bot.calls)
        self.assertIn(("outreach",), bot.calls)
        res = cm.run_scout_drafts(bot)
        self.assertEqual(res["scout"], "drafted")
        self.assertTrue(any(k == "scout" for _, k, _ in bot.events))

    def test_daily_stats(self):
        bot = FakeBot()
        st = cm.daily_stats(bot, datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY))
        self.assertEqual(st["replies_today"], 4)
        self.assertEqual(st["pending_approvals"], 1)
        self.assertEqual(st["scout_drafts_today"], 2)
        self.assertEqual(st["outreach_comments_today"], 3)

    def test_sla_breaches(self):
        bot = FakeBot()
        now = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY)
        # Stale approval (>24h) + stale pending comment (>60 min).
        bot.approvals = (2, int(now.timestamp()) - 30 * 3600)
        bot.state["pending"] = {"c1": int(now.timestamp()) - 2 * 3600}
        bot.last_reply_ts = int(now.timestamp()) - 600  # replies are fresh: no 3h breach
        # No heartbeat kv at all: the poll loop never ticked today -> 3rd breach.
        breaches = cm.sla_breaches(bot, now)
        self.assertEqual(len(breaches), 3)
        self.assertTrue(any("бекітуде" in b for b in breaches))
        self.assertTrue(any("кешігіп" in b for b in breaches))
        self.assertTrue(any("опрос циклі" in b for b in breaches))
        # Clean state: no breaches (last reply fresh, heartbeat fresh).
        bot2 = FakeBot()
        bot2.approvals = (0, 0)
        bot2.last_reply_ts = int(now.timestamp()) - 600
        bot2.kv["cm_reply_last_ts"] = int(now.timestamp()) - 60
        self.assertEqual(cm.sla_breaches(bot2, now), [])


class TestPhotoManager(unittest.TestCase):
    def _mgr(self, role="photo", handle="esse.slaid.kz"):
        kv = {}
        last_meta = {"role": role, "promo": None}
        return pm.PhotoManager(
            profile={"carousel_theme": "esse"}, img_dir=_TMP.name,
            kv_get=lambda k, d=None: kv.get(k, d),
            kv_set=lambda k, v: kv.__setitem__(k, v),
            is_biz=lambda: True, public_base=lambda: "https://example.up.railway.app",
            last_meta=last_meta, handle=handle), kv, last_meta

    def test_want_image_rules(self):
        mgr, kv, last_meta = self._mgr(role="photo")
        with mock.patch.dict(os.environ, {"IMG_RATIO": "0.5"}):
            self.assertTrue(mgr.want_image("фото-пост"))
            today = datetime.datetime.now(ALMATY).date().isoformat()
            kv["photo_done_" + today] = "pid1"
            self.assertFalse(mgr.want_image("фото-пост"))  # 2nd photo same day blocked
            last_meta["role"] = "owner"
            self.assertTrue(mgr.want_image("фото-пост"))   # owner override
            last_meta["role"] = "trend"
            self.assertFalse(mgr.want_image("пайдалы тізім"))
            self.assertFalse(mgr.want_image("сауалнама"))  # no-img kind

    def test_rotation_avoid_only_photo_rec(self):
        mgr, kv, _ = self._mgr(handle="esse.slaid.kz")
        kv["photo_recent_esse"] = "a.jpg,b.jpg"
        self.assertEqual(mgr.recent_avoid("esse"), ["a.jpg", "b.jpg"])
        mgr2, _, _ = self._mgr(handle="studentswork.kz")
        self.assertEqual(mgr2.recent_avoid("studentswork"), [])

    def test_note_used_records_last_picked(self):
        import photo_studio
        mgr, kv, _ = self._mgr(handle="esse.slaid.kz")
        with mock.patch.object(photo_studio, "LAST_PICKED_PHOTO", "x.jpg"):
            mgr.note_used("esse")
        self.assertEqual(kv.get("photo_recent_esse"), "x.jpg")

    def test_status_reports_pool(self):
        import photo_studio
        base = os.path.join(_TMP.name, "photos")
        os.makedirs(os.path.join(base, "esse"), exist_ok=True)
        for name in ("a.jpg", "b.jpg"):
            open(os.path.join(base, "esse", name), "wb").write(b"fake")
        with mock.patch.object(photo_studio, "PHOTOS_DIR", __import__("pathlib").Path(base)):
            mgr, _, _ = self._mgr(handle="esse.slaid.kz")
            st = mgr.status()
        self.assertEqual(st["pool_size"], 2)
        self.assertTrue(st["needs_real_photos"])
        self.assertTrue(st["photo_rec"])
        self.assertIn("a.jpg", st["pool_files"])

    def test_make_card_delegates_with_avoid(self):
        import photo_studio
        mgr, kv, _ = self._mgr(handle="esse.slaid.kz")
        kv["photo_recent_esse"] = "old.jpg"
        with mock.patch.object(photo_studio, "render_card", return_value="img123") as rc, \
                mock.patch.object(photo_studio, "LAST_PICKED_PHOTO", None):
            self.assertEqual(mgr.make_card("hello", kind="x", topic="t"), "img123")
            self.assertEqual(rc.call_args.kwargs.get("avoid"), ["old.jpg"])
        self.assertEqual(kv.get("photo_recent_esse"), "old.jpg")


class TestCoordinator(unittest.TestCase):
    def test_slot_conflicts(self):
        plans = {"a.kz": [1000, 5000], "b.kz": [1060, 9000], "c.kz": [20000]}
        hits = coordinator.check_slot_conflicts(plans, min_gap_s=18 * 60)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["accounts"], ["a.kz", "b.kz"])
        self.assertEqual(coordinator.check_slot_conflicts(
            {"a.kz": [1000], "b.kz": [5000]}, min_gap_s=18 * 60), [])
        self.assertEqual(coordinator.check_slot_conflicts(
            {"a.kz": [1000, 1060]}, min_gap_s=18 * 60), [])  # same account: not a conflict

    def test_build_team_report(self):
        statuses = [{
            "account": "studentswork.kz", "date": "2026-11-21",
            "health": {"status": "ok", "last_post": {"at": "17:09", "kind": "trend", "text": "СӨЖ"},
                       "posts_today": 5, "pending_approvals": 0, "errors_24h_total": 0,
                       "plan": {"slots": 5, "done": 5, "skipped": 0, "failed": 0},
                       "token": {"days_left": 40}, "issues": []},
            "digest": {"posts_today": 5, "best_today": {"kind": "trend", "topic": "СӨЖ",
                                                        "views": 900, "er": 0.09}},
        }]
        md = coordinator.build_team_report(
            "2026-11-21", statuses, [],
            ("scout-full-brief-2026-11-20.md", 10, False))
        self.assertIn("@studentswork.kz", md)
        self.assertIn("5 (жоспар: 5 слот", md)
        self.assertIn("ЕСКІ!", md)
        self.assertIn("Слот қақтығысы жоқ", md)

    def test_brief_freshness(self):
        d = os.path.join(_TMP.name, "scout")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "scout-full-brief-2026-11-20.md")
        open(p, "w").write("brief")
        name, age, ok = coordinator.brief_freshness(d)
        self.assertEqual(name, "scout-full-brief-2026-11-20.md")
        self.assertTrue(ok)
        old = datetime.datetime.now(ALMATY).timestamp() - 10 * 86400
        os.utime(p, (old, old))
        _, _, ok = coordinator.brief_freshness(d)
        self.assertFalse(ok)
        self.assertEqual(coordinator.brief_freshness(os.path.join(_TMP.name, "nope"))[0], None)

    def test_maybe_write_daily_report(self):
        data = os.path.join(_TMP.name, "data")
        os.makedirs(data, exist_ok=True)
        # Too early: nothing written.
        early = datetime.datetime(2026, 11, 21, 10, 0, tzinfo=ALMATY)
        self.assertIsNone(coordinator.maybe_write_daily_report(
            data, ["studentswork.kz"], now=early))
        # 23:55: written once (accounts have no DB/plan -> unknown status, still a report).
        late = datetime.datetime(2026, 11, 21, 23, 55, tzinfo=ALMATY)
        path = coordinator.maybe_write_daily_report(data, ["studentswork.kz"], now=late)
        self.assertIsNotNone(path)
        self.assertTrue(os.path.exists(path))
        self.assertIn("team-report-2026-11-21.md", path)
        self.assertIn("studentswork.kz", open(path, encoding="utf-8").read())
        # Second call same day: already written.
        self.assertIsNone(coordinator.maybe_write_daily_report(
            data, ["studentswork.kz"], now=late))


class TestReplyHeartbeat(unittest.TestCase):
    def test_cycle_writes_heartbeat_kv(self):
        b = FakeBot()
        res = cm.run_reply_cycle(b, dry=False)
        self.assertEqual(res["replies_today"], 4)
        self.assertGreater(b.kv.get("cm_reply_last_ts", 0), 0)
        day = datetime.datetime.now(ALMATY).date().isoformat()
        self.assertGreaterEqual(b.kv.get(f"cm_reply_cycles_{day}", 0), 1)
        st = cm.daily_stats(b)
        self.assertGreater(st["last_cycle_ts"], 0)
        self.assertGreaterEqual(st["reply_cycles_today"], 1)

    def test_sla_flags_stale_cycle(self):
        b = FakeBot()
        now = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY)
        b.kv["cm_reply_last_ts"] = int(now.timestamp()) - 1200  # 20 min ago
        breaches = cm.sla_breaches(b, now=now)
        self.assertTrue(any("опрос циклі" in x for x in breaches))

    def test_sla_quiet_when_cycle_fresh(self):
        b = FakeBot()
        now = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=ALMATY)
        b.kv["cm_reply_last_ts"] = int(now.timestamp()) - 60
        b.last_reply_ts = int(now.timestamp()) - 60
        breaches = cm.sla_breaches(b, now=now)
        self.assertFalse(any("опрос циклі" in x for x in breaches))


class TestPriceKindFix(unittest.TestCase):
    """Regression for 20.11: KeyError 'прайс' killed the service slot of
    esse (price_kinds=('баға-разбор',)) and pedagog (('ұтыс-пост',
    'баға-разбор')) — choose_service_kind hard-asked ago('прайс')."""

    def test_esse_like_profile_never_asks_for_prais(self):
        with mock.patch.object(bot, "PRICE_KINDS", ("баға-разбор",)), \
             mock.patch.object(bot, "claude", return_value="креатив"):
            kind, why = bot.choose_service_kind()
        self.assertEqual(kind, "қызмет-креатив")

    def test_pedagog_like_profile_can_pick_baga_razbor(self):
        with mock.patch.object(bot, "PRICE_KINDS", ("ұтыс-пост", "баға-разбор")), \
             mock.patch.object(bot, "claude", return_value="баға-разбор"):
            kind, why = bot.choose_service_kind()
        self.assertEqual(kind, "баға-разбор")

    def test_studentswork_prais_still_works(self):
        with mock.patch.object(bot, "claude", return_value="прайс"):
            kind, why = bot.choose_service_kind()
        self.assertEqual(kind, "прайс")

    def test_prais_never_posted_before_does_not_raise(self):
        """Regression for 21.11 15:20: pedagog service slot died with
        KeyError 'прайс' because the 'прайс' kind had never been posted
        (empty 7-day week). The running build then was the pre-#22 deploy
        (PR #22 merged 15:27, 7 minutes AFTER the error); main already
        guards the lookup with .get() — this test pins that behaviour so
        a future refactor cannot reintroduce the bare last[k] lookup."""
        with mock.patch.object(bot, "PRICE_KINDS", ("прайс", "стипендия")), \
             mock.patch.object(bot, "price_posts_since", return_value=[]), \
             mock.patch.object(bot, "claude", return_value="прайс"):
            kind, why = bot.choose_service_kind()
        self.assertEqual(kind, "прайс")

    def test_empty_week_falls_back_to_creative(self):
        with mock.patch.object(bot, "PRICE_KINDS", ("прайс", "стипендия")), \
             mock.patch.object(bot, "price_posts_since", return_value=[]), \
             mock.patch.object(bot, "claude", return_value="креатив"):
            kind, why = bot.choose_service_kind()
        self.assertEqual(kind, "қызмет-креатив")


class TestReplyHardening(unittest.TestCase):
    """Regression for 20-21.11: 0 successful replies, 3 attempts failed
    (400 'does not exist', ConnectionResetError) and the failures were
    invisible outside the printed JSON."""

    def test_fetch_failure_does_not_kill_cycle_and_is_logged(self):
        with mock.patch.object(bot, "flush_approvals",
                               side_effect=RuntimeError("flush boom")), \
             mock.patch.object(bot, "g",
                               side_effect=ConnectionResetError(104, "reset")):
            bot.cmd_reply(dry=False)  # must not raise
        rows = bot.db_rows(
            "SELECT COUNT(*) FROM events WHERE level='error' AND kind='reply'")
        self.assertGreaterEqual(rows[0][0], 1)

    def test_conversation_400_is_a_warn_event_and_cycle_continues(self):
        def fake_g(path, **kw):
            if path == "me/threads":
                return {"data": [{"id": "111",
                                  "timestamp": "2026-11-21T10:00:00+00:00"}]}
            raise Exception("400 Unsupported get request. Object with ID 111 "
                            "does not exist, cannot be loaded due to missing "
                            "permissions")

        with mock.patch.object(bot, "flush_approvals", return_value=None), \
             mock.patch.object(bot, "g", side_effect=fake_g):
            bot.cmd_reply(dry=False)  # must not raise
        rows = bot.db_rows(
            "SELECT msg FROM events WHERE level='warn' AND kind='reply' "
            "ORDER BY ts DESC LIMIT 1")
        self.assertTrue(rows)
        self.assertIn("оқылмады", rows[0][0])


if __name__ == "__main__":
    unittest.main()
