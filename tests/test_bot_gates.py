"""Tests for the bot.py poll cap, first-hour reply priority and scout targets.
Env is set BEFORE importing bot (same pattern as tests/test_agent.py)."""
import datetime
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["POLL_MAX_PER_DAY"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot


def setUpModule():
    # test_agent's tearDownModule deletes ITS temp DATA_DIR, leaving the shared
    # bot module's DB_FILE pointing at a deleted directory. Re-point it at
    # this module's temp dir — but only here (setUpModule runs after
    # test_agent's tests finished), never at import time: all test modules
    # are imported before any test runs, and an import-time repoint would
    # break test_agent's admin tests, which expect bot's DB in ITS temp dir.
    if not os.path.isdir(os.path.dirname(bot.DB_FILE)):
        bot.DB_FILE = os.path.join(TMP, "agent_studentswork.kz.db")


class TestPollCap(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM posts")

    def _add_post(self, kind, ts):
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)",
                    (f"t{ts}", ts, kind, "", "x"))

    def test_cap_counts_only_today(self):
        now = datetime.datetime.now(bot.ALMATY)
        start = bot._almaty_day_start(now.date())
        self._add_post("сауалнама", start - 3600)   # yesterday: must not count
        self.assertTrue(bot.poll_allowed())
        self._add_post("сауалнама", start + 3600)   # today
        self.assertEqual(bot.polls_posted_today(), 1)
        self.assertFalse(bot.poll_allowed())
        self._add_post("тренд-пост", start + 7200)  # other kinds do not count
        self.assertEqual(bot.polls_posted_today(), 1)


class TestFirstHourPriority(unittest.TestCase):
    def test_fresh_question_first(self):
        now = 1_800_000_000
        fresh_q = bot.first_hour_reply_priority(now - 600, "қанша тұрады?", now)
        fresh_plain = bot.first_hour_reply_priority(now - 600, "керемет!", now)
        old_q = bot.first_hour_reply_priority(now - 7200, "қанша тұрады?", now)
        self.assertLess(fresh_q, fresh_plain)
        self.assertLess(fresh_q, old_q)
        self.assertLess(fresh_plain, old_q)


class TestScoutTargets(unittest.TestCase):
    def test_loads_watchlist_and_brief_handles(self):
        scout_dir = os.path.join(TMP, "scout")
        os.makedirs(scout_dir, exist_ok=True)
        with open(os.path.join(scout_dir, "watchlist.md"), "w", encoding="utf-8") as f:
            f.write("# comment\n@Target_One\n@second_kz\n")
        old = bot.CODE_DIR
        old_max = bot.SCOUT_MAX_TARGETS
        bot.CODE_DIR = TMP
        bot.SCOUT_MAX_TARGETS = 100  # brief alone ships 30 handles; keep ours visible
        try:
            targets = bot.load_scout_targets()
        finally:
            bot.CODE_DIR = old
            bot.SCOUT_MAX_TARGETS = old_max
        self.assertIn("target_one", targets)
        self.assertIn("second_kz", targets)
        self.assertNotIn("studentswork.kz", targets)  # own handle excluded


if __name__ == "__main__":
    unittest.main()
