"""Audit-fix tests (2026-11-20): races, boot-post, night guard, poll cap,
scout rollover, atomic state, carousel cap, container retry, Gamma guard.
Env is set BEFORE importing bot (same pattern as tests/test_agent.py)."""
import datetime
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["POLL_MAX_PER_DAY"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402
import quality_gate as qg  # noqa: E402
import server  # noqa: E402


def setUpModule():
    # test_agent's tearDownModule deletes ITS temp DATA_DIR, leaving the shared
    # bot module's DB_FILE/STATE_FILE pointing at a deleted directory.
    # Re-point them at this module's temp dir (same pattern as
    # tests/test_bot_gates.py), but only here, never at import time.
    if not os.path.isdir(os.path.dirname(bot.DB_FILE)):
        bot.DB_FILE = os.path.join(TMP, "agent_studentswork.kz.db")
    if not os.path.isdir(os.path.dirname(bot.STATE_FILE)):
        bot.STATE_FILE = os.path.join(TMP, "state_studentswork.kz.json")


def _almaty_dt(day, hour, minute=0):
    return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=bot.ALMATY)


def _ts(day, hour, minute=0):
    return int(_almaty_dt(day, hour, minute).timestamp())


class TestBootPostState(unittest.TestCase):
    def test_states(self):
        now = 1_800_000_000
        self.assertEqual(server._boot_post_state(None, now), "new")
        self.assertEqual(server._boot_post_state("", now), "new")
        self.assertEqual(server._boot_post_state("done", now), "done")
        self.assertEqual(server._boot_post_state("running", now), "stale")  # bare legacy claim
        self.assertEqual(server._boot_post_state(f"running:{now - 60}", now), "running")
        self.assertEqual(server._boot_post_state(f"running:{now - 3600}", now), "stale")
        self.assertEqual(server._boot_post_state("weird-truthy", now), "done")


class TestPostWindowOk(unittest.TestCase):
    def test_biz_window(self):
        day = datetime.date(2026, 11, 20)
        for h in (0, 2, 5, 23):
            self.assertFalse(server._post_window_ok(_almaty_dt(day, h), True), h)
        for h in (6, 9, 12, 22):
            self.assertTrue(server._post_window_ok(_almaty_dt(day, h), True), h)

    def test_personal_accounts_keep_own_hours(self):
        day = datetime.date(2026, 11, 20)
        self.assertTrue(server._post_window_ok(_almaty_dt(day, 2), False))
        self.assertTrue(server._post_window_ok(_almaty_dt(day, 23), False))


class TestIsRetryablePostError(unittest.TestCase):
    def test_classification(self):
        import requests
        self.assertFalse(server._is_retryable_post_error(None))
        self.assertFalse(server._is_retryable_post_error(RuntimeError("boom")))
        self.assertFalse(server._is_retryable_post_error(bot.PublishBlocked("gate")))
        self.assertTrue(server._is_retryable_post_error(_http_err(429)))
        self.assertTrue(server._is_retryable_post_error(_http_err(500)))
        self.assertTrue(server._is_retryable_post_error(_http_err(503)))
        self.assertFalse(server._is_retryable_post_error(_http_err(403)))
        self.assertFalse(server._is_retryable_post_error(_http_err(404)))
        self.assertTrue(server._is_retryable_post_error(requests.exceptions.ConnectionError()))
        self.assertTrue(server._is_retryable_post_error(requests.exceptions.Timeout()))


def _http_err(code):
    import requests
    err = requests.exceptions.HTTPError(f"{code} error")
    err.response = mock.Mock(status_code=code)
    return err


class TestAtomicJsonDump(unittest.TestCase):
    def test_roundtrip_and_no_tmp_left(self):
        path = os.path.join(TMP, "plan_test.json")
        server._atomic_json_dump(path, {"slots": [1, 2], "done": []})
        import json
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"slots": [1, 2], "done": []})
        self.assertFalse(os.path.exists(path + ".tmp"))
        server._atomic_json_dump(path, {"slots": [3]})
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"slots": [3]})


