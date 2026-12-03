"""Tests for the BOOT_POST_NOW mechanism (server.py + bot.py trend/scout path).

Audit of 2026-11-20, head fbb2197. No network, no publishing: Claude and
the Threads API are stubbed; state lives in a temp DATA_DIR.
"""
import datetime
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_TMP = tempfile.mkdtemp(prefix="boot_post_test_")
os.environ["DATA_DIR"] = _TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"

import bot  # noqa: E402
import editorial_schedule as es  # noqa: E402
import server  # noqa: E402

FRI_2026_11_20 = datetime.date(2026, 11, 20)
ACCTS = ["studentswork.kz", "esse.slaid.kz", "pedagog_mektebi"]

CANNED_DRAFT = (
    "Дипломды блокпен жинау: бүгін бір блок, ертең келесі\n"
    "TAG: студенттер"
)


def _wipe_data():
    for fn in os.listdir(_TMP):
        try:
            os.remove(os.path.join(_TMP, fn))
        except OSError:
            pass


class TestParseBootPost(unittest.TestCase):
    def test_test1635_spec(self):
        spec = "test1635:studentswork.kz=trend,esse.slaid.kz=trend,pedagog_mektebi=trend"
        for acct in ACCTS:
            self.assertEqual(server._parse_boot_post(spec, acct), ("test1635", "trend"))

    def test_old_live1_spec(self):
        spec = "20261120_live1:studentswork.kz=photo,pedagog_mektebi=useful,esse.slaid.kz=service"
        self.assertEqual(server._parse_boot_post(spec, "studentswork.kz"), ("20261120_live1", "photo"))
        self.assertEqual(server._parse_boot_post(spec, "pedagog_mektebi"), ("20261120_live1", "useful"))
        self.assertEqual(server._parse_boot_post(spec, "esse.slaid.kz"), ("20261120_live1", "service"))

    def test_unknown_account_is_silently_skipped(self):
        spec = "test1635:studentswork.kz=trend"
        self.assertEqual(server._parse_boot_post(spec, "esse.slaid.kz"), ("", ""))

    def test_bare_tag_defaults_to_photo(self):
        self.assertEqual(server._parse_boot_post("test1635", "studentswork.kz"), ("test1635", "photo"))

    def test_tag_with_single_role(self):
        self.assertEqual(server._parse_boot_post("test1635:trend", "studentswork.kz"), ("test1635", "trend"))

    def test_off_values(self):
        for spec in ("", "0", "false", "off", "none", "   "):
            self.assertEqual(server._parse_boot_post(spec, "studentswork.kz"), ("", ""))

    def test_whitespace_and_at_prefix(self):
        spec = " test1635 : @studentswork.kz = trend "
        self.assertEqual(server._parse_boot_post(spec, "studentswork.kz"), ("test1635", "trend"))


class TestFridayPlanHasNoTrendSlot(unittest.TestCase):
    """20.11.2026 is a Friday: the weekday rubric takes the last trend slot
    (editorial_schedule.assign_roles step 5), so a boot post with
    role=trend finds NO slot to replace."""

    def _roles(self, rubric):
        import accounts
        times = es.all_times(FRI_2026_11_20, ACCTS, accounts.PROFILES)
        out = {}
        for acct in ACCTS:
            slots, roles, _car = es.assign_roles(
                acct, FRI_2026_11_20, times[acct], carousel=False, rubric=rubric,
                weights={}, last_promo_ts=0,
                now_ts=datetime.datetime(2026, 11, 20, 17, 8, tzinfo=es.ALMATY).timestamp())
            out[acct] = {datetime.datetime.fromtimestamp(t, es.ALMATY).strftime("%H:%M"): r
                         for t, r in ((t, roles[str(t)]) for t in slots)}
        return out

    def test_friday_rubric_plan_has_no_trend_slot(self):
        for acct, roles in self._roles(rubric=True).items():
            self.assertNotIn("trend", roles.values(), (acct, roles))
            self.assertIn("rubric", roles.values(), (acct, roles))

    def test_non_rubric_day_keeps_3_useful_and_3_service(self):
        for acct, roles in self._roles(rubric=False).items():
            vals = list(roles.values())
            self.assertEqual(vals.count("trend"), 0, (acct, roles))
            self.assertEqual(vals.count("service") + vals.count("promo"), 3, (acct, roles))
            self.assertEqual(vals.count("useful") + vals.count("photo"), 3, (acct, roles))


