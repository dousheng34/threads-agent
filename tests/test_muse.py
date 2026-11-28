import datetime
import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp()
os.environ.setdefault("DATA_DIR", _TMP)
os.environ.setdefault("THREADS_ACCOUNT", "studentswork.kz")

import bot  # noqa: E402
from agents import muse, trend_scout  # noqa: E402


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

    def test_build_lessons_falls_back_ban_to_repeated_openings(self):
        rep = {"n": 5, "repeated_openings": ["жасанды интеллект бүгін", "қмж мен сабақ", "қысқа"]}
        out = muse.build_lessons(
            rep,
            "esse.slaid.kz",
            lambda s, u, m: json.dumps({"rules": ["r1"], "ban": []}),
        )
        self.assertEqual(out["ban"], ["жасанды интеллект бүгін", "қмж мен сабақ"])

    def test_is_threads_rate_limit(self):
        self.assertTrue(bot._is_threads_rate_limit("Threads 403 on me/threads: There have been too many calls for this Threads profile"))
        self.assertTrue(bot._is_threads_rate_limit("Threads 429 rate limit"))
        self.assertTrue(bot._is_threads_rate_limit('{"error":{"code":613}}'))
        self.assertFalse(bot._is_threads_rate_limit("Threads 500: Internal Error"))
        self.assertFalse(bot._is_threads_rate_limit("Threads 404: Not Found"))

    def test_cmd_reply_rate_limit_circuit_breaker(self):
        now = time.time()
        fresh_ts = datetime.datetime.fromtimestamp(now - 300, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        kv_store = {}
        convo_calls = []
        me_calls = []

        def fake_kv_get(k, d=None):
            return kv_store.get(k, d)

        def fake_kv_set(k, v):
            kv_store[k] = v

        def fake_g(path, **kw):
            if path == "me/threads":
                me_calls.append(path)
                return {"data": [
                    {"id": "1001", "text": "p1", "timestamp": fresh_ts},
                    {"id": "1002", "text": "p2", "timestamp": fresh_ts},
                ]}
            convo_calls.append(path)
            raise RuntimeError('Threads 403 on 1001/conversation: {"error":{"message":"There have been too many calls for this Threads profile."}}')

        with mock.patch.object(bot, "g", side_effect=fake_g), \
                mock.patch.object(bot, "kv_get", side_effect=fake_kv_get), \
                mock.patch.object(bot, "kv_set", side_effect=fake_kv_set), \
                mock.patch.object(bot, "flush_approvals"), \
                mock.patch.object(bot, "poll_mentions") as pm, \
                mock.patch.object(bot, "log_event"), \
                mock.patch.object(bot, "load_state", return_value={"replied": [], "pending": {}, "reply_counts": {}, "people": {}}), \
                mock.patch.object(bot, "save_state"):
            bot.cmd_reply(dry=False)
            self.assertEqual(len(convo_calls), 1)
            self.assertGreater(int(kv_store.get("threads_rl_until", 0)), now + 800)
            pm.assert_not_called()
            # Second call during cooldown skips me/threads completely
            bot.cmd_reply(dry=False)
            self.assertEqual(len(me_calls), 1)

    def test_pick_quote_target_skips_ssr_synthetic_ids(self):
        fake_rows = [
            ("ssr_yelnaz_academ_DgIjajhiEoy", "yelnaz_academ", "A" * 40, 100, 10, "диплом"),
            ("1801234567890", "student_sapa", "B" * 40, 50, 5, "диплом"),
        ]
        with mock.patch.object(bot, "db_rows", return_value=fake_rows):
            picked = bot._pick_quote_target({"quoted_ids": []})
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "1801234567890")

    def test_pick_fresh_tools_excludes_recent(self):
        recent = [
            "1) Perplexity — сілтеме 2) NotebookLM — PDF 3) Napkin AI — схема 4) Diffit — мәтін",
        ]
        picked = muse.pick_fresh_tools("pedagog_mektebi", recent, n=4)
        self.assertEqual(len(picked), 4)
        names = [nm.lower() for nm, _ in picked]
        for used in ("perplexity", "notebooklm", "napkin", "diffit"):
            self.assertFalse(any(used in nm for nm in names), names)

    def test_gate_blocks_repeated_cliche_and_repeated_tools(self):
        recent = [
            "ChatGPT-ге мақала жаздырсаңыз, жоқ ғалымды дәлел ретінде келтіреді. Perplexity, NotebookLM қолданыңыз",
        ]
        cliche_draft = "Өмірде болмаған 3 ғалымды ChatGPT жазып береді, тексеріңіз"
        self.assertTrue(muse.gate(cliche_draft, "pedagog_mektebi", recent_posts=recent))

        tool_repeat_draft = "Сабаққа 2 құрал: Perplexity мен NotebookLM уақыт үнемдейді"
        self.assertTrue(muse.gate(tool_repeat_draft, "pedagog_mektebi", recent_posts=recent))

        fresh_draft = "Сабаққа 2 жаңа құрал: Curipod интерактив слайд жасайды, PhET Colorado тәжірибе көрсетеді"
        self.assertEqual(muse.gate(fresh_draft, "pedagog_mektebi", recent_posts=recent), [])

    def test_trend_scout_filters_boring_traffic(self):
        self.assertFalse(trend_scout._is_safe_trend("Саина разгрузится после ремонта дорог"))
        self.assertFalse(trend_scout._is_safe_trend("Прогноз погоды и гололед в Алматы"))
        self.assertTrue(trend_scout._is_safe_trend("Мұғалімдерге жаңа ЖИ платформасы іске қосылды"))


if __name__ == "__main__":
    unittest.main()
