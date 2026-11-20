"""Editorial schedule: exactly 5 a day per business account, seeded per account+date, audience windows,
no catch-up bursts, no sixth post, no rigid grid, no collisions between the sibling accounts."""
import datetime
import os
import statistics
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="threads_sched_test_"))
os.environ.setdefault("THREADS_ACCOUNT", "studentswork.kz")
os.environ.setdefault("CLAUDE_API_KEY", "test-claude-key")
os.environ.setdefault("THREADS_ACCESS_TOKEN", "test-threads-token")
os.environ.setdefault("THREADS_USER_ID", "123456")

import accounts  # noqa: E402
import bot  # noqa: E402
import editorial_schedule as es  # noqa: E402

BIZ = ["esse.slaid.kz", "pedagog_mektebi", "studentswork.kz"]
CONF = BIZ + ["doushenggenshin"]
D0 = datetime.date(2026, 11, 23)
DAYS = [D0 + datetime.timedelta(days=i) for i in range(90)]
A = es.ALMATY


def setUpModule():
    # test_agent removes its temp DATA dir when it finishes; give this module its own database file
    d = tempfile.mkdtemp(prefix="threads_sched_db_")
    bot.DB_FILE = os.path.join(d, "agent.db")


def mins(t):
    d = datetime.datetime.fromtimestamp(t, A)
    return d.hour * 60 + d.minute


