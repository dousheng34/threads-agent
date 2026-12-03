"""Tests for the empty-post fix (2026-11-21, studentswork.kz useful slots).

Regression: on 20.11.2026 (20:54, 22:44) and 21.11.2026 (12:02) the
studentswork.kz worker logged `RuntimeError: empty post` and the slot was
silently lost — due_slot() had already marked it done and
server._is_retryable_post_error() returns False for a plain RuntimeError,
so nothing was re-queued and nothing recorded the loss. No network, no
publishing: Claude and the Threads API are stubbed; state lives in a temp
DATA_DIR.
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_TMP = tempfile.mkdtemp(prefix="empty_post_test_")
os.environ["DATA_DIR"] = _TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"

import bot  # noqa: E402
import healthcheck  # noqa: E402
import server  # noqa: E402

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


class _BizStubs(unittest.TestCase):
    """make_post_biz() with every Claude/DB helper stubbed, like
    test_boot_post.TestScoutAngleSurvivesTrendPost."""

    def setUp(self):
        _wipe_data()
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
        stub("mark_idea", lambda *a, **k: None)
        stub("log_event", lambda *a, **k: None)
        stub("recs_and_db_block", lambda *a, **k: "")
        stub("fewshot_block", lambda *a, **k: "")
        stub("knowledge_block", lambda *a, **k: "")
        stub("insights_block", lambda *a, **k: "")
        stub("guard", lambda t, *a, **k: t)
        stub("reviewed", lambda t, *a, **k: t)
        stub("judge_drafts", lambda drafts, *a, **k: (list(range(len(drafts))), ""))
        stub("owner_rule_problems", lambda *a, **k: [])
        stub("_gen_drafts", lambda prompts, max_tokens=1500: [CANNED_DRAFT for _ in prompts])

        import evolve
        self._orig_evolve = evolve.pick_evergreen_remix
        evolve.pick_evergreen_remix = lambda *a, **k: None

    def _restore_bot_paths(self):
        for name, value in self._bot_paths.items():
            setattr(bot, name, value)

    def tearDown(self):
        for name, fn in self._orig.items():
            setattr(bot, name, fn)
        import evolve
        evolve.pick_evergreen_remix = self._orig_evolve


class TestEmptyPostError(_BizStubs):
    def test_attributes_and_str(self):
        err = bot.EmptyPostError(role="useful", kind="полезный-ии",
                                 topic="курстық", reason="try 1: gate: too long")
        self.assertIsInstance(err, RuntimeError)
        self.assertEqual(err.role, "useful")
        self.assertEqual(err.kind, "полезный-ии")
        self.assertEqual(err.topic, "курстық")
        self.assertIn("gate: too long", str(err))
        self.assertIn("empty post", str(err))

    def test_is_not_retryable_for_server(self):
        # A slot that failed generation must NOT be re-queued: the fallback
        # already tried a different format, retrying the same slot cannot help.
        self.assertFalse(server._is_retryable_post_error(
            bot.EmptyPostError(role="useful", kind="полезный-ии", reason="no drafts")))


class TestMakePostBizEmpty(_BizStubs):
    def test_no_drafts_raises_diagnosed_empty_post_error(self):
        # Filler templates are disabled so low-quality templates never ship on live feeds.
        bot._gen_drafts = lambda prompts, max_tokens=1500: ["" for _ in prompts]
        with self.assertRaises(bot.EmptyPostError) as ctx:
            bot.make_post_biz("useful")
        err = ctx.exception
        self.assertEqual(err.role, "useful")
        self.assertIn(err.kind, ("полезный-ии", "инсайт-разбор", "пайдалы тізім", "кеңес қадамдар", "контр-тезис", "бұрын-кейін"))
        self.assertIn("no drafts", err.reason)

    def test_template_also_fails_raises_diagnosed_error(self):
        # Only when the template cannot ship either (no suitable format):
        # a diagnosed error, so the scheduler records the failed slot.
        bot._gen_drafts = lambda prompts, max_tokens=1500: ["" for _ in prompts]
        orig_tpl = bot._template_fallback_post
        bot._template_fallback_post = lambda *a, **k: ""
        self.addCleanup(setattr, bot, "_template_fallback_post", orig_tpl)
        with self.assertRaises(bot.EmptyPostError) as ctx:
            bot.make_post_biz("useful")
        err = ctx.exception
        self.assertEqual(err.role, "useful")
        self.assertIn(err.kind, ("полезный-ии", "инсайт-разбор", "пайдалы тізім", "кеңес қадамдар", "контр-тезис", "бұрын-кейін"))
        self.assertIn("no drafts", err.reason)

    def test_gate_rejection_falls_back_to_other_format(self):
        # Every main-loop draft is rejected by the gate, but the fallback
        # (short opinion post, different format/topic) still ships.
        bot.owner_rule_problems = lambda *a, **k: ["тым ұзын (480 таңба): қысқарт"]
        body = bot.make_post_biz("useful")
        self.assertIn("Дипломды блокпен жинау", body)
        self.assertEqual(bot.LAST_META.get("kind"), "қысқа вброс")
        self.assertEqual(bot.LAST_META.get("judge"), "fallback")

    def test_gate_rejection_and_empty_fallback_raises_with_reason(self):
        # Gate rejects the main drafts AND the fallback draft is empty AND
        # the template cannot ship: the error must name the gate, not just
        # "empty post".
        bot.owner_rule_problems = lambda *a, **k: ["тым ұзын (480 таңба): қысқарт"]
        orig_tpl = bot._template_fallback_post
        bot._template_fallback_post = lambda *a, **k: ""
        self.addCleanup(setattr, bot, "_template_fallback_post", orig_tpl)

        def gen(prompts, max_tokens=1500):
            # fallback prompt is the short-opinion one ("5-15 сөз") — starve it
            return ["" if "5-15 сөз" in p else CANNED_DRAFT for p in prompts]

        bot._gen_drafts = gen
        with self.assertRaises(bot.EmptyPostError) as ctx:
            bot.make_post_biz("useful")
        self.assertIn("gate", ctx.exception.reason)
        self.assertIn("тым ұзын", ctx.exception.reason)

    def test_too_similar_drafts_still_ship_on_last_try(self):
        # Near-duplicate drafts: tries 1-2 are skipped by the similarity
        # check, but the last try ships anyway instead of failing the slot —
        # a similar post beats no post.
        bot._sim_too_close = lambda *a, **k: True
        body = bot.make_post_biz("useful")
        self.assertIn("Дипломды блокпен жинау", body)


class TestTemplateFallback(_BizStubs):
    def _state(self):
        return bot.load_state()

    def test_picks_least_similar_variant(self):
        # First template ships; once its text is among recent posts, the
        # next call must pick a DIFFERENT variant (least-similar wins).
        s = self._state()
        first = bot._template_fallback_post(s, role="useful", failed_kind="полезный-ии")
        self.assertTrue(first)
        s["posts"].append(first)
        bot.save_state(s)
        second = bot._template_fallback_post(bot.load_state(), role="useful",
                                             failed_kind="полезный-ии")
        self.assertTrue(second)
        self.assertNotEqual(first, second)

    def test_template_passes_hard_gate_and_has_no_price(self):
        s = self._state()
        body = bot._template_fallback_post(s, role="useful", failed_kind="полезный-ии")
        self.assertTrue(body)
        self.assertEqual(bot.qg.hard_problems(body, "post", bot.MY_USERNAME,
                                              getattr(bot.accounts, "PROFILES", {})), [])
        self.assertNotRegex(body, r"\d\s*(тг|теңге|тенге|₸)")


class TestCarouselFailed(_BizStubs):
    def test_nonjson_three_times_raises_diagnosed_error(self):
        import evolve
        orig = {}
        for name, fn in (
                ("claude", lambda *a, **k: "not json at all"),
                ("trend_log", lambda *a, **k: []),
                ("recs_and_db_block", lambda *a, **k: ""),
                ("insights_block", lambda *a, **k: ""),
                ("knowledge_block", lambda *a, **k: ""),
                ("_pick_winning_hook", lambda *a, **k: "hook"),
        ):
            orig[name] = getattr(bot, name)
            setattr(bot, name, fn)
        orig_evolve = evolve.pick_evergreen_remix
        evolve.pick_evergreen_remix = lambda *a, **k: None
        try:
            with self.assertRaises(bot.CarouselFailedError) as ctx:
                bot.make_carousel_biz()
        finally:
            for name, fn in orig.items():
                setattr(bot, name, fn)
            evolve.pick_evergreen_remix = orig_evolve
        err = ctx.exception
        self.assertIsInstance(err, RuntimeError)
        self.assertEqual(err.attempts, 3)
        self.assertIn("JSON", err.reason)

    def test_cmd_carousel_trend_fallback_failure_returns_none(self):
        # Second failed carousel attempt + failing trend fallback must not
        # raise out of cmd_carousel: the visual slot is lost but logged,
        # the worker keeps running.
        today = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.kv_set("car_try_" + today, "1")  # cmd_carousel increments to 2
        orig_env = dict(os.environ)
        os.environ["CAROUSEL"] = "1"
        os.environ["PUBLIC_URL"] = "https://example.com"
        orig_make = bot.make_carousel_biz
        orig_post = bot.cmd_post
        bot.make_carousel_biz = lambda: (_ for _ in ()).throw(
            bot.CarouselFailedError(attempts=3, reason="test"))
        bot.cmd_post = lambda *a, **k: (_ for _ in ()).throw(
            bot.EmptyPostError(role="trend", kind="тренд-пост", reason="test"))
        try:
            self.assertIsNone(bot.cmd_carousel())
        finally:
            bot.make_carousel_biz = orig_make
            bot.cmd_post = orig_post
            os.environ.clear()
            os.environ.update(orig_env)


class TestRecordFailedSlot(unittest.TestCase):
    def test_record_keeps_role_kind_reason(self):
        plan = {"slots": [1000, 2000], "done": [1000], "roles": {"1000": "useful"}}
        err = bot.EmptyPostError(role="useful", kind="полезный-ии",
                                 topic="курстық", reason="try 1: gate: too long")
        server._record_failed_slot(plan, 1000, "useful", err)
        self.assertEqual(len(plan["failed"]), 1)
        rec = plan["failed"][0]
        self.assertEqual(rec["slot"], 1000)
        self.assertEqual(rec["role"], "useful")
        self.assertEqual(rec["kind"], "полезный-ии")
        self.assertIn("too long", rec["reason"])
        # the slot stays consumed — only its loss is now recorded
        self.assertIn(1000, plan["done"])

    def test_record_capped_at_20(self):
        plan = {}
        for i in range(25):
            server._record_failed_slot(plan, 1000 + i, "useful",
                                       bot.EmptyPostError(reason=f"r{i}"))
        self.assertEqual(len(plan["failed"]), 20)
        self.assertEqual(plan["failed"][-1]["reason"], "r24")


class TestHealthcheckFailedSlot(unittest.TestCase):
    def test_failed_slot_visible_in_plan(self):
        d = tempfile.mkdtemp(prefix="health_failed_")
        today = datetime.datetime.now(bot.ALMATY).date().isoformat()
        slot = int(datetime.datetime.now(bot.ALMATY).timestamp()) - 3600
        plan = {"date": today, "slots": [slot], "done": [slot], "roles": {str(slot): "useful"},
                "failed": [{"slot": slot, "role": "useful", "kind": "полезный-ии",
                            "reason": "try 1: gate: too long", "ts": slot}]}
        with open(os.path.join(d, "plan_studentswork.kz.json"), "w") as f:
            json.dump(plan, f)
        res = healthcheck.check_account(d, "studentswork.kz", record=False, alert=False)
        self.assertEqual(res["plan"]["failed"], 1)
        self.assertEqual(res["plan"]["failed_last"]["kind"], "полезный-ии")
        codes = [i["code"] for i in res["issues"]]
        self.assertIn("slot_failed", codes)


if __name__ == "__main__":
    unittest.main()
