"""Tests for the editorial_schedule day guard + morning priority (2026-11-20)."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import editorial_schedule as es

WED = datetime.date(2026, 11, 18)  # Wednesday, weekday == 2
THU = datetime.date(2026, 11, 19)  # Thursday, weekday == 3
SAT = datetime.date(2026, 11, 21)


def _hour(ts):
    return datetime.datetime.fromtimestamp(ts, es.ALMATY).hour


HOSTILE_PROFILE = {"post_windows": {
    "weekday": [("00:30", "02:00"), ("05:00", "07:00"), ("09:00", "10:00"),
                ("12:00", "13:00"), ("22:30", "23:59")],
    "weekend": [("01:00", "03:00"), ("10:00", "11:00"), ("23:30", "23:59")],
}}


class TestNightGuard(unittest.TestCase):
    def test_windows_for_clips_and_drops(self):
        wins = es.windows_for("studentswork.kz", WED, HOSTILE_PROFILE)
        self.assertEqual(wins, [(360, 420), (540, 600), (720, 780), (1350, 1380)])
        self.assertTrue(all(360 <= a and b <= 1380 for a, b in wins))

    def test_windows_for_all_night_falls_back_to_default(self):
        prof = {"post_windows": {"weekday": [("00:00", "02:00")], "weekend": [("01:00", "02:00")]}}
        wins = es.windows_for("studentswork.kz", WED, prof)
        self.assertTrue(len(wins) >= 1)
        self.assertTrue(all(360 <= a and b <= 1380 for a, b in wins))

    def test_plan_times_never_leaves_06_00_23_00(self):
        for acct in ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi"):
            for day in (WED, THU, SAT):
                for profile in (None, HOSTILE_PROFILE):
                    for t in es.plan_times(acct, day, profile):
                        self.assertIn(_hour(t), range(6, 24), (acct, day, t))

    def test_all_times_collision_free_and_in_day(self):
        import accounts
        out = es.all_times(WED, list(accounts.PROFILES), accounts.PROFILES)
        flat = [t for v in out.values() for t in v]
        self.assertEqual(len(flat), len(set(flat)))
        self.assertTrue(all(6 <= _hour(t) < 24 for t in flat))


class TestMorningPriority(unittest.TestCase):
    def test_window_priority(self):
        self.assertEqual(es._window_priority(WED, 540, 600), 2.5)   # 09:00-10:00 Wed
        self.assertEqual(es._window_priority(THU, 540, 600), 2.5)   # Thu
        self.assertEqual(es._window_priority(WED, 780, 840), 1.0)   # 13:00-14:00 Wed
        self.assertEqual(es._window_priority(SAT, 540, 600), 1.0)   # weekend: no boost

    def test_apply_priority_weights_keeps_smart_primary(self):
        smart = {h: 0.4 for h in range(24)}
        smart[19] = 1.0  # evening is the smart peak
        w = es._apply_priority_weights(smart, WED)
        self.assertEqual(w[19], 1.0)                 # smart peak untouched
        self.assertAlmostEqual(w[9], 0.4 * 1.5 * 1.25)
        self.assertLessEqual(max(w.values()), 1.0)
        self.assertEqual(es._apply_priority_weights({}, WED)[10], 0.5 * 1.5 * 1.25)

    def test_drop_keeps_morning_window(self):
        kept = es.plan_times("studentswork.kz", WED,
                             {"post_windows": {"weekday": [("09:00", "10:00"), ("12:00", "13:00"),
                                                          ("15:00", "16:00"), ("18:00", "19:00"),
                                                          ("21:00", "22:00"), ("22:30", "23:00")]}})
        self.assertEqual(len(kept), 5)
        self.assertTrue(any(_hour(t) == 9 for t in kept))

    def test_version_bumped(self):
        self.assertEqual(es.VERSION, 5)


if __name__ == "__main__":
    unittest.main()
