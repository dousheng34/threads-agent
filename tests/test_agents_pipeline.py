"""Unit tests for the 4-agent + Chief Admin Gatekeeper pipeline."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents import (
    visual_agent, copy_agent, editor_agent, admin_gatekeeper,
    competitor_analyst, trend_scout, lead_manager,
)
import office_3d


class TestAgentsPipeline(unittest.TestCase):
    def test_copy_editor_revision_loop_catches_cliche_and_price(self):
        attempts = []

        def fake_copywriter(feedback: str) -> str:
            attempts.append(feedback)
            if not feedback:
                return "Қорытындылай келе, презентация бағасы 5000 тг."
            return "Дайын шаблонсыз, әр слайдты қолмен жинаймыз — тапсырыс профильдегі WhatsApp сілтемесінде"

        c_pkg, verdict = copy_agent.write_with_review(
            "esse.slaid.kz",
            fake_copywriter,
            editor_agent.review,
            kind="қызмет туралы",
            topic="Презентация",
            max_revisions=2,
        )
        self.assertEqual(len(attempts), 2)
        self.assertEqual(c_pkg["revisions"], 1)
        self.assertEqual(verdict["status"], "PASS")
        self.assertFalse(c_pkg["text"].endswith("."))

    def test_editor_rejects_phone_number(self):
        verdict = editor_agent.review(
            "studentswork.kz",
            {"text": "Тапсырыс үшін +7 747 934 4081 нөміріне жаз"},
        )
        self.assertEqual(verdict["status"], "REJECT")
        self.assertTrue(any("телефон" in i for i in verdict["issues"]))

    def test_full_end_to_end_admin_auto_pipeline_with_sqlite_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            conn = sqlite3.connect(db_path)

            def db_exec(sql, params=()):
                conn.execute(sql, params)
                conn.commit()

            def db_rows(sql, params=()):
                return conn.execute(sql, params).fetchall()

            # 1. Visual Agent renders 6-slide handmade PC carousel
            v_pkg = visual_agent.prepare_carousel("esse.slaid.kz", tmp, seed=11)
            self.assertEqual(v_pkg["agent"], "visual_agent")
            self.assertEqual(len(v_pkg["ids"]), 6)

            # 2. Copywriter Agent polishes caption
            c_pkg = copy_agent.polish_carousel_caption(
                "esse.slaid.kz",
                v_pkg["spec"]["post_text"],
                topic=v_pkg["spec"]["topic"],
            )
            self.assertEqual(c_pkg["agent"], "copy_agent")

            # 3. Editor Agent audits both copy and visual files
            verdict = editor_agent.review("esse.slaid.kz", c_pkg, visual_pkg=v_pkg)
            self.assertEqual(verdict["status"], "PASS")
            self.assertGreaterEqual(verdict["score"], 90)

            # 4. Chief Admin Gatekeeper (auto mode) approves and publishes
            published_calls = []

            def fake_publish(cp, vp):
                published_calls.append((cp["text"], len(vp["ids"])))
                return "post_123456"

            decision = admin_gatekeeper.review_and_publish(
                account="esse.slaid.kz",
                copy_pkg=c_pkg,
                visual_pkg=v_pkg,
                editor_verdict=verdict,
                publish_fn=fake_publish,
                limit_check_fn=lambda: None,
                db_exec_fn=db_exec,
            )
            self.assertTrue(decision["ok"])
            self.assertEqual(decision["decision"], "PUBLISHED_AUTO")
            self.assertEqual(decision["post_id"], "post_123456")
            self.assertEqual(len(published_calls), 1)

            # 5. Chief Admin blocks rejected copy and never calls publish_fn
            bad_verdict = editor_agent.review("esse.slaid.kz", {"text": "3000 тг"})
            blocked = admin_gatekeeper.review_and_publish(
                account="esse.slaid.kz",
                copy_pkg={"text": "3000 тг"},
                editor_verdict=bad_verdict,
                publish_fn=fake_publish,
                db_exec_fn=db_exec,
            )
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["decision"], "REJECTED_BY_EDITOR")
            self.assertEqual(len(published_calls), 1)

            summary = admin_gatekeeper.pipeline_summary(db_rows, 24)
            self.assertEqual(summary["total"], 2)
            self.assertEqual(summary["published"], 1)
            self.assertEqual(summary["rejected"], 1)
            conn.close()

    def test_competitor_analyst_trend_scout_lead_manager_and_8_agent_office(self):
        # 1. Competitor Analyst extracts style patterns cleanly
        style = competitor_analyst.analyze_posts_style([
            {"username": "mokumin444", "text": "Студенттер!! Мына презентацияларға қараңыздаршы 😻\nВатсап профильде", "likes": 45},
            {"username": "mokumin444", "text": "Сессияға слайд керек пе?", "likes": 22},
        ])
        self.assertEqual(style["count"], 2)
        self.assertGreater(style["cta_rate"], 0.4)
        self.assertTrue(len(style["rules"]) >= 2)

        # 2. Lead Manager detects HOT vs WARM vs COLD intent
        self.assertEqual(lead_manager.classify_intent("Бағасы қанша? Презентация керек еді"), "HOT")
        self.assertEqual(lead_manager.classify_intent("Диплом қорғау қиын екен"), "WARM")
        self.assertEqual(lead_manager.classify_intent("Керемет пост рахмет"), "COLD")

        # 3. Trend Scout collects cleanly even on empty DB
        tr = trend_scout.collect_trends(None, account="esse.slaid.kz")
        self.assertEqual(tr["agent"], "trend_scout")

        # 4. 3D Office API exposes all 8 agents + intel block
        st = office_3d.collect_office_state(Path(__file__).resolve().parent.parent)
        self.assertTrue(st["ok"])
        self.assertEqual(len(st["agents"]), 8)
        self.assertIn("mokumin444", st["intel"]["competitors"])

    def test_live_kz_trend_safety_and_heartbeat_unwrapping(self):
        # Unsafe crime/accident/minor/leak trends must be blocked
        self.assertFalse(trend_scout._is_safe_trend("Пьяный мужчина насмерть сбил супругу в Акмолинской области"))
        self.assertFalse(trend_scout._is_safe_trend("Слив несовершеннолетних в сети"))
        self.assertTrue(trend_scout._is_safe_trend("3 желтоқсанда бәрі худи күтеді"))

        # Verify idea_topic reading + live_ag_* unwrapping + no legacy 'GPT/Gamma-сыз қолмен' leaks
        import accounts
        self.assertNotIn("GPT/Gamma-сыз", accounts.ESSE_FORMATS["қызмет-креатив"])
        self.assertNotIn("GPT/Gamma-сыз", accounts.ESSE_FORMATS["қызмет туралы"])

        import json, time
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = Path(tmp) / "agent_esse.slaid.kz.db"
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
                conn.execute("CREATE TABLE trends(id INTEGER PRIMARY KEY, ts INTEGER, day TEXT, session TEXT, trend TEXT, example TEXT, why TEXT, idea_format TEXT, idea_topic TEXT, used_post TEXT, tag TEXT)")
                now_i = int(time.time())
                conn.execute("INSERT INTO kv(k,v) VALUES(?,?)", ("live_ag_scout", json.dumps(json.dumps({"ts": now_i, "agent": "scout", "account": "esse.slaid.kz", "action": "Google Trends KZ", "target": "copy"}))))
                conn.execute("INSERT INTO trends(ts, day, session, trend, example, why, idea_format, idea_topic, used_post, tag) VALUES(?,?,?,?,?,?,?,?,?,?)", (now_i, "2026-12-03", "gnews_kz_edu", "Антиплагиат және ЖИ", "Студенттер антиплагиат тексерісінен өтуде", "why", "пайдалы тізім", "Антиплагиат және жетекші", "", "білім"))
                conn.commit()
                tr = trend_scout.collect_trends(lambda s, p=(): conn.execute(s, p).fetchall(), "esse.slaid.kz")
                self.assertEqual(tr["unused_trends"], 1)
                self.assertEqual(tr["top_angle"], "Антиплагиат және жетекші")
            finally:
                conn.close()

            st = office_3d.collect_office_state(tmp, ["esse.slaid.kz"])
            scout_ag = next(a for a in st["agents"] if a["id"] == "scout")
            self.assertEqual(scout_ag["hb_ts"], now_i)
            self.assertEqual(scout_ag["bubble"], "Google Trends KZ")


if __name__ == "__main__":
    unittest.main()
