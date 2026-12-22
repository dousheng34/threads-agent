"""Tests for v5 upgrades:
  1. Real portfolio (21 works) & reviews (11 quotes) grounding + SEED_VER == 6.
  2. Portfolio service photo (1/day cap) + raised portfolio carousel ratio.
  3. Soft self-reply CTA on clean useful posts (max 2/day).
  4. RLHF feedback cards, dpact:rwr/rwp, pfb:lead/bad_robot, /lead command, post_feedback_block().
  5. Pedagog competitor watchlist isolation & lead-boosted rank_own_hooks().
"""
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="v5_upgrades_")
os.environ["DATA_DIR"] = _TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import admin  # noqa: E402
import bot  # noqa: E402
import quality_gate as qg  # noqa: E402
from agents import competitor_analyst, knowledge_hub  # noqa: E402


class TestRealPortfolioAndReviews(unittest.TestCase):
    def test_manifest_quotes_and_08_notebook_isolation(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "assets", "portfolio", "manifest.json"), encoding="utf-8") as f:
            mf = json.load(f)
        revs = mf.get("reviews") or []
        self.assertEqual(len(revs), 11)
        for r in revs:
            self.assertTrue((r.get("quote") or "").strip(), f"Missing quote on {r.get('id')}")
            self.assertTrue((r.get("theme") or "").strip(), f"Missing theme on {r.get('id')}")

        nb_08 = os.path.join(root, "knowledge_notebooks", "08_real_portfolio_and_reviews.md")
        parsed = knowledge_hub.parse_notebook_file(nb_08)
        self.assertGreaterEqual(len(parsed), 30)

        for acct in ("esse.slaid.kz", "pedagog_mektebi", "studentswork.kz"):
            scoped = [
                it for it in parsed
                if knowledge_hub._scope_matches(it["scope"], acct)
            ]
            safe = [
                it for it in scoped
                if knowledge_hub._entry_safe_for_account(it["text"], acct)
            ]
            self.assertEqual(len(safe), len(scoped), f"Isolation dropped entries for {acct}")
            if acct == "pedagog_mektebi":
                self.assertGreaterEqual(len(safe), 12)
            else:
                self.assertGreaterEqual(len(safe), 25)

        self.assertEqual(bot.SEED_VER, 6)


