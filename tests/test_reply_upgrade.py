"""Synthetic reply cycles: no account files, service calls or generation."""
import contextlib
import io
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import bot
from agents import lead_manager


class ReplyCycle(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        patch = stack.enter_context
        patch(mock.patch.dict(os.environ, {"REPLY_CARE_ENABLED": "0", "APPROVAL": "1"}))
        patch(contextlib.redirect_stdout(io.StringIO()))
        self.state = {"pending": {"c": 0}, "replied": [], "reply_counts": {}, "people": {}}
        self.comment = {"id": "c", "text": "Бағасы?", "username": "visitor"}
        self.pages = {"me/threads": [{"id": "p", "text": "Example"}],
                      "p/conversation": [self.comment], "me/mentions": []}
        patch(mock.patch.multiple(bot, **{name: mock.DEFAULT for name in (
            "load_state save_state db_rows db_insert db_exec flush_approvals kv_get kv_set g "
            "is_biz almaty_context knowledge_block feedback_block system_prompt media_blocks "
            "claude reviewed guard publish tg_alert _approval_markup admin_url log_event"
        ).split()}))
        patch(mock.patch.object(bot.time, "sleep"))
        patch(mock.patch.object(bot.evolve, "detect_reply_conversion"))
        bot.load_state.return_value = self.state
        bot.kv_get.return_value = 0
        bot.db_rows.return_value = []
        bot.g.side_effect = lambda path, **kw: {"data": self.pages[path]}
        bot.is_biz.return_value = True
        bot.media_blocks.return_value = ([], "")
        bot.knowledge_block.return_value = bot.feedback_block.return_value = ""
        bot.claude.return_value = "Answer"
        bot.reviewed.side_effect = bot.guard.side_effect = lambda text, *_: text
        bot.publish.return_value = "sent"

    def test_unavailable_is_not_skip_and_blocks_duplicate_mention(self):
        self.pages["me/mentions"] = [self.comment, dict(self.comment, id="m")]
        bot.claude.side_effect = ["", " "]
        bot.cmd_reply()
        self.assertEqual(bot.claude.call_count, 2)
        self.assertGreater(self.state["pending"]["c"], 0)
        self.assertFalse(self.state["replied"])
        bot.publish.assert_not_called()

    def test_refusal_or_exception_does_not_abort_next_reply(self):
        for rid in ("d", "e"):
            self.pages["p/conversation"].append(dict(self.comment, id=rid))
            self.state["pending"][rid] = 0
        bot.claude.side_effect = ["I cannot help with that", TimeoutError(), "Actual answer"]
        bot.cmd_reply()
        bot.publish.assert_called_once_with("Actual answer", reply_to="e")
        self.assertEqual(self.state["reply_counts"], {"p:visitor": 1})
        self.assertEqual(set(self.state["pending"]), {"c", "d"})

    def test_failed_comment_and_mention_pause_for_manual_review_after_three_attempts(self):
        self.pages["me/mentions"] = [dict(self.comment, id="m")]
        bot.claude.return_value = ""
        with mock.patch.object(bot.time, "time") as clock:
            for now, count in [(1000, 2), (1119, 2), (1120, 4), (1359, 4), (1360, 6), (5000, 6)]:
                clock.return_value = now
                bot.cmd_reply()
                self.assertEqual(bot.claude.call_count, count)
        self.assertIn("c", self.state["pending"])
        self.assertIn("m", self.state["pending_mentions"])
        for rid in ("c", "m"):
            self.assertEqual(self.state["generation_review"][rid]["text"], "Бағасы?")
        self.assertEqual(bot.tg_alert.call_count, 2)
        self.assertFalse(self.state["replied"])
        self.assertFalse(self.state["reply_counts"])
        bot.publish.assert_not_called()
        bot.db_insert.assert_not_called()

    def test_mention_moving_to_comment_preserves_retry_delay(self):
        self.pages["me/mentions"] = [dict(self.comment, id="m")]
        self.pages["p/conversation"] = []
        bot.claude.side_effect = ["", "Answer"]
        with mock.patch.object(bot.time, "time", return_value=1000) as clock:
            bot.cmd_reply()
            self.pages["p/conversation"] = self.pages["me/mentions"]
            clock.return_value = 1100
            bot.cmd_reply()
            bot.publish.assert_not_called()
            clock.return_value = 1120
            bot.cmd_reply()
        bot.publish.assert_called_once_with("Answer", reply_to="m")
        self.assertFalse(self.state["generation_retries"])
        self.assertFalse(self.state["pending_mentions"])

    def test_only_published_turns_count(self):
        for response, error in [("SKIP", None), ("answer", bot.PublishSkipped()),
                                ("answer", RuntimeError("Threads 404"))]:
            self.state.update(replied=[], pending={"c": 0})
            bot.claude.return_value = response
            bot.publish.side_effect = error
            bot.cmd_reply()
            self.assertEqual(self.state["replied"], ["c"])
            self.assertFalse(self.state["reply_counts"])

    def test_opt_in_decline_and_complaint_before_limits(self):
        self.comment["text"] = "Верните деньги"
        self.assertFalse(bot._route_care(self.state, [], self.comment, "p", False))
        os.environ["REPLY_CARE_ENABLED"] = "1"
        self.state["reply_counts"]["p:visitor"] = 9
        self.pages["me/mentions"] = [dict(self.comment, id="m", text="Керек емес")]
        bot.cmd_reply()
        bot.db_insert.assert_called_once()
        bot.tg_alert.assert_called_once()
        bot.publish.assert_not_called()
        bot.claude.assert_not_called()
        self.assertEqual(self.state["replied"], ["c", "m"])
        bot.log_event.assert_called_once_with("info", "reply_decline", mock.ANY)

    def test_price_questions_are_not_declines(self):
        os.environ["REPLY_CARE_ENABLED"] = "1"
        for question in ("Почему не пишите цену?", "не надо срочно, сколько стоит?"):
            self.assertEqual(bot.comment_manager.care_route(question), "")
            self.assertEqual(lead_manager.classify_intent(question), "HOT")
        for text in ("Не пишите мне больше", "Не надо, спасибо", "Не пишите в WhatsApp", "Жазбаңыз"):
            self.assertEqual(bot.comment_manager.care_route(text), "decline")

    def test_owner_marker_survives_edit_and_failed_insert_retries(self):
        bot.claude.return_value = "Answer [OWNER]"
        bot.reviewed.side_effect = lambda *_: "Answer"
        bot.db_insert.return_value = 0
        bot.cmd_reply()
        bot.db_insert.assert_called_once()
        bot.publish.assert_not_called()
        self.assertFalse(self.state["replied"])
        self.assertIn("c", self.state["pending"])

    def test_mention_complaint_dry_run_does_not_enqueue(self):
        os.environ["REPLY_CARE_ENABLED"] = "1"
        self.pages["p/conversation"] = []
        self.pages["me/mentions"] = [dict(self.comment, id="m", text="Ақшамды қайтарыңыз")]
        bot.cmd_reply(dry=True)
        bot.publish.assert_not_called()
        bot.db_insert.assert_not_called()
        bot.kv_set.assert_not_called()
        self.assertFalse(self.state["replied"])
        bot.cmd_reply()
        bot.db_insert.assert_called_once()
        bot.claude.assert_not_called()
        self.assertEqual(self.state["replied"], ["m"])

    def test_repeat_context_only_for_same_user(self):
        os.environ["REPLY_CARE_ENABLED"] = "1"
        self.state["people"] = {"visitor": {"hist": [["бағасы", "previous"]]},
                                "other": {"hist": [["бағасы", "unrelated"]]}}
        bot.cmd_reply()
        prompt = bot.claude.call_args.args[1][0]["text"]
        self.assertIn("сұрақ қайталанды", prompt)
        self.assertNotIn("unrelated", prompt)


class LeadDelivery(unittest.TestCase):
    def test_historical_refusals_and_complaints_do_not_trigger_alerts(self):
        comments = ["Заказ не нужен", "WhatsApp керек емес", "Жалоба на заказ", "Жоқ, рақмет, тапсырыс бермеймін",
                    "Ақшамды қайтарыңыз, тапсырыс дайын емес", "Не пишите в WhatsApp"]
        with mock.patch.dict(os.environ, {"REPLY_CARE_ENABLED": "0"}):
            for text in comments:
                self.assertEqual(lead_manager.classify_intent(text), "COLD", text)
            notify = mock.Mock()
            result = lead_manager.scan_hot_leads(
                "demo", lambda *_: [(str(i), 1, "test", text) for i, text in enumerate(comments)],
                kv_get_fn={}.get, notify_fn=notify)
            notify.assert_not_called()
            self.assertEqual(result["hot_24h"], 0)

    def test_bounded_scan_with_identical_timestamps(self):
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE replies(id TEXT PRIMARY KEY, ts INTEGER, username TEXT, comment TEXT)")
            now = int(time.time())
            db.executemany("INSERT INTO replies VALUES(?,?,?,?)", [
                (f"{i:03}", now, "customer", "Цена?" if i in (0, 1, 240) else "Эссе")
                for i in range(301)])
            rows = mock.Mock(side_effect=lambda sql, args: db.execute(sql, args).fetchall())
            result = lead_manager.scan_hot_leads("demo", rows)
            self.assertEqual(rows.call_count, 1)
            self.assertEqual([item["id"] for item in result["latest_hot"]], ["240", "001"])
            self.assertEqual(result["warm_24h"], 298)

    def test_failed_delivery_retries_then_deduplicates(self):
        kv = {}
        def scan():
            return lead_manager.scan_hot_leads(
                "demo", lambda *_: [("x", 1, "customer", "Бағасы?")],
                kv_get_fn=kv.get, kv_set_fn=kv.__setitem__,
                notify_fn=lambda key, text: bot.tg_alert(key, text, wait=True))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(bot, "DB_FILE", os.path.join(tmp, "demo.db")), \
                mock.patch.object(bot, "ACCOUNT", "demo"), \
                mock.patch.dict(os.environ, {"TG_CHAT_ID": "123", "TG_ADMIN_IDS": "", "TG_BOT_TOKEN": "fake"}), \
                mock.patch.object(bot.requests, "post") as post:
            rejected = mock.Mock(ok=True, status_code=200)
            rejected.json.return_value = {"ok": False}
            accepted = mock.Mock(ok=True, status_code=200)
            accepted.json.return_value = {"ok": True}
            post.side_effect = [mock.Mock(ok=False, status_code=503), rejected, TimeoutError(), accepted]
            for _ in range(3):
                self.assertEqual(scan()["alert_failures"], 1)
                self.assertFalse(kv)
            self.assertEqual(scan()["alerted_new"], 1)
            self.assertEqual(scan()["alerted_new"], 0)
            self.assertEqual(post.call_count, 4)
            self.assertIn("customer", post.call_args.kwargs["data"]["text"])
