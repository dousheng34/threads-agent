"""Automated unit & integration test suite for threads-agent (stdlib unittest)."""
import datetime
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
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

import accounts  # noqa: E402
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

        def fake_pub(text, reply_to=None, poll=None, tag="", quote_post_id=None):
            pub_calls.append({"text": text, "reply_to": reply_to, "tag": tag, "quote_post_id": quote_post_id})
            return f"id_{len(pub_calls)}"

        with mock.patch.dict(os.environ, {"THREADS_SKIP_THREAD_SLEEP": "1", "IMG_RATIO": "0"}), \
             mock.patch.object(bot, "publish", side_effect=fake_pub):
            bot.cmd_post("Мақала жазуға 5 пайдалы сайт 1/2\n---\n6. Scite.ai 7. Litmaps (жалғасы 2/2) TAG: ғылыми мақала")
        self.assertEqual(len(pub_calls), 2)
        self.assertIsNone(pub_calls[0]["reply_to"])
        self.assertEqual(pub_calls[1]["reply_to"], "id_1")
        self.assertIn("Scite.ai", pub_calls[1]["text"])

    def test_human_reply_timing_and_vbros(self):
        for uname in ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi"):
            p = accounts.get_profile(uname)
            self.assertIn("қысқа вброс", p["formats"])
            self.assertIn("қысқа вброс", p["fallback_kinds_weights"])
        self.assertIn("қысқа вброс", bot.FORMATS)

        day_now = datetime.datetime(2026, 11, 15, 14, 0, tzinfo=bot.ALMATY).timestamp()
        due_fresh = bot.reply_due(day_now, post_ts=day_now - 900)
        self.assertTrue(120 <= due_fresh - day_now <= 360)
        due_old = bot.reply_due(day_now, post_ts=day_now - 86400)
        self.assertTrue(300 <= due_old - day_now <= 1500)

        night_now = datetime.datetime(2026, 11, 15, 3, 15, tzinfo=bot.ALMATY).timestamp()
        with mock.patch("bot.random.random", return_value=0.9):
            due_night = bot.reply_due(night_now, post_ts=night_now - 300)
        due_dt = datetime.datetime.fromtimestamp(due_night, bot.ALMATY)
        self.assertEqual(due_dt.hour in (7, 8, 9), True)
        self.assertGreater(due_night, night_now + 3600)

    def test_quote_post_fallback_and_bump_followup(self):
        calls = []

        def fake_create(data, tag=""):
            calls.append(dict(data))
            r = mock.Mock()
            if len(calls) == 1:
                r.ok = False; r.status_code = 400; r.text = "quote not allowed"
                return r
            r.ok = True; r.status_code = 200; r.json.return_value = {"id": "c_1"}
            return r

        pub_r = mock.Mock(); pub_r.ok = True; pub_r.json.return_value = {"id": "p_final"}
        with mock.patch.object(bot, "token", return_value="tok"), \
             mock.patch.object(bot, "create_container", side_effect=fake_create), \
             mock.patch.object(bot.time, "sleep"), \
             mock.patch.object(bot.requests, "post", return_value=pub_r):
            pid = bot.publish("Пікір", quote_post_id="777888", tag="диплом")
        self.assertEqual(pid, "p_final")
        self.assertEqual(calls[0].get("quote_post_id"), "777888")
        self.assertNotIn("quote_post_id", calls[1])

        s = bot.load_state()
        s["followups"] = []
        s["promises"] = []
        s["bumps"] = [{"id": "orig_123", "text": "Дипломды мамырға тіремей бастайық", "due": time.time() - 60}]
        bot.save_state(s)
        bump_pubs = []
        with mock.patch.object(bot, "claude", return_value="Айтпақшы, алдымен кіріспе емес жоспардан бастаңыз"):
            with mock.patch.object(bot, "reviewed", side_effect=lambda t, c: t):
                with mock.patch.object(bot, "guard", side_effect=lambda t, c: t):
                    with mock.patch.object(bot, "publish", side_effect=lambda text, reply_to=None, **kw: bump_pubs.append((text, reply_to)) or "b_1"):
                        bot.cmd_followups()
        self.assertEqual(len(bump_pubs), 1)
        self.assertEqual(bump_pubs[0][1], "orig_123")
        self.assertEqual(bot.load_state()["bumps"], [])

    def test_hook_telemetry_proof_carousel_and_import_trend(self):
        now_i = int(time.time())
        bot.db_exec("INSERT OR REPLACE INTO posts(id,ts,kind,topic,text,views,likes,replies,reposts,shares) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("hp_win", now_i - 1000, "SOS-тізім", "диплом", "Мақала жазуға 1 сағат қалса тыңда\n1) Scholar", 500, 30, 6, 4, 25))
        bot.db_exec("INSERT OR REPLACE INTO posts(id,ts,kind,topic,text,views,likes,replies,reposts,shares) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("hp_low", now_i - 900, "әзіл", "сессия", "Жай ғана сәлем бәріне қалайсыңдар", 400, 1, 0, 0, 0))
        bot.db_exec("INSERT OR REPLACE INTO posts(id,ts,kind,topic,text,views,likes,replies,reposts,shares) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("hp_empty", now_i - 800, "", "", "", 120, 0, 0, 0, 0))
        tele = bot.hook_learnings_block(14)
        self.assertIn("SHARES/VIEWS", tele)
        self.assertIn("Мақала жазуға 1 сағат", tele)

        res = admin.act("/api/import_trend", {
            "acct": "studentswork.kz", "author": "@journal_eduspace", "tag": "мақала",
            "text": "Мақала жазуға көмектесетін 7 пайдалы сайт Ә Ғ Қ Ң", "why": "Көп жіберу", "likes": 174,
        })
        self.assertTrue(res["ok"])
        self.assertTrue(admin.q("studentswork.kz", "SELECT username FROM competitors WHERE username='journal_eduspace'"))
        self.assertTrue(admin.q("studentswork.kz", "SELECT id FROM market_posts WHERE id=?", (res["id"],)))

        spec = {
            "handle": "@esse.slaid.kz",
            "theme": "esse",
            "topic": "антиплагиат · кейс",
            "seed": "proof_test_seed",
            "slides": [
                {"kind": "cover", "kicker": "CASE AUDIT", "title": "Антиплагиат [48% → 86%] кейсі", "subtitle": "Мәтінді ЖИ-сіз қайта өңдеу нәтижесі", "caption": "сақтап ал"},
                {"kind": "text", "num": "01", "kicker": "НӘТИЖЕ", "title": "Мәтін [өзгерісі]", "proof": {"metric": "48% → 86% антиплагиат", "before_label": "Бұрын (ЖИ шикі)", "before": "Жалпы шаблон сөздер мен сілтемесіз абзацтар Ә Ғ Қ Ң", "after_label": "Кейін (қолмен)", "after": "Нақты авторлар мен [қайта құрылымдалған] дәлелді мәтін Ө Ұ Ү Һ І"}, "caption": "таза авторлық өңдеу"},
                {"kind": "text", "num": "02", "kicker": "ТӘСІЛ", "title": "Негізгі [3 қадам]", "bullets": ["Дереккөзді [Google Scholar]-дан тексеру", "Әр абзацқа нақты автор қосу", "Қазақ әріптерін тексеру"], "caption": "қолданып көр"},
                {"kind": "text", "num": "03", "kicker": "Ескерту", "title": "Шаблон мен [тәжірибе]", "body": "Қолмен тексерілген мәтін комиссия алдында сенімді оқылады", "stat": {"value": "100%", "label": "қолмен тексерілген дәйексөздер"}, "caption": "сапа бірінші орында"},
                {"kind": "cta", "kicker": "ҚЫЗМЕТ", "title": "Көмек [керек] болса", "body": "Тақырып пен мерзімді WhatsApp-қа жаз", "caption": "WhatsApp профильде"},
            ],
        }
        probs = carousel.lint_spec(spec)
        self.assertEqual(probs, [])
        paths = carousel.render_carousel(spec, os.path.join(_TMP.name, "proof_car"))
        self.assertEqual(len(paths), 5)
        self.assertEqual(carousel.ISSUES, [])
        self.assertTrue(os.path.exists(paths[1]) and os.path.getsize(paths[1]) > 5000)

    def test_coherence_format_rotation_and_anti_clone(self):
        # _pick_winning_hook returns a single focused hook line without concatenating "base_angle |"
        with mock.patch("bot.claude", return_value='{"hooks":["Түнгі 3-те антиплагиат 24% шықса не істейсің?"],"best":"Түнгі 3-те антиплагиат 24% шықса не істейсің?","why":"нақты"}'):
            single_hook = bot._pick_winning_hook("диплом", "базалық бағыт", [])
        self.assertIn("Бірінші жол хукы:", single_hook)
        self.assertNotIn("базалық бағыт |", single_hook)

        # _sim_too_close catches reworded same-premise clones via bigram overlap at threshold <= 0.6
        self.assertTrue(
            bot._sim_too_close(
                "Бөлме тазалау миссиясы басталды бірақ шкафтың ішіне келгенде тоқтап қалдым",
                ["Апта сайынғы бөлме тазалау миссиясы басталды ал шкафтың ішіне келгенде ерініп кеттім екен"],
                threshold=0.45,
            )
        )

        # When trend_log is empty, make_post_biz(role="trend") rotates organic formats & keeps light prompts clean
        seen_prompts = []

        def fake_claude(system, user, *args, **kwargs):
            if "JSON" in system:
                return '{"hooks":["Дипломның кіріспесін бастаудың өзі квест сияқты 😅"],"best":"Дипломның кіріспесін бастаудың өзі квест сияқты 😅","why":"қысқа"}'
            seen_prompts.append((system, user))
            return "Дипломның кіріспесін бастаудың өзі бір квест сияқты 😅\nСенде де бірінші абзацта тоқтап қаласың ба\nTAG: диплом"

        state = {"posts": [], "kinds": ["тренд-пост", "пайдалы тізім"], "followed_topics": []}
        with mock.patch("bot.claude", side_effect=fake_claude), \
             mock.patch("bot.trend_log", return_value=[]), \
             mock.patch("bot._pick_quote_target", return_value=None), \
             mock.patch("bot.load_state", return_value=state), \
             mock.patch("bot.save_state"), \
             mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.random.random", return_value=0.45), \
             mock.patch("bot.random.choices", return_value=["қысқа вброс"]) as m_choices:
            body = bot.make_post_biz(role="trend")
        self.assertTrue(isinstance(body, str) and len(body) >= 20)
        self.assertNotIn("тренд-пост", m_choices.call_args[0][0])
        self.assertNotIn("пайдалы тізім", m_choices.call_args[0][0])
        self.assertEqual(bot.LAST_META["kind"], "қысқа вброс")
        self.assertNotIn(bot.LAST_META["kind"], ("тренд-пост", "пайдалы тізім"))
        self.assertTrue(seen_prompts)
        gen_user = seen_prompts[0][1]
        self.assertIn("СВЯЗКА ЖӘНЕ БІРТҰТАС ОЙ", gen_user)
        self.assertIn("ДЫМ СУ ЖАЗБА", gen_user)
        self.assertIn("ТІЛ РЕЖИМІ (ТІРІ ҚАЗАҚША + ОРЫСША АРАЛАС)", gen_user)
        self.assertNotIn("ТЕКСЕРІЛГЕН РЕКОМЕНДАЦИЯЛАР", gen_user)

        seen_prompts.clear()
        with mock.patch("bot.claude", side_effect=fake_claude), \
             mock.patch("bot.trend_log", return_value=[]), \
             mock.patch("bot._pick_quote_target", return_value=None), \
             mock.patch("bot.load_state", return_value=state), \
             mock.patch("bot.save_state"), \
             mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.random.random", return_value=0.10), \
             mock.patch("bot.random.choices", return_value=["қысқа вброс"]):
            bot.make_post_biz(role="trend")
        self.assertIn("ТІЛ РЕЖИМІ (ҚАЗАҚСТАНДЫҚ ОРЫСША)", seen_prompts[0][1])

    def test_liquid_glass_privacy_tg_auth_and_manual_reply(self):
        import hashlib, hmac as _hmac
        from urllib.parse import urlencode
        self.assertIn("telegram-web-app.js", admin.PAGE)
        self.assertIn("backdrop-filter:blur", admin.PAGE)
        self.assertIn("runManualReply", admin.PAGE)
        self.assertIn('data-brand="all"', admin.PAGE)
        self.assertIn("heroStudio", admin.PAGE)
        self.assertIn("openRateSheet", admin.PAGE)
        ex = admin.extras(bot.ACCOUNT)
        self.assertIn("profile", ex)
        self.assertEqual(ex["profile"]["handle"], "@" + bot.ACCOUNT)

        # Manual reply draft & numeric publish
        with mock.patch.object(bot, "claude", return_value="Алдымен план құрып ал, кіріспеден бастама. Егер уақыт тығыз болса, профильдегі WhatsApp-қа жаз"), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t), \
             mock.patch.object(bot, "g", return_value={"id": "18012345678901234", "text": "Эссе жазудан қиналып кеттім студенттер", "username": "mokumin444", "permalink": "https://www.threads.com/@mokumin444/post/D123"}), \
             mock.patch.object(bot, "publish", return_value="cmt_999"):
            draft = bot.cmd_manual_reply(post_ref="https://www.threads.com/@mokumin444/post/D123", post_text="Эссе қиналып жүрм", username="@mokumin444", send=False)
            self.assertTrue(draft["ok"])
            self.assertFalse(draft["published"])
            self.assertIn("WhatsApp", draft["answer"])

            sent = admin.act("/api/manual_reply", {"acct": "studentswork.kz", "ref": "18012345678901234", "send": True})
            self.assertTrue(sent["ok"])
            self.assertTrue(sent["published"])
            self.assertEqual(sent["comment_id"], "cmt_999")
            row = bot.db_rows("SELECT username, status, comment FROM leads WHERE post_id=?", ("18012345678901234",))
            self.assertEqual(row, [("mokumin444", "commented", draft["answer"])])

        # Privacy Policy / Terms + Telegram WebApp initData HMAC auth
        bot_tok = "123456:TEST_TG_TOKEN"
        now_ts = int(bot.time.time())
        fields = {"auth_date": str(now_ts), "user": json.dumps({"id": 777, "first_name": "Asylbek"})}
        dcheck = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
        sec = _hmac.new(b"WebAppData", bot_tok.encode(), hashlib.sha256).digest()
        fields["hash"] = _hmac.new(sec, dcheck.encode(), hashlib.sha256).hexdigest()
        valid_init = urlencode(fields)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), admin.H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        port = srv.server_address[1]
        old_pw = admin.PASSWORD
        admin.PASSWORD = "test-pw"
        try:
            with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": bot_tok}):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/privacy", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("Privacy Policy", r.read().decode())
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/terms", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/data", headers={"X-Telegram-Init-Data": valid_init})
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("accounts", json.loads(r.read().decode()))
                # Mini App HTML shell at / must load without HTTP Basic Auth (auth stays enforced on /api/*)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("getTgInit", r.read().decode())
                bad_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/data", headers={"X-Telegram-Init-Data": valid_init + "tamper"})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 401)
                # Wrong TG_CHAT_ID must be rejected even with valid HMAC
                with mock.patch.dict(os.environ, {"TG_CHAT_ID": "99999"}):
                    with self.assertRaises(urllib.error.HTTPError) as ctx2:
                        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/data", headers={"X-Telegram-Init-Data": valid_init}), timeout=5)
                    self.assertEqual(ctx2.exception.code, 401)
        finally:
            admin.PASSWORD = old_pw
            srv.shutdown()
            srv.server_close()

    def test_abuse_only_approval_and_autonomous_replies(self):
        # Harmless words, pricing, discounts, complaints, and normal Kazakh/Russian substrings must NEVER stall in approvals
        for clean_txt in (
            "Меня сейчас выручает чат gpt и Gemini, всё там делаю",
            "Сколько стоит диплом жазу?",
            "Бағасы қанша болады?",
            "Предоплата қалай төленеді? Скидка бар ма?",
            "Авторлық бағдарлама бойынша мақала керек еді, саламатсыз ба?",
            "Ребенок не успевает, антиплагиат қалай тексереді?",
        ):
            self.assertIsNone(bot.ABUSE.search(clean_txt), f"False ABUSE match on: {clean_txt}")

        # Genuine KZ/RU profanity/vulgar abuse must trigger ABUSE
        for bad_txt in (
            "Ей шешеңді сігейін не жазып отырсың",
            "Пошёл на хуй блять",
            "Қотақбас далбандар",
        ):
            self.assertIsNotNone(bot.ABUSE.search(bad_txt), f"Missed ABUSE match on: {bad_txt}")

        bot.cmd_db()
        bot.db_exec("DELETE FROM approvals")
        now_ts = bot.time.time()
        st = bot.load_state()
        st["pending"] = {"c1": now_ts - 60, "c2": now_ts - 60, "c3": now_ts - 60}
        bot.save_state(st)
        def fake_g(path, **kw):
            if path == "me/threads":
                return {"data": [{"id": "p_open", "text": "Завтра открытый урок", "timestamp": "2026-11-15T15:00:00+0000"}]}
            if path == "p_open/conversation":
                return {"data": [
                    {"id": "c1", "text": "Меня выручает чат gpt и Gemini", "username": "vs_user0"},
                    {"id": "c2", "text": "Сколько стоит ашық сабақ? Предоплата барма?", "username": "buyer1"},
                    {"id": "c3", "text": "Пошёл нахуй блять", "username": "troll1"},
                ]}
            return {"data": []}

        pub_calls, tg_alerts = [], []
        def fake_pub(text, reply_to=None, **_kw):
            pub_calls.append((reply_to, text))
            return f"r_{len(pub_calls)}"

        def fake_claude(sys_p, user_p, *_a, **_kw):
            txt = user_p[0]["text"] if isinstance(user_p, list) else user_p
            if "troll1" in txt:
                return "SKIP"
            return "Көлеміне қарай есептеледі, профильдегі WhatsApp-қа жазыңыз"

        with mock.patch.dict(os.environ, {"APPROVAL": "1"}), \
             mock.patch.object(bot, "g", side_effect=fake_g), \
             mock.patch.object(bot, "claude", side_effect=fake_claude), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t), \
             mock.patch.object(bot, "publish", side_effect=fake_pub), \
             mock.patch.object(bot, "tg_alert", side_effect=lambda k, t, **_kw: tg_alerts.append((k, t)) or True):
            bot.cmd_reply(dry=False)

        # Normal + price/payment replies auto-published immediately; ONLY severe profanity queued + alerted
        self.assertEqual([c[0] for c in pub_calls], ["c1", "c2"])
        queued = bot.db_rows("SELECT comment_id, status FROM approvals WHERE comment_id IN ('c1','c2','c3')")
        self.assertEqual(queued, [("c3", "pending")])
        self.assertEqual(len(tg_alerts), 1)
        self.assertEqual(tg_alerts[0][0], "appr:c3")

    def test_soft_outreach_tg_callbacks_and_url_meta(self):
        # 1) Soft outreach discussion mode + db_insert + Telegram inline markup
        bot.cmd_db()
        bot.db_exec("DELETE FROM approvals")
        now_dt = datetime.datetime.now(bot.ALMATY).replace(hour=15, minute=0, second=0, microsecond=0)
        ts_disc = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        tg_calls = []
        def fake_claude(sys_p, user_p, max_tok=500, **kw):
            if "need=true" in user_p:
                return json.dumps({"need": False, "mode": "discussion", "lang": "kk", "service": "эссе"})
            return "Алдымен тезис пен 3 дәлелді бөліп жазып көріңіз, керек болса профильде байланыс бар"

        with mock.patch.dict(os.environ, {"OUTREACH_APPROVAL": "1", "OUTREACH_SOFT": "1", "TG_BOT_TOKEN": "123:tok", "TG_CHAT_ID": "999", "PUBLIC_URL": "https://example.up.railway.app"}), \
             mock.patch.object(bot.datetime, "datetime", wraps=datetime.datetime) as m_dt, \
             mock.patch.object(bot, "g", return_value={"data": [{"id": "p_disc", "text": "Эсседен қиналып жатсыңдар ма студенттер?", "username": "u_disc", "timestamp": ts_disc}]}), \
             mock.patch.object(bot, "claude", side_effect=fake_claude), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t), \
             mock.patch.object(bot, "tg_alert", side_effect=lambda k, t, ttl=1, markup=None: tg_calls.append((k, t, markup)) or True):
            m_dt.now.return_value = now_dt
            m_dt.strptime = datetime.datetime.strptime
            bot.cmd_outreach()

        self.assertEqual(len(tg_calls), 1)
        mk = tg_calls[0][2]
        self.assertTrue(mk and "inline_keyboard" in mk)
        self.assertEqual(mk["inline_keyboard"][0][0].get("style"), "success")
        self.assertEqual(mk["inline_keyboard"][0][1].get("style"), "danger")
        cb_ok = mk["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(cb_ok.startswith(f"appr:ok:{bot.ACCOUNT}:"))

        # 2) Admin Telegram bot /start + nav tab switching + inline button approval callback
        sent_tg = []
        def fake_tg_api(tok, method, payload=None, timeout=15):
            sent_tg.append((method, payload))
            return {"ok": True}

        with mock.patch.dict(os.environ, {"PUBLIC_URL": "https://example.up.railway.app"}), \
             mock.patch.object(admin, "_tg_api", side_effect=fake_tg_api):
            # Unauthorized chat must be ignored
            admin.tg_handle_update({"message": {"chat": {"id": 111}, "text": "/start"}}, "123:tok", "999")
            self.assertEqual(sent_tg, [])
            # Authorized /start sends status + pending approval item
            admin.tg_handle_update({"message": {"chat": {"id": 999}, "text": "/start"}}, "123:tok", "999")
            methods = [m for m, _ in sent_tg]
            self.assertEqual(methods.count("sendMessage"), 2)
            # Switch interactive chat-bubble tab via nav: callback
            admin.tg_handle_update({"callback_query": {"id": "cq_nav", "data": f"nav:{bot.ACCOUNT}", "message": {"chat": {"id": 999}, "message_id": 44, "text": "status"}}}, "123:tok", "999")
            # Tap Approve inline button -> flips pending row to approved
            admin.tg_handle_update({"callback_query": {"id": "cq1", "data": cb_ok, "message": {"chat": {"id": 999}, "message_id": 55, "text": "orig"}}}, "123:tok", "999")

        aid = int(cb_ok.rsplit(":", 1)[1])
        self.assertEqual(bot.db_rows("SELECT status FROM approvals WHERE id=?", (aid,)), [("approved",)])
        self.assertIn("answerCallbackQuery", [m for m, _ in sent_tg])
        self.assertIn("editMessageText", [m for m, _ in sent_tg])

        # 3) cmd_manual_reply extracts @handle + og:description from URL without numeric ID
        html_resp = mock.MagicMock(ok=True, headers={"content-type": "text/html; charset=utf-8"},
                                   text='<html><meta property="og:description" content="5 Likes, 1 Replies: Курстыққа жоспар құру қиын боп тұр"></html>')
        with mock.patch.object(bot.requests, "get", return_value=html_resp), \
             mock.patch.object(bot, "claude", return_value="Алдымен 3 тараудың жоспарын жасап алыңыз"), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t):
            res = bot.cmd_manual_reply(post_ref="https://www.threads.com/@stud_help/post/DAbc123", send=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["username"], "stud_help")
        self.assertEqual(res["text"], "Курстыққа жоспар құру қиын боп тұр")

    def test_media_stickers_gifs_and_matched_cards(self):
        from PIL import Image
        import io as _io

        # 1) Animated GIF + transparent RGBA sticker normalization -> multi-frame RGB JPEGs
        f1 = Image.new("RGBA", (64, 64), (20, 20, 20, 0))
        f2 = Image.new("RGBA", (64, 64), (200, 40, 40, 255))
        f3 = Image.new("RGBA", (64, 64), (40, 200, 40, 255))
        gif_buf = _io.BytesIO()
        f1.save(gif_buf, format="GIF", save_all=True, append_images=[f2, f3], loop=0)
        gif_raw = gif_buf.getvalue()

        with mock.patch.object(bot.requests, "get", return_value=mock.MagicMock(content=gif_raw)):
            blocks, note = bot.media_blocks({"media_type": "GIF", "gif_url": "https://cdn.example/reaction.gif"})
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0]["source"]["media_type"], "image/jpeg")
        self.assertIn("СТИКЕР / GIF", note)

        # Thumbnail fallback when primary media download fails
        png_buf = _io.BytesIO()
        Image.new("RGBA", (80, 80), (15, 53, 255, 180)).save(png_buf, format="PNG")
        png_raw = png_buf.getvalue()
        def fail_first(url, timeout=30):
            if "vid.mp4" in url:
                raise RuntimeError("timeout")
            return mock.MagicMock(content=png_raw)
        with mock.patch.object(bot.requests, "get", side_effect=fail_first):
            blocks_fb, note_fb = bot.media_blocks({"media_type": "VIDEO", "media_url": "https://cdn.example/vid.mp4", "thumbnail_url": "https://cdn.example/th.png"})
        self.assertEqual(len(blocks_fb), 1)
        self.assertIn("превью", note_fb)

        # 2) Content-matched studio card layouts render crisp PNGs
        with tempfile.TemporaryDirectory() as tmp:
            id_list = bot.make_card("Диплом алдында тексер:\n1) Титул беті мен мазмұны\n2) Антиплагиат кемі 70%\n3) Әдебиет тізімі ГОСТ", out_dir=tmp, kind="пайдалы тізім")
            id_vs = bot.make_card("Кешке 22:00-де бәрін бітірем дейсің\nТаңғы 06:00-де әлі 1-бетте отырасың", out_dir=tmp, kind="студенттік әзіл")
            id_pov = bot.make_card("POV: ертең қорғау, ал презентация әлі ашылмаған", out_dir=tmp, kind="студенттік әзіл")
            id_prf = bot.make_card("Антиплагиат 38% → 79% кейін таза тапсырылды", out_dir=tmp, kind="кейс")
            for iid in (id_list, id_vs, id_pov, id_prf):
                self.assertTrue(iid and os.path.exists(os.path.join(tmp, iid + ".png")))

        # 3) /trends command sends self-learning summary via Telegram Bot
        sent_tr = []
        with mock.patch.object(admin, "_tg_api", side_effect=lambda t, m, p=None, timeout=15: sent_tr.append((m, p)) or {"ok": True}):
            admin.tg_handle_update({"message": {"chat": {"id": 999}, "text": "/trends"}}, "123:tok", "999")
        self.assertTrue(any(m == "sendMessage" and "Трендтер" in (p or {}).get("text", "") for m, p in sent_tr))

    def test_evolution_loops_mentions_reply_guards_and_tg_media(self):
        import evolve
        from PIL import Image
        import io as _io

        bot.cmd_db()
        now = int(bot.time.time())
        # 1) Shared cross-account brain + apply_evolved_weights
        evolve.share_win(bot.BASE, "esse.slaid.kz", "winner", "пайдалы тізім", "Презентация жасаудағы 5 өрескел қате", "3400 көрілім", 82.0)
        blk = evolve.shared_wins_block(bot.BASE, exclude_account="studentswork.kz")
        self.assertIn("Презентация жасаудағы 5 өрескел қате", blk)
        self.assertEqual(evolve.shared_wins_block(bot.BASE, exclude_account="esse.slaid.kz"), "")

        w_adj = evolve.apply_evolved_weights({"пайдалы тізім": 20, "қысқа вброс": 10}, lambda k, d=None: {"пайдалы тізім": 1.5, "қысқа вброс": 0.2})
        self.assertEqual(w_adj["пайдалы тізім"], 30.0)
        self.assertEqual(w_adj["қысқа вброс"], 5.5)  # clamped >= 0.55x

        # 2) Evergreen remix picks 14-45d winner once and marks it seen
        bot.db_exec("DELETE FROM posts")
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text, views, likes, replies, shares, stats_ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("old_win1", now - 20 * 86400, "пайдалы тізім", "антиплагиат", "Антиплагиаттан оңай өтудің тексерілген 5 әдісі туралы толық пост", 1800, 45, 12, 8, now))
        bot.kv_set("remixed_ids", "{}")
        rm = evolve.pick_evergreen_remix(bot.db_rows, bot.kv_get, bot.kv_set, for_carousel=True, now_ts=now)
        self.assertIsNotNone(rm)
        self.assertEqual(rm["id"], "old_win1")
        self.assertIsNone(evolve.pick_evergreen_remix(bot.db_rows, bot.kv_get, bot.kv_set, for_carousel=True, now_ts=now))

        # 3) Weekly evolution tunes weights and sends digest
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text, views, likes, replies, shares, stats_ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("wk_p1", now - 2 * 86400, "пайдалы тізім", "сессия", "Сессияға арналған 5 қадам", 900, 22, 6, 3, now))
        tg_msgs = []
        ev = evolve.weekly_evolve(
            bot.BASE, bot.MY_USERNAME, bot.PROFILE, bot.db_rows, bot.kv_get, bot.kv_set, bot.kb_add,
            lambda *_a, **_kw: json.dumps({"weights": {"пайдалы тізім": 1.4}, "insights": ["Тізімдер жоғары өтім береді"], "tg_report": "Апталық өсу есебі OK"}),
            lambda k, t, ttl=1: tg_msgs.append((k, t)) or True,
            bot.SCORE, force=True,
        )
        self.assertTrue(ev.get("evolved"))
        self.assertEqual(bot.kv_get("evolved_weights"), {"пайдалы тізім": 1.4})
        self.assertTrue(tg_msgs and "Апталық өсу есебі" in tg_msgs[0][1])

        # 4) cmd_reply: reverse=true, positive conversion learning, never blackhole guard()-empty, + @mentions
        convo = [
            {"id": "c_orig", "username": "stud1", "text": "ҚМЖ қаншадан?", "replied_to": {"id": "p_main"}},
            {"id": "c_mine", "username": bot.MY_USERNAME, "text": "Көлеміне қарай есептеледі, профильдегі WhatsApp-қа жазыңыз", "replied_to": {"id": "c_orig"}},
            {"id": "c_conv", "username": "stud1", "text": "Рахмет, ватсапқа жаздым!", "replied_to": {"id": "c_mine"}},
            {"id": "c_badguard", "username": "stud2", "text": "Эссе керек еді", "replied_to": {"id": "p_main"}},
        ]
        st = bot.load_state()
        st["replied"] = []; st["fails"] = {}; st["pending"] = {"c_conv": now - 60, "c_badguard": now - 60}
        bot.save_state(st)
        bot.kv_set("mentions_poll_ts", 0); bot.kv_set("mentions_api", "")
        conv_calls = []
        pub_calls = []
        def fake_g(path, **kw):
            if path == "me/threads":
                return {"data": [{"id": "p_main", "text": "Қызметтер", "timestamp": "2026-11-16T01:00:00+0000"}]}
            if path == "p_main/conversation":
                conv_calls.append(kw.get("reverse"))
                return {"data": convo}
            if path == "me/mentions":
                return {"data": [{"id": "m_1", "username": "friend_u", "text": f"@{bot.MY_USERNAME} мыналар жақсы жасайды"}]}
            return {"data": []}
        def fake_rev(txt, *_a):
            return "" if "Эссе керек еді" in str(_a) else txt
        with mock.patch.dict(os.environ, {"APPROVAL": "1"}), \
             mock.patch.object(bot, "g", side_effect=fake_g), \
             mock.patch.object(bot, "claude", return_value="Жақсы, менеджер бірден жауап береді 🤝"), \
             mock.patch.object(bot, "reviewed", side_effect=fake_rev), \
             mock.patch.object(bot, "publish", side_effect=lambda t, reply_to=None, **_kw: pub_calls.append((reply_to, t)) or f"p_{len(pub_calls)}"), \
             mock.patch.object(bot, "tg_alert"):
            bot.cmd_reply(dry=False)

        self.assertEqual(conv_calls, ["true"])
        # c_badguard was NOT marked replied when guard returned empty (queued retry instead); mention m_1 WAS answered!
        st_after = bot.load_state()
        self.assertNotIn("c_badguard", st_after["replied"])
        self.assertIn("c_badguard", st_after["pending"])
        self.assertIn("m_1", [c[0] for c in pub_calls])
        conv_kb = bot.db_rows("SELECT text FROM knowledge WHERE source='converted_dialogue'")
        self.assertTrue(conv_kb and "ҚМЖ қаншадан?" in conv_kb[0][0])

        # 5) cmd_post_media drafts Vision caption cleanly & Telegram URL link saves to trends via urlact:tr
        with tempfile.TemporaryDirectory() as tmp:
            img_p = os.path.join(tmp, "meme.png")
            Image.new("RGB", (200, 200), (240, 200, 40)).save(img_p)
            with mock.patch.object(bot, "claude", return_value="Студент түнгі 3-те слайд жасап отырған сәт 😅\nTAG: студент өмірі"), \
                 mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t):
                res_m = bot.cmd_post_media(img_p, send=False)
            self.assertTrue(res_m["ok"])
            self.assertIn("студент өмірі", res_m["tag"])

        sent_u = []
        html_r = mock.MagicMock(ok=True, headers={"content-type": "text/html"},
                                text='<meta property="og:description" content="12 Likes: Дипломды 1 аптада қалай бітірдім">')
        with mock.patch.object(bot.requests, "get", return_value=html_r), \
             mock.patch.object(bot, "claude", return_value="Құттықтаймыз! Нұсқаулық керек болса жаза сал"), \
             mock.patch.object(bot, "reviewed", side_effect=lambda t, *_a: t), \
             mock.patch.object(admin, "_tg_api", side_effect=lambda t, m, p=None, timeout=15: sent_u.append((m, p)) or {"ok": True}):
            admin.tg_handle_update({"message": {"chat": {"id": 999}, "text": "https://www.threads.com/@comp_best/post/DX999"}}, "123:tok", "999")
            cb_tr = sent_u[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            admin.tg_handle_update({"callback_query": {"id": "cqu", "data": cb_tr, "message": {"chat": {"id": 999}, "message_id": 77, "text": "preview"}}}, "123:tok", "999")
        self.assertTrue(bot.db_rows("SELECT 1 FROM competitors WHERE username='comp_best'"))


class TestOwnerContentRules(unittest.TestCase):
    """Owner's rules: no lists of tools everyone knows, short deep carousels, always tie back to our service."""

    def test_obvious_tool_list_rejected(self):
        post = ("Слайдты жасайтын құралдар 📌\n1) Canva — шаблон\n2) Unsplash — фото\n3) Flaticon — иконка\n"
                "4) Remove.bg — фон\n5) Google Scholar — дерек\n6) iLovePDF — PDF")
        probs = bot.owner_rule_problems(post, "пайдалы тізім")
        self.assertEqual(len(probs), 2)
        self.assertIn("canva", probs[0])

    def test_one_tool_with_our_service_passes(self):
        post = "Комиссия Canva шаблонын бірден таниды: бірдей шрифт, бірдей иконка. Қорғауға презентация керек болса, біз қолмен жинап береміз, WhatsApp профильде"
        self.assertEqual(bot.owner_rule_problems(post, "пайдалы тізім"), [])
        self.assertEqual(bot.owner_rule_problems("сессия жиза 😅", "студенттік әзіл"), [])

    def test_owner_rules_in_prompts(self):
        self.assertIn("ИЕСІНІҢ ТАЛАПТАРЫ", bot.system_prompt())
        for fmt in (accounts.STUDENTSWORK_FORMATS, accounts.ESSE_FORMATS, accounts.PEDAGOG_FORMATS):
            self.assertIn("біздің нақты", fmt["пайдалы тізім"])

    def test_wordy_carousel_slide_rejected(self):
        spec = {"post_text": "Диплом қорғау 📌", "topic": "диплом · кеңес", "slides": [
            {"kind": "cover", "kicker": "диплом", "title": "Қорғау [фишкасы]", "subtitle": "Комиссия не сұрайды"},
            {"kind": "text", "num": "01", "kicker": "қадам", "title": "Кіріспе [2 минут]", "body": " ".join(["сөз"] * 40)},
            {"kind": "text", "num": "02", "kicker": "қадам", "title": "Слайд [саны]", "bullets": ["12 слайд", "1 кесте", "1 график"]},
            {"kind": "text", "num": "03", "kicker": "қадам", "title": "Сұраққа [жауап]", "compare": {"bad": "жаттап алу", "good": "3 тезис дайындау"}},
            {"kind": "cta", "kicker": "үлгермесең", "title": "Бізге [жаз]", "body": "Дипломды қолмен жазып береміз", "caption": "WhatsApp профильде"},
        ]}
        probs = bot._car_text_problems(spec)
        self.assertTrue(any("слайд 2" in p for p in probs))
        self.assertFalse(any("слайд 3" in p for p in probs))
        spec["slides"][-1]["title"], spec["slides"][-1]["body"] = "Сәттілік [тілейміз]", "Сақтап ал"
        self.assertTrue(any("соңғы слайд" in p for p in bot._car_text_problems(spec)))


class TestMiniAppIOS(unittest.TestCase):
    def test_real_avatars_fonts_backdrop_and_build_stamp(self):
        for a in ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi", "doushenggenshin"):
            body = admin.avatar_bytes(a)
            self.assertTrue(body and body[:3] == b"\xff\xd8\xff", a)
        for f in admin.BRAND_FONTS:
            self.assertTrue(os.path.exists(os.path.join(admin.FONT_DIR, f)), f)
            self.assertIn("/fonts/" + f, admin.PAGE)
        b = admin.build_id()
        self.assertEqual(set(b), {"sha", "when", "ui"})
        for marker in ('class="bgfx"', 'id="miniBar"', "face(a)", '"doushenggenshin":{', "D.build"):
            self.assertIn(marker, admin.PAGE)
        with mock.patch.object(admin, "_av_fetch_threads", return_value=None) as fx:
            self.assertIsNone(admin.avatar_bytes("unknown_lead_x", lead=True))
            self.assertIsNone(admin.avatar_bytes("unknown_lead_x", lead=True))  # miss is cached, no second lookup
            self.assertEqual(fx.call_count, 1)


class TestGrowthPack(unittest.TestCase):
    def test_academic_calendar_now_and_soon(self):
        with mock.patch.object(bot, "is_biz", return_value=True), mock.patch.object(bot, "ACCOUNT", "studentswork.kz"):
            now_ctx = bot.academic_context(datetime.date(2026, 12, 1))
            self.assertIn("семестр соңы", now_ctx)
            soon = bot.academic_context(datetime.date(2026, 2, 20))
            self.assertIn("күннен кейін", soon)
            self.assertEqual(bot.academic_context(datetime.date(2026, 7, 20)), "")
        with mock.patch.object(bot, "is_biz", return_value=True), mock.patch.object(bot, "ACCOUNT", "pedagog_mektebi"):
            self.assertIn("аттестация", bot.academic_context(datetime.date(2026, 11, 2)))
        with mock.patch.object(bot, "is_biz", return_value=False):
            self.assertEqual(bot.academic_context(datetime.date(2026, 12, 1)), "")

    def test_hour_weights_report_and_plan(self):
        now = int(time.time())
        base = datetime.datetime.now(bot.ALMATY).replace(minute=5, second=0, microsecond=0)
        bot.db_exec("DELETE FROM posts WHERE id LIKE 'gp_%'")
        for i in range(12):
            h = 20 if i % 2 else 10
            ts = int((base - datetime.timedelta(days=1 + i)).replace(hour=h).timestamp())
            bot.db_exec("INSERT INTO posts(id, ts, kind, text, views, likes, replies, reposts, shares, quotes) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (f"gp_{i}", ts, "тренд-пост" if h == 20 else "карусель", f"Хук {i}\nмәтін", 3000 if h == 20 else 200, 30, 5, 1, 2, 0))
        w = bot.hour_weights()
        self.assertGreater(w[20], w[10])
        self.assertIn(20, bot.best_hours())
        txt = bot.weekly_report_text(now)
        self.assertIn("Апта қорытындысы", txt)
        self.assertIn("Үздік 3", txt)
        plan = bot.biz_day_plan(datetime.datetime.now(bot.ALMATY).replace(hour=8, minute=0))
        self.assertGreaterEqual(len(plan["slots"]), 2)
        with mock.patch.object(bot, "tg_enabled", return_value=False):
            self.assertFalse(bot.weekly_report_tick())
        bot.db_exec("DELETE FROM posts WHERE id LIKE 'gp_%'")


class TestClientMiniAppAndMemory(unittest.TestCase):
    def test_client_view_hides_errors_and_tech(self):
        p = admin.PAGE
        self.assertIn('["system","Баптау"]', p)
        self.assertIn("settingsView()", p)
        self.assertIn("if(!DEV)return settingsView();", p)
        self.assertIn("if(!DEV)return h;", p)            # no 403 / error alerts on overview
        self.assertIn('k==="system"&&errs&&DEV', p)      # no error badge on the dock
        self.assertIn('DEV?"Қате: "+t:"Сақталмады', p)   # no raw server errors in toasts
        self.assertNotIn("Жүйе\"]]", p)

    def test_memory_summary_counts_all_time(self):
        bot.db()
        old = int(bot.time.time()) - 400 * 86400
        bot.db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", ("mem_old", old, "тренд", "ескі пост"))
        try:
            m = admin.extras("studentswork.kz")["memory"]
            self.assertGreaterEqual(m["posts"], 1)
            self.assertLessEqual(m["since"], old)
            for k in ("leads", "replies", "knowledge", "volume", "offsite"):
                self.assertIn(k, m)
        finally:
            bot.db_exec("DELETE FROM posts WHERE id='mem_old'")

    def test_backup_roundtrip_restores_only_missing(self):
        import backup
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst, \
                mock.patch.dict(os.environ, {"DATA_DIR": src}):
            c = sqlite3.connect(os.path.join(src, "agent_acc1.db"))
            with c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("CREATE TABLE posts(id TEXT, ts INT)")
                c.execute("INSERT INTO posts VALUES('a', 1)")
            # keep the connection open: data still in WAL must be in the copy
            with open(os.path.join(src, "lessons_acc1.md"), "w") as f:
                f.write("урок")
            with open(os.path.join(src, "token_acc1.txt"), "w") as f:
                f.write("secret")
            blob, names = backup.build_archive()
            c.close()
            self.assertIn("agent_acc1.db", names)
            self.assertIn("lessons_acc1.md", names)
            self.assertNotIn("token_acc1.txt", names)  # tokens stay out by default

            with open(os.path.join(dst, "lessons_acc1.md"), "w") as f:
                f.write("жаңа")
            with mock.patch.dict(os.environ, {"DATA_DIR": dst}):
                got = backup.restore_archive(blob)
            self.assertEqual(got, ["agent_acc1.db"])
            with open(os.path.join(dst, "lessons_acc1.md")) as f:
                self.assertEqual(f.read(), "жаңа")  # existing file never overwritten
            r = sqlite3.connect(os.path.join(dst, "agent_acc1.db"))
            self.assertEqual(r.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)
            r.close()

    def test_restore_on_empty_disk_from_pinned_telegram_copy(self):
        import backup
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            sqlite3.connect(os.path.join(src, "agent_acc2.db")).execute("CREATE TABLE t(x)").connection.commit()
            with mock.patch.dict(os.environ, {"DATA_DIR": src}):
                blob, _ = backup.build_archive()

            class Resp:
                def __init__(self, j=None, content=b""): self._j, self.content, self.ok, self.status_code = j, content, True, 200
                def json(self): return self._j

            def post(url, json=None, **kw):
                if url.endswith("/getChat"):
                    return Resp({"ok": True, "result": {"pinned_message": {"document": {"file_name": "threads-agent-memory_x.tar.xz", "file_id": "F1"}}}})
                if url.endswith("/getFile"):
                    return Resp({"ok": True, "result": {"file_path": "docs/f.xz"}})
                return Resp({"ok": True})

            fake = mock.Mock(post=post, get=lambda url, **kw: Resp(content=blob))
            env = {"DATA_DIR": dst, "TG_BOT_TOKEN": "t", "TG_CHAT_ID": "1", "RAILWAY_ENVIRONMENT": "production", "RAILWAY_VOLUME_MOUNT_PATH": ""}
            with mock.patch.dict(os.environ, env), mock.patch.object(backup, "_req", return_value=fake):
                got = backup.restore_if_needed()
                self.assertEqual(got, ["agent_acc2.db"])
                meta = backup.read_meta()
                self.assertEqual(meta["volume"], "ephemeral")
                self.assertTrue(meta["warned_ephemeral"])
                self.assertEqual(backup.restore_if_needed(), [])  # disk has data now: nothing to do
                self.assertEqual(backup.read_meta()["boots"], 2)

    def test_volume_state(self):
        import backup
        with mock.patch.dict(os.environ, {"DATA_DIR": "/data", "RAILWAY_VOLUME_MOUNT_PATH": "/data", "RAILWAY_ENVIRONMENT": "p"}):
            self.assertEqual(backup.volume_state(), "volume")
        with mock.patch.dict(os.environ, {"DATA_DIR": "/data", "RAILWAY_VOLUME_MOUNT_PATH": "", "RAILWAY_ENVIRONMENT": "p"}):
            self.assertEqual(backup.volume_state(), "ephemeral")



class TestPostQualityPack(unittest.TestCase):
    """3 drafts + reader judge, real questions, hit sequels, weekday rubrics, real client cases."""

    def setUp(self):
        with bot.db() as c:
            for t in ("questions", "cases", "replies", "leads", "posts", "kv"):
                c.execute(f"DELETE FROM {t}")

    def _patches(self, fake_claude, state, extra=()):
        ps = [mock.patch("bot.claude", side_effect=fake_claude), mock.patch("bot.trend_log", return_value=[]),
              mock.patch("bot._pick_quote_target", return_value=None), mock.patch("bot.load_state", return_value=state),
              mock.patch("bot.save_state"), mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt),
              mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), *extra]
        for p_ in ps:
            p_.start()
        self.addCleanup(mock.patch.stopall)

    def test_judge_drafts_parsing_and_fallback(self):
        with mock.patch("bot.claude", return_value='{"scores":[4,9,6],"ranking":[2,3,1],"why":"бірінші жолы өткір"}'):
            order, why = bot.judge_drafts(["a" * 30, "b" * 30, "c" * 30], "пайдалы тізім", "диплом")
        self.assertEqual(order, [1, 2, 0]); self.assertIn("өткір", why)
        with mock.patch("bot.claude", return_value='{"scores":[3,8]}'):
            self.assertEqual(bot.judge_drafts(["a" * 30, "b" * 30])[0], [1, 0])
        with mock.patch("bot.claude", return_value="not json"):
            self.assertEqual(bot.judge_drafts(["a" * 30, "b" * 30])[0], [0, 1])
        self.assertEqual(bot.judge_drafts(["only"])[0], [0])

    def test_three_drafts_judge_pick_is_published(self):
        hooks = '{"hooks":["Дипломның кіріспесін 1 кеште жазудың жолы","Жетекші кіріспені үшінші рет қайтарды ма","Кіріспе 2 бет, бірақ 3 апта жазылады"],"best":"Дипломның кіріспесін 1 кеште жазудың жолы","why":"нақты"}'
        seen = []

        def fake_claude(system, user, *a, **k):
            if "оқырмансың" in system:
                self.assertIn("[3]", user)
                return '{"scores":[5,6,9],"ranking":[3,1,2],"why":"өзімді таныдым"}'
            if "JSON" in system:
                return hooks
            seen.append(user)
            n = "WIN" if "Кіріспе 2 бет" in user else ("A" if "1 кеште" in user else "B")
            return f"Нұсқа {n}: дипломның кіріспесі туралы нақты бір ой, жоспарды бірінші жаз, сосын мақсат пен міндет {n}. Уақыт жетпесе профильдегі WhatsApp-қа жаз\nTAG: диплом"

        self._patches(fake_claude, {"posts": [], "kinds": [], "post_ids": [], "followups": [], "bumps": []},
                      [mock.patch("bot.random.random", return_value=0.9), mock.patch("bot.random.choices", return_value=["кеңес қадамдар"])])
        body = bot.make_post_biz(role="trend")
        self.assertEqual(len(seen), 3)
        self.assertEqual(sum("Бірінші жол хукы" in u for u in seen), 3)
        self.assertEqual(len({u.split("Бұрыш/хук:")[1][:60] for u in seen}), 3)   # three different hooks
        self.assertIn("Нұсқа WIN:", body)                             # the reader's #3 pick, not the first draft
        self.assertEqual(bot.LAST_META["drafts"], 3)

    def test_real_questions_harvest_pick_and_post(self):
        now = int(time.time())
        bot.db_exec("INSERT INTO replies(id, ts, post_id, username, comment) VALUES(?,?,?,?,?)",
                    ("r1", now - 3600, "p1", "aru_01", "@aru курсовойды 3 күнде үлгеремін бе реально?"))
        bot.db_exec("INSERT INTO replies(id, ts, post_id, username, comment) VALUES(?,?,?,?,?)", ("r2", now - 3000, "p1", "x", "сколько стоит?"))
        bot.db_exec("INSERT INTO replies(id, ts, post_id, username, comment) VALUES(?,?,?,?,?)", ("r3", now - 2000, "p1", "y", "жақсы пост"))
        bot.db_exec("INSERT INTO replies(id, ts, post_id, username, comment) VALUES(?,?,?,?,?)", ("r4", now - 1000, "p1", bot.MY_USERNAME, "иә, қалай көмектесеміз?"))
        bot.db_exec("INSERT INTO leads(post_id, ts, username, text, relevant) VALUES(?,?,?,?,?)",
                    ("L1", now - 500, "st", "антиплагиатты қалай көтеремін, 40% шықты, +7 701 123 45 67", 1))
        self.assertEqual(bot.harvest_questions(), 2)
        self.assertEqual(bot.harvest_questions(), 0)                 # idempotent
        texts = [r[0] for r in bot.db_rows("SELECT text FROM questions")]
        self.assertTrue(all("@" not in t and "701" not in t for t in texts))
        q = bot.pick_real_question([])
        self.assertEqual(q["id"], "l:L1")

        seen = []

        def fake_claude(system, user, *a, **k):
            if "JSON" in system:
                return '{"ranking":[1]}'
            seen.append(user)
            return "антиплагиатты қалай көтеремін, 40% шықты дейсің ғой. Бізде 2 күн кетеді, сендер ше\nTAG: антиплагиат"

        self._patches(fake_claude, {"posts": [], "kinds": [], "post_ids": [], "followups": [], "bumps": []},
                      [mock.patch("bot.random.random", return_value=0.9), mock.patch("bot.random.choices", return_value=[bot.Q_FORMAT]),
                       mock.patch("bot.g", side_effect=RuntimeError("offline")), mock.patch("bot.publish", return_value="NEWQ1"),
                       mock.patch("bot.want_image", return_value=False), mock.patch("bot.humanize", side_effect=lambda t: t)])
        bot.cmd_post(delay=False, role="trend")
        self.assertIn("НАҚТЫ АУДИТОРИЯ СҰРАҒЫ", seen[0])
        self.assertIn("антиплагиатты қалай көтеремін", seen[0])
        self.assertNotIn("Бірінші жол хукы", seen[0])                # the question itself is the hook
        self.assertEqual(bot.db_rows("SELECT used_post FROM questions WHERE id='l:L1'")[0][0], "NEWQ1")

    def test_hit_sequel_detection_and_quote(self):
        now = int(time.time())
        for i in range(10):
            bot.db_exec("INSERT INTO posts(id, ts, kind, text, views, likes, replies, stats_ts) VALUES(?,?,?,?,?,?,?,?)",
                        (f"base{i}", now - (3 + i) * 86400, "пайдалы тізім", "base", 200, 5, 1, now))
        bot.db_exec("INSERT INTO posts(id, ts, kind, text, views, likes, replies, stats_ts) VALUES(?,?,?,?,?,?,?,?)",
                    ("HIT1", now - 26 * 3600, "мини-оқиға", "Түнгі 3-те курстық, куратор онлайн", 1500, 60, 20, now))
        bot.db_exec("INSERT INTO posts(id, ts, kind, text, views, likes, replies, stats_ts) VALUES(?,?,?,?,?,?,?,?)",
                    ("FRESH", now - 3 * 3600, "мини-оқиға", "too fresh", 3000, 90, 30, now))
        bot.db_exec("INSERT INTO replies(id, ts, post_id, username, comment) VALUES(?,?,?,?,?)",
                    ("c1", now - 20 * 3600, "HIT1", "aa", "ал куратор түнде жазса не істейсің?"))
        hit = bot.find_hit_for_sequel()
        self.assertEqual(hit["id"], "HIT1"); self.assertGreaterEqual(hit["ratio"], bot.HIT_X)
        self.assertEqual(bot.top_comments("HIT1"), ["ал куратор түнде жазса не істейсің?"])

        seen = []

        def fake_claude(system, user, *a, **k):
            if "оқырмансың" in system:
                return '{"ranking":[2,1,3]}'
            if "JSON" in system:
                return '{"hooks":["Куратор түнгі 3-те онлайн болса","Курстықтың 2-бөлімі: куратор жауап берді","Түнгі хабарламаға жауап берудің ережесі"],"best":"Куратор түнгі 3-те онлайн болса"}'
            seen.append(user)
            return f"Кеше куратор туралы жаздық, сендер сұрадыңдар: түнде жазса не істейміз. Жауап {len(seen)}\nTAG: студент өмірі"

        self._patches(fake_claude, {"posts": [], "kinds": [], "post_ids": [], "followups": [], "bumps": []}, [mock.patch("bot.random.random", return_value=0.9)])
        bot.make_post_biz(role="trend")
        self.assertEqual(bot.LAST_META["kind"], bot.SEQUEL_KIND)
        self.assertEqual(bot.LAST_META["quote_post_id"], "HIT1")
        self.assertEqual(bot.LAST_META["sequel_of"], "HIT1")
        self.assertIn("ХИТ ПОСТЫҢ", seen[0]); self.assertIn("куратор түнде жазса", seen[0])
        bot.kv_set("sequel_of_HIT1", "S1")
        self.assertIsNone(bot.find_hit_for_sequel())                 # one sequel per hit

    def test_rubrics_plan_and_prompt(self):
        mon = datetime.datetime(2026, 11, 16, 7, 0, tzinfo=bot.ALMATY)
        tue = mon + datetime.timedelta(days=1)
        self.assertEqual(bot.rubric_for(mon.date())["name"], "Сессия SOS")
        self.assertEqual(bot.rubric_for(mon.date())["format"], "SOS-тізім")
        self.assertIsNone(bot.rubric_for(tue.date()))
        with mock.patch.dict(os.environ, {"RUBRICS": "0"}):
            self.assertIsNone(bot.rubric_for(mon.date()))
        with mock.patch("bot.carousel_enabled", return_value=False), mock.patch("bot.time.time", return_value=mon.timestamp()):
            plan = bot.biz_day_plan(mon)
            self.assertEqual(list(plan["roles"].values()).count("rubric"), 1)
            self.assertEqual(list(plan["roles"].values()).count("service"), 1)
            self.assertNotIn("rubric", bot.biz_day_plan(tue)["roles"].values())

        seen = []

        def fake_claude(system, user, *a, **k):
            if "JSON" in system:
                return '{"ranking":[1]}'
            seen.append(user)
            return "🆘 Сессия SOS: рубежкаға 2 күн қалса, алдымен билеттерді 3 топқа бөл. Уақыт жетпесе профильдегі WhatsApp-қа жаз\nTAG: сессия"

        class FakeDT(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.datetime(2026, 11, 16, 13, 0, tzinfo=tz)

        self._patches(fake_claude, {"posts": [], "kinds": [], "post_ids": [], "followups": [], "bumps": []}, [mock.patch("bot.datetime.datetime", FakeDT)])
        bot.make_post_biz(role="rubric")
        self.assertEqual(bot.LAST_META["rubric"], "Сессия SOS")
        self.assertEqual(bot.LAST_META["kind"], "SOS-тізім")
        self.assertIn("АПТАЛЫҚ РУБРИКА «Сессия SOS»", seen[0])

    def test_cases_from_telegram_to_case_post(self):
        sent = []
        with mock.patch.object(admin, "_tg_api", side_effect=lambda t, m, p=None, timeout=15: sent.append((m, p)) or {"ok": True}):
            admin.tg_handle_update({"message": {"chat": {"id": 999}, "forward_date": 1, "text": "Айгерім: рахмет! дипломды 90 баллға қорғадым, 5 күнде жасап бердіңіздер +77011234567"}}, "123:tok", "999")
            m_, p_ = sent[-1]
            self.assertEqual(m_, "sendMessage"); self.assertIn("кейсі", p_["text"])
            cb = [b["callback_data"] for row in p_["reply_markup"]["inline_keyboard"] for b in row if b["callback_data"].startswith(f"case:{bot.ACCOUNT}:")][0]
            admin.tg_handle_update({"callback_query": {"id": "cqc", "data": cb, "message": {"chat": {"id": 999}, "message_id": 9, "text": "offer"}}}, "123:tok", "999")
            self.assertIn("кезегіне қосылды", sent[-1][1]["text"])
            admin.tg_handle_update({"message": {"chat": {"id": 999}, "text": "/case"}}, "123:tok", "999")
            self.assertIn("/case", sent[-1][1]["text"])
        row = bot.db_rows("SELECT id, text, status FROM cases")[0]
        self.assertEqual(row[2], "new"); self.assertNotIn("7701", row[1].replace(" ", ""))

        seen = []

        def fake_claude(system, user, *a, **k):
            if "JSON" in system:
                return '{"ranking":[1]}'
            seen.append(user)
            return "Бір студент дипломға 5 күн қалғанда жазды. Бірге жоспар құрдық, ол 90 баллға қорғады. WhatsApp арқылы жаз: studentswork.kz/order\nTAG: диплом"

        self._patches(fake_claude, {"posts": [], "kinds": [], "post_ids": [], "followups": [], "bumps": []})
        bot.make_post_biz(role="service")
        self.assertEqual(bot.LAST_META["kind"], bot.CASE_KIND)
        self.assertEqual(bot.LAST_META["case_id"], row[0])
        self.assertIn("НАҚТЫ КЕЙС", seen[0]); self.assertIn("90 баллға", seen[0])
        bot.db_exec("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", ("CASEP", int(time.time()), bot.CASE_KIND, "x"))
        bot.case_add("тағы бір кейс: курстық 95")
        self.assertIsNone(bot.pick_case())                           # at most one case post per CASE_MIN_GAP_DAYS



class TestOwnerWritingRules(unittest.TestCase):
    BAD = ("Сессияға санаулы апта қалды. Курстық жұмысты әлі бастамаған болсаң, оқы.\n\n"
           "Курстықты бір түнде жазу мүмкін емес. Тақырып бекіту, әдебиет жинау, жетекшіге көрсету, түзету.")

    def test_bare_kurstyq_is_banned(self):
        self.assertIn("Курстықты", bot.banned_hits(self.BAD))
        self.assertEqual(bot.banned_hits("Курстық жұмысты ерте баста"), [])

    def test_no_dot_at_line_end(self):
        out = bot.strip_line_dots(self.BAD)
        self.assertFalse(any(l.rstrip().endswith(".") for l in out.split("\n")))
        self.assertIn("қалды. Курстық", out)

    def test_fragment_list_and_length(self):
        self.assertTrue(bot.fragment_lists(self.BAD))
        self.assertFalse(bot.fragment_lists("• Тақырып, мақсат, міндет"))
        self.assertTrue(bot.owner_rule_problems("Ой. " * 100, "студент сұрағы"))
        self.assertFalse(bot.owner_rule_problems("Ой. " * 100, "пайдалы тізім")[:0])


class TestOwnerPostCommand(unittest.TestCase):
    """/post in Telegram: the agent itself writes the post the owner asked for."""

    def test_owner_role_uses_ask_and_meme_kind(self):
        seen = []

        def fake_claude(system, user, *args, **kwargs):
            if "JSON" in system:
                return '{"hooks":["Жетекші: қанша бет болды? Мен: титул дайын 😅"],"best":"Жетекші: қанша бет болды? Мен: титул дайын 😅","why":"жиза"}'
            seen.append(user)
            return "Жетекші: қанша бет болды\nМен: титул беті дайын 😅\nTAG: курстық жұмыс"

        state = {"posts": [], "kinds": [], "followed_topics": []}
        bot.OWNER_ASK["v"] = "мем, клиент әкелетін, курстық жұмыс"
        try:
            with mock.patch("bot.claude", side_effect=fake_claude), \
                 mock.patch("bot.trend_log", return_value=[]), \
                 mock.patch("bot.load_state", return_value=state), \
                 mock.patch("bot.save_state"), \
                 mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), \
                 mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
                 mock.patch("bot.judge_drafts", side_effect=lambda d, *a, **k: (list(range(len(d))), "")):
                body = bot.make_post_biz(role="owner")
        finally:
            bot.OWNER_ASK["v"] = ""
        self.assertTrue(body)
        self.assertEqual(bot.LAST_META["kind"], "студенттік әзіл")
        self.assertTrue(any("ИЕСІНІҢ ӨЗ ТАПСЫРМАСЫ" in u and "клиент әкелетін" in u for u in seen))

    def test_tg_post_command_starts_agent_draft(self):
        calls = []
        with mock.patch("admin._tg_api", side_effect=lambda tok, m, p=None, timeout=15: calls.append((m, p)) or {"ok": True, "result": {"message_id": 7}}), \
             mock.patch("admin.accounts", return_value=["studentswork.kz", "esse.slaid.kz"]), \
             mock.patch("admin.threading.Thread") as m_thr:
            admin.tg_handle_update({"message": {"chat": {"id": 5}, "text": "/post студентсворк мем клиент әкелетін"}}, "tok", "5")
            self.assertEqual(admin._owner_pick_acct("бірдеңе жаз"), "")
        self.assertTrue(m_thr.called)
        self.assertEqual(m_thr.call_args.kwargs["args"][3], "studentswork.kz")
        self.assertTrue(any(m == "sendMessage" and "агенті жазып жатыр" in p["text"] for m, p in calls))


