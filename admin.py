"""Admin panel: lead base, approval queue, reply ratings, stats, health. Reads every DATA/agent_*.db (all accounts on this volume)."""
import os, sys, re, json, glob, time, sqlite3, base64, hmac, csv, io, threading, datetime, subprocess, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from urllib.request import Request as _UrlReq, urlopen as _UrlOpen
import accounts as acct_profiles
import ops_api, office_3d

DATA = os.environ.get("DATA_DIR", "/data")
PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

def accounts():
    return sorted(os.path.basename(f)[6:-3] for f in glob.glob(os.path.join(DATA, "agent_*.db")))

def conn(acct):
    if acct not in accounts(): raise ValueError("bad account")
    c = sqlite3.connect(os.path.join(DATA, f"agent_{acct}.db"), timeout=30); c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA busy_timeout=15000")
    return c

def q(acct, sql, a=()):
    c = conn(acct)
    try: return [dict(r) for r in c.execute(sql, a).fetchall()]
    except sqlite3.OperationalError: return []
    finally: c.close()

def run(acct, sql, a=()):
    c = conn(acct)
    try:
        with c: c.execute(sql, a)
    finally: c.close()

AL = datetime.timezone(datetime.timedelta(hours=5))

def main_acct():
    a = accounts(); m = os.environ.get("THREADS_ACCOUNT", "")
    return m if m in a else (a[0] if a else "")

def _json_file(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def kw_caps():
    total = int(os.environ.get("KW_DAY_MAX", "60")); st = int(os.environ.get("KW_STUDY", str(round(total * 0.59))))
    return {"total": total, "study": st, "outreach": int(os.environ.get("KW_OUTREACH", str(total - st))), "week": int(os.environ.get("KW_WEEK_MAX", "450"))}

def features():
    b = sys.modules.get("bot")
    pub = os.environ.get("PUBLIC_URL") or os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
    fmts = list(getattr(b, "FORMATS", {}).keys()) if b else list((acct_profiles.get_profile(main_acct()) or {}).get("formats", {}).keys())
    wa_any = bool(os.environ.get("WA_LINK", "").strip() or any(os.environ.get(f"WA_LINK_{acct_profiles.safe_env_suffix(a)}", "").strip() for a in accounts()))
    return {"secret": bool(os.environ.get("THREADS_APP_SECRET", "").strip()), "tg": bool(os.environ.get("TG_BOT_TOKEN", "").strip() and os.environ.get("TG_CHAT_ID", "").strip()),
            "wa": wa_any, "img_ratio": os.environ.get("IMG_RATIO", "0.33"), "public": bool(pub),
            "study": os.environ.get("STUDY", "1") == "1", "study_hours": os.environ.get("STUDY_HOURS", "8,11,14,17,21"), "outreach": os.environ.get("OUTREACH", "1") == "1",
            "carousel": os.environ.get("CAROUSEL", "1") == "1" and bool(pub), "car_days": os.environ.get("CAROUSEL_DAYS", "0,1,2,3,4,5,6"),
            "kw": kw_caps(), "formats": fmts}

def _jl(v):
    try: return json.loads(v) if v else None
    except Exception: return None

def extras(a):
    now = int(time.time()); x = {}
    wk_day = (datetime.datetime.now(AL).date() - datetime.timedelta(days=6)).isoformat()
    x["knowledge"] = q(a, "SELECT * FROM knowledge ORDER BY active DESC, ts DESC LIMIT 600")
    x["study"] = q(a, "SELECT * FROM study ORDER BY ts DESC LIMIT 40")
    x["competitors"] = q(a, "SELECT * FROM competitors ORDER BY added DESC")
    x["market"] = q(a, "SELECT id, ts, username, text, permalink, likes, replies, rank, source, query FROM market_posts WHERE ts>? "
                       "ORDER BY (likes + 3*replies + 2*reposts) DESC, rank ASC, ts DESC LIMIT 30", (now - 14 * 86400,))
    x["market_n"] = (q(a, "SELECT COUNT(*) n FROM market_posts WHERE ts>?", (now - 7 * 86400,)) or [{"n": 0}])[0]["n"]
    x["similar"] = q(a, "SELECT username, COUNT(*) n, MIN(rank) best FROM market_posts WHERE ts>? AND username NOT IN (SELECT username FROM competitors) "
                        "GROUP BY username HAVING n>=2 ORDER BY n DESC, best ASC LIMIT 12", (now - 30 * 86400,))
    kv = {r["k"]: r["v"] for r in q(a, "SELECT k, v FROM kv WHERE k IN ('kw_scope', 'kw_stat', 'token_caps', 'outreach_paused_until', 'evolved_weights')")}
    x["kw_scope"] = _jl(kv.get("kw_scope")); x["kw_stat"] = _jl(kv.get("kw_stat"))
    x["token_caps"] = _jl(kv.get("token_caps"))
    x["evolved_weights"] = _jl(kv.get("evolved_weights")) or {}
    prof = acct_profiles.get_profile(a) or {}
    x["profile"] = {
        "brand": prof.get("brand") or a,
        "handle": prof.get("handle") or ("@" + a),
        "audience": (prof.get("audience") or "")[:90],
        "theme": prof.get("carousel_theme") or "studentswork",
    }
    kw_err = q(a, "SELECT ts, msg FROM events WHERE ts>? AND kind IN ('outreach','study') AND (msg LIKE '%403%' OR msg LIKE '%code\":10%' OR msg LIKE '%permission%') ORDER BY ts DESC LIMIT 1", (now - 24 * 3600,))
    if kw_err:
        x["api_search_status"] = {"state": "blocked_403", "detail": kw_err[0]["msg"][:160], "ts": kw_err[0]["ts"]}
    elif isinstance(x["kw_scope"], dict) and x["kw_scope"].get("mode") == "own":
        x["api_search_status"] = {"state": "own_only", "detail": "Meta keyword_search тек өз посттарыңызды қайтарады (Advanced Access қажет)"}
    else:
        x["api_search_status"] = {"state": "ok", "detail": "API іздеу белсенді"}
    try: x["outreach_paused"] = max(0, int(float(_jl(kv.get("outreach_paused_until")) or 0) - now))
    except Exception: x["outreach_paused"] = 0
    x["clicks"] = q(a, "SELECT date(ts+18000, 'unixepoch') d, COUNT(*) n FROM clicks WHERE ts>? GROUP BY d ORDER BY d", (now - 30 * 86400,))
    x["wa_clicks_7d"] = (q(a, "SELECT COUNT(*) n FROM clicks WHERE ts>?", (now - 7 * 86400,)) or [{"n": 0}])[0]["n"]
    x["click_src"] = q(a, "SELECT COALESCE(NULLIF(source,''),'—') source, COUNT(*) n FROM clicks WHERE ts>? GROUP BY 1 ORDER BY n DESC LIMIT 8", (now - 30 * 86400,))
    x["budget"] = q(a, "SELECT day, who, n FROM kw_budget WHERE day>=? ORDER BY day", (wk_day,))
    x["hot"] = (q(a, "SELECT COUNT(*) n FROM leads WHERE hot=1 AND ts>?", (now - 30 * 86400,)) or [{"n": 0}])[0]["n"]
    x["commented"] = (q(a, "SELECT COUNT(*) n FROM leads WHERE status='commented' AND ts>?", (now - 30 * 86400,)) or [{"n": 0}])[0]["n"]
    x["plan"] = _json_file(os.path.join(DATA, f"content_plan_{a}.json"), {})
    x["replan"] = os.path.exists(os.path.join(DATA, f"replan_{a}.flag"))
    hp_rows = q(a, "SELECT id, kind, text, views, likes, replies, reposts, shares FROM posts WHERE COALESCE(deleted,0)=0 AND views>=1 ORDER BY ts DESC LIMIT 30")
    x["hook_top"] = sorted(
        [{
            "id": r["id"], "kind": r.get("kind") or "-",
            "hook": ((r.get("text") or "").splitlines()[0] if r.get("text") else "")[:90],
            "views": r.get("views") or 0, "shares": r.get("shares") or 0, "replies": r.get("replies") or 0,
            "share_pct": round(100.0 * (r.get("shares") or 0) / max(1, r.get("views") or 1), 2),
            "score": round(((r.get("shares") or 0) * 4.0 + (r.get("replies") or 0) * 3.0 + (r.get("reposts") or 0) * 2.0 + (r.get("likes") or 0)) / max(1, r.get("views") or 1), 3),
        } for r in hp_rows],
        key=lambda z: (z["score"], z["shares"], z["views"]), reverse=True,
    )[:6]
    t = _json_file(os.path.join(DATA, f"token_meta_{a}.json"), {}); t.pop("fp", None); t.pop("err_logged", None)
    x["token"] = t
    x["alerts"] = _alerts(a, now)
    x["memory"] = memory_summary(a)
    return x

def _alerts(a, now=None):
    """Alerts for the admin overview: recent crit/warn events (24h, max 10),
    stale pending approvals (>24h) and the latest coordinator team report.
    Reads only DATA_DIR; never touches tokens."""
    now = int(time.time()) if now is None else now
    since = now - 24 * 3600
    rows = q(a, "SELECT ts, level, kind, msg FROM events WHERE ts>? AND level IN ('error','warn') ORDER BY ts DESC LIMIT 10", (since,))
    crit = [{"ts": r["ts"], "level": r["level"], "kind": r["kind"], "msg": (r["msg"] or "")[:200]} for r in rows if r["level"] == "error"]
    warn = [{"ts": r["ts"], "level": r["level"], "kind": r["kind"], "msg": (r["msg"] or "")[:200]} for r in rows if r["level"] == "warn"]
    stale = [{"id": r["id"], "ts": r["ts"], "age_hours": round((now - r["ts"]) / 3600, 1), "username": r.get("username")}
             for r in q(a, "SELECT id, ts, username FROM approvals WHERE status='pending' AND ts<? ORDER BY ts ASC", (since,))]
    report = None
    today = datetime.datetime.now(AL).date()
    for day in (today, today - datetime.timedelta(days=1)):
        p = os.path.join(DATA, "scout", "team-report-" + day.isoformat() + ".md")
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    report = {"date": day.isoformat(), "text": f.read()[:1500]}
            except Exception:
                report = None
            break
    return {"crit": crit, "warn": warn, "stale_approvals": stale, "team_report": report}

def memory_summary(a):
    """What the agent remembers for this account (all-time counts) + where the copy is kept. Client-safe."""
    n = lambda sql: (q(a, sql) or [{"n": 0}])[0]["n"] or 0
    since = [r["t"] for r in (q(a, "SELECT MIN(ts) t FROM posts") + q(a, "SELECT MIN(ts) t FROM leads") + q(a, "SELECT MIN(ts) t FROM replies")) if r.get("t")]
    m = {"posts": n("SELECT COUNT(*) n FROM posts"), "leads": n("SELECT COUNT(*) n FROM leads WHERE relevant=1 OR status='commented'"),
         "replies": n("SELECT COUNT(*) n FROM replies"), "knowledge": n("SELECT COUNT(*) n FROM knowledge WHERE active=1"),
         "since": min(since) if since else None}
    try:
        import backup
        m.update(backup.status())
    except Exception:
        pass
    return m

def collect():
    out = {"accounts": accounts(), "leads": [], "approvals": [], "replies": [], "posts": [], "events": [], "now": int(time.time()),
           "main": main_acct(), "features": features(), "x": {}, "build": build_id()}
    wk = int(time.time()) - 7 * 86400
    for a in out["accounts"]:
        for r in q(a, "SELECT * FROM leads WHERE relevant=1 OR status='commented' ORDER BY ts DESC LIMIT 500"): r["acct"] = a; out["leads"].append(r)
        for r in q(a, "SELECT * FROM approvals ORDER BY (status='pending') DESC, ts DESC LIMIT 100"): r["acct"] = a; out["approvals"].append(r)
        for r in q(a, "SELECT r.*, f.rating, f.note FROM replies r LEFT JOIN feedback f ON f.reply_id=r.id ORDER BY r.ts DESC LIMIT 100"): r["acct"] = a; out["replies"].append(r)
        _fb_table(a)
        for r in (q(a, "SELECT p.*, f.rating, f.note FROM posts p LEFT JOIN post_feedback f ON f.post_id=p.id ORDER BY p.ts DESC LIMIT 60")
                  or q(a, "SELECT * FROM posts ORDER BY ts DESC LIMIT 60")): r["acct"] = a; out["posts"].append(r)
        for r in q(a, "SELECT * FROM events WHERE ts>? ORDER BY ts DESC LIMIT 60", (wk,)): r["acct"] = a; out["events"].append(r)
        out.setdefault("total", {})[a] = {"irrelevant": (q(a, "SELECT COUNT(*) n FROM leads WHERE relevant=0") or [{"n": 0}])[0]["n"]}
        out["x"][a] = extras(a)
    return out

def save_plan(a, p):
    path = os.path.join(DATA, f"content_plan_{a}.json"); tmp = path + ".admin.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)

KINDS = ("faq", "price", "fact", "example_post", "example_reply", "insight", "trend", "case", "anti")

def _fb_table(a):
    try: run(a, "CREATE TABLE IF NOT EXISTS post_feedback(post_id TEXT PRIMARY KEY, ts INTEGER, rating INTEGER, note TEXT)")
    except Exception: pass

def _teach(a, key, rating, text, note, good_kind):
    """👍 / 💰 -> high-weight example in the knowledge base, 👎 -> antiexample (system prompt: «ОСЫЛАЙ ЖАЗБА»). Re-rating replaces the old entry."""
    run(a, "UPDATE knowledge SET active=0 WHERE source IN (?, ?, ?)", ("owner 👍 " + key, "owner 💰 " + key, "owner 👎 " + key))
    if rating >= 2:
        kind, src, w = good_kind, "owner 💰 " + key, 2.5
    elif rating > 0:
        kind, src, w = good_kind, "owner 👍 " + key, 2.0
    else:
        kind, src, w = "anti", "owner 👎 " + key, 1.5
        text = text + (f" (неге жаман: {note.strip()[:200]})" if (note or "").strip() else "")
    run(a, "INSERT INTO knowledge(ts, kind, text, source, weight, active) VALUES(?,?,?,?,?,1)", (int(time.time()), kind, text[:1500], src[:80], w))

def to_csv():
    d = collect(); b = io.StringIO(); w = csv.writer(b)
    w.writerow(["account", "date", "user", "service", "stage", "status", "post", "our_comment", "link", "note"])
    for l in d["leads"]:
        w.writerow([l["acct"], datetime.datetime.fromtimestamp(l["ts"] + 18000).strftime("%Y-%m-%d %H:%M"), l["username"], l.get("service"), l.get("stage"),
                    l.get("status"), l.get("text", "")[:300], l.get("comment"), l.get("permalink"), l.get("note")])
    return b.getvalue().encode("utf-8-sig")

def act(path, body):
    a = body.get("acct")
    if path == "/api/lead":
        run(a, "UPDATE leads SET stage=?, note=? WHERE post_id=?", (body.get("stage", "new"), body.get("note", "")[:500], body["post_id"]))
    elif path == "/api/approval":
        if body["action"] == "approve":
            run(a, "UPDATE approvals SET status='approved', answer=? WHERE id=? AND status='pending'", (body["answer"][:500], body["id"]))
        else:
            run(a, "UPDATE approvals SET status='rejected' WHERE id=? AND status='pending'", (body["id"],))
    elif path == "/api/knowledge":
        op = body.get("op")
        if op == "add":
            if body.get("kind") not in KINDS or len(body.get("text", "").strip()) < 3: raise ValueError("bad entry")
            run(a, "INSERT INTO knowledge(ts, kind, text, source, weight, active) VALUES(?,?,?,?,?,1)",
                (int(time.time()), body["kind"], body["text"].strip()[:1500], (body.get("source") or "admin")[:80], float(body.get("weight") or 1.2)))
        elif op == "edit":
            if body.get("kind") not in KINDS: raise ValueError("bad kind")
            run(a, "UPDATE knowledge SET text=?, kind=?, weight=? WHERE id=?", (body["text"].strip()[:1500], body["kind"], float(body.get("weight") or 1), int(body["id"])))
        elif op == "toggle":
            run(a, "UPDATE knowledge SET active=1-active WHERE id=?", (int(body["id"]),))
    elif path == "/api/competitor":
        u = re.sub(r"[^A-Za-z0-9._]", "", (body.get("username") or "").strip().lstrip("@"))[:40].lower()
        if body.get("op") == "del": run(a, "DELETE FROM competitors WHERE username=?", (u,))
        elif u: run(a, "INSERT OR REPLACE INTO competitors(username, note, added) VALUES(?,?,?)", (u, (body.get("note") or "")[:200], int(time.time())))
    elif path == "/api/plan":
        if body.get("op") == "replan":
            with open(os.path.join(DATA, f"replan_{a}.flag"), "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
        elif body.get("op") == "edit":
            p = _json_file(os.path.join(DATA, f"content_plan_{a}.json"), {})
            ideas = [{"format": str(i.get("format", ""))[:40], "topic": str(i.get("topic", "")).strip()[:200], "angle": str(i.get("angle", "")).strip()[:200]}
                     for i in body.get("ideas", []) if str(i.get("topic", "")).strip()][:15]
            for d in p.get("days", []):
                if d.get("date") == body["date"]:
                    d["theme"] = str(body.get("theme", ""))[:200]; d["ideas"] = ideas; d["edited"] = int(time.time())
            t = p.get("today") or {}
            if t.get("date") == body["date"]:
                t["ideas"] = ideas; t["theme"] = str(body.get("theme", ""))[:200]; t["used"] = [u for u in t.get("used", []) if u < len(ideas)]
            save_plan(a, p)
    elif path == "/api/rate":
        r = q(a, "SELECT comment, answer FROM replies WHERE id=?", (body["id"],)) or q(a, "SELECT comment, answer FROM replies WHERE reply_id=?", (body["id"],))
        if r:
            run(a, "INSERT OR REPLACE INTO feedback(reply_id, ts, rating, note, comment, answer) VALUES(?,?,?,?,?,?)",
                (body["id"], int(time.time()), int(body["rating"]), body.get("note", "")[:300], r[0]["comment"], r[0]["answer"]))
            _teach(a, "reply:" + str(body["id"]), int(body["rating"]), f"коммент: {(r[0]['comment'] or '')[:200]} → жауап: {(r[0]['answer'] or '')[:300]}",
                   body.get("note", ""), "example_reply")
    elif path == "/api/post_rate":
        _fb_table(a)
        r = q(a, "SELECT text, kind FROM posts WHERE id=?", (body["id"],))
        if r:
            rating = 1 if int(body["rating"]) > 0 else -1
            run(a, "INSERT OR REPLACE INTO post_feedback(post_id, ts, rating, note) VALUES(?,?,?,?)", (body["id"], int(time.time()), rating, (body.get("note") or "")[:300]))
            _teach(a, "post:" + str(body["id"]), rating, f"[пост, {r[0]['kind'] or 'пост'}] {r[0]['text'] or ''}", body.get("note", ""), "example_post")
    elif path == "/api/diag_search":
        return diag_search(a, (body.get("q") or "эссе")[:60])
    elif path == "/api/import_trend":
        txt = (body.get("text") or "").strip()[:1500]
        if len(txt) < 10:
            raise ValueError("Мәтін кемі 10 таңба болуы керек")
        author = re.sub(r"[^A-Za-z0-9._]", "", (body.get("author") or "").strip().lstrip("@"))[:40].lower()
        why = (body.get("why") or "Қолмен қосылған сәтті үлгі").strip()[:240]
        tag = (body.get("tag") or "").strip().lstrip("#").lower()[:30]
        fmt = (body.get("format") or "тренд-пост").strip()[:40]
        link = (body.get("permalink") or "").strip()[:240]
        try: likes = max(0, int(body.get("likes") or 0))
        except Exception: likes = 0
        now_i = int(time.time())
        day_s = datetime.datetime.now(AL).date().isoformat()
        targets = accounts() if a in ("", "all", None) else [a]
        mp_id = "manual_" + hashlib.md5(f"{author}:{txt[:200]}".encode()).hexdigest()[:16]
        kb_txt = (f"[@{author}{f', {likes}♥' if likes else ''}] " if author else "") + txt
        src = f"manual (@{author})" if author else "manual"
        for tgt in targets:
            if author:
                run(tgt, "INSERT OR REPLACE INTO competitors(username, note, added) VALUES(?,?,?)", (author, why[:200], now_i))
            run(tgt, "INSERT OR REPLACE INTO market_posts(id, ts, posted_ts, username, text, permalink, likes, replies, reposts, quotes, views, query, source, rank, session) "
                     "VALUES(?,?,?,?,?,?,?,0,0,0,0,?,?,1,'manual')",
                (mp_id, now_i, now_i, author or "manual", txt, link, likes, tag or "қолмен", "manual"))
            run(tgt, "INSERT INTO trends(ts, day, session, trend, example, why, idea_format, idea_topic, used_post, tag) VALUES(?,?,?,?,?,?,?,?,'',?)",
                (now_i, day_s, "manual", (tag or author or txt.splitlines()[0][:50])[:80], txt[:500], why, fmt, txt.splitlines()[0][:80], tag))
            run(tgt, "INSERT INTO knowledge(ts, kind, text, source, weight, active) VALUES(?,?,?,?,?,1)",
                (now_i, "trend", kb_txt[:1500], src[:80], 1.8))
        return {"ok": True, "accounts": targets, "id": mp_id}
    elif path == "/api/manual_reply":
        return manual_reply(a, body)
    return {"ok": True}

def manual_reply(a, body):
    ref = (body.get("ref") or "").strip()[:300]
    text = (body.get("text") or "").strip()[:1000]
    user = (body.get("username") or "").strip()[:60]
    ans = (body.get("answer") or "").strip()[:500]
    send = bool(body.get("send"))
    b = sys.modules.get("bot")
    if b and a == getattr(b, "ACCOUNT", ""):
        return b.cmd_manual_reply(post_ref=ref, post_text=text, username=user, answer_override=ans, send=send)
    bot_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.py")
    cmd = [sys.executable, bot_py, "manual_reply", "--account", a]
    if ref: cmd += ["--ref", ref]
    if text: cmd += ["--text", text]
    if user: cmd += ["--user", user]
    if ans: cmd += ["--answer", ans]
    if send: cmd.append("--send")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
        line = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
        return json.loads(line) if line.startswith("{") else {"ok": False, "error": (r.stderr or r.stdout or "no output")[:300]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:240]}

def diag_search(a, kw):
    """One real keyword_search (counted in the study budget) to see what Meta returns: foreign posts or only our own."""
    b = sys.modules.get("bot")
    if b and a == getattr(b, "ACCOUNT", ""):
        if not b.kw_take("study"): return {"ok": False, "error": "іздеу лимиті бітті"}
        try:
            res = b.g("keyword_search", q=kw, search_type="TOP", fields="id,text,username,timestamp").get("data", [])
        except Exception as e:
            return {"ok": False, "error": b._mask(str(e))[:400]}
        b._kw_scope(res, kw)
        own = sum(1 for p in res if p.get("username") == b.MY_USERNAME)
        return {"ok": True, "q": kw, "raw": len(res), "own": own, "others": len(res) - own,
                "users": sorted({p.get("username") or "?" for p in res})[:8], "scope": b.kv_get("kw_scope")}
    bot_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.py")
    try:
        r = subprocess.run([sys.executable, bot_py, "diag_search", kw, "--account", a],
                           capture_output=True, text=True, timeout=60)
        line = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
        return json.loads(line) if line.startswith("{") else {"ok": False, "error": (r.stderr or r.stdout or "no output")[:300]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:240]}

