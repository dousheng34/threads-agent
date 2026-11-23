"""Unit tests for the 4-agent + Chief Admin Gatekeeper pipeline."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents import visual_agent, copy_agent, editor_agent, admin_gatekeeper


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


if __name__ == "__main__":
    unittest.main()