class TestTimes(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"SCHEDULE_SEED": "", "POSTS_PER_DAY": "5", "MIN_GAP_MIN": "75", "COLLIDE_MIN": "12"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_reproducible_per_account_and_date(self):
        a = es.plan_times("studentswork.kz", D0)
        self.assertEqual(a, es.plan_times("studentswork.kz", D0))           # restart / lost plan file: same day
        self.assertNotEqual(a, es.plan_times("studentswork.kz", D0 + datetime.timedelta(days=1)))
        self.assertNotEqual([mins(t) for t in a], [mins(t) for t in es.plan_times("esse.slaid.kz", D0)])
        with mock.patch.dict(os.environ, {"SCHEDULE_SEED": "other"}):
            self.assertNotEqual(a, es.plan_times("studentswork.kz", D0))   # owner can reshuffle with one variable
        self.assertEqual(es.all_times(D0, CONF, accounts.PROFILES), es.all_times(D0, list(reversed(CONF)), accounts.PROFILES))

    def test_exactly_five_inside_windows_and_spaced(self):
        for d in DAYS:
            allt = es.all_times(d, CONF, accounts.PROFILES)
            self.assertEqual(sorted(allt), BIZ)                              # personal account keeps its own plan
            for acct, ts in allt.items():
                self.assertEqual(len(ts), 5, (acct, d))
                self.assertEqual(len(set(ts)), 5)
                wins = es.windows_for(acct, d)
                for t, (a, b) in zip(ts, wins):
                    self.assertTrue(a <= mins(t) <= b, (acct, d, mins(t), a, b))
                    self.assertEqual(datetime.datetime.fromtimestamp(t, A).date(), d)
                gaps = [(y - x) / 60 for x, y in zip(ts, ts[1:])]
                self.assertGreaterEqual(min(gaps), 75, (acct, d, gaps))
                self.assertTrue(7 * 60 <= mins(ts[0]) and mins(ts[-1]) <= 23 * 60)

    def test_no_collision_between_accounts(self):
        for d in DAYS:
            allt = es.all_times(d, CONF, accounts.PROFILES)
            flat = sorted(t for ts in allt.values() for t in ts)
            self.assertGreaterEqual(min(y - x for x, y in zip(flat, flat[1:])), 12 * 60, d)

    def test_no_rigid_or_creeping_grid(self):
        for acct in BIZ:
            weekdays = [d for d in DAYS if d.weekday() < 5]
            rows = [[mins(t) for t in es.plan_times(acct, d)] for d in weekdays]
            for i in range(5):
                col = [r[i] for r in rows]
                self.assertGreaterEqual(max(col) - min(col), 60, (acct, i))           # real spread inside each window
                self.assertGreaterEqual(statistics.pstdev(col), 15, (acct, i))
                diffs = [abs(x - y) for x, y in zip(col, col[1:])]
                self.assertGreaterEqual(statistics.mean(diffs), 15, (acct, i))         # not the same minute every day
                drift = [y - x for x, y in zip(col, col[1:])]
                self.assertLess(abs(statistics.mean(drift)), 5, (acct, i))             # no slow creep one way
            self.assertGreaterEqual(len({m % 60 for r in rows for m in r}), 45)       # minutes not stuck on :00/:30
            self.assertEqual(len({tuple(r) for r in rows}), len(rows))

    def test_accounts_keep_different_days(self):
        st = es.windows_for("studentswork.kz", D0)
        pe = es.windows_for("pedagog_mektebi", D0)
        self.assertLess(pe[0][0], st[0][0])                 # teachers before lessons, students later
        sat = D0 + datetime.timedelta(days=(5 - D0.weekday()) % 7)
        self.assertGreater(es.windows_for("studentswork.kz", sat)[0][0], st[0][0])   # weekend starts later

    def test_profile_override_and_other_counts(self):
        prof = {"post_windows": {"weekday": [("10:00", "12:00"), ("14:00", "16:00"), ("18:00", "20:00")]}}
        self.assertEqual(len(es.plan_times("x", D0, prof, n=3)), 3)
        with mock.patch.dict(os.environ, {"POSTS_PER_DAY": "4"}):
            self.assertEqual(len(es.plan_times("studentswork.kz", D0)), 4)
        with mock.patch.dict(os.environ, {"POSTS_PER_DAY": "6"}):
            self.assertEqual(len(es.plan_times("studentswork.kz", D0)), 6)


class TestRoles(unittest.TestCase):
    def test_carousel_counts_inside_five_and_one_service(self):
        for d in DAYS[:40]:
            ts = es.plan_times("studentswork.kz", d)
            for car in (True, False):
                for rub in (True, False):
                    text, roles, car_t = es.assign_roles("studentswork.kz", d, ts, carousel=car, rubric=rub)
                    self.assertEqual(len(text) + (1 if car_t else 0), 5)
                    self.assertEqual(list(roles.values()).count("service"), 1)
                    self.assertEqual(list(roles.values()).count("rubric"), 1 if rub else 0)
                    self.assertNotEqual(text[0], next(int(k) for k, v in roles.items() if v == "service"))
                    if car:
                        self.assertTrue(car_t and car_t != ts[0] and 10 <= datetime.datetime.fromtimestamp(car_t, A).hour <= 21)
                    else:
                        self.assertIsNone(car_t)

    def test_reach_weights_choose_carousel_hour(self):
        ts = es.plan_times("studentswork.kz", D0)
        late = [t for t in ts[1:] if 10 <= datetime.datetime.fromtimestamp(t, A).hour <= 21][-1]
        w = {h: 0.35 for h in range(24)}
        w[datetime.datetime.fromtimestamp(late, A).hour] = 1.0
        self.assertEqual(es.assign_roles("studentswork.kz", D0, ts, carousel=True, weights=w)[2], late)


class TestNoCatchUp(unittest.TestCase):
    def plan(self):
        ts = es.plan_times("studentswork.kz", D0)
        text, roles, car = es.assign_roles("studentswork.kz", D0, ts, carousel=False)
        return {"slots": text, "roles": roles, "done": []}

    def test_on_time_fires_once(self):
        p = self.plan()
        t = p["slots"][0]
        self.assertEqual(es.due_slot(p, t + 30), t)
        self.assertIsNone(es.due_slot(p, t + 90))

    def test_long_downtime_never_bursts(self):
        p = self.plan()
        now = p["slots"][3] + 10 * 60        # worker was down from before the 1st slot until after the 4th
        self.assertEqual(es.due_slot(p, now), p["slots"][3])  # only the latest, on-time one
        self.assertEqual(set(p["skipped"]), set(p["slots"][:3]))
        self.assertIsNone(es.due_slot(p, now + 60))
        p2 = self.plan()
        self.assertIsNone(es.due_slot(p2, p2["slots"][3] + 40 * 60))   # 40 min late: skipped, not published late
        self.assertIn(p2["slots"][3], p2["skipped"])

    def test_recent_post_skips_slot(self):
        p = self.plan()
        t = p["slots"][1]
        self.assertIsNone(es.due_slot(p, t + 60, last_post_ts=t - 20 * 60))
        self.assertIn(t, p["skipped"])

    def test_simulated_day_with_restarts_and_owner_post(self):
        for d in DAYS[:30]:
            ts = es.plan_times("studentswork.kz", d)
            text, roles, car = es.assign_roles("studentswork.kz", d, ts, carousel=True)
            start = es._ts(d, 0)
            published, plan = [], None
            for m in range(0, 24 * 60):
                now = start + m * 60
                if plan is None or m in (11 * 60 + 7, 16 * 60 + 41):     # restart: plan file lost, rebuilt
                    plan = {"slots": list(text), "done": [t for t in text if t < now - es.max_late_min() * 60]}
                last = max(published) if published else None
                fire = es.due_slot(plan, now, last)
                if car and car <= now < car + 60 and (not last or now - last >= 3600):
                    fire = fire or car
                if fire and len(published) < 5:
                    published.append(now)
            self.assertLessEqual(len(published), 5)
            self.assertGreaterEqual(min(y - x for x, y in zip(published, published[1:])), 60 * 60)


class TestBotIntegration(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM kv WHERE k LIKE 'edplan_%' OR k LIKE 'car_slot_%'")
        bot.db_exec("DELETE FROM posts WHERE id LIKE 'sched_%'")

    def test_plan_is_five_and_survives_restart(self):
        now = datetime.datetime(2026, 11, 24, 7, 0, tzinfo=A)
        with mock.patch("bot.carousel_enabled", return_value=True), mock.patch("bot.carousels_this_week", return_value=0):
            p1 = bot.biz_day_plan(now)
            self.assertEqual(len(p1["slots"]) + (1 if p1["carousel"] else 0), 5)
            self.assertTrue(p1["carousel"])
            self.assertEqual(bot.carousel_slot(now), p1["carousel"])
            bot.db_exec("DELETE FROM kv WHERE k LIKE 'edplan_%' OR k LIKE 'car_slot_%'")   # lost state
            later = now.replace(hour=16, minute=0)
            p2 = bot.biz_day_plan(later)
        self.assertEqual((p1["slots"], p1["carousel"]), (p2["slots"], p2["carousel"]))
        self.assertTrue(all(t < later.timestamp() for t in p2["done"]))
        self.assertTrue(all(t in p2["done"] for t in p2["slots"] if t < later.timestamp() - 25 * 60))

    def test_daily_cap_blocks_sixth_post_and_carousel(self):
        now = datetime.datetime.now(A)
        start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        base = bot.posts_today(now)
        for i in range(max(0, 5 - base)):
            bot.db_exec("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", (f"sched_{i}", start + 60 + i, "тренд-пост", "x"))
        self.assertTrue(bot.daily_cap_reached(now))
        bot.kv_set("car_slot_" + now.date().isoformat(), int(now.timestamp()) - 60)
        with mock.patch("bot.carousel_enabled", return_value=True), mock.patch("bot.carousels_this_week", return_value=0):
            self.assertFalse(bot.carousel_due(now))

    def test_missed_carousel_is_not_caught_up(self):
        now = datetime.datetime.now(A)
        bot.db_exec("UPDATE posts SET deleted=1 WHERE id LIKE 'sched_%'")
        with mock.patch("bot.carousel_enabled", return_value=True), mock.patch("bot.carousels_this_week", return_value=0), \
                mock.patch("bot.daily_cap_reached", return_value=False), mock.patch("bot.last_own_post_ts", return_value=None), \
                mock.patch("bot.kv_get", side_effect=lambda k, d=None: (int(now.timestamp()) - 40 * 60) if k.startswith("car_slot_") else d):
            self.assertFalse(bot.carousel_due(now))
        with mock.patch("bot.carousel_enabled", return_value=True), mock.patch("bot.carousels_this_week", return_value=0), \
                mock.patch("bot.daily_cap_reached", return_value=False), mock.patch("bot.last_own_post_ts", return_value=None), \
                mock.patch("bot.kv_get", side_effect=lambda k, d=None: (int(now.timestamp()) - 5 * 60) if k.startswith("car_slot_") else d):
            self.assertTrue(bot.carousel_due(now))


if __name__ == "__main__":
    unittest.main()
