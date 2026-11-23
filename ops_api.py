"""Read-only ops API: GET /api/plan and GET /api/logs behind AGENT_API_TOKEN.

Served by the admin HTTP server (admin.H.do_GET). Never writes anything:
it only reads DATA/plan_<acct>.json, the account DBs (posts, kv, events)
and the in-memory tail of the process log.

Auth: header `Authorization: Bearer <token>` or `X-Api-Token: <token>`
(or `?token=<token>` for a quick browser check). No token, a wrong token
or an unset AGENT_API_TOKEN -> 401.
"""
import collections
import datetime
import glob
import hmac
import json
import os
import sqlite3
import threading
import time
from urllib.parse import parse_qs

import accounts as acct_profiles

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
ROUTES = ("/api/plan", "/api/logs")

# Tail of the supervisor's stdout (its own lines + every worker line piped
# through server._pipe_output). In-memory only: empty right after a restart.
LOG_LINES = collections.deque(maxlen=int(os.environ.get("API_LOG_LINES", "3000") or 3000))
_LOG_LOCK = threading.Lock()


def remember_line(line):
    try:
        with _LOG_LOCK:
            LOG_LINES.append(str(line)[:2000])
    except Exception:
        pass


def _data_dir():
    return os.environ.get("DATA_DIR", "/data")


def api_token():
    return os.environ.get("AGENT_API_TOKEN", "").strip()


def authorized(headers, query=""):
    """True only when AGENT_API_TOKEN is set and the request carries it."""
    want = api_token()
    if not want:
        return False
    got = ""
    h = (headers.get("Authorization") or "").strip()
    if h.lower().startswith("bearer "):
        got = h[7:].strip()
    got = got or (headers.get("X-Api-Token") or "").strip()
    if not got and query:
        got = ((parse_qs(query).get("token") or [""])[0]).strip()
    return bool(got) and hmac.compare_digest(got.encode(), want.encode())


def _accounts():
    if os.environ.get("THREADS_ACCOUNTS", "").strip():
        return acct_profiles.configured_accounts()
    return sorted(os.path.basename(f)[6:-3] for f in glob.glob(os.path.join(_data_dir(), "agent_*.db")))


def _rows(acct, sql, args=()):
    path = os.path.join(_data_dir(), f"agent_{acct}.db")
    if not os.path.exists(path):
        return []
    c = sqlite3.connect(path, timeout=15)
    try:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def _kv(acct, key, default=None):
    r = _rows(acct, "SELECT v FROM kv WHERE k=?", (key,))
    if not r:
        return default
    try:
        return json.loads(r[0]["v"])
    except Exception:
        return default


def _hm(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts), ALMATY).strftime("%H:%M")
    except Exception:
        return ""


def _limits():
    def num(name, default):
        try:
            return int(str(os.environ.get(name, default)).strip())
        except (TypeError, ValueError):
            return default
    return {"posts_per_day": num("MAX_POSTS_PER_DAY", 5), "min_gap_min": num("MIN_POST_GAP_MIN", 60),
            "replies_per_hour": num("MAX_REPLIES_PER_HOUR", 0)}