def _tg_admin_ids(fallback=""):
    raw = ",".join(filter(None, [
        os.environ.get("TG_CHAT_ID", ""),
        os.environ.get("TG_ADMIN_IDS", ""),
        str(fallback or ""),
    ]))
    out = []
    for part in re.split(r"[\s,;]+", raw):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out

def _tg_valid_init_data(init_data):
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    if not tok or not init_data:
        return False
    try:
        pairs = {k: v[-1] for k, v in parse_qs(init_data, keep_blank_values=True).items() if v}
        h = pairs.pop("hash", "")
        if not h or int(time.time()) - int(pairs.get("auth_date") or 0) > 86400:
            print("tg_auth_fail: expired_or_no_hash", flush=True)
            return False
        data_check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", tok.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, h):
            print("tg_auth_fail: bad_hmac", flush=True)
            return False
        allowed = _tg_admin_ids()
        if allowed:
            uid = str(json.loads(pairs.get("user") or "{}").get("id") or "")
            if uid not in allowed:
                print(f"tg_auth_fail: uid={uid} not_in={allowed}", flush=True)
                return False
        return True
    except Exception as e:
        print(f"tg_auth_fail: {type(e).__name__}", flush=True)
        return False

AV_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "avatars")
_AV_LOCK = threading.Lock()
_AV_FETCHES = []  # timestamps of recent outbound profile lookups (rate limit)
_AV_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"

def _av_fetch_threads(user):
    """Real profile photo from the public Threads profile (og:image). Returns JPEG bytes or None."""
    with _AV_LOCK:
        now = time.time()
        _AV_FETCHES[:] = [t for t in _AV_FETCHES if now - t < 600]
        if len(_AV_FETCHES) >= 40:
            return "busy"
        _AV_FETCHES.append(now)
    try:
        with _UrlOpen(_UrlReq(f"https://www.threads.com/@{user}", headers={"User-Agent": _AV_UA, "Accept-Language": "ru,en;q=0.8"}), timeout=12) as r:
            html = r.read(900_000).decode("utf-8", "ignore")
        mm = re.search(r'property="og:image"\s+content="([^"]+)"', html) or re.search(r'og:image"\s*content="([^"]+)"', html)
        if not mm:
            return None
        url = mm.group(1).replace("&amp;", "&")
        if not re.match(r"https://[a-z0-9.-]+\.(cdninstagram\.com|fbcdn\.net)/", url):
            return None
        with _UrlOpen(_UrlReq(url, headers={"User-Agent": _AV_UA}), timeout=12) as r:
            raw = r.read(3_000_000)
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(raw)).convert("RGB"); im.thumbnail((160, 160))
            out = io.BytesIO(); im.save(out, "JPEG", quality=84, optimize=True); return out.getvalue()
        except Exception:
            return raw if raw[:3] == b"\xff\xd8\xff" else None
    except Exception:
        return None

def avatar_bytes(user, lead=False):
    """Brand avatars ship in assets/avatars; lead avatars are looked up once on Threads and cached on the volume (misses cached for a day)."""
    user = user.lower()
    if not lead:
        fp = os.path.join(AV_DIR, user + ".jpg")
        if os.path.exists(fp):
            with open(fp, "rb") as f: return f.read()
    cdir = os.path.join(DATA, "av_cache"); os.makedirs(cdir, exist_ok=True)
    fp, miss = os.path.join(cdir, user + ".jpg"), os.path.join(cdir, user + ".miss")
    if os.path.exists(fp) and time.time() - os.path.getmtime(fp) < 7 * 86400:
        with open(fp, "rb") as f: return f.read()
    if os.path.exists(miss) and time.time() - os.path.getmtime(miss) < 86400:
        return None
    body = _av_fetch_threads(user)
    if body == "busy":
        return None  # rate-limited: try again on a later load, do not mark as a miss
    if body:
        tmp = fp + ".tmp"
        with open(tmp, "wb") as f: f.write(body)
        os.replace(tmp, fp)
        return body
    if os.path.exists(fp):  # stale but better than a letter
        with open(fp, "rb") as f: return f.read()
    with open(miss, "w") as f: f.write(str(int(time.time())))
    return None

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
BRAND_FONTS = {"Onest.ttf", "GolosText.ttf", "Lora.ttf", "PlayfairDisplay.ttf"}  # per-account heading fonts served to the Mini App

def build_id():
    """Which code version is live: Railway's git commit, else the newest .py mtime. Shown in the Mini App so a stale deploy is visible."""
    sha = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or os.environ.get("SOURCE_COMMIT") or "").strip()[:7]
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        mt = max(os.path.getmtime(os.path.join(here, f)) for f in os.listdir(here) if f.endswith(".py"))
        when = datetime.datetime.fromtimestamp(mt, AL).strftime("%d.%m %H:%M")
    except Exception:
        when = ""
    return {"sha": sha, "when": when, "ui": UI_VERSION}

UI_VERSION = "ios-2026.11.16"

def health_status(check_fn=None, now=None):
    """Real liveness payload for GET /healthz (no password).

    Default check_fn runs healthcheck.check_account(DATA, acct,
    record=False, alert=False) per account -- imported lazily so that
    importing admin never imports healthcheck. A fake check_fn returning
    {"status": ..., "issues": [...]} dicts makes this unit-testable.

    ok=False when any account is crit, or when its agent_{acct}.db was
    not touched in the last 2h inside 06:00-23:00 Almaty (worker-alive
    proxy; outside that window the worker is allowed to sleep). Warn
    statuses alone keep ok=True.
    """
    now_ts = now if now is not None else time.time()
    if check_fn is None:
        def check_fn(acct, _now=now_ts):
            import healthcheck
            return healthcheck.check_account(DATA, acct, now=_now, record=False, alert=False)
    d = datetime.datetime.fromtimestamp(now_ts, AL)
    in_window = 6 * 60 <= d.hour * 60 + d.minute < 23 * 60
    accts = accounts()
    status = {}
    ok = True
    for a in accts:
        try:
            r = check_fn(a)
            st = (r or {}).get("status", "ok") if isinstance(r, dict) else "ok"
            issues = [i.get("code") for i in (r or {}).get("issues", []) if isinstance(i, dict)]
        except Exception as e:
            st, issues = "crit", ["healthcheck_error:" + type(e).__name__]
        worker_alive = None
        if in_window:
            try:
                worker_alive = (now_ts - os.path.getmtime(os.path.join(DATA, "agent_" + a + ".db"))) < 2 * 3600
            except Exception:
                worker_alive = False
            if not worker_alive:
                ok = False
        if st == "crit":
            ok = False
        status[a] = {"status": st, "worker_alive": worker_alive, "issues": issues}
    return {"ok": ok, "accounts": accts, "status": status,
            "ts": int(now_ts), "build": build_id()}

PRIVACY_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privacy Policy — Studentswork & Threads Assistant</title>
<style>body{font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#111827;background:#f8fafc}
main{background:#fff;padding:32px;border-radius:16px;box-shadow:0 6px 24px rgba(15,23,42,.06)}h1{margin-top:0;font-size:24px}h2{font-size:17px;margin-top:24px}</style></head>
<body><main><h1>Privacy Policy</h1><p>Effective date: 2026-01-01</p>
<p>This service powers official automated publishing, comment management, and customer support workflows for Studentswork.kz, Esse.slaid.kz, and Pedagog_mektebi via the official Meta Threads API.</p>
<h2>Data Processed</h2><ul><li>Public Threads posts, replies, and mentions directed to or relevant to our managed business accounts.</li>
<li>Public Threads profile handles and engagement metrics provided by the Meta Threads Graph API.</li></ul>
<h2>How We Use Data</h2><p>Data is used solely to compose replies, measure post engagement, and answer student/educator inquiries directed to our accounts. We do not sell, rent, or transfer personal data to third-party data brokers.</p>
<h2>Storage & Deletion</h2><p>Access tokens and operational logs are stored in private server storage accessible only to the account owner. Users may request deletion of any stored interaction data via direct message to @studentswork.kz on Threads.</p></main></body></html>"""

TERMS_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Terms of Service — Studentswork & Threads Assistant</title>
<style>body{font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#111827;background:#f8fafc}
main{background:#fff;padding:32px;border-radius:16px;box-shadow:0 6px 24px rgba(15,23,42,.06)}h1{margin-top:0;font-size:24px}</style></head>
<body><main><h1>Terms of Service</h1><p>This internal automation tool is operated exclusively for publishing educational content and responding to customer inquiries on Threads for @studentswork.kz, @esse.slaid.kz, and @pedagog_mektebi.</p>
<p>All content complies with Meta Platform Terms and Threads Community Guidelines. Contact: @studentswork.kz on Threads.</p></main></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _auth(self):
        if _tg_valid_init_data(self.headers.get("X-Telegram-Init-Data", "")):
            return True
        if not PASSWORD:
            self.send_response(503); self.end_headers(); self.wfile.write(b"ADMIN_PASSWORD is not set"); return False
        h = self.headers.get("Authorization", "")
        try:
            pw = base64.b64decode(h.split(" ", 1)[1]).decode().split(":", 1)[1]
            if hmac.compare_digest(pw, PASSWORD): return True
        except Exception: pass
        self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="Studentswork admin"'); self.end_headers(); return False
    def _send(self, code, body, ctype):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def _public(self, u):
        """No password: /healthz, /privacy, /terms, /wa (WhatsApp click counter + redirect), and /img/<id>.png."""
        p = u.path
        if p == "/healthz" and self.command == "GET":
            try:
                st = health_status()
            except Exception as e:
                st = {"ok": False, "accounts": accounts(), "status": {},
                      "ts": int(time.time()), "build": build_id(),
                      "error": f"{type(e).__name__}: {str(e)[:160]}"}
            code = 200 if st.get("ok") else 503
            self._send(code, json.dumps(st, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            return True
        if p == "/privacy" and self.command in ("GET", "HEAD"):
            body = PRIVACY_HTML.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers()
            if self.command != "HEAD": self.wfile.write(body)
            return True
        if p == "/terms" and self.command in ("GET", "HEAD"):
            body = TERMS_HTML.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers()
            if self.command != "HEAD": self.wfile.write(body)
            return True
        if p == "/wa" and self.command == "GET":
            qs = parse_qs(u.query); req_a = (qs.get("acct") or [""])[0].strip().lstrip("@")
            a = req_a if req_a in accounts() else main_acct()
            src = (qs.get("s") or qs.get("src") or [""])[0][:40]
            if a:
                try:
                    run(a, "CREATE TABLE IF NOT EXISTS clicks(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, source TEXT, ua TEXT)")
                    run(a, "INSERT INTO clicks(ts, source, ua) VALUES(?,?,?)", (int(time.time()), src, self.headers.get("User-Agent", "")[:200]))
                except Exception: pass
            accounts_env = ""
            if a:
                accounts_env = os.environ.get(f"WA_LINK_{acct_profiles.safe_env_suffix(a)}", "").strip() or (acct_profiles.get_profile(a) or {}).get("wa_url", "")
            link = accounts_env or os.environ.get("WA_LINK", "").strip()
            if link.startswith(("https://", "http://")):
                self.send_response(302); self.send_header("Location", link); self.send_header("Cache-Control", "no-store"); self.end_headers()
            else:
                self._send(200, "WhatsApp сілтемесі әлі қосылмаған. Профильдегі байланысты қолданыңыз.".encode(), "text/plain; charset=utf-8")
            return True
        m = re.fullmatch(r"/av/(u/)?([A-Za-z0-9._]{1,40})\.jpg", p)
        if m and self.command in ("GET", "HEAD"):
            body = avatar_bytes(m.group(2), lead=bool(m.group(1)))
            if body:
                self.send_response(200); self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "public, max-age=86400"); self.end_headers()
                if self.command != "HEAD": self.wfile.write(body)
            else:
                self.send_response(404); self.send_header("Cache-Control", "public, max-age=600"); self.send_header("Content-Length", "0"); self.end_headers()
            return True
        m = re.fullmatch(r"/fonts/([A-Za-z]+\.ttf)", p)
        if m and self.command in ("GET", "HEAD") and m.group(1) in BRAND_FONTS:
            fp = os.path.join(FONT_DIR, m.group(1))
            if os.path.exists(fp):
                with open(fp, "rb") as f: body = f.read()
                self.send_response(200); self.send_header("Content-Type", "font/ttf"); self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "public, max-age=2592000, immutable"); self.end_headers()
                if self.command != "HEAD": self.wfile.write(body)
            else: self._send(404, b"not found", "text/plain")
            return True
        if p in ("/office", "/3d") and self.command in ("GET", "HEAD"):
            body = office_3d.OFFICE_HTML.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers()
            if self.command != "HEAD": self.wfile.write(body)
            return True
        if p == "/api/office" and self.command == "GET":
            st = office_3d.collect_office_state(DATA, accounts())
            self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return True
        m = re.fullmatch(r"/img/([0-9a-zA-Z_-]{6,48})\.png", p)
        if m:
            fp = os.path.join(DATA, "img", m.group(1) + ".png")
            if os.path.exists(fp):
                with open(fp, "rb") as f:
                    body = f.read()
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "public, max-age=86400"); self.end_headers()
                if self.command != "HEAD": self.wfile.write(body)
            else: self._send(404, b"not found", "text/plain")
            return True
        return False
    def do_HEAD(self):
        if not self._public(urlparse(self.path)): self.send_response(405); self.end_headers()
    def do_GET(self):
        if self._public(urlparse(self.path)): return
        u = urlparse(self.path); p = u.path
        if p in ops_api.ROUTES:
            # Read-only ops API: own token (AGENT_API_TOKEN), not the admin password.
            code, body, ctype = ops_api.handle(p, self.headers, u.query)
            self._send(code, body, ctype); return
        if p in ("/", "/index.html"):
            if not PASSWORD:
                self.send_response(503); self.end_headers(); self.wfile.write(b"ADMIN_PASSWORD is not set"); return
            body = PAGE.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache"); self.send_header("Expires", "0"); self.end_headers()
            self.wfile.write(body); return
        if not self._auth(): return
        try:
            if p == "/api/data": self._send(200, json.dumps(collect(), ensure_ascii=False, default=str).encode(), "application/json")
            elif p == "/export.csv": self._send(200, to_csv(), "text/csv; charset=utf-8")
            else: self._send(404, b"not found", "text/plain")
        except Exception as e: self._send(500, str(e).encode(), "text/plain")
    def do_POST(self):
        if not self._auth(): return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            self._send(200, json.dumps(act(urlparse(self.path).path, body)).encode(), "application/json")
        except Exception as e: self._send(500, str(e).encode(), "text/plain")

def _tg_public_url():
    d = (os.environ.get("PUBLIC_URL") or os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    if d and not d.startswith("http"):
        d = "https://" + d
    return d.rstrip("/")

def _tg_strip_style(obj):
    if isinstance(obj, dict):
        return {k: _tg_strip_style(v) for k, v in obj.items() if k != "style"}
    if isinstance(obj, list):
        return [_tg_strip_style(x) for x in obj]
    return obj

def _tg_api(tok, method, payload=None, timeout=15, _retry=True):
    try:
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = _UrlReq(f"https://api.telegram.org/bot{tok}/{method}", data=data,
                      headers={"Content-Type": "application/json; charset=utf-8"})
        with _UrlOpen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")[:240]
        except Exception:
            body = str(e)[:160]
        if _retry and payload and "reply_markup" in payload and ("400" in str(e) or "Bad Request" in body):
            clean = dict(payload)
            clean["reply_markup"] = _tg_strip_style(payload["reply_markup"])
            return _tg_api(tok, method, clean, timeout=timeout, _retry=False)
        if method != "getUpdates" or "timed out" not in body.lower():
            print(f"tg_api_err {method}: {body}", flush=True)
        return {}

def _tg_app_markup(rows=None):
    kb = list(rows or [])
    url = _tg_public_url()
    if url.startswith("https://"):
        kb.append([
            {"text": "📱 Админка", "web_app": {"url": url}, "style": "primary"},
            {"text": "🏢 3D Офис", "web_app": {"url": url + "/office"}},
        ])
    return {"inline_keyboard": kb} if kb else None

def _tg_approval_markup(acct, aid):
    return _tg_app_markup([[
        {"text": "✅ Жіберу", "callback_data": f"appr:ok:{acct}:{aid}", "style": "success"},
        {"text": "❌ Өткізу", "callback_data": f"appr:no:{acct}:{aid}", "style": "danger"},
    ]])

def _tg_status_markup(active="all"):
    accts = accounts()
    tabs = [{"text": ("• Барлығы" if active == "all" else "Барлығы"), "callback_data": "nav:all",
             **({"style": "primary"} if active == "all" else {})}]
    for a in accts[:3]:
        short = a.split(".")[0][:12]
        lbl = f"• @{short}" if active == a else f"@{short}"
        tabs.append({"text": lbl, "callback_data": f"nav:{a}", **({"style": "primary"} if active == a else {})})
    rows = [tabs[i:i + 2] for i in range(0, len(tabs), 2)]
    rows.append([
        {"text": "🔔 Бекітулер", "callback_data": "nav:pending"},
        {"text": "🔄 Жаңарту", "callback_data": f"nav:{active}"},
    ])
    return _tg_app_markup(rows)

def _tg_status_text(focus="all"):
    now_i = int(time.time())
    day_s = int(datetime.datetime.now(AL).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    wk_s = now_i - 7 * 86400
    accts = accounts()
    tot_pend = sum((q(a, "SELECT COUNT(*) n FROM approvals WHERE status='pending'") or [{"n": 0}])[0]["n"] for a in accts)
    if focus != "all" and focus in accts:
        p_today = (q(focus, "SELECT COUNT(*) n FROM posts WHERE ts>=?", (day_s,)) or [{"n": 0}])[0]["n"]
        r_today = (q(focus, "SELECT COUNT(*) n FROM replies WHERE ts>=?", (day_s,)) or [{"n": 0}])[0]["n"]
        l_today = (q(focus, "SELECT COUNT(*) n FROM leads WHERE ts>=? AND relevant=1", (day_s,)) or [{"n": 0}])[0]["n"]
        pend = (q(focus, "SELECT COUNT(*) n FROM approvals WHERE status='pending'") or [{"n": 0}])[0]["n"]
        wk = (q(focus, "SELECT COALESCE(SUM(views),0) v, COALESCE(SUM(likes),0) lk FROM posts WHERE ts>=?", (wk_s,)) or [{"v": 0, "lk": 0}])[0]
        top = q(focus, "SELECT text, views, likes FROM posts ORDER BY ts DESC LIMIT 1")
        lines = [
            f"📌 @{focus}",
            f"Бүгін: пост {p_today} · жауап {r_today} · лид {l_today}",
            f"7 күн: 👁 {wk['v']} · ♥ {wk['lk']} · бекіту {pend}",
        ]
        if top:
            lines.append(f"Соңғы пост ({top[0].get('views') or 0}👁): «{(top[0].get('text') or '')[:90]}»")
        return "\n".join(lines), tot_pend

    lines = ["📊 Threads Agent — жалпы күйі"]
    for a in accts:
        p_n = (q(a, "SELECT COUNT(*) n FROM posts WHERE ts>=?", (day_s,)) or [{"n": 0}])[0]["n"]
        r_n = (q(a, "SELECT COUNT(*) n FROM replies WHERE ts>=?", (day_s,)) or [{"n": 0}])[0]["n"]
        l_n = (q(a, "SELECT COUNT(*) n FROM leads WHERE ts>=? AND relevant=1", (day_s,)) or [{"n": 0}])[0]["n"]
        pend = (q(a, "SELECT COUNT(*) n FROM approvals WHERE status='pending'") or [{"n": 0}])[0]["n"]
        lines.append(f"• @{a}: пост {p_n} · жауап {r_n} · лид {l_n} · бекіту {pend}")
    if len(lines) == 1:
        lines.append("• Әзірге аккаунт базасы бос")
    lines.append(f"\nБекіту күтуде: {tot_pend} · Жоғарғы табтан аккаунт таңда 👇")
    return "\n".join(lines), tot_pend

def _tg_try_widget(tok, chat_id):
    """Attempt Bot API 10.4 In-Message HTML Widget; gracefully returns (ok, err_desc)."""
    st_txt, _ = _tg_status_text("all")
    rows_html = "".join(
        f"<div style='padding:6px 0;border-top:1px solid rgba(128,128,128,.2)'>{line}</div>"
        for line in st_txt.splitlines()[1:5]
    )
    html = (
        "<div style='font-family:sans-serif;padding:10px;color:var(--tg-theme-text-color,#fff)'>"
        "<div style='font-weight:700;margin-bottom:6px'>Threads Agent</div>"
        f"{rows_html}</div>"
    )
    res = _tg_api(tok, "sendWidget", {"chat_id": chat_id, "html": html})
    return bool(res.get("ok")), str(res.get("description") or "")

def _tg_pending_items(limit=3):
    items = []
    for a in accounts():
        for r in q(a, "SELECT id, ts, username, comment, answer, reason FROM approvals WHERE status='pending' ORDER BY ts DESC LIMIT ?", (limit,)):
            r["acct"] = a
            items.append(r)
    items.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    return items[:limit]

def _tg_send_pending(tok, chat_id, limit=3):
    items = _tg_pending_items(limit=limit)
    if not items:
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "✅ Қазір бекітуде тұрған коммент жоқ"})
        return
    for it in items:
        txt = (f"[{it['acct']}] 🔔 Бекіту #{it['id']} ({it.get('reason') or 'тексеру'})\n"
               f"@{it.get('username')}: «{(it.get('comment') or '')[:200]}»\n"
               f"Жауап: {(it.get('answer') or '')[:350]}")
        payload = {"chat_id": chat_id, "text": txt, "disable_web_page_preview": True}
        mk = _tg_approval_markup(it["acct"], it["id"])
        if mk:
            payload["reply_markup"] = mk
        _tg_api(tok, "sendMessage", payload)

_TG_CACHE = {}

def _tg_cache_put(obj):
    k = hashlib.md5(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:8]
    _TG_CACHE[k] = obj
    if len(_TG_CACHE) > 32:
        for old_k in list(_TG_CACHE.keys())[:-32]:
            _TG_CACHE.pop(old_k, None)
    return k

def _run_bot_json(acct, cli_args, timeout=75):
    bot_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.py")
    cmd = [sys.executable, bot_py, *cli_args, "--account", acct]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        lines = [l.strip() for l in (r.stdout or "").splitlines() if l.strip().startswith("{")]
        return json.loads(lines[-1]) if lines else {"ok": False, "error": (r.stderr or r.stdout or "no output")[:240]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:240]}

def _save_case(acct, item):
    """Queue a real client case (review/result text and/or screenshot) for one account's case posts."""
    text = item.get("text") or item.get("caption") or ""
    b_mod = sys.modules.get("bot")
    if b_mod and acct == getattr(b_mod, "ACCOUNT", "") and hasattr(b_mod, "case_add"):
        cid = b_mod.case_add(text, image=item.get("path") or "", source="tg")
        n = (b_mod.db_rows("SELECT COUNT(*) FROM cases WHERE status='new'") or [[0]])[0][0]
        return {"ok": bool(cid), "case_id": cid, "queued": n}
    args = ["case_add", "--text", text] + (["--image", item["path"]] if item.get("path") else [])
    return _run_bot_json(acct, args, timeout=60)

def _tg_offer_case(tok, chat_id, text="", path=""):
    key = _tg_cache_put({"text": (text or "")[:1500], "path": path or ""})
    btns = [{"text": f"📣 @{a.split('.')[0][:14]}", "callback_data": f"case:{a}:{key}", "style": "success"} for a in accounts()[:3]]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[{"text": "❌ Бас тарту", "callback_data": f"case::{key}"}]]
    preview = f"\n\n«{text[:300]}»" if text else ""
    _tg_api(tok, "sendMessage", {"chat_id": chat_id, "disable_web_page_preview": True, "reply_markup": _tg_app_markup(rows),
                                 "text": "📣 Клиенттің кейсі ме? Қай аккаунт оны атсыз кейс-пост қылсын?" + preview})

def _tg_download_photo(tok, photos):
    best = sorted(photos or [], key=lambda x: x.get("file_size") or 0)[-1]
    fid = best.get("file_id")
    if not fid:
        return ""
    meta = _tg_api(tok, "getFile", {"file_id": fid})
    fpath = (meta.get("result") or {}).get("file_path")
    if not fpath:
        return ""
    url = f"https://api.telegram.org/file/bot{tok}/{fpath}"
    inbox = os.path.join(DATA, "tg_inbox"); os.makedirs(inbox, exist_ok=True)
    out = os.path.join(inbox, f"{hashlib.md5(fid.encode()).hexdigest()[:10]}.jpg")
    with _UrlOpen(_UrlReq(url), timeout=30) as r, open(out, "wb") as f:
        f.write(r.read())
    return out

def _owner_pick_acct(ask):
    """/post text may name the account (studentswork, студентсворк, @esse...). Returns acct or ''."""
    low = (ask or "").lower()
    translit = {"студентсворк": "studentswork", "студентс ворк": "studentswork", "эссе": "esse", "педагог": "pedagog"}
    for k, v in translit.items():
        low = low.replace(k, v)
    accs = accounts()
    for a in accs:
        stem = a.split(".")[0].lower()
        if stem and (stem in low or stem.replace("_", "") in low.replace("_", "")):
            return a
    return accs[0] if len(accs) == 1 else ""

def _owner_draft_job(tok, chat_id, msg_id, acct, key):
    """Background: the agent itself writes the /post draft (3 drafts + judge + owner rules) and its card, then shows it."""
    item = _TG_CACHE.get(key) or {}
    res = _run_bot_json(acct, ["owner_draft", "--ask", item.get("ask") or ""], timeout=420)
    if not res.get("ok"):
        _tg_api(tok, "deleteMessage", {"chat_id": chat_id, "message_id": msg_id})
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"⚠️ Агент жаза алмады: {res.get('error')}"})
        return
    item.update(acct=acct, text=res.get("text") or "", kind=res.get("kind") or "", tag=res.get("tag") or "", img_id=res.get("img_id") or "")
    _TG_CACHE[key] = item
    kb = _tg_app_markup([
        [{"text": "✅ Жариялау", "callback_data": f"ownp:pb:{acct}:{key}", "style": "success"},
         {"text": "🔄 Басқасын жаз", "callback_data": f"ownp:dr:{acct}:{key}", "style": "primary"}],
        [{"text": "🗑 Керек емес", "callback_data": f"ownp:rm::{key}", "style": "danger"}],
    ])
    cap = (f"✍️ @{acct} агенті өзі жазды ({res.get('kind') or '-'}, #{res.get('tag') or '-'}, {res.get('drafts') or 1} нұсқадан таңдады):\n\n"
           f"{res.get('text')}")
    _tg_api(tok, "deleteMessage", {"chat_id": chat_id, "message_id": msg_id})
    sent = {}
    if res.get("img_url") and len(cap) <= 1000:
        sent = _tg_api(tok, "sendPhoto", {"chat_id": chat_id, "photo": res["img_url"], "caption": cap, "reply_markup": kb or {"inline_keyboard": []}}, timeout=40)
    if not sent.get("ok"):
        if res.get("img_url"):
            _tg_api(tok, "sendPhoto", {"chat_id": chat_id, "photo": res["img_url"]}, timeout=40)
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": cap[:3900], "disable_web_page_preview": True, "reply_markup": kb or {"inline_keyboard": []}})

