"""PR agents/week1: one publish() gateway, DRY_RUN, hard limits, ops API.

No network: requests.post/delete are mocked and asserted NOT called where
nothing may leave the box. Env is set BEFORE importing bot (same pattern as
tests/test_bot_gates.py)."""
import ast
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
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bot  # noqa: E402
import ops_api  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
LIMITS_ON = {"MAX_POSTS_PER_DAY": "5", "MIN_POST_GAP_MIN": "60", "MAX_REPLIES_PER_HOUR": "0", "DRY_RUN": "0"}


def setUpModule():
    if not os.path.isdir(os.path.dirname(bot.DB_FILE)):
        bot.DB_FILE = os.path.join(TMP, "agent_studentswork.kz.db")


def _resp(payload, ok=True, code=200):
    r = mock.Mock(); r.ok = ok; r.status_code = code; r.text = json.dumps(payload)
    r.json.return_value = payload; r.raise_for_status = mock.Mock()
    return r


class _Base(unittest.TestCase):
    def setUp(self):
        bot.db_exec("DELETE FROM kv WHERE k=?", (bot.PUBLISH_LEDGER_KEY,))
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [], "replies": []})
        bot.db_exec("DELETE FROM events WHERE kind IN ('dry_run','limit')")
        self.p = [mock.patch.object(bot, "token", return_value="tok"),
                  mock.patch.object(bot, "gate_or_raise", side_effect=lambda t, *a, **k: t),
                  mock.patch.object(bot.time, "sleep")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def events(self, kind):
        return [r[0] for r in bot.db_rows("SELECT msg FROM events WHERE kind=? ORDER BY ts", (kind,))]


class TestSingleGateway(unittest.TestCase):
    """Every Threads write in bot.py/server.py goes through publish()."""

    def _calls(self, path):
        src = open(os.path.join(ROOT, path), encoding="utf-8").read()
        tree = ast.parse(src)
        found = []
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    found.append((fn.name, node.func.attr, getattr(node.func.value, "id", ""),
                                  ast.get_source_segment(src, node) or ""))
        return found

    def test_raw_threads_writes_only_in_private_helpers(self):
        for fn, attr, base, seg in self._calls("bot.py"):
            if base == "requests" and attr in ("post", "delete", "put", "patch"):
                if "GRAPH" in seg or "graph.threads" in seg or attr == "delete" or seg.startswith("requests.post(url"):
                    self.assertIn(fn, ("_threads_post", "_threads_delete"), f"raw Threads write in {fn}: {seg[:80]}")
        for fn, attr, base, seg in self._calls("server.py"):
            self.assertFalse(base == "requests" and attr in ("post", "delete"), f"server.py writes directly in {fn}")

    def test_private_helpers_reached_only_from_publish(self):
        src = open(os.path.join(ROOT, "bot.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        callers = {}
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef):
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        callers.setdefault(node.func.id, set()).add(fn.name)
        for helper in ("_send_text", "_send_image", "_send_carousel", "_send_delete"):
            self.assertEqual(callers.get(helper), {"publish"}, helper)
        self.assertEqual(callers.get("_threads_delete"), {"_send_delete"})
        self.assertTrue(callers.get("_threads_post") <= {"_post_container", "_publish_container", "_send_carousel"})


class TestDryRun(_Base):
    def test_dry_run_logs_would_publish_and_sends_nothing(self):
        with mock.patch.dict(os.environ, dict(LIMITS_ON, DRY_RUN="1")), \
                mock.patch.object(bot.requests, "post") as rp, mock.patch.object(bot.requests, "delete") as rd:
            with bot.publish_context(slot=datetime.datetime(2026, 11, 23, 14, 30, tzinfo=ALMATY).timestamp(), role="trend"):
                with self.assertRaises(bot.PublishSkipped):
                    bot.publish("Курстық жұмыс жоспары")
            calls = [lambda: bot.publish_image("Фото пост", "https://x/img/a.png"),
                     lambda: bot.publish_carousel("Карусель", ["https://x/1.png", "https://x/2.png"]),
                     lambda: bot.publish("Жауап", reply_to="c1"),
                     lambda: bot.delete_post_remote("p1")]
            for c in calls:
                with self.assertRaises(bot.PublishSkipped):
                    c()
            rp.assert_not_called(); rd.assert_not_called()
        lines = self.events("dry_run")
        self.assertEqual(len(lines), 5)
        self.assertTrue(all(l.startswith("would publish account=studentswork.kz") for l in lines))
        self.assertIn("slot=14:30 kind=post role=trend", lines[0])
        self.assertIn("kind=image", lines[1]); self.assertIn("kind=carousel", lines[2])
        self.assertIn("kind=reply", lines[3]); self.assertIn("reply_to=c1", lines[3])
        self.assertIn("kind=delete", lines[4])
        # nothing counted: a dry run never fills the ledger
        self.assertEqual(bot.kv_get(bot.PUBLISH_LEDGER_KEY)["posts"], [])

    def test_dry_run_default_off_publishes_as_before(self):
        self.assertEqual(os.environ.get("DRY_RUN", "0"), "0")
        with mock.patch.dict(os.environ, LIMITS_ON), \
                mock.patch.object(bot.requests, "post", side_effect=[_resp({"id": "c1"}), _resp({"id": "p1"})]) as rp:
            self.assertEqual(bot.publish("Курстық жұмыс жоспары"), "p1")
        self.assertEqual(rp.call_count, 2)
        self.assertTrue(rp.call_args_list[0].args[0].endswith("/me/threads"))
        self.assertTrue(rp.call_args_list[1].args[0].endswith("/me/threads_publish"))
        self.assertEqual(len(bot.kv_get(bot.PUBLISH_LEDGER_KEY)["posts"]), 1)
        self.assertEqual(self.events("dry_run"), [])

    def test_cmd_carousel_dry_run_no_fallback_no_retry(self):
        got = {"spec": {"post_text": "Карусель мәтіні", "slides": [{"title": "Тақырып"}], "topic": "т"},
               "ids": ["abc123"], "paths": []}
        today = datetime.datetime.now(ALMATY).date().isoformat()
        bot.kv_set("car_try_" + today, 0)
        with mock.patch.dict(os.environ, dict(LIMITS_ON, DRY_RUN="1")), \
                mock.patch.object(bot, "make_carousel_biz", return_value=got), \
                mock.patch.object(bot, "public_base", return_value="https://x"), \
                mock.patch.object(bot.requests, "post") as rp:
            self.assertIsNone(bot.cmd_carousel())
            rp.assert_not_called()
        self.assertEqual(int(bot.kv_get("car_try_" + today)), 2)
        self.assertFalse(bot.kv_get("car_done_" + today))
        self.assertEqual(len(self.events("dry_run")), 1)   # no text fallback attempt


class TestLimits(_Base):
    def _ok_post(self):
        return mock.patch.object(bot, "_send_text", return_value="pid_ok")

    def test_five_posts_per_day(self):
        now = time.time()
        start = bot._almaty_day_start(datetime.datetime.now(ALMATY).date())
        ts = [max(start + 1, now - 7200 - i * 4000) for i in range(5)]
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": ts, "replies": []})
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post() as st:
            with self.assertRaises(bot.PublishLimited) as cm:
                bot.publish("Алтыншы пост")
            st.assert_not_called()
        self.assertEqual(cm.exception.reason, "posts_per_day")
        self.assertTrue(any(m.startswith("blocked: posts_per_day") for m in self.events("limit")))

    def test_sixty_minutes_between_posts(self):
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [time.time() - 20 * 60], "replies": []})
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post() as st:
            for call in (lambda: bot.publish("Пост"), lambda: bot.publish_image("Фото", "https://x/a.png"),
                         lambda: bot.publish_carousel("Карусель", ["https://x/1.png"])):
                with self.assertRaises(bot.PublishLimited) as cm:
                    call()
                self.assertEqual(cm.exception.reason, "posts_spacing")
            st.assert_not_called()
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [time.time() - 61 * 60], "replies": []})
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post():
            self.assertEqual(bot.publish("Пост"), "pid_ok")
        self.assertEqual(len(bot.kv_get(bot.PUBLISH_LEDGER_KEY)["posts"]), 2)

    def test_followup_and_owner_posts_not_limited_nor_counted(self):
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [time.time() - 60], "replies": []})
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post(), \
                mock.patch.object(bot, "_send_image", return_value="img_ok"):
            self.assertEqual(bot.publish("Follow-up", role="followup"), "pid_ok")
            self.assertEqual(bot.publish_image("Иесінің фотосы", "https://x/a.png", role="owner"), "img_ok")
            with bot.publish_context(role="owner"):
                self.assertEqual(bot.publish("Иесінің посты"), "pid_ok")
        self.assertEqual(len(bot.kv_get(bot.PUBLISH_LEDGER_KEY)["posts"]), 1)

    def test_cmd_post_owner_exempt_and_plan_slot_blocked_before_generation(self):
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [time.time() - 60], "replies": []})
        with mock.patch.dict(os.environ, dict(LIMITS_ON, IMG_RATIO="0")), self._ok_post() as st, \
                mock.patch.object(bot, "want_image", return_value=False), \
                mock.patch.object(bot, "make_post", return_value="Жоспар посты") as mp:
            bot.cmd_post("Иесі жазған пост TAG: курстық жұмыс", delay=False, role="owner")
            self.assertEqual(st.call_count, 1)
            with self.assertRaises(bot.PublishLimited):
                bot.cmd_post(None, False, "trend")
            mp.assert_not_called()                 # no Claude call for a blocked slot

    def test_replies_per_hour_env(self):
        now = time.time()
        bot.kv_set(bot.PUBLISH_LEDGER_KEY, {"posts": [], "replies": [now - 100, now - 200]})
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post():
            self.assertEqual(bot.publish("Жауап", reply_to="c1"), "pid_ok")     # 0 = no limit (default)
        with mock.patch.dict(os.environ, dict(LIMITS_ON, MAX_REPLIES_PER_HOUR="3")), self._ok_post() as st:
            with self.assertRaises(bot.PublishLimited) as cm:
                bot.publish("Жауап", reply_to="c2")
            self.assertEqual(cm.exception.reason, "replies_per_hour")
            self.assertEqual(bot.publish("Иесінің жауабы", reply_to="c3", role="owner"), "pid_ok")
            st.assert_called_once()
        with mock.patch.dict(os.environ, LIMITS_ON), self._ok_post():   # replies never block posts
            self.assertEqual(bot.publish("Пост"), "pid_ok")

    def test_failed_publish_releases_reservation(self):
        with mock.patch.dict(os.environ, LIMITS_ON), \
                mock.patch.object(bot, "_send_text", side_effect=RuntimeError("Threads 500")):
            with self.assertRaises(RuntimeError):
                bot.publish("Пост")
        self.assertEqual(bot.kv_get(bot.PUBLISH_LEDGER_KEY)["posts"], [])

    def test_ledger_seeds_from_todays_posts_on_first_use(self):
        bot.db_exec("DELETE FROM kv WHERE k=?", (bot.PUBLISH_LEDGER_KEY,))
        bot.db_exec("DELETE FROM posts")
        now = int(time.time())
        for i, kind in enumerate(("пайдалы тізім", "followup", "фото/мем")):
            bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)", (f"s{i}", now - 100 - i, kind, "", "x"))
        self.assertEqual(len(bot._ledger_load()["posts"]), 1)


