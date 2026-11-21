#!/usr/bin/env python3
"""Self-test for admin.health_status / /healthz / extras()["alerts"]
(stdlib unittest, no network, no tokens).

Run:  python3 -m unittest discover -s tests
"""
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# NOTE: admin is imported lazily in setUp, NOT at module level. admin.DATA
# is fixed at import time from os.environ["DATA_DIR"]; test_agent sets
# that env var at ITS import, and several test modules overwrite it.
# Importing admin here (alphabetically first module) would freeze
# admin.DATA to the "/data" default and break test_agent's admin tests
# in a full-suite run. Under `discover` all modules load first, so by
# setUp time admin is already the cached module with test_agent's DATA.
admin = None

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def almaty_ts(hour, minute=0, day_offset=0):
    d = datetime.datetime.now(ALMATY).date() + datetime.timedelta(days=day_offset)
    return int(datetime.datetime(d.year, d.month, d.day, hour, minute, tzinfo=ALMATY).timestamp())


class TestAdminHealth(unittest.TestCase):
    def setUp(self):
        global admin
        if admin is None:
            import admin as _admin
            admin = _admin
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        self.old_data = admin.DATA
        admin.DATA = self.data
        self.now = almaty_ts(15, 0)  # 15:00 Almaty, inside 06:00-23:00
        self.db_path = os.path.join(self.data, "agent_studentswork.kz.db")
        c = sqlite3.connect(self.db_path)
        c.executescript("""
        CREATE TABLE events(ts INTEGER, level TEXT, kind TEXT, msg TEXT);
        CREATE TABLE approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER,
            username TEXT, status TEXT DEFAULT 'pending');
        """)
        c.commit()
        c.close()
        os.utime(self.db_path, (self.now, self.now))

    def tearDown(self):
        admin.DATA = self.old_data
        self.tmp.cleanup()

    def test_health_status_ok(self):
        st = admin.health_status(
            check_fn=lambda a: {"status": "ok", "issues": []}, now=self.now)
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["accounts"], ["studentswork.kz"])
        self.assertEqual(st["status"]["studentswork.kz"]["status"], "ok")
        self.assertTrue(st["status"]["studentswork.kz"]["worker_alive"])
        self.assertIn("build", st)

    def test_health_status_all_crit(self):
        st = admin.health_status(
            check_fn=lambda a: {"status": "crit",
                                "issues": [{"code": "no_post_3h"}]},
            now=self.now)
        self.assertFalse(st["ok"], st)
        self.assertEqual(st["status"]["studentswork.kz"]["status"], "crit")
        self.assertEqual(st["status"]["studentswork.kz"]["issues"], ["no_post_3h"])

    def test_health_status_warn_keeps_ok(self):
        st = admin.health_status(
            check_fn=lambda a: {"status": "warn",
                                "issues": [{"code": "token_expiring"}]},
            now=self.now)
        self.assertTrue(st["ok"], st)

    def test_health_status_worker_stale(self):
        old = self.now - 3 * 3600
        os.utime(self.db_path, (old, old))
        st = admin.health_status(
            check_fn=lambda a: {"status": "ok", "issues": []}, now=self.now)
        self.assertFalse(st["ok"], st)
        self.assertFalse(st["status"]["studentswork.kz"]["worker_alive"])

    def test_healthz_503_when_not_ok(self):
        orig = admin.health_status
        admin.health_status = lambda check_fn=None, now=None: {
            "ok": False, "accounts": ["studentswork.kz"],
            "status": {"studentswork.kz": {"status": "crit",
                                            "worker_alive": False,
                                            "issues": ["no_post_3h"]}},
            "ts": int(time.time()), "build": {"sha": "", "when": "", "ui": "x"}}
        srv = ThreadingHTTPServer(("127.0.0.1", 0), admin.H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{srv.server_address[1]}/healthz", timeout=5)
            self.assertEqual(ctx.exception.code, 503)
            data = json.loads(ctx.exception.read().decode())
            self.assertFalse(data["ok"])
        finally:
            admin.health_status = orig
            srv.shutdown()
            srv.server_close()

    def test_extras_alerts(self):
        now = int(time.time())
        c = sqlite3.connect(self.db_path)
        c.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                  (now - 3600, "error", "publish", "Threads 500 on publish"))
        c.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                  (now - 7200, "warn", "poll", "poll slow"))
        c.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                  (now - 3 * 86400, "error", "publish", "old, must not show"))
        c.execute("INSERT INTO approvals(ts, username, status) VALUES(?, 'aidos', 'pending')",
                  (now - 30 * 3600,))
        c.execute("INSERT INTO approvals(ts, username, status) VALUES(?, 'dan', 'pending')",
                  (now - 3600,))
        c.commit()
        c.close()
        today = datetime.datetime.now(ALMATY).date().isoformat()
        os.makedirs(os.path.join(self.data, "scout"), exist_ok=True)
        with open(os.path.join(self.data, "scout", "team-report-" + today + ".md"),
                  "w", encoding="utf-8") as f:
            f.write("# Team report\n" + "x" * 2000)
        x = admin.extras("studentswork.kz")
        self.assertIn("alerts", x)
        self.assertEqual(len(x["alerts"]["crit"]), 1)
        self.assertEqual(x["alerts"]["crit"][0]["kind"], "publish")
        self.assertEqual(len(x["alerts"]["warn"]), 1)
        self.assertEqual(x["alerts"]["warn"][0]["kind"], "poll")
        self.assertEqual(len(x["alerts"]["stale_approvals"]), 1)
        self.assertEqual(x["alerts"]["stale_approvals"][0]["username"], "aidos")
        self.assertEqual(x["alerts"]["stale_approvals"][0]["age_hours"], 30.0)
        self.assertEqual(x["alerts"]["team_report"]["date"], today)
        self.assertEqual(len(x["alerts"]["team_report"]["text"]), 1500)


if __name__ == "__main__":
    unittest.main(verbosity=2)
