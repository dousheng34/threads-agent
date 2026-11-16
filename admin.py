"""Admin panel: lead base, approval queue, reply ratings, stats, health. Reads every DATA/agent_*.db (all accounts on this volume)."""
import os, sys, re, json, glob, time, sqlite3, base64, hmac, csv, io, threading, datetime, subprocess, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from urllib.request import Request as _UrlReq, urlopen as _UrlOpen
import accounts as acct_profiles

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
    return x

def collect():
    out = {"accounts": accounts(), "leads": [], "approvals": [], "replies": [], "posts": [], "events": [], "now": int(time.time()),
           "main": main_acct(), "features": features(), "x": {}}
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
    """👍 -> high-weight example in the knowledge base, 👎 -> antiexample (system prompt: «ОСЫЛАЙ ЖАЗБА»). Re-rating replaces the old entry."""
    run(a, "UPDATE knowledge SET active=0 WHERE source IN (?, ?)", ("owner 👍 " + key, "owner 👎 " + key))
    if rating > 0:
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

def _tg_valid_init_data(init_data):
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    if not tok or not init_data:
        return False
    try:
        pairs = {k: v[-1] for k, v in parse_qs(init_data, keep_blank_values=True).items() if v}
        h = pairs.pop("hash", "")
        if not h or int(time.time()) - int(pairs.get("auth_date") or 0) > 86400:
            return False
        data_check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", tok.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, h):
            return False
        expected_chat = os.environ.get("TG_CHAT_ID", "").strip()
        if expected_chat:
            uid = str(json.loads(pairs.get("user") or "{}").get("id") or "")
            if uid != expected_chat:
                return False
        return True
    except Exception:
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
            self._send(200, json.dumps({"ok": True, "accounts": accounts(), "ts": int(time.time())}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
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
        m = re.fullmatch(r"/img/([0-9a-f]{6,40})\.png", p)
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
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            if not PASSWORD:
                self.send_response(503); self.end_headers(); self.wfile.write(b"ADMIN_PASSWORD is not set"); return
            body = PAGE.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers()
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

def _tg_api(tok, method, payload=None, timeout=15):
    try:
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = _UrlReq(f"https://api.telegram.org/bot{tok}/{method}", data=data,
                      headers={"Content-Type": "application/json; charset=utf-8"})
        with _UrlOpen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}

def _tg_app_markup(rows=None):
    kb = list(rows or [])
    url = _tg_public_url()
    if url.startswith("https://"):
        kb.append([{"text": "📱 Админка (Mini App)", "web_app": {"url": url}, "style": "primary"}])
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

def tg_handle_update(upd, tok, chat_id):
    if not isinstance(upd, dict):
        return
    cq = upd.get("callback_query")
    if cq:
        msg = cq.get("message") or {}
        if str((msg.get("chat") or {}).get("id", "")) != str(chat_id):
            return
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
    if not msg or str((msg.get("chat") or {}).get("id", "")) != str(chat_id):
        return
    txt_in = (msg.get("text") or "").strip()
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
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[{"text": "❌ Бас тарту", "callback_data": f"phact:rm::{key_p}"}]]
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
    elif cmd:
        payload = {"chat_id": chat_id, "text": "Командалар: /status, /pending, /trends, /evolve — немесе фото/Threads сілтеме жіберіңіз"}
        mk = _tg_status_markup("all")
        if mk:
            payload["reply_markup"] = mk
        _tg_api(tok, "sendMessage", payload)

def _tg_setup_bot(tok):
    _tg_api(tok, "setMyCommands", {"commands": [
        {"command": "status", "description": "Интерактивті аккаунт панелі"},
        {"command": "pending", "description": "Бекіту күтіп тұрған комменттер"},
        {"command": "trends", "description": "Соңғы трендтер мен инсайттар"},
        {"command": "evolve", "description": "Апталық өсу анализін қосу"},
        {"command": "widget", "description": "Bot API 10.4 HTML-виджеті"},
        {"command": "start", "description": "Негізгі мәзір және админка"},
    ]})
    url = _tg_public_url()
    if url.startswith("https://"):
        _tg_api(tok, "setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Админка", "web_app": {"url": url}}})

def _tg_bot_loop():
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not chat_id:
        return
    _tg_setup_bot(tok)
    offset = 0
    first_poll = True
    while True:
        try:
            res = _tg_api(tok, "getUpdates", {"offset": offset, "timeout": 20, "allowed_updates": ["message", "callback_query"]}, timeout=25)
            upds = res.get("result") or []
            if first_poll and len(upds) > 1:
                # On cold start, avoid replying twice to multiple queued /start taps
                offset = upds[-1]["update_id"] + 1
                upds = [upds[-1]]
            first_poll = False
            for u in upds:
                offset = max(offset, int(u.get("update_id", 0)) + 1)
                tg_handle_update(u, tok, chat_id)
        except Exception:
            time.sleep(5)
        time.sleep(1)

def start():
    if not PASSWORD:
        print("admin disabled: ADMIN_PASSWORD not set", flush=True); return
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if os.environ.get("ADMIN_NO_TG_POLL", "0") != "1" and os.environ.get("TG_BOT_TOKEN", "").strip() and os.environ.get("TG_CHAT_ID", "").strip():
        threading.Thread(target=_tg_bot_loop, daemon=True).start()
    print("admin panel on port", port, flush=True)

