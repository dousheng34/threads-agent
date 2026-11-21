#!/usr/bin/env python3
"""Comment manager — one of the six team roles (see scout/TEAM.md).

Owns everything that happens *under* posts and in other people's threads:

  * replies to comments on our own posts (bot.cmd_reply) — SLA: first hour
    first, direct questions first, max 4-6 turns per person per post;
  * follow-ups and kept promises (bot.cmd_followups);
  * outbound outreach in keyword search (bot.cmd_outreach) — max 12/day,
    10:00-22:00 Almaty, paused 12h when views collapse (circuit breaker
    lives in bot.outreach_health_ok);
  * scout drafts in foreign threads (bot.cmd_scout) — drafts only, never
    publishes, max 5/day/account, 1 draft per author per 7 days, no selling,
    no price, no CTA.

This module is the *policy + orchestration* layer. The heavy Claude
prompting and the Threads API calls stay in bot.py (the content engine);
the pure, testable policy lives here and bot.py imports it back, so
`bot.first_hour_reply_priority`, `bot.cmd_reply`, `bot.cmd_scout` etc.
keep working exactly as before. The manager never imports bot (no
circular import): the running bot module is passed in as an argument.

Quotas and bans are enforced here and in bot.py together — the manager
records per-day stats and SLA breaches (pending approvals older than 24h,
comments whose scheduled reply time passed over an hour ago, no reply
for 3h in working hours while posts went out) into the events table
via bot.log_event, so healthcheck.py and the coordinator see them.
"""
from __future__ import annotations

import datetime
import os
import re

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

# --- first-hour reply priority: fresh posts first, direct questions first ---
FIRST_HOUR_S = 3600
FIRST_HOUR_PRIORITY = os.environ.get("FIRST_HOUR_PRIORITY", "1") == "1"

# One regex for "this comment is a direct question / buying signal".
# Used both for reply priority and for the max-turns rule in cmd_reply.
DIRECT_ASK_RE = re.compile(r"(\?|баға|қанша|қалай|whatsapp|ватсап|стоим|цена|\+)", re.I)


def is_direct_ask(text: str) -> bool:
    """True when a comment asks a direct question or signals intent to order."""
    return bool(DIRECT_ASK_RE.search(text or ""))


def max_turns_for(direct: bool, is_biz: bool) -> int:
    """Max dialogue turns with one person under one post.

    Business accounts keep talking to direct questions (6 turns) and fade
    out of small talk after 4; personal accounts stop after 3.
    """
    return (6 if direct else 4) if is_biz else 3


def first_hour_reply_priority(post_ts, comment_text, now_ts):
    """Sort key for replies. Lower sorts first. Pure — unit-testable.
    (0, ...) comments under posts <1h old; (1, ...) everything else;
    direct questions before the rest.
    """
    age = now_ts - float(post_ts or now_ts)
    is_q = is_direct_ask(comment_text)
    if age <= FIRST_HOUR_S:
        return (0, 0 if is_q else 1, age)
    return (1, 0 if is_q else 1, age)


def _parse_post_ts(p):
    """Extracted verbatim from cmd_reply; None when unparsable."""
    try:
        raw_ts = str(p.get("timestamp") or "").strip()
        if raw_ts:
            if raw_ts.endswith("Z"):
                raw_ts = raw_ts[:-1] + "+00:00"
            elif len(raw_ts) >= 5 and raw_ts[-5] in "+-" and ":" not in raw_ts[-5:]:
                raw_ts = raw_ts[:-2] + ":" + raw_ts[-2:]
            return datetime.datetime.fromisoformat(raw_ts).timestamp()
    except Exception:
        pass
    return None


# --- quotas (mirror the env knobs bot.py honours) ---------------------------
SCOUT_DRAFTS_PER_DAY = int(os.environ.get("SCOUT_MAX_PER_DAY", "5"))
OUTREACH_MAX_PER_DAY = int(os.environ.get("OUTREACH_MAX", "12"))
APPROVAL_STALE_H = 24          # a pending approval older than this is an SLA breach
PENDING_REPLY_STALE_S = 3600   # a scheduled reply whose due time passed >1h ago
NO_REPLY_BREACH_S = 3 * 3600   # no reply for 3h in working hours (09:00-23:00)


def _day_start_ts(now=None):
    d = (now or datetime.datetime.now(ALMATY)).date()
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=ALMATY).timestamp())


