#!/usr/bin/env python3
"""Analyst — one of the six team roles (see scout/TEAM.md).

Reads ONLY what the agent already writes into its SQLite database
(agent_<acct>.db: posts, replies, events) and the daily plan
(plan_<acct>.json). No Threads API calls, no new secrets, no new store.

Once a week it writes scout/analytics-YYYY-MM-DD.md (reports dir,
default DATA_DIR/scout — the durable volume, NOT the repo scout/:
files the agent writes into the image copy of scout/ are lost on the
next redeploy; the repo scout/ stays the Muse → agent handoff channel):

  * how many posts went out vs the plan, how many slots failed/skipped;
  * which posts hit and which flopped (engagement = (likes + replies +
    reposts + shares + quotes) / views), per kind / topic / hour;
  * what to do more of and what to stop, in plain language the content
    manager and the scout can act on.

Honest-data rules (the analyst never invents numbers):

  * views/likes come from cmd_stats' /insights refresh (every 3h, only
    posts <30 days old). A post with views=0 or stats_ts=0 is "not
    measured yet" and is EXCLUDED from medians and hit/flop calls;
    the report always states the measured share (coverage).
  * a "hit" needs enough views to mean something (views >= 20);
    with fewer measured posts than 3 the report says so instead of
    ranking noise.
  * public Threads numbers are NOT available to the analyst — it sees
    only the agent's own DB. Competitor numbers stay the scout's job.
"""
from __future__ import annotations

import datetime
import os
import sqlite3
import statistics

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

MIN_VIEWS_FOR_RANK = 20      # below this, engagement rate is noise
MIN_MEASURED_FOR_RANKS = 3   # below this, no hit/flop ranking at all
DAYS_DEFAULT = 7


def engagement_rate(views, likes=0, replies=0, reposts=0, shares=0, quotes=0) -> float:
    """Interactions per view. 0 when the post has no measured views."""
    try:
        v = float(views or 0)
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return 0.0
    total = sum(float(x or 0) for x in (likes, replies, reposts, shares, quotes))
    return total / v


def classify_post(er: float, med_er: float) -> str:
    """хит / орташа / әлсіз — against the week's own median, never absolute."""
    if med_er and med_er > 0:
        if er >= 2 * med_er:
            return "хит"
        if er <= 0.5 * med_er:
            return "әлсіз"
        return "орташа"
    if er >= 0.05:
        return "хит"
    if er < 0.01:
        return "әлсіз"
    return "орташа"


def _almaty_day_start(day: datetime.date) -> int:
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=ALMATY).timestamp())


def _hour(ts: int) -> int:
    return datetime.datetime.fromtimestamp(ts, ALMATY).hour


def summarize_posts(rows, days=DAYS_DEFAULT, now_ts=None):
    """Summarise a list of post dicts (keys: id, ts, kind, topic, text,
    views, likes, replies, reposts, quotes, shares, stats_ts, deleted).

    Returns a JSON-serialisable dict. Measured = not deleted, views > 0
    and stats_ts > 0. Everything ranked uses measured posts only.
    """
    now_ts = now_ts if now_ts is not None else int(datetime.datetime.now(ALMATY).timestamp())
    start = now_ts - days * 86400
    window = [r for r in (rows or [])
              if r.get("ts", 0) >= start and not r.get("deleted")]
    measured = [r for r in window if (r.get("views") or 0) > 0 and (r.get("stats_ts") or 0) > 0]
    measured = [dict(r, _er=engagement_rate(r.get("views"), r.get("likes"),
                                            r.get("replies"), r.get("reposts"),
                                            r.get("shares"), r.get("quotes")))
                for r in measured]
    med_er = statistics.median([r["_er"] for r in measured]) if measured else 0.0
    med_views = statistics.median([r["views"] for r in measured]) if measured else 0
    ranked = [r for r in measured if r["views"] >= MIN_VIEWS_FOR_RANK]
    ranked.sort(key=lambda r: -r["_er"])
    for r in ranked:
        r["verdict"] = classify_post(r["_er"], med_er)
    ranked_enough = len(ranked) >= MIN_MEASURED_FOR_RANKS
    # Honest-data rule: with too few measured posts the ranking is noise,
    # so best/worst stay empty even though the rows exist.
    best = ranked[:3] if ranked_enough else []
    worst = ranked[-3:][::-1] if ranked_enough else []
    by_kind: dict[str, dict] = {}
    for r in measured:
        k = (r.get("kind") or "—") or "—"
        b = by_kind.setdefault(k, {"n": 0, "views": 0, "er_sum": 0.0})
        b["n"] += 1
        b["views"] += r["views"] or 0
        b["er_sum"] += r["_er"]
    for b in by_kind.values():
        b["avg_er"] = b["er_sum"] / b["n"] if b["n"] else 0.0
        del b["er_sum"]
    by_hour: dict[int, list[float]] = {}
    for r in measured:
        by_hour.setdefault(_hour(r["ts"]), []).append(r["_er"])
    best_hours = sorted(
        ((h, sum(v) / len(v), len(v)) for h, v in by_hour.items() if len(v) >= 2),
        key=lambda t: -t[1])[:3]
    return {
        "days": days,
        "posts_total": len(window),
        "posts_measured": len(measured),
        "coverage": (len(measured) / len(window)) if window else 0.0,
        "total_views": sum(r["views"] or 0 for r in measured),
        "total_likes": sum(r.get("likes") or 0 for r in measured),
        "total_replies": sum(r.get("replies") or 0 for r in measured),
        "total_reposts": sum(r.get("reposts") or 0 for r in measured),
        "median_er": round(med_er, 4),
        "median_views": med_views,
        "ranked_enough": ranked_enough,
        "best": [{"id": r["id"], "kind": r.get("kind") or "", "topic": (r.get("topic") or "")[:80],
                  "views": r["views"], "er": round(r["_er"], 4), "verdict": r["verdict"]}
                 for r in best],
        "worst": [{"id": r["id"], "kind": r.get("kind") or "", "topic": (r.get("topic") or "")[:80],
                   "views": r["views"], "er": round(r["_er"], 4), "verdict": r["verdict"]}
                  for r in worst],
        "by_kind": by_kind,
        "best_hours": [{"hour": h, "avg_er": round(e, 4), "n": n} for h, e, n in best_hours],
        "stats_fresh_ts": max((r.get("stats_ts") or 0 for r in measured), default=0),
    }