def _make_db(path, posts=(), kv=None, events=()):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT);"
                    "CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);"
                    "CREATE TABLE events(ts INTEGER, level TEXT, kind TEXT, msg TEXT);")
    for p in posts:
        c.execute("INSERT INTO posts VALUES(?,?,?,?,?)", p)
    for k, v in (kv or {}).items():
        c.execute("INSERT INTO kv VALUES(?,?)", (k, json.dumps(v)))
    for e in events:
        c.execute("INSERT INTO events VALUES(?,?,?,?)", e)
    c.commit(); c.close()


class TestOpsApi(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"DATA_DIR": self.dir, "AGENT_API_TOKEN": "s3cret",
                                                "THREADS_ACCOUNTS": "studentswork.kz,esse.slaid.kz,pedagog_mektebi",
                                                **LIMITS_ON})
        self.env.start()
        now = datetime.datetime.now(ALMATY)
        d = now.date()
        t = lambda h, m=0: int(datetime.datetime(d.year, d.month, d.day, h, m, tzinfo=ALMATY).timestamp())
        self.t = t
        plan = {"date": d.isoformat(), "slots": [t(0, 1), t(0, 2), t(0, 3), t(0, 4), t(23, 59)],
                "roles": {str(t(0, 1)): "trend", str(t(0, 2)): "service", str(t(0, 3)): "promo",
                          str(t(0, 4)): "trend", str(t(23, 59)): "meme"},
                "carousel": t(0, 5), "done": [t(0, 1), t(0, 2), t(0, 3), t(0, 4)],
                "skip_reasons": [{"slot": t(0, 2), "reason": "spacing"}],
                "failed": [{"slot": t(0, 2), "role": "service", "kind": "slot_skip", "reason": "spacing"},
                           {"slot": t(0, 3), "role": "promo", "kind": "slot_skip", "reason": "night_skip"},
                           {"slot": t(0, 4), "role": "trend", "kind": "publish_error", "reason": "dry_run"}]}
        with open(os.path.join(self.dir, "plan_studentswork.kz.json"), "w") as f:
            json.dump(plan, f)
        _make_db(os.path.join(self.dir, "agent_studentswork.kz.db"),
                 posts=[("p1", t(0, 1) + 30, "пайдалы тізім", "", "x"), ("car1", t(0, 5) + 60, "карусель", "", "y"),
                        ("own1", t(0, 6), "фото/мем", "", "z")],
                 kv={"car_done_" + d.isoformat(): "car1"},
                 events=[(int(time.time()) - 5, "info", "dry_run", "would publish account=studentswork.kz slot=00:04"),
                         (int(time.time()) - 9, "error", "publish", "Threads 500")])

    def tearDown(self):
        self.env.stop()

    def test_401_without_or_with_wrong_token(self):
        for headers, query in (({}, ""), ({"Authorization": "Bearer nope"}, ""), ({}, "token=nope")):
            for path in ops_api.ROUTES:
                code, body, _ = ops_api.handle(path, headers, query)
                self.assertEqual(code, 401)
        with mock.patch.dict(os.environ, {"AGENT_API_TOKEN": ""}):
            self.assertEqual(ops_api.handle("/api/plan", {"Authorization": "Bearer "}, "")[0], 401)

    def test_plan_with_token(self):
        code, body, _ = ops_api.handle("/api/plan", {"Authorization": "Bearer s3cret"}, "")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual([a["account"] for a in data["accounts"]], ["studentswork.kz", "esse.slaid.kz", "pedagog_mektebi"])
        sw = data["accounts"][0]
        st = [(s["type"], s["status"], s.get("reason", "")) for s in sw["slots"]]
        self.assertEqual(st, [("trend", "posted", ""), ("service", "skipped", "spacing"),
                              ("promo", "skipped", "night_skip"), ("trend", "skipped", "dry_run"),
                              ("meme", "planned", "")])
        self.assertEqual(sw["slots"][0]["post_id"], "p1")
        self.assertEqual(sw["carousel"]["status"], "posted")
        self.assertEqual([p["id"] for p in sw["extra_posts"]], ["own1"])
        self.assertEqual(data["accounts"][1]["status"], "no_plan_yet")
        self.assertEqual(data["limits"], {"posts_per_day": 5, "min_gap_min": 60, "replies_per_hour": 0})

    def test_logs_with_token(self):
        ops_api.remember_line("[studentswork.kz] would publish account=studentswork.kz slot=00:04 kind=post")
        code, body, _ = ops_api.handle("/api/logs", {"X-Api-Token": "s3cret"}, "n=50")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(any("would publish" in l for l in data["lines"]))
        self.assertTrue(any("would publish" in e["msg"] for e in data["events"]))
        self.assertEqual([e["msg"] for e in data["errors_24h"]], ["Threads 500"])

    def test_admin_http_routes(self):
        import admin
        srv = ThreadingHTTPServer(("127.0.0.1", 0), admin.H)
        th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            for path in ("/api/plan", "/api/logs"):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(base + path, timeout=10)
                self.assertEqual(cm.exception.code, 401)
                req = urllib.request.Request(base + path, headers={"Authorization": "Bearer s3cret"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("dry_run", json.loads(r.read()))
        finally:
            srv.shutdown(); srv.server_close()


if __name__ == "__main__":
    unittest.main()