def account_plan(acct, now=None):
    """Today's slots for one account: time, post type (role), status + reason."""
    now = now or datetime.datetime.now(ALMATY)
    today = now.date().isoformat()
    day_start = int(datetime.datetime.combine(now.date(), datetime.time(0), ALMATY).timestamp())
    plan = {}
    try:
        with open(os.path.join(_data_dir(), f"plan_{acct}.json"), encoding="utf-8") as f:
            plan = json.load(f)
    except Exception:
        plan = {}
    out = {"account": acct, "date": today, "slots": [], "carousel": None, "extra_posts": []}
    posts = _rows(acct, "SELECT id, ts, kind, topic, text FROM posts WHERE ts>=? ORDER BY ts", (day_start,))
    led = _kv(acct, "publish_ledger", {}) or {}
    out["posts_today"] = len(posts)
    out["limited_posts_today"] = sum(1 for t in (led.get("posts") or []) if t >= day_start)
    if plan.get("date") != today:
        out["status"] = "no_plan_yet"
        out["extra_posts"] = [{"time": _hm(p["ts"]), "id": p["id"], "kind": p.get("kind") or ""} for p in posts]
        return out
    roles = plan.get("roles") or {}
    done = set(plan.get("done") or [])
    failed = {}
    for f in plan.get("failed") or []:
        failed.setdefault(f.get("slot"), f)
    for sr in plan.get("skip_reasons") or []:
        failed.setdefault(sr.get("slot"), {"reason": sr.get("reason") or "late", "kind": "slot_skip"})
    is_car = lambda p: str(p.get("kind") or "").startswith("карусель")
    used = set()
    car_t = plan.get("carousel")
    car_pid = _kv(acct, "car_done_" + today) or ""
    if car_pid:
        used.add(str(car_pid))
    for t in sorted(plan.get("slots") or []):
        row = {"time": _hm(t), "ts": t, "type": roles.get(str(t), "") or "post"}
        if t in failed:
            f = failed[t]
            row.update(status="skipped", reason=f.get("reason") or "", detail=f.get("kind") or "")
        elif t in done:
            hit = next((p for p in posts if str(p["id"]) not in used and not is_car(p)
                        and t - 120 <= p["ts"] <= t + 4 * 3600), None)
            if hit:
                used.add(str(hit["id"]))
                row.update(status="posted", post_id=hit["id"], posted_at=_hm(hit["ts"]), kind=hit.get("kind") or "")
            else:
                row.update(status="attempted", reason="no post recorded")
        else:
            row.update(status="planned" if t > now.timestamp() else "due")
        out["slots"].append(row)
    if car_t:
        row = {"time": _hm(car_t), "ts": car_t, "type": "carousel"}
        tries = int(_kv(acct, "car_try_" + today, 0) or 0)
        f = failed.get(car_t)
        if car_pid:
            p = next((p for p in posts if str(p["id"]) == str(car_pid)), {})
            row.update(status="posted", post_id=car_pid, posted_at=_hm(p.get("ts")) if p else "",
                       kind=(p.get("kind") if p else "") or "карусель")
        elif f:
            row.update(status="skipped", reason=f.get("reason") or "", detail=f.get("kind") or "")
        elif tries >= 2:
            row.update(status="skipped", reason="carousel_failed", detail=f"{tries} attempts")
        elif car_t > now.timestamp():
            row.update(status="planned")
        else:
            row.update(status="due", attempts=tries)
        out["carousel"] = row
    out["extra_posts"] = [{"time": _hm(p["ts"]), "id": p["id"], "kind": p.get("kind") or ""}
                          for p in posts if str(p["id"]) not in used]
    return out


def _claude_budget(now=None):
    """Read-only summary of today's and this month's shared Claude spend from claude_budget.db."""
    now = now or datetime.datetime.now(ALMATY)
    day = now.date().isoformat()
    month = day[:7]

    def num(name, default):
        try:
            return float(str(os.environ.get(name, default)).strip())
        except (TypeError, ValueError):
            return float(default)

    daily_lim = num("CLAUDE_DAILY_BUDGET_USD", 1.00)
    monthly_lim = num("CLAUDE_MONTHLY_BUDGET_USD", 14.00)
    econ_ratio = num("CLAUDE_ECONOMY_RATIO", 0.70)
    today_usd = month_usd = 0.0
    in_tok = out_tok = cw_tok = cr_tok = calls = 0
    by_account, by_model = {}, {}
    path = os.path.join(_data_dir(), "claude_budget.db")
    if os.path.exists(path):
        c = sqlite3.connect(path, timeout=15)
        try:
            r = c.execute(
                "SELECT COALESCE(SUM(cost_usd),0), COALESCE(SUM(input_tok),0), COALESCE(SUM(output_tok),0), "
                "COALESCE(SUM(cache_write_tok),0), COALESCE(SUM(cache_read_tok),0), COUNT(*) "
                "FROM claude_usage WHERE day=?",
                (day,),
            ).fetchone()
            if r:
                today_usd, in_tok, out_tok, cw_tok, cr_tok, calls = (
                    float(r[0] or 0), int(r[1] or 0), int(r[2] or 0), int(r[3] or 0), int(r[4] or 0), int(r[5] or 0)
                )
            m_row = c.execute("SELECT COALESCE(SUM(cost_usd),0) FROM claude_usage WHERE month=?", (month,)).fetchone()
            if m_row:
                month_usd = float(m_row[0] or 0)
            by_account = {str(a): round(float(v or 0), 4) for a, v in c.execute(
                "SELECT account, COALESCE(SUM(cost_usd),0) FROM claude_usage WHERE day=? GROUP BY account", (day,)
            ).fetchall()}
            by_model = {str(m): round(float(v or 0), 4) for m, v in c.execute(
                "SELECT model, COALESCE(SUM(cost_usd),0) FROM claude_usage WHERE day=? GROUP BY model", (day,)
            ).fetchall()}
        except sqlite3.Error:
            pass
        finally:
            c.close()
    if (daily_lim > 0 and today_usd >= daily_lim) or (monthly_lim > 0 and month_usd >= monthly_lim):
        mode = "capped"
    elif daily_lim > 0 and today_usd >= daily_lim * econ_ratio:
        mode = "economy"
    else:
        mode = "normal"
    return {
        "day": day,
        "month": month,
        "today_usd": round(today_usd, 4),
        "daily_limit_usd": daily_lim,
        "month_usd": round(month_usd, 4),
        "monthly_limit_usd": monthly_lim,
        "mode": mode,
        "input_tokens_today": in_tok,
        "output_tokens_today": out_tok,
        "cache_write_tokens_today": cw_tok,
        "cache_read_tokens_today": cr_tok,
        "calls_today": calls,
        "by_account": by_account,
        "by_model": by_model,
    }