def _owner_publish_job(tok, chat_id, acct, key):
    item = _TG_CACHE.get(key) or {}
    txt = (item.get("text") or "") + (f"\nTAG: {item['tag']}" if item.get("tag") else "")
    args = ["post", "--now", "--text", txt, "--role", "owner"] + (["--img", item["img_id"]] if item.get("img_id") else []) + (["--kind", item["kind"]] if item.get("kind") else [])
    res = _run_bot_json(acct, args, timeout=180)
    if res.get("published"):
        _TG_CACHE.pop(key, None)
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"✅ @{acct} парақшасына жарияланды" + (" (суретімен)" if item.get("img_id") else "")})
    else:
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"⚠️ Жарияланбады: {res.get('error') or res.get('skipped') or 'ID жоқ'}"})

def _tg_download_document(tok, doc):
    fid = (doc or {}).get("file_id")
    if not fid:
        return "", ""
    meta = _tg_api(tok, "getFile", {"file_id": fid})
    fpath = (meta.get("result") or {}).get("file_path")
    if not fpath:
        return "", ""
    url = f"https://api.telegram.org/file/bot{tok}/{fpath}"
    with _UrlOpen(_UrlReq(url), timeout=30) as r:
        raw = r.read().decode("utf-8", errors="ignore")
    return raw, str((doc or {}).get("file_name") or "notebooklm.txt")


def _tg_ingest_source(raw_text, target_acct="all", source_name="tg"):
    from agents import knowledge_hub as _kh
    tgts = accounts() if target_acct in ("", "all") else ([target_acct] if target_acct in accounts() else [])
    counts = {}
    for a in tgts:
        tmp = os.path.join(DATA, f"_src_{hashlib.md5((raw_text[:200] + a).encode()).hexdigest()[:8]}.txt")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(raw_text)
        try:
            b_mod = sys.modules.get("bot")
            if b_mod and a == getattr(b_mod, "ACCOUNT", "") and hasattr(b_mod, "kb_add"):
                n = _kh.ingest_text_source(raw_text, a, b_mod.kb_add, source_name=source_name)
                counts[a] = n
            else:
                res = _run_bot_json(a, ["add_source", "--file", tmp, "--source", source_name], timeout=60)
                counts[a] = int(res.get("added") or 0)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return counts


def _tg_set_post_mode(mode_val):
    v = "1" if str(mode_val).lower() in ("1", "approval", "draft", "on") else "0"
    for a in accounts():
        run(a, "INSERT OR REPLACE INTO kv(k, v) VALUES('post_approval_mode', ?)", (v,))
    return v


_RICH_PENDING = {}
_RICH_BUSY = set()
_RICH_LOCK = threading.Lock()


def _rich_job(tok, chat_id, account, payload):
    result = "Нәтиже белгісіз. Қайталаудан бұрын Threads-ті тексеріңіз."
    try:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rich_media.py")
        proc = subprocess.run([sys.executable, script, "--account", account], timeout=1200,
                              input=json.dumps({"account": account, "payload": payload}),
                              env=dict(os.environ, DATA_DIR=DATA), capture_output=True, text=True)
        if proc.returncode == 0:
            result = json.loads(proc.stdout.splitlines()[-1])["result"]
    except (OSError, subprocess.TimeoutExpired, IndexError, ValueError, KeyError):
        pass  # Never replay or forward raw API errors to Telegram.
    finally:
        with _RICH_LOCK:
            _RICH_BUSY.discard(account)
    _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"@{account}: {result}"})


def _tg_rich(tok, chat_id, msg, cmd, parts):
    import rich_media
    import secrets
    if (not rich_media.enabled() or msg["chat"].get("type") != "private"
            or str((msg.get("from") or {}).get("id")) != chat_id or msg.get("forward_origin")):
        return

    def send(text):
        return _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": text,
                                           "disable_web_page_preview": True}).get("ok")

    active = set(accounts()) & set(acct_profiles.configured_accounts())
    if cmd == "/rich_approve":
        with _RICH_LOCK:
            pending = _RICH_PENDING.get(chat_id)
            if (not pending or len(parts) != 2 or pending[0] != parts[1] or pending[1] < time.monotonic()
                    or pending[2] not in active or pending[2] in _RICH_BUSY):
                pending = None
            else:
                _RICH_PENDING.pop(chat_id)
                _RICH_BUSY.add(pending[2])
        if not pending:
            send("Растау жарамсыз, мерзімі өтті немесе аккаунт бос емес.")
            return
        threading.Thread(target=_rich_job, args=(tok, chat_id, *pending[2:]), daemon=True).start()
        return
    try:
        account = parts[1].lstrip("@")
        if account not in active:
            raise ValueError
        if msg.get("document"):
            doc = msg["document"]
            if len(parts) != 2 or not 0 < doc.get("file_size", 0) <= 100000:
                raise ValueError
            raw, _ = _tg_download_document(tok, doc)
        else:
            raw = parts[2]
        from bot import strip_trailing_dot
        caption, _, _ = rich_media.parse(raw)
        if strip_trailing_dot(caption) != caption:
            send("Мәтін соңындағы нүктені немесе бос орынды алып тастаңыз.")
            return
        payload = json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True)
    except (IndexError, ValueError, TypeError, OSError, RecursionError):
        send('Үлгі: /rich @account {"text":"...","gif_id":"..."}')
        return
    preview = f"@{account}\n{payload}"
    for start in range(0, len(preview), 2000):
        if not send(preview[start:start + 2000]):
            return
    key = secrets.token_hex(12)
    with _RICH_LOCK:
        _RICH_PENDING[chat_id] = (key, time.monotonic() + 600, account, payload)
    send(f"@{account} — жариялауды растау (10 минут):\n/rich_approve {key}")


