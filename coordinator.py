#!/usr/bin/env python3
"""Coordinator — one of the six team roles (see scout/TEAM.md).

The coordinator does NOT post, reply or render anything. It runs once
a day in the supervisor process (server.py, 23:50 Almaty — the only
place that sees all three accounts' files at once) and:

  * collects every account's status via healthcheck.check_account
    (last post, posts today, plan done/skipped/failed, pending
    approvals, errors 24h, token days left) — with record=True so the
    silence rule actually writes its warn/health row;
  * adds the analyst's one-day digest per account (posts today,
    measured share, best post);
  * checks the three accounts' plans for slot collisions (two posts
    closer than COLLIDE_MIN — editorial_schedule already plans them
    collision-free, so any hit here means the plan was hand-edited or
    a worker re-planned);
  * checks the scout brief's freshness (angles last 6-8 days; an old
    brief means the scout owes a new one);
  * writes one file for the owner: scout/team-report-YYYY-MM-DD.md
    into the reports dir (default DATA_DIR/scout on the durable
    volume — NOT the repo scout/, whose image copy is lost on
    redeploy).

It never touches tokens, never publishes, never raises: a failed
collection degrades to a status="unknown" entry in the report.
"""
from __future__ import annotations

import datetime
import glob
import json
import os

import analyst
import editorial_schedule as es
import healthcheck

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

TEAM_ACCOUNTS = ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi")
REPORT_HOUR_MIN = (23, 50)   # write the daily report at/after 23:50 Almaty
BRIEF_MAX_AGE_DAYS = 8        # scout brief angles last ~6-8 days


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _fmt(ts):
    if not ts:
        return "—"
    try:
        return datetime.datetime.fromtimestamp(ts, ALMATY).strftime("%H:%M")
    except Exception:
        return "—"


def brief_freshness(scout_dir=None):
    """(filename, age_days, ok): newest scout-full-brief-*.md in scout_dir.

    scout_dir defaults to scout/ next to this file (the image copy in
    Railway). ok=False means the scout owes the team a fresh brief.
    """
    base = scout_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "scout")
    cands = sorted(glob.glob(os.path.join(base, "scout-full-brief-*.md")))
    if not cands:
        return None, None, False
    path = cands[-1]
    try:
        age = (datetime.datetime.now(ALMATY).date()
               - datetime.datetime.fromtimestamp(os.path.getmtime(path), ALMATY).date()).days
    except Exception:
        return os.path.basename(path), None, False
    return os.path.basename(path), age, age <= BRIEF_MAX_AGE_DAYS


