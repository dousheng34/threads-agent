"""Tests for log-fixes 2026-11-22 (branch log-fixes-2026-11-22).

Covers the failures found in the Railway logs for the evening of
21.11.2026: KeyError 'прайс' (already fixed in main, pinned here),
carousel vision non-JSON + slide word-count overshoot, service-creative
too long (owner_reject x3). Later commits in this branch add tests for
the carousel-clock and reply-timeout failures.
Stdlib unittest, no network, no Threads API calls.
"""
import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="threads_logfix_test_", ignore_cleanup_errors=True)
os.environ["DATA_DIR"] = _TMP.name
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["CLAUDE_API_KEY"] = "test-claude-key"
os.environ["THREADS_ACCESS_TOKEN"] = "test-threads-token"
os.environ["THREADS_USER_ID"] = "123456"

# NOTE: do NOT set PUBLIC_URL at module import: admin._tg_app_markup
# appends a Mini App web_app button (no callback_data) to every keyboard
# whenever PUBLIC_URL is set, which breaks test_agent's Telegram case
# test that reads b["callback_data"] off every button. Tests that need
# a public base set it scoped via mock.patch.dict (see TestCarouselClocks).

import bot  # noqa: E402
import carousel as car  # noqa: E402
import editorial_schedule as es  # noqa: E402
import quality_gate as qg  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def _clean_spec():
    """A carousel spec that passes every deterministic check."""
    return {
        "format": "C", "trend_id": 0, "tag": "дипломдық жұмыс",
        "topic": "Диплом қорғау жоспары",
        "post_text": "Дипломды кешіктірмей тапсырудың 5 қадамы",
        "slides": [
            {"kind": "cover", "kicker": "диплом", "title": "Қорғау [фишкасы]", "subtitle": "Комиссия не сұрайды"},
            {"kind": "text", "num": "01", "kicker": "қадам", "title": "Кіріспе [2 минут]", "body": "Дипломды жазуды тақырыпты бекітуден баста"},
            {"kind": "text", "num": "02", "kicker": "қадам", "title": "Слайд [саны]", "bullets": ["12 слайд", "1 кесте", "1 график"]},
            {"kind": "text", "num": "03", "kicker": "қадам", "title": "Сұраққа [жауап]", "compare": {"bad": "жаттап алу", "good": "3 тезис дайындау"}},
            {"kind": "cta", "kicker": "үлгермесең", "title": "Бізге [жаз]", "body": "Дипломды қолмен жазып береміз", "caption": "WhatsApp профильде"},
        ],
    }


class TestJsonFromRobust(unittest.TestCase):
    def test_plain_json_unchanged(self):
        self.assertEqual(bot._json_from('{"ok": true}'), {"ok": True})

    def test_markdown_fence_stripped(self):
        self.assertEqual(bot._json_from('```json\n{"ok": true}\n```'), {"ok": True})

    def test_prose_around_json_extracted(self):
        self.assertEqual(bot._json_from('Міне нәтиже: {"ok": false, "problems": ["x"]} болды.'),
                         {"ok": False, "problems": ["x"]})

    def test_trailing_comma_repaired(self):
        self.assertEqual(bot._json_from('{"ok": true,}'), {"ok": True})

    def test_no_braces_is_none(self):
        self.assertIsNone(bot._json_from("not json at all"))
        self.assertIsNone(bot._json_from(""))
        self.assertIsNone(bot._json_from(None))


