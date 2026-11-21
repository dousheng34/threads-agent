"""Server-side audit fixes (2026-11-21): B1 silent slot loss, M6 silent
worker restarts, K5 oldest pending approvals in the team report.

Env is set BEFORE importing bot/server (same pattern as
tests/test_audit_fixes.py)."""
import datetime
import os
import sqlite3
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot  # noqa: E402
import coordinator  # noqa: E402
import editorial_schedule as es  # noqa: E402
import server  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
ACCT = "studentswork.kz"


def _almaty_dt(day, hour, minute=0):
    return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=ALMATY)


def _ts(day, hour, minute=0):
    return int(_almaty_dt(day, hour, minute).timestamp())


class TestRecordFailedSlot(unittest.TestCase):
    def test_reason_and_kind_passed_directly(self):
        plan = {"slots": [1000], "done": [1000]}
        server._record_failed_slot(plan, 1000, "trend", reason="late", kind="slot_skip")
        self.assertEqual(len(plan["failed"]), 1)
        rec = plan["failed"][0]
        self.assertEqual(rec["slot"], 1000)
        self.assertEqual(rec["role"], "trend")
        self.assertEqual(rec["reason"], "late")
        self.assertEqual(rec["kind"], "slot_skip")
        self.assertIn("ts", rec)

    def test_error_object_still_works(self):
        # Backwards compatibility: the EmptyPostError call site is unchanged.
        plan = {}
        err = bot.EmptyPostError(role="trend", kind="useful", reason="no draft in 3 tries")
        server._record_failed_slot(plan, 2000, "trend", err)
        rec = plan["failed"][0]
        self.assertEqual(rec["reason"], "no draft in 3 tries")
        self.assertEqual(rec["kind"], "useful")

    def test_explicit_reason_wins_over_error(self):
        plan = {}
        err = bot.EmptyPostError(role="trend", kind="useful", reason="from error")
        server._record_failed_slot(plan, 3000, "trend", err, reason="night_skip", kind="slot_skip")
        self.assertEqual(plan["failed"][0]["reason"], "night_skip")
        self.assertEqual(plan["failed"][0]["kind"], "slot_skip")

    def test_failed_list_capped_at_20(self):
        plan = {}
        for i in range(25):
            server._record_failed_slot(plan, i, "trend", reason="late", kind="slot_skip")
        self.assertEqual(len(plan["failed"]), 20)
        self.assertEqual(plan["failed"][0]["slot"], 5)
        self.assertEqual(plan["failed"][-1]["slot"], 24)


class TestDueSlotSkipReasons(unittest.TestCase):
    def _plan(self, slots):
        return {"slots": list(slots), "done": [], "skipped": []}

    def test_late_slots_get_late_reason(self):
        day = datetime.date(2026, 11, 20)
        t1, t2 = _ts(day, 10, 0), _ts(day, 12, 0)
        plan = self._plan([t1, t2])
        # 13:00: both due, both >25 min late -> nothing fires.
        self.assertIsNone(es.due_slot(plan, _ts(day, 13, 0), max_late=25))
        self.assertEqual(plan["skipped"], [t1, t2])
        self.assertEqual(plan["skip_reasons"],
                         [{"slot": t1, "reason": "late"}, {"slot": t2, "reason": "late"}])

    def test_superseded_slot_is_late_but_newest_fires(self):
        day = datetime.date(2026, 11, 20)
        t1, t2 = _ts(day, 10, 0), _ts(day, 10, 20)
        plan = self._plan([t1, t2])
        # 10:25: both due and within the late window; the newest fires,
        # the older one is skipped as "late" (it never fired).
        self.assertEqual(es.due_slot(plan, _ts(day, 10, 25), max_late=25), t2)
        self.assertEqual(plan["skipped"], [t1])
        self.assertEqual(plan["skip_reasons"], [{"slot": t1, "reason": "late"}])

    def test_spacing_skip_gets_spacing_reason(self):
        day = datetime.date(2026, 11, 20)
        t1 = _ts(day, 10, 0)
        plan = self._plan([t1])
        # Last post 10 minutes ago, spacing is 60 min -> slot skipped.
        self.assertIsNone(es.due_slot(plan, _ts(day, 10, 5), last_post_ts=_ts(day, 9, 55),
                                      max_late=25, spacing_min=60))
        self.assertEqual(plan["skipped"], [t1])
        self.assertEqual(plan["skip_reasons"], [{"slot": t1, "reason": "spacing"}])

    def test_clean_fire_writes_no_skip_reasons(self):
        day = datetime.date(2026, 11, 20)
        t1 = _ts(day, 10, 0)
        plan = self._plan([t1])
        self.assertEqual(es.due_slot(plan, _ts(day, 10, 5), max_late=25), t1)
        self.assertEqual(plan.get("skip_reasons"), [])
        self.assertEqual(plan["skipped"], [])


