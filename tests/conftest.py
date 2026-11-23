"""Shared test defaults.

The hard publish limits (bot.publish: MAX_POSTS_PER_DAY=5, MIN_POST_GAP_MIN=60)
keep a ledger in the shared test DB, so legacy tests that publish several
posts in a row would trip them. They are switched off here by default;
tests/test_publish_gateway.py turns them on explicitly. DRY_RUN stays off
(prod default)."""
import os

os.environ.setdefault("MAX_POSTS_PER_DAY", "0")
os.environ.setdefault("MIN_POST_GAP_MIN", "0")
os.environ.setdefault("MAX_REPLIES_PER_HOUR", "0")
os.environ.setdefault("DRY_RUN", "0")
os.environ.setdefault("CLAUDE_DAILY_BUDGET_USD", "0")
os.environ.setdefault("CLAUDE_MONTHLY_BUDGET_USD", "0")