def analyze_account_db(db_path, plan=None, date=None, days=DAYS_DEFAULT):
    """Full weekly analysis for one account from its DB file + plan dict.

    Returns {"account", "date", "plan", "posts", "replies"} or
    {"error": ...} when the DB is missing/unreadable (never raises).
    """
    date = date or datetime.datetime.now(ALMATY).date().isoformat()
    acct = ""
    if not db_path or not os.path.exists(db_path):
        return {"account": acct, "date": date, "error": f"DB жоқ: {db_path}"}
    try:
        c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            c.execute("PRAGMA query_only=ON")
            cols = [r[1] for r in c.execute("PRAGMA table_info(posts)")]
            if not cols:
                return {"account": acct, "date": date, "error": "posts кестесі жоқ"}
            rows = [dict(zip(cols, r)) for r in c.execute(
                "SELECT * FROM posts ORDER BY ts DESC LIMIT 500")]
            try:
                n_replies = c.execute(
                    "SELECT COUNT(*) FROM replies WHERE ts>=?",
                    (_almaty_day_start(datetime.date.fromisoformat(date)) - (days - 1) * 86400,)).fetchone()[0]
            except Exception:
                n_replies = 0
        finally:
            c.close()
    except Exception as e:
        return {"account": acct, "date": date, "error": f"DB оқылмады: {type(e).__name__}: {e}"}
    plan = plan or {}
    slots = plan.get("slots") or []
    done = set(plan.get("done") or [])
    skipped = set(plan.get("skipped") or [])
    failed = [f for f in (plan.get("failed") or []) if isinstance(f, dict)]
    return {
        "account": acct,
        "date": date,
        "plan": {
            "slots": len(slots),
            "done": len([t for t in slots if t in done]),
            "skipped": len([t for t in slots if t in skipped]),
            "failed": len(failed),
            "failed_last": failed[-1] if failed else None,
        },
        "posts": summarize_posts(rows, days=days),
        "replies_7d": int(n_replies or 0),
    }


def daily_digest(db_path, plan=None, date=None):
    """Compact one-day numbers for the coordinator's team report."""
    date = date or datetime.datetime.now(ALMATY).date().isoformat()
    try:
        day = datetime.date.fromisoformat(date)
    except ValueError:
        return {"date": date, "error": "қате күн"}
    start = _almaty_day_start(day)
    out = {"date": date, "posts_today": 0, "measured_today": 0, "best_today": None,
           "views_today": 0, "replies_today": 0, "error": None}
    if not db_path or not os.path.exists(db_path):
        out["error"] = f"DB жоқ: {db_path}"
        return out
    try:
        c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            rows = c.execute(
                "SELECT id, ts, kind, topic, views, likes, replies, reposts, quotes, shares, stats_ts "
                "FROM posts WHERE ts>=? AND ts<? AND COALESCE(deleted,0)=0",
                (start, start + 86400)).fetchall()
            out["posts_today"] = len(rows)
            measured = [r for r in rows if (r[4] or 0) > 0 and (r[10] or 0) > 0]
            out["measured_today"] = len(measured)
            out["views_today"] = sum(r[4] or 0 for r in measured)
            out["replies_today"] = sum(r[6] or 0 for r in measured)
            if measured:
                best = max(measured, key=lambda r: engagement_rate(
                    r[4], r[5], r[6], r[7], r[9], r[8]))
                out["best_today"] = {"id": best[0], "kind": best[2] or "",
                                     "topic": (best[3] or "")[:80], "views": best[4],
                                     "er": round(engagement_rate(
                                         best[4], best[5], best[6], best[7], best[9], best[8]), 4)}
        finally:
            c.close()
    except Exception as e:
        out["error"] = f"DB оқылмады: {type(e).__name__}: {e}"
    plan = plan or {}
    out["planned_slots"] = len(plan.get("slots") or [])
    out["failed_today"] = len(plan.get("failed") or [])
    out["skipped_today"] = len(plan.get("skipped") or [])
    return out