class TestRecordWorkerExit(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(dir=TMP)
        self.exits = {}
        self.now = 1_800_000_000

    def _events(self, acct=ACCT):
        con = sqlite3.connect(os.path.join(self.data, f"agent_{acct}.db"))
        try:
            return con.execute("SELECT level, kind, msg FROM events ORDER BY ts, rowid").fetchall()
        finally:
            con.close()

    def test_writes_warn_event_and_counts_restarts(self):
        self.assertEqual(server.record_worker_exit(self.data, ACCT, 1, now=self.now, exits=self.exits), 1)
        self.assertEqual(server.record_worker_exit(self.data, ACCT, 1, now=self.now + 600, exits=self.exits), 2)
        rows = self._events()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "warn")
        self.assertEqual(rows[0][1], "worker_exit")
        self.assertIn("code=1", rows[0][2])
        self.assertIn("restarts last hour: 1", rows[0][2])
        self.assertIn("restarts last hour: 2", rows[1][2])

    def test_third_restart_in_an_hour_logs_loop_error(self):
        for i in range(3):
            n = server.record_worker_exit(self.data, ACCT, 1, now=self.now + i * 600, exits=self.exits)
        self.assertEqual(n, 3)
        rows = self._events()
        kinds = [(r[0], r[1]) for r in rows]
        self.assertEqual(kinds.count(("warn", "worker_exit")), 3)
        self.assertIn(("error", "worker_restart_loop"), kinds)
        loop = [r for r in rows if r[1] == "worker_restart_loop"][0]
        self.assertIn("3 restarts", loop[2])

    def test_restarts_older_than_an_hour_are_not_counted(self):
        self.assertEqual(server.record_worker_exit(self.data, ACCT, 1, now=self.now, exits=self.exits), 1)
        self.assertEqual(server.record_worker_exit(self.data, ACCT, 1, now=self.now + 3601, exits=self.exits), 1)
        self.assertEqual(len(self._events()), 2)

    def test_custom_loop_threshold(self):
        n = server.record_worker_exit(self.data, ACCT, 0, now=self.now, exits=self.exits, loop_threshold=1)
        self.assertEqual(n, 1)
        self.assertIn(("error", "worker_restart_loop"),
                      [(r[0], r[1]) for r in self._events()])

    def test_never_raises_on_unwritable_data_dir(self):
        blocker = os.path.join(TMP, "not-a-dir")
        with open(blocker, "w") as f:
            f.write("x")
        # data_dir is a file: makedirs/connect must fail inside, not here.
        self.assertEqual(server.record_worker_exit(blocker, ACCT, 1, now=self.now, exits={}), 0)

    def test_datetime_now_accepted(self):
        now = datetime.datetime.fromtimestamp(self.now, tz=datetime.timezone.utc)
        self.assertEqual(server.record_worker_exit(self.data, ACCT, 1, now=now, exits=self.exits), 1)


