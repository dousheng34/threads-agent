"""Audit-fix tests, part 2 (2026-11-21): bot.py fixes for the second audit —
K1 health_tick wiring, K3 keyword-search flag, K5 approval TTL, B2 allowed
prices, B3 reply scope/retries, B5 scout-angle confirm/release, B6 publish
dedup, B7 stats full pass, B9 follow-up cap, M2 cmd_today fallback,
M3 carousel vision fail-closed, M4 Wednesday poll role, M5 token env fallback.
Env is set BEFORE importing bot (same pattern as tests/test_agent.py)."""
import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["POLL_MAX_PER_DAY"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402
import server  # noqa: E402


def setUpModule():
    # Re-point bot's DB/state at this module's temp dir unconditionally, so
    # these tests never share tables with test_agent / test_audit_fixes when
    # unittest runs all modules in one process.
    bot.DB_FILE = os.path.join(TMP, "agent_studentswork.kz.db")
    bot.STATE_FILE = os.path.join(TMP, "state_studentswork.kz.json")


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _clean(*tables):
    for t in tables:
        try:
            bot.db_exec(f"DELETE FROM {t}")
        except Exception:
            pass


class TestTokenEnvFallback(unittest.TestCase):
    """M5: token() falls back to THREADS_TOKEN[_SUFFIX] when the file is gone."""

    def test_env_token_used_when_file_missing(self):
        with mock.patch.object(bot, "TOKEN_FILE", os.path.join(TMP, "no-such-token.txt")), \
                mock.patch.dict(os.environ, {"THREADS_TOKEN": "envtok123"}, clear=False):
            self.assertEqual(bot.token(), "envtok123")

    def test_file_wins_over_env(self):
        p = os.path.join(TMP, "token_x.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("filetok\n")
        with mock.patch.object(bot, "TOKEN_FILE", p), \
                mock.patch.dict(os.environ, {"THREADS_TOKEN": "envtok123"}, clear=False):
            self.assertEqual(bot.token(), "filetok")

    def test_missing_everywhere_raises(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("THREADS_TOKEN")}
        with mock.patch.object(bot, "TOKEN_FILE", os.path.join(TMP, "no-such-token.txt")), \
                mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(FileNotFoundError):
                bot.token()


class TestAllowedPrices(unittest.TestCase):
    """B2: _allowed_prices() parses the account's own business doc."""

    def setUp(self):
        bot._ALLOWED_PRICES_CACHE.update(mtime=-1, value=None)

    def _set_business(self, acct):
        bot.BUSINESS_FILE = os.path.join(REPO, f"business_{acct}.md")

    def test_studentswork_prices(self):
        self._set_business("studentswork.kz")
        got = bot._allowed_prices()
        for amount in (990, 250, 500, 7, 300, 1500, 2000, 1000, 3000, 7990,
                       1200, 150000, 200000, 6000, 800, 84000):
            self.assertIn(amount, got, amount)

    def test_esse_blocks_any_sum(self):
        self._set_business("esse.slaid.kz")
        self.assertEqual(bot._allowed_prices(), set())

    def test_pedagog_blocks_any_sum(self):
        self._set_business("pedagog_mektebi")
        self.assertEqual(bot._allowed_prices(), set())

    def test_missing_business_file_disables_check(self):
        bot.BUSINESS_FILE = os.path.join(TMP, "no-such-business.md")
        self.assertIsNone(bot._allowed_prices())

    def test_gate_blocks_price_not_in_price_list(self):
        self._set_business("studentswork.kz")
        with self.assertRaises(bot.PublishBlocked) as ctx:
            bot.gate_or_raise("Диплом 180 000 тг, пиши в WhatsApp", "post")
        self.assertIn("баға прайста жоқ", str(ctx.exception))

    def test_gate_allows_price_from_price_list(self):
        self._set_business("studentswork.kz")
        self.assertEqual(bot.gate_or_raise("Дипломдық жұмыс 150 000 тг", "post"),
                         "Дипломдық жұмыс 150 000 тг")


class TestPublishDedup(unittest.TestCase):
    """B6: no double publish when threads_publish breaks mid-flight."""

    def test_already_published_hit(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        ts = now.strftime("%Y-%m-%dT%H:%M:%S+0000")
        with mock.patch.object(bot, "g", return_value={"data": [{"id": "p1", "text": "hello", "timestamp": ts}]}):
            self.assertEqual(bot._already_published("hello"), "p1")

    def test_already_published_old_or_other_text(self):
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10))
        ts = old.strftime("%Y-%m-%dT%H:%M:%S+0000")
        with mock.patch.object(bot, "g", return_value={"data": [{"id": "p1", "text": "hello", "timestamp": ts}]}):
            self.assertIsNone(bot._already_published("hello"))
            self.assertIsNone(bot._already_published("other"))

    def test_publish_container_returns_landed_post_on_break(self):
        import requests
        with mock.patch.object(bot.requests, "post",
                               side_effect=requests.exceptions.ConnectionError("boom")), \
                mock.patch.object(bot, "_already_published", return_value="p99"), \
                mock.patch.object(bot, "token", return_value="tok"):
            self.assertEqual(bot._publish_container("cid1", "hello"), "p99")

    def test_publish_container_retries_and_raises_when_nothing_landed(self):
        import requests
        with mock.patch.object(bot.requests, "post",
                               side_effect=requests.exceptions.ConnectionError("boom")), \
                mock.patch.object(bot, "_already_published", return_value=None), \
                mock.patch.object(bot, "token", return_value="tok"), \
                mock.patch.object(bot.time, "sleep"):
            with self.assertRaises(requests.exceptions.ConnectionError):
                bot._publish_container("cid1", "hello")


class TestScoutAngleConfirmRelease(unittest.TestCase):
    """B5: the scout angle is spent only on publish, released on failure."""

    def setUp(self):
        _clean("kv")
        self.brief = {bot.MY_USERNAME: ["angle A", "angle B"],
                      "brief_date": "2026-11-20", "age_days": 1}

    def _pick(self):
        with mock.patch.object(bot.scout_brief, "load_scout_brief", return_value=self.brief):
            return bot._pick_scout_angle()

    def test_release_rolls_claim_back(self):
        self.assertEqual(self._pick(), "angle A")
        self.assertEqual(int(bot.kv_get(f"scout_i_{bot.MY_USERNAME}", 0)), 1)
        bot._release_scout_angle()
        self.assertEqual(int(bot.kv_get(f"scout_i_{bot.MY_USERNAME}", 0)), 0)
        # Next trend slot re-picks the SAME angle instead of burning it.
        self.assertEqual(self._pick(), "angle A")

    def test_confirm_spends_angle(self):
        self.assertEqual(self._pick(), "angle A")
        bot._confirm_scout_angle()
        self.assertEqual(int(bot.kv_get(f"scout_i_{bot.MY_USERNAME}", 0)), 1)
        self.assertIsNone(bot.kv_get(f"scout_pending_{bot.MY_USERNAME}"))
        self.assertIsNone(self._pick())  # day already used

    def test_release_without_pending_is_noop(self):
        bot._release_scout_angle()  # must not raise
        self.assertEqual(int(bot.kv_get(f"scout_i_{bot.MY_USERNAME}", 0)), 0)


class TestKeywordSearchAvailable(unittest.TestCase):
    """K3: study/outreach/scout skip the search when Meta returns own posts only."""

    def setUp(self):
        _clean("kv")

    def test_own_scope_fresh_is_off(self):
        bot.kv_set("kw_scope", "own")
        bot.kv_set("kw_scope_ts", int(time.time()))
        self.assertFalse(bot.keyword_search_available())

    def test_own_scope_stale_is_on(self):
        bot.kv_set("kw_scope", "own")
        bot.kv_set("kw_scope_ts", int(time.time()) - 4 * 86400)
        self.assertTrue(bot.keyword_search_available())

    def test_public_scope_is_on(self):
        bot.kv_set("kw_scope", "public")
        bot.kv_set("kw_scope_ts", int(time.time()))
        self.assertTrue(bot.keyword_search_available())

    def test_env_switch_off(self):
        with mock.patch.dict(os.environ, {"KEYWORD_SEARCH": "0"}):
            self.assertFalse(bot.keyword_search_available())

    def test_outreach_skips_search_when_off(self):
        bot.kv_set("kw_scope", "own")
        bot.kv_set("kw_scope_ts", int(time.time()))
        with mock.patch.object(bot, "g", side_effect=AssertionError("search must not run")), \
                mock.patch.object(bot, "load_state", return_value={}), \
                mock.patch.object(bot, "save_state"):
            bot.cmd_outreach()  # returns early, no exception


class TestPruneStaleApprovals(unittest.TestCase):
    """K5: approvals older than 48h are auto-rejected."""

    def setUp(self):
        _clean("approvals")

    def test_old_pending_rejected_fresh_kept(self):
        now = int(time.time())
        bot.db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason, status) "
                      "VALUES(?,?,?,?,?,?,?,?)", (now - 49 * 3600, "c1", "p1", "u1", "x", "y", "r", "pending"))
        bot.db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason, status) "
                      "VALUES(?,?,?,?,?,?,?,?)", (now - 3600, "c2", "p2", "u2", "x", "y", "r", "pending"))
        self.assertEqual(bot.prune_stale_approvals(now), 1)
        rows = {r[0]: r[1] for r in bot.db_rows("SELECT comment_id, status FROM approvals")}
        self.assertEqual(rows["c1"], "rejected")
        self.assertEqual(rows["c2"], "pending")
        reason = bot.db_rows("SELECT reason FROM approvals WHERE comment_id='c1'")[0][0]
        self.assertIn("48 сағат", reason)

    def test_prune_returns_zero_when_nothing_stale(self):
        self.assertEqual(bot.prune_stale_approvals(), 0)