def render_weekly_markdown(summary, account, date_str) -> str:
    """Weekly analytics report in Kazakh (what the scout and the content
    manager must act on). Numbers the DB cannot support are marked as
    'өлшенбеген', never invented."""
    p = summary.get("posts") or {}
    plan = summary.get("plan") or {}
    lines = [
        f"# Аналитика — @{account} — {date_str} (соңғы {p.get('days', DAYS_DEFAULT)} күн)",
        "",
        f"Пост: {p.get('posts_total', 0)} (жоспар: слот {plan.get('slots', '—')}, "
        f"орындалды {plan.get('done', '—')}, өткізілді {plan.get('skipped', '—')}, "
        f"құлады {plan.get('failed', '—')}). "
        f"Жауаптар: {summary.get('replies_7d', 0)}.",
        f"Өлшенген пост: {p.get('posts_measured', 0)}/{p.get('posts_total', 0)} "
        f"({round(100 * p.get('coverage', 0))}%) — қалғаны әлі өлшенбеген "
        f"(cmd_stats 3 сағат сайын жаңартады).",
        f"Қаралым: {p.get('total_views', 0)}, лайк: {p.get('total_likes', 0)}, "
        f"коммент: {p.get('total_replies', 0)}, репост: {p.get('total_reposts', 0)}. "
        f"Медианалық engagement: {p.get('median_er', 0)} (медианалық қаралым: {p.get('median_views', 0)}).",
        "",
    ]
    if not p.get("ranked_enough"):
        lines.append("Хит/әлсіз рейтингі жоқ: өлшенген пост аз (кемі 3 керек) — "
                     "сандар шу, рейтинг ойдан шығарылмайды.")
    else:
        lines.append("## Хиттер")
        for b in p.get("best") or []:
            lines.append(f"- [{b['kind']}] {b['topic']} — {b['views']} қаралым, "
                         f"ER {b['er']} ({b['verdict']})")
        lines.append("")
        lines.append("## Әлсіз посттар")
        for w in p.get("worst") or []:
            lines.append(f"- [{w['kind']}] {w['topic']} — {w['views']} қаралым, "
                         f"ER {w['er']} ({w['verdict']})")
    lines.append("")
    lines.append("## Түр бойынша")
    for kind, b in sorted((p.get("by_kind") or {}).items(), key=lambda kv: -kv[1]["avg_er"]):
        lines.append(f"- {kind}: {b['n']} пост, орташа ER {round(b['avg_er'], 4)}, "
                     f"{b['views']} қаралым")
    if p.get("best_hours"):
        lines.append("")
        lines.append("## Ең жақсы сағаттар (Алматы)")
        for h in p["best_hours"]:
            lines.append(f"- {h['hour']:02d}:00 — орташа ER {h['avg_er']} ({h['n']} пост)")
    lines.append("")
    lines.append("## Не істеу керек")
    if p.get("ranked_enough") and p.get("best"):
        lines.append(f"- Көбірек: {p['best'][0]['kind']} — {p['best'][0]['topic']}.")
    if p.get("ranked_enough") and p.get("worst"):
        lines.append(f"- Азайту/тоқтату: {p['worst'][0]['kind']} — {p['worst'][0]['topic']}.")
    if plan.get("failed"):
        lines.append(f"- Құлаған слоттар: {plan['failed']} — себебі plan.failed ішінде, "
                     f"қайталанса контент-менеджерге хабарла.")
    if p.get("coverage", 0) < 0.5:
        lines.append("- Өлшенген пост аз (<50%) — cmd_stats жұмыс істеп тұрғанын тексер.")
    lines.append("- Бұл есепті скаут келесі брифте, ал контент-менеджер келесі жоспарда ескеруі керек.")
    return "\n".join(lines) + "\n"


def write_weekly_report(reports_dir, account, date_str, text) -> str:
    """Write scout/analytics-YYYY-MM-DD-<acct>.md into the reports dir
    (durable volume). Returns the path. Never raises."""
    os.makedirs(reports_dir, exist_ok=True)
    path = os.path.join(reports_dir, f"analytics-{date_str}-{account}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path
