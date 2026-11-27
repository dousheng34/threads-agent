"""Audit #1: the editor's REJECT and ADMIN_MODE=approve must stop a carousel
BEFORE it is sent, not only be written to agent_pipeline_log afterwards.

No network: publish_carousel/publish are mocked and asserted NOT called."""
import datetime
import os
import sys
import tempfile
import unittest
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bot  # noqa: E402
from agents import admin_gatekeeper, editor_agent  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
LIMITS_OFF = {"MAX_POSTS_PER_DAY": "0", "MIN_POST_GAP_MIN": "0", "DRY_RUN": "0", "ADMIN_MODE": "auto"}


def setUpModule():
    if not os.path.isdir(os.path.dirname(bot.DB_FILE)):
        bot.DB_FILE = os.path.join(TMP, "agent_studentswork.kz.db")


def _got(text, verdict=None):
    g = {"spec": {"post_text": text, "slides": [{"title": "Тақырып"}], "topic": "т"},
         "ids": ["abc123"], "paths": []}
    if verdict is not None:
        g["editor_verdict"] = verdict
    return g


class TestEditorBlocksCarousel(unittest.TestCase):
    def setUp(self):
        self.today = datetime.datetime.now(ALMATY).date().isoformat()
        bot.kv_set("car_try_" + self.today, 0)
        bot.kv_set("car_done_" + self.today, "")
        admin_gatekeeper.ensure_audit_table(bot.db_exec)
        bot.db_exec("DELETE FROM agent_pipeline_log")

    _real_db_exec = staticmethod(bot.db_exec)

    def _db_exec_no_posts(self, sql, params=()):
        # Keep the audit log, but leave posts/topics untouched for other test files.
        if "INTO posts" in sql or "INTO topics" in sql or sql.startswith("UPDATE trends"):
            return None
        return self._real_db_exec(sql, params)

    def decisions(self):
        return [r[0] for r in bot.db_rows("SELECT admin_decision FROM agent_pipeline_log ORDER BY id")]

    def run_carousel(self, got, env=None):
        with mock.patch.dict(os.environ, dict(LIMITS_OFF, **(env or {}))), \
                mock.patch.object(bot, "make_carousel_biz", return_value=got), \
                mock.patch.object(bot, "public_base", return_value="https://x"), \
                mock.patch.object(bot, "publish_carousel", return_value="pid_car") as pc, \
                mock.patch.object(bot, "publish", return_value="pid_txt") as pt, \
                mock.patch.object(bot, "tg_alert") as tg, \
                mock.patch.object(bot, "save_state"), mock.patch.object(bot, "plan_mark_posted"), \
                mock.patch.object(bot, "db_exec", side_effect=self._db_exec_no_posts):
            res = bot.cmd_carousel(portfolio=False)
        return res, pc, pt, tg

    def test_reject_stops_publication(self):
        # A phone number in the caption -> editor REJECT -> nothing is sent.
        res, pc, pt, _ = self.run_carousel(_got("Тапсырыс үшін +7 747 934 4081 нөміріне жаз"))
        self.assertIsNone(res)
        pc.assert_not_called(); pt.assert_not_called()
        self.assertEqual(self.decisions(), ["REJECTED_BY_EDITOR"])
        self.assertFalse(bot.kv_get("car_done_" + self.today))

    def test_pipeline_reject_is_not_overridden_by_clean_text(self):
        bad = {"status": "REJECT", "score": 10, "issues": ["визуал файл табылмады"]}
        res, pc, pt, _ = self.run_carousel(_got("Диплом жұмысына дайын шаблонсыз көмек", verdict=bad))
        self.assertIsNone(res)
        pc.assert_not_called(); pt.assert_not_called()
        self.assertEqual(self.decisions(), ["REJECTED_BY_EDITOR"])

    def test_approve_mode_holds_instead_of_publishing(self):
        res, pc, pt, tg = self.run_carousel(_got("Диплом жұмысына дайын шаблонсыз көмек"), env={"ADMIN_MODE": "approve"})
        self.assertIsNone(res)
        pc.assert_not_called(); pt.assert_not_called()
        self.assertEqual(self.decisions(), ["HELD_FOR_APPROVAL"])
        self.assertEqual(int(bot.kv_get("car_try_" + self.today)), 2)
        tg.assert_called_once()

    def test_pass_still_publishes_in_auto_mode(self):
        res, pc, pt, _ = self.run_carousel(_got("Диплом жұмысына дайын шаблонсыз көмек"))
        self.assertEqual(res, "pid_car")
        pc.assert_called_once()
        self.assertEqual(self.decisions(), ["PUBLISHED_AUTO"])

    def test_text_fallback_is_reviewed_too(self):
        got = _got("Диплом жұмысына дайын шаблонсыз көмек")
        with mock.patch.dict(os.environ, LIMITS_OFF), \
                mock.patch.object(bot, "make_carousel_biz", return_value=got), \
                mock.patch.object(bot, "public_base", return_value="https://x"), \
                mock.patch.object(bot, "publish_carousel", side_effect=RuntimeError("carousel container 500")), \
                mock.patch.object(bot, "carousel_as_text", return_value="Жаз маған +7 747 934 4081 бүгін"), \
                mock.patch.object(bot, "publish", return_value="pid_txt") as pt:
            self.assertIsNone(bot.cmd_carousel(portfolio=False))
        pt.assert_not_called()
        self.assertEqual(self.decisions(), ["REJECTED_BY_EDITOR"])


class TestGatekeeperApproveMode(unittest.TestCase):
    def test_approve_mode_never_calls_publish_fn(self):
        calls = []
        verdict = editor_agent.review("studentswork.kz", {"text": "Диплом жұмысына дайын шаблонсыз көмек"})
        self.assertEqual(verdict["status"], "PASS")
        with mock.patch.dict(os.environ, {"ADMIN_MODE": "approve"}):
            d = admin_gatekeeper.review_and_publish(account="studentswork.kz", copy_pkg={"text": "x" * 20},
                                                    editor_verdict=verdict, publish_fn=lambda c, v: calls.append(1) or "pid")
        self.assertEqual(d["decision"], "HELD_FOR_APPROVAL")
        self.assertFalse(d["ok"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
