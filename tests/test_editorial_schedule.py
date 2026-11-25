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
        self.assertEqual(es.VERSION, 6)


class TestStudentsworkFirstWindow(unittest.TestCase):
    def test_first_weekday_window_starts_at_09_00(self):
        # B8: the first weekday window used to start at 09:50 and miss the
        # 09:00 peak (Buffer: best hour Thu 09:00).
        wins = es.windows_for("studentswork.kz", WED)
        self.assertEqual(wins[0], (9 * 60, 11 * 60 + 30))
        self.assertNotIn(("09:50", "11:30"), es.WINDOWS["studentswork.kz"]["weekday"])

    def test_weekend_first_window_unchanged(self):
        self.assertEqual(es.windows_for("studentswork.kz", SAT)[0], (10 * 60 + 45, 12 * 60 + 30))


def _ts(day, hour, minute=0):
    return int(datetime.datetime(day.year, day.month, day.day, hour, minute,
                                 tzinfo=es.ALMATY).timestamp())


class TestWednesdayPoll(unittest.TestCase):
    # Wednesday 2026-11-18, 5 slots spread over the day.
    WED_TIMES = [_ts(WED, h) for h in (9, 12, 15, 18, 21)]
    THU_TIMES = [_ts(THU, h) for h in (9, 12, 15, 18, 21)]

    def test_wednesday_gets_exactly_one_poll(self):
        _, roles, _ = es.assign_roles("studentswork.kz", WED, self.WED_TIMES)
        self.assertEqual(list(roles.values()).count("poll"), 1)

    def test_wednesday_poll_with_rubric_keeps_rubric(self):
        # Wednesday is also a rubric day: poll takes the last free trend slot
        # and the rubric falls back to the useful slot (existing fallback).
        _, roles, _ = es.assign_roles("studentswork.kz", WED, self.WED_TIMES, rubric=True)
        self.assertEqual(list(roles.values()).count("poll"), 1)
        self.assertEqual(list(roles.values()).count("rubric"), 1)

    def test_poll_slot_picks_max_weight_near_11_like_rubric(self):
        # 6 slots: after photo/service/promo/useful, two trend slots are
        # free (09:00 and 12:00). Same key as rubric — (weight, -|hour-11|):
        # 09:00 wins on the Wed morning weight boost (0.9375 vs 0.5).
        times6 = [_ts(WED, h) for h in (9, 11, 12, 15, 18, 21)]
        _, roles, _ = es.assign_roles("studentswork.kz", WED, times6)
        self.assertEqual(list(roles.values()).count("poll"), 1)
        poll_ts = next(int(t) for t, r in roles.items() if r == "poll")
        self.assertEqual(_hour(poll_ts), 9)
        self.assertGreaterEqual(list(roles.values()).count("trend"), 1)

    def test_other_weekdays_get_no_poll(self):
        _, roles, _ = es.assign_roles("studentswork.kz", THU, self.THU_TIMES, rubric=True)
        self.assertNotIn("poll", roles.values())

    def test_no_poll_when_no_free_trend_slot(self):
        # 3 slots only: photo + service + promo consume everything, no
        # free trend slot is left for the poll.
        _, roles, _ = es.assign_roles("studentswork.kz", WED, self.WED_TIMES[:3])
        self.assertNotIn("poll", roles.values())


if __name__ == "__main__":
    unittest.main()
