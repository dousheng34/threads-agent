import json
import sqlite3
import time
import unittest

from agents import muse


class TestMuse(unittest.TestCase):
    def test_gate_rejects_old_templates(self):
        for t in (
            "«Слайдтар» — сенде қалай? Қай жері қиын екенін жазып кет — жауабын бірге табайық.",
            "«Слайдтар» дегенде бірден есіңе не түседі? Менікі — соңғы түнгі дедлайн. Сен де солай ма?",
            "«2-тоқсан ҚМЖ» десе, жексенбі кешкі дайындық бірден еске түседі ғой 😅 Сіздерде де солай ма?",
        ):
            self.assertTrue(muse.gate(t, "esse.slaid.kz"), t)

    def test_gate_accepts_human_post(self):
        t = "ChatGPT-ге ТЖБ жаздырсаңыз: 9 тапсырма, 45 минутқа сыймайды, екеуі реально магистратураның 🙃"
        self.assertEqual(muse.gate(t, "pedagog_mektebi"), [])

    def test_pedagog_informal_sen(self):
        self.assertTrue(muse.gate("Сабақта сен не істейсің, жазып кет", "pedagog_mektebi"))
        self.assertEqual(muse.gate("Сабақта сіз не істейсіз?", "pedagog_mektebi"), [])

    def test_extra_ban(self):
        self.assertTrue(muse.gate("Бүгін ерекше күн болды", "x", ["ерекше күн болды"]))

    def _db(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE posts(id TEXT, ts INTEGER, kind TEXT, topic TEXT, text TEXT, views INTEGER, likes INTEGER,"
                    " replies INTEGER, reposts INTEGER, quotes INTEGER, shares INTEGER, deleted INTEGER DEFAULT 0)")
        now = int(time.time())
        con.execute("INSERT INTO posts VALUES('1',?, 'a','', '«СӨЖ» — сенде қалай? жазып кет — жауабын бірге табайық.',100,1,0,0,0,0,0)", (now - 100,))
        con.execute("INSERT INTO posts VALUES('2',?, 'b','', 'Ашық сабақ десе, түнге дейін слайд жинайтын кез бәрімізде бар ғой 😅',5000,50,2,3,0,60,0)", (now - 200,))
        con.commit()
        return lambda sql, args=(): con.execute(sql, args).fetchall()

    def test_audit_and_run_daily(self):
        rows = self._db()
        rep = muse.audit_week(rows)
        self.assertEqual(rep["n"], 2)
        self.assertEqual(rep["template_posts"], 1)
        self.assertEqual(rep["best"][0]["views"], 5000)
        store = {}
        out = muse.run_daily("esse.slaid.kz", rows, lambda k, d=None: store.get(k, d), store.__setitem__,
                             lambda s, u, m: json.dumps({"rules": ["r1", "r2"], "ban": ["бірге табайық"]}),
                             tg_alert=None)
        self.assertEqual(out["rules"], ["r1", "r2"])
        self.assertIn("бірге табайық", muse.ban_list(lambda k, d=None: store.get(k, d)))
        self.assertIn("MUSE", muse.muse_block(lambda k, d=None: store.get(k, d)))
        again = muse.run_daily("esse.slaid.kz", rows, lambda k, d=None: store.get(k, d), store.__setitem__, lambda *a: "")
        self.assertTrue(again.get("skipped"))

    def test_claude_failure_falls_back_to_baseline(self):
        rows = self._db()
        store = {}

        def boom(*a):
            raise RuntimeError("capped")
        out = muse.run_daily("pedagog_mektebi", rows, lambda k, d=None: store.get(k, d), store.__setitem__, boom)
        self.assertTrue(out["rules"])


if __name__ == "__main__":
    unittest.main()