class TestCarouselVisionUnavailable(unittest.TestCase):
    """21.11 studentswork 18:19 + 22.11 pedagog 09:07: vision answered in
    prose twice; the carousel died. Now it reports vision_unavailable
    (make_carousel_biz publishes on deterministic checks instead)."""

    def test_non_json_twice_reports_unavailable(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", return_value="not json at all"):
            probs = bot.carousel_vision_check(["/tmp/x.png"])
        self.assertEqual(len(probs), 1)
        self.assertTrue(probs[0].startswith(bot.VISION_UNAVAILABLE))
        self.assertIn("JSON", probs[0])

    def test_second_attempt_uses_stricter_prompt(self):
        systems = []

        def fake_claude(system, content, *args, **kwargs):
            systems.append(system)
            return "garbage"

        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude", side_effect=fake_claude):
            bot.carousel_vision_check(["/tmp/x.png"])
        self.assertEqual(len(systems), 2)
        self.assertNotEqual(systems[0], systems[1])
        self.assertIn("басқа ештеңе жазба", systems[1])

    def test_real_problems_still_fail(self):
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
                mock.patch.object(bot, "claude",
                                  return_value='{"ok": false, "problems": ["слайд 2: мәтін кесіліп тұр"]}'):
            probs = bot.carousel_vision_check(["/tmp/x.png"])
        self.assertTrue(probs)
        self.assertFalse(any(p.startswith(bot.VISION_UNAVAILABLE) for p in probs))


class TestCarTrimWords(unittest.TestCase):
    """21.11 attempt 2: slides had 33/36/33 words after being told the
    exact counts. The trim is deterministic now."""

    def test_overlong_slide_trimmed_to_28(self):
        spec = _clean_spec()
        spec["slides"][1]["body"] = " ".join(["сөз"] * 40)
        self.assertEqual(bot._car_slide_words(spec["slides"][1]), 40 + 3)  # body + title
        notes = bot._car_trim_words(spec)
        self.assertTrue(notes)
        self.assertLessEqual(bot._car_slide_words(spec["slides"][1]), 28)
        self.assertEqual(bot._car_text_problems(spec), [])

    def test_bullets_dropped_first(self):
        spec = _clean_spec()
        spec["slides"][2]["bullets"] = ["бірінші кеңес"] * 10
        bot._car_trim_words(spec)
        self.assertLessEqual(bot._car_slide_words(spec["slides"][2]), 28)

    def test_clean_spec_not_touched(self):
        spec = _clean_spec()
        self.assertEqual(bot._car_trim_words(spec), [])
        self.assertEqual(bot._car_text_problems(spec), [])

    def test_only_word_count_problems_detected(self):
        self.assertTrue(bot._only_word_count_problems(
            ["слайд 2: мәтін тым көп (33 сөз, ең көбі 28), қысқарт"]))
        self.assertFalse(bot._only_word_count_problems(
            ["слайд 2: мәтін тым көп (33 сөз, ең көбі 28), қысқарт",
             "post_text 1-280 таңба болуы керек"]))
        self.assertFalse(bot._only_word_count_problems([]))


class TestCarScrubLeaks(unittest.TestCase):
    def test_editor_note_sentence_dropped(self):
        spec = _clean_spec()
        spec["slides"][1]["body"] = "Тақырыпты бекіт, жоспар құр. Мәтінде жоқ нәрсені қоспа."
        dropped = bot._car_scrub_leaks(spec)
        self.assertTrue(dropped)
        self.assertNotIn("мәтінде жоқ", spec["slides"][1]["body"])
        self.assertIn("Тақырыпты бекіт", spec["slides"][1]["body"])

    def test_clean_spec_not_touched(self):
        spec = _clean_spec()
        self.assertEqual(bot._car_scrub_leaks(spec), [])


class TestCarouselVisionFallbackPublishes(unittest.TestCase):
    """End-to-end: spec is clean, vision answers prose twice -> the
    carousel is still produced (deterministic checks passed)."""

    def test_make_carousel_biz_publishes_on_vision_unavailable(self):
        spec_json = json.dumps(_clean_spec(), ensure_ascii=False)
        with mock.patch.object(bot, "_car_preview_blocks", return_value=[]), \
             mock.patch.object(bot, "_pick_winning_hook", return_value="Дипломды кешіктірмей тапсыру"), \
             mock.patch.object(bot, "claude", side_effect=[spec_json, "garbage", "garbage"]), \
             mock.patch.object(car, "render_carousel", return_value=["/tmp/s1.png"] * 5) as render, \
             mock.patch.object(car, "ISSUES", []):
            got = bot.make_carousel_biz()
        self.assertEqual(got["spec"]["topic"], "Диплом қорғау жоспары")
        self.assertEqual(len(got["paths"]), 5)
        render.assert_called_once()


class TestTrimToBudget(unittest.TestCase):
    """21.11 studentswork 17:52: 'қызмет-креатив' 303 chars, owner_reject
    x3, slot lost. A length-only rejection is now trimmed
    deterministically (hook + CTA kept) instead of re-asking Claude."""

    HOOK = "Дипломды соңғы түні жазғандар ғана түсінеді"
    MID = ("Бірінші тарауды бастау ең қиыны, сондықтан алдымен жоспар құр, дереккөз жина, жетекшіге көрсетіп, түзетуін ал. "
           "Екінші тарауда талдау мен мысалдар болуы керек, үшінші тарауда қорытынды мен ұсыныстар жазылады.")
    CTA = "WhatsApp арқылы жаз: studentswork.kz/order"

    def _draft(self):
        return f"{self.HOOK}\n{self.MID}\n{self.CTA}"

    def test_trims_middle_keeps_hook_and_cta(self):
        text = self._draft()
        self.assertGreater(len(text), 280)
        out = qg.trim_to_budget(text, 280)
        self.assertTrue(out)
        self.assertLessEqual(len(out), 280)
        self.assertTrue(out.startswith(self.HOOK))
        self.assertTrue(out.rstrip().endswith(self.CTA))
        self.assertGreaterEqual(len(out), 20)

    def test_short_text_unchanged(self):
        text = f"{self.HOOK}\n{self.CTA}"
        self.assertEqual(qg.trim_to_budget(text, 280), text)

    def test_impossible_budget_returns_empty(self):
        self.assertEqual(qg.trim_to_budget(f"{self.HOOK}\n{self.CTA}", 10), "")
        self.assertEqual(qg.trim_to_budget("", 280), "")

    def test_owner_length_only_is_trimmable(self):
        text = self._draft()
        probs = bot.owner_rule_problems(text, "қызмет-креатив")
        self.assertTrue(probs)
        self.assertTrue(all(p.startswith("тым ұзын") for p in probs))
        trimmed = bot._try_length_trim(text, "қызмет-креатив", probs)
        self.assertTrue(trimmed)
        self.assertLessEqual(len(trimmed), 280)
        self.assertEqual(bot.owner_rule_problems(trimmed, "қызмет-креатив"), [])



if __name__ == "__main__":
    unittest.main()
