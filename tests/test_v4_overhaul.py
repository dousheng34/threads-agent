"""Tests for v4 Source-Grounded 3+3 Studio Overhaul:
  1. knowledge_hub: 200+ NotebookLM entries, strict account isolation, zero-repeat rotation, TG text ingestion.
  2. trend_scout: purges legacy Google Trends/Tengrinews, blocks El Nino/Argentina/politicians, passes real edu/AI.
  3. quality_gate: catches dangling truncated word ('Бәріне бір'), blocks source leaks ('Google Trends'), safe trim.
  4. critic_agent: deterministic cringe + CTA enforcement + LLM critic >= 8 threshold.
  5. editorial_schedule: exact 3 useful/visual + 3 service/promo daily allocation across all 3 accounts.
  6. admin.py: /mode approval | auto & /add_source handling.
"""
import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="v4_overhaul_")
os.environ["DATA_DIR"] = _TMP
os.environ["THREADS_ACCOUNT"] = "studentswork.kz"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts  # noqa: E402
import admin  # noqa: E402
import editorial_schedule as es  # noqa: E402
import quality_gate as qg  # noqa: E402
from agents import critic_agent, knowledge_hub, trend_scout  # noqa: E402


class TestKnowledgeHub(unittest.TestCase):
    def test_notebooks_parse_and_isolate_accounts(self):
        import glob
        nb_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "knowledge_notebooks")
        total = sum(len(knowledge_hub.parse_notebook_file(p)) for p in glob.glob(os.path.join(nb_dir, "*.md")))
        self.assertGreaterEqual(total, 200)

        for acct in ("esse.slaid.kz", "pedagog_mektebi", "studentswork.kz"):
            entries = knowledge_hub.load_notebook_entries(acct)
            self.assertGreaterEqual(len(entries), 80, f"Too few entries for {acct}")
            for it in entries:
                txt = it["text"]
                if acct != "studentswork.kz":
                    self.assertNotRegex(txt, r"\d\s*(?:₸|тг|теңге)\b", f"Price leaked into {acct}: {txt[:80]}")
                    self.assertNotRegex(txt, r"84\s*000|studentswork\.kz", f"SW promo leaked into {acct}: {txt[:80]}")
                if acct != "pedagog_mektebi":
                    self.assertNotRegex(txt, r"\bepson\b|pedagog_mektebi", f"PM promo leaked into {acct}: {txt[:80]}")
                if acct == "esse.slaid.kz":
                    self.assertEqual(qg.gamma_recommendation(txt, acct), [], f"Gamma rec in esse: {txt[:80]}")

    def test_grounded_source_rotates_without_repeats_and_ingests_text(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE knowledge(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, text TEXT, source TEXT, weight REAL, active INTEGER)")
        store = {}

        def db_exec(sql, params=()):
            con.execute(sql, params)
            con.commit()

        def db_rows(sql, params=()):
            return con.execute(sql, params).fetchall()

        def kb_add(kind, text, source="", weight=1.0):
            if db_rows("SELECT 1 FROM knowledge WHERE text=?", (text[:1500],)):
                return False
            db_exec("INSERT INTO knowledge(ts, kind, text, source, weight, active) VALUES(1,?,?,?,?,1)", (kind, text[:1500], source, weight))
            return True

        n = knowledge_hub.seed_notebooks_to_db("esse.slaid.kz", kb_add)
        self.assertGreaterEqual(n, 80)

        seen_ids = []
        for _ in range(15):
            picked = knowledge_hub.pick_grounded_source(
                "esse.slaid.kz", "service", db_rows,
                lambda k, d=None: store.get(k, d), store.__setitem__,
                exclude_recent_n=25,
            )
            self.assertIsNotNone(picked)
            self.assertNotIn(picked["id"], seen_ids)
            seen_ids.append(picked["id"])

        added = knowledge_hub.ingest_text_source(
            "## Дәлелді факті\nҚазақстан ЖОО-ларында ГОСТ 7.32-2017 бойынша сол жақ жиек 30 мм болуы шарт.\n\n## Антиплагиат\nТүпнұсқалық пен ЖИ-үлесі бөлек тексеріледі.",
            "esse.slaid.kz", kb_add, source_name="notebooklm_test.md",
        )
        self.assertEqual(added, 2)
        con.close()


class TestTrendScoutHardFilter(unittest.TestCase):
    def test_blocks_weather_sports_politicians_and_purges_sqlite(self):
        bad_samples = [
            "Google Trends KZ: эль-ниньо",
            "сборная аргентины по футболу",
            "Аргентина құрамы трендте",
            "нұрлыбек нәлібаев",
            "курс доллара поднялся",
        ]
        for s in bad_samples:
            self.assertFalse(trend_scout.is_niche_relevant(s), f"Must reject: {s!r}")

        good_samples = [
            "Қазақстан мектептерінде мұғалімдерге ЖИ құралдары таныстырылды",
            "Студенттер дипломдық жұмыста антиплагиат тексерісінен қалай өтеді",
            "ҰБТ және грант конкурсы 2026 өзгерістері жарияланды",
        ]
        for s in good_samples:
            self.assertTrue(trend_scout.is_niche_relevant(s), f"Must accept: {s!r}")

        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE trends(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, day TEXT, session TEXT, trend TEXT, example TEXT, why TEXT, idea_format TEXT, idea_topic TEXT, used_post TEXT DEFAULT '', tag TEXT DEFAULT '')")
        con.execute("INSERT INTO trends(ts, day, session, trend, example, idea_topic) VALUES(1,'2026-12-03','google_trends_kz','эль-ниньо','Google Trends KZ: эль-ниньо','тренд эль-ниньо')")
        con.execute("INSERT INTO trends(ts, day, session, trend, example, idea_topic) VALUES(1,'2026-12-03','gnews_kz_edu','ҚМЖ жаңарту','Мектеп мұғалімдеріне ҚМЖ ережесі жаңарды','Білім жаңалығы')")
        con.commit()

        purged = trend_scout.purge_garbage_trends(
            lambda sql, p=(): con.execute(sql, p).fetchall(),
            lambda sql, p=(): (con.execute(sql, p), con.commit()),
        )
        self.assertEqual(purged, 1)
        left = [r[0] for r in con.execute("SELECT trend FROM trends").fetchall()]
        self.assertEqual(left, ["ҚМЖ жаңарту"])
        con.close()


class TestQualityGateAndCritic(unittest.TestCase):
    def test_catches_dangling_truncation_and_source_leaks(self):
        # Actual 2026-12-03 truncated live post on @pedagog_mektebi
        self.assertTrue(qg.looks_truncated("Комиссия қарайтын 6 пункттің 2-сі: саралау. Бәріне бір"))
        self.assertTrue(qg.hard_problems("Комиссия қарайтын 6 пункттің 2-сі: саралау. Бәріне бір", own_account="pedagog_mektebi"))

        # Actual 2026-12-03 leaked source on @esse.slaid.kz and @studentswork.kz
        for leak in (
            "Google Trends KZ-те «эль-ниньо» шығып тұр",
            "POV: Google Trends-те «нұрлыбек нәлібаев» шығып тұр",
        ):
            self.assertTrue(qg.source_leak(leak))
            self.assertTrue(qg.hard_problems(leak, own_account="esse.slaid.kz"))

        # trim_to_budget never chops mid-sentence words
        msg = "Бірінші сөйлем толық аяқталды.\n" + ("Өте ұзын артық ортаңғы сөздер " * 15) + "\nТапсырыс: https://esseslaid.kz/order"
        trimmed = qg.trim_to_budget(msg, 120)
        self.assertTrue(trimmed == "" or len(trimmed) <= 120)
        if trimmed:
            self.assertEqual(qg.looks_truncated(trimmed), [])

    def test_critic_agent_deterministic_and_llm_threshold(self):
        # Missing CTA on service post -> immediate deterministic reject
        res_no_cta = critic_agent.evaluate_draft(
            "Жетекші: Мәтіндегі [14] қай кітап?",
            account="studentswork.kz",
            role="service",
        )
        self.assertFalse(res_no_cta["ok"])

        # Forced non-niche metaphor -> reject
        res_cringe = critic_agent.evaluate_draft(
            "Аргентина құрамы трендте, ал біздің сабақта 3 минут қалады",
            account="pedagog_mektebi",
            role="useful",
        )
        self.assertFalse(res_cringe["ok"])

        # Score < 8 rejected by LLM critic; >= 8 accepted
        low = critic_agent.evaluate_draft(
            "ҚМЖ-да мақсат коды бағдарламаға сай болуы шарт — профильдегі WhatsApp-қа жазыңыз",
            account="pedagog_mektebi",
            role="service",
            claude_fn=lambda *a: json.dumps({"score": 5, "ok": False, "reason": "құрғақ", "fix": "нақты мысал қос"}),
        )
        self.assertFalse(low["ok"])
        high = critic_agent.evaluate_draft(
            "ҚМЖ-да мақсат кодын (7.2.1.4) бұйрыққа сай тексермесеңіз, комиссия бірден қайтарады. 100% авторлық жинау үшін профильдегі WhatsApp-қа жазыңыз",
            account="pedagog_mektebi",
            role="service",
            claude_fn=lambda *a: json.dumps({"score": 9, "ok": True, "reason": "нақты әрі пайдалы", "fix": ""}),
        )
        self.assertTrue(high["ok"])


class TestEditorial3Plus3AndAdmin(unittest.TestCase):
    def test_exact_3_useful_plus_3_service_on_carousel_day(self):
        day = datetime.date(2026, 12, 4)
        for acct in ("esse.slaid.kz", "pedagog_mektebi", "studentswork.kz"):
            times = es.plan_times(acct, day, accounts.PROFILES[acct])
            self.assertEqual(len(times), 6)
            text_slots, roles, car_t = es.assign_roles(acct, day, times, carousel=True, rubric=False)
            self.assertIsNotNone(car_t)
            total_useful = 1 + list(roles.values()).count("useful")  # carousel + useful slots
            total_service = list(roles.values()).count("service") + list(roles.values()).count("promo")
            self.assertEqual(total_useful, 3, (acct, roles))
            self.assertEqual(total_service, 3, (acct, roles))

    def test_admin_mode_command_and_approval_toggle(self):
        sent = []
        with tempfile.TemporaryDirectory() as d:
            for a in ("esse.slaid.kz", "pedagog_mektebi"):
                c = sqlite3.connect(os.path.join(d, f"agent_{a}.db"))
                c.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
                c.execute("CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT)")
                c.execute("CREATE TABLE replies(id TEXT PRIMARY KEY, ts INTEGER, post_id TEXT, username TEXT, comment TEXT, answer TEXT, reply_id TEXT)")
                c.execute("CREATE TABLE leads(post_id TEXT PRIMARY KEY, ts INTEGER, username TEXT, keyword TEXT, text TEXT, permalink TEXT, relevant INTEGER, lang TEXT, service TEXT, comment TEXT, comment_id TEXT, status TEXT)")
                c.execute("CREATE TABLE approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, comment_id TEXT, post_id TEXT, username TEXT, comment TEXT, answer TEXT, reason TEXT, status TEXT DEFAULT 'pending')")
                c.commit()
                c.close()
            with mock.patch.object(admin, "DATA", d), \
                    mock.patch.object(admin, "accounts", return_value=["esse.slaid.kz", "pedagog_mektebi"]), \
                    mock.patch.object(admin, "_tg_api", side_effect=lambda tok, meth, body=None, **k: sent.append((meth, body)) or {"ok": True}):
                admin.tg_handle_update({"message": {"chat": {"id": 7578426218}, "text": "/mode approval"}}, "tok", "7578426218")
                self.assertTrue(any("APPROVAL" in (b or {}).get("text", "") for _, b in sent))
                v = admin.q("esse.slaid.kz", "SELECT v FROM kv WHERE k='post_approval_mode'")[0]["v"]
                self.assertEqual(v, "1")


if __name__ == "__main__":
    unittest.main()
