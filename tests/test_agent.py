"""Automated unit & integration test suite for threads-agent (stdlib unittest)."""
import datetime
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="threads_agent_test_", ignore_cleanup_errors=True)
os.environ["DATA_DIR"] = _TMP.name
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
os.environ["CLAUDE_API_KEY"] = "test-claude-key"
os.environ["THREADS_ACCESS_TOKEN"] = "test-threads-token"
os.environ["THREADS_USER_ID"] = "123456"

import admin  # noqa: E402
import bot  # noqa: E402
import carousel  # noqa: E402


def tearDownModule():
    import gc
    gc.collect()
    _TMP.cleanup()


def _base_spec(theme="poster", seed="test1"):
    return {
        "handle": "@studentswork.kz",
        "theme": theme,
        "seed": seed,
        "topic": "Диплом қорғау жоспары",
        "post_text": "Дипломды кешіктірмей тапсырудың 5 қадамы\nҚайсысы қиын?",
        "tag": "дипломдық жұмыс",
        "slides": [
            {"kind": "cover", "kicker": "сессия · диплом", "title": "Дипломды [3 аптада] жазу", "subtitle": "Уайымсыз кесте және Ә Ғ Қ Ң Ө Ұ Ү Һ І", "caption": "сақтап ал"},
            {"kind": "text", "num": "01", "title": "Неден [бастау] керек", "bullets": ["Тақырыпты бекіт", "Жоспар құр", "Дереккөз жина", "Антиплагиат тексер"]},
            {"kind": "text", "num": "02", "title": "Қате vs [Дұрыс]", "compare": {"bad": "Соңғы түнде жазу", "good": "Күніне 2 бет"}},
            {"kind": "text", "num": "03", "title": "Антиплагиат [шегі]", "body": "ЖОО талабы бойынша орташа түпнұсқалық деңгейі", "stat": {"value": "75%", "label": "минимум талап"}},
            {"kind": "cta", "kicker": "уақыт жетпесе", "title": "Бізге [жаза сал]", "body": "Профильдегі WhatsApp сілтемесіне жаз", "caption": "studentswork.kz/order"},
        ],
    }


class TestCarousel(unittest.TestCase):
    def test_strip_trailing_dot(self):
        self.assertEqual(carousel.strip_trailing_dot("Сәлем."), "Сәлем")
        self.assertEqual(carousel.strip_trailing_dot("Күтеміз.."), "Күтеміз..")
        self.assertEqual(carousel.strip_trailing_dot("т.б."), "т.б.")
        self.assertEqual(carousel.strip_trailing_dot("Дайын ба?"), "Дайын ба?")

    def test_lint_spec(self):
        self.assertEqual(carousel.lint_spec(_base_spec()), [])
        bad = _base_spec()
        bad["slides"] = bad["slides"][:3]
        probs = carousel.lint_spec(bad)
        self.assertTrue(any("5-7 slides" in p for p in probs))

    def test_render_all_engines(self):
        for eng in ("poster", "deck", "journal", "zine"):
            out = os.path.join(_TMP.name, f"car_{eng}")
            spec = _base_spec(theme=eng, seed=f"seed_{eng}")
            paths = carousel.render_carousel(spec, out)
            self.assertEqual(len(paths), 5)
            self.assertEqual(carousel.ISSUES, [], f"{eng} had issues: {carousel.ISSUES}")
            for p in paths:
                self.assertTrue(os.path.exists(p) and os.path.getsize(p) > 5000)


