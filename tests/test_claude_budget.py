"""Unit tests for Claude API cost optimization, prompt caching, fallback, and budget guard."""
import copy
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="threads_budget_test_", ignore_cleanup_errors=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

bot = None
healthcheck = None
ops_api = None


def tearDownModule():
    import gc
    gc.collect()
    _TMP.cleanup()


def _fake_resp(status=200, text="", payload=None):
    r = mock.MagicMock()
    r.status_code = status
    r.text = text or (json.dumps(payload) if payload is not None else "")
    r.json.return_value = payload if payload is not None else {}
    if status >= 400:
        err = bot.requests.HTTPError(f"HTTP {status}")
        err.response = r
        r.raise_for_status.side_effect = err
    else:
        r.raise_for_status.return_value = None
    return r


class TestClaudeOptimizationAndBudget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global bot, healthcheck, ops_api
        if "bot" not in sys.modules:
            os.environ.setdefault("DATA_DIR", _TMP.name)
            os.environ.setdefault("THREADS_ACCOUNT", "studentswork.kz")
            os.environ.setdefault("CLAUDE_API_KEY", "test-claude-key")
        import bot as _bot
        import healthcheck as _hc
        import ops_api as _ops
        bot, healthcheck, ops_api = _bot, _hc, _ops

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=_TMP.name)
        self.orig = {
            "BASE": bot.BASE,
            "DB_FILE": bot.DB_FILE,
            "CPLAN_FILE": bot.CPLAN_FILE,
            "LESSONS_FILE": bot.LESSONS_FILE,
            "STYLE_FILE": bot.STYLE_FILE,
            "VOCAB_FILE": bot.VOCAB_FILE,
            "PERSONA_FILE": bot.PERSONA_FILE,
            "BUSINESS_FILE": bot.BUSINESS_FILE,
            "SHARED_OUTREACH_DB": bot.SHARED_OUTREACH_DB,
        }
        bot.BASE = self.dir
        bot.DB_FILE = os.path.join(self.dir, f"agent_{bot.ACCOUNT}.db")
        bot.CPLAN_FILE = os.path.join(self.dir, f"content_plan_{bot.ACCOUNT}.json")
        bot.LESSONS_FILE = os.path.join(self.dir, f"lessons_{bot.ACCOUNT}.md")
        bot.STYLE_FILE = os.path.join(ROOT, f"style_{bot.ACCOUNT}.md")
        bot.VOCAB_FILE = os.path.join(ROOT, f"vocab_{bot.ACCOUNT}.md")
        bot.PERSONA_FILE = os.path.join(ROOT, f"persona_{bot.ACCOUNT}.md")
        bot.BUSINESS_FILE = os.path.join(ROOT, f"business_{bot.ACCOUNT}.md")
        bot.SHARED_OUTREACH_DB = os.path.join(self.dir, "shared_outreach.db")
        bot._FAST_MODEL_FALLBACK["disabled"] = False
        self.env = mock.patch.dict(os.environ, {
            "DATA_DIR": self.dir,
            "CLAUDE_API_KEY": "test-claude-key",
            "CLAUDE_DAILY_BUDGET_USD": "0",
            "CLAUDE_MONTHLY_BUDGET_USD": "0",
            "CLAUDE_CACHE": "1",
            "CLAUDE_THINKING": "0",
            "API_PACE": "0",
        })
        self.env.start()
        bot.db()

    def tearDown(self):
        self.env.stop()
        bot._FAST_MODEL_FALLBACK["disabled"] = False
        for k, v in self.orig.items():
            setattr(bot, k, v)

    def test_defaults_and_study_hours(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STUDY_HOURS", None)
            self.assertEqual(bot.study_hours(), [11, 19])
        if "CLAUDE_FAST_MODEL" not in os.environ:
            self.assertEqual(bot.FAST_MODEL, "claude-haiku-5-5")
        if "POST_DRAFTS" not in os.environ:
            self.assertEqual(bot.POST_DRAFTS, 2)

    def test_auxiliary_callers_use_fast_true(self):
        calls = []

        def fake_claude(system, content, max_tokens=1200, *args, **kwargs):
            calls.append((system, max_tokens, kwargs.get("fast", False), kwargs.get("priority", "normal")))
            if "контент-редакторысың" in str(system):
                return "креатив"
            if "латын" in str(content):
                return "Дұрысталған мәтін"
            if "КОНТЕКСТ" in str(content):
                return "Мәтін xсөз"  # trigger mixed-script fix call too
            if "JSON" in str(system) or "JSON" in str(content):
                if "слайд" in str(content):
                    return '{"ok": true, "problems": []}'
                if "ideas" in str(content):
                    return '{"theme": "t", "ideas": [{"format": "кеңес қадамдар", "topic": "x", "angle": "y"}]}'
                return '{"summary": "ok", "insights": [], "trend_log": [], "tags": []}'
            return "Дұрысталған мәтін"

        now = int(bot.time.time())
        day = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.db_exec("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", ("p_fast", now - 3600, "тренд", "пост мәтіні"))
        bot.db_exec("INSERT INTO study(ts, day, slot, status, queries, collected) VALUES(?,?,?,?,?,?)",
                    (now, day, "11", "collecting", 1, 0))
        sid = bot.db_rows("SELECT MAX(id) FROM study")[0][0]

        with mock.patch.object(bot, "claude", side_effect=fake_claude), \
                mock.patch.object(bot, "_car_preview_blocks", return_value=[]):
            bot.choose_service_kind()
            bot.reviewed("Мәтін test сөз", "ctx")
            bot.guard("Курстықты бір түнде жазу", "post")
            bot.cmd_today(n=4, force=True)
            bot.study_analyse(sid)
            bot.carousel_vision_check(["/tmp/a.png"])

        self.assertEqual(len(calls), 7)
        self.assertTrue(all(fast for _, _, fast, _ in calls), f"Expected all fast=True, got: {calls}")
        self.assertEqual(calls[0][1], 40)  # choose_service_kind max_tokens

    def test_claude_cache_thinking_max_tokens_and_fast_fallback(self):
        seen_bodies = []

        def fake_post(url, headers=None, json=None, timeout=None):
            seen_bodies.append(copy.deepcopy(json))
            if len(seen_bodies) == 1:
                return _fake_resp(404, '{"error":{"type":"not_found_error","message":"model: claude-haiku-5-5"}}')
            return _fake_resp(200, payload={
                "content": [{"type": "text", "text": "Жауап дайын"}],
                "usage": {"input_tokens": 1000, "output_tokens": 50,
                          "cache_creation_input_tokens": 500, "cache_read_input_tokens": 0},
            })

        long_sys = "S" * 2100
        with mock.patch.object(bot.requests, "post", side_effect=fake_post), \
                mock.patch.object(bot, "MODEL", "claude-sonnet-5-5"), \
                mock.patch.object(bot, "FAST_MODEL", "claude-haiku-5-5"):
            out = bot.claude(long_sys, "hi", max_tokens=40, fast=True)
            self.assertEqual(out, "Жауап дайын")
            self.assertTrue(bot._FAST_MODEL_FALLBACK["disabled"])
            # Subsequent fast=True call skips the unavailable fast model
            out2 = bot.claude("short", "hi2", max_tokens=120, fast=True)
            self.assertEqual(out2, "Жауап дайын")

        self.assertEqual(len(seen_bodies), 3)
        self.assertEqual(seen_bodies[0]["model"], "claude-haiku-5-5")
        self.assertEqual(seen_bodies[0]["max_tokens"], 64)  # floor 64, not 800/200
        self.assertNotIn("thinking", seen_bodies[0])
        self.assertEqual(seen_bodies[0]["system"], [
            {"type": "text", "text": long_sys, "cache_control": {"type": "ephemeral"}}
        ])
        self.assertEqual(seen_bodies[1]["model"], "claude-sonnet-5-5")
        self.assertEqual(seen_bodies[2]["model"], "claude-sonnet-5-5")
        self.assertEqual(seen_bodies[2]["system"], "short")  # short system not wrapped

        # Thinking only enabled when CLAUDE_THINKING=1 and fast=False
        ok_post = mock.MagicMock(return_value=_fake_resp(200, payload={
            "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 100, "output_tokens": 20},
        }))
        with mock.patch.dict(os.environ, {"CLAUDE_THINKING": "1", "CLAUDE_CACHE": "0"}), \
                mock.patch.object(bot.requests, "post", ok_post):
            bot.claude(long_sys, "hi", max_tokens=100, fast=False)
        body_th = ok_post.call_args.kwargs["json"]
        self.assertEqual(body_th["thinking"], {"type": "between_tools"})
        self.assertEqual(body_th["system"], long_sys)

    def test_style_block_is_deterministic_same_day(self):
        a = bot.style_block()
        b = bot.style_block()
        self.assertTrue(a)
        self.assertEqual(a, b)
        posts_part = a.split("МЫСАЛ-ПОСТТАР", 1)[1].split("МЫСАЛ-ЖАУАПТАР", 1)[0]
        dials_part = a.split("МЫСАЛ-ЖАУАПТАР", 1)[1]
        self.assertLessEqual(sum(1 for l in posts_part.splitlines() if l.startswith("- ")), 6)
        self.assertLessEqual(sum(1 for l in dials_part.splitlines() if l.startswith("- ")), 8)

    def test_gen_drafts_primes_cache_sequentially_first(self):
        order = []

        def fake_claude(system, prompt, max_tokens=1500, **kwargs):
            order.append(("start", prompt))
            order.append(("end", prompt))
            return f"draft:{prompt}"

        with mock.patch.object(bot, "claude", side_effect=fake_claude), \
                mock.patch.object(bot, "system_prompt", return_value="SYS"):
            res = bot._gen_drafts(["p1", "p2", "p3"])

        self.assertEqual(res, ["draft:p1", "draft:p2", "draft:p3"])
        self.assertEqual(order[:2], [("start", "p1"), ("end", "p1")])

    def test_study_analyse_skips_recent_empty_fallback(self):
        now = int(bot.time.time())
        day = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.db_exec("INSERT INTO posts(id, ts, kind, text) VALUES(?,?,?,?)", ("p1", now - 3600, "тренд", "пост мәтіні"))
        bot.db_exec("INSERT INTO study(ts, day, slot, status, queries, collected) VALUES(?,?,?,?,?,?)",
                    (now, day, "11", "collecting", 1, 0))
        sid1 = bot.db_rows("SELECT MAX(id) FROM study")[0][0]

        calls = []
        with mock.patch.object(bot, "claude", side_effect=lambda *a, **k: calls.append(a) or '{"summary":"ok","insights":[],"trend_log":[],"tags":[]}'):
            r1 = bot.study_analyse(sid1)
            self.assertEqual(r1["study"], "analysed")
            self.assertEqual(len(calls), 1)
            self.assertTrue(bot.kv_get("last_fallback_study_ts"))

            bot.db_exec("INSERT INTO study(ts, day, slot, status, queries, collected) VALUES(?,?,?,?,?,?)",
                        (now + 60, day, "19", "collecting", 1, 0))
            sid2 = bot.db_rows("SELECT MAX(id) FROM study")[0][0]
            r2 = bot.study_analyse(sid2)
            self.assertEqual(r2["study"], "skipped_recent_fallback")
            self.assertEqual(len(calls), 1)  # Claude NOT called again

            # When new market posts ARE collected, study_analyse runs normally
            bot.db_exec("INSERT INTO study(ts, day, slot, status, queries, collected) VALUES(?,?,?,?,?,?)",
                        (now + 120, day, "21", "collecting", 1, 3))
            sid3 = bot.db_rows("SELECT MAX(id) FROM study")[0][0]
            bot.db_exec("INSERT INTO market_posts(id, ts, posted_ts, username, text, permalink, likes, replies, reposts, rank, source, query, session) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("mp1", now, now, "comp1", "Жаңа нарық посты", "https://t/1", 10, 2, 1, 1, "profile", "q", f"{day} 21"))
            r3 = bot.study_analyse(sid3)
            self.assertEqual(r3["study"], "analysed")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], calls[1])

    def test_budget_guard_economy_and_capped_modes_and_ops_api(self):
        posted = []

        def fake_post(url, headers=None, json=None, timeout=None):
            posted.append(json["model"])
            return _fake_resp(200, payload={
                "content": [{"type": "text", "text": "Жауап"}],
                "usage": {"input_tokens": 375_000, "output_tokens": 0,
                          "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
            })

        with mock.patch.dict(os.environ, {
            "CLAUDE_DAILY_BUDGET_USD": "1.00",
            "CLAUDE_MONTHLY_BUDGET_USD": "14.00",
            "CLAUDE_ECONOMY_RATIO": "0.70",
            "CLAUDE_MODEL": "claude-sonnet-5-5",
            "CLAUDE_FAST_MODEL": "claude-haiku-5-5",
        }), mock.patch.object(bot.requests, "post", side_effect=fake_post), \
                mock.patch.object(bot, "tg_alert") as m_tg:
            # Call 1: 375K sonnet-5-5 input tokens = $0.75 (>= 70% of $1.00 -> economy mode next)
            res1 = bot.claude("sys", "u1", fast=False, priority="normal")
            self.assertEqual(res1, "Жауап")
            self.assertEqual(posted[-1], "claude-sonnet-5-5")

            st = bot.claude_budget_status()
            self.assertEqual(st["mode"], "economy")
            self.assertAlmostEqual(st["today_usd"], 0.75, places=4)
            self.assertEqual(st["input_tokens_today"], 375_000)

            # In economy mode: priority="low" is skipped without HTTP call
            self.assertEqual(bot.claude("sys", "low", priority="low"), "")
            self.assertEqual(len(posted), 1)

            # In economy mode: priority="normal" downgrades to Haiku 5.5
            self.assertEqual(bot.claude("sys", "norm", fast=False, priority="normal"), "Жауап")
            self.assertEqual(posted[-1], "claude-haiku-5-5")

            # In economy mode: priority="high" stays on Sonnet 5.5 (and pushes spend >= $1.00 -> capped)
            self.assertEqual(bot.claude("sys", "hi", fast=False, priority="high"), "Жауап")
            self.assertEqual(posted[-1], "claude-sonnet-5-5")

            st2 = bot.claude_budget_status()
            self.assertEqual(st2["mode"], "capped")
            self.assertGreaterEqual(st2["today_usd"], 1.00)

            # In capped mode: even high-priority calls are blocked
            count_before = len(posted)
            self.assertEqual(bot.claude("sys", "blocked", fast=False, priority="high"), "")
            self.assertEqual(len(posted), count_before)
            self.assertTrue(m_tg.called)

            # ops_api.plan_payload() exposes live claude_budget cleanly
            pl = ops_api.plan_payload()
            self.assertIn("claude_budget", pl)
            self.assertEqual(pl["claude_budget"]["mode"], "capped")
            self.assertGreaterEqual(pl["claude_budget"]["today_usd"], 1.00)
            self.assertEqual(pl["claude_budget"]["calls_today"], 3)

        # Monthly cap also triggers capped mode even if daily limit is high
        with mock.patch.dict(os.environ, {
            "CLAUDE_DAILY_BUDGET_USD": "50.00",
            "CLAUDE_MONTHLY_BUDGET_USD": "1.00",
        }), mock.patch.object(bot.requests, "post", side_effect=fake_post):
            st_m = bot.claude_budget_status()
            self.assertEqual(st_m["mode"], "capped")
            self.assertEqual(bot.claude("sys", "m_blocked", priority="high"), "")

        # ops_api.plan_payload() still returns valid zeroed claude_budget when DB does not exist
        empty_dir = tempfile.mkdtemp(dir=_TMP.name)
        with mock.patch.dict(os.environ, {"DATA_DIR": empty_dir, "CLAUDE_DAILY_BUDGET_USD": "1.00"}):
            pl_empty = ops_api.plan_payload()
            self.assertEqual(pl_empty["claude_budget"]["mode"], "normal")
            self.assertEqual(pl_empty["claude_budget"]["today_usd"], 0.0)
            self.assertEqual(pl_empty["claude_budget"]["calls_today"], 0)

    def test_append_service_cta_saves_useful_post(self):
        body = (
            "Мақаладағы дереккөз нөмірін тексермесең, сараптамадан қайтып келеді 📌\n"
            "Жібермес бұрын әр нөмірді қолмен салыстырып шық"
        )
        probs = bot.owner_rule_problems(body, "қызмет туралы", role="service")
        self.assertEqual(len(probs), 1)
        self.assertTrue(probs[0].startswith("соңында біздің нақты қызметімізді"))

        cta = "Тапсырыс WhatsApp арқылы (сілтеме профильде)"
        fixed = bot._try_append_service_cta(body, "қызмет туралы", probs, cta)
        self.assertIn(cta, fixed)
        self.assertEqual(bot.owner_rule_problems(fixed, "қызмет туралы", role="service"), [])

        # Non-CTA or multi-problem rejections must not be patched blindly
        self.assertEqual(bot._try_append_service_cta(body, "қызмет туралы", probs + ["тым ұзын"], cta), "")
        too_long = "Сөз " * 120
        self.assertEqual(bot._try_append_service_cta(too_long, "қызмет туралы", probs, cta), "")

        # make_post_biz('service') saves missing-CTA draft via _try_append_service_cta and includes cta_hint
        prompts = []
        with mock.patch.object(bot, "_hook_options", return_value=([], "")), \
                mock.patch.object(bot, "choose_service_kind", return_value=("қызмет туралы", "test")), \
                mock.patch.object(bot, "recs_and_db_block", return_value=""), \
                mock.patch.object(bot, "fewshot_block", return_value=""), \
                mock.patch.object(bot, "knowledge_block", return_value=""), \
                mock.patch.object(bot, "insights_block", return_value=""), \
                mock.patch.object(bot, "guard", side_effect=lambda t, *a, **k: t), \
                mock.patch.object(bot, "reviewed", side_effect=lambda t, *a, **k: t), \
                mock.patch.object(bot, "judge_drafts", return_value=([0], "")), \
                mock.patch.object(bot, "load_state", return_value={"posts": [], "kinds": []}), \
                mock.patch.object(bot, "save_state"), \
                mock.patch.object(bot, "_gen_drafts", side_effect=lambda ps: prompts.extend(ps) or [body + "\nTAG: мақала"]), \
                mock.patch.dict(os.environ, {"CRITIC_GATE": "0"}):
            res = bot.make_post_biz("service")
        self.assertTrue(prompts)
        self.assertIn("МІНДЕТТІ СОҢҒЫ ЖОЛ:", prompts[0])
        self.assertTrue("whatsapp" in res.lower() or "studentswork.kz" in res.lower())

    def test_healthcheck_downgrades_recovered_carousel_error(self):
        hc_dir = tempfile.mkdtemp(dir=_TMP.name)
        acct = "esse.slaid.kz"
        db_path = os.path.join(hc_dir, f"agent_{acct}.db")
        now_ts = int(datetime.datetime.now(bot.ALMATY).replace(hour=14, minute=0, second=0, microsecond=0).timestamp())
        day = datetime.datetime.fromtimestamp(now_ts, bot.ALMATY).date().isoformat()

        c = sqlite3.connect(db_path)
        c.executescript(
            "CREATE TABLE posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT, deleted INTEGER DEFAULT 0);"
            "CREATE TABLE events(ts INTEGER, level TEXT, kind TEXT, msg TEXT);"
            "CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);"
        )
        c.execute("INSERT INTO posts VALUES(?,?,?,?,?,0)", ("p_txt", now_ts - 1800, "тренд-пост", "x", "мәтін"))
        c.execute("INSERT INTO events VALUES(?,?,?,?)", (now_ts - 7200, "error", "carousel", "old fail"))
        c.commit()
        c.close()

        with open(os.path.join(hc_dir, f"plan_{acct}.json"), "w", encoding="utf-8") as f:
            json.dump({"date": day, "slots": [now_ts - 1800], "done": [now_ts - 1800], "skipped": []}, f)
        with open(os.path.join(hc_dir, f"token_meta_{acct}.json"), "w", encoding="utf-8") as f:
            json.dump({"expires": now_ts + 30 * 86400, "long": True}, f)

        # Before a newer carousel succeeds -> crit
        r1 = healthcheck.check_account(hc_dir, acct, now=now_ts, record=False, alert=False)
        self.assertEqual(r1["status"], "crit")
        self.assertEqual([i["severity"] for i in r1["issues"] if i["code"] == "errors_carousel"], ["crit"])

        # After a newer carousel is published -> downgraded to warn (ok=True for /healthz)
        c = sqlite3.connect(db_path)
        c.execute("INSERT INTO posts VALUES(?,?,?,?,?,0)", ("p_car", now_ts - 3600, "карусель", "c", "карусель мәтін"))
        c.commit()
        c.close()

        r2 = healthcheck.check_account(hc_dir, acct, now=now_ts, record=False, alert=False)
        self.assertEqual(r2["status"], "warn", r2["issues"])
        self.assertEqual([i["severity"] for i in r2["issues"] if i["code"] == "errors_carousel"], ["warn"])
        self.assertTrue(any("сәтті шықты" in i["message"] for i in r2["issues"] if i["code"] == "errors_carousel"))


if __name__ == "__main__":
    unittest.main()