class _FakeBot:
    """Minimal bot stand-in for boot_post_once: kv dict + post recorder."""

    def __init__(self, fail=False, fail_after_post=False):
        self.kv = {}
        self.posts = []  # {"ts": int, "kind": str}
        self.calls = []
        self.fail = fail
        self.fail_after_post = fail_after_post

    def kv_get(self, k, default=None):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v

    def kv_claim_once(self, key, value):
        if key in self.kv:
            return False
        self.kv[key] = value
        return True

    def kv_release(self, key):
        self.kv.pop(key, None)

    def cmd_post(self, text, delay, role):
        self.calls.append(role)
        if self.fail_after_post:
            self.posts.append({"ts": int(time.time()), "kind": "тренд-пост"})
        if self.fail or self.fail_after_post:
            raise RuntimeError("boom")
        self.posts.append({"ts": int(time.time()), "kind": "тренд-пост"})

    def db_rows(self, sql, args=()):
        if "FROM posts" in sql:
            ts = args[0] if args else 0
            n = sum(1 for p in self.posts if p["ts"] >= ts and not p["kind"].startswith("карусель"))
            return [(n,)]
        return [(0,)]


def _friday_plan():
    # Friday 2026-11-20, rubric day: roles have NO 'trend' slot.
    day = datetime.date(2026, 11, 20)
    slots = [_ts(day, 9, 55), _ts(day, 14, 17), _ts(day, 16, 7), _ts(day, 20, 30), _ts(day, 22, 28)]
    roles = {str(slots[0]): "photo", str(slots[1]): "service", str(slots[2]): "useful",
             str(slots[3]): "promo", str(slots[4]): "rubric"}
    return {"date": "2026-11-20", "slots": slots, "roles": roles, "done": [], "carousel": None}


def _thursday_plan():
    day = datetime.date(2026, 11, 19)
    slots = [_ts(day, 9, 55), _ts(day, 14, 17), _ts(day, 16, 7), _ts(day, 20, 30), _ts(day, 22, 28)]
    roles = {str(slots[0]): "photo", str(slots[1]): "service", str(slots[2]): "useful",
             str(slots[3]): "trend", str(slots[4]): "service"}
    return {"date": "2026-11-19", "slots": slots, "roles": roles, "done": [], "carousel": None}


class TestBootPostOnce(unittest.TestCase):
    def _run(self, fake, plan, now):
        plan_path = os.path.join(TMP, "plan_boot.json")
        if os.path.exists(plan_path):
            os.remove(plan_path)
        return server.boot_post_once(fake, lambda n: plan, plan_path, "test-tag", "trend",
                                     stagger_s=0, now=now), plan_path

    def test_success_consumes_same_role_slot(self):
        fake, plan = _FakeBot(), _thursday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 19), 17)
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "posted")
        self.assertEqual(fake.kv_get("boot_post_done_test-tag"), "done")
        self.assertEqual(plan["done"], [_ts(datetime.date(2026, 11, 19), 20, 30)])  # the trend slot

    def test_rubric_day_falls_back_to_nearest_future_slot(self):
        # 20.11.2026 (Friday): no 'trend' slot in the plan. Before the fix the
        # boot post matched nothing and became a 6th post of the day.
        fake, plan = _FakeBot(), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 17)
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "posted")
        self.assertEqual(plan["done"], [_ts(datetime.date(2026, 11, 20), 20, 30)])  # nearest future slot

    def test_failure_consumes_nothing_and_clears_claim(self):
        fake, plan = _FakeBot(fail=True), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 17)
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "failed")
        self.assertNotIn("boot_post_done_test-tag", fake.kv)
        self.assertEqual(plan["done"], [])

    def test_post_then_late_error_still_counts_as_posted(self):
        fake, plan = _FakeBot(fail_after_post=True), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 17)
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "posted")
        self.assertEqual(fake.kv_get("boot_post_done_test-tag"), "done")
        self.assertEqual(len(plan["done"]), 1)

    def test_already_done_and_running(self):
        fake, plan = _FakeBot(), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 17)
        fake.kv["boot_post_done_test-tag"] = "done"
        self.assertEqual(server.boot_post_once(fake, lambda n: plan, os.path.join(TMP, "p.json"),
                                               "test-tag", "trend", now=now), "done")
        self.assertEqual(fake.calls, [])
        fake.kv["boot_post_done_test-tag"] = f"running:{int(now.timestamp()) - 60}"
        self.assertEqual(server.boot_post_once(fake, lambda n: plan, os.path.join(TMP, "p.json"),
                                               "test-tag", "trend", now=now), "running")
        self.assertEqual(fake.calls, [])

    def test_stale_running_claim_is_retried(self):
        fake, plan = _FakeBot(), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 17)
        fake.kv["boot_post_done_test-tag"] = "running:1000000000"
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "posted")
        self.assertEqual(fake.calls, ["trend"])

    def test_night_post_is_not_started(self):
        fake, plan = _FakeBot(), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 2)
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "night")
        self.assertEqual(fake.calls, [])
        self.assertNotIn("boot_post_done_test-tag", fake.kv)

    def test_no_future_slots_left(self):
        fake, plan = _FakeBot(), _friday_plan()
        now = _almaty_dt(datetime.date(2026, 11, 20), 22, 50)  # all slots in the past
        status, _ = self._run(fake, plan, now)
        self.assertEqual(status, "posted")
        self.assertEqual(plan["done"], [])