def _make_approvals_db(data_dir, acct, rows):
    path = os.path.join(data_dir, f"agent_{acct}.db")
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "ts INTEGER, comment_id TEXT, post_id TEXT, username TEXT, comment TEXT, "
                    "answer TEXT, reason TEXT, status TEXT DEFAULT 'pending')")
        con.execute("CREATE TABLE IF NOT EXISTS events(ts INTEGER, level TEXT, kind TEXT, msg TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, text TEXT)")
        for ts, username, comment, status in rows:
            con.execute("INSERT INTO approvals(ts, username, comment, status) VALUES(?,?,?,?)",
                        (ts, username, comment, status))
        con.commit()
    finally:
        con.close()


class TestCoordinatorOldestApprovals(unittest.TestCase):
    def test_collect_account_reads_oldest_pending(self):
        data = tempfile.mkdtemp(dir=TMP)
        now = datetime.datetime(2026, 11, 21, 23, 55, tzinfo=ALMATY)
        now_ts = int(now.timestamp())
        _make_approvals_db(data, ACCT, [
            (now_ts - 2 * 3600, "user_new", "жаңа сұрақ", "pending"),
            (now_ts - 9 * 3600, "user_old", "ескі сұрақ жауабын күтемін", "pending"),
            (now_ts - 5 * 3600, "user_mid", "орташа сұрақ", "pending"),
            (now_ts - 30 * 3600, "user_older", "өте ескі сұрақ", "pending"),
            (now_ts - 1 * 3600, "user_done", "шешілген сұрақ", "approved"),
        ])
        st = coordinator.collect_account(data, ACCT, now=now)
        oldest = st["oldest_approvals"]
        self.assertEqual(len(oldest), 3)  # LIMIT 3
        self.assertEqual([a["username"] for a in oldest],
                         ["user_older", "user_old", "user_mid"])  # oldest first
        self.assertEqual(oldest[0]["age_hours"], 30)
        self.assertEqual(oldest[1]["age_hours"], 9)
        self.assertEqual(oldest[2]["age_hours"], 5)
        self.assertEqual(oldest[0]["comment"], "өте ескі сұрақ")

    def test_collect_account_without_db_is_empty(self):
        data = tempfile.mkdtemp(dir=TMP)
        st = coordinator.collect_account(data, ACCT,
                                         now=datetime.datetime(2026, 11, 21, 23, 55, tzinfo=ALMATY))
        self.assertEqual(st["oldest_approvals"], [])

    def test_build_team_report_lists_oldest_approvals(self):
        statuses = [{
            "account": ACCT, "date": "2026-11-21",
            "health": {"status": "ok", "last_post": {}, "posts_today": 5,
                       "pending_approvals": 2, "errors_24h_total": 0,
                       "plan": {"slots": 5, "done": 5, "skipped": 0, "failed": 0},
                       "token": {"days_left": 40}, "issues": []},
            "digest": {"posts_today": 5},
            "oldest_approvals": [
                {"id": 1, "ts": 0, "username": "user_old",
                 "comment": "ескі сұрақ жауабын күтемін", "age_hours": 9},
                {"id": 2, "ts": 0, "username": "user_mid",
                 "comment": "орташа сұрақ", "age_hours": 5},
            ],
        }]
        md = coordinator.build_team_report("2026-11-21", statuses, [], None)
        self.assertIn("- Бекітуде ең ескісі: @user_old, 9 сағаттан бері («ескі сұрақ жауабын күтемін»).", md)
        self.assertIn("- Бекітуде ең ескісі: @user_mid, 5 сағаттан бері («орташа сұрақ»).", md)
        self.assertIn("- Бекітуде: 2 черновик.", md)

    def test_build_team_report_without_oldest_approvals_unchanged(self):
        statuses = [{
            "account": ACCT, "date": "2026-11-21",
            "health": {"status": "ok", "last_post": {}, "posts_today": 5,
                       "pending_approvals": 0, "errors_24h_total": 0,
                       "plan": {"slots": 5, "done": 5, "skipped": 0, "failed": 0},
                       "token": {}, "issues": []},
            "digest": {"posts_today": 5},
        }]
        md = coordinator.build_team_report("2026-11-21", statuses, [], None)
        self.assertNotIn("ең ескісі", md)
        self.assertIn("@studentswork.kz", md)


if __name__ == "__main__":
    unittest.main()