def _oldest_approvals(data_dir, acct, now=None, limit=3):
    """Oldest pending approvals, read straight from agent_{acct}.db.
    Returns [{id, ts, username, comment, age_hours}] (oldest first).
    Never raises: a missing/unreadable DB means an empty list."""
    out = []
    try:
        import sqlite3
        path = os.path.join(data_dir, f"agent_{acct}.db")
        if not os.path.exists(path):
            return out
        con = sqlite3.connect(path)
        try:
            rows = con.execute(
                "SELECT id, ts, username, comment FROM approvals "
                "WHERE status='pending' ORDER BY ts ASC LIMIT ?",
                (limit,)).fetchall()
        finally:
            con.close()
        now_ts = int((now or datetime.datetime.now(ALMATY)).timestamp())
        for _id, ts, username, comment in rows:
            try:
                age = max(0, int((now_ts - int(ts or 0)) // 3600))
            except (TypeError, ValueError):
                age = 0
            out.append({"id": _id, "ts": ts, "username": username or "",
                        "comment": comment or "", "age_hours": age})
    except Exception:
        return []
    return out


def collect_account(data_dir, acct, now=None):
    """One account's status for the team report. Never raises."""
    now = now or datetime.datetime.now(ALMATY)
    date = now.date().isoformat()
    try:
        hc = healthcheck.check_account(data_dir, acct, now=now, record=True, alert=False)
    except Exception as e:  # healthcheck itself must never kill the report
        hc = {"account": acct, "status": "unknown", "issues": [
            {"severity": "crit", "code": "healthcheck_failed",
             "message": f"healthcheck орындалмады: {type(e).__name__}: {e}"}],
            "last_post": None, "posts_today": 0, "pending_approvals": 0,
            "errors_24h_total": 0, "plan": {}, "token": {}}
    plan = _read_json(os.path.join(data_dir, f"plan_{acct}.json"))
    digest = analyst.daily_digest(os.path.join(data_dir, f"agent_{acct}.db"), plan, date)
    return {"account": acct, "date": date, "health": hc, "plan": plan,
            "digest": digest,
            "oldest_approvals": _oldest_approvals(data_dir, acct, now=now)}


def check_slot_conflicts(plans, min_gap_s=None):
    """Cross-account slot collisions. plans: {acct: [unix timestamps]}.
    editorial_schedule plans them collision-free, so any hit is real news.
    Returns [{accounts, t1, t2, gap_min}] (empty = clean)."""
    gap = min_gap_s if min_gap_s is not None else es.collide_min() * 60
    flat = sorted((t, a) for a, ts in plans.items() for t in (ts or []))
    out = []
    for (t1, a1), (t2, a2) in zip(flat, flat[1:]):
        if a1 != a2 and 0 <= t2 - t1 < gap:
            out.append({"accounts": sorted((a1, a2)), "t1": t1, "t2": t2,
                        "gap_min": round((t2 - t1) / 60, 1)})
    return out


def build_team_report(date_str, statuses, conflicts, brief_info=None) -> str:
    """Daily team report in Kazakh (what the owner reads in the morning)."""
    brief_name, brief_age, brief_ok = brief_info or (None, None, False)
    lines = [f"# Команда есебі — {date_str}", ""]
    n_ok = sum(1 for s in statuses if (s.get("health") or {}).get("status") == "ok")
    lines.append(f"Аккаунт: {n_ok}/{len(statuses)} OK.")
    for st in statuses:
        hc = st.get("health") or {}
        dg = st.get("digest") or {}
        lp = hc.get("last_post") or {}
        plan = hc.get("plan") or {}
        lines.append("")
        lines.append(f"## @{st['account']} — {hc.get('status', '?')}")
        lines.append(f"- Пост бүгін: {dg.get('posts_today', hc.get('posts_today', 0))} "
                     f"(жоспар: {plan.get('slots', '—')} слот, орындалды {plan.get('done', '—')}, "
                     f"өткізілді {plan.get('skipped', '—')}, құлады {plan.get('failed', '—')}).")
        if lp:
            lines.append(f"- Соңғы пост: {lp.get('at', '—')} ({lp.get('kind', '')} "
                         f"{(lp.get('text') or '')[:60]}).")
        if dg.get("best_today"):
            b = dg["best_today"]
            lines.append(f"- Бүгінгі үздік: [{b['kind']}] {b['topic']} — "
                         f"{b['views']} қаралым, ER {b['er']}.")
        if dg.get("error"):
            lines.append(f"- Аналитик: {dg['error']}")
        if hc.get("pending_approvals"):
            lines.append(f"- Бекітуде: {hc['pending_approvals']} черновик.")
        for ap in st.get("oldest_approvals") or []:
            age = ap.get("age_hours")
            if age is None and ap.get("ts"):
                try:
                    ref = datetime.datetime.fromisoformat(date_str).replace(
                        hour=23, minute=50, tzinfo=ALMATY)
                    age = max(0, int((ref.timestamp() - ap["ts"]) // 3600))
                except Exception:
                    age = None
            age_txt = f"{age} сағаттан бері" if age is not None else "ұзақ уақыттан бері"
            comment = (ap.get("comment") or "")
            comment = comment[:60] + ("…" if len(comment) > 60 else "")
            lines.append(f"- Бекітуде ең ескісі: @{ap.get('username') or '?'}, "
                         f"{age_txt} («{comment}»).")
        if hc.get("errors_24h_total"):
            lines.append(f"- Қате 24 сағ: {hc['errors_24h_total']} "
                         f"({', '.join(f'{k}: {v}' for k, v in (hc.get('errors_24h') or {}).items())}).")
        tok = hc.get("token") or {}
        if tok.get("days_left") is not None:
            lines.append(f"- Токен: {tok['days_left']} күн қалды.")
        for i in hc.get("issues") or []:
            lines.append(f"- ⚠ [{i.get('severity')}] {i.get('code')}: {i.get('message')}")
    lines.append("")
    if conflicts:
        lines.append("## Слот қақтығыстары")
        for c in conflicts:
            lines.append(f"- {c['accounts'][0]} ↔ {c['accounts'][1]}: "
                         f"{_fmt(c['t1'])} vs {_fmt(c['t2'])} — {c['gap_min']} мин аралық.")
    else:
        lines.append("Слот қақтығысы жоқ.")
    lines.append("")
    if brief_name:
        lines.append(f"Скаут брифі: {brief_name}, жасы {brief_age} күн — "
                     + ("жарамды." if brief_ok else "ЕСКІ! Скаут жаңа бриф дайындауы керек."))
    else:
        lines.append("Скаут брифі табылмады — скаутқа хабарла.")
    lines.append("")
    lines.append("Ертеңгі жоспарды контент-менеджер таңертең құрады (жоспар "
                 "файлы әлі жоқ болса, бұл қалыпты — воркер оны 00:00-де жасайды).")
    return "\n".join(lines) + "\n"


def write_team_report(reports_dir, date_str, text) -> str:
    """Write scout/team-report-YYYY-MM-DD.md. Returns the path."""
    os.makedirs(reports_dir, exist_ok=True)
    path = os.path.join(reports_dir, f"team-report-{date_str}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def maybe_write_daily_report(data_dir, accounts=None, reports_dir=None,
                             now=None, scout_dir=None):
    """Write today's team report once, at/after 23:50 Almaty.

    Returns the path, or None when it is too early / already written /
    the collection failed. Never raises (the supervisor must not die
    because the report did).
    """
    try:
        now = now or datetime.datetime.now(ALMATY)
        if (now.hour, now.minute) < REPORT_HOUR_MIN:
            return None
        reports_dir = reports_dir or os.path.join(data_dir, "scout")
        date_str = now.date().isoformat()
        path = os.path.join(reports_dir, f"team-report-{date_str}.md")
        if os.path.exists(path):
            return None
        accts = list(accounts) if accounts else list(TEAM_ACCOUNTS)
        statuses = [collect_account(data_dir, a, now) for a in accts]
        plans = {}
        for st in statuses:
            plan = st.get("plan") or {}
            if plan.get("date") == date_str:
                plans[st["account"]] = plan.get("slots") or []
        text = build_team_report(date_str, statuses,
                                 check_slot_conflicts(plans),
                                 brief_freshness(scout_dir))
        return write_team_report(reports_dir, date_str, text)
    except Exception as e:
        print(f"coordinator: team report failed: {type(e).__name__}: {e}", flush=True)
        return None


# Alias used by server.py's supervisor loop.
def daily_tick(data_dir, accounts=None, reports_dir=None, now=None, scout_dir=None):
    return maybe_write_daily_report(data_dir, accounts, reports_dir, now, scout_dir)