PAGE = r"""<!doctype html><html lang="kk" data-theme="dark" data-brand="all"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Threads Studio</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{
  --bg:#000000;--bg2:#0d0d10;
  --surf:rgba(20,22,28,.64);--surf-hi:rgba(28,31,40,.84);--surf-sub:rgba(255,255,255,.045);
  --border:rgba(255,255,255,.11);--spec:rgba(255,255,255,.18);--line:rgba(255,255,255,.08);
  --ink:#f5f6f8;--ink2:#c7ccd6;--mu:#848c9c;
  --acc:#f5f6f8;--acc-ink:#090a0d;--acc-soft:rgba(245,246,248,.12);
  --ok:#32d74b;--ok-soft:rgba(50,215,75,.15);
  --warn:#ff9f0a;--warn-soft:rgba(255,159,10,.15);
  --info:#64d2ff;--info-soft:rgba(100,210,255,.15);
  --bad:#ff453a;--bad-soft:rgba(255,69,58,.15);
  --glow1:rgba(255,255,255,.06);--glow2:rgba(180,190,210,.05);
  --sh:inset 0 1px 0 var(--spec),0 14px 34px rgba(0,0,0,.38);
  --sh-dock:inset 0 1px 0 rgba(255,255,255,.22),0 20px 44px rgba(0,0,0,.55);
  --font-ui:-apple-system,BlinkMacSystemFont,"SF Pro Text","Inter","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --font-head:-apple-system,BlinkMacSystemFont,"SF Pro Display","Inter","Segoe UI",Roboto,"Helvetica Neue",sans-serif;
  --font-num:ui-rounded,"SF Pro Rounded",-apple-system,BlinkMacSystemFont,"SF Pro Display",Roboto,sans-serif;
  --font-mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  --r:22px;--r-sm:14px
}
html[data-theme="light"]{
  --bg:#f2f2f7;--bg2:#e5e5ea;
  --surf:rgba(255,255,255,.76);--surf-hi:rgba(255,255,255,.94);--surf-sub:rgba(15,20,30,.04);
  --border:rgba(15,20,30,.09);--spec:rgba(255,255,255,.98);--line:rgba(15,20,30,.075);
  --ink:#101216;--ink2:#363c48;--mu:#687082;
  --acc:#111318;--acc-ink:#ffffff;--acc-soft:rgba(17,19,24,.09);
  --ok:#248a3d;--ok-soft:rgba(36,138,61,.12);
  --warn:#b25000;--warn-soft:rgba(178,80,0,.12);
  --info:#0071a4;--info-soft:rgba(0,113,164,.12);
  --bad:#d70015;--bad-soft:rgba(215,0,21,.11);
  --glow1:rgba(16,18,22,.05);--glow2:rgba(16,18,22,.03);
  --sh:inset 0 1px 0 var(--spec),0 10px 26px rgba(16,18,22,.07);
  --sh-dock:inset 0 1px 0 rgba(255,255,255,.98),0 14px 36px rgba(16,18,22,.14)
}

/* Per-account palettes, sampled from each account's real Threads / Instagram avatar */
html[data-brand="studentswork.kz"]{
  --bg:#06100b;--bg2:#0e1a14;
  --acc:#4cc35a;--acc-ink:#03110a;--acc-soft:rgba(76,195,90,.17);
  --glow1:rgba(76,195,90,.22);--glow2:rgba(38,78,140,.2);
}
html[data-brand="studentswork.kz"][data-theme="light"]{
  --bg:#eff5f1;--bg2:#e2ece5;
  --acc:#1f7a35;--acc-ink:#ffffff;--acc-soft:rgba(31,122,53,.11);
  --glow1:rgba(76,195,90,.2);--glow2:rgba(31,60,102,.1);
}
html[data-brand="esse.slaid.kz"]{
  --bg:#03110f;--bg2:#0a1d1a;
  --acc:#17b8a0;--acc-ink:#02110e;--acc-soft:rgba(23,184,160,.17);
  --glow1:rgba(23,184,160,.24);--glow2:rgba(120,70,60,.14);
}
html[data-brand="esse.slaid.kz"][data-theme="light"]{
  --bg:#edf6f4;--bg2:#ddeeea;
  --acc:#0a8574;--acc-ink:#ffffff;--acc-soft:rgba(10,133,116,.11);
  --glow1:rgba(23,184,160,.2);--glow2:rgba(100,89,75,.08);
}
html[data-brand="pedagog_mektebi"]{
  --bg:#0f0b07;--bg2:#1a140e;
  --acc:#f39021;--acc-ink:#140b02;--acc-soft:rgba(243,144,33,.17);
  --glow1:rgba(243,144,33,.22);--glow2:rgba(221,179,121,.1);
  --font-head:ui-serif,"New York","Iowan Old Style",Georgia,serif;
}
html[data-brand="pedagog_mektebi"][data-theme="light"]{
  --bg:#f8f4ee;--bg2:#efe7db;
  --acc:#c4650a;--acc-ink:#ffffff;--acc-soft:rgba(196,101,10,.11);
  --glow1:rgba(243,144,33,.18);--glow2:rgba(127,88,60,.08);
  --font-head:ui-serif,"New York","Iowan Old Style",Georgia,serif;
}
html[data-brand="doushenggenshin"]{
  --bg:#0a1112;--bg2:#131c1d;
  --acc:#f3d9ae;--acc-ink:#1b2526;--acc-soft:rgba(243,217,174,.14);
  --glow1:rgba(90,115,115,.3);--glow2:rgba(243,217,174,.12);
  --font-head:ui-serif,"New York","Iowan Old Style",Georgia,serif;
}
html[data-brand="doushenggenshin"][data-theme="light"]{
  --bg:#f8f0e2;--bg2:#efe3cd;
  --acc:#4d6a6a;--acc-ink:#ffffff;--acc-soft:rgba(77,106,106,.12);
  --glow1:rgba(90,115,115,.16);--glow2:rgba(243,217,174,.35);
  --font-head:ui-serif,"New York","Iowan Old Style",Georgia,serif;
}

*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;min-height:100dvh;scroll-behavior:smooth}
body{
  background:var(--bg);color:var(--ink);
  font:15px/1.47 var(--font-ui);letter-spacing:-.012em;
  -webkit-font-smoothing:antialiased;overflow-x:hidden;
  transition:background .42s cubic-bezier(.22,1,.36,1),color .25s ease
}

/* Backdrop: the account's real avatar, blurred into a soft colour field (Apple Music style), crossfades on switch */
.scene{position:fixed;inset:0;pointer-events:none;z-index:0;overflow:hidden;background:var(--bg);transition:background .42s ease}
.scene-art{
  position:absolute;left:-20%;right:-20%;top:-18%;height:78vh;min-height:520px;
  display:grid;grid-template-columns:repeat(var(--n,1),1fr);
  filter:blur(64px) saturate(1.7);opacity:.62;transform:translateZ(0);
  transition:opacity .5s ease;animation:artDrift 34s ease-in-out infinite alternate
}
html[data-theme="light"] .scene-art{opacity:.42;filter:blur(64px) saturate(1.35)}
.scene-art.fade{opacity:0!important}
.scene-art img{width:100%;height:100%;object-fit:cover}
.scene-sweep{
  position:absolute;width:560px;height:560px;left:-160px;top:30vh;border-radius:50%;
  background:radial-gradient(circle,var(--glow1) 0%,transparent 68%);
  filter:blur(50px);animation:driftA 22s ease-in-out infinite alternate
}
.scene-sweep.b{
  left:auto;right:-180px;top:auto;bottom:-160px;width:520px;height:520px;
  background:radial-gradient(circle,var(--glow2) 0%,transparent 70%);
  animation-name:driftB;animation-duration:27s
}
.scene-veil{position:absolute;inset:0;background:linear-gradient(180deg,transparent 0,color-mix(in srgb,var(--bg) 55%,transparent) 26vh,var(--bg) 62vh)}
.scene-grain{
  position:absolute;inset:0;opacity:.035;mix-blend-mode:overlay;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='180' height='180' filter='url(%23n)'/%3E%3C/svg%3E")
}
@keyframes artDrift{to{transform:translate3d(-3%,2%,0) scale(1.08)}}
@keyframes driftA{to{transform:translate3d(44px,28px,0) scale(1.08)}}
@keyframes driftB{to{transform:translate3d(-38px,-32px,0) scale(1.06)}}
@media(prefers-reduced-motion:reduce){.scene-sweep,.scene-art{animation:none}}

/* Real avatars: circular, Instagram-style ring in the account colour, letter shown only until the photo loads */
.ava{position:relative;display:inline-grid;place-items:center;flex:none;border-radius:50%;overflow:hidden;
  background:var(--avc,var(--surf-sub));color:#fff;font:700 15px/1 var(--font-ui)}
.ava img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity .35s ease}
.ava img.ok{opacity:1}
.ring{padding:2px;border-radius:50%;background:conic-gradient(from 200deg,var(--acc),color-mix(in srgb,var(--acc) 40%,#fff),var(--acc));display:inline-grid;flex:none}
.ring>.ava{box-shadow:0 0 0 2px var(--bg)}
.stack{display:inline-flex;flex:none}
.stack .ava{box-shadow:0 0 0 2px var(--bg)}
.stack .ava+.ava{margin-left:-9px}

.shell{position:relative;z-index:1;max-width:1160px;margin:0 auto;padding:12px 16px calc(104px + env(safe-area-inset-bottom))}

/* Top iOS Studio Bar */
.topbar{
  position:sticky;top:10px;z-index:35;
  display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  padding:9px 12px;border-radius:24px;margin-bottom:16px;
  background:var(--surf);backdrop-filter:blur(30px) saturate(180%);-webkit-backdrop-filter:blur(30px) saturate(180%);
  border:1px solid var(--border);box-shadow:var(--sh)
}
.brand-box{display:flex;align-items:center;gap:10px;min-width:0}
.logo{display:inline-flex;align-items:center;flex:none;transition:transform .25s cubic-bezier(.34,1.56,.64,1)}
.logo:active{transform:scale(.92)}
.btxt b{display:block;font-size:14.5px;font-weight:700;letter-spacing:-.2px;line-height:1.15}
.btxt span{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;color:var(--mu);font-family:var(--font-num)}
.dot{width:6.5px;height:6.5px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 0 rgba(50,215,75,.55);animation:pulse 2.4s infinite}
@keyframes pulse{70%{box-shadow:0 0 0 6px rgba(50,215,75,0)}100%{box-shadow:0 0 0 0 rgba(50,215,75,0)}}

.acct-pills{
  display:flex;gap:4px;padding:3.5px;border-radius:999px;
  background:var(--surf-sub);border:1px solid var(--line);
  overflow-x:auto;scrollbar-width:none;max-width:100%
}
.acct-pills::-webkit-scrollbar{display:none}
.acct-pills button{
  all:unset;cursor:pointer;padding:6px 12px;border-radius:999px;font-size:12.5px;font-weight:600;
  color:var(--mu);white-space:nowrap;display:inline-flex;align-items:center;gap:6px;
  transition:all .22s cubic-bezier(.22,1,.36,1)
}
.acct-pills button{padding:4px 12px 4px 4px}
.acct-pills button .ava,.acct-pills button .stack{transition:transform .25s cubic-bezier(.34,1.56,.64,1)}
.acct-pills button.on .ava{box-shadow:0 0 0 2px var(--acc-ink)}
.acct-pills button:active .ava{transform:scale(.9)}
.acct-pills button:hover{color:var(--ink)}
.acct-pills button.on{background:var(--acc);color:var(--acc-ink);box-shadow:0 4px 12px var(--acc-soft)}
.sp{flex:1}
.ctrl{display:flex;align-items:center;gap:6px}
.search{position:relative}
.search input{
  width:168px;padding:7px 12px 7px 32px;border-radius:999px;font-size:13px;
  background:var(--surf-sub);border:1px solid var(--line);color:var(--ink)
}
.search svg{position:absolute;left:10px;top:50%;transform:translateY(-50%);width:15px;height:15px;color:var(--mu);pointer-events:none}

/* Instagram/Threads Studio Profile Hero Banner */
.hero-studio{
  position:relative;overflow:hidden;
  padding:20px 22px;border-radius:26px;margin-bottom:16px;
  background:linear-gradient(145deg,var(--acc-soft),var(--surf) 58%);
  backdrop-filter:blur(28px) saturate(175%);-webkit-backdrop-filter:blur(28px) saturate(175%);
  border:1px solid var(--border);box-shadow:var(--sh);
  display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap
}
.hero-left{display:flex;align-items:center;gap:15px;min-width:0;flex:1 1 280px}
.hero-av{flex:none;filter:drop-shadow(0 10px 22px var(--acc-soft))}
.hero-av .ring{padding:3px}
.hero-av .stack .ava+.ava{margin-left:-16px}
.hero-meta{min-width:0}
.hero-kicker{font:600 11px/1 var(--font-num);letter-spacing:.7px;text-transform:uppercase;color:var(--acc);margin-bottom:4px}
.hero-name{margin:0;font:700 24px/1.1 var(--font-head);letter-spacing:-.4px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hero-aud{color:var(--ink2);font-size:13px;margin-top:4px;max-width:520px;line-height:1.4}
.hero-stats{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.hs{padding-left:14px;border-left:1px solid var(--line)}
.hs b{display:block;font:700 20px/1.05 var(--font-num);font-variant-numeric:tabular-nums}
.hs span{font-size:11.5px;color:var(--mu)}

/* Sub-Nav Segmented Control (Apple UISegmentedControl) & Filter Chips */
.segbar{
  display:inline-flex;align-items:center;gap:4px;padding:4px;border-radius:16px;margin-bottom:14px;
  background:var(--surf);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
  border:1px solid var(--border);max-width:100%;overflow-x:auto;scrollbar-width:none
}
.segbar::-webkit-scrollbar{display:none}
.segbar button{
  all:unset;cursor:pointer;padding:7px 14px;border-radius:12px;font-size:13px;font-weight:600;
  color:var(--mu);white-space:nowrap;display:inline-flex;align-items:center;gap:6px;
  transition:all .2s cubic-bezier(.22,1,.36,1)
}
.segbar button:hover{color:var(--ink)}
.segbar button.on{background:var(--acc);color:var(--acc-ink);box-shadow:0 4px 12px var(--acc-soft)}
.segbar .badge{
  padding:1px 6px;border-radius:999px;font:700 10.5px/1.3 var(--font-num);
  background:var(--bad);color:#fff
}
.segbar button.on .badge{background:rgba(0,0,0,.22);color:var(--acc-ink)}

.fchips{display:flex;align-items:center;gap:7px;overflow-x:auto;scrollbar-width:none;padding:2px 0 14px}
.fchips::-webkit-scrollbar{display:none}
.fchip{
  all:unset;cursor:pointer;padding:6px 13px;border-radius:999px;font-size:12.5px;font-weight:600;
  background:var(--surf);border:1px solid var(--border);color:var(--ink2);white-space:nowrap;
  transition:all .18s cubic-bezier(.22,1,.36,1)
}
.fchip:active{transform:scale(.96)}
.fchip.on{background:var(--acc);color:var(--acc-ink);border-color:transparent}

/* Inputs & Buttons */
select,input,textarea{
  font:inherit;color:var(--ink);background:var(--surf-sub);
  border:1px solid var(--line);border-radius:var(--r-sm);padding:9px 12px;outline:none;
  transition:border-color .2s,box-shadow .2s,background .2s
}
textarea{width:100%;min-height:80px;resize:vertical}
input:focus,textarea:focus,select:focus{border-color:var(--acc);box-shadow:0 0 0 3px var(--acc-soft);background:var(--surf-hi)}
select option{background:var(--bg2);color:var(--ink)}

.btn{
  all:unset;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:6px;
  padding:8px 14px;border-radius:999px;font-size:13px;font-weight:600;white-space:nowrap;
  transition:transform .16s cubic-bezier(.22,1,.36,1),box-shadow .2s,background .2s,opacity .2s
}
.btn:active{transform:scale(.95)}
.btn.ink{background:var(--acc);color:var(--acc-ink);box-shadow:0 6px 18px var(--acc-soft)}
.btn.ink:hover{opacity:.92}
.btn.ghost{background:var(--surf-sub);border:1px solid var(--border);color:var(--ink)}
.btn.ghost:hover{background:var(--surf-hi)}
.btn.ok{background:var(--ok);color:#fff;box-shadow:0 6px 14px var(--ok-soft)}
.btn.no{background:var(--bad-soft);color:var(--bad);border:1px solid rgba(255,69,58,.24)}
.btn.icon{width:35px;height:35px;padding:0;border-radius:50%}

/* Editorial Glass Sheets & KPI Grid */
.sheet{
  background:var(--surf);
  backdrop-filter:blur(26px) saturate(175%);-webkit-backdrop-filter:blur(26px) saturate(175%);
  border:1px solid var(--border);border-radius:var(--r);padding:18px 20px;margin-bottom:12px;
  box-shadow:var(--sh)
}
.sheet h3{margin:0 0 12px;font-size:15.5px;font-weight:700;letter-spacing:-.2px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:11px;margin-bottom:14px}
.kpi{
  background:var(--surf);backdrop-filter:blur(22px) saturate(175%);-webkit-backdrop-filter:blur(22px) saturate(175%);
  border:1px solid var(--border);border-radius:20px;padding:15px 17px;box-shadow:var(--sh)
}
.kpi.hero{background:linear-gradient(155deg,var(--acc-soft),var(--surf) 65%);border-color:var(--border)}
.kpi .tag{font:700 10.5px/1 var(--font-num);text-transform:uppercase;letter-spacing:.6px;color:var(--acc);margin-bottom:6px}
.kpi .n{font:700 30px/1.05 var(--font-num);font-variant-numeric:tabular-nums;letter-spacing:-1px}
.kpi .l{font-size:12px;color:var(--mu);margin-top:6px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.grid2{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}

.fun{display:grid;gap:10px}
.fun .r{display:grid;grid-template-columns:116px 1fr 38px;align-items:center;gap:10px;font-size:13px}
.track{height:8px;border-radius:999px;background:var(--line);overflow:hidden}
.track i{display:block;height:100%;width:0;border-radius:999px;transition:width .8s cubic-bezier(.22,1,.36,1)}
.fun b,.stat b,.bign{font-family:var(--font-num);font-variant-numeric:tabular-nums}
.bign{font-size:28px;font-weight:700;line-height:1}
.bars{display:flex;align-items:flex-end;gap:5px;height:76px;padding-top:12px}
.bars div{
  flex:1;min-height:4px;border-radius:6px 6px 2px 2px;position:relative;
  background:var(--acc);opacity:.88;transition:height .75s cubic-bezier(.22,1,.36,1),opacity .2s
}
.bars div:hover::after{
  content:attr(data-t);position:absolute;bottom:calc(100% + 6px);left:50%;transform:translateX(-50%);
  padding:4px 8px;border-radius:8px;font-size:11px;white-space:nowrap;z-index:10;
  background:var(--bg2);color:var(--ink);border:1px solid var(--border)
}

/* Lead & Conversation Cards */
.lead{
  display:grid;grid-template-columns:40px 1fr;gap:13px;
  background:var(--surf);backdrop-filter:blur(26px) saturate(175%);-webkit-backdrop-filter:blur(26px) saturate(175%);
  border:1px solid var(--border);border-radius:var(--r);padding:16px 18px;margin-bottom:11px;box-shadow:var(--sh)
}
.av{width:40px;height:40px;font-size:15px}
.who{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.who b{font-size:14.5px}
.when{color:var(--mu);font-size:12px}
.pill,.chip{
  display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;
  font-size:11.5px;font-weight:600;background:var(--surf-sub);border:1px solid var(--line);color:var(--ink2)
}
.pill.new{background:var(--info-soft);color:var(--info)}
.pill.contacted{background:var(--warn-soft);color:var(--warn)}
.pill.won{background:var(--ok-soft);color:var(--ok)}
.pill.lost,.pill.k-anti{background:var(--bad-soft);color:var(--bad)}
.pill.k-case,.pill.k-example_post,.pill.k-example_reply{background:var(--ok-soft);color:var(--ok)}
.pill.k-trend,.pill.k-insight{background:var(--acc-soft);color:var(--acc)}
.quote{margin-top:8px;font-size:14.5px;line-height:1.55;color:var(--ink);white-space:pre-wrap;word-break:break-word}
.ours{
  margin-top:10px;padding:11px 14px;border-radius:16px 16px 16px 4px;
  background:var(--acc-soft);border:1px solid var(--border);font-size:14px;white-space:pre-wrap
}
.ours.hotb{background:var(--warn-soft);border-radius:16px 16px 4px 16px}
.lbl{display:block;font:700 10.5px/1 var(--font-num);text-transform:uppercase;letter-spacing:.5px;color:var(--acc);margin-bottom:4px}
.acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:12px}
.seg{display:inline-flex;flex-wrap:wrap;gap:3px;padding:3.5px;border-radius:999px;background:var(--surf-sub);border:1px solid var(--line)}
.seg button{all:unset;cursor:pointer;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;color:var(--mu);transition:.18s}
.seg button.on{background:var(--acc);color:var(--acc-ink)}
.note{flex:1;min-width:140px;padding:7px 12px;border-radius:999px;font-size:13px}
.lnk{color:var(--acc);text-decoration:none;font-weight:600;font-size:12.5px}
.lnk:hover{text-decoration:underline}
.stat{display:flex;gap:12px;flex-wrap:wrap;margin-top:10px;color:var(--mu);font-size:12.5px}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}

/* Calendar / Plan */
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:8px;margin-top:10px}
.wd{text-align:center;font-size:11.5px;font-weight:700;color:var(--mu);padding-bottom:4px}
.day{
  all:unset;cursor:pointer;display:flex;flex-direction:column;gap:5px;min-height:90px;padding:10px;
  border-radius:16px;background:var(--surf);border:1px solid var(--border);
  transition:transform .16s,border-color .2s;position:relative
}
.day:hover{transform:translateY(-2px);border-color:var(--acc)}
.day.today{border-color:var(--acc);background:linear-gradient(155deg,var(--acc-soft),var(--surf))}
.day.sel{box-shadow:0 0 0 2px var(--acc),var(--sh)}
.day.past{opacity:.76}
.day .dn{font:700 17px/1 var(--font-num)}
.day .th{font-size:11.5px;line-height:1.3;color:var(--ink2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.day .pg{height:4px;border-radius:999px;background:var(--line);overflow:hidden;margin-top:auto}
.day .pg i{display:block;height:100%;background:var(--ok)}
.day .ok{position:absolute;right:9px;top:9px;color:var(--ok);font-weight:800;font-size:13px}
.idea{display:flex;gap:8px;align-items:center;margin-bottom:8px}
.idea input{flex:1}.idea select{width:170px}
.x{all:unset;cursor:pointer;width:28px;height:28px;border-radius:50%;display:grid;place-items:center;background:var(--bad-soft);color:var(--bad);font-weight:700}

/* Study, Health & Chips */
.slots{display:flex;gap:6px;flex-wrap:wrap}
.slot{padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:var(--surf-sub);border:1px solid var(--line);color:var(--mu)}
.slot.done{background:var(--ok-soft);color:var(--ok)}
.slot.now{background:var(--acc-soft);color:var(--acc)}
.ins{display:flex;align-items:flex-start;gap:8px;padding:7px 0;border-top:1px solid var(--line);font-size:13.5px}
.chips{display:flex;gap:7px;flex-wrap:wrap}
.chipx{display:inline-flex;align-items:center;gap:6px;padding:4px 6px 4px 12px;border-radius:999px;background:var(--surf-sub);border:1px solid var(--line);font-size:13px}
.kb{display:flex;justify-content:space-between;gap:14px}.kb.off{opacity:.52}
.feat{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px}
.feat>div{padding:11px 13px;border-radius:16px;background:var(--surf-sub);border:1px solid var(--line)}
.feat b{display:block;font-size:12px;margin-bottom:2px}
.on1{color:var(--ok)}.off1{color:var(--mu)}
.ev{padding:10px 14px;border-radius:14px;background:var(--surf);border:1px solid var(--border);margin-bottom:8px;font:12.5px/1.45 var(--font-mono);word-break:break-word}
.ev.error{border-left:4px solid var(--bad);background:linear-gradient(90deg,var(--bad-soft),var(--surf))}
.ev.warn{border-left:4px solid var(--warn);background:linear-gradient(90deg,var(--warn-soft),var(--surf))}

.comp-box{
  background:linear-gradient(145deg,var(--acc-soft),var(--surf));
  border:1px solid var(--border);border-radius:var(--r);padding:16px 18px;margin-bottom:14px;box-shadow:var(--sh)
}
.comp-grid{display:grid;grid-template-columns:150px 1fr 160px;gap:8px;margin-bottom:8px}
.thumb{width:100px;border-radius:14px;float:right;margin:0 0 8px 14px;box-shadow:0 8px 20px rgba(0,0,0,.28);cursor:zoom-in;border:1px solid var(--border);transition:transform .2s}
.thumb:hover{transform:scale(1.03)}

/* iPhone 4-Tab Floating Glass Dock */
.dock-wrap{
  position:fixed;left:0;right:0;bottom:max(12px,env(safe-area-inset-bottom));z-index:45;
  display:flex;justify-content:center;padding:0 16px;pointer-events:none
}
.dock{
  pointer-events:auto;display:grid;grid-template-columns:repeat(4,1fr);gap:4px;width:min(460px,100%);
  padding:6px;border-radius:999px;
  background:var(--surf-hi);
  backdrop-filter:blur(34px) saturate(200%);-webkit-backdrop-filter:blur(34px) saturate(200%);
  border:1px solid var(--border);box-shadow:var(--sh-dock)
}
.dock button{
  all:unset;cursor:pointer;position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;
  padding:7px 6px;border-radius:999px;color:var(--mu);font-size:11px;font-weight:600;
  transition:all .22s cubic-bezier(.22,1,.36,1)
}
.dock button svg{width:20px;height:20px;flex:none}
.dock button:hover{color:var(--ink)}
.dock button.on{background:var(--acc);color:var(--acc-ink);box-shadow:0 6px 16px var(--acc-soft)}
.dock button:active{transform:scale(.94)}
.dock .cnt{
  position:absolute;top:4px;right:14px;background:var(--bad);color:#fff;border-radius:999px;
  font:700 10px/1.25 var(--font-num);padding:1px 5px
}
.dock button.on .cnt{background:rgba(0,0,0,.22);color:var(--acc-ink)}

/* Toast, Zoom Modal & iOS Bottom Action Sheet */
.empty{text-align:center;padding:44px 20px;border-radius:var(--r);background:var(--surf);border:1px solid var(--border);color:var(--mu);box-shadow:var(--sh)}
.empty b{display:block;color:var(--ink);font-size:16px;margin-bottom:4px}
.toast{
  position:fixed;top:74px;left:50%;transform:translate(-50%,-12px);opacity:0;pointer-events:none;z-index:70;
  padding:9px 18px;border-radius:999px;font-size:13px;font-weight:600;color:var(--acc-ink);background:var(--acc);
  box-shadow:0 12px 28px rgba(0,0,0,.35);transition:all .25s cubic-bezier(.22,1,.36,1)
}
.toast.on{opacity:1;transform:translate(-50%,0)}
.modal{position:fixed;inset:0;z-index:80;background:rgba(5,8,14,.78);backdrop-filter:blur(16px);display:none;place-items:center;padding:24px}
.modal.on{display:grid}
.modal img{max-width:min(92vw,520px);max-height:86vh;border-radius:20px;border:1px solid rgba(255,255,255,.2)}

.sheet-bg{
  position:fixed;inset:0;z-index:85;background:rgba(4,6,10,.6);backdrop-filter:blur(10px);
  display:none;align-items:flex-end;justify-content:center;padding:12px
}
.sheet-bg.on{display:flex}
.ios-drawer{
  width:min(520px,100%);background:var(--bg2);border:1px solid var(--border);border-radius:26px;
  padding:14px 18px 20px;box-shadow:0 24px 60px rgba(0,0,0,.55);animation:drawerUp .28s cubic-bezier(.22,1,.36,1)
}
.ios-handle{width:38px;height:4px;border-radius:999px;background:var(--mu);opacity:.4;margin:0 auto 12px}
@keyframes drawerUp{from{opacity:0;transform:translateY(28px)}to{opacity:1;transform:none}}

.in{animation:rise .36s cubic-bezier(.22,1,.36,1) both}
@keyframes rise{from{opacity:0;transform:translateY(8px) scale(.99)}to{opacity:1;transform:none}}

@media(max-width:860px){
  .kpis{grid-template-columns:repeat(2,1fr)}.two,.comp-grid,.grid2{grid-template-columns:1fr}
  .search input{width:128px}
}
@media(max-width:560px){
  .shell{padding:10px 10px calc(98px + env(safe-area-inset-bottom))}
  .cal{grid-template-columns:repeat(2,1fr)}.wd,.cal .blank{display:none}
  .hero-studio{padding:16px}
  .topbar{gap:8px;padding:8px 10px}
}
</style></head><body>
<div class="scene">
  <div class="scene-art" id="sceneArt"></div>
  <div class="scene-sweep"></div>
  <div class="scene-sweep b"></div>
  <div class="scene-veil"></div>
  <div class="scene-grain"></div>
</div>

<div class="shell">
  <header class="topbar">
    <div class="brand-box">
      <div class="logo" id="logoMark">T</div>
      <div class="btxt"><b id="brandTitle">Threads Studio</b><span><i class="dot"></i><em id="upd" style="font-style:normal">жүктелуде…</em></span></div>
    </div>
    <div class="acct-pills" id="accts"></div>
    <div class="sp"></div>
    <div class="ctrl">
      <div class="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="s" placeholder="Іздеу…"></div>
      <button class="btn ghost icon" id="themeBtn" onclick="toggleTheme()" title="Күн/Түн режимі">◐</button>
    </div>
  </header>

  <main id="m"></main>
</div>

<div class="dock-wrap"><nav class="dock" id="nav"></nav></div>
<div class="toast" id="toast"></div>
<div class="modal" id="imgModal" onclick="this.classList.remove('on')"><img id="imgFull" src="" alt=""></div>
<div class="sheet-bg" id="sheetBg" onclick="if(event.target===this)closeDrawer()">
  <div class="ios-drawer" id="iosDrawer"></div>
</div>

<script>
const TG=window.Telegram&&window.Telegram.WebApp;
if(TG){try{TG.ready();TG.expand();TG.onEvent&&TG.onEvent("themeChanged",()=>{if(!localStorage.sw_theme&&TG.colorScheme)applyTheme(TG.colorScheme)})}catch(e){}}
function getTgInit(){
  if(TG&&TG.initData)return TG.initData;
  const h=String(location.hash||"");
  const m=h.match(/tgWebAppData=([^&]+)/);
  return m?decodeURIComponent(m[1]):"";
}
function hap(kind){try{TG&&TG.HapticFeedback&&(kind==="ok"?TG.HapticFeedback.notificationOccurred("success"):TG.HapticFeedback.selectionChanged())}catch(e){}}

let BASIC_AUTH=sessionStorage.sw_basic||"";
function applyTheme(t){
  document.documentElement.setAttribute("data-theme",t);
  localStorage.sw_theme=t;
  const b=document.getElementById("themeBtn");if(b)b.textContent=t==="dark"?"☀︎":"☾";
}
function toggleTheme(){hap();applyTheme(document.documentElement.getAttribute("data-theme")==="dark"?"light":"dark")}

const I={
  overview:'<rect x="3" y="3" width="8" height="8" rx="2.5"/><rect x="13" y="3" width="8" height="5" rx="2"/><rect x="13" y="10" width="8" height="11" rx="2.5"/><rect x="3" y="13" width="8" height="8" rx="2.5"/>',
  content:'<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8 9h8M8 13h5M8 17h6"/>',
  leads:'<path d="M16 20v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="3.5"/><path d="M22 20v-1.8a3.6 3.6 0 0 0-2.8-3.5M15.8 3.6a3.5 3.5 0 0 1 0 6.8"/>',
  system:'<path d="M12 3v2M12 19v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M3 12h2M19 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/><circle cx="12" cy="12" r="4"/>'
};
const BRAND_CFG={
  "all":{title:"Threads Studio",mark:"T",swatch:"#8e8e93",kicker:"Басқару пульті"},
  "studentswork.kz":{title:"Studentswork",mark:"S",swatch:"#4cc35a",kicker:"Дипломдық · Реферат · ҚМЖ"},
  "esse.slaid.kz":{title:"Esse & Slaid",mark:"E",swatch:"#17b8a0",kicker:"Мақала · Презентация · Реферат"},
  "pedagog_mektebi":{title:"Pedagog Mektebi",mark:"P",swatch:"#f39021",kicker:"Авторлық · ҚМЖ · Ғылыми жоба"},
  "doushenggenshin":{title:"Dou",mark:"D",swatch:"#5a7373",kicker:"@doushenggenshin"}
};
/* Real profile photos: brand ones ship with the app, lead ones are fetched once from Threads and cached by the server */
const avImg=(src,letter,size,bg)=>`<span class=ava style="width:${size}px;height:${size}px;font-size:${Math.round(size*.4)}px;--avc:${bg}">${esc(letter)}<img src="${src}" alt="" loading=lazy decoding=async onload="this.classList.add('ok')" onerror="this.remove()"></span>`;
const brandAv=(a,size)=>avImg("/av/"+encodeURIComponent(a)+".jpg",((BRAND_CFG[a]||{}).mark||a[0]||"?").toUpperCase(),size,(BRAND_CFG[a]||BRAND_CFG.all).swatch);
const userAv=(u,size)=>avImg("/av/u/"+encodeURIComponent(String(u||"").replace(/[^A-Za-z0-9._]/g,"").slice(0,40)||"_")+".jpg",(u||"?")[0].toUpperCase(),size||40,col(u));
const allAv=size=>`<span class=stack>${((D&&D.accounts)||[]).slice(0,3).map(a=>brandAv(a,size)).join("")}</span>`;
const acctAv=(a,size,ring)=>a==="all"?allAv(size):(ring?`<span class=ring>${brandAv(a,size)}</span>`:brandAv(a,size));
const MAIN_TABS=[["overview","Шолу"],["leads","Лидтер"],["content","Мазмұн"],["system","Жүйе"]];
const ST={new:"Жаңа",contacted:"Байланыстық",won:"Тапсырыс",lost:"Жоғалды"},SC={new:"var(--info)",contacted:"var(--warn)",won:"var(--ok)",lost:"var(--bad)"};
const PAL=["#3390ec","#32d74b","#ff9f0a","#af52de","#ff453a","#30b0c7","#e07a5f"];
const MN=["қаң","ақп","нау","сәу","мам","мау","шіл","там","қыр","қаз","қар","жел"],WD=["Дс","Сс","Ср","Бс","Жм","Сн","Жс"],SN={8:"таңғы",11:"сәске",14:"түскі",17:"кешқұрым",21:"кешкі"};
const KN={faq:"Сұрақ-жауап",price:"Баға",fact:"Дерек",example_post:"Үлгі пост",example_reply:"Үлгі жауап",insight:"Инсайт",trend:"Тренд",case:"Кейс / нәтиже",anti:"Осылай жазба"};

let D=null,ac=localStorage.sw_ac||"all",sel=null,kbk="all",leadF="all",postF="all",evF="all",EDIT=false,MR_OPEN=false,MR_ANS="",MR_META=null,MR_REF="",MR_TXT="",MR_USR="";
let rawTab=localStorage.tab||"overview";
const SUB_MAP={approvals:["leads","approvals"],replies:["leads","replies"],leads:["leads","leads"],posts:["content","posts"],plan:["content","plan"],study:["content","study"],kb:["content","kb"],health:["system","health"]};
let tab=(SUB_MAP[rawTab]?SUB_MAP[rawTab][0]:rawTab)||"overview";
if(!["overview","leads","content","system"].includes(tab))tab="overview";
let lSub=localStorage.sw_lsub||(SUB_MAP[rawTab]&&SUB_MAP[rawTab][0]==="leads"?SUB_MAP[rawTab][1]:"leads");
let cSub=localStorage.sw_csub||(SUB_MAP[rawTab]&&SUB_MAP[rawTab][0]==="content"?SUB_MAP[rawTab][1]:"posts");

const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dt=t=>{const d=new Date((t+18000)*1000);return d.getUTCDate()+" "+MN[d.getUTCMonth()]+", "+d.toISOString().slice(11,16)};
const col=s=>{let h=0;for(const c of String(s))h=(h*31+c.charCodeAt(0))>>>0;return PAL[h%PAL.length]};
const X=()=>(D.x||{})[ac==="all"?D.main:ac]||{},XA=()=>ac==="all"?D.main:ac;
const today=()=>new Date((D.now+18000)*1000).toISOString().slice(0,10);
const dshort=s=>{const d=new Date(String(s).slice(0,10)+"T00:00:00Z");return isNaN(d)?esc(s):d.getUTCDate()+" "+MN[d.getUTCMonth()]};

(function initTheme(){
  const saved=localStorage.sw_theme;
  if(saved){applyTheme(saved);return}
  if(TG&&TG.colorScheme){applyTheme(TG.colorScheme);return}
  applyTheme(window.matchMedia&&window.matchMedia("(prefers-color-scheme: light)").matches?"light":"dark");
})();

function applyBrandSkin(){
  const b=BRAND_CFG[ac]||BRAND_CFG["all"];
  document.documentElement.setAttribute("data-brand",ac in BRAND_CFG?ac:"all");
  $("logoMark").innerHTML=D?acctAv(ac,ac==="all"?26:34,true):"";
  $("brandTitle").textContent=b.title;
  const art=$("sceneArt"),key=ac+"|"+((D&&D.accounts)||[]).join(",");
  if(art.dataset.k!==key){
    const list=ac==="all"?((D&&D.accounts)||[]):[ac];
    const paint=()=>{art.style.setProperty("--n",Math.max(1,list.length));art.innerHTML=list.map(a=>`<img src="/av/${encodeURIComponent(a)}.jpg" alt="" onerror="this.style.visibility='hidden'">`).join("");art.classList.remove("fade")};
    if(art.dataset.k){art.classList.add("fade");setTimeout(paint,260)}else paint();
    art.dataset.k=key;
  }
  try{const bg=getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();if(TG&&TG.setHeaderColor&&bg){TG.setHeaderColor(bg);TG.setBackgroundColor&&TG.setBackgroundColor(bg)}}catch(e){}
}

function apiHdr(extra){
  const h=Object.assign({"Content-Type":"application/json"},extra||{});
  const init=getTgInit();
  if(init)h["X-Telegram-Init-Data"]=init;
  if(BASIC_AUTH)h["Authorization"]=BASIC_AUTH;
  return h;
}
function showAuthGate(errTxt){
  $("upd").textContent="кіру қажет";
  $("m").innerHTML=`<div class=sheet style="max-width:400px;margin:32px auto;padding:24px">
    <h3 style="margin:0 0 8px">Админкаға кіру</h3>
    <p class=when style="margin:0 0 14px">Жүйеге кіру үшін <b>ADMIN_PASSWORD</b> енгізіңіз</p>
    ${errTxt?`<div style="color:var(--bad);font-size:13px;margin-bottom:10px">${esc(errTxt)}</div>`:""}
    <form onsubmit="event.preventDefault();doAuth($('pwInp').value)" style="display:flex;gap:8px">
      <input id=pwInp type=password placeholder="Құпиясөз…" style="flex:1" autofocus>
      <button class="btn ink" type=submit>Кіру</button>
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
function openDrawer(html){$("iosDrawer").innerHTML='<div class="ios-handle"></div>'+html;$("sheetBg").classList.add("on")}
function closeDrawer(){$("sheetBg").classList.remove("on")}
document.addEventListener("keydown",e=>{if(e.key==="Escape"){$("imgModal").classList.remove("on");closeDrawer()}});

async function load(anim){
  try{
    const h={};const init=getTgInit();
    if(init)h["X-Telegram-Init-Data"]=init;
    if(BASIC_AUTH)h["Authorization"]=BASIC_AUTH;
    const r=await fetch("/api/data",{headers:h});
    if(r.status===401){
      const had=!!BASIC_AUTH;BASIC_AUTH="";sessionStorage.removeItem("sw_basic");
      showAuthGate(had?"Құпиясөз қате":"");return;
    }
    if(!r.ok)throw new Error(r.status);
    D=await r.json();if(ac!=="all"&&!(D.accounts||[]).includes(ac))ac="all";
    render(anim);$("upd").textContent=new Date().toTimeString().slice(0,5);
  }catch(e){toast("Байланыс жоқ, қайта көремін…")}
}
async function post(p,b,msg){
  const r=await fetch(p,{method:"POST",headers:apiHdr(),body:JSON.stringify(b)});
  if(!r.ok){toast("Қате: "+await r.text());return null}
  const j=await r.json();
  if(msg){hap("ok");toast(msg)}
  await load(false);
  return j;
}
const F=l=>l.filter(x=>(ac==="all"||x.acct===ac)&&(!$("s").value||JSON.stringify(x).toLowerCase().includes($("s").value.toLowerCase())));
function setAcct(a){hap();ac=a;localStorage.sw_ac=a;render(true)}
function go(k){hap();tab=k;localStorage.tab=k;render(true);scrollTo({top:0,behavior:"smooth"})}
function setLSub(k){hap();lSub=k;localStorage.sw_lsub=k;render(true)}
function setCSub(k){hap();cSub=k;localStorage.sw_csub=k;render(true)}

const emp=(h,t)=>`<div class=empty><b>${h}</b><span>${t}</span></div>`;

function heroStudio(){
  const P=F(D.posts),L=F(D.leads),wk=D.now-7*86400;
  const pw=P.filter(p=>p.ts>wk),views=pw.reduce((s,p)=>s+(p.views||0),0),likes=pw.reduce((s,p)=>s+(p.likes||0),0);
  const wa=ac==="all"?D.accounts.reduce((s,a)=>s+(((D.x||{})[a]||{}).wa_clicks_7d||0),0):((X().wa_clicks_7d)||0);
  const cfg=BRAND_CFG[ac]||BRAND_CFG["all"];
  const pr=(ac==="all"?null:((X().profile)||{}));
  const title=pr?(pr.brand||ac):"Барлық аккаунттар";
  const sub=pr?(pr.audience||pr.handle):"3 Threads аккаунты · бірыңғай бақылау пульті";
  const ext=ac!=="all"?`<a class="btn ghost" style="padding:6px 12px;font-size:12px" href="https://www.threads.com/@${esc(ac)}" target=_blank>@${esc(ac)} ↗</a>`:"";
  return `<section class="hero-studio">
    <div class="hero-left">
      <div class="hero-av">${acctAv(ac,ac==="all"?50:62,true)}</div>
      <div class="hero-meta">
        <div class="hero-kicker">${esc(cfg.kicker)}</div>
        <h1 class="hero-name">${esc(title)} ${ext}</h1>
        <div class="hero-aud">${esc(sub)}</div>
      </div>
    </div>
    <div class="hero-stats">
      <div class="hs"><b data-n="${views}">0</b><span>көрілім · 7к</span></div>
      <div class="hs"><b data-n="${likes}">0</b><span>лайк · 7к</span></div>
      <div class="hs"><b data-n="${wa}">0</b><span>WA клик</span></div>
      <div class="hs"><b data-n="${L.filter(l=>l.ts>wk).length}">0</b><span>лид · 7к</span></div>
    </div>
  </section>`;
}

function manualBox(){
  const acts=(D.accounts||[]).map(a=>`<option value="${esc(a)}" ${a===XA()?"selected":""}>@${esc(a)}</option>`).join("");
  return `<div class=comp-box>
    <div class=row style="margin-bottom:${MR_OPEN?12:0}px">
      <div><b style="font-size:14.5px">Ректегі постқа жауап беру (Outreach)</b><div class=when>Сілтеме не пост ID қойсаң — агент дайын жауап құрастырады</div></div>
      <span class=sp></span>
      <button class="btn ${MR_OPEN?"ghost":"ink"}" onclick="MR_OPEN=!MR_OPEN;hap();render(false)">${MR_OPEN?"Жабу":"+ Пост қосу"}</button>
    </div>
    ${MR_OPEN?`<div class=comp-grid>
      <select id="mr_acct">${acts}</select>
      <input id="mr_ref" value="${esc(MR_REF)}" placeholder="Threads пост ID (сан) немесе https://www.threads.com/..." oninput="EDIT=true;MR_REF=this.value">
      <input id="mr_user" value="${esc(MR_USR)}" placeholder="@автор (міндетті емес)" oninput="EDIT=true;MR_USR=this.value">
    </div>
    <textarea id="mr_txt" placeholder="URL-де сан ID болмаса, пост мәтінін осында қой…" oninput="EDIT=true;MR_TXT=this.value" style="min-height:68px">${esc(MR_TXT)}</textarea>
    <div class=acts>
      <button class="btn ink" onclick="runManualReply(false)">Жауап дайындау</button>
      ${MR_META&&MR_META.post_id?`<button class="btn ok" onclick="runManualReply(true)">Threads-қа жіберу</button>`:""}
      ${MR_ANS?`<button class="btn ghost" onclick="copyTxt($('mr_ans').value,'Жауап көшірілді')">Көшіру</button>`:""}
    </div>
    ${MR_ANS?`<div class=ours style="margin-top:12px"><span class=lbl>Агенттің дайын жауабы</span><textarea id="mr_ans" oninput="EDIT=true;MR_ANS=this.value" style="min-height:72px;background:transparent;border-color:var(--line)">${esc(MR_ANS)}</textarea></div>`:""}`:""}
  </div>`;
}

async function runManualReply(send){
  const ref=(($("mr_ref")?$("mr_ref").value:MR_REF)||"").trim()||(MR_META&&MR_META.post_id)||"";
  const txt=(($("mr_txt")?$("mr_txt").value:MR_TXT)||"").trim();
  const usr=(($("mr_user")?$("mr_user").value:MR_USR)||"").trim();
  const acct=($("mr_acct")?$("mr_acct").value:XA());
  const ans=($("mr_ans")&&send)?($("mr_ans").value||"").trim():"";
  if(!ref&&!txt&&!ans){toast("Пост ID немесе мәтінін енгізіңіз");return}
  toast(send?"Жіберіліп жатыр…":"Жауап жазылып жатыр…");
  const r=await fetch("/api/manual_reply",{method:"POST",headers:apiHdr(),body:JSON.stringify({acct,ref,text:txt,username:usr,answer:ans,send})});
  const j=await r.json();
  if(!j.ok){toast("Қате: "+(j.error||"белгісіз"));return}
  EDIT=false;MR_META=j;MR_ANS=j.answer||"";
  if(j.text&&!MR_TXT)MR_TXT=j.text;
  if(j.username&&!MR_USR)MR_USR=j.username;
  if(j.published){hap("ok");toast("Жіберілді ✓");MR_ANS="";MR_META=null;MR_REF="";MR_TXT="";MR_USR="";await load(false)}
  else{toast(j.reason==="no_numeric_id"?"Дайын — сандық ID жоқ, көшіріп қойыңыз":"Дайын");render(false)}
}

const V={
overview(){
  const L=F(D.leads),P=F(D.posts),wk=D.now-7*86400;
  const top=[...P].sort((a,b)=>(b.likes+3*b.replies+2*b.shares)-(a.likes+3*a.replies+2*a.shares)).slice(0,3);
  const st=k=>L.filter(l=>(l.stage||"new")===k).length,mx=Math.max(1,...Object.keys(ST).map(st));
  const ew=X().evolved_weights||{};
  const ewKeys=Object.keys(ew);
  return heroStudio()+`<div class=kpis>
    <div class="kpi hero"><div class=tag>жарияланды</div><div class=n data-n="${P.filter(p=>p.ts>wk).length}">0</div><div class=l>соңғы 7 күн посты</div></div>
    <div class=kpi><div class=n data-n="${F(D.replies).filter(r=>r.ts>wk).length}">0</div><div class=l>коммент жауабы · 7к</div></div>
    <div class=kpi><div class=n data-n="${D.approvals.filter(a=>a.status==="pending").length}">0</div><div class=l>бекіту күтуде</div></div>
    <div class=kpi><div class=n data-n="${L.filter(l=>l.hot).length}">0</div><div class=l>ыстық диалог</div></div>
  </div>
  <div class=two>
    <div class=sheet><h3>Воронка</h3><div class=fun>${Object.entries(ST).map(([k,n])=>`<div class=r><span>${n}</span><div class=track><i data-w="${st(k)/mx*100}%" style="background:${SC[k]}"></i></div><b>${st(k)}</b></div>`).join("")}</div></div>
    <div class=sheet><h3>Үздік посттар</h3>${top.map((p,i)=>`<div style="padding:10px 0;${i?"border-top:1px solid var(--line)":""}"><div class=quote style="margin:0;font-size:13.5px">${esc((p.text||"").slice(0,165))}${(p.text||"").length>165?"…":""}</div><div class=stat><span>👁 <b>${p.views||0}</b></span><span>♥ <b>${p.likes||0}</b></span><span>💬 <b>${p.replies||0}</b></span><span>↗ <b>${p.shares||0}</b></span></div></div>`).join("")||`<div class=when>әлі дерек жоқ…</div>`}</div>
  </div>`+ovx()+(ewKeys.length?`<div class=sheet><h3>Апталық авто-баптау (${esc(XA())})</h3><div class=chips>${ewKeys.slice(0,8).map(k=>`<span class=chip>${esc(k)} · <b>${(+ew[k]).toFixed(2)}×</b></span>`).join("")}</div></div>`:"");
},

leads(){
  const pend=F(D.approvals).filter(a=>a.status==="pending").length;
  const subBar=`<div class="segbar">
    <button class="${lSub==="leads"?"on":""}" onclick="setLSub('leads')">Лидтер</button>
    <button class="${lSub==="approvals"?"on":""}" onclick="setLSub('approvals')">Бекіту ${pend?`<span class=badge>${pend}</span>`:""}</button>
    <button class="${lSub==="replies"?"on":""}" onclick="setLSub('replies')">Жауаптар</button>
  </div>`;

  if(lSub==="approvals"){
    const A=F(D.approvals);
    return subBar+(A.length?A.map(a=>{const k=esc(a.acct+"_"+a.id),p=a.status==="pending";return `<div class=lead><div class=av>${userAv(a.username)}</div><div>
      <div class=who><b>@${esc(a.username)}</b><span class="pill ${p?"contacted":a.status==="rejected"?"lost":"won"}">${p?"күтуде":a.status==="rejected"?"қабылданбады":"жіберілді"}</span><span class=chip>${esc(a.reason)}</span>${D.accounts.length>1?`<span class=chip>${esc(a.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(a.ts)}</span></div>
      <div class=quote>«${esc(a.comment)}»</div>${p?`<div class=ours><span class=lbl>агенттің нұсқасы</span><textarea id="a_${k}" oninput="EDIT=true">${esc(a.answer)}</textarea></div>
      <div class=acts><button class="btn ok" onclick="EDIT=false;post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'approve',answer:$('a_${k}').value},'Жіберуге кетті')">Жіберу</button><button class="btn no" onclick="EDIT=false;post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'reject'},'Өткізілді')">Өткізу</button></div>`:`<div class=ours><span class=lbl>жауап</span>${esc(a.answer)}</div>`}</div></div>`}).join(""):emp("Бәрі таза","Боқауыз немесе бекітуді күтетін жауап жоқ"));
  }
  if(lSub==="replies"){
    const R=F(D.replies);
    return subBar+(R.length?R.map(r=>`<div class=lead><div class=av>${userAv(r.username)}</div><div>
      <div class=who><b>@${esc(r.username)}</b>${D.accounts.length>1?`<span class=chip>${esc(r.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(r.ts)}</span></div>
      <div class=quote>«${esc(r.comment)}»</div><div class=ours><span class=lbl>агент</span>${esc(r.answer)}</div>
      <div class=acts><button class="btn ${r.rating>0?"ok":"ghost"}" onclick="post('/api/rate',{acct:'${esc(r.acct)}',id:'${esc(r.id)}',rating:1},'Үлгі ретінде сақталды')">Жақсы</button><button class="btn ${r.rating<0?"no":"ghost"}" onclick="openRateSheet('reply','${esc(r.acct)}','${esc(r.id)}')">Жаман</button>${r.note?`<span class=when>— ${esc(r.note)}</span>`:""}</div></div></div>`).join(""):emp("Әлі жауап жоқ","Агент комментке жауап бергенде осында шығады"));
  }
  const allL=F(D.leads);
  const L=allL.filter(l=>leadF==="all"?true:leadF==="hot"?!!l.hot:(l.stage||"new")===leadF);
  const filters=[["all","Барлығы",allL.length],["new","Жаңа",allL.filter(x=>(x.stage||"new")==="new").length],["contacted","Байланыстық",allL.filter(x=>x.stage==="contacted").length],["won","Тапсырыс",allL.filter(x=>x.stage==="won").length],["hot","Жауап берді 🔥",allL.filter(x=>x.hot).length]];
  return subBar+manualBox()+`<div class=fchips>${filters.map(([k,n,c])=>`<button class="fchip ${leadF===k?"on":""}" onclick="leadF='${k}';hap();render(false)">${n} · ${c}</button>`).join("")}</div>`+
  (L.length?L.map(l=>{const s=l.stage||"new",id=esc(l.acct+"_"+l.post_id);return `<div class=lead><div class=av>${userAv(l.username)}</div><div>
    <div class=who><b>@${esc(l.username)}</b><span class="pill ${s}">${ST[s]||s}</span>${l.hot?`<span class="pill lost">жауап берді</span>`:""}${l.service?`<span class=chip>${esc(l.service)}</span>`:""}${D.accounts.length>1?`<span class=chip>${esc(l.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(l.ts)}</span>${l.permalink?`<a class=lnk href="${esc(l.permalink)}" target=_blank>Threads ↗</a>`:""}</div>
    <div class=quote>${esc((l.text||"").slice(0,320))}</div>${l.comment?`<div class=ours><span class=lbl>біздің жауап</span>${esc(l.comment)}</div>`:""}${l.hot_text?`<div class="ours hotb"><span class=lbl style="color:var(--warn)">оның жауабы</span>${esc(l.hot_text)}</div>`:""}
    <div class=acts><div class=seg>${Object.entries(ST).map(([k,n])=>`<button class="${s===k?"on":""}" onclick="setLead('${esc(l.acct)}','${esc(l.post_id)}','${k}')">${n}</button>`).join("")}</div>
    <input class=note id="n_${id}" data-acct="${esc(l.acct)}" data-pid="${esc(l.post_id)}" data-stage="${s}" value="${esc(l.note)}" placeholder="ескертпе…" onchange="setNote(this)"></div></div></div>`}).join("")
  :emp("Бұл сүзгіде лид жоқ","Фильтрді ауыстырып көріңіз немесе жоғарыдан рек-тегі постты қосыңыз"));
},

content(){
  const subBar=`<div class="segbar">
    <button class="${cSub==="posts"?"on":""}" onclick="setCSub('posts')">Посттар</button>
    <button class="${cSub==="plan"?"on":""}" onclick="setCSub('plan')">Жоспар</button>
    <button class="${cSub==="study"?"on":""}" onclick="setCSub('study')">Үйрену</button>
    <button class="${cSub==="kb"?"on":""}" onclick="setCSub('kb')">Білім</button>
  </div>`;
  if(cSub==="plan"){
    const x=X(),p=x.plan||{},days=p.days||[],td=today();
    if(!days.length)return subBar+`<div class=sheet>${planHead(x)}</div>`+emp("Жоспар әлі жоқ","Агент 30 күндік жоспарды өзі құрады немесе «Қайта жоспарлау» батырмасын басыңыз");
    const pad=(new Date(days[0].date+"T00:00:00Z").getUTCDay()+6)%7;
    const cell=d=>{const ideas=(d.date===td&&p.today&&p.today.date===td?p.today.ideas:d.ideas)||[],posted=(d.posted||[]).length,n=Math.max(1,ideas.length),done=posted>=n||(d.date<td&&posted>0),dd=new Date(d.date+"T00:00:00Z");
      return `<button class="day ${d.date===td?"today":""} ${done?"done":""} ${d.date<td?"past":""} ${sel===d.date?"sel":""}" onclick="pickDay('${d.date}')">${done?"<span class=ok>✓</span>":""}<span class=dn>${dd.getUTCDate()}</span><span class=when>${MN[dd.getUTCMonth()]} · ${WD[(dd.getUTCDay()+6)%7]}${d.date===td?" · бүгін":""}</span><span class=th>${esc(d.theme||"")}</span><span class=when>${posted}/${ideas.length} пост</span><span class=pg><i style="width:${Math.min(100,posted/n*100)}%"></i></span></button>`};
    return subBar+`<div class=sheet>${planHead(x)}</div><div class=cal>${WD.map(w=>`<div class=wd>${w}</div>`).join("")}${"<div class=blank></div>".repeat(pad)}${days.map(cell).join("")}</div>${sel?dayEditor(p,sel):""}`;
  }
  if(cSub==="study"){
    const x=X(),S=x.study||[],f=D.features,td=today(),hrs=f.study_hours.split(",").map(Number).filter(h=>!isNaN(h)),nowH=new Date((D.now+18000)*1000).getUTCHours();
    const sT=S.filter(s=>s.day===td),ins7=(x.knowledge||[]).filter(k=>["insight","trend"].includes(k.kind)&&k.ts>D.now-7*86400).length,bud=(x.budget||[]).filter(b=>b.day===td&&b.who==="study").reduce((s,b)=>s+b.n,0);
    const ks=x.api_search_status||{},isOwn=ks.state==="own_only"||(x.kw_scope&&x.kw_scope.mode==="own"),is403=ks.state==="blocked_403";
    const slots=hrs.map(h=>{const s=sT.find(z=>z.slot===String(h)),dn=s&&s.status==="done";return `<div class="slot ${dn?"done":nowH===h?"now":""}">${String(h).padStart(2,"0")}:00 · ${SN[h]||""}${dn?" ✓":nowH===h?" · қазір":""}</div>`}).join("");
    return subBar+`<div class=kpis><div class="kpi hero"><div class=tag>бүгін</div><div class=n data-n="${sT.filter(s=>s.status==="done").length}">0</div><div class=l>сессия / ${hrs.length}</div></div><div class=kpi><div class=n data-n="${ins7}">0</div><div class=l>жаңа инсайт, 7к</div></div><div class=kpi><div class=n data-n="${x.market_n||0}">0</div><div class=l>нарық посты, 7к</div></div><div class=kpi><div class=n data-n="${bud}">0</div><div class=l>іздеу / ${f.kw.study}</div></div></div>
    <div class=sheet><div class=row><h3 style="margin:0">Зерттеу кестесі (${esc(XA())})</h3><span class=sp></span><div class=slots>${slots}</div></div>
    ${is403?`<div class="ev error" style="margin-top:12px">Meta 403 (code 10): @${esc(XA())} токенінде threads_keyword_search scope-ы жоқ</div>`:isOwn?`<div class="ev warn" style="margin-top:12px">Meta іздеу тек өз посттарыңызды қайтарады (Advanced Access / App Review қажет).</div>`:""}
    <div class=row style="margin-top:12px"><button class="btn ghost" onclick="diagSearch()">Іздеуді тексеру</button><span class=when id=diagr>${x.kw_stat?`бүгін ${x.kw_stat.calls} іздеу: ${x.kw_stat.raw} нәтиже, ${x.kw_stat.own} өзіміздікі`:""}</span></div></div>
    <div class=two><div>${S.length?S.map(sessCard).join(""):emp("Әлі зерттеу жоқ","Сессиялар "+hrs.map(h=>h+":00").join(", ")+" кезінде өтеді")}</div>
    <div><div class=sheet><h3>Тренд / бәсекелес постын қосу</h3>
      <div class=row style="margin-bottom:8px"><select id=ita><option value="${esc(XA())}">@${esc(XA())}</option><option value="all">Барлығына (${D.accounts.length})</option></select><input id=itau placeholder="@автор" style="flex:1;min-width:110px"><input id=ittag placeholder="тег" style="width:110px"></div>
      <textarea id=ittxt placeholder="Өтімді болған Threads постын осында қойыңыз…" oninput="EDIT=!!this.value"></textarea>
      <div class=row style="margin-top:8px"><input id=itwhy placeholder="Неге өтті?" style="flex:2;min-width:150px"><input id=itlk type=number min=0 placeholder="лайк" style="width:80px"><button class="btn ink" onclick="importTrend()">Қосу</button></div>
    </div>
    <div class=sheet><h3>Үздік хуктар</h3>${(x.hook_top||[]).length?(x.hook_top||[]).map((h,i)=>`<div style="padding:8px 0;${i?"border-top:1px solid var(--line)":""}"><div class=who><span class=chip>${esc(h.kind)}</span><b>${h.share_pct}% share</b><span class=sp></span><span class=when>${h.views}👁 · ${h.shares}↗</span></div><div style="font-size:13px;margin-top:4px">${esc(h.hook)}</div></div>`).join(""):`<div class=when>Статистика жиналғанда шығады</div>`}</div>
    <div class=sheet><h3>Бәсекелес аккаунттар</h3><div class=chips>${(x.competitors||[]).map(c=>`<span class=chipx title="${esc(c.note||"")}">@${esc(c.username)}<button class=x style="width:22px;height:22px;font-size:13px" onclick="post('/api/competitor',{acct:XA(),op:'del',username:'${esc(c.username)}'},'Өшірілді')">×</button></span>`).join("")||`<span class=when>әзірге жоқ</span>`}</div>
      <div class=row style="margin-top:12px"><input id=cu placeholder="@username" style="flex:1;min-width:110px"><input id=cn placeholder="ескертпе" style="flex:1;min-width:110px"><button class="btn ink" onclick="addComp()">Қосу</button></div>
    </div></div></div>`;
  }
  if(cSub==="kb"){
    const x=X(),K=(x.knowledge||[]).map(k=>({...k,acct:XA()})),L=F(K).filter(k=>kbk==="all"||k.kind===kbk),cnt=k=>K.filter(e=>e.kind===k&&e.active).length;
    return subBar+`<div class=sheet><h3>Жаңа білім қосу (${esc(XA())})</h3><div class=row style="align-items:stretch"><select id=nk>${Object.entries(KN).map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select><textarea id=nt style="flex:1;min-width:200px;min-height:46px" placeholder="Мысалы: дипломдық презентацияны 1 күнде жасаймыз…" oninput="EDIT=!!this.value"></textarea><button class="btn ink" onclick="kbAdd()">Қосу</button></div></div>
    <div class=fchips><button class="fchip ${kbk==="all"?"on":""}" onclick="kbk='all';hap();render(false)">Барлығы · ${K.filter(e=>e.active).length}</button>${Object.entries(KN).map(([k,n])=>`<button class="fchip ${kbk===k?"on":""}" onclick="kbk='${k}';hap();render(false)">${n} · ${cnt(k)}</button>`).join("")}</div>`+
    (L.length?L.slice(0,180).map(k=>`<div class="sheet kb ${k.active?"":"off"}" id="kb${k.id}"><div style="min-width:0"><div class=who><span class="pill k-${esc(k.kind)}">${KN[k.kind]||esc(k.kind)}</span><span class=chip>${esc(k.source||"")}</span><span class=when>${dt(k.ts)} · ${(+k.weight||1).toFixed(1)}×</span></div><div class=kbt style="margin-top:8px;white-space:pre-wrap">${esc(k.text)}</div></div>
    <div class=row style="align-self:start"><button class="btn ghost" onclick="kbEdit(${+k.id})">Өңдеу</button><button class="btn ${k.active?"no":"ok"}" onclick="post('/api/knowledge',{acct:XA(),op:'toggle',id:${+k.id}},'${k.active?"Өшірілді":"Қосылды"}')">${k.active?"Өшіру":"Қосу"}</button></div></div>`).join(""):emp("Бос","Бұл түрде білім жоқ"));
  }
  const allP=F(D.posts);
  const P=allP.filter(p=>postF==="all"?true:postF==="carousel"?p.kind==="карусель":postF==="img"?!!p.image:postF==="top"?((p.views||0)>=200||(p.likes||0)>=5):true);
  const pChips=[["all","Барлығы",allP.length],["carousel","Карусель",allP.filter(p=>p.kind==="карусель").length],["img","Суретті",allP.filter(p=>!!p.image).length],["top","Үздіктер",allP.filter(p=>(p.views||0)>=200||(p.likes||0)>=5).length]];
  return subBar+`<div class=fchips>${pChips.map(([k,n,c])=>`<button class="fchip ${postF===k?"on":""}" onclick="postF='${k}';hap();render(false)">${n} · ${c}</button>`).join("")}</div>`+
  (P.length?`<div class=grid2>`+P.map(p=>`<div class=sheet style="margin:0;display:flex;flex-direction:column"><div class=who>${p.kind?`<span class=chip>${esc(p.kind)}</span>`:""}${p.tag?`<span class="pill k-trend">#${esc(p.tag)}</span>`:""}${D.accounts.length>1?`<span class=chip>${esc(p.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(p.ts)}</span></div>
    <div class=quote style="flex:1">${p.image?`<img class=thumb src="/img/${esc(p.image)}.png" alt="" loading=lazy onclick="zoomImg(this.src)">`:""}${esc((p.text||"").slice(0,420))}</div>
    <div class=stat style="clear:both"><span>👁 <b>${p.views||0}</b></span><span>♥ <b>${p.likes||0}</b></span><span>💬 <b>${p.replies||0}</b></span><span>↗ <b>${p.shares||0}</b></span></div>
    <div class=acts><button class="btn ${p.rating>0?"ok":"ghost"}" onclick="post('/api/post_rate',{acct:'${esc(p.acct)}',id:'${esc(p.id)}',rating:1},'Үлгі ретінде сақталды')">Жақсы</button><button class="btn ${p.rating<0?"no":"ghost"}" onclick="openRateSheet('post','${esc(p.acct)}','${esc(p.id)}')">Жаман</button>${p.deleted?`<span class="pill k-anti">өшірілген</span>`:""}</div></div>`).join("")+`</div>`
  :emp("Пост жоқ","Таңдалған сүзгі бойынша пост табылмады"));
},

system(){
  const allE=F(D.events),E=evF==="all"?allE:allE.filter(e=>e.level===evF),er=allE.filter(e=>e.level==="error");
  return hx()+`<div class=sheet><div class=row><h3 style="margin:0">${er.length?`Соңғы 7 күнде ${er.length} қате`:"Жүйе қалыпты, қате жоқ"}</h3><span class=sp></span><button class="btn ghost" onclick="dlCsv()">CSV жүктеу ↓</button></div>
  <div class=fchips style="padding:12px 0 0">${[["all","Барлығы",allE.length],["error","Қате",er.length],["warn","Ескерту",allE.filter(e=>e.level==="warn").length]].map(([k,n,c])=>`<button class="fchip ${evF===k?"on":""}" onclick="evF='${k}';hap();render(false)">${n} · ${c}</button>`).join("")}</div></div>`
  +E.map(e=>`<div class="ev ${esc(e.level)}">${dt(e.ts)} · ${esc(e.kind)} — ${esc(e.msg)}</div>`).join("");
}
};

function ovx(){
  const x=X(),c=x.clicks||[],days=[];
  for(let i=13;i>=0;i--){const d=new Date((D.now+18000-i*86400)*1000).toISOString().slice(0,10);days.push([d,(c.find(r=>r.d===d)||{}).n||0])}
  const mx=Math.max(1,...days.map(d=>d[1])),c7=days.slice(7).reduce((s,d)=>s+d[1],0),c30=c.reduce((s,r)=>s+r.n,0);
  const fn=[["Комментке лид",x.commented||0,"var(--info)"],["Жауап берді",x.hot||0,"var(--warn)"],["WhatsApp басу",c30,"var(--ok)"]],fm=Math.max(1,...fn.map(f=>f[1])),st=(x.study||[]).find(s=>s.summary);
  return `<div class=two><div class=sheet><h3>WhatsApp өтімдері</h3><div class=row style="gap:28px"><div><div class=bign data-n="${c7}">0</div><div class=when>7 күнде</div></div><div><div class=bign data-n="${c30}">0</div><div class=when>30 күнде</div></div></div>
  <div class=bars>${days.map(([d,n])=>`<div data-t="${dshort(d)}: ${n}" data-h="${Math.max(4,n/mx*100)}%" style="height:4px;${n?"":"opacity:.25"}"></div>`).join("")}</div>
  ${D.features.wa?`<div class=when style="margin-top:10px">Bio сілтемесі: <b>${esc(location.origin)}/wa?s=bio</b></div>`:`<div class=when style="margin-top:10px">WA_LINK қосылмаған</div>`}</div>
  <div class=sheet><h3>Конверсия · 30 күн</h3><div class=fun>${fn.map(([n,v,cl])=>`<div class=r style="grid-template-columns:130px 1fr 40px"><span>${n}</span><div class=track><i data-w="${v/fm*100}%" style="background:${cl}"></i></div><b>${v}</b></div>`).join("")}</div>
  ${st?`<div style="margin-top:16px;padding-top:12px;border-top:1px solid var(--line)"><span class=lbl>соңғы зерттеу · ${dshort(st.day)}</span><div class=quote style="font-size:13.5px;margin-top:4px">${esc(st.summary.slice(0,220))}</div><a class=lnk href="#" onclick="tab='content';cSub='study';render(true);return false">Үйрену бөлімі →</a></div>`:""}</div></div>`;
}
function hx(){
  const x=X(),t=x.token||{},tc=x.token_caps||{},ks=x.api_search_status||{},f=D.features,left=t.expires?Math.round((t.expires-D.now)/86400):null,td=today();
  const tok=!f.secret?"App Secret жоқ"+(left!=null?` · токен ${left} күннен кейін бітеді`:""):left!=null?`Токен ${left} күннен кейін бітеді`:"Токен белсенді";
  const cap=tc.ok===true?` · @${esc(tc.username||"")} ✓`:tc.ok===false?` · ⚠ ${esc(String(tc.error||"").slice(0,70))}`:"";
  const privUrl=location.origin+"/privacy";
  const kwarn=ks.state==="blocked_403"?`<div class="sheet ev error" style="margin-bottom:12px"><h3 style="margin:0 0 4px;color:var(--bad)">Meta API іздеу 403</h3><div class=when>${esc(ks.detail||"")}</div></div>`:ks.state==="own_only"?`<div class="sheet ev warn" style="margin-bottom:12px"><h3 style="margin:0 0 4px;color:var(--warn)">Іздеу шектеулі (Standard Access)</h3><div class=when>${esc(ks.detail||"")}</div></div>`:"";
  const bud=(x.budget||[]).filter(b=>b.day===td),used=w=>bud.filter(b=>b.who===w).reduce((s,b)=>s+b.n,0),week=(x.budget||[]).reduce((s,b)=>s+b.n,0);
  const L=[["Ұзақ мерзімді токен",f.secret,"THREADS_APP_SECRET"],["Telegram бот",f.tg,"TG_BOT_TOKEN + TG_CHAT_ID"],["WhatsApp санағы",f.wa,"WA_LINK"],["Посттағы сурет",+f.img_ratio>0&&f.public,"IMG_RATIO = "+f.img_ratio],["Зерттеу сағаттары",f.study,f.study_hours.split(",").map(h=>h.trim()+":00").join(" · ")],["Outreach",f.outreach&&ks.state!=="blocked_403",ks.state==="blocked_403"?"403 — токенде рұқсат жоқ":"10:00–22:00"],["Пост жиілігі",true,"күніне 4–6 · 08:30–23:45"],["Карусель",f.carousel,"күн сайын · 10:00–22:40"]];
  return `<div class=sheet style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap"><div><h3 style="margin:0">${esc(tok)}</h3><div class=when>${t.err?esc(t.err.slice(0,140)):"Threads API токені"}${cap}</div></div><span class="pill ${left!=null&&left<7?"lost":"won"}">${left!=null?left+" күн":"OK"}</span></div>${kwarn}
  <div class=sheet><h3>Meta Privacy Policy сілтемесі</h3>
    <div class=row><input readonly value="${esc(privUrl)}" style="flex:1;min-width:200px"><button class="btn ink" onclick="copyTxt('${esc(privUrl)}','Көшірілді')">Көшіру</button><a class="btn ghost" href="/privacy" target=_blank>Ашу ↗</a></div>
  </div>
  <div class=sheet><h3>Мүмкіндіктер (${esc(XA())})</h3><div class=feat>${L.map(([n,on,e])=>`<div><b class="${on?"on1":"off1"}">${on?"● қосулы":"○ өшірулі"}</b>${n}<div class=when>${esc(e)}</div></div>`).join("")}</div>
  <div class=when style="margin-top:12px">Іздеу лимиті: зерттеу <b>${used("study")}/${f.kw.study}</b> · outreach <b>${used("outreach")}/${f.kw.outreach}</b> · 7к <b>${week}/${f.kw.week}</b></div></div>`;
}
const planHead=x=>{const p=x.plan||{},d=p.days||[];return `<div class=row><div><h3 style="margin:0">${d.length?`${dshort(d[0].date)} — ${dshort(d[d.length-1].date)}`:"Жоспар жоқ"}</h3><div class=when>${d.length} күн · күнді басып өңдеңіз</div></div><span class=sp></span>${x.replan?`<span class="pill contacted">қайта жоспарлануда…</span>`:`<button class="btn ink" onclick="openReplanSheet()">Қайта жоспарлау</button>`}</div>`};
const ideaRow=(i,fm,done)=>`<div class=idea data-angle="${esc(i.angle||"")}"><select onchange="EDIT=true">${[...new Set([...fm,i.format].filter(Boolean))].map(f=>`<option ${f===i.format?"selected":""}>${esc(f)}</option>`).join("")}</select><input value="${esc(i.topic||"")}" placeholder="тақырып…" oninput="EDIT=true" style="${done?"text-decoration:line-through;color:var(--mu)":""}"><button class=x onclick="this.parentNode.remove();EDIT=true">×</button></div>`;
function dayEditor(p,date){const d=(p.days||[]).find(y=>y.date===date);if(!d)return"";const isT=p.today&&p.today.date===date,ideas=(isT?p.today.ideas:d.ideas)||[],used=isT?(p.today.used||[]):[],posted=d.posted||[],pt=posted.map(y=>y.topic),fm=D.features.formats.length?D.features.formats:[...new Set(ideas.map(i=>i.format))],dd=new Date(date+"T00:00:00Z");
  return `<div class=sheet id=dayed style="margin-top:14px"><div class=row><h3 style="margin:0">${dshort(date)} · ${WD[(dd.getUTCDay()+6)%7]}</h3><span class=sp></span><button class="btn ghost" onclick="sel=null;EDIT=false;render(false)">Жабу</button></div>
  <input id=dth style="width:100%;margin:8px 0 12px" value="${esc(d.theme||"")}" oninput="EDIT=true">
  <div id=ideas>${ideas.map((i,k)=>ideaRow(i,fm,used.includes(k)||pt.includes(i.topic))).join("")}</div>
  <div class=acts><button class="btn ghost" onclick="addIdea()">+ идея</button><span class=sp></span><button class="btn ok" onclick="saveDay('${date}')">Сақтау</button></div>
  ${posted.length?`<div style="margin-top:14px"><span class=lbl>жарияланды</span>${posted.map(y=>`<div class=when>✓ ${esc(y.kind)} · ${esc(y.topic)} · ${dt(y.ts)}</div>`).join("")}</div>`:""}</div>`}
function addIdea(){$("ideas").insertAdjacentHTML("beforeend",ideaRow({format:D.features.formats[0]||"",topic:""},D.features.formats,false));EDIT=true}
function saveDay(date){const ideas=[...document.querySelectorAll("#ideas .idea")].map(r=>({format:r.querySelector("select").value,topic:r.querySelector("input").value,angle:r.dataset.angle||""}));EDIT=false;post('/api/plan',{acct:XA(),op:'edit',date,theme:$("dth").value,ideas},"Жоспар сақталды")}
function pickDay(d){hap();sel=sel===d?null:d;EDIT=false;render(false);setTimeout(()=>{const e=$("dayed");e&&e.scrollIntoView({behavior:"smooth",block:"start"})},60)}
function openReplanSheet(){
  openDrawer(`<h3 style="margin:0 0 6px">30 күндік жоспарды жаңарту</h3><p class=when style="margin:0 0 14px">@${esc(XA())} үшін жаңа айлық жоспар 5–10 минутта дайын болады.</p><div class=row><button class="btn ink" style="flex:1" onclick="closeDrawer();post('/api/plan',{acct:XA(),op:'replan'},'Сұралды')">Иә, жаңарту</button><button class="btn ghost" onclick="closeDrawer()">Болдырмау</button></div>`);
}
function openRateSheet(kind,a,id){
  const presets=["Тым ИИ-стиль","Тақырыптан ауытқыды","Тым ұзақ","Дерегі бұрыс"];
  openDrawer(`<h3 style="margin:0 0 6px">Неге ұнамады?</h3><p class=when style="margin:0 0 10px">Агент келесі жолы осы ескертуді ескереді</p>
  <div class=fchips style="padding:0 0 10px">${presets.map(p=>`<button class=fchip onclick="$('rsNote').value='${p}'">${p}</button>`).join("")}</div>
  <textarea id=rsNote placeholder="Өз ескертпеңіз (міндетті емес)…" style="min-height:66px"></textarea>
  <div class=row style="margin-top:12px"><button class="btn no" style="flex:1" onclick="submitBad('${kind}','${esc(a)}','${esc(id)}')">Сақтау</button><button class="btn ghost" onclick="closeDrawer()">Жабу</button></div>`);
}
function submitBad(kind,a,id){
  const note=($("rsNote")?$("rsNote").value:"").trim();
  closeDrawer();
  post(kind==="post"?"/api/post_rate":"/api/rate",{acct:a,id,rating:-1,note},"Агент ескереді");
}
function kbEdit(id){const k=(X().knowledge||[]).find(e=>e.id===id),el=$("kb"+id).querySelector(".kbt");EDIT=true;
  el.innerHTML=`<textarea id=ke${id}>${esc(k.text)}</textarea><div class=row style="margin-top:8px"><select id=kk${id}>${Object.entries(KN).map(([v,n])=>`<option value="${v}" ${v===k.kind?"selected":""}>${n}</option>`).join("")}</select><label class=when>салмақ <input id=kw${id} type=number step=0.1 min=0 max=5 value="${k.weight||1}" style="width:76px"></label><button class="btn ok" onclick="EDIT=false;post('/api/knowledge',{acct:XA(),op:'edit',id:${id},text:$('ke${id}').value,kind:$('kk${id}').value,weight:$('kw${id}').value})">Сақтау</button><button class="btn ghost" onclick="EDIT=false;render(false)">Жабу</button></div>`}
function kbAdd(){const t=$("nt").value.trim();if(!t)return toast("Мәтін жазыңыз");EDIT=false;post('/api/knowledge',{acct:XA(),op:'add',kind:$("nk").value,text:t},"Білім қосылды")}
function addComp(u){const fromBtn=!!u;u=u||$("cu").value;if(!u.trim())return toast("Username жазыңыз");post('/api/competitor',{acct:XA(),op:'add',username:u,note:fromBtn?"іздеуден":$("cn").value},"Қосылды")}
const sessCard=s=>{let I2=[];try{I2=JSON.parse(s.insights||"[]")}catch(e){}return `<div class=sheet><div class=who><b>${dshort(s.day)} · ${SN[s.slot]||"қолмен"}</b><span class="pill ${s.status==="done"?"won":s.status==="error"?"lost":"contacted"}">${{done:"дайын",collecting:"жиналуда",analysing:"талдауда",error:"қате"}[s.status]||esc(s.status)}</span><span class=sp></span><span class=when>${s.queries} іздеу · ${s.collected} пост</span></div>
  ${s.summary?`<div class=quote style="font-size:13.5px">${esc(s.summary)}</div>`:""}${I2.map(i=>`<div class=ins><span class="pill k-${esc(i.kind)}">${i.kind==="trend"?"тренд":"инсайт"}</span><span>${esc(i.text)}</span></div>`).join("")}</div>`};

function setLead(a,pid,stage){const n=document.querySelector(`.note[data-acct="${CSS.escape(a)}"][data-pid="${CSS.escape(pid)}"]`);post('/api/lead',{acct:a,post_id:pid,stage,note:n?n.value:""},"Статус: "+ST[stage])}
function setNote(e){post('/api/lead',{acct:e.dataset.acct,post_id:e.dataset.pid,stage:e.dataset.stage,note:e.value},"Сақталды")}
async function diagSearch(){const r=await (await fetch('/api/diag_search',{method:"POST",headers:apiHdr(),body:JSON.stringify({acct:XA(),q:"эссе"})})).json();$("diagr").textContent=r.ok?`«${r.q}»: ${r.raw} нәтиже, ${r.others} бөгде, ${r.own} өзіміздікі`:("Қате: "+r.error);toast("Тексерілді")}
async function importTrend(){const text=($("ittxt").value||"").trim();if(text.length<10)return toast("Мәтінді толық енгізіңіз");EDIT=false;await post('/api/import_trend',{acct:$("ita").value,author:$("itau").value,tag:$("ittag").value,text,why:$("itwhy").value,likes:$("itlk").value||0},"Тренд қосылды");$("ittxt").value="";$("itwhy").value="";$("itau").value="";$("ittag").value="";$("itlk").value=""}

function render(anim){
  applyBrandSkin();
  const pend=D.approvals.filter(a=>a.status==="pending").length,errs=D.events.filter(e=>e.level==="error").length;
  $("accts").innerHTML=`<button class="${ac==="all"?"on":""}" onclick="setAcct('all')">${allAv(22)}Барлығы</button>`+
    D.accounts.map(a=>`<button class="${ac===a?"on":""}" onclick="setAcct('${esc(a)}')">${brandAv(a,24)}${esc(a.split('.')[0])}</button>`).join("");
  $("nav").innerHTML=MAIN_TABS.map(([k,n])=>`<button class="${tab===k?"on":""}" onclick="go('${k}')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${I[k]}</svg><span>${n}</span>${k==="leads"&&pend?`<span class=cnt>${pend}</span>`:k==="system"&&errs?`<span class=cnt>${errs}</span>`:""}</button>`).join("");
  $("s").oninput=()=>render(false);
  {const on=$("accts").querySelector("button.on");if(on&&on.scrollIntoView)on.scrollIntoView({block:"nearest",inline:"nearest"})}
  const ae=document.activeElement,keep=ae&&ae.id&&$("m").contains(ae)?ae.id:null;
  $("m").innerHTML=(V[tab]||V.overview)();
  const items=$("m").querySelectorAll(".hero-studio,.kpi,.sheet,.lead,.ev,.empty,.comp-box");
  if(anim)items.forEach((e,i)=>{e.classList.add("in");e.style.animationDelay=Math.min(i,9)*36+"ms"});
  requestAnimationFrame(()=>{
    $("m").querySelectorAll(".track i").forEach(e=>e.style.width=e.dataset.w);
    $("m").querySelectorAll("[data-h]").forEach(e=>e.style.height=e.dataset.h);
    $("m").querySelectorAll("[data-n]").forEach(e=>{
      const n=+e.dataset.n;if(!anim){e.textContent=n.toLocaleString("ru");return}
      const t0=performance.now();const f=tm=>{const p=Math.min(1,(tm-t0)/650),v=Math.round(n*(1-Math.pow(1-p,3)));e.textContent=v.toLocaleString("ru");if(p<1)requestAnimationFrame(f)};requestAnimationFrame(f);
    });
  });
  if(keep&&$(keep))$(keep).focus();
}

load(true);
setInterval(()=>{const a=document.activeElement;if(!EDIT&&(!a||!["TEXTAREA","INPUT","SELECT"].includes(a.tagName)))load(false)},30000);
</script></body></html>
"""
