"""Regression tests for 2026-11-22 post & carousel pipeline fixes.

Covers:
1. carousel.py: [word], punctuation tokenization/underline, cover caption contrast,
   and vertical balance of content slides (no 45% empty bottom void).
2. bot.py: _OUR_SERVICE_RX matching studentswork.kz/order, length budget hint in
   make_post_biz prompts, vision minimalist margin guidance, and 403 backoff in
   keyword_search_available().
3. accounts.py: portfolio-carousel instructions explicitly include WhatsApp CTA.
4. quality_gate.py: repetition_problems ignores repeated CTA lines/4-grams when
   cta_allowed=True while still catching repeated body 4-grams and closings.
5. comment_manager.py: no false-positive 3h no-reply SLA breach when poll loop
   is healthy and no comments are pending.
6. server.py: boot_post_once(..., role='carousel') resets car_try_, invokes
   cmd_carousel, guards against double-publish via car_done_, and skips plan slot
   consumption.
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_TMP = tempfile.TemporaryDirectory(prefix="threads_fix_20261122_", ignore_cleanup_errors=True)
os.environ["DATA_DIR"] = _TMP.name
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["CLAUDE_API_KEY"] = "test-claude-key"
os.environ["THREADS_ACCESS_TOKEN"] = "test-threads-token"
os.environ["THREADS_USER_ID"] = "123456"

import accounts  # noqa: E402
import bot  # noqa: E402
import carousel as car  # noqa: E402
import comment_manager as cm  # noqa: E402
import quality_gate as qg  # noqa: E402
import server  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


class TestCarouselLayoutAndPunctuation(unittest.TestCase):
    def test_tokenize_attaches_trailing_and_leading_punctuation(self):
        toks = car._tokenize_rich("[жасыл], ал кейін «[қызыл]»!")
        self.assertEqual(toks, [("жасыл,", True), ("ал", False), ("кейін", False), ("«қызыл»!", True)])

        self.assertEqual(car._split_accent_token("жасыл,"), ("", "жасыл", ","))
        self.assertEqual(car._split_accent_token("«қызыл»!"), ("«", "қызыл", "»!"))

        # Narrow wrap width must never put ',' alone at the start of a line
        f = car.golos(40, 500)
        lines = car.wrap_rich("Мәтінді [жасыл], ал кейін салыстырып тексер", f, 260)
        for ln in lines:
            self.assertFalse(ln[0][0].startswith(","), f"Orphan comma at line start: {lines}")

    def test_render_all_themes_balanced_and_clean(self):
        spec = {
            "format": "B",
            "topic": "Презентация сапасы",
            "post_text": "Слайд дизайнындағы 3 қате",
            "slides": [
                {
                    "kind": "cover",
                    "kicker": "слайд · кеңес",
                    "title": "[жасыл], ал [қызыл] түс неге бұзады",
                    "subtitle": "Комиссия 5 секундта байқайтын Ә Ғ Қ Ң Ө Ұ Ү Һ І белгілері",
                    "caption": "әріптестерге сақтап қойыңыз",
                },
                {
                    "kind": "text",
                    "num": "01",
                    "kicker": "қадам",
                    "title": "Бір слайд — [бір ой]",
                    "bullets": ["Тақырып қысқа болсын", "Нақты сан көрсет"],
                },
                {
                    "kind": "text",
                    "num": "02",
                    "kicker": "салыстыру",
                    "title": "Қате vs [Дұрыс]",
                    "compare": {"bad": "Бәрін бір бетке тығу", "good": "Бір тезис пен нақты график"},
                },
                {
                    "kind": "text",
                    "num": "03",
                    "kicker": "нәтиже",
                    "title": "Мәтінді [қысқарту]",
                    "body": "Үш сөйлемнен артық жазба, оқырман назарын сақта",
                },
                {
                    "kind": "cta",
                    "kicker": "қызмет",
                    "title": "Уақыт [жетпесе]",
                    "body": "Слайдты қолмен жинап береміз",
                    "caption": "WhatsApp профильде",
                },
            ],
        }
        from PIL import Image

        for theme in ("studentswork", "esse", "pedagog"):
            out = os.path.join(_TMP.name, f"preview_{theme}")
            s = dict(spec, theme=theme, handle="@" + theme)
            paths = car.render_carousel(s, out)
            self.assertEqual(len(paths), 5)
            self.assertEqual(car.ISSUES, [], f"{theme} issues: {car.ISSUES}")

            # Verify content slides (index 1, 2, 3) have card/ink pixels reaching well below y=780
            # (instead of leaving the bottom ~45% completely blank paper).
            for idx in (1, 2, 3):
                im = Image.open(paths[idx]).convert("RGB")
                pal = car.resolve_palette(car.resolve_design(theme), None)
                bg = pal["bg"]
                # Count pixels significantly distinct from paper bg in y=760..1120 band
                band = im.crop((car.MARGIN, 760, car.W - car.MARGIN, 1120))
                raw_bytes = band.tobytes()
                non_bg = sum(
                    1
                    for j in range(0, len(raw_bytes), 3)
                    if abs(raw_bytes[j] - bg[0]) + abs(raw_bytes[j + 1] - bg[1]) + abs(raw_bytes[j + 2] - bg[2]) > 22
                )
                self.assertGreater(non_bg, 2500, f"{theme} slide {idx+1} lower zone too empty ({non_bg})")


class TestBotGatesAndPrompts(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM kv")

    def test_our_service_rx_accepts_studentswork_order(self):
        text = (
            "Сессияға 4 құрал 📌\n"
            "1) NotebookLM: сұрақ-жауап\n"
            "2) Consensus: ғылыми жауап\n"
            "Дедлайн қысып кетсе, бізге жаз: studentswork.kz/order"
        )
        self.assertEqual(bot.owner_rule_problems(text, "полезный-ии"), [])

        # Order link alone without 'біз' also counts as our service pointer
        text_no_biz = (
            "Сессияға 4 құрал 📌\n"
            "1) NotebookLM: сұрақ-жауап\n"
            "2) Consensus: ғылыми жауап\n"
            "Тапсырыс: studentswork.kz/order"
        )
        self.assertEqual(bot.owner_rule_problems(text_no_biz, "полезный-ии"), [])

    def test_keyword_search_available_respects_403_backoff(self):
        self.assertTrue(bot.keyword_search_available())
        bot.kv_set("kw_search_403_until", int(bot.time.time()) + 3600)
        self.assertFalse(bot.keyword_search_available())
        bot.kv_set("kw_search_403_until", int(bot.time.time()) - 10)
        self.assertTrue(bot.keyword_search_available())

    def test_portfolio_carousel_formats_include_whatsapp_cta(self):
        for name, fmts in (
            ("studentswork", accounts.STUDENTSWORK_FORMATS),
            ("esse", accounts.ESSE_FORMATS),
            ("pedagog", accounts.PEDAGOG_FORMATS),
        ):
            spec = fmts["портфолио-карусель"]
            self.assertIn("WhatsApp", spec, f"{name} missing WhatsApp in портфолио-карусель")
            self.assertTrue(bot._OUR_SERVICE_RX.search(spec), name)

    def test_make_post_biz_prompt_includes_length_budget_for_trend(self):
        prompts = []
        with mock.patch.object(bot, "_pick_scout_angle", return_value="Антиплагиат тексеру"), \
             mock.patch.object(bot, "_hook_options", return_value=([], "")), \
             mock.patch.object(bot, "recs_and_db_block", return_value=""), \
             mock.patch.object(bot, "fewshot_block", return_value=""), \
             mock.patch.object(bot, "knowledge_block", return_value=""), \
             mock.patch.object(bot, "insights_block", return_value=""), \
             mock.patch.object(bot, "guard", side_effect=lambda t, *a, **k: t), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *a, **k: t), \
             mock.patch.object(bot, "judge_drafts", return_value=([0], "")), \
             mock.patch.object(bot, "load_state", return_value={"posts": [], "kinds": []}), \
             mock.patch.object(bot, "save_state"), \
             mock.patch.object(bot, "_gen_drafts", side_effect=lambda ps: prompts.extend(ps) or ["Комиссия слайдты 5 секундта бағалайды, негізгі ой бірінші жолда тұруы тиіс\nTAG: студенттер"]):
            bot.make_post_biz("trend")
        self.assertTrue(prompts)
        self.assertIn("ҰЗЫНДЫҚ ШЕГІ: ≤ 220 таңба", prompts[0])

    def test_vision_prompt_allows_balanced_minimalist_whitespace(self):
        captured = []
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
             mock.patch.object(bot, "claude", side_effect=lambda s, c, *a, **k: captured.append(c) or '{"ok": true}'):
            probs = bot.carousel_vision_check(["/tmp/a.png"])
        self.assertEqual(probs, [])
        self.assertIn("минималистік бос жиектер", captured[0][0]["text"])


class TestQualityGateCtaRepetition(unittest.TestCase):
    def test_repeated_cta_allowed_when_cta_allowed_true(self):
        recent = [
            "Диплом жазудың 3 жолы: жоспар, дереккөз, талдау.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
            "Эссе құрылымы қалай құрылады: тезис пен дәлел.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
            "ҚМЖ мақсаты өлшенетін етістікпен жазылады.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
        ]
        candidate = (
            "Сессияға 4 ЖИ: NotebookLM, Consensus, Elicit, Scite.\n"
            "Тапсырыс WhatsApp арқылы (сілтеме профильде)"
        )
        probs = qg.repetition_problems(candidate, recent, cta_allowed=True)
        self.assertEqual(probs, [], probs)

    def test_repeated_body_4grams_still_caught_when_cta_allowed(self):
        recent = [
            "Антиплагиат пайызын түсіру үшін сөз ауыстыру жарамайды.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
            "Көп студент антиплагиат пайызын түсіру үшін сөздерді ауыстырады.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
        ]
        candidate = (
            "Түнде антиплагиат пайызын түсіру үшін синоним қолданба.\n"
            "Тапсырыс WhatsApp арқылы (сілтеме профильде)"
        )
        probs = qg.repetition_problems(candidate, recent, cta_allowed=True)
        self.assertTrue(any("бір ой соңғы посттарда" in p for p in probs), probs)

    def test_cta_still_blocked_when_cta_disallowed(self):
        recent = [
            "Бірінші пост.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
            "Екінші пост.\nТапсырыс WhatsApp арқылы (сілтеме профильде)",
        ]
        candidate = "Үшінші пост.\nТапсырыс WhatsApp арқылы (сілтеме профильде)"
        probs = qg.repetition_problems(candidate, recent, cta_allowed=False)
        self.assertTrue(any("WhatsApp-қа шақырумен бітті" in p for p in probs))
        self.assertTrue(any("соңғы жол" in p for p in probs))


class TestCommentSlaNoFalsePositive(unittest.TestCase):
    def _bot(self, now_ts, last_reply_ts, last_cycle_ts, pending=None):
        class B:
            MY_USERNAME = "studentswork.kz"

            def __init__(self):
                self._state = {"pending": pending or {}}
                self.kv = {"cm_reply_last_ts": last_cycle_ts}

            def load_state(self):
                return self._state

            def kv_get(self, k, default=None):
                return self.kv.get(k, default)

            def db_rows(self, sql, args=()):
                if "FROM approvals" in sql:
                    return [(0, 0)]
                if "COUNT(*) FROM posts" in sql:
                    return [(3,)]
                if "MAX(ts) FROM replies" in sql:
                    return [(last_reply_ts,)]
                return [(0,)]

        return B()

    def test_healthy_loop_with_zero_comments_has_no_breach(self):
        now = datetime.datetime(2026, 11, 22, 14, 0, tzinfo=ALMATY)
        now_ts = int(now.timestamp())
        b = self._bot(now_ts, last_reply_ts=now_ts - 5 * 3600, last_cycle_ts=now_ts - 60, pending={})
        self.assertEqual(cm.sla_breaches(b, now=now), [])

    def test_pending_comment_with_no_reply_still_flags_breach(self):
        now = datetime.datetime(2026, 11, 22, 14, 0, tzinfo=ALMATY)
        now_ts = int(now.timestamp())
        b = self._bot(
            now_ts,
            last_reply_ts=now_ts - 5 * 3600,
            last_cycle_ts=now_ts - 60,
            pending={"c1": now_ts - 120},
        )
        breaches = cm.sla_breaches(b, now=now)
        self.assertTrue(any("3 сағаттан бері" in x for x in breaches), breaches)


class TestBootPostCarousel(unittest.TestCase):
    def _plan(self):
        day = datetime.date(2026, 11, 22)
        slots = [int(datetime.datetime(day.year, day.month, day.day, h, 0, tzinfo=ALMATY).timestamp()) for h in (10, 14, 18, 21)]
        roles = {str(s): r for s, r in zip(slots, ("photo", "useful", "service", "trend"))}
        return {"date": "2026-11-22", "slots": slots, "roles": roles, "done": [], "carousel": slots[0]}

    def test_boot_post_carousel_publishes_resets_car_try_and_leaves_slots(self):
        calls = []

        class FakeCarouselBot:
            def __init__(self, succeed=True):
                self.kv = {"car_try_2026-11-22": 2}
                self.succeed = succeed

            def kv_get(self, k, default=None):
                return self.kv.get(k, default)

            def kv_set(self, k, v):
                self.kv[k] = v

            def kv_claim_once(self, k, v):
                if k in self.kv:
                    return False
                self.kv[k] = v
                return True

            def kv_release(self, k):
                self.kv.pop(k, None)

            def cmd_carousel(self, dry=False):
                calls.append(("carousel", self.kv.get("car_try_2026-11-22")))
                if self.succeed:
                    self.kv["car_done_2026-11-22"] = "1800000001"
                    return "1800000001"
                return None

        now = datetime.datetime(2026, 11, 22, 14, 30, tzinfo=ALMATY)
        plan = self._plan()
        fake = FakeCarouselBot(succeed=True)
        plan_path = os.path.join(_TMP.name, "car_boot_plan.json")
        status = server.boot_post_once(fake, lambda n: plan, plan_path, "car20261122", "carousel", now=now)
        self.assertEqual(status, "posted")
        self.assertEqual(calls, [("carousel", "0")])
        self.assertEqual(fake.kv_get("boot_post_done_car20261122"), "done")
        self.assertEqual(plan["done"], [])

        # Subsequent boot with car_done already set returns 'done' without re-posting
        status2 = server.boot_post_once(fake, lambda n: plan, plan_path, "car20261122_2", "carousel", now=now)
        self.assertEqual(status2, "done")
        self.assertEqual(len(calls), 1)

        # Failed carousel clears claim and returns 'failed'
        fail_bot = FakeCarouselBot(succeed=False)
        status_fail = server.boot_post_once(fail_bot, lambda n: plan, plan_path, "car_fail", "carousel", now=now)
        self.assertEqual(status_fail, "failed")
        self.assertNotIn("boot_post_done_car_fail", fail_bot.kv)


if __name__ == "__main__":
    unittest.main()
