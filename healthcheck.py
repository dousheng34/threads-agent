#!/usr/bin/env python3
"""Health-check for threads-agent (dousheng34/threads-agent, main @ fbb2197).

Reads ONLY data the agent already writes into DATA_DIR (default /data) —
no new store, no new secrets, no Threads API calls, token files are never
read (only token_meta_*.json expiry is inspected):

  agent_{acct}.db   SQLite (WAL): posts, replies, events, approvals, kv, alerts
  plan_{acct}.json  today's slots/done/skipped/roles (editorial_schedule v5)
  state_{acct}.json replied/post_ids (secondary source, not used for last post)
  token_meta_{acct}.json  {fp, obtained, long, expires, checked}

Per account it reports: last post (time + ID), posts today (Almaty),
last reply to a comment, pending approvals, errors/warnings in the last
24h (by kind, with the latest messages), token days left, today's plan
(slots done / skipped / next), and file freshness (db/plan/state mtimes).

Silence rule ("no post for 3h in working hours 09:00-23:00 Almaty"):
  fires ONLY when all three hold at check time:
    1. now is inside 09:00-23:00 Asia/Almaty,
    2. the last post is older than SILENCE_HOURS (default 3),
    3. a plan slot was due inside the last 3h and is still not posted
       (it sits in plan["skipped"] — due_slot() moves overdue slots there
       after MAX_LATE_MIN=25 min — or it is overdue and unprocessed).
       A skipped slot counts as missed even when due_slot() also left it
       in plan["done"] (B1 fix): done alone no longer hides a miss.
  This is plan-anchored on purpose: 5 slots/day over ~14h means normal
  gaps of 2-3h, so a bare wall-clock gap alone would false-positive.
  Outside working hours, or before the first slot of the day, no alert.

Recording / alerting (same mechanisms bot.py already uses):
  --record (default ON): one row into the same events table
      (level='warn', kind='health', msg='...'), deduped: at most one
      silence row per account per 3h. This is how the event shows up in
      the admin UI (System -> health / events) and in Railway logs.
  --alert: send via Telegram with the SAME env vars bot.py uses
      (TG_BOT_TOKEN + TG_CHAT_ID, already set in Railway Variables).
      Dedup uses the same alerts table (key "tg:health:<code>:<acct>",
      TTL 6h for silence, 20h for token expiry — same TTLs as
      bot.tg_alert / token_maint). Without those env vars it is a no-op
      and the script says so; nothing else is needed to enable it.

Usage (inside the Railway container, where /data lives):
  python3 healthcheck.py                     # human summary, exit 0/1/2
  python3 healthcheck.py --json              # machine-readable JSON
  python3 healthcheck.py --account studentswork.kz
  python3 healthcheck.py --alert             # also send Telegram alerts
  python3 healthcheck.py --no-record         # dry run, writes nothing
  python3 healthcheck.py --admin-url https://<RAILWAY_PUBLIC_DOMAIN>
                                             # also check /healthz (public,
                                             # no password) and report build

Exit codes: 0 = ok, 1 = warn, 2 = crit (silence, expired token, DB unreadable).

Wiring (no server.py change needed): bot.py side_tick() already runs
hourly jobs (token_maint every 3600s). Add one entry — see INTEGRATION
in README.md — so the check runs inside each worker every hour:
  ("health", health_tick, 3600)
health_tick() is import-safe: it imports this file lazily and never
imports bot (no circular import, works standalone too).
"""

from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
DEFAULT_ACCOUNTS = ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi")

WORK_START_MIN = 9 * 60    # 09:00 Almaty (task requirement)
WORK_END_MIN = 23 * 60     # 23:00 Almaty (task requirement)
SILENCE_HOURS = 3.0
TOKEN_WARN_DAYS = 7.0
BRIEF_STALE_DAYS = 6
TG_SILENCE_TTL = 6 * 3600          # same as bot.log_event repeated-error alert
TG_TOKEN_TTL = 20 * 3600           # same as bot.token_maint tokexp alert
RECORD_DEDUP_S = 3 * 3600

CRIT_KINDS = ("token", "auth", "publish", "claude", "carousel")  # bot.log_event crit kinds


def _now_ts(now=None):
    return time.time() if now is None else float(now)


def _almaty_day_start_ts(now_ts):
    d = datetime.datetime.fromtimestamp(now_ts, ALMATY).date()
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=ALMATY).timestamp())