def plan_payload(now=None):
    now = now or datetime.datetime.now(ALMATY)
    return {"ts": int(time.time()), "now": now.strftime("%Y-%m-%d %H:%M"), "tz": "Asia/Almaty (+05)",
            "dry_run": os.environ.get("DRY_RUN", "0").strip() == "1", "limits": _limits(),
            "claude_budget": _claude_budget(now),
            "accounts": [account_plan(a, now) for a in _accounts()]}


def logs_payload(query=""):
    qs = parse_qs(query or "")
    try:
        n = max(1, min(2000, int((qs.get("n") or ["200"])[0])))
    except ValueError:
        n = 200
    only = ((qs.get("acct") or [""])[0]).strip().lstrip("@")
    accts = [a for a in _accounts() if not only or a == only]
    with _LOG_LOCK:
        lines = list(LOG_LINES)
    if only:
        lines = [l for l in lines if f"[{only}]" in l or f"account={only}" in l]
    since = int(time.time()) - 24 * 3600
    events, errors = [], []
    for a in accts:
        for r in _rows(a, "SELECT ts, level, kind, msg FROM events ORDER BY ts DESC LIMIT ?", (n,)):
            events.append(dict(r, account=a))
        for r in _rows(a, "SELECT ts, level, kind, msg FROM events WHERE level='error' AND ts>=? "
                          "ORDER BY ts DESC LIMIT 100", (since,)):
            errors.append(dict(r, account=a))
    fmt = lambda e: dict(e, time=datetime.datetime.fromtimestamp(e["ts"], ALMATY).strftime("%Y-%m-%d %H:%M:%S"))
    events = [fmt(e) for e in sorted(events, key=lambda e: e["ts"], reverse=True)[:n]]
    errors = [fmt(e) for e in sorted(errors, key=lambda e: e["ts"], reverse=True)]
    return {"ts": int(time.time()), "dry_run": os.environ.get("DRY_RUN", "0").strip() == "1",
            "lines": lines[-n:], "events": events, "errors_24h": errors}


def handle(path, headers, query=""):
    """(status, body bytes, content type) for a ROUTES path."""
    if not authorized(headers, query):
        msg = {"error": "unauthorized"} if api_token() else {"error": "unauthorized", "hint": "AGENT_API_TOKEN is not set"}
        return 401, json.dumps(msg).encode(), "application/json"
    try:
        data = plan_payload() if path == "/api/plan" else logs_payload(query)
        return 200, json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"), "application/json; charset=utf-8"
    except Exception as e:
        return 500, json.dumps({"error": f"{type(e).__name__}: {str(e)[:200]}"}).encode(), "application/json"