class TestConsumePlanSlot(unittest.TestCase):
    def _plan(self, roles):
        now = datetime.datetime(2026, 11, 20, 10, 0, tzinfo=es.ALMATY)
        slots = [int((now + datetime.timedelta(hours=i)).timestamp()) for i in range(len(roles))]
        return {"date": "2026-11-20", "slots": slots,
                "roles": {str(t): r for t, r in zip(slots, roles)}, "done": []}

    def test_consumes_first_matching_role(self):
        plan = self._plan(["photo", "useful", "trend", "service", "rubric"])
        used = server._consume_plan_slot(plan, "trend")
        self.assertEqual(used, plan["slots"][2])
        self.assertEqual(plan["done"], [plan["slots"][2]])
        self.assertIsNone(server._consume_plan_slot(plan, "trend"))

    def test_no_matching_role_returns_none_and_changes_nothing(self):
        plan = self._plan(["photo", "useful", "service", "service", "rubric"])
        self.assertIsNone(server._consume_plan_slot(plan, "trend"))
        self.assertEqual(plan["done"], [])

    def test_already_done_slot_is_not_reused(self):
        plan = self._plan(["trend", "service", "service", "useful", "photo"])
        plan["done"] = [plan["slots"][0]]
        self.assertIsNone(server._consume_plan_slot(plan, "trend"))


class TestBootFlagState(unittest.TestCase):
    def test_unset(self):
        self.assertEqual(server._boot_flag_state(None), "unset")
        self.assertEqual(server._boot_flag_state(""), "unset")
        self.assertEqual(server._boot_flag_state(False), "unset")

    def test_done(self):
        self.assertEqual(server._boot_flag_state("done"), "done")
        self.assertEqual(server._boot_flag_state({"state": "done"}), "done")

    def test_running_fresh_vs_stale(self):
        now = time.time()
        self.assertEqual(server._boot_flag_state({"state": "running", "ts": int(now)}, now=now), "running")
        self.assertEqual(server._boot_flag_state({"state": "running", "ts": int(now - 3600)}, now=now), "stale")

    def test_legacy_running_without_timestamp_is_stale(self):
        # Pre-fix flags were the bare string "running": age unknown, must not
        # block the tag forever.
        self.assertEqual(server._boot_flag_state("running"), "stale")


class TestSafeCall(unittest.TestCase):
    def test_returns_captured_stdout(self):
        def fn():
            print('{"published": "123", "role": "trend"}')
        self.assertIn('"published"', server._safe_call("t", fn))

    def test_returns_none_on_exception(self):
        def boom():
            raise RuntimeError("claude empty")
        self.assertIsNone(server._safe_call("t", boom))

    def test_empty_output_is_returned_as_empty_string(self):
        self.assertEqual(server._safe_call("t", lambda: None), "")


class TestBootGap(unittest.TestCase):
    def test_second_caller_waits_for_gap(self):
        d = tempfile.mkdtemp(prefix="boot_gap_test_")
        server._boot_gap_wait(d, min_gap_s=0.5)
        t0 = time.time()
        server._boot_gap_wait(d, min_gap_s=0.5)
        self.assertGreaterEqual(time.time() - t0, 0.4)

    def test_concurrent_callers_serialize(self):
        d = tempfile.mkdtemp(prefix="boot_gap_test_")
        stamps = []

        def worker():
            with server._boot_lock(d):
                server._boot_gap_wait(d, min_gap_s=0.5)
                stamps.append(time.time())

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(stamps), 2)
        self.assertGreaterEqual(abs(stamps[1] - stamps[0]), 0.4)