def _fmt(ts):
    if not ts:
        return "—"
    return datetime.datetime.fromtimestamp(ts, ALMATY).strftime("%Y-%m-%d %H:%M")


def _in_work_window(now_ts):
    d = datetime.datetime.fromtimestamp(now_ts, ALMATY)
    return WORK_START_MIN <= d.hour * 60 + d.minute < WORK_END_MIN


def discover_accounts(data_dir):
    """Accounts = agent_*.db files on the volume; env override; else defaults."""
    raw = os.environ.get("THREADS_ACCOUNTS", "").strip()
    if raw:
        return [a.strip().lstrip("@") for a in raw.split(",") if a.strip()]
    found = sorted(
        os.path.basename(f)[6:-3]
        for f in glob.glob(os.path.join(data_dir, "agent_*.db"))
    )
    return found or list(DEFAULT_ACCOUNTS)


def _ro(db_path):
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)


def _rw(db_path):
    c = sqlite3.connect(db_path, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=15000")
    return c


def _has_table(c, name):
    try:
        return c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None
    except sqlite3.Error:
        return False


def _one(c, sql, args=()):
    try:
        r = c.execute(sql, args).fetchone()
        return r[0] if r else None
    except sqlite3.Error:
        return None


def _rows(c, sql, args=()):
    try:
        return c.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _record_event(db_path, code, msg, now_ts):
    """Insert one warn/health row, deduped per account+code per 3h. Returns True if written."""
    try:
        c = _rw(db_path)
        try:
            if not _has_table(c, "events"):
                return False
            n = _one(
                c,
                "SELECT COUNT(*) FROM events WHERE kind='health' AND ts>? AND msg LIKE ?",
                (int(now_ts) - RECORD_DEDUP_S, f"%[{code}]%"),
            )
            if n:
                return False
            c.execute(
                "INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                (int(now_ts), "warn", "health", f"[{code}] {msg}"[:600]),
            )
            c.commit()
            return True
        finally:
            c.close()
    except Exception:
        return False


def _tg_send(acct, key, text, ttl, db_path, now_ts):
    """Telegram alert with bot.py-compatible dedup via the alerts table.

    Returns "sent" | "deduped" | "disabled" (no TG_BOT_TOKEN/TG_CHAT_ID).
    Never raises.
    """
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not chat:
        return "disabled"
    full_key = f"tg:health:{key}:{acct}"
    try:
        c = _rw(db_path)
        try:
            if _has_table(c, "alerts"):
                r = _one(c, "SELECT ts FROM alerts WHERE key=?", (full_key,))
                if r and now_ts - (r or 0) < ttl:
                    return "deduped"
                c.execute(
                    "INSERT OR REPLACE INTO alerts(key, ts) VALUES(?,?)",
                    (full_key, int(now_ts)),
                )
                c.commit()
        finally:
            c.close()
    except Exception:
        pass
    try:
        payload = json.dumps(
            {"chat_id": chat, "text": f"[{acct}] {text}"[:3500],
             "disable_web_page_preview": "true"},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            data=payload, headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return "sent" if r.status == 200 else "failed"
    except Exception:
        return "failed"


def _latest_brief(data_dir, now_ts):
    """Newest scout-full-brief-*.md, DATA_DIR/scout first, repo scout/ as
    fallback (the live volume wins when a brief was synced there).
    Returns {"name", "age_days"} or None. The date comes from the
    filename (YYYY-MM-DD) when present, else from the file mtime.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(data_dir, "scout"), os.path.join(here, "scout")]
    seen = set()
    for d in dirs:
        if os.path.abspath(d) in seen:
            continue
        seen.add(os.path.abspath(d))
        best = None
        for path in glob.glob(os.path.join(d, "scout-full-brief-*.md")):
            m = re.search(r"(\d{4}-\d{2}-\d{2})", os.path.basename(path))
            if m:
                try:
                    y, mo, da = (int(x) for x in m.group(1).split("-"))
                    ts = int(datetime.datetime(y, mo, da, tzinfo=ALMATY).timestamp())
                except ValueError:
                    ts = os.path.getmtime(path)
            else:
                ts = os.path.getmtime(path)
            if best is None or ts > best["ts"]:
                best = {"ts": ts, "name": os.path.basename(path)}
        if best is not None:
            return {"name": best["name"], "age_days": round((now_ts - best["ts"]) / 86400, 1)}
    return None


def check_account(data_dir, acct, now=None, record=True, alert=False):
    """Check one account. Returns a dict (JSON-serialisable)."""
    now_ts = _now_ts(now)
    day_start = _almaty_day_start_ts(now_ts)
    db_path = os.path.join(data_dir, f"agent_{acct}.db")
    plan_path = os.path.join(data_dir, f"plan_{acct}.json")
    state_path = os.path.join(data_dir, f"state_{acct}.json")
    meta_path = os.path.join(data_dir, f"token_meta_{acct}.json")
    token_path = os.path.join(data_dir, f"token_{acct}.txt")

    res = {
        "account": acct,
        "checked_at": _fmt(now_ts),
        "status": "ok",
        "issues": [],          # {"severity": "warn"|"crit", "code": str, "message": str}
        "notes": [],           # informational, never changes the status
        "last_post": None,     # {"id", "ts", "at", "kind", "text"}
        "posts_today": 0,
        "last_reply": None,    # {"ts", "at", "username"}
        "pending_approvals": 0,
        "oldest_pending_approval": None,  # {"ts", "age_hours"} when any pending
        "brief": None,         # {"name", "age_days"} of the newest scout brief
        "errors_24h": {},
        "errors_24h_total": 0,
        "warns_24h": 0,
        "latest_errors": [],
        "token": {"file_exists": os.path.exists(token_path), "days_left": None},
        "plan": {"date": None, "slots": 0, "done": 0, "skipped": 0, "next_slot": None},
        "freshness": {},
        "api_caps": None,
    }

    def issue(sev, code, msg):
        res["issues"].append({"severity": sev, "code": code, "message": msg})
        if sev == "crit":
            res["status"] = "crit"
        elif res["status"] != "crit":
            res["status"] = "warn"

    # ---- freshness: file mtimes (worker-alive proxy; no new heartbeat file) ----
    for label, path in (("db", db_path), ("plan", plan_path), ("state", state_path)):
        res["freshness"][label] = _fmt(os.path.getmtime(path)) if os.path.exists(path) else None

    # ---- plan for today ----
    plan = _read_json(plan_path) or {}
    today = datetime.datetime.fromtimestamp(now_ts, ALMATY).date().isoformat()
    slots = plan.get("slots") or []
    done = set(plan.get("done") or [])
    skipped = set(plan.get("skipped") or [])
    if plan.get("date") == today:
        failed = [f for f in (plan.get("failed") or []) if isinstance(f, dict)]
        res["plan"] = {
            "date": plan.get("date"),
            "slots": len(slots),
            "done": len([t for t in slots if t in done]),
            "skipped": len([t for t in slots if t in skipped]),
            "failed": len(failed),
            "failed_last": failed[-1] if failed else None,
            "next_slot": _fmt(min([t for t in slots if t > now_ts], default=None)),
            "roles": plan.get("roles") or {},
        }
        if failed:
            last = failed[-1]
            issue("warn", "slot_failed",
                  f"слот { _fmt(last.get('slot'))} ({last.get('role') or '-'}/{last.get('kind') or '-'}) "
                  f"не опубликован — генерация дала пусто: {str(last.get('reason') or '')[:200]}")
    else:
        issue("warn", "no_plan",
              f"бүгінгі plan_{acct}.json жоқ/ескі (date={plan.get('date')}); "
              "воркер жоспар құрмаған болуы мүмкін")

    # ---- database ----
    if not os.path.exists(db_path):
        issue("crit", "no_db", f"agent_{acct}.db жоқ — воркер бұл аккаунтта әлі жұмыс істемеген")
        return res
    try:
        c = _ro(db_path)
    except sqlite3.Error as e:
        issue("crit", "db_unreadable", f"agent_{acct}.db оқылмады: {e}")
        return res
    last_carousel_ts = 0
    last_error_ts = {}
    try:
        if _has_table(c, "posts"):
            row = None
            try:
                row = c.execute(
                    "SELECT id, ts, kind, text FROM posts "
                    "WHERE COALESCE(deleted,0)=0 ORDER BY ts DESC LIMIT 1"
                ).fetchone()
            except sqlite3.Error:
                # DBs created before the `deleted` column existed.
                row = None
            if row is None:
                try:
                    row = c.execute(
                        "SELECT id, ts, kind, text FROM posts ORDER BY ts DESC LIMIT 1"
                    ).fetchone()
                except sqlite3.Error:
                    row = None
            if row:
                res["last_post"] = {"id": row[0], "ts": row[1], "at": _fmt(row[1]),
                                    "kind": row[2] or "", "text": (row[3] or "")[:120]}
                res["posts_today"] = _one(
                    c, "SELECT COUNT(*) FROM posts WHERE ts>=?", (day_start,)) or 0
            try:
                last_carousel_ts = _one(
                    c, "SELECT MAX(ts) FROM posts WHERE COALESCE(deleted,0)=0 AND kind LIKE 'карусель%'"
                ) or 0
            except sqlite3.Error:
                last_carousel_ts = _one(
                    c, "SELECT MAX(ts) FROM posts WHERE kind LIKE 'карусель%'"
                ) or 0
        if _has_table(c, "replies"):
            r = c.execute(
                "SELECT ts, username FROM replies ORDER BY ts DESC LIMIT 1").fetchone()
            if r:
                res["last_reply"] = {"ts": r[0], "at": _fmt(r[0]), "username": r[1]}
        if _has_table(c, "approvals"):
            res["pending_approvals"] = _one(
                c, "SELECT COUNT(*) FROM approvals WHERE status='pending'") or 0
            oldest = _one(c, "SELECT MIN(ts) FROM approvals WHERE status='pending'")
            if oldest:
                age_h = (now_ts - oldest) / 3600
                res["oldest_pending_approval"] = {"ts": oldest, "age_hours": round(age_h, 1)}
                if age_h > 24:
                    issue("warn", "approval_stale",
                          f"бекітуде {age_h:.0f} сағаттан астам тұрған жауап бар "
                          f"(ең ескісі { _fmt(oldest)}) — қолмен тексеріңіз")
        if _has_table(c, "events"):
            since = int(now_ts) - 24 * 3600
            for kind, n, max_ts in _rows(
                c, "SELECT kind, COUNT(*), MAX(ts) FROM events WHERE level='error' AND ts>? GROUP BY kind",
                (since,)):
                res["errors_24h"][kind] = n
                if max_ts:
                    last_error_ts[kind] = max_ts
            res["errors_24h_total"] = sum(res["errors_24h"].values())
            res["warns_24h"] = _one(
                c, "SELECT COUNT(*) FROM events WHERE level='warn' AND ts>?", (since,)) or 0
            for ts, kind, msg in _rows(
                c, "SELECT ts, kind, msg FROM events WHERE level='error' AND ts>? "
                   "ORDER BY ts DESC LIMIT 3", (since,)):
                res["latest_errors"].append({"at": _fmt(ts), "kind": kind, "msg": (msg or "")[:200]})
        if _has_table(c, "kv"):
            caps = _one(c, "SELECT v FROM kv WHERE k='token_caps'")
            if caps:
                try:
                    res["api_caps"] = json.loads(caps)
                except Exception:
                    res["api_caps"] = {"raw": str(caps)[:200]}
    finally:
        c.close()

    # ---- token expiry (meta only; token file content is never read) ----
    meta = _read_json(meta_path) or {}
    expires = meta.get("expires") or 0
    if expires:
        days_left = (expires - now_ts) / 86400
        res["token"]["days_left"] = round(days_left, 1)
        res["token"]["long_lived"] = bool(meta.get("long"))
        if days_left <= 0:
            issue("crit", "token_expired",
                  f"Threads токенінің мерзімі өтіп кеткен ({days_left:.1f} күн)")
        elif days_left < TOKEN_WARN_DAYS:
            issue("warn", "token_expiring",
                  f"Threads токені {days_left:.1f} күннен кейін бітеді")
    elif not res["token"]["file_exists"]:
        # No meta AND no token file. But a DB with posts/replies/events
        # proves the worker HAS run with a token before (backup.py copies
        # token_meta but NOT token_*.txt by default, so a restored copy
        # legitimately lacks the file) — warn only for a never-started
        # account, otherwise just note it.
        had_activity = bool(res["last_post"] or res["last_reply"]
                            or res["errors_24h_total"] or res["warns_24h"]
                            or res["posts_today"])
        if had_activity:
            res["notes"].append("token файлы мен token_meta жоқ (көшірме/бэкап болуы мүмкін — "
                                "токен Railway Variables-та жатыр)")
        else:
            issue("warn", "no_token",
                  "token файлы да, token_meta да жоқ — супервизор токен күтіп тұр")
    if isinstance(res.get("api_caps"), dict) and res["api_caps"].get("ok") is False:
        caps = res["api_caps"]
        issue("crit" if caps.get("code") in (401, 403) else "warn", "token_audit_failed",
              f"token_audit: ok=false (code={caps.get('code')}, "
              f"{str(caps.get('error') or '')[:120]})")

    # ---- errors in the last 24h ----
    for kind, n in sorted(res["errors_24h"].items()):
        if kind == "carousel" and last_carousel_ts and last_error_ts.get("carousel") and last_carousel_ts > last_error_ts["carousel"]:
            issue("warn", f"errors_{kind}",
                  f"соңғы 24 сағатта '{kind}' қатесі {n} рет (кейін {_fmt(last_carousel_ts)} карусель сәтті шықты)")
        else:
            sev = "crit" if kind in CRIT_KINDS else "warn"
            issue(sev, f"errors_{kind}",
                  f"соңғы 24 сағатта '{kind}' қатесі {n} рет")
    if "403" in json.dumps(res["latest_errors"], ensure_ascii=False):
        issue("warn", "api_403",
              "соңғы қателерде 403 бар — Threads API рұқсаты/токен тексерілсін "
              "(admin.py extras() та 'blocked_403' деп көрсетеді)")

    # ---- scout brief freshness: older than 6 days -> warn (brief_stale) ----
    brief = _latest_brief(data_dir, now_ts)
    res["brief"] = brief
    if brief is None:
        res["notes"].append("скаут брифі табылмады (scout/scout-full-brief-*.md)")
    elif brief["age_days"] > BRIEF_STALE_DAYS:
        issue("warn", "brief_stale",
              f"скаут брифі ескі: {brief['name']} ({brief['age_days']} күн) — жаңа бриф керек")

    # ---- silence rule: no post for 3h in working hours, plan-anchored ----
    last_post_ts = (res["last_post"] or {}).get("ts")
    in_window = _in_work_window(now_ts)
    gap_h = (now_ts - last_post_ts) / 3600 if last_post_ts else None
    missed_recent = []
    if plan.get("date") == today:
        for t in slots:
            # B1: a slot counts as missed when it is not done OR when it is
            # skipped — due_slot() marks overdue slots done AND skipped,
            # so `t not in done` alone never sees a skipped slot.
            if now_ts - 3 * 3600 <= t <= now_ts and (t not in done or t in skipped):
                missed_recent.append(t)
    res["silence"] = {
        "in_work_window": in_window,
        "gap_hours": round(gap_h, 1) if gap_h is not None else None,
        "missed_slots_last_3h": [_fmt(t) for t in missed_recent],
    }
    if in_window and gap_h is not None and gap_h > SILENCE_HOURS and missed_recent:
        msg = (f"3 сағаттан астам пост жоқ ({gap_h:.1f} сағ; соңғы пост "
               f"{res['last_post']['at']}, ID {res['last_post']['id']}); "
               f"өткізілген слоттар: {', '.join(res['silence']['missed_slots_last_3h'])}")
        issue("crit", "no_post_3h", msg)
        if record:
            _record_event(db_path, "no_post_3h", msg, now_ts)
        if alert:
            st = _tg_send(acct, "no_post_3h",
                          f"⚠️ 3 сағаттан астам пост жоқ ({gap_h:.1f} сағ). "
                          f"Соңғы пост: {res['last_post']['at']}. "
                          f"Railway → threads-agent → Logs тексеріңіз.", TG_SILENCE_TTL,
                          db_path, now_ts)
            res.setdefault("alerts", {})["no_post_3h"] = st
    elif in_window and last_post_ts is None and plan.get("date") == today and missed_recent:
        issue("warn", "no_posts_recorded",
              "posts кестесінде әлі бірде-бір пост жоқ, бірақ бүгін слот өткізілген")

    # ---- token-expiry Telegram alert (same TTL as bot.token_maint) ----
    if alert and res["token"]["days_left"] is not None and res["token"]["days_left"] < TOKEN_WARN_DAYS:
        st = _tg_send(acct, "tokexp",
                      f"⏳ Threads токенінің мерзімі {res['token']['days_left']:.0f} күннен кейін "
                      "бітеді. Жаңа токен керек болуы мүмкін (Railway → THREADS_TOKEN).",
                      TG_TOKEN_TTL, db_path, now_ts)
        res.setdefault("alerts", {})["tokexp"] = st

    return res


def check_admin(admin_url):
    """GET <admin_url>/healthz (public, no password). Returns dict, never raises."""
    url = (admin_url or "").rstrip("/") + "/healthz"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            body = json.loads(r.read().decode("utf-8"))
        return {"ok": bool(body.get("ok")), "accounts": body.get("accounts") or [],
                "build": body.get("build"), "url": url}
    except Exception as e:
        return {"ok": False, "accounts": [], "build": None, "url": url,
                "error": f"{type(e).__name__}: {str(e)[:160]}"}


def health_tick(data_dir=None, acct=None, now=None):
    """Hourly hook for bot.py side_tick(): silence + token check for one account.

    Writes warn/health into events and sends Telegram alerts via the same
    TG_BOT_TOKEN/TG_CHAT_ID env vars (deduped, no-op without them).
    Returns a short log line or None. Never raises.
    """
    try:
        data_dir = data_dir or os.environ.get("DATA_DIR", "/data")
        acct = acct or os.environ.get("THREADS_ACCOUNT", "")
        if not acct:
            return None
        res = check_account(data_dir, acct, now=now, record=True, alert=True)
        crits = [i for i in res["issues"] if i["severity"] == "crit"]
        if not crits and res["status"] != "warn":
            return None
        return json.dumps(
            {"health": acct, "status": res["status"],
             "issues": [f"{i['code']}: {i['message'][:160]}" for i in res["issues"]]},
            ensure_ascii=False)
    except Exception as e:
        return json.dumps({"health": "error", "error": f"{type(e).__name__}: {str(e)[:160]}"},
                          ensure_ascii=False)


def _human(res):
    lp = res["last_post"]
    lr = res["last_reply"]
    lines = [
        f"@{res['account']} [{res['status'].upper()}]",
        f"  соңғы пост:  {lp['at'] + '  ID ' + str(lp['id']) if lp else '— жоқ'}"
        + (f"  ({lp['kind']})" if lp and lp.get("kind") else "")
        + (f"  «{(lp['text'] or '')[:60]}»" if lp and lp.get("text") else ""),
        f"  бүгін пост:  {res['posts_today']}  |  жоспар: {res['plan']['done']}/{res['plan']['slots']} орындалды, "
        f"өткізілген: {res['plan']['skipped']}, келесі слот: {res['plan']['next_slot'] or '—'}",
        f"  соңғы жауап: {lr['at'] + ' → @' + str(lr['username']) if lr else '— жоқ'}"
        f"  |  бекітуде: {res['pending_approvals']}",
        f"  қателер 24с: {res['errors_24h_total']} {res['errors_24h'] or ''}  |  ескертулер 24с: {res['warns_24h']}",
        f"  токен:      {'файл бар' if res['token']['file_exists'] else 'файл ЖОҚ'}"
        + (f", {res['token']['days_left']} күн қалды" if res['token']['days_left'] is not None else ", мерзімі белгісіз"),
    ]
    if res.get("silence", {}).get("gap_hours") is not None:
        lines.append(f"  тыныштық:   {res['silence']['gap_hours']} сағ (жұмыс уақыты: "
                     f"{'иә' if res['silence']['in_work_window'] else 'жоқ'})")
    for e in res.get("latest_errors", []):
        lines.append(f"  ! {e['at']} [{e['kind']}] {e['msg'][:160]}")
    for i in res["issues"]:
        lines.append(f"  [{i['severity'].upper()}] {i['code']}: {i['message']}")
    if res.get("alerts"):
        lines.append(f"  telegram:   {res['alerts']}")
    return "\n".join(lines)


def activity_20d(data_dir, acct, now):
    """Counts only: no message contents, credentials, network or database writes."""
    path = os.path.join(data_dir, f"agent_{acct}.db")
    if not os.path.isfile(path):
        return {"account": acct, "error": "missing_database"}
    start = int(now) - 20 * 86400
    try:
        c = _ro(path)
        try:
            result = {"account": acct, "posts": _one(c, "SELECT COUNT(*) FROM posts WHERE ts>=?", (start,)),
                      "days_with_posts": _one(c, "SELECT COUNT(DISTINCT CAST((ts+18000)/86400 AS INTEGER)) FROM posts WHERE ts>=?", (start,)),
                      "drafts": dict(_rows(c, "SELECT status,COUNT(*) FROM draft_posts WHERE ts>=? GROUP BY status", (start,))),
                      "warnings_and_errors": dict(_rows(c, "SELECT kind,COUNT(*) FROM events WHERE ts>=? AND level IN ('warn','error') GROUP BY kind ORDER BY COUNT(*) DESC LIMIT 15", (start,))),
                      "dry_run": os.environ.get("DRY_RUN", "0").strip() == "1",
                      "media_url_configured": bool(os.getenv("PUBLIC_URL") or os.getenv("RAILWAY_PUBLIC_DOMAIN"))}
            approval = _one(c, "SELECT v FROM kv WHERE k='post_approval_mode'")
            result["approval_required"] = str(approval if approval is not None else os.getenv("POST_APPROVAL_MODE", "0")) == "1"
            return result
        finally:
            c.close()
    except sqlite3.Error:
        return {"account": acct, "error": "unreadable_database"}


def main(argv=None):
    global SILENCE_HOURS
    ap = argparse.ArgumentParser(description="threads-agent health-check (reads DATA_DIR only)")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "/data"))
    ap.add_argument("--account", action="append", default=None,
                    help="check only this account (repeatable); default: all agent_*.db")
    ap.add_argument("--activity-20d", action="store_true", help="Local counts only; no writes, network or alerts")
    ap.add_argument("--json", action="store_true", help="machine-readable JSON output")
    ap.add_argument("--record", dest="record", action="store_true", default=True,
                    help="write warn/health rows into events (default ON)")
    ap.add_argument("--no-record", dest="record", action="store_false",
                    help="dry run: write nothing")
    ap.add_argument("--alert", action="store_true",
                    help="send Telegram alerts via TG_BOT_TOKEN/TG_CHAT_ID (deduped)")
    ap.add_argument("--admin-url", default=os.environ.get("HEALTH_ADMIN_URL", ""),
                    help="also GET <url>/healthz (public endpoint, no password)")
    ap.add_argument("--silence-hours", type=float, default=SILENCE_HOURS)
    args = ap.parse_args(argv)
    SILENCE_HOURS = args.silence_hours

    now_ts = time.time()
    accounts = args.account or discover_accounts(args.data_dir)
    if args.activity_20d:
        print(json.dumps([activity_20d(args.data_dir, acct, now_ts) for acct in accounts], ensure_ascii=False))
        return 0
    results = [check_account(args.data_dir, a, now=now_ts,
                             record=args.record, alert=args.alert) for a in accounts]
    overall = "ok"
    for r in results:
        if r["status"] == "crit":
            overall = "crit"
        elif r["status"] == "warn" and overall != "crit":
            overall = "warn"
    out = {"checked_at": _fmt(now_ts), "checked_at_almaty": _fmt(now_ts),
           "data_dir": args.data_dir, "overall": overall, "accounts": results}
    if args.admin_url:
        out["admin"] = check_admin(args.admin_url)
        if not out["admin"]["ok"] and overall == "ok":
            overall = "warn"
            out["overall"] = overall
    if args.alert and not (os.environ.get("TG_BOT_TOKEN") and os.environ.get("TG_CHAT_ID")):
        out["alerts_note"] = ("TG_BOT_TOKEN/TG_CHAT_ID орнатылмаған — Telegram алерті жіберілмеді "
                              "(боттың өзі log_event арқылы жібереді; қалай қосу керек — "
                              "scout/MONITORING.md, «Telegram алертін қосу» бөлімі).")
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(f"threads-agent health — {_fmt(now_ts)} (Алматы) — {overall.upper()}")
        for r in results:
            print(_human(r))
        if args.admin_url:
            a = out["admin"]
            print(f"admin {a['url']}: {'OK ' + str(a.get('accounts')) + ' build=' + str(a.get('build')) if a['ok'] else 'UNREACHABLE: ' + str(a.get('error'))}")
        if out.get("alerts_note"):
            print("ескерту:", out["alerts_note"])
    return {"ok": 0, "warn": 1, "crit": 2}[overall]


if __name__ == "__main__":
    sys.exit(main())