class TestPollClaim(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM poll_claims")
        start = bot._almaty_day_start(datetime.datetime.now(bot.ALMATY).date())
        bot.db_exec("DELETE FROM posts WHERE kind=? AND ts>=?", ("сауалнама", start))

    def tearDown(self):
        bot.db_exec("DELETE FROM poll_claims")
        start = bot._almaty_day_start(datetime.datetime.now(bot.ALMATY).date())
        bot.db_exec("DELETE FROM posts WHERE kind=? AND ts>=?", ("сауалнама", start))

    def test_claim_is_exclusive_and_blocks_poll_allowed(self):
        self.assertTrue(bot.poll_allowed())
        self.assertTrue(bot.claim_poll_slot())
        self.assertFalse(bot.claim_poll_slot())
        self.assertTrue(bot.poll_claim_exists())
        self.assertFalse(bot.poll_allowed())

    def test_concurrent_claims_exactly_one_winner(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(bot.claim_poll_slot())) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for r in results if r), 1)


class TestKvClaimOnce(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'audit_%'")

    def tearDown(self):
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'audit_%'")

    def test_concurrent_claims_exactly_one_winner(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(bot.kv_claim_once("audit_slot", 1)))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for r in results if r), 1)

    def test_release_allows_reclaim(self):
        self.assertTrue(bot.kv_claim_once("audit_slot", 1))
        self.assertFalse(bot.kv_claim_once("audit_slot", 1))
        bot.kv_release("audit_slot")
        self.assertTrue(bot.kv_claim_once("audit_slot", 2))


class TestScoutAngleClaim(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'scout_%'")

    def tearDown(self):
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'scout_%'")

    def test_sequential_second_call_returns_none(self):
        brief = bot.scout_brief.load_scout_brief()
        angles = brief.get(bot.MY_USERNAME) or []
        if not angles:
            self.skipTest(f"no scout angles for {bot.MY_USERNAME}")
        first = bot._pick_scout_angle()
        self.assertIn(first, angles)
        self.assertIsNone(bot._pick_scout_angle())
        self.assertEqual(int(bot.kv_get(f"scout_i_{bot.MY_USERNAME}", 0)), 1)

    def test_concurrent_picks_exactly_one_angle(self):
        brief = bot.scout_brief.load_scout_brief()
        if not (brief.get(bot.MY_USERNAME) or []):
            self.skipTest(f"no scout angles for {bot.MY_USERNAME}")
        results = []
        threads = [threading.Thread(target=lambda: results.append(bot._pick_scout_angle())) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for r in results if r is not None), 1)

    def test_stale_yesterday_claim_is_replaced(self):
        brief = bot.scout_brief.load_scout_brief()
        if not (brief.get(bot.MY_USERNAME) or []):
            self.skipTest(f"no scout angles for {bot.MY_USERNAME}")
        yesterday = (datetime.datetime.now(bot.ALMATY).date() - datetime.timedelta(days=1)).isoformat()
        bot.kv_set(f"scout_day_{bot.MY_USERNAME}", yesterday)
        self.assertIsNotNone(bot._pick_scout_angle())


