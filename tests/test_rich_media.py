"""Synthetic payloads only. No real API, account, worker or Telegram calls."""
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import rich_media


def setUpModule():
    # Let existing suites select their test account before bot's import-time setup.
    global admin, bot
    import admin
    import bot


VIDEO = {"type": "video", "url": "https://media.example.org/v.mp4", "alt_text": "A hill"}
IMAGE = {"type": "image", "url": "https://media.example.org/i.jpg", "alt_text": "A river"}
CAPTION = "A spring morning"


class RichMediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, RICH_MEDIA_ENABLED="1", DRY_RUN="0",
                                     THREADS_ACCOUNT="example", THREADS_ACCOUNTS="example",
                                     MAX_POSTS_PER_DAY="5", MIN_POST_GAP_MIN="0"))
        self.enterContext(patch.multiple(bot, ACCOUNT="example", MY_USERNAME="example",
                                         DB_FILE=os.path.join(tmp.name, "agent_example.db"),
                                         BASE=tmp.name, token=lambda: "fake", _allowed_prices=lambda: set()))
        self.enterContext(patch.object(bot.time, "sleep"))
        self.enterContext(patch.object(bot.requests, "get", side_effect=AssertionError))
        self.post = self.enterContext(patch.object(bot.requests, "post"))
        self.post.return_value.json.return_value = {"id": "published"}
        self.create = self.enterContext(patch.object(bot, "create_container"))
        self.create.side_effect = [Mock(json=lambda i=i: {"id": str(i)}) for i in range(5)]
        self.read = self.enterContext(patch.object(bot, "g", return_value={"status": "FINISHED", "username": "example"}))

    def publish(self, **data):
        return bot.publish(CAPTION, rich=rich_media.Approved("example", json.dumps(dict(data, text=CAPTION))))

    def test_video_ready_and_visual_limit(self):
        self.assertEqual(self.publish(items=[VIDEO]), "published")
        self.assertEqual(self.create.call_args.args[0]["video_url"], VIDEO["url"])
        self.assertEqual(self.read.call_args.args[0], "0")
        with self.assertRaises(bot.PublishLimited):
            self.publish(items=[IMAGE])
        self.post.assert_called_once()

    def test_mixed_order_and_alt(self):
        self.publish(items=[VIDEO, IMAGE])
        video, image, parent = [c.args[0] for c in self.create.call_args_list]
        self.assertEqual(video["is_carousel_item"], "true")
        self.assertEqual(video["alt_text"], "A hill")
        self.assertEqual(image["alt_text"], "A river")
        self.assertEqual(parent["children"], "0,1")
        self.assertEqual(self.post.call_args.kwargs["data"]["creation_id"], "2")

    def test_long_attachment_and_gif(self):
        body = "A long story about a river. " * 200
        self.publish(attachment=body)
        self.assertEqual(json.loads(self.create.call_args.args[0]["text_attachment"]), {"plaintext": body})
        self.publish(gif_id="abc123")
        self.assertEqual(json.loads(self.create.call_args.args[0]["gif_attachment"]),
                         {"gif_id": "abc123", "provider": "GIPHY"})

    def test_validation(self):
        for bad in [{"items": []}, {"items": [VIDEO] * 21}, {"items": [dict(VIDEO, url="file:///tmp/v")]},
                    {"items": [dict(IMAGE, url="https://127.0.0.1/image")]}, {"gif_id": "https://invalid"},
                    {"attachment": "a" * 10001}, {"items": [VIDEO], "gif_id": "abc"}]:
            with self.subTest(bad=list(bad)), self.assertRaises(ValueError):
                self.publish(**bad)
        self.read.assert_not_called()

    def test_block_disabled_changed_or_cross_account(self):
        with patch.dict(os.environ, RICH_MEDIA_ENABLED="0"), self.assertRaises(bot.PublishBlocked):
            self.publish(items=[VIDEO])
        raw = json.dumps({"text": CAPTION, "items": [VIDEO]})
        for acct, text in [("example", "changed"), ("wrong", CAPTION)]:
            with self.assertRaises(bot.PublishBlocked):
                bot.publish(text, rich=rich_media.Approved(acct, raw))
        self.read.assert_not_called()
        self.read.return_value = {"username": "wrong"}
        with self.assertRaises(bot.PublishBlocked):
            self.publish(items=[VIDEO])
        self.create.assert_not_called()

    def test_dry_run_gate_and_limits(self):
        with patch.dict(os.environ, DRY_RUN="1"), self.assertRaises(bot.PublishSkipped):
            self.publish(items=[IMAGE])
        with patch.object(bot.qg, "hard_problems", return_value=["bad"]), self.assertRaises(bot.PublishBlocked):
            self.publish(attachment="unsafe")
        with patch.object(bot, "check_publish_limit", side_effect=bot.PublishLimited("day")), self.assertRaises(bot.PublishLimited):
            self.publish(items=[VIDEO])
        self.read.assert_not_called()
        self.post.assert_not_called()

    def test_processing_failure_and_uncertain_publish(self):
        self.read.return_value["status"] = "ERROR"
        with self.assertRaises(RuntimeError):
            self.publish(items=[VIDEO])
        self.post.assert_not_called()
        self.read.return_value["status"] = "FINISHED"
        self.post.side_effect = bot.requests.Timeout()
        with self.assertRaises(bot.PublishUncertain):
            self.publish(items=[VIDEO])
        self.post.assert_called_once()
        self.assertEqual(len(bot._ledger_load()["posts"]), 1)

    def test_private_owner_preview_and_one_use(self):
        self.enterContext(patch.dict(admin._RICH_PENDING, clear=True))
        self.enterContext(patch.object(admin, "_RICH_BUSY", set()))
        self.enterContext(patch.object(admin, "accounts", return_value=["example"]))
        send = self.enterContext(patch.object(admin, "_tg_api", return_value={"ok": True}))
        thread = self.enterContext(patch.object(admin.threading, "Thread"))

        def message(text, sender=42):
            admin.tg_handle_update({"message": {"text": text, "from": {"id": sender},
                                                "chat": {"id": 42, "type": "private"}}}, "fake", "42")

        message('/rich example {"text":"Hello","gif_id":"abc"}')
        command = send.call_args.args[2]["text"].splitlines()[-1]
        message(command, sender=43)
        thread.assert_not_called()
        message(command)
        message(command)
        thread.assert_called_once()
        _, _, account, raw = thread.call_args.kwargs["args"]
        self.assertEqual(account, "example")
        self.assertEqual(json.loads(raw), {"text": "Hello", "gif_id": "abc"})

    def test_worker_records_format_only_after_success(self):
        import io
        for kind, fields in [("video", {"items": [VIDEO]}), ("image", {"items": [IMAGE]}),
                             ("carousel", {"items": [IMAGE, VIDEO]}), ("gif", {"gif_id": "abc"}),
                             ("attachment", {"attachment": "More information"})]:
            raw = json.dumps({"account": "example", "payload": json.dumps(dict(fields, text=CAPTION))})
            with patch("sys.stdin", io.StringIO(raw)), patch.object(bot, "publish", return_value=kind):
                rich_media.worker()
            self.assertEqual(bot.db_rows("SELECT kind FROM posts WHERE id=?", (kind,))[0][0], "rich:" + kind)
        with patch("sys.stdin", io.StringIO(raw)), patch.dict(os.environ, DRY_RUN="1", MAX_POSTS_PER_DAY="6"):
            self.assertIn("DRY_RUN", rich_media.worker())
        self.assertEqual(len(bot.db_rows("SELECT id FROM posts")), 5)

    def test_caption_edit_requires_new_approval(self):
        with patch.object(bot, "gate_or_raise", return_value="changed"), self.assertRaises(bot.PublishBlocked):
            self.publish(items=[VIDEO])
        self.read.assert_not_called()

    def test_script_worker_dry_run(self):
        import subprocess
        import sys
        env = {"DATA_DIR": bot.BASE, "THREADS_ACCOUNT": "wrong-default", "RICH_MEDIA_ENABLED": "1",
               "DRY_RUN": "1", "PYTHONPATH": os.environ.get("PYTHONPATH", ""), "TMPDIR": "/var/tmp"}
        raw = json.dumps({"account": "example", "payload": json.dumps({"text": CAPTION, "items": [VIDEO]})})
        result = subprocess.run([sys.executable, rich_media.__file__, "--account", "example"], input=raw,
                                env=env, capture_output=True, text=True, check=True, timeout=20)
        self.assertIn("DRY_RUN", json.loads(result.stdout.splitlines()[-1])["result"])
        self.assertIn("would publish account=example", result.stdout)

    def run_worker(self):
        import io
        raw = json.dumps({"account": "example", "payload": json.dumps({"text": CAPTION, "items": [VIDEO]})})
        with patch("sys.stdin", io.StringIO(raw)):
            return rich_media.worker()

    def test_final_rejection_releases_both_slots(self):
        self.post.return_value.status_code = 403
        self.assertIn("бас тартты", self.run_worker())
        self.assertFalse(bot.photo_posted_today())
        self.assertEqual(bot._ledger_load()["posts"], [])
        self.post.assert_called_once()

    def test_final_http_timeout_keeps_both_slots(self):
        self.post.return_value.status_code = 408
        self.post.return_value.raise_for_status.side_effect = bot.requests.HTTPError("SECRET")
        result = self.run_worker()
        self.assertIn("белгісіз", result)
        self.assertNotIn("SECRET", result)
        self.assertTrue(bot.photo_posted_today())
        self.assertEqual(len(bot._ledger_load()["posts"]), 1)
        self.post.assert_called_once()

    def test_preparation_deadline_and_limit_messages(self):
        self.create.side_effect = TimeoutError("SECRET")
        result = self.run_worker()
        self.assertIn("дайындау", result)
        self.assertNotIn("SECRET", result)
        self.assertFalse(bot.photo_posted_today())
        self.assertFalse(bot._ledger_load()["posts"])
        with patch.object(bot, "check_publish_limit", side_effect=bot.PublishLimited("SECRET")):
            result = self.run_worker()
            self.assertIn("лимит", result)
            self.assertNotIn("SECRET", result)
        self.post.assert_not_called()

    def test_all_children_created_before_waiting_and_punycode_tld(self):
        counts = []
        with patch.object(bot, "_wait_container", side_effect=lambda *a, **kw: counts.append(self.create.call_count)):
            self.publish(items=[dict(VIDEO, url="https://media.xn--p1ai/video.mp4"), IMAGE])
        self.assertEqual(counts, [2, 2, 3])

    def test_no_approval_for_caption_change_or_leaked_worker_error(self):
        self.enterContext(patch.dict(admin._RICH_PENDING, clear=True))
        self.enterContext(patch.object(admin, "accounts", return_value=["example"]))
        send = self.enterContext(patch.object(admin, "_tg_api", return_value={"ok": True}))
        msg = {"chat": {"type": "private"}, "from": {"id": 42}}
        admin._tg_rich("fake", "42", msg, "/rich", ["/rich", "example", '{"text":"Hello.","gif_id":"abc"}'])
        self.assertFalse(admin._RICH_PENDING)
        self.assertNotIn("/rich_approve", send.call_args.args[2]["text"])
        with patch.object(admin.subprocess, "run", return_value=Mock(returncode=1, stderr="SECRET", stdout="SECRET")):
            admin._rich_job("fake", "42", "example", "{}")
        self.assertNotIn("SECRET", send.call_args.args[2]["text"])

    def test_quote_cooldown_separate_from_successes(self):
        now = int(bot.time.time())
        state = {"quoted_ids": ["100"]}
        for pid in range(100, 105):
            bot.db_exec("INSERT INTO market_posts(id,ts,username,text,likes,replies,reposts) VALUES(?,?,?,?,?,0,0)",
                        (str(pid), now, "other", "An interesting and detailed post", 200 - pid))
        self.assertEqual(bot._pick_quote_target(state)["id"], "101")
        rejected = Mock(status_code=400)
        rejected.raise_for_status.side_effect = bot.requests.HTTPError()
        with patch.object(bot, "create_container", return_value=rejected), self.assertRaises(bot.requests.HTTPError):
            bot.publish(CAPTION, quote_post_id="101")
        self.assertEqual(bot._pick_quote_target(state)["id"], "102")
        self.post.return_value.status_code = 403
        with self.assertRaises(bot.PublishRejected):
            bot.publish(CAPTION, quote_post_id="102")
        self.assertEqual(bot._pick_quote_target(state)["id"], "103")
        self.post.side_effect = bot.requests.Timeout()
        with self.assertRaises(bot.PublishUncertain):
            bot.publish(CAPTION, quote_post_id="103")
        self.assertEqual(bot._pick_quote_target(state)["id"], "104")
        self.assertEqual(state, {"quoted_ids": ["100"]})
        bot.kv_set("quote_cooldown:101", now - 8 * 86400)
        self.assertEqual(bot._pick_quote_target(state)["id"], "101")