class CommentManager:
    """Orchestrates bot.cmd_reply / cmd_followups / cmd_outreach / cmd_scout
    and records per-day stats + SLA breaches. `bot` is the imported bot
    module (passed in so this module never imports it)."""

    def __init__(self, bot):
        self.bot = bot

    # -- one cycle of each job (what server.py calls every minute) --------
    def run_reply_cycle(self, dry=False):
        before = self._replies_today()
        self.bot.cmd_reply(dry)
        after = self._replies_today()
        if after > before:
            self.bot.log_event("info", "comments",
                               f"жауаптар: +{after - before} бүгін барлығы {after}")
        return {"replies_today": after, "new": after - before}

    def run_followups(self):
        self.bot.cmd_followups()
        return {"followups": "ok"}

    def run_outreach(self):
        self.bot.cmd_outreach()
        return {"outreach": "ok"}

    def run_scout_drafts(self, dry=False):
        """One scout draft at most per call; bot.cmd_scout enforces the
        10:00-22:00 window and the 5/day cap."""
        res = self.bot.cmd_scout(dry)
        if isinstance(res, dict) and res.get("scout") == "drafted":
            self.bot.log_event("info", "scout",
                               f"черновик бөгде тредке: @{res.get('to')} "
                               f"(бүгін {res.get('n')}/{SCOUT_DRAFTS_PER_DAY})")
        return res

    # -- stats + SLA --------------------------------------------------------
    def _replies_today(self, now=None):
        start = _day_start_ts(now)
        rows = self.bot.db_rows("SELECT COUNT(*) FROM replies WHERE ts>=?", (start,))
        return (rows or [(0,)])[0][0]

    def daily_stats(self, now=None):
        """Grounded numbers for the coordinator's team report.

        Sources (all already written by the agent): replies table, approvals
        table, state.json (pending replies, scout/outreach counters).
        Comment timestamps are NOT stored anywhere, so reply latency in
        minutes cannot be computed from the DB — the SLA below uses the
        signals that do exist instead (see sla_breaches).
        """
        now = now or datetime.datetime.now(ALMATY)
        start = _day_start_ts(now)
        s = self.bot.load_state()
        pending_approvals = self.bot.db_rows(
            "SELECT COUNT(*), COALESCE(MIN(ts),0) FROM approvals WHERE status='pending'")
        n_appr, oldest_appr = (pending_approvals or [(0, 0)])[0]
        last_reply = self.bot.db_rows("SELECT MAX(ts) FROM replies")
        last_reply_ts = (last_reply or [(None,)])[0][0]
        scout = s.get("scout") or {}
        outreach = s.get("outreach") or {}
        return {
            "account": getattr(self.bot, "MY_USERNAME", ""),
            "date": now.date().isoformat(),
            "replies_today": self._replies_today(now),
            "pending_comments": len(s.get("pending") or {}),
            "pending_approvals": int(n_appr or 0),
            "oldest_pending_approval_ts": int(oldest_appr or 0),
            "last_reply_ts": last_reply_ts,
            "scout_drafts_today": int(scout.get("n", 0) or 0) if scout.get("day") == now.date().isoformat() else 0,
            "outreach_comments_today": int(outreach.get("n", 0) or 0) if outreach.get("day") == now.date().isoformat() else 0,
        }

    def sla_breaches(self, now=None):
        """List of human-readable SLA breaches (empty list = all good)."""
        now = now or datetime.datetime.now(ALMATY)
        now_ts = now.timestamp()
        st = self.daily_stats(now)
        out = []
        oldest = st["oldest_pending_approval_ts"]
        if st["pending_approvals"] and oldest and now_ts - oldest > APPROVAL_STALE_H * 3600:
            out.append(f"бекітуде {st['pending_approvals']} черновик, ең ескісі "
                       f"{int((now_ts - oldest) // 3600)} сағаттан бері күтіп тұр (>24 сағ)")
        s = self.bot.load_state()
        for rid, due in (s.get("pending") or {}).items():
            try:
                if now_ts - float(due) > PENDING_REPLY_STALE_S:
                    out.append(f"комментарий {str(rid)[:20]}… жауабы "
                               f"{int((now_ts - float(due)) // 60)} мин кешігіп жатыр (>60 мин)")
                    break
            except (TypeError, ValueError):
                continue
        if 9 <= now.hour < 23:
            last = st["last_reply_ts"]
            posts_today = (self.bot.db_rows(
                "SELECT COUNT(*) FROM posts WHERE ts>=?", (_day_start_ts(now),)) or [(0,)])[0][0]
            if posts_today and (not last or now_ts - last > NO_REPLY_BREACH_S):
                out.append("3 сағаттан бері ешқандай жауап жоқ (жұмыс уақытында, посттар шығып жатыр)")
        return out


# --- module-level wrappers (what server.py calls) ---------------------------
def run_reply_cycle(bot, dry=False):
    return CommentManager(bot).run_reply_cycle(dry)


def run_followups(bot):
    return CommentManager(bot).run_followups()


def run_outreach(bot):
    return CommentManager(bot).run_outreach()


def run_scout_drafts(bot, dry=False):
    return CommentManager(bot).run_scout_drafts(dry)


def daily_stats(bot, now=None):
    return CommentManager(bot).daily_stats(now)


def sla_breaches(bot, now=None):
    return CommentManager(bot).sla_breaches(now)