DRAFT = ("Курстық жұмысты бастау қиын болса, алдымен бір тараудың жоспарын жазып алыңыз, "
         "сосын кіріспе өзінен өзі шығады")


class _FakeDateTime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 20, 15, 0, 0, tzinfo=tz)


class TestScoutRollover(unittest.TestCase):
    """The 7-day per-author cooldown must survive the midnight rollover."""

    def setUp(self):
        bot.db_exec("DELETE FROM market_posts")
        bot.db_exec("DELETE FROM approvals")
        self.targets = bot.load_scout_targets()
        if len(self.targets) < 2:
            self.skipTest("need >=2 scout targets")
        self.author_a, self.author_b = self.targets[0], self.targets[1]
        now = time.time()
        bot.db_exec("INSERT INTO market_posts(id, ts, posted_ts, username, text, permalink, source) "
                    "VALUES(?,?,?,?,?,?,?)",
                    ("mp_a", int(now - 3600), int(now - 3600), self.author_a,
                     "Дипломдық жұмысты жазу кезінде дереккөздерді қалай таңдайсыз", "https://x/a", "study"))
        bot.db_exec("INSERT INTO market_posts(id, ts, posted_ts, username, text, permalink, source) "
                    "VALUES(?,?,?,?,?,?,?)",
                    ("mp_b", int(now - 7200), int(now - 7200), self.author_b,
                     "ҚМЖ жазу кезінде уақытты қалай үнемдейсіз", "https://x/b", "study"))
        state = {"replied": [], "posts": [], "reply_counts": {}, "post_ids": [],
                 "pending": {}, "people": {}, "followups": [],
                 "scout": {"day": "2026-11-19", "n": 0,
                           "authors": {self.author_a: now - 86400}, "drafted": ["mp_a"]}}
        bot.save_state(state)
        self._patchers = [
            mock.patch.object(bot, "claude", return_value=DRAFT),
            mock.patch.object(bot, "tg_alert"),
            mock.patch.object(bot, "datetime", types.SimpleNamespace(
                datetime=_FakeDateTime, timedelta=datetime.timedelta,
                date=datetime.date, timezone=datetime.timezone)),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        bot.db_exec("DELETE FROM market_posts")
        bot.db_exec("DELETE FROM approvals")
        try:
            os.remove(bot.STATE_FILE)
        except OSError:
            pass

    def test_author_cooldown_survives_midnight(self):
        res = bot.cmd_scout()
        # author A was drafted yesterday: still inside the 7-day cooldown, so
        # the draft must go to author B even though A's post is the freshest.
        self.assertEqual(res.get("scout"), "drafted", res)
        self.assertEqual(res.get("to"), self.author_b)
        state = bot.load_state()
        authors = state["scout"]["authors"]
        self.assertIn(self.author_a, authors)  # not wiped by the rollover
        self.assertIn(self.author_b, authors)
        self.assertIn("mp_a", state["scout"]["drafted"])
        self.assertIn("mp_b", state["scout"]["drafted"])
        self.assertEqual(state["scout"]["n"], 1)


class TestStateAtomicity(unittest.TestCase):
    def setUp(self):
        self.orig = bot.STATE_FILE
        fd, self.path = tempfile.mkstemp(prefix="state_audit_", suffix=".json")
        os.close(fd)
        bot.STATE_FILE = self.path

    def tearDown(self):
        bot.STATE_FILE = self.orig
        for suffix in ("", ".tmp"):
            try:
                os.remove(self.path + suffix)
            except OSError:
                pass
        import glob
        for f in glob.glob(self.path + ".corrupt-*"):
            os.remove(f)

    def test_roundtrip(self):
        bot.save_state({"posts": ["a"], "replied": [], "post_ids": [], "pending": {},
                        "people": {}, "followups": []})
        self.assertEqual(bot.load_state()["posts"], ["a"])
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_corrupt_file_returns_defaults_and_is_quarantined(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"posts": [broken json')
        state = bot.load_state()
        self.assertEqual(state["posts"], [])
        self.assertEqual(state["replied"], [])
        import glob
        self.assertEqual(len(glob.glob(self.path + ".corrupt-*")), 1)
        self.assertFalse(os.path.exists(self.path))


class TestCarouselDueCap(unittest.TestCase):
    def setUp(self):
        self._env = [mock.patch.dict(os.environ, {"CAROUSEL": "1", "PUBLIC_URL": "https://example.com"})]
        self._env[0].start()
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'car_%'")
        bot.db_exec("DELETE FROM posts WHERE kind LIKE 'карусель%'")

    def tearDown(self):
        self._env[0].stop()
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'car_%'")
        bot.db_exec("DELETE FROM posts WHERE kind LIKE 'карусель%'")

    def test_no_carousel_after_23_00(self):
        day = datetime.date(2026, 11, 20)
        bot.kv_set("car_slot_2026-11-20", _ts(day, 22, 39))
        self.assertTrue(bot.carousel_due(_almaty_dt(day, 22, 45)))
        self.assertFalse(bot.carousel_due(_almaty_dt(day, 23, 5)))
        self.assertFalse(bot.carousel_due(_almaty_dt(day, 23, 30)))


class TestCreateContainerRetry(unittest.TestCase):
    def _resp(self, code, ok):
        r = mock.Mock()
        r.status_code = code
        r.ok = ok
        r.text = f"HTTP {code}"
        r.json.return_value = {"id": "c1"}
        return r

    def test_retries_once_on_500_then_succeeds(self):
        calls = []

        def fake_post(url, data=None, timeout=None):
            calls.append(url)
            return self._resp(500, False) if len(calls) == 1 else self._resp(200, True)

        with mock.patch.object(bot.requests, "post", side_effect=fake_post), \
                mock.patch.object(bot.time, "sleep"):
            r = bot.create_container({"media_type": "TEXT", "text": "x", "access_token": "t"}, "")
        self.assertTrue(r.ok)
        self.assertEqual(len(calls), 2)

    def test_no_retry_on_first_success(self):
        with mock.patch.object(bot.requests, "post", return_value=self._resp(200, True)) as p, \
                mock.patch.object(bot.time, "sleep"):
            r = bot.create_container({"media_type": "TEXT", "text": "x", "access_token": "t"}, "")
        self.assertTrue(r.ok)
        self.assertEqual(p.call_count, 1)

    def test_only_one_retry_on_repeated_500(self):
        with mock.patch.object(bot.requests, "post", return_value=self._resp(500, False)) as p, \
                mock.patch.object(bot.time, "sleep"):
            r = bot.create_container({"media_type": "TEXT", "text": "x", "access_token": "t"}, "")
        self.assertFalse(r.ok)
        self.assertEqual(p.call_count, 2)


class TestGammaNegatives(unittest.TestCase):
    def test_prohibitive_forms_pass(self):
        for text in ("Gamma-ны қолданба", "Gamma-мен жасама", "① Gamma — қолданба"):
            self.assertEqual(qg.gamma_recommendation(text, "esse.slaid.kz"), [], text)

    def test_negated_adjectives_pass(self):
        for text in ("Gamma пайдалы емес, қолмен жасаған дұрыс", "Gamma тегін емес",
                     "Gamma-сыз жақсы құрал"):
            self.assertEqual(qg.gamma_recommendation(text, "esse.slaid.kz"), [], text)

    def test_real_recommendations_still_block(self):
        for text in ("Gamma-мен жасап көр, тегін", "Gamma-ны қолданып көр",
                     "Gamma пайдалы құрал, қолданып көр", "Gamma пайдалы, қиындық жоқ"):
            self.assertTrue(qg.gamma_recommendation(text, "esse.slaid.kz"), text)


if __name__ == "__main__":
    unittest.main()