class TestGrowthLevers(unittest.TestCase):
    """Admin growth levers: moments calendar, hot trend queue, weekly lead goal."""
    A = "studentswork.kz"

    def setUp(self):
        bot.db().close()

    def _ms(self):
        bot.db()
        return bot.moments_all()

    def test_moment_seeds_schedule_and_teachers_day(self):
        import growth
        ms = self._ms()
        titles = [m["title"] for m in ms]
        self.assertIn("Студенттер күні", titles)
        d17 = datetime.date(2026, 11, 17)
        self.assertEqual([(x["moment"]["title"], x["phase"]) for x in growth.campaign_today(ms, d17)], [("Студенттер күні", "day")])
        self.assertEqual(growth.campaign_today(ms, datetime.date(2026, 11, 13))[0]["phase"], "teaser")
        self.assertEqual(growth.campaign_today(ms, datetime.date(2026, 11, 15))[0]["phase"], "useful")
        self.assertEqual(growth._on_year("10-sun1", 2026), datetime.date(2026, 10, 4))     # Teachers' Day: 1st Sunday of October
        m = {"id": 1, "title": "Акция", "date": "2026-12-01", "offer": "-20%", "offer_days": 3, "lead_days": 4, "active": 1}
        self.assertEqual(growth.schedule(m, datetime.date(2026, 12, 1))["last"], datetime.date(2026, 12, 2))
        self.assertEqual(growth.active_offer([m], datetime.date(2026, 12, 3))["end"], datetime.date(2026, 12, 3))
        self.assertIsNone(growth.active_offer([m], datetime.date(2026, 12, 4)))
        done = {(ms[0]["id"], d17.isoformat(), "day")} if ms[0]["title"] == "Студенттер күні" else set()
        if done:
            self.assertEqual(growth.campaign_today(ms, d17, done), [])
        self.assertIn("Студенттер күні", bot.moments_context(datetime.date(2026, 11, 15)))

    def test_admin_moment_crud_and_growth_data(self):
        res = admin.act("/api/moment", {"acct": self.A, "op": "add", "title": "Қара жұма", "date": "2026-11-27", "yearly": False,
                                        "kind": "promo", "service": "курстық жұмыс", "offer": "курстыққа -20%, 3 күн", "offer_days": 3, "lead_days": 4})
        self.assertTrue(res["ok"])
        row = admin.q(self.A, "SELECT * FROM moments WHERE title='Қара жұма'")[0]
        self.assertEqual(row["date"], "2026-11-27")
        admin.act("/api/moment", {"acct": self.A, "op": "edit", "id": row["id"], "title": "Қара жұма", "date": "2026-11-27", "yearly": True,
                                  "kind": "promo", "offer": "курстыққа -20%", "offer_days": 3, "lead_days": 3})
        self.assertEqual(admin.q(self.A, "SELECT date FROM moments WHERE id=?", (row["id"],))[0]["date"], "11-27")
        with self.assertRaises(ValueError):
            admin.act("/api/moment", {"acct": self.A, "op": "add", "title": "Қате", "date": "2026-13-40"})
        g = admin.extras(self.A)["growth"]
        self.assertTrue(g["biz"])
        mm = next(m for m in g["moments"] if m["title"] == "Қара жұма")
        self.assertTrue(mm["phases"])
        admin.act("/api/moment", {"acct": self.A, "op": "toggle", "id": row["id"]})
        self.assertEqual(admin.q(self.A, "SELECT active FROM moments WHERE id=?", (row["id"],))[0]["active"], 0)
        admin.act("/api/moment", {"acct": self.A, "op": "del", "id": row["id"]})
        self.assertFalse(admin.q(self.A, "SELECT id FROM moments WHERE id=?", (row["id"],)))

    def test_moment_post_brief_and_log(self):
        import growth
        m = {"id": 777, "title": "Студенттер күні", "kind": "holiday", "date": "11-17", "service": "курстық жұмыс",
             "offer": "курстыққа -15%, 3 күн", "offer_days": 3, "lead_days": 4, "note": "", "active": 1}
        pick = {"moment": m, "phase": "day", "date": datetime.date(2026, 11, 17), "end": datetime.date(2026, 11, 19), "days_to": 0}
        seen = []

        def fake_claude(system, user, *a, **k):
            seen.append(user)
            return "Студенттер күні құтты болсын 🎉 бүгін курстыққа -15%\nWhatsApp арқылы жаз: studentswork.kz/order\nTAG: студенттер күні"

        state = {"posts": [], "kinds": [], "followed_topics": []}
        with mock.patch("bot.moment_today", return_value=pick), \
             mock.patch("bot.claude", side_effect=fake_claude), \
             mock.patch("bot.load_state", return_value=state), mock.patch("bot.save_state"), \
             mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.judge_drafts", side_effect=lambda d, *a, **k: (list(range(len(d))), "")):
            body = bot.make_post_biz(role="moment")
        self.assertTrue(body)
        self.assertEqual(bot.LAST_META["kind"], bot.MOMENT_KIND)
        self.assertTrue(any("МОМЕНТ-КАМПАНИЯ «Студенттер күні»" in u and "курстыққа -15%, 3 күн" in u for u in seen))
        self.assertIs(bot.MOMENT_PICK["v"], pick)
        # no campaign step today -> an ordinary organic post
        with mock.patch("bot.moment_today", return_value=None), mock.patch("bot.claude", side_effect=fake_claude), \
             mock.patch("bot.trend_log", return_value=[]), mock.patch("bot.find_hit_for_sequel", return_value=None), \
             mock.patch("bot.load_state", return_value=state), mock.patch("bot.save_state"), \
             mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
             mock.patch("bot.judge_drafts", side_effect=lambda d, *a, **k: (list(range(len(d))), "")):
            bot.make_post_biz(role="moment")
        self.assertNotEqual(bot.LAST_META["kind"], bot.MOMENT_KIND)
        for ph in ("teaser", "useful", "last"):
            kind, topic, brief = bot.moment_brief({**pick, "phase": ph, "days_to": 3}, "WA", "студент")
            self.assertIn(growth.PHASES[ph].lower(), topic)

    def test_day_plan_moment_slot_and_goal_mix(self):
        now = datetime.datetime(2026, 11, 17, 7, 0, tzinfo=bot.ALMATY)
        bot.kv_set("growth_goal", {"on": True, "weekly_leads": 10, "mix": {"trend": 40, "useful": 30, "sale": 30}, "auto": True})
        try:
            with mock.patch.dict(os.environ, {"POSTS_PER_DAY": "6", "CAROUSEL": "0"}), \
                 mock.patch("bot.moment_today", return_value={"phase": "day"}), mock.patch("bot.leads_7d", return_value=0):
                plan = bot.biz_day_plan(now)
            roles = list(plan["roles"].values())
            self.assertEqual(roles.count("moment"), 1)
            self.assertGreaterEqual(roles.count("service"), 2)            # lagging leads: more sale posts
            self.assertTrue(set(roles) <= {"trend", "useful", "service", "rubric", "moment"})
            with mock.patch("bot.leads_7d", return_value=0), mock.patch("bot.random.random", return_value=0.1):
                self.assertIn("КӨПІР", bot.goal_bridge_brief("студент", "WA"))
            with mock.patch("bot.leads_7d", return_value=30):
                self.assertEqual(bot.goal_bridge_brief("студент", "WA"), "")
            res = admin.act("/api/goal", {"acct": self.A, "on": True, "auto": False, "weekly_leads": 12, "mix": {"trend": 50, "useful": 25, "sale": 25}})
            self.assertEqual(res["goal"]["weekly_leads"], 12)
            g = admin.extras(self.A)["growth"]
            self.assertEqual(g["goal"]["mix"]["useful"], 25)
            self.assertIn(g["state"], ("behind", "slightly_behind", "on_track", "ahead"))
        finally:
            bot.kv_set("growth_goal", {"on": False})
        with mock.patch.dict(os.environ, {"POSTS_PER_DAY": "5", "CAROUSEL": "0"}), mock.patch("bot.moment_today", return_value=None):
            roles = list(bot.biz_day_plan(now)["roles"].values())
        self.assertEqual(roles.count("service"), 1)                       # goal off: the old mix
        self.assertNotIn("useful", roles)

    def test_hot_trend_queue_admin_tg_and_tick(self):
        res = admin.act("/api/trend_now", {"acct": self.A, "text": "«сессияға 3 күн қалды» мемі", "note": "курстыққа бұр"})
        self.assertTrue(res["ok"])
        rid = admin.q(self.A, "SELECT id FROM trend_queue ORDER BY id DESC LIMIT 1")[0]["id"]
        bot.db_exec("UPDATE trend_queue SET due_ts=? WHERE id=?", (int(time.time()) - 5, rid))
        bot.db_exec("UPDATE posts SET ts=ts-7200 WHERE ts>?", (int(time.time()) - 7200,))

        def fake_post(text=None, delay=True, role=None, *a, **k):
            self.assertEqual(role, "hot_trend")
            self.assertIn("сессияға", bot.HOT_TREND["v"]["text"])
            bot.db_exec("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", ("HOT1", int(time.time()), bot.HOT_KIND, "сессия мемі"))

        h = datetime.datetime.now(bot.ALMATY)
        day_time = 8 <= h.hour and not (h.hour == 23 and h.minute >= 40)
        with mock.patch("bot.cmd_post", side_effect=fake_post), mock.patch("bot.tg_alert"):
            bot.hot_trend_tick()
        row = admin.q(self.A, "SELECT * FROM trend_queue WHERE id=?", (rid,))[0]
        if day_time:
            self.assertEqual((row["status"], row["post_id"]), ("done", "HOT1"))
        else:
            self.assertEqual(row["status"], "pending")
            self.assertGreater(row["due_ts"], int(time.time()))           # night: moved to the morning
        admin.act("/api/trend_queue", {"acct": self.A, "op": "cancel", "id": rid})

        seen = []

        def fake_claude(system, user, *a, **k):
            seen.append(user)
            return "сессияға 3 күн қалды, ал мен әлі тақырыпты таңдап жүрмін 😭 курстығың дайын ба?\nTAG: сессия"

        bot.HOT_TREND["v"] = {"id": 1, "text": "сессия мемі", "link": "", "note": "", "src": ""}
        try:
            with mock.patch("bot.claude", side_effect=fake_claude), mock.patch("bot.load_state", return_value={"posts": [], "kinds": []}), \
                 mock.patch("bot.save_state"), mock.patch("bot.reviewed", side_effect=lambda txt, *_a: txt), \
                 mock.patch("bot.guard", side_effect=lambda txt, *_a: txt), \
                 mock.patch("bot.judge_drafts", side_effect=lambda d, *a, **k: (list(range(len(d))), "")):
                bot.make_post_biz(role="hot_trend")
        finally:
            bot.HOT_TREND["v"] = None
        self.assertEqual(bot.LAST_META["kind"], bot.HOT_KIND)
        self.assertTrue(any("ЖАҢА ТРЕНД" in u and "көпір" in u for u in seen))

        calls = []
        with mock.patch("admin._tg_api", side_effect=lambda tok, m, p=None, timeout=15: calls.append((m, p)) or {"ok": True}), \
             mock.patch("admin.accounts", return_value=[self.A]):
            admin.tg_handle_update({"message": {"chat": {"id": 5}, "text": "/hot студентсворк жаңа тренд: дедлайн мемі"}}, "tok", "5")
        self.assertTrue(any(m == "sendMessage" and "кезегіне қойылды" in p["text"] for m, p in calls))
        self.assertTrue(admin.q(self.A, "SELECT id FROM trend_queue WHERE source='tg' AND status='pending'"))


if __name__ == "__main__":
    unittest.main()