class TestReplyTargetGone(unittest.TestCase):
    """B3: a deleted post/comment buries the reply at once; transient errors retry."""

    def test_deleted_signals(self):
        for err in ("Threads 400 on 1/conversation: Unsupported get request. Object 1 does not exist",
                    "Threads 404 on 1: does not exist", "object nonexist"):
            self.assertTrue(bot._reply_target_gone(err), err)

    def test_transient_signals(self):
        for err in ("ConnectionResetError(104)", "Threads 500", "timeout", ""):
            self.assertFalse(bot._reply_target_gone(err), err)

    def test_cmd_reply_skips_posts_older_than_14_days(self):
        now = time.time()
        old_ts = datetime.datetime.fromtimestamp(now - 20 * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        fresh_ts = datetime.datetime.fromtimestamp(now - 3600, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        fetched = []

        def fake_g(path, **kw):
            if path == "me/threads":
                return {"data": [{"id": "old1", "text": "old", "timestamp": old_ts, "media_type": "TEXT_POST"},
                                {"id": "new1", "text": "new", "timestamp": fresh_ts, "media_type": "TEXT_POST"}]}
            fetched.append(path)
            return {"data": []}

        with mock.patch.object(bot, "g", side_effect=fake_g), \
                mock.patch.object(bot, "load_state", return_value={"replied": [], "pending": {}, "reply_counts": {}, "people": {}}), \
                mock.patch.object(bot, "save_state"), \
                mock.patch.object(bot, "poll_mentions"):
            bot.cmd_reply(dry=True)
        self.assertNotIn("old1/conversation", fetched)
        self.assertIn("new1/conversation", fetched)


class TestStatsFullPass(unittest.TestCase):
    """B7: once a day cmd_stats measures all posts over 45 days."""

    def setUp(self):
        _clean("kv", "posts")
        bot.kv_set("stats_full_day", "2000-01-01")

    def _fake_g(self, path, **kw):
        if path == "me/threads":
            ts = datetime.datetime.fromtimestamp(time.time() - int(7.5 * 86400), datetime.timezone.utc)
            return {"data": [{"id": "p7", "text": "week old", "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S+0000")}]}
        if path.endswith("/insights"):
            return {"data": [{"name": "views", "values": [{"value": 100}]},
                            {"name": "likes", "values": [{"value": 5}]},
                            {"name": "replies", "values": [{"value": 2}]},
                            {"name": "reposts", "values": [{"value": 1}]},
                            {"name": "quotes", "values": [{"value": 0}]},
                            {"name": "shares", "values": [{"value": 3}]}]}
        if path == "p7":
            return {"id": "p7"}
        return {"data": []}

    def test_full_pass_measures_7_day_old_post(self):
        with mock.patch.object(bot, "g", side_effect=self._fake_g):
            bot.cmd_stats(full=True)
        row = bot.db_rows("SELECT views, likes, stats_ts FROM posts WHERE id='p7'")
        self.assertEqual(row[0][0], 100)
        self.assertEqual(row[0][1], 5)
        self.assertGreater(row[0][2], 0)
        today = datetime.datetime.now(bot.ALMATY).date().isoformat()
        self.assertEqual(bot.kv_get("stats_full_day"), today)

    def test_full_pass_runs_once_a_day(self):
        today = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.kv_set("stats_full_day", today)
        with mock.patch.object(bot, "g", side_effect=self._fake_g) as mg:
            bot.cmd_stats()  # full=None -> today already done -> light pass
        limits = [c.kwargs.get("limit") for c in mg.call_args_list if c.args and c.args[0] == "me/threads"]
        self.assertEqual(limits, [30])


class TestFollowupCap(unittest.TestCase):
    """B9: at most 1 follow-up post per account per day, counted in the DB."""

    def setUp(self):
        _clean("kv", "posts")
        self.state = {"followups": [{"id": "q1", "text": "question post?", "due": time.time() - 10}],
                      "posts": [], "post_ids": []}

    def _run(self):
        with mock.patch.object(bot, "g", return_value={"data": [
                {"username": "a", "text": "answer one"}, {"username": "b", "text": "answer two"}]}), \
                mock.patch.object(bot, "claude", return_value="Жауаптарға реакция, рақмет!"), \
                mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t), \
                mock.patch.object(bot, "guard", side_effect=lambda t, *_a: t), \
                mock.patch.object(bot, "publish", return_value="f1") as mp, \
                mock.patch.object(bot, "load_state", return_value=self.state), \
                mock.patch.object(bot, "save_state"):
            bot.cmd_followups()
        return mp

    def test_followup_recorded_in_db(self):
        mp = self._run()
        self.assertEqual(mp.call_count, 1)
        rows = bot.db_rows("SELECT kind FROM posts WHERE id='f1'")
        self.assertEqual(rows[0][0], "followup")

    def test_second_followup_same_day_skipped(self):
        day = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.kv_set("followup_n_" + day, 1)
        mp = self._run()
        self.assertEqual(mp.call_count, 0)