class TestScoutAngleSurvivesTrendPost(unittest.TestCase):
    """make_post_biz('trend') must send the scout-brief angle to Claude.
    Regression: the trend-journal / evergreen-remix fallback used to run
    unconditionally and overwrite kind/topic/angle set from the brief."""

    def setUp(self):
        _wipe_data()
        # bot.py resolves its DATA_DIR paths once at import time; when the
        # whole suite runs, test_agent imports bot first with its own temp
        # dir (later deleted by its tearDownModule). Re-point the paths here.
        self._bot_paths = {}
        for name in ("BASE", "TOKEN_FILE", "PERSONA_FILE", "LESSONS_FILE", "STATE_FILE",
                     "STYLE_FILE", "BUSINESS_FILE", "VOCAB_FILE", "DB_FILE", "CPLAN_FILE",
                     "SHARED_OUTREACH_DB", "TOKEN_META", "IMG_DIR"):
            self._bot_paths[name] = getattr(bot, name)
            setattr(bot, name, os.path.join(_TMP, os.path.basename(getattr(bot, name))))
        self.addCleanup(self._restore_bot_paths)
        self._orig = {}
        self.prompts = []

        def stub(name, fn):
            self._orig[name] = getattr(bot, name)
            setattr(bot, name, fn)

        stub("find_hit_for_sequel", lambda: None)
        stub("_pick_quote_target", lambda s: None)
        stub("trend_log", lambda *a, **k: [])
        stub("_hook_options", lambda *a, **k: ([], ""))
        stub("pick_real_question", lambda *a, **k: None)
        stub("_sim_too_close", lambda *a, **k: False)
        stub("owner_rule_problems", lambda *a, **k: [])
        stub("mark_idea", lambda *a, **k: None)
        stub("log_event", lambda *a, **k: None)
        stub("recs_and_db_block", lambda *a, **k: "")
        stub("fewshot_block", lambda *a, **k: "")
        stub("knowledge_block", lambda *a, **k: "")
        stub("insights_block", lambda *a, **k: "")
        stub("guard", lambda t, *a, **k: t)
        stub("reviewed", lambda t, *a, **k: t)
        stub("judge_drafts", lambda drafts, *a, **k: (list(range(len(drafts))), ""))

        import evolve
        self._orig_evolve = evolve.pick_evergreen_remix
        evolve.pick_evergreen_remix = lambda *a, **k: None

        def gen(prompts, max_tokens=1500):
            self.prompts.extend(prompts)
            return [CANNED_DRAFT for _ in prompts]

        stub("_gen_drafts", gen)

    def _restore_bot_paths(self):
        for name, value in self._bot_paths.items():
            setattr(bot, name, value)

    def tearDown(self):
        for name, fn in self._orig.items():
            setattr(bot, name, fn)
        import evolve
        evolve.pick_evergreen_remix = self._orig_evolve

    def test_trend_post_uses_scout_angle(self):
        body = bot.make_post_biz("trend")
        self.assertTrue(self.prompts, "no draft prompt was generated")
        joined = "\n".join(self.prompts)
        self.assertIn("СКАУТ-БРИФ", joined)
        self.assertIn("Антиплагиат есебін оқу", joined)
        self.assertIn("Дипломды блокпен жинау", body)
        # The angle is consumed exactly once for the day.
        self.assertEqual(bot.kv_get("scout_day_studentswork.kz"),
                         datetime.datetime.now(bot.ALMATY).date().isoformat())
        self.assertEqual(bot.kv_get("scout_i_studentswork.kz"), 1)

    def test_second_trend_post_same_day_falls_back_without_scout(self):
        bot.make_post_biz("trend")
        self.prompts.clear()
        bot.make_post_biz("trend")
        joined = "\n".join(self.prompts)
        self.assertNotIn("СКАУТ-БРИФ", joined)


class TestTrendPickDecorrelated(unittest.TestCase):
    """Fallback trend rows are per-account tables; a plain random.choice
    over the same top-3 can hand all three siblings the same trend."""

    def test_same_rows_different_accounts_pick_different_rows(self):
        os.environ["THREADS_ACCOUNTS"] = ",".join(ACCTS)
        self.addCleanup(os.environ.pop, "THREADS_ACCOUNTS")
        rows = [(1, "d", "trend A", "", "", "тренд-пост", "A", "", "tag-a"),
                (2, "d", "trend B", "", "", "тренд-пост", "B", "", "tag-b"),
                (3, "d", "trend C", "", "", "тренд-пост", "C", "", "tag-c")]
        picks = set()
        for acct in ACCTS:
            bot.MY_USERNAME = acct
            try:
                picks.add(bot._trend_pick(rows, day="2026-11-20")[0])
            finally:
                bot.MY_USERNAME = "studentswork.kz"
        self.assertEqual(len(picks), 3)

    def test_pick_is_stable_per_account_per_day(self):
        os.environ["THREADS_ACCOUNTS"] = ",".join(ACCTS)
        self.addCleanup(os.environ.pop, "THREADS_ACCOUNTS")
        rows = [(i, "d", f"trend {i}", "", "", "тренд-пост", str(i), "", "")
                for i in range(1, 4)]
        bot.MY_USERNAME = "studentswork.kz"
        try:
            first = bot._trend_pick(rows, day="2026-11-20")
            self.assertEqual(first, bot._trend_pick(rows, day="2026-11-20"))
            self.assertNotEqual(first, bot._trend_pick(rows, day="2026-11-21"))
        finally:
            bot.MY_USERNAME = "studentswork.kz"


if __name__ == "__main__":
    unittest.main()