class TestServicePortfolioPhotoAndSelfReply(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = bot.DB_FILE
        self._old_img_dir = bot.IMG_DIR
        self._old_state = bot.STATE_FILE
        bot.DB_FILE = os.path.join(self._tmp.name, "test.db")
        bot.IMG_DIR = os.path.join(self._tmp.name, "img")
        bot.STATE_FILE = os.path.join(self._tmp.name, "state.json")
        os.makedirs(bot.IMG_DIR, exist_ok=True)
        bot.db().close()

    def tearDown(self):
        bot.DB_FILE = self._old_db
        bot.IMG_DIR = self._old_img_dir
        bot.STATE_FILE = self._old_state
        self._tmp.cleanup()

    def test_service_attaches_one_portfolio_photo_per_day_and_useful_queues_soft_cta(self):
        alerts = []
        with mock.patch.object(bot, "public_base", return_value="https://example.up.railway.app"), \
                mock.patch.object(bot, "publish_image", return_value="pid_srv_img") as m_img, \
                mock.patch.object(bot, "publish", return_value="pid_txt") as m_txt, \
                mock.patch.object(bot, "tg_alert", side_effect=lambda k, m, **kw: alerts.append((k, m, kw))), \
                mock.patch.object(bot, "plan_mark_posted"), \
                mock.patch.object(bot, "want_image", return_value=False), \
                mock.patch.dict(os.environ, {"AUTO_PORTFOLIO_WORKS": "1", "SERVICE_PORTFOLIO_PHOTO": "1", "SELF_REPLY_CTA": "1", "TG_POST_FEEDBACK_CARD": "1"}):
            # 1) First service post attaches real portfolio photo
            res1 = bot._publish_ready_post(
                "Клиент 2 жылдан бері тапсырыс береді, профильдегі WhatsApp-қа жаз",
                role="service",
                meta={"kind": "кейс", "topic": "отзыв"},
            )
            self.assertEqual(res1["published"], "pid_srv_img")
            self.assertEqual(m_img.call_count, 1)
            today_iso = datetime.datetime.now(bot.ALMATY).date().isoformat()
            self.assertEqual(bot.kv_get("service_pf_photo_done_" + today_iso), "pid_srv_img")
            self.assertTrue(any(k.startswith("pub_fb:") and "markup" in kw for k, _, kw in alerts))

            # 2) Second service post same day falls back to plain text (daily cap = 1)
            res2 = bot._publish_ready_post(
                "Дедлайн қысып тұрса studentswork.kz/order арқылы жаз",
                role="service",
                meta={"kind": "қызмет туралы", "topic": "дедлайн"},
            )
            self.assertEqual(res2["published"], "pid_txt")
            self.assertEqual(m_img.call_count, 1)
            self.assertEqual(m_txt.call_count, 1)

            # 3) Useful post with zero CTA schedules a soft self-reply CTA
            bot._publish_ready_post(
                "ҚМЖ-да саралау мен дескриптор сәйкес болмаса, тексерістен өтпейді",
                role="useful",
                meta={"kind": "пайдалы тізім", "topic": "ҚМЖ"},
            )
            st = bot.load_state()
            soft_ctas = [p for p in st.get("promises", []) if p.get("kind") == "soft_cta"]
            self.assertEqual(len(soft_ctas), 1)
            self.assertEqual(soft_ctas[0]["id"], "pid_txt")
            self.assertGreater(len(soft_ctas[0]["text"]), 20)

    def test_post_feedback_block_and_regen_reason(self):
        bot.db_exec("INSERT INTO posts(id, ts, kind, topic, text) VALUES('p1', 100, 'кейс', 't1', 'Клиент отзывы сәтті қорғады')")
        bot.db_exec("INSERT INTO post_feedback(post_id, ts, rating, note) VALUES('p1', 100, 2, '💰 Клиент/лид келді')")
        did = bot.db_insert("INSERT INTO draft_posts(ts, role, kind, topic, text, status) VALUES(100, 'useful', 'пайдалы тізім', 't', 'Бүгінгі таңда маңызды рөл атқарады', 'pending')")

        blk = bot.post_feedback_block()
        self.assertIn("ЛИД ӘКЕЛДІ", blk)

        with mock.patch.object(bot, "make_post", return_value="Жаңа тірі пост\nTAG: білім"):
            res = bot.cmd_regen_draft(did, reason="Роботша / табиғи емес стиль")
        self.assertTrue(res["ok"])
        blk2 = bot.post_feedback_block()
        self.assertIn("Роботша", blk2)
        anti = bot.db_rows("SELECT kind, text FROM knowledge WHERE kind='anti'")
        self.assertTrue(anti)


class TestAdminLeadCallbacksAndWatchlist(unittest.TestCase):
    def test_pfb_lead_dpact_rwr_and_lead_command(self):
        sent = []
        bot_calls = []
        with tempfile.TemporaryDirectory() as d:
            for a in ("esse.slaid.kz", "pedagog_mektebi"):
                c = sqlite3.connect(os.path.join(d, f"agent_{a}.db"))
                c.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
                c.execute("CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT, deleted INTEGER DEFAULT 0)")
                c.execute("CREATE TABLE knowledge(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, text TEXT, source TEXT, weight REAL DEFAULT 1, active INTEGER DEFAULT 1)")
                c.execute("CREATE TABLE post_feedback(post_id TEXT PRIMARY KEY, ts INTEGER, rating INTEGER, note TEXT)")
                c.execute("CREATE TABLE leads(post_id TEXT PRIMARY KEY, ts INTEGER, username TEXT, keyword TEXT, text TEXT, permalink TEXT, relevant INTEGER, lang TEXT, service TEXT, comment TEXT, comment_id TEXT, status TEXT)")
                c.execute("CREATE TABLE approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, comment_id TEXT, post_id TEXT, username TEXT, comment TEXT, answer TEXT, reason TEXT, status TEXT DEFAULT 'pending')")
                c.execute("INSERT INTO posts(id, ts, kind, topic, text) VALUES('post_999', 500, 'кейс', 'т', '2 жылдық клиент пікірі')")
                c.commit()
                c.close()

            with mock.patch.object(admin, "DATA", d), \
                    mock.patch.object(admin, "accounts", return_value=["esse.slaid.kz", "pedagog_mektebi"]), \
                    mock.patch.object(admin, "_tg_api", side_effect=lambda tok, meth, body=None, **k: sent.append((meth, body)) or {"ok": True}), \
                    mock.patch.object(admin, "_run_bot_json", side_effect=lambda acct, args, timeout=60: bot_calls.append((acct, args)) or {"ok": True, "role": "useful", "kind": "кеңес", "text": "Жаңартылды"}):
                # 1) Inline pfb:lead callback marks post as conversion lead (rating=2, weight=2.5)
                admin.tg_handle_update({
                    "callback_query": {
                        "id": "cq1",
                        "data": "pfb:lead:esse.slaid.kz:post_999",
                        "message": {"chat": {"id": 7578426218}, "message_id": 10, "text": "Пост"},
                    }
                }, "tok", "7578426218")
                fb = admin.q("esse.slaid.kz", "SELECT rating, note FROM post_feedback WHERE post_id='post_999'")
                self.assertEqual(fb[0]["rating"], 2)
                kb = admin.q("esse.slaid.kz", "SELECT weight, source FROM knowledge WHERE source LIKE 'owner 💰%'")
                self.assertEqual(kb[0]["weight"], 2.5)

                # 2) dpact:rwr sends --reason flag to regen_draft
                admin.tg_handle_update({
                    "callback_query": {
                        "id": "cq2",
                        "data": "dpact:rwr:esse.slaid.kz:12",
                        "message": {"chat": {"id": 7578426218}, "message_id": 11, "text": "Draft"},
                    }
                }, "tok", "7578426218")
                self.assertIn("--reason", bot_calls[-1][1])

                # 3) /lead command lists recent posts with buttons
                sent.clear()
                admin.tg_handle_update({"message": {"chat": {"id": 7578426218}, "text": "/lead"}}, "tok", "7578426218")
                self.assertTrue(any("Лид трекер" in ((b or {}).get("text") or "") for _, b in sent))

    def test_pedagog_watchlist_isolation_and_lead_boost(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE competitors(username TEXT PRIMARY KEY, note TEXT, added INTEGER)")
        con.execute("CREATE TABLE market_posts(id TEXT PRIMARY KEY, ts INTEGER, posted_ts INTEGER, username TEXT, text TEXT, permalink TEXT, likes INTEGER, replies INTEGER, reposts INTEGER, quotes INTEGER, views INTEGER, query TEXT, source TEXT, rank INTEGER, session TEXT)")
        con.execute("CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT, views INTEGER, likes INTEGER, replies INTEGER, deleted INTEGER DEFAULT 0)")
        con.execute("CREATE TABLE post_feedback(post_id TEXT PRIMARY KEY, ts INTEGER, rating INTEGER, note TEXT)")
        con.execute("INSERT INTO competitors VALUES('finally_diplom', 'legacy student', 1)")
        con.execute("INSERT INTO market_posts VALUES('m1', 100, 100, 'finally_diplom', 'Диплом 150к тез', '', 50, 0,0,0,0, '', '', 1, '')")
        con.execute("INSERT INTO market_posts VALUES('m2', 100, 100, 'zamza_metodika1', 'Ашық сабақта жиі кететін 4 қате?', '', 40, 0,0,0,0, '', '', 1, '')")
        now_i = int(datetime.datetime.now().timestamp())
        con.execute("INSERT INTO posts VALUES('own_low_lead', ?, 'кейс', 'т', 'Нақты кейс: 1 орын диплом', 100, 2, 1, 0)", (now_i,))
        con.execute("INSERT INTO posts VALUES('own_high_vanity', ?, 'әзіл', 'т', 'Жай лайк жинаған пост', 500, 30, 2, 0)", (now_i,))
        con.execute("INSERT INTO posts VALUES('own_rejected', ?, 'пост', 'т', 'Жаман роботша пост', 900, 50, 5, 0)", (now_i,))
        con.execute("INSERT INTO post_feedback VALUES('own_low_lead', ?, 2, 'лид')", (now_i,))
        con.execute("INSERT INTO post_feedback VALUES('own_rejected', ?, -1, 'роботша')", (now_i,))
        con.commit()

        rep = competitor_analyst.run_analysis(
            lambda sql, p=(): con.execute(sql, p).fetchall(),
            account="pedagog_mektebi",
        )
        self.assertNotIn("finally_diplom", rep["tracked"])
        self.assertIn("zamza_metodika1", rep["tracked"])
        self.assertIn("daryn.ustaz", rep["tracked"])
        self.assertEqual(rep["posts_analyzed"], 1)
        # Confirmed lead ranks #1 and rejected post is excluded
        hooks = [h["hook"] for h in rep["ab_top_hooks"]]
        self.assertEqual(hooks[0], "Нақты кейс: 1 орын диплом")
        self.assertNotIn("Жаман роботша пост", hooks)
        con.close()


if __name__ == "__main__":
    unittest.main()