class TestBotLogic(unittest.TestCase):
    def setUp(self):
        bot.db()
        with bot.db() as c:
            c.execute("DELETE FROM posts")
            c.execute("DELETE FROM clicks")
            c.execute("DELETE FROM kv")
            c.execute("DELETE FROM events")
            c.execute("DELETE FROM knowledge")
            c.execute("DELETE FROM approvals")
            c.execute("DELETE FROM leads")
        with bot._shared_outreach_db() as c:
            c.execute("DELETE FROM api_pace")
            c.execute("DELETE FROM commented")
        if os.path.exists(bot.STATE_FILE):
            os.remove(bot.STATE_FILE)

    def test_strip_trailing_dot_owner_and_guard(self):
        self.assertEqual(bot.strip_trailing_dot("Рахмет [OWNER]"), "Рахмет [OWNER]")
        self.assertEqual(bot.strip_trailing_dot("Жазып береміз. [OWNER]"), "Жазып береміз [OWNER]")
        out = bot.guard("Дайын нұсқа бар! 📌🔥✅🚀", "reply")
        self.assertFalse(out.endswith("."))
        # reply limit is 1 emoji max
        self.assertLessEqual(sum(1 for ch in out if ord(ch) > 0x2600), 1)

    def test_sim_too_close(self):
        hist = ["Сессия жақындағанда уақыт жетпей қала ма студенттер"]
        self.assertTrue(bot._sim_too_close("Сессия жақындағанда уақыт жетпей қалса не істейміз?", hist, threshold=0.58))
        self.assertTrue(bot._sim_too_close("Сессия жақындағанда уақыт жетпей мүлде басқа сөздер", hist, threshold=0.9))
        self.assertFalse(bot._sim_too_close("Антиплагиатты 80 пайыздан асырудың үш тәсілі", hist, threshold=0.58))

    def test_pick_winning_hook(self):
        recent = ["Дипломды соңғы түнде жазба"]
        fake_json = json.dumps({
            "hooks": ["Дипломды соңғы түнде жазба", "Түнгі сағат 3-те антиплагиат 24% шыққанда не істейсің?"],
            "best": "Дипломды соңғы түнде жазба",
            "why": "шұғыл ауырған жер",
        }, ensure_ascii=False)
        with mock.patch.object(bot, "claude", return_value=fake_json) as m_claude:
            res = bot._pick_winning_hook("диплом", "базалық", recent)
        self.assertTrue(m_claude.called)
        self.assertIn("Түнгі сағат 3-те антиплагиат 24% шыққанда", res)

    def test_outreach_health_circuit_breaker(self):
        now = int(bot.time.time())
        with bot.db() as c:
            # 6 older baseline posts with ~200 views, 3 newest posts with ~20 views (< 35%)
            for i in range(6):
                c.execute("INSERT INTO posts(id, ts, text, views, deleted) VALUES(?,?,?,?,0)", (f"b{i}", now - 10000 - i * 100, "base", 200))
            for i in range(3):
                c.execute("INSERT INTO posts(id, ts, text, views, deleted) VALUES(?,?,?,?,0)", (f"n{i}", now - 100 - i, "new", 20))
        with mock.patch.object(bot, "tg_alert") as m_tg:
            ok = bot.outreach_health_ok()
        self.assertFalse(ok)
        self.assertTrue(m_tg.called)
        self.assertGreater(int(bot.kv_get("outreach_paused_until", 0)), now)
        # Second call remains paused immediately
        self.assertFalse(bot.outreach_health_ok())

    def test_cmd_outreach_freshness_and_approval_queue(self):
        now_dt = datetime.datetime.now(bot.ALMATY).replace(hour=14, minute=0, second=0, microsecond=0)
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts_fresh = (now_utc - datetime.timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        ts_mid = (now_utc - datetime.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        ts_old = (now_utc - datetime.timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        bot.kb_add("case", "Кеше тарихтан эссе 2 сағатта 88% түпнұсқалықпен тапсырылды", "admin", 1.5)
        fake_search = {"data": [
            {"id": "p_old", "text": "Маған эссе керек еді ертеңге дейін", "username": "u_old", "timestamp": ts_old},
            {"id": "p_mid", "text": "Кім курстық жазып береді тезірек", "username": "u_mid", "timestamp": ts_mid},
            {"id": "p_fresh", "text": "Ертеңге эссе жазуға көмек керек болып тұр", "username": "u_fresh", "timestamp": ts_fresh},
        ]}
        claude_calls = []

        def fake_claude(sys_p, user_p, max_tok=500, **kw):
            claude_calls.append((kw.get("fast", False), user_p))
            if "need=true" in user_p:
                return json.dumps({"need": True, "lang": "kk", "service": "эссе"})
            return "Эссеңізге көмектесе аламыз, профильдегі сілтеме арқылы жазыңыз"

        with mock.patch.dict(os.environ, {"OUTREACH_APPROVAL": "1"}), \
             mock.patch.object(bot, "_now_almaty", return_value=now_dt, create=True), \
             mock.patch.object(bot.datetime, "datetime", wraps=datetime.datetime) as m_dt, \
             mock.patch.object(bot, "g", return_value=fake_search), \
             mock.patch.object(bot, "claude", side_effect=fake_claude), \
             mock.patch.object(bot, "publish") as m_pub, \
             mock.patch.object(bot, "tg_alert"):
            m_dt.now.return_value = now_dt
            m_dt.strptime = datetime.datetime.strptime
            bot.cmd_outreach()

        # publish must not be called when OUTREACH_APPROVAL=1
        self.assertFalse(m_pub.called)
        # freshest post (p_fresh) must have been evaluated first with fast=True
        self.assertGreaterEqual(len(claude_calls), 2)
        self.assertTrue(claude_calls[0][0])
        self.assertIn("Ертеңге эссе жазуға", claude_calls[0][1])
        # case knowledge should appear in outreach writer prompt
        self.assertIn("88% түпнұсқалықпен", claude_calls[1][1])
        # approval queued in DB
        rows = bot.db_rows("SELECT post_id, status FROM approvals WHERE post_id='p_fresh'")
        self.assertEqual(rows, [("p_fresh", "pending")])

    def test_api_backoff_and_telemetry_and_token_audit(self):
        bot._api_backoff("claude", wait_s=10.0)
        with bot._shared_outreach_db() as c:
            row = c.execute("SELECT cool_until FROM api_pace WHERE name='claude'").fetchone()
        self.assertIsNotNone(row)
        self.assertGreater(row[0], bot.time.time())

        buf = io.StringIO()
        with mock.patch.object(bot.sys, "__stdout__", buf), mock.patch.object(bot, "tg_alert") as m_tg:
            bot.log_event("error", "auth", "token expired access_token=SECRET123")
        out_json = json.loads(buf.getvalue().strip())
        self.assertEqual(out_json["kind"], "auth")
        self.assertNotIn("SECRET123", out_json["msg"])
        self.assertTrue(m_tg.called)

        with mock.patch.object(bot, "tg_alert"):
            self.assertEqual(bot.token_audit(force=True), "missing")
        with open(bot.TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write("test-token-123")
        resp = mock.MagicMock(status_code=200)
        resp.json.return_value = {"id": "123456", "username": "studentswork.kz"}
        with mock.patch.object(bot.requests, "get", return_value=resp) as m_get:
            res = bot.token_audit(force=True)
        self.assertEqual(res, "ok @studentswork.kz")
        self.assertTrue(m_get.call_args[0][0].startswith("https://graph.threads.net/"))
        caps = bot.kv_get("token_caps")
        self.assertTrue(caps["ok"])

    def test_recs_and_db_block_includes_clicks_and_perf(self):
        now = int(bot.time.time())
        with bot.db() as c:
            c.execute("INSERT INTO clicks(ts, source, ua) VALUES(?,?,?)", (now, "bio", "ua"))
            c.execute("INSERT INTO posts(id, ts, text, kind, likes, replies, shares) VALUES(?,?,?,?,?,?,?)",
                      ("p1", now, "пост", "кеңес қадамдар", 15, 2, 4))
        blk = bot.recs_and_db_block("диплом", 2, 2)
        self.assertIn("WHATSAPP КОНВЕРСИЯСЫ", blk)
        self.assertIn("bio: 1", blk)
        self.assertIn("БІЗДІҢ ПОСТ ФОРМАТТАРЫНЫҢ НӘТИЖЕСІ", blk)


class TestAdminPanel(unittest.TestCase):
    def test_case_kb_extras_healthz_auth_and_wa(self):
        bot.db()
        bot.kv_set("token_caps", {"ok": True, "username": "studentswork.kz"})
        bot.kv_set("outreach_paused_until", int(bot.time.time()) + 7200)

        admin.act("/api/knowledge", {
            "acct": "studentswork.kz",
            "op": "add",
            "kind": "case",
            "text": "Студенттің курстық жұмысы 90 баллға қорғалды",
        })
        ex = admin.extras("studentswork.kz")
        self.assertEqual(ex["token_caps"]["ok"], True)
        self.assertGreater(ex["outreach_paused"], 0)
        self.assertIn("wa_clicks_7d", ex)
        self.assertEqual(ex["api_search_status"]["state"], "ok")

        bot.db_exec("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                    (int(bot.time.time()), "warn", "outreach", "Threads 403 on keyword_search: code 10"))
        ex2 = admin.extras("studentswork.kz")
        self.assertEqual(ex2["api_search_status"]["state"], "blocked_403")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), admin.H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        port = srv.server_address[1]
        old_pw = admin.PASSWORD
        admin.PASSWORD = "test-pw"
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
                self.assertEqual(r.status, 200)
                data = json.loads(r.read().decode())
                self.assertTrue(data["ok"])
                self.assertIn("studentswork.kz", data["accounts"])

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/wa?s=unit_test", timeout=5) as r:
                self.assertEqual(r.status, 200)
            clicks = admin.q("studentswork.kz", "SELECT source FROM clicks WHERE source='unit_test'")
            self.assertEqual(len(clicks), 1)
        finally:
            admin.PASSWORD = old_pw
            srv.shutdown()
            srv.server_close()


class TestUpgrades(unittest.TestCase):
    def test_kb_seed_v3_and_organic_schedule(self):
        with bot.db() as c:
            c.execute("DELETE FROM competitors")
            c.execute("DELETE FROM knowledge")
            c.execute("DELETE FROM kv WHERE k IN ('kb_seeded','kb_seed_ver')")
        res = bot.kb_seed()
        self.assertEqual(res["seed"], "done")
        self.assertEqual(res["ver"], bot.SEED_VER)
        comps = [r[0] for r in bot.db_rows("SELECT username FROM competitors")]
        self.assertIn("student.sapa", comps)
        self.assertGreaterEqual(len(bot.db_rows("SELECT id FROM knowledge WHERE kind='example_post'")), 10)
        # second run skips when same SEED_VER
        self.assertEqual(bot.kb_seed()["seed"], "already")

        now = datetime.datetime.now(bot.ALMATY).replace(hour=7, minute=0, second=0, microsecond=0)
        car_t = bot.carousel_slot(now)
        lo_car = now.replace(hour=10, minute=0).timestamp()
        hi_car = now.replace(hour=22, minute=45).timestamp()
        self.assertTrue(lo_car <= car_t <= hi_car)

        counts = set()
        for idx in range(25):
            bot.kv_set("car_slot_" + now.date().isoformat(), "")
            p = bot.biz_day_plan(now)
            counts.add(len(p["slots"]) + (1 if p["carousel"] else 0))
            self.assertTrue(all(now.replace(hour=8, minute=30).timestamp() <= s <= now.replace(hour=23, minute=45).timestamp() for s in p["slots"]))
        self.assertGreaterEqual(len(counts), 2)

    def test_card_render_and_two_part_thread_publish(self):
        out_dir = os.path.join(_TMP.name, "cards")
        iid = bot.make_card("Түнгі сағат 3-те антиплагиат 24% шыққанда Ә Ғ Қ Ң Ө Ұ Ү Һ І не істейсің?", out_dir=out_dir)
        self.assertTrue(iid)
        card_path = os.path.join(out_dir, iid + ".png")
        self.assertTrue(os.path.exists(card_path) and os.path.getsize(card_path) > 5000)

        pub_calls = []

        def fake_pub(text, reply_to=None, poll=None, tag=""):
            pub_calls.append({"text": text, "reply_to": reply_to, "tag": tag})
            return f"id_{len(pub_calls)}"

        with mock.patch.dict(os.environ, {"THREADS_SKIP_THREAD_SLEEP": "1", "IMG_RATIO": "0"}), \
             mock.patch.object(bot, "publish", side_effect=fake_pub):
            bot.cmd_post("Мақала жазуға 5 пайдалы сайт 1/2\n---\n6. Scite.ai 7. Litmaps (жалғасы 2/2) TAG: ғылыми мақала")
        self.assertEqual(len(pub_calls), 2)
        self.assertIsNone(pub_calls[0]["reply_to"])
        self.assertEqual(pub_calls[1]["reply_to"], "id_1")
        self.assertIn("Scite.ai", pub_calls[1]["text"])


if __name__ == "__main__":
    unittest.main()