class TestTodayFallback(unittest.TestCase):
    """M2: cmd_today falls back to yesterday's best formats when Claude fails."""

    def setUp(self):
        _clean("posts")
        now = int(time.time())
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text, views, likes, replies, reposts, shares, stats_ts) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("p1", now - 3600, "пайдалы тізім", "антиплагиат", "x", 100, 20, 5, 2, 1, now))
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text, views, likes, replies, reposts, shares, stats_ts) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("p2", now - 7200, "студент сұрағы", "сессия", "y", 50, 3, 1, 0, 0, now))

    def test_fallback_ideas_from_yesterday(self):
        ideas = bot._fallback_today_ideas(9)
        formats = [i["format"] for i in ideas]
        self.assertIn("пайдалы тізім", formats)
        self.assertEqual(formats[0], "пайдалы тізім")  # best score first
        self.assertTrue(all(i.get("topic") for i in ideas))

    def test_fallback_empty_when_no_posts(self):
        _clean("posts")
        self.assertEqual(bot._fallback_today_ideas(9), [])


class TestCarouselVisionFailClosed(unittest.TestCase):
    """M3: a non-JSON vision answer fails the check (1 retry), never passes."""

    def test_non_json_fails(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", return_value="not json at all"):
            probs = bot.carousel_vision_check(["/tmp/x.png"])
        self.assertTrue(probs)
        self.assertIn("JSON", probs[0])

    def test_ok_json_passes(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", return_value='{"ok": true, "problems": []}'):
            self.assertEqual(bot.carousel_vision_check(["/tmp/x.png"]), [])

    def test_json_without_ok_fails(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", return_value='{"problems": []}'):
            self.assertTrue(bot.carousel_vision_check(["/tmp/x.png"]))

    def test_retry_then_ok_passes(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", side_effect=["garbage", '{"ok": true, "problems": []}']):
            self.assertEqual(bot.carousel_vision_check(["/tmp/x.png"]), [])


class TestPollRole(unittest.TestCase):
    """M4: role 'poll' renders a сауалнама post (Wednesday slot)."""

    def test_poll_role_makes_poll(self):
        seen = []

        def fake_claude(system, user, *args, **kwargs):
            if "JSON" in system:
                return '{"hooks":["сұрақ?"],"best":"сұрақ?","why":"қысқа"}'
            seen.append(user)
            return ("Презентацияны өзің жасайсың ба, әлде тапсырасың ба?\n"
                    "POLL: Өзім жасаймын | Тапсырамын\nTAG: презентация")

        state = {"posts": [], "kinds": [], "followed_topics": []}
        with mock.patch("bot.claude", side_effect=fake_claude), \
                mock.patch("bot.trend_log", return_value=[]), \
                mock.patch("bot._pick_scout_angle", return_value=None), \
                mock.patch("bot._pick_quote_target", return_value=None), \
                mock.patch("bot.load_state", return_value=state), \
                mock.patch("bot.save_state"), \
                mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), \
                mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
                mock.patch("bot.poll_allowed", return_value=True), \
                mock.patch("bot.random.random", return_value=0.45):
            body = bot.make_post_biz(role="poll")
        self.assertEqual(bot.LAST_META["kind"], "сауалнама")
        self.assertEqual(bot.LAST_META["poll"], ["Өзім жасаймын", "Тапсырамын"])
        self.assertNotIn("POLL", body)  # split_poll lifts the POLL: line into LAST_META
        self.assertTrue(any("САУАЛНАМА" in u for u in seen))


class TestHealthTickWiring(unittest.TestCase):
    """K1: side_tick() runs the health check hourly; K5 prune is wired too."""

    def test_side_registry_has_health_and_approvals(self):
        self.assertIn("health", bot._SIDE)
        self.assertIn("approvals", bot._SIDE)

    def test_health_tick_delegates_to_healthcheck(self):
        fake = mock.Mock()
        fake.health_tick.return_value = '{"health": "ok"}'
        with mock.patch.dict(sys.modules, {"healthcheck": fake}):
            self.assertEqual(bot.health_tick(), '{"health": "ok"}')
        fake.health_tick.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
