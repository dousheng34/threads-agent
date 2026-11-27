"""Posts cut mid-word ("...быз буг"): a reply that hit max_tokens must never
be treated as a finished post, and the editor must not shorten a post into a
fragment."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="threads_cutoff_test_", ignore_cleanup_errors=True)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

bot = None

# Real fragments reported on 27.11 (all ended mid-word or mid-sentence).
CUT_SAMPLES = ["Курстық жұмыс қиын ба? Біз бүг", "Диплом жазу қиын, быз буг",
               "Дедлайн ертең. Біз бүгін көмектес", "Мына 3 кеңесті сендерге және",
               "Жазуға уақыт жоқ па? Бүгін жазы"]


def tearDownModule():
    import gc
    gc.collect()
    _TMP.cleanup()


def _resp(text, stop_reason):
    r = mock.MagicMock()
    r.status_code = 200
    payload = {"content": [{"type": "text", "text": text}], "stop_reason": stop_reason,
               "usage": {"input_tokens": 10, "output_tokens": 10}}
    r.text = json.dumps(payload)
    r.json.return_value = payload
    r.raise_for_status.return_value = None
    return r


class TestCutOffPosts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global bot
        if "bot" not in sys.modules:
            os.environ.setdefault("DATA_DIR", _TMP.name)
            os.environ.setdefault("THREADS_ACCOUNT", "studentswork.kz")
            os.environ.setdefault("CLAUDE_API_KEY", "test-claude-key")
        import bot as _bot
        bot = _bot

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=_TMP.name)
        self.orig = {"BASE": bot.BASE, "DB_FILE": bot.DB_FILE}
        bot.BASE = self.dir
        bot.DB_FILE = os.path.join(self.dir, f"agent_{bot.ACCOUNT}.db")
        self.env = mock.patch.dict(os.environ, {
            "DATA_DIR": self.dir, "CLAUDE_API_KEY": "test-claude-key",
            "CLAUDE_DAILY_BUDGET_USD": "0", "CLAUDE_MONTHLY_BUDGET_USD": "0",
            "CLAUDE_THINKING": "0", "API_PACE": "0"})
        self.env.start()
        bot.db()

    def tearDown(self):
        self.env.stop()
        for k, v in self.orig.items():
            setattr(bot, k, v)

    def test_require_complete_drops_max_tokens_reply(self):
        for frag in CUT_SAMPLES:
            with mock.patch.object(bot.requests, "post", return_value=_resp(frag, "max_tokens")):
                self.assertEqual(bot.claude("sys", "hi", 100, require_complete=True), "", frag)

    def test_complete_reply_and_default_behaviour_unchanged(self):
        with mock.patch.object(bot.requests, "post", return_value=_resp("Біз бүгін көмектесеміз", "end_turn")):
            self.assertEqual(bot.claude("sys", "hi", 100, require_complete=True), "Біз бүгін көмектесеміз")
        # Without the flag (analyst, carousel, ...) the old behaviour stays.
        with mock.patch.object(bot.requests, "post", return_value=_resp("Біз бүг", "max_tokens")):
            self.assertEqual(bot.claude("sys", "hi", 100), "Біз бүг")

    def test_gen_drafts_and_editors_ask_for_complete_replies(self):
        seen = []

        def fake(*a, **kw):
            seen.append(kw.get("require_complete"))
            return ""

        with mock.patch.object(bot, "claude", side_effect=fake), \
                mock.patch.object(bot, "system_prompt", return_value="SYS"):
            bot._gen_drafts(["p1"])
            bot._gen_drafts(["p1", "p2", "p3"])
            bot.reviewed("Курстық жұмысқа көмек керек пе? WhatsApp арқылы жаз", "ctx")
        self.assertTrue(seen and all(seen), seen)

    def test_reviewed_keeps_original_when_editor_cuts_it(self):
        orig = ("Курстық жұмысты соңғы түнге қалдырма. Біз бүгін көмектесеміз, "
                "тақырыбыңды WhatsApp-қа жаз: studentswork.kz/order")
        with mock.patch.object(bot, "claude", return_value="Курстық жұмысты соңғы түнге қалдырма. Біз бүг"):
            self.assertEqual(bot.reviewed(orig, "ctx"), orig)
        # A real shortening that ends properly is accepted.
        short = "Курстық жұмысты соңғы түнге қалдырма, біз көмектесеміз 📌"
        with mock.patch.object(bot, "claude", return_value=short):
            self.assertEqual(bot.reviewed(orig, "ctx"), short)

    def test_review_shrank_helper(self):
        o = "x" * 100
        self.assertTrue(bot._review_shrank(o, "Біз бүг"))
        self.assertFalse(bot._review_shrank(o, "Біз көмектесеміз!"))
        self.assertFalse(bot._review_shrank(o, "y" * 80))


if __name__ == "__main__":
    unittest.main()