def tg_handle_update(upd, tok, chat_id):
    if not isinstance(upd, dict):
        return
    allowed_ids = set(_tg_admin_ids(chat_id))
    cq = upd.get("callback_query")
    if cq:
        msg = cq.get("message") or {}
        sender_chat = str((msg.get("chat") or {}).get("id", ""))
        if sender_chat not in allowed_ids:
            return
        chat_id = sender_chat
        data = str(cq.get("data") or "")
        if data == "nav:pending":
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"]})
            _tg_send_pending(tok, chat_id, limit=5)
            return
        if data.startswith("nav:"):
            focus = data.split(":", 1)[1]
            st_txt, _ = _tg_status_text(focus)
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"]})
            _tg_api(tok, "editMessageText", {
                "chat_id": chat_id, "message_id": msg.get("message_id"),
                "text": st_txt, "reply_markup": _tg_status_markup(focus) or {"inline_keyboard": []},
            })
            return
        m_u = re.fullmatch(r"urlact:(tr|ld):([^:]+):([0-9a-f]+)", data)
        if m_u:
            kind_u, acct_u, key_u = m_u.groups()
            item = _TG_CACHE.get(key_u)
            if not item:
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Ескірген — сілтемені қайта жіберіңіз"})
                return
            if kind_u == "tr":
                res = act("/api/import_trend", {
                    "acct": "all", "text": item.get("text") or "", "author": item.get("username") or "",
                    "permalink": item.get("url") or "", "why": "Telegram-нан қосылған тренд/бәсекелес",
                })
                done_txt = f"📊 Тренд және бәсекелес базасына қосылды ({len(res.get('accounts') or [])} аккаунт)"
            else:
                res = manual_reply(acct_u if acct_u in accounts() else main_acct(), {
                    "ref": item.get("url") or "", "text": item.get("text") or "", "username": item.get("username") or "",
                    "answer": item.get("answer") or "", "send": True,
                })
                done_txt = "✅ Комментарий жарияланды" if res.get("published") else f"⚠️ Жіберілмеді: {res.get('error') or res.get('reason') or 'ID жоқ'}"
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": done_txt[:180]})
            _tg_api(tok, "editMessageText", {
                "chat_id": chat_id, "message_id": msg.get("message_id"),
                "text": ((msg.get("text") or "") + "\n\n" + done_txt)[:3800], "reply_markup": {"inline_keyboard": []},
            })
            return
        m_o = re.fullmatch(r"ownp:(dr|pb|rm):([^:]*):([0-9a-f]+)", data)
        if m_o:
            act_o, acct_o, key_o = m_o.groups()
            item = _TG_CACHE.get(key_o)
            mid = msg.get("message_id")
            if act_o == "rm":
                _TG_CACHE.pop(key_o, None)
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Өшірілді"})
                _tg_api(tok, "editMessageReplyMarkup", {"chat_id": chat_id, "message_id": mid, "reply_markup": {"inline_keyboard": []}})
                return
            if not item or acct_o not in accounts():
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Ескірген, /post қайта жазыңыз"})
                return
            _tg_api(tok, "editMessageReplyMarkup", {"chat_id": chat_id, "message_id": mid, "reply_markup": {"inline_keyboard": []}})
            if act_o == "pb":
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Жарияланып жатыр..."})
                threading.Thread(target=_owner_publish_job, args=(tok, chat_id, acct_o, key_o), daemon=True).start()
            else:
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Агент жазып жатыр..."})
                wait = _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"✍️ @{acct_o} агенті жазып жатыр (3 нұсқа, ең мықтысын таңдайды, сурет салады), 1-3 минут..."})
                threading.Thread(target=_owner_draft_job, args=(tok, chat_id, (wait.get("result") or {}).get("message_id"), acct_o, key_o), daemon=True).start()
            return
        m_p = re.fullmatch(r"phact:(dr|pb|rm):([^:]*):([0-9a-f]+)", data)
        if m_p:
            act_p, acct_p, key_p = m_p.groups()
            item = _TG_CACHE.get(key_p)
            if act_p == "rm":
                _TG_CACHE.pop(key_p, None)
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Өшірілді"})
                _tg_api(tok, "editMessageText", {"chat_id": chat_id, "message_id": msg.get("message_id"), "text": "🗑 Фото тоқтатылды", "reply_markup": {"inline_keyboard": []}})
                return
            if not item or acct_p not in accounts():
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Ескірген — фотоны қайта жіберіңіз"})
                return
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Дайындалып жатыр..."})
            b_mod = sys.modules.get("bot")
            if act_p == "dr":
                if b_mod and acct_p == getattr(b_mod, "ACCOUNT", ""):
                    res = b_mod.cmd_post_media(item["path"], caption=item.get("caption") or "", send=False)
                else:
                    args = ["post_media", "--image", item["path"]] + (["--caption", item["caption"]] if item.get("caption") else [])
                    res = _run_bot_json(acct_p, args, timeout=90)
                if res.get("ok"):
                    item["draft_cap"] = res.get("caption") or ""; item["tag"] = res.get("tag") or ""
                    kb = _tg_app_markup([[
                        {"text": "✅ Пост қылып шығару", "callback_data": f"phact:pb:{acct_p}:{key_p}", "style": "success"},
                        {"text": "🗑 Өшіру", "callback_data": f"phact:rm::{key_p}", "style": "danger"},
                    ]])
                    _tg_api(tok, "editMessageText", {
                        "chat_id": chat_id, "message_id": msg.get("message_id"),
                        "text": f"🖼 @{acct_p} посты дайын (#{res.get('tag') or '-'}):\n\n{res.get('caption')}",
                        "reply_markup": kb or {"inline_keyboard": []},
                    })
                else:
                    _tg_api(tok, "editMessageText", {"chat_id": chat_id, "message_id": msg.get("message_id"), "text": f"⚠️ {res.get('error')}", "reply_markup": {"inline_keyboard": []}})
            else:
                cap = item.get("draft_cap") or item.get("caption") or ""
                if b_mod and acct_p == getattr(b_mod, "ACCOUNT", ""):
                    res = b_mod.cmd_post_media(item["path"], caption=cap, tag=item.get("tag") or "", send=True)
                else:
                    args = ["post_media", "--image", item["path"], "--send"] + (["--caption", cap] if cap else []) + (["--tag", item["tag"]] if item.get("tag") else [])
                    res = _run_bot_json(acct_p, args, timeout=90)
                done_txt = f"✅ @{acct_p} парақшасына жарияланды!" if res.get("published") else f"⚠️ Қате: {res.get('error')}"
                _tg_api(tok, "editMessageText", {"chat_id": chat_id, "message_id": msg.get("message_id"), "text": ((msg.get("text") or "") + "\n\n" + done_txt)[:3800], "reply_markup": {"inline_keyboard": []}})
            return
        m_cp = re.fullmatch(r"casep:([0-9a-f]+)", data)
        if m_cp:
            item = _TG_CACHE.get(m_cp.group(1))
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], **({} if item else {"text": "Ескірген — фотоны қайта жіберіңіз"})})
            if item:
                _tg_offer_case(tok, chat_id, item.get("caption") or "", item.get("path") or "")
            return
        m_c = re.fullmatch(r"case:([^:]*):([0-9a-f]+)", data)
        if m_c:
            acct_c, key_c = m_c.groups()
            item = _TG_CACHE.get(key_c)
            if not acct_c:
                _TG_CACHE.pop(key_c, None)
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Бас тартылды"})
                _tg_api(tok, "editMessageText", {"chat_id": chat_id, "message_id": msg.get("message_id"), "text": "🗑 Кейс сақталмады", "reply_markup": {"inline_keyboard": []}})
                return
            if not item or acct_c not in accounts():
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Ескірген — қайта жіберіңіз"})
                return
            res = _save_case(acct_c, item)
            _TG_CACHE.pop(key_c, None)
            done_txt = (f"✅ Кейс @{acct_c} кезегіне қосылды (кезекте: {res.get('queued')}). Агент оны келесі қызмет постында атсыз кейс-пост қылып шығарады."
                        if res.get("ok") else f"⚠️ Сақталмады: {res.get('error') or 'мәтін тым қысқа'}")
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": done_txt[:180]})
            _tg_api(tok, "editMessageText", {"chat_id": chat_id, "message_id": msg.get("message_id"),
                                             "text": ((msg.get("text") or "") + "\n\n" + done_txt)[:3800], "reply_markup": {"inline_keyboard": []}})
            return
        m_pfb = re.fullmatch(r"pfb:(lead|ok|bad_robot|bad_weak|bad_ad):([^:]+):([^:]+)", data)
        if m_pfb:
            act_f, acct_f, pid_f = m_pfb.groups()
            if acct_f not in accounts():
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Аккаунт табылмады"})
                return
            rows_p = q(acct_f, "SELECT kind, text FROM posts WHERE id=?", (pid_f,))
            if not rows_p:
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Пост базадан табылмады"})
                return
            p_kind = rows_p[0].get("kind") or "пост"
            p_text = rows_p[0].get("text") or ""
            _fmap = {
                "lead": (2, "💰 Клиент/лид келді", "💰 Лид ретінде белгіленді — агент осы форматты күшейтеді"),
                "ok": (1, "👍 Иесі мақұлдады", "👍 Жақсы үлгі ретінде сақталды"),
                "bad_robot": (-1, "Роботша / табиғи емес стиль", "🤖 Ескертілді — роботша стильге тыйым салынды"),
                "bad_weak": (-1, "Тақырып әлсіз не қайталанды", "♻️ Ескертілді — қайталанбайды"),
                "bad_ad": (-1, "Тым жарнамалық", "⚠️ Ескертілді — жарнама жұмсартылады"),
            }
            rating, note, badge = _fmap[act_f]
            _fb_table(acct_f)
            run(acct_f, "INSERT OR REPLACE INTO post_feedback(post_id, ts, rating, note) VALUES(?,?,?,?)",
                (pid_f, int(time.time()), rating, note[:300]))
            _teach(acct_f, "post:" + str(pid_f), rating, f"[пост, {p_kind}] {p_text}", note, "example_post")
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge[:180]})
            _tg_api(tok, "editMessageText", {
                "chat_id": chat_id,
                "message_id": msg.get("message_id"),
                "text": ((msg.get("text") or "") + "\n\n" + badge)[:3800],
                "reply_markup": {"inline_keyboard": []},
            })
            return
        m_dp = re.fullmatch(r"dpact:(pb|rw|rwr|rwp|rm):([^:]+):(\d+)", data)
        if m_dp:
            act_dp, acct_dp, did_s = m_dp.groups()
            did = int(did_s)
            if acct_dp not in accounts():
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Аккаунт табылмады"})
                return
            if act_dp == "rm":
                run(acct_dp, "UPDATE draft_posts SET status='rejected' WHERE id=? AND status='pending'", (did,))
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Өшірілді"})
                _tg_api(tok, "editMessageText", {
                    "chat_id": chat_id, "message_id": msg.get("message_id"),
                    "text": ((msg.get("text") or "") + "\n\n❌ Өшірілді (жарияланбайды)")[:3800],
                    "reply_markup": {"inline_keyboard": []},
                })
                return
            if act_dp == "pb":
                _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Жарияланып жатыр..."})
                res = _run_bot_json(acct_dp, ["publish_draft", "--id", str(did)], timeout=120)
                badge = f"@{acct_dp} #{did}: нәтиже белгісіз. Қайталау алдында Threads-ті тексеріңіз."
                if res.get("ok"):
                    badge = "✅ Парақшаға жарияланды"
                elif res.get("status") == "pending":
                    badge = "Жіберілмеді: тексеріс немесе лимит."
                buttons = msg.get("reply_markup") if res.get("status") == "pending" else None
                _tg_api(tok, "editMessageText", {
                    "chat_id": chat_id, "message_id": msg.get("message_id"),
                    "text": ((msg.get("text") or "") + "\n\n" + badge)[:3800],
                    "reply_markup": buttons or {"inline_keyboard": []},
                })
                return
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Қайта жазып жатыр..."})
            _regen_args = ["regen_draft", "--id", str(did)]
            if act_dp == "rwr":
                _regen_args += ["--reason", "Роботша / табиғи емес стиль"]
            elif act_dp == "rwp":
                _regen_args += ["--reason", "Қайталанды / тақырып әлсіз"]
            res = _run_bot_json(acct_dp, _regen_args, timeout=180)
            if res.get("ok"):
                rlbl = "ҚЫЗМЕТ" if res.get("role") in ("service", "promo") else "ПАЙДА"
                kb_dp = _tg_app_markup([
                    [{"text": "✅ Шығару", "callback_data": f"dpact:pb:{acct_dp}:{did}", "style": "success"},
                     {"text": "🔄 Қайта жазу", "callback_data": f"dpact:rw:{acct_dp}:{did}", "style": "primary"}],
                    [{"text": "🤖 Роботша → Қайта жаз", "callback_data": f"dpact:rwr:{acct_dp}:{did}"},
                     {"text": "♻️ Қайталанды → Қайта жаз", "callback_data": f"dpact:rwp:{acct_dp}:{did}"}],
                    [{"text": "❌ Өшіру", "callback_data": f"dpact:rm:{acct_dp}:{did}", "style": "danger"}],
                ])
                _tg_api(tok, "editMessageText", {
                    "chat_id": chat_id, "message_id": msg.get("message_id"),
                    "text": f"📝 @{acct_dp} · {rlbl} ({res.get('kind') or '-'})\n\n{(res.get('text') or '')[:3200]}",
                    "reply_markup": kb_dp or {"inline_keyboard": []},
                })
            else:
                _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"⚠️ Қайта жазу сәтсіз: {res.get('error')}"})
            return
        m = re.fullmatch(r"appr:(ok|no):([^:]+):(\d+)", data)
        if not m:
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Белгісіз әрекет"})
            return
        act_k, acct, aid = m.group(1), m.group(2), int(m.group(3))
        if acct not in accounts():
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Аккаунт табылмады"})
            return
        cur = q(acct, "SELECT status FROM approvals WHERE id=?", (aid,))
        if not cur or cur[0].get("status") != "pending":
            note = "Бұрын өңделген (" + (cur[0].get("status") if cur else "жоқ") + ")"
            _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": note})
            return
        new_st = "approved" if act_k == "ok" else "rejected"
        run(acct, "UPDATE approvals SET status=? WHERE id=? AND status='pending'", (new_st, aid))
        badge = "✅ Бекітілді — 60с ішінде жарияланады" if act_k == "ok" else "❌ Өткізіп жіберілді"
        _tg_api(tok, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge})
        old_txt = (msg.get("text") or "").strip()
        _tg_api(tok, "editMessageText", {
            "chat_id": chat_id, "message_id": msg.get("message_id"),
            "text": (old_txt + "\n\n" + badge)[:3800],
            "reply_markup": {"inline_keyboard": []},
        })
        return

    msg = upd.get("message")
    if not msg:
        return
    sender_chat = str((msg.get("chat") or {}).get("id", ""))
    txt_in = (msg.get("text") or "").strip()
    if txt_in.split()[0].split("@")[0].lower() == "/myid" if txt_in else False:
        _tg_api(tok, "sendMessage", {"chat_id": sender_chat, "text": f"🆔 Сіздің Telegram ID: {sender_chat}"})
        return
    if sender_chat not in allowed_ids:
        print(f"tg_ignored sender={sender_chat} allowed={sorted(allowed_ids)}", flush=True)
        if txt_in.startswith("/"):
            _tg_api(tok, "sendMessage", {"chat_id": sender_chat, "text": f"⛔ Доступ жоқ.\nСіздің Telegram ID: {sender_chat}"})
        return
    chat_id = sender_chat
    parts = (txt_in or msg.get("caption") or "").split(None, 2)
    command = parts[0].split("@")[0].lower() if parts else ""
    if command in ("/rich", "/rich_approve"):
        _tg_rich(tok, chat_id, msg, command, parts)
        return
    if msg.get("document"):
        doc = msg.get("document") or {}
        fn = str(doc.get("file_name") or "").lower()
        if fn.endswith((".txt", ".md")):
            raw_doc, dname = _tg_download_document(tok, doc)
            if not raw_doc:
                _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "⚠️ Файлды оқу мүмкін болмады"})
                return
            cap_acct = _owner_pick_acct(msg.get("caption") or dname) or "all"
            res_cnts = _tg_ingest_source(raw_doc, cap_acct, source_name=dname)
            summary = ", ".join(f"@{a}: +{n}" for a, n in res_cnts.items())
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"📚 Notebook/Дереккөз базаға қосылды ({dname}):\n{summary}"})
            return
    if msg.get("photo"):
        try:
            fp = _tg_download_photo(tok, msg["photo"])
        except Exception:
            fp = ""
        if not fp:
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "⚠️ Суретті жүктеу мүмкін болмады"})
            return
        key_p = _tg_cache_put({"path": fp, "caption": (msg.get("caption") or "").strip()})
        btns = [{"text": f"@{a.split('.')[0][:14]}", "callback_data": f"phact:dr:{a}:{key_p}", "style": "primary"} for a in accounts()[:3]]
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[{"text": "📣 Бұл клиент кейсі (отзыв/нәтиже)", "callback_data": f"casep:{key_p}"}],
                                                                  [{"text": "❌ Бас тарту", "callback_data": f"phact:rm::{key_p}"}]]
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "🖼 Қай аккаунтқа пост дайындайын?", "reply_markup": _tg_app_markup(rows)})
        return
    url_m = re.search(r"https?://(?:www\.)?threads\.(?:com|net)/\S+", txt_in)
    if url_m and not txt_in.startswith("/"):
        turl = url_m.group(0).rstrip(".,);")
        acct0 = main_acct()
        res = manual_reply(acct0, {"ref": turl, "send": False})
        if not res.get("ok"):
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"🔗 Пост оқылмады: {res.get('error')}", "disable_web_page_preview": True})
            return
        key_u = _tg_cache_put({"url": turl, "text": res.get("text") or "", "username": res.get("username") or "", "answer": res.get("answer") or ""})
        kb = _tg_app_markup([
            [{"text": "📊 Тренд / Бәсекелеске қосу", "callback_data": f"urlact:tr:{acct0}:{key_u}", "style": "primary"}],
            [{"text": f"💬 @{acct0.split('.')[0]} атынан жауап жазу", "callback_data": f"urlact:ld:{acct0}:{key_u}", "style": "success"}],
        ])
        _tg_api(tok, "sendMessage", {
            "chat_id": chat_id, "disable_web_page_preview": True, "reply_markup": kb,
            "text": f"🔗 @{res.get('username') or '?'}\n«{(res.get('text') or '')[:260]}»\n\n💬 Дайын жауап:\n{(res.get('answer') or '')[:240]}",
        })
        return
    cmd = txt_in.split()[0].split("@")[0].lower() if txt_in else ""
    if cmd == "/post":
        ask_o = txt_in.split(None, 1)[1].strip() if len(txt_in.split(None, 1)) > 1 else ""
        key_o = _tg_cache_put({"ask": ask_o, "t": time.time()})
        acct_o = _owner_pick_acct(ask_o)
        if not acct_o:
            btns = [{"text": f"@{a.split('.')[0][:14]}", "callback_data": f"ownp:dr:{a}:{key_o}", "style": "primary"} for a in accounts()[:4]]
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "✍️ Қай аккаунттың агенті жазсын?",
                                         "reply_markup": {"inline_keyboard": [btns[i:i + 2] for i in range(0, len(btns), 2)]}})
            return
        wait = _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"✍️ @{acct_o} агенті жазып жатыр (3 нұсқа, ең мықтысын таңдайды, сурет салады), 1-3 минут..."})
        threading.Thread(target=_owner_draft_job, args=(tok, chat_id, (wait.get("result") or {}).get("message_id"), acct_o, key_o), daemon=True).start()
        return
    if cmd == "/case":
        body_c = txt_in.split(None, 1)[1].strip() if len(txt_in.split(None, 1)) > 1 else ""
        if not body_c:
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "Клиенттің отзывын не нәтижесін жазыңыз, мысалы:\n/case дипломды 90 баллға қорғады, 5 күнде жасадық\n\nНемесе отзывты/скриншотты ботқа жай пересылать етіңіз."})
            return
        _tg_offer_case(tok, chat_id, body_c)
        return
    is_fwd = bool(msg.get("forward_origin") or msg.get("forward_from") or msg.get("forward_sender_name") or msg.get("forward_date"))
    if txt_in and not txt_in.startswith("/") and (is_fwd or len(txt_in) >= 15):
        _tg_offer_case(tok, chat_id, txt_in)   # a forwarded review / typed client result -> offer to queue it as a case post
        return
    if cmd in ("/start", "/status", "/help"):
        st_txt, tot_pend = _tg_status_text("all")
        payload = {"chat_id": chat_id, "text": st_txt, "disable_web_page_preview": True}
        mk = _tg_status_markup("all")
        if mk:
            payload["reply_markup"] = mk
        _tg_api(tok, "sendMessage", payload)
        if tot_pend > 0 and cmd == "/start":
            _tg_send_pending(tok, chat_id, limit=3)
    elif cmd == "/widget":
        ok_w, err_w = _tg_try_widget(tok, chat_id)
        if not ok_w:
            st_txt, _ = _tg_status_text("all")
            payload = {"chat_id": chat_id, "text": st_txt + f"\n\n⚠️ sendWidget әзірге Telegram жағынан шектелген ({err_w[:80]}), орнына интерактивті панель ашылды:", "disable_web_page_preview": True}
            mk = _tg_status_markup("all")
            if mk:
                payload["reply_markup"] = mk
            _tg_api(tok, "sendMessage", payload)
    elif cmd == "/pending":
        _tg_send_pending(tok, chat_id, limit=5)
    elif cmd == "/trends":
        lines = ["🔥 Трендтер мен бәсекелес зерттеуі"]
        for a in accounts():
            trs = q(a, "SELECT day, trend, idea_topic FROM trends ORDER BY ts DESC LIMIT 2")
            ins = q(a, "SELECT text FROM knowledge WHERE active=1 AND kind IN ('insight','trend') ORDER BY ts DESC LIMIT 1")
            comps = (q(a, "SELECT COUNT(*) n FROM competitors") or [{"n": 0}])[0]["n"]
            lines.append(f"\n📌 @{a} (бәсекелес: {comps})")
            for tr in trs:
                lines.append(f"• {tr.get('trend')}: {(tr.get('idea_topic') or '')[:80]}")
            if ins:
                lines.append(f"💡 {(ins[0].get('text') or '')[:140]}")
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "\n".join(lines)[:3900], "disable_web_page_preview": True})
    elif cmd == "/evolve":
        lines = ["🧬 Өсу және стратегия жаңартуы"]
        for a in accounts():
            res = _run_bot_json(a, ["evolve"], timeout=90)
            if res.get("evolved"):
                lines.append(f"• @{a}: {res.get('week')} · WA {res.get('wa_clicks')} клик · +{res.get('insights')} инсайт")
            else:
                lines.append(f"• @{a}: {res.get('skipped') or res.get('error') or 'ok'}")
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "\n".join(lines)[:3800], "disable_web_page_preview": True})
    elif cmd == "/mode":
        arg_m = txt_in.split(None, 1)[1].strip().lower() if len(txt_in.split(None, 1)) > 1 else ""
        if arg_m in ("approval", "draft", "manual", "1"):
            _tg_set_post_mode("1")
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "✅ Режим: Бекіту (APPROVAL). Енді барлық жаңа пост алдымен осында тексеріске келеді, сіз «Шығару» басқан соң ғана жарияланады."})
        elif arg_m in ("auto", "0"):
            _tg_set_post_mode("0")
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "✅ Режим: Авто (CRITIC ≥ 8/10). Сыншы сүзгісінен өткен 3 пайда + 3 қызмет посты автоматты шығады."})
        else:
            cur_m = []
            for a in accounts():
                r = q(a, "SELECT v FROM kv WHERE k='post_approval_mode'")
                v = (r[0]["v"] if r else os.environ.get("POST_APPROVAL_MODE", "0"))
                cur_m.append(f"• @{a}: {'APPROVAL (бекіту)' if v == '1' else 'AUTO (сыншы ≥8)'}")
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "⚙️ Пост режимі:\n" + "\n".join(cur_m) + "\n\nӨзгерту: `/mode approval` немесе `/mode auto`"})
    elif cmd == "/add_source":
        body_s = txt_in.split(None, 1)[1].strip() if len(txt_in.split(None, 1)) > 1 else ""
        if len(body_s) < 20:
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "📚 NotebookLM не нақты дереккөз қосу:\n`/add_source <мәтін>` немесе жай `.txt`/`.md` файл жіберіңіз."})
        else:
            tgt_a = _owner_pick_acct(body_s.splitlines()[0]) or "all"
            res_cnts = _tg_ingest_source(body_s, tgt_a, source_name="tg_cmd")
            _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "📚 Білім қорына қосылды:\n" + ", ".join(f"@{a}: +{n}" for a, n in res_cnts.items())})
    elif cmd == "/kb":
        lines = ["📚 Білім қоры (Source-Grounded KB):"]
        for a in accounts():
            tot = (q(a, "SELECT COUNT(*) n FROM knowledge WHERE active=1") or [{"n": 0}])[0]["n"]
            nb = (q(a, "SELECT COUNT(*) n FROM knowledge WHERE active=1 AND (source LIKE 'notebook:%' OR source LIKE 'nb_import:%')") or [{"n": 0}])[0]["n"]
            pend_d = (q(a, "SELECT COUNT(*) n FROM draft_posts WHERE status='pending'") or [{"n": 0}])[0]["n"]
            lines.append(f"• @{a}: барлығы {tot} (Notebook: {nb}) · черновик: {pend_d}")
        _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": "\n".join(lines)})
    elif cmd == "/lead":
        arg_l = txt_in.split(None, 1)[1].strip() if len(txt_in.split(None, 1)) > 1 else ""
        if arg_l:
            toks_l = arg_l.split(None, 1)
            pid_l = toks_l[0].strip()
            note_l = ("💰 Клиент/лид келді" + (f": {toks_l[1].strip()}" if len(toks_l) > 1 else ""))[:300]
            found_a = None
            for a in accounts():
                rr = q(a, "SELECT kind, text FROM posts WHERE id=?", (pid_l,))
                if rr:
                    found_a = (a, rr[0].get("kind") or "пост", rr[0].get("text") or "")
                    break
            if not found_a:
                _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"⚠️ `{pid_l}` ID-лі пост табылмады."})
            else:
                a_l, k_l, t_l = found_a
                _fb_table(a_l)
                run(a_l, "INSERT OR REPLACE INTO post_feedback(post_id, ts, rating, note) VALUES(?,?,?,?)",
                    (pid_l, int(time.time()), 2, note_l))
                _teach(a_l, "post:" + str(pid_l), 2, f"[пост, {k_l}] {t_l}", note_l, "example_post")
                _tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"💰 @{a_l} посты ({pid_l}) ЛИД ретінде белгіленді!\nАгент осы форматты күшейтеді."})
        else:
            recent_posts = []
            tot_leads = 0
            for a in accounts():
                _fb_table(a)
                tot_leads += (q(a, "SELECT COUNT(*) n FROM post_feedback WHERE rating>=2") or [{"n": 0}])[0]["n"]
                for r in q(a, "SELECT id, ts, kind, text FROM posts WHERE COALESCE(deleted,0)=0 ORDER BY ts DESC LIMIT 2"):
                    recent_posts.append((int(r.get("ts") or 0), a, str(r.get("id") or ""), str(r.get("kind") or "-"), str(r.get("text") or "")))
            recent_posts.sort(reverse=True)
            lines_l = [f"💰 Лид трекер (белгіленген лид: {tot_leads})\nҚай посттан WhatsApp-қа клиент келді? Төмендегі батырманы басыңыз:"]
            btns_l = []
            for _, a, pid, k, txt in recent_posts[:6]:
                sn = txt.replace("\n", " ")[:70]
                lines_l.append(f"• @{a.split('.')[0]} ({k}): «{sn}...»")
                btns_l.append([{"text": f"💰 @{a.split('.')[0]}: {sn[:24]}", "callback_data": f"pfb:lead:{a}:{pid}", "style": "success"}])
            _tg_api(tok, "sendMessage", {
                "chat_id": chat_id,
                "text": "\n".join(lines_l)[:3800],
                "reply_markup": _tg_app_markup(btns_l) if btns_l else {"inline_keyboard": []},
            })
    elif cmd in ("/office", "/3d"):
        st = office_3d.collect_office_state(DATA, accounts())
        ags = st.get("agents") or []
        lines = [f"🏢 3D AI Studio Office · {len(ags)} агент live ({st.get('admin_mode', 'AUTO')} APPROVE)"]
        for ag in ags:
            lines.append(f"• {ag.get('name')}: {ag.get('metric')} ({ag.get('cost')})")
        url = _tg_public_url()
        rows = [[{"text": "🏢 3D Офис ашу (8 агент)", "web_app": {"url": url + "/office"}, "style": "primary"}]] if url.startswith("https://") else []
        payload = {"chat_id": chat_id, "text": "\n".join(lines)[:3800], "disable_web_page_preview": True}
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        _tg_api(tok, "sendMessage", payload)
    elif cmd:
        payload = {"chat_id": chat_id, "text": "Командалар: /office, /lead, /mode, /kb, /add_source, /post, /status, /pending, /trends, /evolve, /case — немесе .txt/.md, фото, Threads сілтеме жіберіңіз"}
        mk = _tg_status_markup("all")
        if mk:
            payload["reply_markup"] = mk
        _tg_api(tok, "sendMessage", payload)

def _tg_setup_bot(tok):
    _tg_api(tok, "setMyCommands", {"commands": [
        {"command": "office", "description": "3D AI Studio Office (8 агент live)"},
        {"command": "lead", "description": "Лид әкелген постты белгілеу (RLHF)"},
        {"command": "mode", "description": "Пост режимі: /mode approval | /mode auto"},
        {"command": "kb", "description": "Білім қоры (Notebook) статистикасы"},
        {"command": "add_source", "description": "Білім қорына нақты дереккөз қосу"},
        {"command": "status", "description": "Интерактивті аккаунт панелі"},
        {"command": "pending", "description": "Бекіту күтіп тұрған комменттер"},
        {"command": "trends", "description": "Соңғы білім/ЖИ трендтері"},
        {"command": "evolve", "description": "Апталық өсу анализін қосу"},
        {"command": "case", "description": "Клиент кейсін (отзыв/нәтиже) постқа кезекке қою"},
        {"command": "post", "description": "Агент өзі пост жазсын: /post studentswork мем"},
        {"command": "start", "description": "Негізгі мәзір және админка"},
    ]})
    url = _tg_public_url()
    if url.startswith("https://"):
        _tg_api(tok, "setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Админка", "web_app": {"url": url}}})

def _tg_bot_loop():
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    admins = _tg_admin_ids()
    if not tok or not admins:
        print("tg_poll disabled: missing TG_BOT_TOKEN or TG_CHAT_ID/TG_ADMIN_IDS", flush=True)
        return
    chat_id = admins[0]
    me = (_tg_api(tok, "getMe") or {}).get("result") or {}
    print(f"tg_poll started bot=@{me.get('username', '?')} admins={admins}", flush=True)
    _tg_api(tok, "deleteWebhook", {"drop_pending_updates": False})
    _tg_setup_bot(tok)
    for extra_id in [x.strip() for x in re.split(r"[\s,;]+", os.environ.get("TG_ADMIN_IDS", "")) if x.strip()]:
        flag = os.path.join(DATA, f"tg_welcomed_{extra_id}.flag")
        if not os.path.exists(flag):
            wres = _tg_api(tok, "sendMessage", {
                "chat_id": extra_id,
                "text": "✅ Сізге админ доступы қосылды! Төмендегі батырмадан Админка немесе 3D Офисті ашыңыз 👇",
                "reply_markup": _tg_app_markup() or {"inline_keyboard": []},
            })
            print(f"tg_welcome to={extra_id} ok={bool(wres.get('ok'))}", flush=True)
            if wres.get("ok"):
                try:
                    open(flag, "w").write(str(int(time.time())))
                except Exception:
                    pass
    offset = 0
    first_poll = True
    while True:
        try:
            res = _tg_api(tok, "getUpdates", {"offset": offset, "timeout": 20, "allowed_updates": ["message", "callback_query"]}, timeout=25)
            upds = res.get("result") or []
            if first_poll and len(upds) > 1:
                offset = upds[-1]["update_id"] + 1
                upds = [upds[-1]]
            first_poll = False
            for u in upds:
                offset = max(offset, int(u.get("update_id", 0)) + 1)
                m_in = u.get("message") or (u.get("callback_query") or {}).get("message") or {}
                cid_in = (m_in.get("chat") or {}).get("id")
                txt_log = ((u.get("message") or {}).get("text") or (u.get("callback_query") or {}).get("data") or "")[:40]
                print(f"tg_upd id={u.get('update_id')} chat={cid_in} txt={txt_log!r}", flush=True)
                tg_handle_update(u, tok, chat_id)
        except Exception as e:
            print(f"tg_loop_err: {type(e).__name__}: {e}", flush=True)
            time.sleep(5)
        time.sleep(1)

def start():
    if not PASSWORD:
        print("admin disabled: ADMIN_PASSWORD not set", flush=True); return
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if os.environ.get("ADMIN_NO_TG_POLL", "0") != "1" and os.environ.get("TG_BOT_TOKEN", "").strip() and _tg_admin_ids():
        threading.Thread(target=_tg_bot_loop, daemon=True).start()
    print("admin panel on port", port, flush=True)

