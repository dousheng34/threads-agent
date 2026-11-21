#!/usr/bin/env python3
"""Self-test for healthcheck.py (stdlib unittest, no network, no tokens).

Builds fixture DATA_DIRs with real agent_{acct}.db files (same tables
bot.py creates: posts, replies, events, approvals, kv, alerts) and
plan_{acct}.json files, then checks the statuses healthcheck.py reports.

Run:  python3 test_healthcheck.py
"""
import datetime
import glob
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import healthcheck as hc

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def almaty_ts(hour, minute=0, day_offset=0):
    d = datetime.datetime.now(ALMATY).date() + datetime.timedelta(days=day_offset)
    return int(datetime.datetime(d.year, d.month, d.day, hour, minute, tzinfo=ALMATY).timestamp())


def make_db(path, posts=(), replies=(), events=(), approvals=0, kv=None):
    if os.path.exists(path):
        os.remove(path)
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT,
        views INTEGER DEFAULT 0, likes INTEGER DEFAULT 0, replies INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0, quotes INTEGER DEFAULT 0, shares INTEGER DEFAULT 0,
        stats_ts INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0);
    CREATE TABLE replies(id TEXT PRIMARY KEY, ts INTEGER, post_id TEXT, username TEXT,
        comment TEXT, answer TEXT, reply_id TEXT);
    CREATE TABLE events(ts INTEGER, level TEXT, kind TEXT, msg TEXT);
    CREATE TABLE approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, comment_id TEXT,
        post_id TEXT, username TEXT, comment TEXT, answer TEXT, reason TEXT, status TEXT DEFAULT 'pending');
    CREATE TABLE alerts(key TEXT PRIMARY KEY, ts INTEGER);
    CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
    """)
    for p in posts:
        c.execute("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", p)
    for r in replies:
        c.execute("INSERT INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)", r)
    for e in events:
        c.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)", e)
    for _ in range(approvals):
        c.execute("INSERT INTO approvals(ts, status) VALUES(?, 'pending')", (int(time.time()),))
    for k, v in (kv or {}).items():
        c.execute("INSERT INTO kv(k, v) VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))
    c.commit()
    c.close()


def make_plan(path, slots, done=(), skipped=(), date=None):
    date = date or datetime.datetime.now(ALMATY).date().isoformat()
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"date": date, "slots": sorted(slots), "done": list(done),
                   "skipped": list(skipped),
                   "roles": {str(t): "trend" for t in slots}, "ver": 5}, f)


class TestHealthcheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        self.now = almaty_ts(15, 0)  # 15:00 Almaty, inside work window
        # silence rule needs "now" inside the window: freeze time via now=
        os.environ["THREADS_ACCOUNTS"] = "studentswork.kz"
        # Fresh brief in DATA_DIR/scout so the brief_stale rule (which
        # prefers the live DATA_DIR copy) never fires from the ageing
        # repo scout/ brief in unrelated tests.
        self.write_brief("scout-full-brief-" + datetime.datetime.now(ALMATY).date().isoformat() + ".md")

    def write_brief(self, name):
        d = os.path.join(self.data, "scout")
        os.makedirs(d, exist_ok=True)
        for f in glob.glob(os.path.join(d, "scout-full-brief-*.md")):
            os.remove(f)
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write("# scout brief\n")

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("THREADS_ACCOUNTS", None)

    def acct(self, name="studentswork.kz", **kw):
        kw.setdefault("record", False)
        kw.setdefault("alert", False)
        return hc.check_account(self.data, name, now=self.now, **kw)

    def test_ok_day(self):
        """Recent post + all slots done so far + no errors -> ok."""
        slots = [almaty_ts(9, 50), almaty_ts(12, 45), almaty_ts(15, 50), almaty_ts(19, 0), almaty_ts(21, 30)]
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("18062106701558872", almaty_ts(12, 45), "trend", "диплом туралы пост")],
                replies=[("r1", almaty_ts(13, 5), "18062106701558872", "aidos", "сұрақ", "жауап", "rr1")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  slots, done=[slots[0], slots[1]])
        r = self.acct()
        self.assertEqual(r["status"], "ok", r["issues"])
        self.assertEqual(r["last_post"]["id"], "18062106701558872")
        self.assertEqual(r["posts_today"], 1)
        self.assertEqual(r["last_reply"]["username"], "aidos")
        self.assertEqual(r["plan"]["done"], 2)

    def test_silence_crit_and_record(self):
        """Last post 4h ago + a slot skipped in the last 3h -> crit + events row."""
        slots = [almaty_ts(9, 50), almaty_ts(12, 45), almaty_ts(15, 50)]
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(11, 0), "trend", "ескі пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  slots, done=[slots[0]], skipped=[slots[1]])
        r = self.acct(record=True)
        self.assertEqual(r["status"], "crit", r["issues"])
        self.assertTrue(any(i["code"] == "no_post_3h" for i in r["issues"]))
        c = sqlite3.connect(os.path.join(self.data, "agent_studentswork.kz.db"))
        rows = c.execute("SELECT level, kind, msg FROM events WHERE kind='health'").fetchall()
        c.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "warn")
        # second run inside 3h: dedup, no second row
        self.acct(record=True)
        c = sqlite3.connect(os.path.join(self.data, "agent_studentswork.kz.db"))
        n = c.execute("SELECT COUNT(*) FROM events WHERE kind='health'").fetchone()[0]
        c.close()
        self.assertEqual(n, 1)

    def test_gap_alone_is_not_silence(self):
        """4h gap but no missed slot (e.g. long lunch gap) -> no no_post_3h."""
        slots = [almaty_ts(9, 50), almaty_ts(16, 0)]
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(10, 0), "trend", "таңғы пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  slots, done=[slots[0]])
        r = self.acct()
        self.assertFalse(any(i["code"] == "no_post_3h" for i in r["issues"]), r["issues"])

    def test_outside_work_window_no_silence(self):
        """Same missed slot at 02:00 at night -> no alert."""
        self.now = almaty_ts(2, 0)
        slots = [almaty_ts(9, 50), almaty_ts(12, 45)]
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(21, 0, day_offset=-1), "trend", "кешегі пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  slots, done=[], skipped=[],
                  date=(datetime.datetime.now(ALMATY).date() - datetime.timedelta(days=1)).isoformat())
        r = self.acct()
        self.assertFalse(any(i["code"] == "no_post_3h" for i in r["issues"]), r["issues"])

    def test_errors_24h_and_token(self):
        """3 auth errors + expiring token -> crit (auth is a crit kind)."""
        now = int(time.time())
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", now - 3600, "trend", "жаңа пост")],
                events=[(now - 3600, "error", "auth", "Threads 401 on me: invalid token"),
                        (now - 7200, "error", "auth", "Threads 401 on me"),
                        (now - 8000, "warn", "token", "токенді жаңарту болмады")],
                kv={"token_caps": {"ok": False, "ts": now, "code": 401, "error": "invalid token"}})
        meta = {"fp": "abc", "obtained": self.now - 50 * 86400, "long": True,
                "expires": self.now + 3 * 86400, "checked": self.now}
        with open(os.path.join(self.data, "token_meta_studentswork.kz.json"), "w") as f:
            json.dump(meta, f)
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  [almaty_ts(19, 0)], done=[])
        r = self.acct()
        self.assertEqual(r["errors_24h"], {"auth": 2})
        self.assertEqual(r["token"]["days_left"], 3.0)
        self.assertEqual(r["status"], "crit", r["issues"])
        self.assertTrue(any(i["code"] == "token_expiring" for i in r["issues"]))

    def test_silence_skipped_slot_also_marked_done(self):
        """B1: a skipped slot counts as missed even when due_slot() also
        left it in plan["done"] (old code saw `t in done` and never fired)."""
        slots = [almaty_ts(9, 50), almaty_ts(12, 45), almaty_ts(15, 50)]
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(11, 0), "trend", "ескі пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  slots, done=[slots[0], slots[1]], skipped=[slots[1]])
        r = self.acct()
        self.assertEqual(r["status"], "crit", r["issues"])
        self.assertTrue(any(i["code"] == "no_post_3h" for i in r["issues"]))
        self.assertTrue(any("12:45" in s for s in r["silence"]["missed_slots_last_3h"]))

    def test_approval_stale(self):
        """K5: pending approval older than 24h -> warn approval_stale +
        oldest_pending_approval; a fresh pending approval stays quiet."""
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(14, 0), "trend", "жаңа пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  [almaty_ts(19, 0)], done=[])
        db_path = os.path.join(self.data, "agent_studentswork.kz.db")
        c = sqlite3.connect(db_path)
        c.execute("INSERT INTO approvals(ts, username, status) VALUES(?, 'aidos', 'pending')",
                  (self.now - 25 * 3600,))
        c.commit()
        c.close()
        r = self.acct()
        self.assertTrue(any(i["code"] == "approval_stale" for i in r["issues"]), r["issues"])
        self.assertEqual(r["oldest_pending_approval"]["age_hours"], 25.0)
        self.assertEqual(r["status"], "warn", r["issues"])
        c = sqlite3.connect(db_path)
        c.execute("DELETE FROM approvals")
        c.execute("INSERT INTO approvals(ts, username, status) VALUES(?, 'aidos', 'pending')",
                  (self.now - 3600,))
        c.commit()
        c.close()
        r2 = self.acct()
        self.assertFalse(any(i["code"] == "approval_stale" for i in r2["issues"]), r2["issues"])
        self.assertEqual(r2["oldest_pending_approval"]["age_hours"], 1.0)

    def test_brief_stale(self):
        """B4: scout brief older than 6 days -> warn brief_stale +
        brief{name, age_days}."""
        old = (datetime.datetime.now(ALMATY).date() - datetime.timedelta(days=7)).isoformat()
        self.write_brief("scout-full-brief-" + old + ".md")
        make_db(os.path.join(self.data, "agent_studentswork.kz.db"),
                posts=[("p1", almaty_ts(14, 0), "trend", "жаңа пост")])
        make_plan(os.path.join(self.data, "plan_studentswork.kz.json"),
                  [almaty_ts(19, 0)], done=[])
        r = self.acct()
        self.assertTrue(any(i["code"] == "brief_stale" for i in r["issues"]), r["issues"])
        self.assertEqual(r["brief"]["name"], "scout-full-brief-" + old + ".md")
        self.assertGreaterEqual(r["brief"]["age_days"], 7.0)

    def test_no_db_is_crit(self):
        r = self.acct()
        self.assertEqual(r["status"], "crit")
        self.assertTrue(any(i["code"] == "no_db" for i in r["issues"]))

    def test_health_tick_never_raises(self):
        line = hc.health_tick(data_dir="/nonexistent", acct="studentswork.kz")
        self.assertIsInstance(line, str)


if __name__ == "__main__":
    unittest.main(verbosity=2)
