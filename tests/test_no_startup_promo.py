"""Guard tests: no hardcoded posts at startup, publish limits stay on.

History: server.run_worker used to carry one-off promo posts
(boost_20261124_v1, viral_car_20261126_v1) with the post text written
straight into the code. They were published with role="owner", which is
exempt from the 5 posts/day and 60-minute limits, and they fired again on
any fresh /data volume. These tests fail if that pattern comes back.

Static checks only (ast): nothing is imported, nothing is published.
"""
import ast
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, "server.py")

PUBLISH_FUNCS = {"cmd_post", "publish", "publish_image", "publish_carousel", "render_carousel"}
CYRILLIC = re.compile(r"[Ѐ-ӿ]")
# Anything this long and in Cyrillic is post copy, not a log line.
MAX_CYRILLIC_LITERAL = 120


def _tree():
    with open(SERVER, encoding="utf-8") as f:
        return ast.parse(f.read(), SERVER)


def _func_name(call):
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return ""


def _has_string_literal(node):
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.strip()
               for n in ast.walk(node))


def _run_worker():
    for node in ast.walk(_tree()):
        if isinstance(node, ast.FunctionDef) and node.name == "run_worker":
            return node
    raise AssertionError("server.run_worker not found")


class TestNoStartupPromo(unittest.TestCase):
    def test_server_never_publishes_as_owner(self):
        """role="owner" skips the daily/gap limits; it is for the owner's
        manual actions in the admin panel only, never for automatic code."""
        bad = []
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "role" and isinstance(kw.value, ast.Constant) and kw.value.value == "owner":
                        bad.append(f"line {node.lineno}: {_func_name(node)}(role='owner')")
        self.assertEqual(bad, [], "server.py publishes as owner (bypasses limits)")

    def test_no_hardcoded_post_text_in_publish_calls(self):
        """Post text must come from the generator, not from a literal in server.py."""
        bad = []
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Call) and _func_name(node) in PUBLISH_FUNCS and node.args:
                if _has_string_literal(node.args[0]):
                    bad.append(f"line {node.lineno}: {_func_name(node)}(<literal text>)")
        self.assertEqual(bad, [], "server.py passes hardcoded text to a publish call")

    def test_no_post_copy_literals_in_server(self):
        bad = []
        for node in ast.walk(_tree()):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and len(node.value) > MAX_CYRILLIC_LITERAL and CYRILLIC.search(node.value)):
                bad.append(f"line {node.lineno}: {node.value[:40]!r}...")
        self.assertEqual(bad, [], "server.py contains hardcoded post copy")

    def test_run_worker_has_no_one_shot_promo_flags(self):
        """The old promos were gated by kv flags like boost_YYYYMMDD / viral_car_YYYYMMDD."""
        flag = re.compile(r"^(boost|viral_car|promo)_\d{8}")
        bad = [f"line {n.lineno}: {n.value!r}" for n in ast.walk(_run_worker())
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and flag.match(n.value)]
        self.assertEqual(bad, [])


class TestPublishLimitDefaults(unittest.TestCase):
    """Without env overrides prod keeps 5 posts/day, 60 min gap, DRY_RUN off.
    (conftest.py sets the env to 0 for legacy tests, so read the defaults
    from the source instead of calling publish_limits().)"""

    def _bot_src(self):
        with open(os.path.join(REPO, "bot.py"), encoding="utf-8") as f:
            return f.read()

    def test_limit_defaults(self):
        src = self._bot_src()
        self.assertIn('_env_limit("MAX_POSTS_PER_DAY", 5)', src)
        self.assertIn('_env_limit("MIN_POST_GAP_MIN", 60)', src)

    def test_dry_run_default_off(self):
        self.assertIn('os.environ.get("DRY_RUN", "0")', self._bot_src())


if __name__ == "__main__":
    unittest.main()