PAGE = r"""<!doctype html><html lang="kk" data-theme="light" data-brand="all"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Threads Studio</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
/* ---------- Native Telegram / iOS palette ---------- */
:root{
  --bg:#f2f2f7;--card:#ffffff;--fill:#efeff4;--fill2:#e4e4ea;
  --ink:#0b0b0f;--ink2:#3c3c43;--mu:#8a8a8e;--sep:rgba(60,60,67,.13);
  --bar:rgba(249,249,251,.82);--bar-solid:#f9f9fb;
  --acc:#2481cc;--acc-ink:#ffffff;--acc-soft:rgba(36,129,204,.12);
  --ok:#34c759;--ok-soft:rgba(52,199,89,.14);
  --warn:#ff9500;--warn-soft:rgba(255,149,0,.15);
  --bad:#ff3b30;--bad-soft:rgba(255,59,48,.12);
  --info:#007aff;--info-soft:rgba(0,122,255,.12);
  --shadow:0 1px 2px rgba(0,0,0,.04);
  --r:16px;--r-sm:11px;
  --font:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --safe-top:calc(var(--tg-safe-area-inset-top,0px) + var(--tg-content-safe-area-inset-top,0px))
}
html[data-theme="dark"]{
  --bg:#000000;--card:#1c1c1e;--fill:#2c2c2e;--fill2:#3a3a3c;
  --ink:#ffffff;--ink2:#d1d1d6;--mu:#8d8d93;--sep:rgba(84,84,88,.45);
  --bar:rgba(22,22,24,.82);--bar-solid:#161618;
  --acc:#3e9bf0;--acc-ink:#ffffff;--acc-soft:rgba(62,155,240,.16);
  --ok:#30d158;--ok-soft:rgba(48,209,88,.16);
  --warn:#ff9f0a;--warn-soft:rgba(255,159,10,.16);
  --bad:#ff453a;--bad-soft:rgba(255,69,58,.16);
  --info:#0a84ff;--info-soft:rgba(10,132,255,.16);
  --shadow:none
}
/* Per-account accent: the brand color tints buttons, tabs and highlights only */
html[data-brand="studentswork.kz"]{--acc:#4d7c0f;--acc-ink:#ffffff;--acc-soft:rgba(77,124,15,.12)}
html[data-brand="studentswork.kz"][data-theme="dark"]{--acc:#c6f432;--acc-ink:#111111;--acc-soft:rgba(198,244,50,.14)}
html[data-brand="esse.slaid.kz"]{--acc:#2f6bff;--acc-ink:#ffffff;--acc-soft:rgba(47,107,255,.12)}
html[data-brand="esse.slaid.kz"][data-theme="dark"]{--acc:#6b97ff;--acc-ink:#ffffff;--acc-soft:rgba(107,151,255,.17)}
html[data-brand="pedagog_mektebi"]{--acc:#b4532a;--acc-ink:#ffffff;--acc-soft:rgba(180,83,42,.12)}
html[data-brand="pedagog_mektebi"][data-theme="dark"]{--acc:#ec8a6f;--acc-ink:#1a0f0b;--acc-soft:rgba(236,138,111,.16)}

*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;min-height:100%}
body{background:var(--bg);color:var(--ink);font:15px/1.42 var(--font);-webkit-font-smoothing:antialiased;overflow-x:hidden;-webkit-text-size-adjust:100%}
button{font:inherit;color:inherit}
a{color:var(--acc);text-decoration:none}
.ic{flex:none;display:block}
.num,b[data-n]{font-variant-numeric:tabular-nums}

.shell{max-width:720px;margin:0 auto;padding:calc(var(--safe-top) + 10px) 16px calc(88px + env(safe-area-inset-bottom))}

/* ---------- Header ---------- */
.top{margin-bottom:14px}
.top-row{display:flex;align-items:flex-end;gap:10px;min-height:52px}
.ttl{flex:1;min-width:0}
.ttl small{display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--mu);font-weight:500}
.ttl small i{width:7px;height:7px;border-radius:50%;background:var(--ok)}
.ttl h1{margin:2px 0 0;font-size:30px;line-height:1.1;font-weight:800;letter-spacing:-.6px}
.icon-btn{all:unset;box-sizing:border-box;cursor:pointer;width:36px;height:36px;border-radius:50%;display:grid;place-items:center;background:var(--card);color:var(--ink2);box-shadow:var(--shadow);flex:none}
.icon-btn:active{opacity:.6}

.accts{display:flex;gap:14px;overflow-x:auto;scrollbar-width:none;padding:14px 2px 4px;margin:0 -2px}
.accts::-webkit-scrollbar{display:none}
.acc-b{all:unset;box-sizing:border-box;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:5px;width:62px;flex:none}
.acc-b .ring{padding:2.5px;border-radius:50%;background:transparent;transition:background .2s}
.acc-b .ring>span{display:grid;place-items:center;width:50px;height:50px;border-radius:50%;border:2.5px solid var(--bg);font-weight:800;font-size:15px;letter-spacing:-.3px}
.acc-b em{font-style:normal;font-size:11.5px;color:var(--mu);max-width:64px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}
.acc-b.on .ring{background:var(--acc)}
.acc-b.on em{color:var(--ink);font-weight:700}
.acc-b:active .ring{transform:scale(.94)}
.bav{display:grid;place-items:center;border-radius:50%;font-weight:800;flex:none}

.searchbar{position:relative;margin-top:12px}
.searchbar .ic{position:absolute;left:10px;top:50%;transform:translateY(-50%);color:var(--mu);pointer-events:none}
.searchbar input{width:100%;padding:9px 12px 9px 34px;border-radius:12px;border:0;background:var(--fill2);font-size:15px}
html[data-theme="dark"] .searchbar input{background:var(--fill)}

/* ---------- Building blocks ---------- */
.sec{margin:22px 4px 7px;font-size:13px;font-weight:600;color:var(--mu);text-transform:uppercase;letter-spacing:.3px;display:flex;align-items:center;gap:8px}
.sec .sp{flex:1}.sec a,.sec button{all:unset;box-sizing:border-box;cursor:pointer;text-transform:none;letter-spacing:0;color:var(--acc);font-size:14px;font-weight:500}
.sp{flex:1}
.card{background:var(--card);border-radius:var(--r);padding:14px 16px;margin-bottom:10px;box-shadow:var(--shadow)}
.card h3{margin:0 0 10px;font-size:16px;font-weight:700;letter-spacing:-.2px}
.list{background:var(--card);border-radius:var(--r);overflow:hidden;margin-bottom:10px;box-shadow:var(--shadow)}
.li{display:flex;align-items:center;gap:12px;padding:11px 16px;position:relative;width:100%;text-align:left;background:none;border:0;cursor:default}
button.li,a.li{cursor:pointer;color:var(--ink)}
button.li:active,a.li:active{background:var(--fill)}
.li+.li::before{content:"";position:absolute;top:0;right:0;left:16px;height:1px;background:var(--sep)}
.li.inset+.li.inset::before{left:64px}
.li .lt{flex:1;min-width:0}
.li .lt b{display:block;font-weight:600;font-size:15px}
.li .lt span{display:block;font-size:13px;color:var(--mu)}
.li .rt{color:var(--mu);font-size:14px;display:flex;align-items:center;gap:6px;flex:none}
.chev{color:var(--mu);opacity:.6}
.tile{width:30px;height:30px;border-radius:8px;display:grid!important;place-items:center;flex:none;color:#fff!important}
.when{color:var(--mu);font-size:12.5px}
.mu{color:var(--mu)}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.stack{display:flex;flex-direction:column;gap:8px}

/* Segmented control (UISegmentedControl) */
.seg{display:flex;padding:2px;border-radius:10px;background:var(--fill2);margin-bottom:12px}
html[data-theme="dark"] .seg{background:var(--fill)}
.seg button{all:unset;box-sizing:border-box;cursor:pointer;flex:1;text-align:center;padding:7px 6px;border-radius:8px;font-size:13.5px;font-weight:600;color:var(--ink2);white-space:nowrap;display:flex;align-items:center;justify-content:center;gap:5px;transition:background .18s}
.seg button.on{background:var(--card);color:var(--ink);box-shadow:0 1px 3px rgba(0,0,0,.12),0 0 0 .5px rgba(0,0,0,.04)}
html[data-theme="dark"] .seg button.on{background:#636366}
.badge{min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--bad);color:#fff;font-size:11px;font-weight:700;display:inline-grid;place-items:center;line-height:1}
.seg.sm button{font-size:12.5px;padding:5px 4px}

/* Filter chips */
.chips{display:flex;gap:7px;overflow-x:auto;scrollbar-width:none;padding:0 0 12px;margin:0 -16px;padding-left:16px;padding-right:16px}
.chips::-webkit-scrollbar{display:none}
.chip{all:unset;box-sizing:border-box;cursor:pointer;padding:6px 12px;border-radius:999px;background:var(--card);color:var(--ink2);font-size:13.5px;font-weight:500;white-space:nowrap;box-shadow:var(--shadow);display:inline-flex;gap:5px;align-items:center}
.chip i{font-style:normal;color:var(--mu);font-size:12.5px}
.chip.on{background:var(--acc);color:var(--acc-ink)}
.chip.on i{color:inherit;opacity:.75}
.wrap{flex-wrap:wrap;overflow:visible;margin:0;padding:0}

.pill,.tag{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:6px;font-size:12px;font-weight:600;background:var(--fill);color:var(--ink2);white-space:nowrap}
.pill.new{background:var(--info-soft);color:var(--info)}
.pill.contacted{background:var(--warn-soft);color:var(--warn)}
.pill.won{background:var(--ok-soft);color:var(--ok)}
.pill.lost,.pill.k-anti{background:var(--bad-soft);color:var(--bad)}
.pill.k-case,.pill.k-example_post,.pill.k-example_reply{background:var(--ok-soft);color:var(--ok)}
.pill.k-trend,.pill.k-insight,.pill.acc{background:var(--acc-soft);color:var(--acc)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:none}

/* Inputs & buttons */
select,input,textarea{font:inherit;font-size:15px;color:var(--ink);background:var(--fill);border:1px solid transparent;border-radius:var(--r-sm);padding:10px 12px;outline:none;width:100%;transition:border-color .15s,background .15s}
textarea{min-height:84px;resize:vertical;line-height:1.45}
input:focus,textarea:focus,select:focus{border-color:var(--acc);background:var(--card)}
input::placeholder,textarea::placeholder{color:var(--mu)}
.btn{all:unset;box-sizing:border-box;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:10px 16px;border-radius:12px;font-size:15px;font-weight:600;white-space:nowrap;text-align:center;transition:opacity .15s,transform .15s}
.btn:active{opacity:.7;transform:scale(.98)}
.btn.ink{background:var(--acc);color:var(--acc-ink)}
.btn.ghost{background:var(--fill);color:var(--acc)}
.btn.ok{background:var(--ok);color:#fff}
.btn.no{background:var(--bad-soft);color:var(--bad)}
.btn.sm{padding:7px 12px;font-size:13.5px;border-radius:10px}
.btn.wide{display:flex;width:100%}
.btn.on-ok{background:var(--ok-soft);color:var(--ok)}
.btn.on-no{background:var(--bad-soft);color:var(--bad)}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px}

/* ---------- Overview ---------- */
.hero{background:var(--card);border-radius:20px;padding:16px;margin-bottom:10px;box-shadow:var(--shadow);position:relative;overflow:hidden}
.hero::before{content:"";position:absolute;inset:0 0 auto 0;height:72px;background:linear-gradient(180deg,var(--acc-soft),transparent);pointer-events:none}
.hero-top{display:flex;align-items:center;gap:12px;position:relative}
.hero-meta{flex:1;min-width:0}
.hero-name{font-size:19px;font-weight:800;letter-spacing:-.3px;line-height:1.2}
.hero-sub{font-size:13px;color:var(--mu);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hero-stats{display:grid;grid-template-columns:repeat(4,1fr);margin-top:16px;position:relative}
.hero-stats>div{text-align:center;padding:0 4px}
.hero-stats>div+div{border-left:1px solid var(--sep)}
.hero-stats b{display:block;font-size:19px;font-weight:700;letter-spacing:-.4px;line-height:1.15}
.hero-stats span{font-size:12px;color:var(--mu)}
.hero-foot{margin-top:12px;font-size:12px;color:var(--mu);text-align:center}

.kpis{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}
.kpi{all:unset;box-sizing:border-box;cursor:default;background:var(--card);border-radius:var(--r);padding:12px 14px;box-shadow:var(--shadow);display:grid;grid-template-columns:auto 1fr;grid-template-rows:auto auto;column-gap:10px;align-items:center}
button.kpi{cursor:pointer}button.kpi:active{opacity:.7}
.kpi .tile{grid-row:1/3;width:36px;height:36px;border-radius:10px}
.kpi b{font-size:22px;font-weight:700;letter-spacing:-.5px;line-height:1.1}
.kpi>span:not(.tile){font-size:12.5px;color:var(--mu);line-height:1.25}

.alert{display:flex;align-items:center;gap:12px;padding:12px 14px;border-radius:var(--r);margin-bottom:10px;cursor:pointer;border:0;width:100%;text-align:left}
.alert.warn{background:var(--warn-soft);color:var(--ink)}
.alert.bad{background:var(--bad-soft);color:var(--ink)}
.alert .tile{background:var(--warn)}.alert.bad .tile{background:var(--bad)}
.alert b{display:block;font-size:14.5px}.alert .sp>span{display:block;font-size:12.5px;color:var(--ink2)}

.sbar{display:flex;height:10px;border-radius:6px;overflow:hidden;background:var(--fill);gap:2px}
.sbar i{display:block;height:100%;width:0;transition:width .7s cubic-bezier(.22,1,.36,1)}
.legend{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px;margin-top:14px}
.legend div{display:flex;align-items:center;gap:8px;font-size:14px}
.legend b{margin-left:auto;font-weight:700}
.track{height:6px;border-radius:999px;background:var(--fill);overflow:hidden;margin-top:6px}
.track i{display:block;height:100%;width:0;border-radius:999px;transition:width .7s cubic-bezier(.22,1,.36,1)}
.bign{font-size:28px;font-weight:800;letter-spacing:-.6px;line-height:1}
.bars{display:flex;align-items:flex-end;gap:4px;height:64px;margin-top:14px}
.bars div{flex:1;min-height:3px;border-radius:4px 4px 2px 2px;background:var(--acc);transition:height .7s cubic-bezier(.22,1,.36,1)}
.bars div.z{background:var(--fill2)}
.bars-x{display:flex;justify-content:space-between;font-size:11px;color:var(--mu);margin-top:5px}
.rank{width:24px;height:24px;border-radius:7px;background:var(--fill);display:grid;place-items:center;font-size:12.5px;font-weight:700;color:var(--ink2);flex:none;align-self:flex-start;margin-top:1px}
.clamp2{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.clamp3{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.stat{display:flex;gap:14px;flex-wrap:wrap;color:var(--mu);font-size:13px;margin-top:6px}
.stat span{display:inline-flex;align-items:center;gap:4px}
.stat b{color:var(--ink2);font-weight:600}

/* ---------- Leads, chats ---------- */
.av{width:40px;height:40px;border-radius:50%;display:grid;place-items:center;color:#fff;font-weight:700;font-size:16px;flex:none}
.av.sm{width:32px;height:32px;font-size:13.5px}
.lrow{align-items:flex-start!important}
.lrow .lt{display:flex;flex-direction:column;gap:3px}
.lhead{display:flex;align-items:center;gap:6px}
.lhead b{font-size:15px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lhead .when{margin-left:auto;flex:none}
.ltext{font-size:14px;color:var(--ink2);line-height:1.38}
.lmeta{display:flex;gap:5px;flex-wrap:wrap;margin-top:3px}
.fire{color:var(--bad);display:inline-flex}
.bub{padding:9px 12px;border-radius:18px;font-size:14.5px;line-height:1.42;white-space:pre-wrap;word-break:break-word;max-width:88%;width:fit-content}
.bub.them{background:var(--fill);border-bottom-left-radius:6px}
.bub.us{background:var(--acc-soft);margin-left:auto;border-bottom-right-radius:6px}
.bub.hot{background:var(--warn-soft);border-bottom-left-radius:6px}
.bub small{display:block;font-size:11.5px;font-weight:600;color:var(--mu);margin-bottom:2px}
.bub.us small{color:var(--acc)}
.bub.hot small{color:var(--warn)}
.bub textarea{background:transparent;border:0;padding:0;min-height:72px;font-size:14.5px;border-radius:0}
.bub textarea:focus{background:transparent;border:0}
.bub.edit{max-width:100%;width:100%;border:1.5px solid var(--acc)}
.chat{display:flex;flex-direction:column;gap:6px;margin-top:10px}
.chead{display:flex;align-items:center;gap:10px}
.chead .lt{flex:1;min-width:0}
.chead .lt b{display:block;font-size:15px;font-weight:600}
.chead .lt span{display:block;font-size:12.5px;color:var(--mu)}
.rate{display:flex;gap:8px;margin-top:10px;align-items:center}
.rate .when{flex:1;text-align:right}

.outreach{display:flex;align-items:center;gap:12px}
.outreach .lt{flex:1;min-width:0}
.outreach .lt b{display:block;font-size:15px}
.outreach .lt span{display:block;font-size:12.5px;color:var(--mu)}
.form{display:flex;flex-direction:column;gap:8px;margin-top:12px}

/* ---------- Posts ---------- */
.post .phead{display:flex;align-items:center;gap:8px}
.post .phead b{font-size:14.5px;font-weight:600}
.ptext{margin-top:8px;font-size:15px;line-height:1.45;white-space:pre-wrap;word-break:break-word;display:-webkit-box;-webkit-line-clamp:7;-webkit-box-orient:vertical;overflow:hidden;cursor:pointer}
.ptext.open{display:block}
.pimg{display:block;width:100%;max-height:300px;object-fit:cover;border-radius:12px;margin-top:10px;cursor:zoom-in;background:var(--fill)}
.pfoot{display:flex;align-items:center;gap:6px;margin-top:10px}
.pfoot .stat{margin:0;flex:1}
.rbtn{all:unset;box-sizing:border-box;cursor:pointer;width:34px;height:34px;border-radius:50%;display:grid;place-items:center;color:var(--mu);background:var(--fill)}
.rbtn.up{background:var(--ok-soft);color:var(--ok)}.rbtn.down{background:var(--bad-soft);color:var(--bad)}
.rbtn:active{transform:scale(.92)}

/* ---------- Plan calendar ---------- */
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center}
.wd{font-size:11.5px;font-weight:600;color:var(--mu);padding:2px 0 6px}
.dcell{all:unset;box-sizing:border-box;cursor:pointer;aspect-ratio:1/1;border-radius:12px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;font-size:16px;font-weight:600;position:relative}
.dcell:active{background:var(--fill)}
.dcell .dd{width:5px;height:5px;border-radius:50%;background:var(--fill2)}
.dcell.part .dd{background:var(--acc)}
.dcell.done .dd{background:var(--ok)}
.dcell.past{color:var(--mu)}
.dcell.today{color:var(--acc)}
.dcell.sel{background:var(--acc);color:var(--acc-ink)}
.dcell.sel .dd{background:var(--acc-ink)}
.datebox{width:44px;flex:none;text-align:center;line-height:1.05}
.datebox b{display:block;font-size:19px;font-weight:700}
.datebox span{font-size:11.5px;color:var(--mu);text-transform:uppercase}
.idea{display:flex;gap:6px;align-items:center;margin-bottom:8px}
.idea select{width:38%;flex:none}.idea input{flex:1}
.x{all:unset;box-sizing:border-box;cursor:pointer;width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:var(--bad-soft);color:var(--bad);font-weight:700;flex:none}

/* ---------- Study, KB, system ---------- */
.slots{display:flex;gap:6px;flex-wrap:wrap}
.slot{padding:5px 10px;border-radius:8px;font-size:12.5px;font-weight:600;background:var(--fill);color:var(--mu)}
.slot.done{background:var(--ok-soft);color:var(--ok)}
.slot.now{background:var(--acc-soft);color:var(--acc)}
.ins{display:flex;align-items:flex-start;gap:8px;padding:8px 0;border-top:1px solid var(--sep);font-size:14px}
.chipx{display:inline-flex;align-items:center;gap:6px;padding:4px 4px 4px 11px;border-radius:999px;background:var(--fill);font-size:14px}
.kb.off{opacity:.5}
.kbt{margin-top:8px;white-space:pre-wrap;font-size:14.5px;word-break:break-word}
.note-warn{padding:10px 12px;border-radius:12px;font-size:13.5px;margin-top:10px}
.note-warn.error{background:var(--bad-soft);color:var(--bad)}
.note-warn.warn{background:var(--warn-soft);color:var(--warn)}
.sw{font-size:12.5px;font-weight:600;padding:3px 9px;border-radius:999px}
.sw.on{background:var(--ok-soft);color:var(--ok)}.sw.off{background:var(--fill);color:var(--mu)}
.ev{display:flex;gap:10px;padding:10px 16px;font-size:13px;line-height:1.4;position:relative}
.ev+.ev::before{content:"";position:absolute;top:0;right:0;left:34px;height:1px;background:var(--sep)}
.ev .dot{margin-top:5px;background:var(--mu)}
.ev.error .dot{background:var(--bad)}.ev.warn .dot{background:var(--warn)}.ev.info .dot{background:var(--ok)}
.ev .em{flex:1;min-width:0;word-break:break-word}
.ev .em small{display:block;color:var(--mu);font-size:12px}

/* ---------- Tab bar ---------- */
.tabbar{position:fixed;left:0;right:0;bottom:0;z-index:40;display:flex;justify-content:center;
  background:var(--bar);backdrop-filter:blur(20px) saturate(180%);-webkit-backdrop-filter:blur(20px) saturate(180%);
  border-top:.5px solid var(--sep);padding:6px 8px calc(6px + env(safe-area-inset-bottom))}
.tabbar>div{display:grid;grid-template-columns:repeat(5,1fr);width:100%;max-width:560px}
.office-frame{width:100%;height:calc(100vh - 220px);min-height:460px;border:0;border-radius:var(--r);background:#eef2f7;box-shadow:var(--shadow)}
.tabbar button{all:unset;box-sizing:border-box;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:3px;padding:3px 0;font-size:10.5px;font-weight:600;color:var(--mu);position:relative}
.tabbar button.on{color:var(--acc)}
.tabbar button:active{opacity:.6}
.tabbar .badge{position:absolute;top:-2px;left:calc(50% + 6px);border:2px solid var(--bar-solid);height:20px;min-width:20px}

/* ---------- Toast, image zoom, bottom sheet ---------- */
.empty{text-align:center;padding:40px 24px;background:var(--card);border-radius:var(--r);color:var(--mu);font-size:14px}
.empty .tile{margin:0 auto 10px;width:48px;height:48px;border-radius:14px;background:var(--fill);color:var(--mu)!important}
.empty b{display:block;color:var(--ink);font-size:16px;margin-bottom:3px}
.toast{position:fixed;left:50%;top:calc(var(--safe-top) + 12px);transform:translate(-50%,-16px);opacity:0;pointer-events:none;z-index:90;
  padding:10px 16px;border-radius:14px;font-size:14px;font-weight:600;background:rgba(30,30,32,.92);color:#fff;max-width:90vw;box-shadow:0 8px 24px rgba(0,0,0,.2);transition:all .25s cubic-bezier(.22,1,.36,1)}
.toast.on{opacity:1;transform:translate(-50%,0)}
.modal{position:fixed;inset:0;z-index:95;background:rgba(0,0,0,.86);display:none;place-items:center;padding:20px}
.modal.on{display:grid}
.modal img{max-width:100%;max-height:88vh;border-radius:14px}
.sheet-bg{position:fixed;inset:0;z-index:80;background:rgba(0,0,0,.4);display:none;align-items:flex-end;justify-content:center}
.sheet-bg.on{display:flex}
.drawer{width:100%;max-width:620px;max-height:88vh;overflow-y:auto;background:var(--bg);border-radius:14px 14px 0 0;padding:8px 16px calc(18px + env(safe-area-inset-bottom));animation:up .28s cubic-bezier(.22,1,.36,1)}
.drawer .card{background:var(--card)}
.handle{width:36px;height:5px;border-radius:3px;background:var(--fill2);margin:0 auto 12px}
.drawer h3{margin:0 0 4px;font-size:18px;font-weight:700}
@keyframes up{from{transform:translateY(40px);opacity:.4}to{transform:none;opacity:1}}
.in{animation:rise .3s cubic-bezier(.22,1,.36,1) both}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@media(prefers-reduced-motion:reduce){.in,.drawer{animation:none}}
/* ---------- iOS brand universes: real avatars, own backdrop and font per account ---------- */
@font-face{font-family:"Onest";src:url(/fonts/Onest.ttf) format("truetype");font-weight:100 900;font-display:swap}
@font-face{font-family:"Golos Text";src:url(/fonts/GolosText.ttf) format("truetype");font-weight:400 900;font-display:swap}
@font-face{font-family:"Lora";src:url(/fonts/Lora.ttf) format("truetype");font-weight:400 700;font-display:swap}
@font-face{font-family:"Playfair Display";src:url(/fonts/PlayfairDisplay.ttf) format("truetype");font-weight:400 900;font-display:swap}
:root{--font-head:-apple-system,BlinkMacSystemFont,"SF Pro Display",var(--font);--head-w:800;--head-ls:-.6px;
  --b1:#5ac8fa;--b2:#af52de;--b3:#ff9f0a;--card:rgba(255,255,255,.80);--glass:blur(22px) saturate(170%)}
html[data-theme="dark"]{--card:rgba(28,28,30,.72)}
html[data-brand="studentswork.kz"]{--font-head:"Onest",-apple-system,sans-serif;--b1:#c6f432;--b2:#43a047;--b3:#1e88e5}
html[data-brand="esse.slaid.kz"]{--font-head:"Golos Text",-apple-system,sans-serif;--b1:#1fb8a8;--b2:#2f6bff;--b3:#ffb36b}
html[data-brand="pedagog_mektebi"]{--font-head:"Lora",Georgia,serif;--head-w:700;--head-ls:-.3px;--b1:#f28c28;--b2:#e0542e;--b3:#ffd29a}
html[data-brand="doushenggenshin"]{--font-head:"Playfair Display",Georgia,serif;--head-w:700;--head-ls:-.2px;--b1:#7fa7d9;--b2:#e9d8b4;--b3:#9b6b43;--acc:#3b6ea5;--acc-ink:#fff;--acc-soft:rgba(59,110,165,.13)}
html[data-brand="doushenggenshin"][data-theme="dark"]{--acc:#8fb6e8;--acc-ink:#0b1626;--acc-soft:rgba(143,182,232,.17)}
html{background:var(--bg)}
body{background:transparent}
.ttl h1,.hero-name,.card h3,.drawer h3,.mini-bar b{font-family:var(--font-head);font-weight:var(--head-w);letter-spacing:var(--head-ls)}
.bgfx{position:fixed;inset:0;z-index:-1;overflow:hidden;pointer-events:none;background:var(--bg)}
.bgfx i{position:absolute;width:75vmax;height:75vmax;border-radius:50%;filter:blur(80px);opacity:.34;will-change:transform;transition:background-color 1s ease;animation:drift 24s ease-in-out infinite alternate}
.bgfx i:nth-child(1){background-color:var(--b1);top:-38vmax;left:-26vmax}
.bgfx i:nth-child(2){background-color:var(--b2);top:-22vmax;right:-44vmax;animation-duration:31s;animation-delay:-7s}
.bgfx i:nth-child(3){background-color:var(--b3);top:40vh;left:-50vmax;opacity:.16;animation-duration:38s;animation-delay:-13s}
.bgfx b{position:absolute;top:-8%;left:-10%;right:-10%;height:62vh;background:center/cover no-repeat;filter:blur(46px) saturate(1.7);opacity:0;transition:opacity .8s ease}
.bgfx b.on{opacity:.30}
.bgfx::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,transparent 0,transparent 22vh,var(--bg) 78vh)}
html[data-theme="dark"] .bgfx i{opacity:.24}html[data-theme="dark"] .bgfx b.on{opacity:.22}
@keyframes drift{to{transform:translate(9vmax,7vmax) scale(1.14)}}
.card,.list,.hero,.kpi,.empty,.seg button.on,.chip:not(.on),.icon-btn{-webkit-backdrop-filter:var(--glass);backdrop-filter:var(--glass)}
.alert{-webkit-backdrop-filter:var(--glass);backdrop-filter:var(--glass)}
/* real profile photos, letter stays underneath as fallback */
.bav,.acc-b .ring>span,.av{position:relative;overflow:hidden}
.ph{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:50%;background:#fff;opacity:0;transition:opacity .35s ease}
.ph.ok{opacity:1}
.mosaic{position:absolute;inset:0;display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;border-radius:50%;overflow:hidden;gap:1px;background:var(--bg)}
.mosaic img{width:100%;height:100%;object-fit:cover;background:#fff;opacity:0;transition:opacity .35s}
.mosaic img.ok{opacity:1}
.hero .bav{box-shadow:0 0 0 3px var(--card),0 6px 18px rgba(0,0,0,.14)}
/* motion: springy presses, avatar ring, tab icon pop, iOS large-title collapse */
.acc-b .ring{transition:background .25s,transform .45s cubic-bezier(.34,1.56,.64,1)}
.acc-b.on .ring{transform:scale(1.07);background:conic-gradient(from 210deg,var(--b1),var(--acc),var(--b2),var(--b1))}
.acc-b:active .ring{transform:scale(.92)}
.card,.kpi,.alert,.hero,.chip,.btn,.li{transition:transform .28s cubic-bezier(.34,1.56,.64,1),opacity .15s,background .2s}
button.kpi:active,.alert:active,.chip:active{transform:scale(.96);opacity:1}
button.li:active{transform:scale(.985)}
.tabbar button.on .ic{animation:pop .42s cubic-bezier(.34,1.56,.64,1)}
@keyframes pop{0%{transform:scale(.7)}60%{transform:scale(1.15)}100%{transform:scale(1)}}
#m.swap{animation:swap .34s cubic-bezier(.22,1,.36,1) both}
@keyframes swap{from{opacity:0;transform:translateX(14px)}to{opacity:1;transform:none}}
.mini-bar{position:fixed;left:0;right:0;top:0;z-index:45;padding:calc(var(--safe-top) + 10px) 16px 10px;text-align:center;background:var(--bar);
  -webkit-backdrop-filter:blur(20px) saturate(180%);backdrop-filter:blur(20px) saturate(180%);border-bottom:.5px solid var(--sep);
  transform:translateY(-100%);opacity:0;transition:transform .28s cubic-bezier(.22,1,.36,1),opacity .2s;pointer-events:none}
.mini-bar.on{transform:none;opacity:1}
.mini-bar b{font-size:16px;font-weight:700}
.ver{display:block;text-align:center;font-size:11.5px;color:var(--mu);margin:18px 0 4px}
@media(prefers-reduced-motion:reduce){.bgfx i,#m.swap,.tabbar button.on .ic{animation:none}.acc-b .ring,.card,.kpi,.alert,.hero,.chip,.btn,.li{transition:none}}

@media(min-width:700px){.shell{padding-left:24px;padding-right:24px}.chips{margin:0;padding-left:0;padding-right:0}}
</style></head><body>
<div class="bgfx" aria-hidden="true"><i></i><i></i><i></i><b id="bgAv"></b></div>
<div class="mini-bar" id="miniBar"><b id="miniTitle"></b></div>
<div class="shell">
  <header class="top">
    <div class="top-row">
      <div class="ttl"><small><i></i><span id="upd">жүктелуде…</span></small><h1 id="pageTitle">Шолу</h1></div>
      <button class="icon-btn" id="themeBtn" onclick="toggleTheme()" title="Күн/Түн режимі"></button>
    </div>
    <div class="accts" id="accts"></div>
    <div class="searchbar" id="sbar"><svg class="ic" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="s" type="search" placeholder="Іздеу"></div>
  </header>
  <main id="m"></main>
</div>
<nav class="tabbar"><div id="nav"></div></nav>
<div class="toast" id="toast"></div>
<div class="modal" id="imgModal" onclick="this.classList.remove('on')"><img id="imgFull" src="" alt=""></div>
<div class="sheet-bg" id="sheetBg" onclick="if(event.target===this)closeDrawer()"><div class="drawer" id="iosDrawer"></div></div>
<script>
const TG=window.Telegram&&window.Telegram.WebApp;
if(TG){try{TG.ready();TG.expand();TG.onEvent&&TG.onEvent("themeChanged",()=>{if(!localStorage.sw_theme&&TG.colorScheme)applyTheme(TG.colorScheme,false)})}catch(e){}}
function getTgInit(){
  if(TG&&TG.initData)return TG.initData;
  const h=String(location.hash||"");
  const m=h.match(/tgWebAppData=([^&]+)/);
  return m?decodeURIComponent(m[1]):"";
}
function hap(kind){try{TG&&TG.HapticFeedback&&(kind==="ok"?TG.HapticFeedback.notificationOccurred("success"):kind==="warn"?TG.HapticFeedback.notificationOccurred("warning"):TG.HapticFeedback.selectionChanged())}catch(e){}}

let BASIC_AUTH=sessionStorage.sw_basic||"";
const cssv=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function syncTgChrome(){
  if(!TG)return;
  try{
    const bg=cssv("--bg");
    TG.setHeaderColor&&TG.setHeaderColor(bg);
    TG.setBackgroundColor&&TG.setBackgroundColor(bg);
    TG.setBottomBarColor&&TG.setBottomBarColor(cssv("--bar-solid"));
  }catch(e){}
}
function applyTheme(t,save){
  document.documentElement.setAttribute("data-theme",t);
  if(save)localStorage.sw_theme=t;
  const b=document.getElementById("themeBtn");if(b)b.innerHTML=ic(t==="dark"?"sun":"moon",19);
  syncTgChrome();
}
function toggleTheme(){hap();applyTheme(document.documentElement.getAttribute("data-theme")==="dark"?"light":"dark",true)}

const I={
  overview:'<rect x="3" y="3" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="2"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2"/>',
  leads:'<path d="M16 20v-1.5a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4V20"/><circle cx="9.5" cy="7.5" r="3.5"/><path d="M21 20v-1.3a3.5 3.5 0 0 0-2.7-3.4M15.5 4.2a3.5 3.5 0 0 1 0 6.6"/>',
  content:'<path d="M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/><path d="M8 9h8M8 13h8M8 17h5"/>',
  office:'<path d="M12 2 3 7v10l9 5 9-5V7l-9-5z"/><path d="M3 7l9 5 9-5M12 12v10"/>',
  system:'<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon:'<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  chev:'<path d="m9 6 6 6-6 6"/>',
  ext:'<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  eye:'<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  heart:'<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 1 0-7.8 7.8l1 1L12 21l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8z"/>',
  chat:'<path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 8.6 8.6 0 0 1-3.8-.9L3 20l1.1-4.6A8.4 8.4 0 1 1 21 11.5z"/>',
  share:'<path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7M16 6l-4-4-4 4M12 2v13"/>',
  up:'<path d="M7 10v11M2 12v7a2 2 0 0 0 2 2h12.4a2 2 0 0 0 2-1.7l1.4-8A2 2 0 0 0 17.8 9H14V5a3 3 0 0 0-3-3L7 10H4a2 2 0 0 0-2 2z"/>',
  down:'<path d="M17 14V3M22 12V5a2 2 0 0 0-2-2H7.6a2 2 0 0 0-2 1.7l-1.4 8A2 2 0 0 0 6.2 15H10v4a3 3 0 0 0 3 3l4-8h3a2 2 0 0 0 2-2z"/>',
  alert:'<path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
  inbox:'<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/>',
  send:'<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>',
  reply:'<path d="M9 14 4 9l5-5"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/>',
  fire:'<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.4-.5-2-1-3-1-2.1-.2-4 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.2.4-2.3 1-3.3.3 1.6 1.4 2.8 2.5 2.8z"/>',
  wa:'<path d="M3 21l1.6-4.7A8.5 8.5 0 1 1 8 19.6z"/><path d="M9 9.5c0 3 2.5 5.5 5.5 5.5l1.2-1.2-2-1-1 .7a4 4 0 0 1-2.2-2.2l.7-1-1-2z"/>',
  post:'<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4z"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  key:'<circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.7 12.3 9.8-9.8M17 6l3 3M14.5 8.5l2.5 2.5"/>',
  link:'<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  dl:'<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',
  check:'<path d="M20 6 9 17l-5-5"/>'
};
const ic=(k,s)=>`<svg class=ic width="${s||18}" height="${s||18}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${I[k]||""}</svg>`;

const BRAND_CFG={
  "all":{title:"Барлық аккаунттар",short:"Барлығы",mark:"@",bg:"conic-gradient(from 200deg,#d9f846,#4f8cff,#e07a5f,#d9f846)",fg:"#111"},
  "studentswork.kz":{title:"Studentswork",short:"studentswork",mark:"SW",bg:"#d9f846",fg:"#111"},
  "esse.slaid.kz":{title:"Esse & Slaid",short:"esse.slaid",mark:"ES",bg:"#4f8cff",fg:"#fff"},
  "pedagog_mektebi":{title:"Pedagog Mektebi",short:"pedagog",mark:"PM",bg:"#e07a5f",fg:"#fff"},
  "doushenggenshin":{title:"Doushenggenshin",short:"doushenggenshin",mark:"DG",bg:"#7fa7d9",fg:"#fff"}
};
const MAIN_TABS=[["overview","Шолу"],["leads","Лидтер"],["content","Мазмұн"],["office","3D Офис"],["system","Баптау"]];
/* Clients never see logs, errors, tokens or API limits. Owner diagnostics: open the app with ?dev=1 (and ?dev=0 to hide again). */
const DEV=(()=>{try{const m=location.search.match(/[?&]dev=([01])/);if(m)localStorage.sw_dev=m[1];return localStorage.sw_dev==="1"}catch(e){return false}})();
const ST={new:"Жаңа",contacted:"Байланыстық",won:"Тапсырыс",lost:"Жоғалды"},SC={new:"var(--info)",contacted:"var(--warn)",won:"var(--ok)",lost:"var(--bad)"};
const PAL=["#3390ec","#34c759","#ff9500","#af52de","#ff3b30","#30b0c7","#e07a5f","#5856d6"];
const MN=["қаң","ақп","нау","сәу","мам","мау","шіл","там","қыр","қаз","қар","жел"],WD=["Дс","Сс","Ср","Бс","Жм","Сн","Жс"],SN={8:"таңғы",11:"сәске",14:"түскі",17:"кешқұрым",21:"кешкі"};
const KN={faq:"Сұрақ-жауап",price:"Баға",fact:"Дерек",example_post:"Үлгі пост",example_reply:"Үлгі жауап",insight:"Инсайт",trend:"Тренд",case:"Кейс / нәтиже",anti:"Осылай жазба"};

let D=null,ac=localStorage.sw_ac||"all",sel=null,kbk="all",leadF="all",postF="all",evF="all",EDIT=false,MR_OPEN=false,MR_ANS="",MR_META=null,MR_REF="",MR_TXT="",MR_USR="";
let rawTab=localStorage.tab||"overview";
const SUB_MAP={approvals:["leads","approvals"],replies:["leads","replies"],leads:["leads","leads"],posts:["content","posts"],plan:["content","plan"],study:["content","study"],kb:["content","kb"],health:["system","health"]};
let tab=(SUB_MAP[rawTab]?SUB_MAP[rawTab][0]:rawTab)||"overview";
if(!["overview","leads","content","office","system"].includes(tab))tab="overview";
let lSub=localStorage.sw_lsub||(SUB_MAP[rawTab]&&SUB_MAP[rawTab][0]==="leads"?SUB_MAP[rawTab][1]:"leads");
let cSub=localStorage.sw_csub||(SUB_MAP[rawTab]&&SUB_MAP[rawTab][0]==="content"?SUB_MAP[rawTab][1]:"posts");

const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dt=t=>{const d=new Date((t+18000)*1000);return d.getUTCDate()+" "+MN[d.getUTCMonth()]+", "+d.toISOString().slice(11,16)};
const ago=t=>{const s=(D?D.now:Date.now()/1000)-t;if(s<90)return"қазір";if(s<3600)return Math.round(s/60)+" мин";if(s<86400)return Math.round(s/3600)+" сағ";if(s<7*86400)return Math.round(s/86400)+" күн";const d=new Date((t+18000)*1000);return d.getUTCDate()+" "+MN[d.getUTCMonth()]};
const col=s=>{let h=0;for(const c of String(s))h=(h*31+c.charCodeAt(0))>>>0;return PAL[h%PAL.length]};
const X=()=>(D.x||{})[ac==="all"?D.main:ac]||{},XA=()=>ac==="all"?D.main:ac;
const today=()=>new Date((D.now+18000)*1000).toISOString().slice(0,10);
const dshort=s=>{const d=new Date(String(s).slice(0,10)+"T00:00:00Z");return isNaN(d)?esc(s):d.getUTCDate()+" "+MN[d.getUTCMonth()]};
const bc=a=>BRAND_CFG[a]||{title:a,short:String(a).split(".")[0],mark:String(a).slice(0,2).toUpperCase(),bg:col(a),fg:"#fff"};
const AVS=a=>"/av/"+encodeURIComponent(a)+".jpg",AVU=u=>"/av/u/"+encodeURIComponent(String(u||"").replace(/^@/,""))+".jpg";
const phi=src=>`<img class=ph src="${src}" alt="" loading="lazy" decoding="async" onload="this.classList.add('ok')" onerror="this.remove()">`;
const face=a=>a==="all"?`<span class=mosaic>${((D&&D.accounts)||[]).slice(0,4).map(x=>`<img src="${AVS(x)}" alt="" decoding="async" onload="this.classList.add('ok')" onerror="this.style.visibility='hidden'">`).join("")}</span>`:phi(AVS(a));
const bav=(a,s)=>{const c=bc(a);return `<span class=bav style="width:${s}px;height:${s}px;font-size:${Math.round(s*.34)}px;background:${c.bg};color:${c.fg}">${esc(c.mark)}${face(a)}</span>`};
const av=(u,cls)=>`<div class="av ${cls||""}" style="background:${col(u)}">${esc((u||"?")[0].toUpperCase())}${/^@?[A-Za-z0-9._]{1,40}$/.test(String(u||""))?phi(AVU(u)):""}</div>`;
const multi=()=>D.accounts.length>1&&ac==="all";
const tile=(k,bg)=>`<span class=tile style="background:${bg}${bg==="var(--acc)"?";color:var(--acc-ink)!important":""}">${ic(k,17)}</span>`;

(function initTheme(){
  const saved=localStorage.sw_theme;
  if(saved){applyTheme(saved,false);return}
  if(TG&&TG.colorScheme){applyTheme(TG.colorScheme,false);return}
  applyTheme(window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light",false);
})();

function applyBrandSkin(){
  document.documentElement.setAttribute("data-brand",ac in BRAND_CFG?ac:"all");
  const st=document.documentElement.style,tp=TG&&TG.themeParams;
  if(ac==="all"&&tp&&tp.button_color){st.setProperty("--acc",tp.button_color);st.setProperty("--acc-ink",tp.button_text_color||"#fff")}
  else{st.removeProperty("--acc");st.removeProperty("--acc-ink")}
  const bg=$("bgAv");
  if(bg&&bg.dataset.a!==ac){bg.dataset.a=ac;bg.classList.remove("on");
    if(ac!=="all"){const im=new Image();im.onload=()=>{if(bg.dataset.a===ac){bg.style.backgroundImage=`url("${AVS(ac)}")`;bg.classList.add("on")}};im.src=AVS(ac)}}
  syncTgChrome();
}

function apiHdr(extra){
  const h=Object.assign({"Content-Type":"application/json"},extra||{});
  const init=getTgInit();
  if(init)h["X-Telegram-Init-Data"]=init;
  if(BASIC_AUTH)h["Authorization"]=BASIC_AUTH;
  return h;
}
function showAuthGate(errTxt){
  $("upd").textContent="кіру қажет";$("sbar").style.display="none";
  $("m").innerHTML=`<div class=card style="max-width:420px;margin:24px auto;padding:22px">
    <h3 style="margin:0 0 6px">Админкаға кіру</h3>
    <p class=when style="margin:0 0 14px">Жүйеге кіру үшін <b>ADMIN_PASSWORD</b> енгізіңіз</p>
    ${errTxt?`<div style="color:var(--bad);font-size:13.5px;margin-bottom:10px">${esc(errTxt)}</div>`:""}
    <form onsubmit="event.preventDefault();doAuth($('pwInp').value)" class=stack>
      <input id=pwInp type=password placeholder="Құпиясөз…" autofocus>
      <button class="btn ink wide" type=submit>Кіру</button>
    </form>
  </div>`;
}
async function doAuth(pw){BASIC_AUTH="Basic "+btoa("admin:"+pw);sessionStorage.sw_basic=BASIC_AUTH;await load(true)}
async function dlCsv(){
  const r=await fetch("/export.csv",{headers:apiHdr()});
  if(!r.ok){toast("CSV жүктелмеді");return}
  const b=await r.blob(),u=URL.createObjectURL(b),a=document.createElement("a");
  a.href=u;a.download="threads_leads.csv";a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);
}
function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),2200)}
function copyTxt(t,msg){navigator.clipboard&&navigator.clipboard.writeText(t).then(()=>{hap("ok");toast(msg||"Көшірілді")}).catch(()=>toast(t))}
function zoomImg(src){$("imgFull").src=src;$("imgModal").classList.add("on")}
function _tgBack(){closeDrawer()}
function openDrawer(html){
  $("iosDrawer").innerHTML='<div class="handle"></div>'+html;$("sheetBg").classList.add("on");
  try{if(TG&&TG.BackButton){TG.BackButton.onClick(_tgBack);TG.BackButton.show()}}catch(e){}
}
function closeDrawer(){
  $("sheetBg").classList.remove("on");
  try{if(TG&&TG.BackButton){TG.BackButton.offClick(_tgBack);TG.BackButton.hide()}}catch(e){}
}
document.addEventListener("keydown",e=>{if(e.key==="Escape"){$("imgModal").classList.remove("on");closeDrawer()}});

async function load(anim){
  const ctl=new AbortController();const to=setTimeout(()=>ctl.abort(),10000);
  try{
    const h={};const init=getTgInit();
    if(init)h["X-Telegram-Init-Data"]=init;
    if(BASIC_AUTH)h["Authorization"]=BASIC_AUTH;
    const r=await fetch("/api/data",{headers:h,signal:ctl.signal});
    if(r.status===401){
      const had=!!BASIC_AUTH;BASIC_AUTH="";sessionStorage.removeItem("sw_basic");
      showAuthGate(had?"Құпиясөз қате":"");return;
    }
    if(!r.ok)throw new Error(r.status);
    D=await r.json();if(ac!=="all"&&!(D.accounts||[]).includes(ac))ac="all";
    render(anim);$("upd").textContent="жаңартылды "+new Date().toTimeString().slice(0,5);
  }catch(e){showAuthGate("Сервер жауап бермеді, қайта көріңіз");$("upd").textContent="байланыс жоқ"}
  finally{clearTimeout(to)}
}
async function post(p,b,msg){
  const r=await fetch(p,{method:"POST",headers:apiHdr(),body:JSON.stringify(b)});
  if(!r.ok){hap("warn");const t=await r.text();toast(DEV?"Қате: "+t:"Сақталмады, сәлден соң қайталаңыз");return null}
  const j=await r.json();
  if(msg){hap("ok");toast(msg)}
  await load(false);
  return j;
}
const F=l=>l.filter(x=>(ac==="all"||x.acct===ac)&&(!$("s").value||JSON.stringify(x).toLowerCase().includes($("s").value.toLowerCase())));
function setAcct(a){hap();ac=a;localStorage.sw_ac=a;sel=null;render(true)}
function go(k){hap();tab=k;localStorage.tab=k;render(true);scrollTo({top:0,behavior:"smooth"})}
function setLSub(k){hap();lSub=k;localStorage.sw_lsub=k;render(true)}
function setCSub(k){hap();cSub=k;localStorage.sw_csub=k;render(true)}

const emp=(h,t,k)=>`<div class=empty><span class=tile>${ic(k||"inbox",24)}</span><b>${h}</b><span>${t}</span></div>`;
const segc=(items,cur,fn)=>`<div class=seg>${items.map(([k,n,c])=>`<button class="${cur===k?"on":""}" onclick="${fn}('${k}')">${n}${c?` <span class=badge>${c}</span>`:""}</button>`).join("")}</div>`;
const chipsBar=(items,cur,setter)=>`<div class=chips>${items.map(([k,n,c])=>`<button class="chip ${cur===k?"on":""}" onclick="${setter}='${k}';hap();render(false)">${n} <i>${c}</i></button>`).join("")}</div>`;
const statLine=p=>`<div class=stat><span>${ic("eye",14)}<b>${(p.views||0).toLocaleString("ru")}</b></span><span>${ic("heart",14)}<b>${p.likes||0}</b></span><span>${ic("chat",14)}<b>${p.replies||0}</b></span><span>${ic("share",14)}<b>${p.shares||0}</b></span></div>`;

function heroStudio(){
  const P=F(D.posts),L=F(D.leads),wk=D.now-7*86400;
  const pw=P.filter(p=>p.ts>wk),views=pw.reduce((s,p)=>s+(p.views||0),0),likes=pw.reduce((s,p)=>s+(p.likes||0),0);
  const wa=ac==="all"?D.accounts.reduce((s,a)=>s+(((D.x||{})[a]||{}).wa_clicks_7d||0),0):((X().wa_clicks_7d)||0);
  const cfg=bc(ac),pr=(ac==="all"?null:((X().profile)||{}));
  const title=pr?(pr.brand||cfg.title):cfg.title;
  const sub=pr?((pr.handle||"@"+ac)+(pr.audience?" · "+pr.audience:"")):D.accounts.length+" Threads аккаунты";
  const ext=ac!=="all"?`<a class=icon-btn style="background:var(--fill)" href="https://www.threads.com/@${esc(ac)}" target=_blank title="Threads профилі">${ic("ext",17)}</a>`:"";
  return `<section class=hero>
    <div class=hero-top>${bav(ac,48)}<div class=hero-meta><div class=hero-name>${esc(title)}</div><div class=hero-sub>${esc(sub)}</div></div>${ext}</div>
    <div class=hero-stats>${[[views,"көрілім"],[likes,"лайк"],[wa,"WA клик"],[L.filter(l=>l.ts>wk).length,"лид"]].map(([n,l])=>`<div><b data-n="${n}">0</b><span>${l}</span></div>`).join("")}</div>
    <div class=hero-foot>соңғы 7 күн</div>
  </section>`;
}
function alerts(){
  const pend=F(D.approvals).filter(a=>a.status==="pending").length,errs=F(D.events).filter(e=>e.level==="error").length,ks=X().api_search_status||{};
  let h="";
  if(pend)h+=`<button class="alert warn" onclick="tab='leads';lSub='approvals';localStorage.sw_lsub='approvals';go('leads')">${tile("reply")}<div class=sp><b>${pend} жауап бекітуді күтуде</b><span>Тексеріп, жіберіңіз немесе өткізіңіз</span></div><span class=chev>${ic("chev")}</span></button>`;
  if(!DEV)return h;
  const al=X().alerts||{},cr=al.crit||[];
  if(cr.length)h+=`<button class="alert bad" onclick="go('system')">${tile("alert")}<div class=sp><b>${cr.length} маңызды қате</b><span>${esc((cr[0].msg||cr[0].kind||"").slice(0,90))}</span></div><span class=chev>${ic("chev")}</span></button>`;
  if(ks.state==="blocked_403")h+=`<button class="alert bad" onclick="go('system')">${tile("alert")}<div class=sp><b>Meta API іздеу 403</b><span>Токенде threads_keyword_search рұқсаты жоқ</span></div><span class=chev>${ic("chev")}</span></button>`;
  else if(errs)h+=`<button class="alert bad" onclick="evF='error';go('system')">${tile("alert")}<div class=sp><b>${errs} қате журналда</b><span>Жүйе бөлімінде қараңыз</span></div><span class=chev>${ic("chev")}</span></button>`;
  return h;
}

function manualBox(){
  const acts=(D.accounts||[]).map(a=>`<option value="${esc(a)}" ${a===XA()?"selected":""}>@${esc(a)}</option>`).join("");
  return `<div class=card>
    <div class=outreach>${tile("send","var(--acc)")}<div class=lt><b>Бөтен постқа жауап</b><span>Threads сілтемесін қойсаң, агент жауап құрастырады</span></div>
      <button class="btn sm ${MR_OPEN?"ghost":"ink"}" onclick="MR_OPEN=!MR_OPEN;hap();render(false)">${MR_OPEN?"Жабу":"Ашу"}</button></div>
    ${MR_OPEN?`<div class=form>
      <select id="mr_acct">${acts}</select>
      <input id="mr_ref" value="${esc(MR_REF)}" placeholder="https://www.threads.com/... сілтемесі" oninput="EDIT=true;MR_REF=this.value">
      <input id="mr_user" value="${esc(MR_USR)}" placeholder="@автор (міндетті емес)" oninput="EDIT=true;MR_USR=this.value">
      <textarea id="mr_txt" placeholder="Пост мәтіні (сілтеме ашылмаса, осында қойыңыз)…" oninput="EDIT=true;MR_TXT=this.value" style="min-height:70px">${esc(MR_TXT)}</textarea>
      ${MR_ANS?`<div class="bub us edit"><small>Агенттің дайын жауабы</small><textarea id="mr_ans" oninput="EDIT=true;MR_ANS=this.value">${esc(MR_ANS)}</textarea></div>`:""}
      <div class=row>
        <button class="btn ${MR_ANS?"ghost":"ink"}" style="flex:1" onclick="runManualReply(false)">${MR_ANS?"Қайта жазу":"Жауап дайындау"}</button>
        ${MR_META&&MR_META.post_id?`<button class="btn ok" style="flex:1" onclick="runManualReply(true)">Threads-қа жіберу</button>`:""}
        ${MR_ANS?`<button class="btn ghost" onclick="copyTxt($('mr_ans').value,'Жауап көшірілді')">Көшіру</button>`:""}
      </div></div>`:""}
  </div>`;
}

async function runManualReply(send){
  const ref=(($("mr_ref")?$("mr_ref").value:MR_REF)||"").trim()||(MR_META&&MR_META.post_id)||"";
  const txt=(($("mr_txt")?$("mr_txt").value:MR_TXT)||"").trim();
  const usr=(($("mr_user")?$("mr_user").value:MR_USR)||"").trim();
  const acct=($("mr_acct")?$("mr_acct").value:XA());
  const ans=($("mr_ans")&&send)?($("mr_ans").value||"").trim():"";
  if(!ref&&!txt&&!ans){toast("Сілтеме немесе пост мәтінін енгізіңіз");return}
  toast(send?"Жіберіліп жатыр…":"Жауап жазылып жатыр…");
  const r=await fetch("/api/manual_reply",{method:"POST",headers:apiHdr(),body:JSON.stringify({acct,ref,text:txt,username:usr,answer:ans,send})});
  const j=await r.json();
  if(!j.ok){hap("warn");toast(DEV?"Қате: "+(j.error||"белгісіз"):"Жауап дайындалмады, сілтемені тексеріп, қайталаңыз");return}
  EDIT=false;MR_META=j;MR_ANS=j.answer||"";
  if(j.text&&!MR_TXT)MR_TXT=j.text;
  if(j.username&&!MR_USR)MR_USR=j.username;
  if(j.published){hap("ok");toast("Жіберілді ✓");MR_ANS="";MR_META=null;MR_REF="";MR_TXT="";MR_USR="";await load(false)}
  else{toast(j.reason==="no_numeric_id"?"Дайын: жауапты көшіріп, Threads-та қойыңыз":"Дайын");render(false)}
}

function openLead(a,pid){
  hap();
  const l=D.leads.find(x=>x.acct===a&&String(x.post_id)===String(pid));if(!l)return;
  const s=l.stage||"new";
  openDrawer(`<div class=chead>${av(l.username)}<div class=lt><b>@${esc(l.username)}</b><span>${dt(l.ts)}${l.keyword?" · «"+esc(l.keyword)+"»":""}${D.accounts.length>1?" · "+esc(l.acct):""}</span></div>${l.permalink?`<a class="btn sm ghost" href="${esc(l.permalink)}" target=_blank>Threads ${ic("ext",14)}</a>`:""}</div>
    <div class=chat style="margin-top:14px">
      <div class="bub them"><small>Пост</small>${esc(l.text||"")}</div>
      ${l.comment?`<div class="bub us"><small>Біздің жауап</small>${esc(l.comment)}</div>`:""}
      ${l.hot_text?`<div class="bub hot"><small>Оның жауабы</small>${esc(l.hot_text)}</div>`:""}
    </div>
    <div class=sec style="margin-top:18px">Статус</div>
    <div class="seg sm">${Object.entries(ST).map(([k,n])=>`<button class="${s===k?"on":""}" onclick="setLead('${esc(l.acct)}','${esc(l.post_id)}','${k}');closeDrawer()">${n}</button>`).join("")}</div>
    <input class=note id="n_${esc(l.acct+"_"+l.post_id)}" data-acct="${esc(l.acct)}" data-pid="${esc(l.post_id)}" data-stage="${s}" value="${esc(l.note)}" placeholder="Ескертпе…" onchange="setNote(this)">
    <button class="btn ink wide" style="margin-top:12px" onclick="closeDrawer()">Дайын</button>`);
}

const V={
office(){
  return `<div class=card style="padding:10px 12px;margin-bottom:10px">
    <div class=row style="align-items:center;gap:10px">
      ${tile("office","var(--acc)")}
      <div class=sp style="min-width:0"><b style="display:block;font-size:15px">3D AI Studio Office</b><span class=when>8 агент live · Аналитик, Скаут, Лид CRM</span></div>
      <a class="btn sm ink" href="/office" target=_blank>Толық экран ↗</a>
    </div>
  </div>
  <iframe class="office-frame" src="/office?embed=1" title="3D AI Studio Office" loading="eager"></iframe>`;
},

overview(){
  const L=F(D.leads),P=F(D.posts),wk=D.now-7*86400;
  const top=[...P].sort((a,b)=>(b.likes+3*b.replies+2*b.shares)-(a.likes+3*a.replies+2*a.shares)).slice(0,3);
  const st=k=>L.filter(l=>(l.stage||"new")===k).length,tot=Math.max(1,Object.keys(ST).reduce((s,k)=>s+st(k),0));
  const ew=X().evolved_weights||{},ewKeys=Object.keys(ew);
  const pend=F(D.approvals).filter(a=>a.status==="pending").length;
  return heroStudio()+alerts()+`<div class=kpis>
    <div class=kpi>${tile("post","var(--acc)")}<b data-n="${P.filter(p=>p.ts>wk).length}">0</b><span>пост · 7 күн</span></div>
    <div class=kpi>${tile("chat","#5856d6")}<b data-n="${F(D.replies).filter(r=>r.ts>wk).length}">0</b><span>коммент жауабы</span></div>
    <button class=kpi onclick="lSub='approvals';localStorage.sw_lsub='approvals';go('leads')">${tile("clock","var(--warn)")}<b data-n="${pend}">0</b><span>бекіту күтуде</span></button>
    <button class=kpi onclick="leadF='hot';lSub='leads';localStorage.sw_lsub='leads';go('leads')">${tile("fire","var(--bad)")}<b data-n="${L.filter(l=>l.hot).length}">0</b><span>ыстық диалог</span></button>
  </div>
  <div class=sec>Воронка<span class=sp></span><button onclick="lSub='leads';localStorage.sw_lsub='leads';go('leads')">Лидтер</button></div>
  <div class=card><div class=sbar>${Object.keys(ST).map(k=>`<i data-w="${st(k)/tot*100}%" style="background:${SC[k]}"></i>`).join("")}</div>
    <div class=legend>${Object.entries(ST).map(([k,n])=>`<div><span class=dot style="background:${SC[k]}"></span>${n}<b>${st(k)}</b></div>`).join("")}</div></div>
  <div class=sec>Үздік посттар</div>
  ${top.length?`<div class=list>${top.map((p,i)=>`<div class=li style="align-items:flex-start"><span class=rank>${i+1}</span><div class=lt><div class=clamp2 style="font-size:14.5px">${esc(p.text||"")}</div>${statLine(p)}</div></div>`).join("")}</div>`:emp("Әлі дерек жоқ","Посттар жарияланғанда осында шығады","post")}`
  +ovx()+(DEV&&ewKeys.length?`<div class=sec>Апталық авто-баптау · ${esc(XA())}</div><div class=card><div class="chips wrap">${ewKeys.slice(0,8).map(k=>`<span class=pill>${esc(k)} · <b>${(+ew[k]).toFixed(2)}×</b></span>`).join("")}</div></div>`:"");
},

leads(){
  const pend=F(D.approvals).filter(a=>a.status==="pending").length;
  const subBar=segc([["leads","Лидтер"],["approvals","Бекіту",pend],["replies","Жауаптар"]],lSub,"setLSub");

  if(lSub==="approvals"){
    const A=F(D.approvals);
    return subBar+(A.length?A.map(a=>{const k=esc(a.acct+"_"+a.id),p=a.status==="pending";return `<div class=card>
      <div class=chead>${av(a.username,"sm")}<div class=lt><b>@${esc(a.username)}</b><span>${ago(a.ts)}${a.reason?" · "+esc(a.reason):""}${D.accounts.length>1?" · "+esc(a.acct):""}</span></div><span class="pill ${p?"contacted":a.status==="rejected"?"lost":"won"}">${p?"күтуде":a.status==="rejected"?"өткізілді":"жіберілді"}</span></div>
      <div class=chat><div class="bub them">${esc(a.comment)}</div>
      ${p?`<div class="bub us edit"><small>Агенттің нұсқасы · өңдеуге болады</small><textarea id="a_${k}" oninput="EDIT=true">${esc(a.answer)}</textarea></div></div>
      <div class=duo><button class="btn no" onclick="EDIT=false;post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'reject'},'Өткізілді')">Өткізу</button><button class="btn ink" onclick="EDIT=false;post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'approve',answer:$('a_${k}').value},'Жіберуге кетті')">${ic("send",16)} Жіберу</button></div>`
      :`<div class="bub us">${esc(a.answer)}</div></div>`}</div>`}).join(""):emp("Бәрі таза","Бекітуді күтетін жауап жоқ","check"));
  }
  if(lSub==="replies"){
    const R=F(D.replies);
    return subBar+(R.length?R.map(r=>`<div class=card>
      <div class=chead>${av(r.username,"sm")}<div class=lt><b>@${esc(r.username)}</b><span>${ago(r.ts)}${D.accounts.length>1?" · "+esc(r.acct):""}</span></div></div>
      <div class=chat><div class="bub them">${esc(r.comment)}</div><div class="bub us"><small>Агент</small>${esc(r.answer)}</div></div>
      <div class=rate><button class="btn sm ${r.rating>0?"on-ok":"ghost"}" onclick="post('/api/rate',{acct:'${esc(r.acct)}',id:'${esc(r.id)}',rating:1},'Үлгі ретінде сақталды')">${ic("up",15)} Жақсы</button><button class="btn sm ${r.rating<0?"on-no":"ghost"}" onclick="openRateSheet('reply','${esc(r.acct)}','${esc(r.id)}')">${ic("down",15)} Жаман</button>${r.note?`<span class=when>${esc(r.note)}</span>`:""}</div></div>`).join(""):emp("Әлі жауап жоқ","Агент комментке жауап бергенде осында шығады","chat"));
  }
  const allL=F(D.leads);
  const L=allL.filter(l=>leadF==="all"?true:leadF==="hot"?!!l.hot:(l.stage||"new")===leadF);
  const filters=[["all","Барлығы",allL.length],["hot","🔥 Жауап берді",allL.filter(x=>x.hot).length],["new","Жаңа",allL.filter(x=>(x.stage||"new")==="new").length],["contacted","Байланыстық",allL.filter(x=>x.stage==="contacted").length],["won","Тапсырыс",allL.filter(x=>x.stage==="won").length],["lost","Жоғалды",allL.filter(x=>x.stage==="lost").length]];
  return subBar+manualBox()+chipsBar(filters,leadF,"leadF")+
  (L.length?`<div class=list>${L.map(l=>{const s=l.stage||"new";return `<button class="li lrow inset" onclick="openLead('${esc(l.acct)}','${esc(l.post_id)}')">${av(l.username)}<div class=lt>
    <div class=lhead><b>@${esc(l.username)}</b>${l.hot?`<span class=fire>${ic("fire",15)}</span>`:""}<span class=when>${ago(l.ts)}</span></div>
    <div class="ltext clamp2">${esc(l.text||"")}</div>
    <div class=lmeta><span class="pill ${s}">${ST[s]||esc(s)}</span>${l.service?`<span class=pill>${esc(l.service)}</span>`:""}${multi()?`<span class=pill>${esc(bc(l.acct).short)}</span>`:""}${l.note?`<span class=pill>📝 ${esc(String(l.note).slice(0,24))}</span>`:""}</div>
  </div></button>`}).join("")}</div>`
  :emp("Бұл сүзгіде лид жоқ","Басқа сүзгіні таңдап көріңіз","leads"));
},

content(){
  const subBar=segc([["posts","Посттар"],["plan","Жоспар"],["study","Үйрену"],["kb","Білім"]],cSub,"setCSub");
  if(cSub==="plan"){
    const x=X(),p=x.plan||{},days=p.days||[],td=today();
    if(!days.length)return subBar+`<div class=card>${planHead(x)}</div>`+emp("Жоспар әлі жоқ","Агент 30 күндік жоспарды өзі құрады немесе «Қайта жоспарлау» батырмасын басыңыз","clock");
    const pad=(new Date(days[0].date+"T00:00:00Z").getUTCDay()+6)%7;
    const info=d=>{const ideas=(d.date===td&&p.today&&p.today.date===td?p.today.ideas:d.ideas)||[],posted=(d.posted||[]).length,n=Math.max(1,ideas.length);return {ideas,posted,n,done:posted>=n||(d.date<td&&posted>0)}};
    const cell=d=>{const f=info(d),dd=new Date(d.date+"T00:00:00Z");
      return `<button class="dcell ${d.date===td?"today":""} ${f.done?"done":f.posted?"part":""} ${d.date<td?"past":""} ${sel===d.date?"sel":""}" title="${esc(d.theme||"")}" onclick="pickDay('${d.date}')">${dd.getUTCDate()}<i class=dd></i></button>`};
    const up=days.filter(d=>d.date>=td).slice(0,7);
    return subBar+`<div class=card>${planHead(x)}</div>
    <div class=card><div class=cal>${WD.map(w=>`<div class=wd>${w}</div>`).join("")}${"<div></div>".repeat(pad)}${days.map(cell).join("")}</div></div>
    ${sel?dayEditor(p,sel):""}
    <div class=sec>Алдағы күндер</div>
    <div class=list>${up.map(d=>{const f=info(d),dd=new Date(d.date+"T00:00:00Z");return `<button class=li onclick="pickDay('${d.date}')"><div class=datebox><b>${dd.getUTCDate()}</b><span>${WD[(dd.getUTCDay()+6)%7]}</span></div><div class=lt><b class=clamp2 style="font-size:14.5px">${esc(d.theme||"Тақырып жоқ")}</b><span>${d.date===td?"бүгін · ":""}${f.posted}/${f.ideas.length} пост</span></div>${f.done?`<span style="color:var(--ok)">${ic("check")}</span>`:`<span class=chev>${ic("chev")}</span>`}</button>`}).join("")||`<div class=li><span class=mu>Алдағы күндер жоқ</span></div>`}</div>`;
  }
  if(cSub==="study"){
    const x=X(),S=x.study||[],f=D.features,td=today(),hrs=f.study_hours.split(",").map(Number).filter(h=>!isNaN(h)),nowH=new Date((D.now+18000)*1000).getUTCHours();
    const sT=S.filter(s=>s.day===td),ins7=(x.knowledge||[]).filter(k=>["insight","trend"].includes(k.kind)&&k.ts>D.now-7*86400).length,bud=(x.budget||[]).filter(b=>b.day===td&&b.who==="study").reduce((s,b)=>s+b.n,0);
    const ks=x.api_search_status||{},isOwn=ks.state==="own_only"||(x.kw_scope&&x.kw_scope.mode==="own"),is403=ks.state==="blocked_403";
    const slots=hrs.map(h=>{const s=sT.find(z=>z.slot===String(h)),dn=s&&s.status==="done";return `<span class="slot ${dn?"done":nowH===h?"now":""}">${String(h).padStart(2,"0")}:00 ${SN[h]||""}${dn?" ✓":""}</span>`}).join("");
    return subBar+`<div class=kpis>
      <div class=kpi>${tile("clock","var(--acc)")}<b data-n="${sT.filter(s=>s.status==="done").length}">0</b><span>сессия / ${hrs.length} бүгін</span></div>
      <div class=kpi>${tile("fire","#af52de")}<b data-n="${ins7}">0</b><span>жаңа инсайт · 7к</span></div>
      <div class=kpi>${tile("eye","#30b0c7")}<b data-n="${x.market_n||0}">0</b><span>нарық посты · 7к</span></div>
      ${DEV?`<div class=kpi>${tile("inbox","var(--warn)")}<b data-n="${bud}">0</b><span>іздеу / ${f.kw.study}</span></div>`:`<div class=kpi>${tile("post","var(--warn)")}<b data-n="${(x.knowledge||[]).filter(k=>k.active).length}">0</b><span>білім базасы</span></div>`}</div>
    <div class=sec>Зерттеу кестесі · ${esc(XA())}</div>
    <div class=card><div class=slots>${slots}</div>
      ${!DEV?"":is403?`<div class="note-warn error">Meta 403 (code 10): @${esc(XA())} токенінде threads_keyword_search scope-ы жоқ</div>`:isOwn?`<div class="note-warn warn">Meta іздеу тек өз посттарыңызды қайтарады (Advanced Access / App Review қажет).</div>`:""}
      ${DEV?`<div class=row style="margin-top:12px"><button class="btn sm ghost" onclick="diagSearch()">Іздеуді тексеру</button><span class=when id=diagr>${x.kw_stat?`бүгін ${x.kw_stat.calls} іздеу: ${x.kw_stat.raw} нәтиже, ${x.kw_stat.own} өзіміздікі`:""}</span></div>`:""}</div>
    <div class=sec>Сессиялар</div>
    ${S.length?S.map(sessCard).join(""):emp("Әлі зерттеу жоқ","Сессиялар "+hrs.map(h=>h+":00").join(", ")+" кезінде өтеді","clock")}
    <div class=sec>Тренд / бәсекелес постын қосу</div>
    <div class=card><div class=form style="margin:0">
      <div class=row style="flex-wrap:nowrap"><select id=ita style="flex:1"><option value="${esc(XA())}">@${esc(XA())}</option><option value="all">Барлығына (${D.accounts.length})</option></select><input id=ittag placeholder="тег" style="width:34%"></div>
      <input id=itau placeholder="@автор">
      <textarea id=ittxt placeholder="Өтімді болған Threads постын осында қойыңыз…" oninput="EDIT=!!this.value"></textarea>
      <div class=row style="flex-wrap:nowrap"><input id=itwhy placeholder="Неге өтті?" style="flex:1"><input id=itlk type=number min=0 placeholder="лайк" style="width:84px"></div>
      <button class="btn ink wide" onclick="importTrend()">Қосу</button></div></div>
    <div class=sec>Үздік хуктар</div>
    ${(x.hook_top||[]).length?`<div class=list>${(x.hook_top||[]).map(h=>`<div class=li style="align-items:flex-start"><div class=lt><div style="font-size:14.5px">${esc(h.hook)}</div><div class=stat><span class=pill>${esc(h.kind)}</span><span><b>${h.share_pct}%</b> share</span><span>${ic("eye",14)}<b>${h.views}</b></span><span>${ic("share",14)}<b>${h.shares}</b></span></div></div></div>`).join("")}</div>`:`<div class=card><span class=when>Статистика жиналғанда шығады</span></div>`}
    <div class=sec>Бәсекелес аккаунттар</div>
    <div class=card><div class="chips wrap">${(x.competitors||[]).map(c=>`<span class=chipx title="${esc(c.note||"")}">@${esc(c.username)}<button class=x style="width:24px;height:24px;font-size:14px" onclick="post('/api/competitor',{acct:XA(),op:'del',username:'${esc(c.username)}'},'Өшірілді')">×</button></span>`).join("")||`<span class=when>әзірге жоқ</span>`}</div>
      <div class=row style="margin-top:12px;flex-wrap:nowrap"><input id=cu placeholder="@username" style="flex:1"><input id=cn placeholder="ескертпе" style="flex:1"><button class="btn ink" onclick="addComp()">Қосу</button></div></div>`;
  }
  if(cSub==="kb"){
    const x=X(),K=(x.knowledge||[]).map(k=>({...k,acct:XA()})),L=F(K).filter(k=>kbk==="all"||k.kind===kbk),cnt=k=>K.filter(e=>e.kind===k&&e.active).length;
    return subBar+`<div class=card><h3>Жаңа білім · ${esc(XA())}</h3><div class=form style="margin:0"><select id=nk>${Object.entries(KN).map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select><textarea id=nt style="min-height:60px" placeholder="Мысалы: дипломдық презентацияны 1 күнде жасаймыз…" oninput="EDIT=!!this.value"></textarea><button class="btn ink wide" onclick="kbAdd()">Қосу</button></div></div>`
    +chipsBar([["all","Барлығы",K.filter(e=>e.active).length],...Object.entries(KN).map(([k,n])=>[k,n,cnt(k)])],kbk,"kbk")+
    (L.length?L.slice(0,180).map(k=>`<div class="card kb ${k.active?"":"off"}" id="kb${k.id}"><div class=row><span class="pill k-${esc(k.kind)}">${KN[k.kind]||esc(k.kind)}</span>${k.source?`<span class=pill>${esc(k.source)}</span>`:""}<span class=sp></span><span class=when>${ago(k.ts)} · ${(+k.weight||1).toFixed(1)}×</span></div><div class=kbt>${esc(k.text)}</div>
    <div class=row style="margin-top:10px"><button class="btn sm ghost" onclick="kbEdit(${+k.id})">Өңдеу</button><button class="btn sm ${k.active?"no":"on-ok"}" onclick="post('/api/knowledge',{acct:XA(),op:'toggle',id:${+k.id}},'${k.active?"Өшірілді":"Қосылды"}')">${k.active?"Өшіру":"Қосу"}</button></div></div>`).join(""):emp("Бос","Бұл түрде білім жоқ","inbox"));
  }
  const allP=F(D.posts);
  const P=allP.filter(p=>postF==="all"?true:postF==="carousel"?p.kind==="карусель":postF==="img"?!!p.image:postF==="top"?((p.views||0)>=200||(p.likes||0)>=5):true);
  const pChips=[["all","Барлығы",allP.length],["top","Үздіктер",allP.filter(p=>(p.views||0)>=200||(p.likes||0)>=5).length],["carousel","Карусель",allP.filter(p=>p.kind==="карусель").length],["img","Суретті",allP.filter(p=>!!p.image).length]];
  return subBar+chipsBar(pChips,postF,"postF")+
  (P.length?P.map(p=>`<div class="card post"><div class=phead>${bav(p.acct,32)}<div class=sp style="min-width:0"><b>@${esc(p.acct)}</b><div class=when>${ago(p.ts)}${p.kind?" · "+esc(p.kind):""}</div></div>${p.tag?`<span class="pill acc">#${esc(p.tag)}</span>`:""}${p.deleted?`<span class="pill k-anti">өшірілген</span>`:""}</div>
    <div class=ptext onclick="this.classList.toggle('open')">${esc(p.text||"")}</div>
    ${p.image?`<img class=pimg src="/img/${esc(p.image)}.png" alt="" loading=lazy onclick="zoomImg(this.src)">`:""}
    <div class=pfoot>${statLine(p)}<button class="rbtn ${p.rating>0?"up":""}" title="Жақсы" onclick="post('/api/post_rate',{acct:'${esc(p.acct)}',id:'${esc(p.id)}',rating:1},'Үлгі ретінде сақталды')">${ic("up",16)}</button><button class="rbtn ${p.rating<0?"down":""}" title="Жаман" onclick="openRateSheet('post','${esc(p.acct)}','${esc(p.id)}')">${ic("down",16)}</button></div></div>`).join("")
  :emp("Пост жоқ","Таңдалған сүзгі бойынша пост табылмады","post"));
},

system(){
  if(!DEV)return settingsView();
  const allE=F(D.events),E=evF==="all"?allE:allE.filter(e=>e.level===evF),er=allE.filter(e=>e.level==="error");
  return hx()+`<div class=sec>Журнал<span class=sp></span><button onclick="dlCsv()">Лидтер CSV ↓</button></div>`
  +chipsBar([["all","Барлығы",allE.length],["error","Қате",er.length],["warn","Ескерту",allE.filter(e=>e.level==="warn").length]],evF,"evF")
  +(E.length?`<div class=list>${E.map(e=>`<div class="ev ${esc(e.level)}"><span class=dot></span><div class=em><small>${dt(e.ts)} · ${esc(e.kind)}</small>${esc(e.msg)}</div></div>`).join("")}</div>`:emp(er.length?"Бұл сүзгіде жазба жоқ":"Жүйе қалыпты","Қате де, ескерту де жоқ","check"))
  +`<span class=ver>Нұсқа ${esc((D.build||{}).ui||"")}${(D.build||{}).sha?" · "+esc(D.build.sha):""}${(D.build||{}).when?" · "+esc(D.build.when):""}</span>`;
}
};

function settingsView(){
  const f=D.features||{},accs=ac==="all"?D.accounts:[ac],xs=a=>((D.x||{})[a]||{});
  const mem=accs.map(a=>({a,m:xs(a).memory||{}})),sum=k=>mem.reduce((s,r)=>s+(+r.m[k]||0),0);
  const first=Math.min(...mem.map(r=>r.m.since||D.now)),m0=(mem[0]||{}).m||{},lb=Math.max(0,...mem.map(r=>r.m.last_backup||0));
  const safe=m0.volume==="volume"||m0.offsite||m0.volume==="local";
  const L=[["Комментке автожауап",true,"әр минут сайын"],["Посттар",true,"күн сайын, ең тиімді сағаттарда"],["Карусель",!!f.carousel,"күн сайын"],["Нарықты зерттеу",!!f.study,"күніне бірнеше рет"],["Жаңа клиент іздеу",!!f.outreach,"10:00–22:00"],["WhatsApp өтімдері",!!f.wa,"bio сілтемесі арқылы"],["Telegram хабарлама",!!f.tg,"маңызды жаңалықтар"]];
  return `<div class=sec>Агент жады</div>
  <div class=card><div class=row style="flex-wrap:nowrap">${tile(safe?"check":"clock",safe?"var(--ok)":"var(--warn)")}<div class=sp style="min-width:0"><b style="font-size:15.5px">${safe?"Барлық дерек сақталады":"Дерек жиналуда"}</b><div class=when>${mem.length>1?mem.length+" аккаунт · ":""}${first<D.now?dshort(new Date((first+18000)*1000).toISOString().slice(0,10))+" бастап":"бүгіннен бастап"}${lb?" · көшірме "+ago(lb)+" бұрын":""}</div></div></div>
    <div class=kpis style="margin-top:12px">${[["post",sum("posts"),"пост"],["leads",sum("leads"),"лид"],["chat",sum("replies"),"жауап"],["inbox",sum("knowledge"),"білім"]].map(([i,n,l])=>`<div class=kpi>${tile(i,"var(--acc)")}<b data-n="${n}">0</b><span>${l}</span></div>`).join("")}</div>
    ${mem.length>1?`<div class=list style="margin-top:10px">${mem.map(({a,m})=>`<div class=li>${bav(a,32)}<div class=lt><b>${esc(bc(a).short)}</b><span>${m.posts||0} пост · ${m.leads||0} лид · ${m.replies||0} жауап</span></div></div>`).join("")}</div>`:""}</div>
  <div class=sec>Не істейді</div>
  <div class=list>${L.map(([n,on,e])=>`<div class=li><div class=lt><b>${n}</b><span>${esc(e)}</span></div><span class="sw ${on?"on":"off"}">${on?"қосулы":"өшірулі"}</span></div>`).join("")}</div>
  <div class=list style="margin-top:14px"><button class=li onclick="dlCsv()">${tile("leads","var(--info)")}<div class=lt><b>Лидтер тізімі</b><span>Excel үшін CSV жүктеу</span></div><span class=chev>${ic("chev")}</span></button></div>`;
}
function ovx(){
  const x=X(),c=x.clicks||[],days=[];
  for(let i=13;i>=0;i--){const d=new Date((D.now+18000-i*86400)*1000).toISOString().slice(0,10);days.push([d,(c.find(r=>r.d===d)||{}).n||0])}
  const mx=Math.max(1,...days.map(d=>d[1])),c7=days.slice(7).reduce((s,d)=>s+d[1],0),c30=c.reduce((s,r)=>s+r.n,0);
  const fn=[["Комментке лид",x.commented||0,"var(--info)"],["Жауап берді",x.hot||0,"var(--warn)"],["WhatsApp басу",c30,"var(--ok)"]],fm=Math.max(1,...fn.map(f=>f[1])),st=(x.study||[]).find(s=>s.summary);
  const bio=location.origin+"/wa?s=bio";
  return `<div class=sec>WhatsApp өтімдері · ${esc(XA())}</div>
  <div class=card><div class=row style="gap:28px"><div><div class=bign data-n="${c7}">0</div><div class=when>7 күнде</div></div><div><div class=bign data-n="${c30}">0</div><div class=when>30 күнде</div></div></div>
    <div class=bars>${days.map(([d,n])=>`<div class="${n?"":"z"}" title="${dshort(d)}: ${n}" data-h="${Math.max(5,n/mx*100)}%" style="height:3px"></div>`).join("")}</div>
    <div class=bars-x><span>${dshort(days[0][0])}</span><span>бүгін</span></div></div>
  ${D.features.wa?`<div class=list><button class=li onclick="copyTxt('${esc(bio)}','Сілтеме көшірілді')">${tile("link","var(--ok)")}<div class=lt><b>Bio сілтемесі</b><span>${esc(bio)}</span></div><span class=rt>Көшіру</span></button></div>`:DEV?`<div class=list><div class=li>${tile("wa","var(--mu)")}<div class=lt><b>WhatsApp сілтемесі қосылмаған</b><span>WA_LINK айнымалысын орнатыңыз</span></div></div></div>`:""}
  <div class=sec>Конверсия · 30 күн</div>
  <div class=card>${fn.map(([n,v,cl],i)=>`<div style="${i?"margin-top:12px":""}"><div class=row><span style="font-size:14.5px">${n}</span><span class=sp></span><b>${v}</b></div><div class=track><i data-w="${v/fm*100}%" style="background:${cl}"></i></div></div>`).join("")}
  ${st?`<div style="margin-top:16px;padding-top:12px;border-top:1px solid var(--sep)"><div class=when>Соңғы зерттеу · ${dshort(st.day)}</div><div class=clamp3 style="font-size:14px;margin-top:4px">${esc(st.summary)}</div><a href="#" style="display:inline-block;margin-top:6px;font-size:14px;font-weight:600" onclick="cSub='study';localStorage.sw_csub='study';go('content');return false">Үйрену бөлімі →</a></div>`:""}</div>`;
}
function hx(){
  const x=X(),t=x.token||{},tc=x.token_caps||{},ks=x.api_search_status||{},f=D.features,left=t.expires?Math.round((t.expires-D.now)/86400):null,td=today();
  const tok=!f.secret?"App Secret жоқ":left!=null?`Токен ${left} күннен кейін бітеді`:"Токен белсенді";
  const cap=tc.ok===true?`@${esc(tc.username||"")} ✓`:tc.ok===false?`⚠ ${esc(String(tc.error||"").slice(0,70))}`:"";
  const privUrl=location.origin+"/privacy";
  const kwarn=ks.state==="blocked_403"?`<div class="alert bad" style="cursor:default">${tile("alert")}<div class=sp><b>Meta API іздеу 403</b><span>${esc(ks.detail||"")}</span></div></div>`:ks.state==="own_only"?`<div class="alert warn" style="cursor:default">${tile("alert")}<div class=sp><b>Іздеу шектеулі (Standard Access)</b><span>${esc(ks.detail||"")}</span></div></div>`:"";
  const bud=(x.budget||[]).filter(b=>b.day===td),used=w=>bud.filter(b=>b.who===w).reduce((s,b)=>s+b.n,0),week=(x.budget||[]).reduce((s,b)=>s+b.n,0);
  const L=[["Ұзақ мерзімді токен",f.secret,"THREADS_APP_SECRET"],["Telegram бот",f.tg,"TG_BOT_TOKEN + TG_CHAT_ID"],["WhatsApp санағы",f.wa,"WA_LINK"],["Посттағы сурет",+f.img_ratio>0&&f.public,"IMG_RATIO = "+f.img_ratio],["Зерттеу сағаттары",f.study,f.study_hours.split(",").map(h=>h.trim()+":00").join(" · ")],["Outreach",f.outreach&&ks.state!=="blocked_403",ks.state==="blocked_403"?"403: токенде рұқсат жоқ":"10:00–22:00"],["Пост жиілігі",true,"күніне 4–6 · 08:30–23:45"],["Карусель",f.carousel,"күн сайын · 10:00–22:40"]];
  const bad=left!=null&&left<7;
  return `<div class=list><div class=li>${tile("key",bad||!f.secret?"var(--bad)":"var(--ok)")}<div class=lt><b>${esc(tok)}</b><span>${t.err?esc(t.err.slice(0,140)):"Threads API токені"}${cap?" · "+cap:""}</span></div><span class="pill ${bad||!f.secret?"lost":"won"}">${left!=null?left+" күн":f.secret?"OK":"жоқ"}</span></div></div>${kwarn}
  <div class=sec>Мүмкіндіктер · ${esc(XA())}</div>
  <div class=list>${L.map(([n,on,e])=>`<div class=li><div class=lt><b>${n}</b><span>${esc(e)}</span></div><span class="sw ${on?"on":"off"}">${on?"қосулы":"өшірулі"}</span></div>`).join("")}</div>
  <div class=card><div class=when>Іздеу лимиті бүгін</div><div class=row style="margin-top:6px;gap:18px;font-size:14.5px"><span>зерттеу <b>${used("study")}/${f.kw.study}</b></span><span>outreach <b>${used("outreach")}/${f.kw.outreach}</b></span><span>7 күн <b>${week}/${f.kw.week}</b></span></div></div>
  <div class=sec>Meta Privacy Policy</div>
  <div class=list><button class=li onclick="copyTxt('${esc(privUrl)}','Көшірілді')">${tile("link","var(--info)")}<div class=lt><b>Сілтемені көшіру</b><span>${esc(privUrl)}</span></div><span class=chev>${ic("chev")}</span></button><a class=li href="/privacy" target=_blank>${tile("ext","var(--mu)")}<div class=lt><b>Ашу</b></div><span class=chev>${ic("chev")}</span></a></div>`;
}
const planHead=x=>{const p=x.plan||{},d=p.days||[];return `<div class=row style="flex-wrap:nowrap"><div class=sp style="min-width:0"><h3 style="margin:0">${d.length?`${dshort(d[0].date)} – ${dshort(d[d.length-1].date)}`:"Жоспар жоқ"}</h3><div class=when>${d.length} күн · күнді басып өңдеңіз</div></div>${x.replan?`<span class="pill contacted">жоспарлануда…</span>`:`<button class="btn sm ghost" onclick="openReplanSheet()">Қайта жоспарлау</button>`}</div>`};
const ideaRow=(i,fm,done)=>`<div class=idea data-angle="${esc(i.angle||"")}"><select onchange="EDIT=true">${[...new Set([...fm,i.format].filter(Boolean))].map(f=>`<option ${f===i.format?"selected":""}>${esc(f)}</option>`).join("")}</select><input value="${esc(i.topic||"")}" placeholder="тақырып…" oninput="EDIT=true" style="${done?"text-decoration:line-through;color:var(--mu)":""}"><button class=x onclick="this.parentNode.remove();EDIT=true">×</button></div>`;
function dayEditor(p,date){const d=(p.days||[]).find(y=>y.date===date);if(!d)return"";const isT=p.today&&p.today.date===date,ideas=(isT?p.today.ideas:d.ideas)||[],used=isT?(p.today.used||[]):[],posted=d.posted||[],pt=posted.map(y=>y.topic),fm=D.features.formats.length?D.features.formats:[...new Set(ideas.map(i=>i.format))],dd=new Date(date+"T00:00:00Z");
  return `<div class=card id=dayed><div class=row><h3 style="margin:0">${dshort(date)} · ${WD[(dd.getUTCDay()+6)%7]}</h3><span class=sp></span><button class="btn sm ghost" onclick="sel=null;EDIT=false;render(false)">Жабу</button></div>
  <div class=when style="margin:10px 0 4px">Күн тақырыбы</div><input id=dth value="${esc(d.theme||"")}" oninput="EDIT=true">
  <div class=when style="margin:12px 0 6px">Идеялар</div><div id=ideas>${ideas.map((i,k)=>ideaRow(i,fm,used.includes(k)||pt.includes(i.topic))).join("")}</div>
  <div class=row><button class="btn sm ghost" onclick="addIdea()">${ic("plus",15)} идея</button><span class=sp></span><button class="btn sm ink" onclick="saveDay('${date}')">Сақтау</button></div>
  ${posted.length?`<div style="margin-top:14px;padding-top:10px;border-top:1px solid var(--sep)"><div class=when style="margin-bottom:4px">Жарияланды</div>${posted.map(y=>`<div style="font-size:13.5px">✓ ${esc(y.kind)} · ${esc(y.topic)} <span class=when>${dt(y.ts)}</span></div>`).join("")}</div>`:""}</div>`}
function addIdea(){$("ideas").insertAdjacentHTML("beforeend",ideaRow({format:D.features.formats[0]||"",topic:""},D.features.formats,false));EDIT=true}
function saveDay(date){const ideas=[...document.querySelectorAll("#ideas .idea")].map(r=>({format:r.querySelector("select").value,topic:r.querySelector("input").value,angle:r.dataset.angle||""}));EDIT=false;post('/api/plan',{acct:XA(),op:'edit',date,theme:$("dth").value,ideas},"Жоспар сақталды")}
function pickDay(d){hap();sel=sel===d?null:d;EDIT=false;render(false);setTimeout(()=>{const e=$("dayed");e&&e.scrollIntoView({behavior:"smooth",block:"start"})},60)}
function openReplanSheet(){
  openDrawer(`<h3>30 күндік жоспарды жаңарту</h3><p class=when style="margin:0 0 16px">@${esc(XA())} үшін жаңа айлық жоспар 5–10 минутта дайын болады.</p><div class=stack><button class="btn ink wide" onclick="closeDrawer();post('/api/plan',{acct:XA(),op:'replan'},'Сұралды')">Иә, жаңарту</button><button class="btn ghost wide" onclick="closeDrawer()">Болдырмау</button></div>`);
}
function openRateSheet(kind,a,id){
  const presets=["Тым ИИ-стиль","Тақырыптан ауытқыды","Тым ұзақ","Дерегі бұрыс"];
  openDrawer(`<h3>Неге ұнамады?</h3><p class=when style="margin:0 0 12px">Агент келесі жолы осы ескертуді ескереді</p>
  <div class="chips wrap" style="margin-bottom:12px">${presets.map(p=>`<button class=chip onclick="$('rsNote').value='${p}';hap()">${p}</button>`).join("")}</div>
  <textarea id=rsNote placeholder="Өз ескертпеңіз (міндетті емес)…" style="min-height:70px"></textarea>
  <div class=duo><button class="btn ghost" onclick="closeDrawer()">Жабу</button><button class="btn no" onclick="submitBad('${kind}','${esc(a)}','${esc(id)}')">Сақтау</button></div>`);
}
function submitBad(kind,a,id){
  const note=($("rsNote")?$("rsNote").value:"").trim();
  closeDrawer();
  post(kind==="post"?"/api/post_rate":"/api/rate",{acct:a,id,rating:-1,note},"Агент ескереді");
}
function kbEdit(id){const k=(X().knowledge||[]).find(e=>e.id===id),el=$("kb"+id).querySelector(".kbt");EDIT=true;
  el.innerHTML=`<textarea id=ke${id}>${esc(k.text)}</textarea><div class=row style="margin-top:8px;flex-wrap:nowrap"><select id=kk${id} style="flex:1">${Object.entries(KN).map(([v,n])=>`<option value="${v}" ${v===k.kind?"selected":""}>${n}</option>`).join("")}</select><input id=kw${id} type=number step=0.1 min=0 max=5 value="${k.weight||1}" style="width:76px" title="салмақ"></div><div class=duo><button class="btn ghost" onclick="EDIT=false;render(false)">Жабу</button><button class="btn ink" onclick="EDIT=false;post('/api/knowledge',{acct:XA(),op:'edit',id:${id},text:$('ke${id}').value,kind:$('kk${id}').value,weight:$('kw${id}').value})">Сақтау</button></div>`}
function kbAdd(){const t=$("nt").value.trim();if(!t)return toast("Мәтін жазыңыз");EDIT=false;post('/api/knowledge',{acct:XA(),op:'add',kind:$("nk").value,text:t},"Білім қосылды")}
function addComp(u){const fromBtn=!!u;u=u||$("cu").value;if(!u.trim())return toast("Username жазыңыз");post('/api/competitor',{acct:XA(),op:'add',username:u,note:fromBtn?"іздеуден":$("cn").value},"Қосылды")}
const sessCard=s=>{let I2=[];try{I2=JSON.parse(s.insights||"[]")}catch(e){}return `<div class=card><div class=row><b style="font-size:15px">${dshort(s.day)} · ${SN[s.slot]||"қолмен"}</b><span class="pill ${s.status==="done"?"won":s.status==="error"&&DEV?"lost":"contacted"}">${{done:"дайын",collecting:"жиналуда",analysing:"талдауда",error:DEV?"қате":"кейінге қалды"}[s.status]||esc(s.status)}</span><span class=sp></span><span class=when>${DEV?s.queries+" іздеу · ":""}${s.collected||0} пост қаралды</span></div>
  ${s.summary?`<div style="font-size:14px;margin-top:8px;white-space:pre-wrap">${esc(s.summary)}</div>`:""}${I2.map(i=>`<div class=ins><span class="pill k-${esc(i.kind)}">${i.kind==="trend"?"тренд":"инсайт"}</span><span>${esc(i.text)}</span></div>`).join("")}</div>`};

function setLead(a,pid,stage){const n=document.querySelector(`.note[data-acct="${CSS.escape(a)}"][data-pid="${CSS.escape(pid)}"]`);post('/api/lead',{acct:a,post_id:pid,stage,note:n?n.value:""},"Статус: "+ST[stage])}
function setNote(e){post('/api/lead',{acct:e.dataset.acct,post_id:e.dataset.pid,stage:e.dataset.stage,note:e.value},"Сақталды")}
async function diagSearch(){const r=await (await fetch('/api/diag_search',{method:"POST",headers:apiHdr(),body:JSON.stringify({acct:XA(),q:"эссе"})})).json();$("diagr").textContent=r.ok?`«${r.q}»: ${r.raw} нәтиже, ${r.others} бөгде, ${r.own} өзіміздікі`:("Қате: "+r.error);toast("Тексерілді")}
async function importTrend(){const text=($("ittxt").value||"").trim();if(text.length<10)return toast("Мәтінді толық енгізіңіз");EDIT=false;await post('/api/import_trend',{acct:$("ita").value,author:$("itau").value,tag:$("ittag").value,text,why:$("itwhy").value,likes:$("itlk").value||0},"Тренд қосылды");$("ittxt").value="";$("itwhy").value="";$("itau").value="";$("ittag").value="";$("itlk").value=""}

function render(anim){
  applyBrandSkin();
  const pend=D.approvals.filter(a=>a.status==="pending").length,errs=D.events.filter(e=>e.level==="error").length;
  $("pageTitle").textContent=(MAIN_TABS.find(t=>t[0]===tab)||MAIN_TABS[0])[1];
  $("miniTitle").textContent=$("pageTitle").textContent+(ac!=="all"?" · "+bc(ac).short:"");
  $("sbar").style.display=tab==="overview"||tab==="office"||(tab==="system"&&!DEV)?"none":"";
  $("accts").innerHTML=["all",...D.accounts].map(a=>{const c=bc(a);return `<button class="acc-b ${ac===a?"on":""}" onclick="setAcct('${esc(a)}')"><span class=ring><span style="background:${c.bg};color:${c.fg}">${esc(c.mark)}${face(a)}</span></span><em>${esc(c.short)}</em></button>`}).join("");
  $("nav").innerHTML=MAIN_TABS.map(([k,n])=>`<button class="${tab===k?"on":""}" onclick="go('${k}')">${ic(k,24)}<span>${n}</span>${k==="leads"&&pend?`<span class=badge>${pend}</span>`:k==="system"&&errs&&DEV?`<span class=badge>${errs}</span>`:""}</button>`).join("");
  $("s").oninput=()=>render(false);
  const ae=document.activeElement,keep=ae&&ae.id&&$("m").contains(ae)?ae.id:null;
  $("m").innerHTML=(V[tab]||V.overview)();
  if(anim){const mm=$("m");mm.classList.remove("swap");void mm.offsetWidth;mm.classList.add("swap")}
  const items=$("m").querySelectorAll(".hero,.alert,.kpi,.card,.list,.empty,.sec,.seg,.chips");
  if(anim)items.forEach((e,i)=>{e.classList.add("in");e.style.animationDelay=Math.min(i,10)*28+"ms"});
  requestAnimationFrame(()=>{
    $("m").querySelectorAll(".track i,.sbar i").forEach(e=>e.style.width=e.dataset.w);
    $("m").querySelectorAll("[data-h]").forEach(e=>e.style.height=e.dataset.h);
    $("m").querySelectorAll("[data-n]").forEach(e=>{
      const n=+e.dataset.n;if(!anim){e.textContent=n.toLocaleString("ru");return}
      const t0=performance.now();const f=tm=>{const p=Math.min(1,(tm-t0)/600),v=Math.round(n*(1-Math.pow(1-p,3)));e.textContent=v.toLocaleString("ru");if(p<1)requestAnimationFrame(f)};requestAnimationFrame(f);
    });
  });
  if(keep&&$(keep))$(keep).focus();
}

addEventListener("scroll",()=>{const on=scrollY>46;const b=$("miniBar");if(b&&b.classList.contains("on")!==on)b.classList.toggle("on",on)},{passive:true});
load(true);
setInterval(()=>{const a=document.activeElement;if(!EDIT&&!$("sheetBg").classList.contains("on")&&(!a||!["TEXTAREA","INPUT","SELECT"].includes(a.tagName)))load(false)},30000);
</script></body></html>
"""
