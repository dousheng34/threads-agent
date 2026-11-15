"""Admin panel: lead base, approval queue, reply ratings, stats, health. Reads every DATA/agent_*.db (all accounts on this volume)."""
import os, sys, re, json, glob, time, sqlite3, base64, hmac, csv, io, threading, datetime, subprocess, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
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
    try: return json.load(open(path))
    except Exception: return default

def kw_caps():
    total = int(os.environ.get("KW_DAY_MAX", "60")); st = int(os.environ.get("KW_STUDY", str(round(total * 0.59))))
    return {"total": total, "study": st, "outreach": int(os.environ.get("KW_OUTREACH", str(total - st))), "week": int(os.environ.get("KW_WEEK_MAX", "450"))}

def features():
    b = sys.modules.get("bot")
    pub = os.environ.get("PUBLIC_URL") or os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
    fmts = list(getattr(b, "FORMATS", {}).keys()) if b else list((acct_profiles.get_profile(main_acct()) or {}).get("formats", {}).keys())
    return {"secret": bool(os.environ.get("THREADS_APP_SECRET", "").strip()), "tg": bool(os.environ.get("TG_BOT_TOKEN", "").strip() and os.environ.get("TG_CHAT_ID", "").strip()),
            "wa": bool(os.environ.get("WA_LINK", "").strip()), "img_ratio": os.environ.get("IMG_RATIO", "0.33"), "public": bool(pub),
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
    kv = {r["k"]: r["v"] for r in q(a, "SELECT k, v FROM kv WHERE k IN ('kw_scope', 'kw_stat', 'token_caps', 'outreach_paused_until')")}
    x["kw_scope"] = _jl(kv.get("kw_scope")); x["kw_stat"] = _jl(kv.get("kw_stat"))
    x["token_caps"] = _jl(kv.get("token_caps"))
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
    json.dump(p, open(tmp, "w"), ensure_ascii=False, indent=1); os.replace(tmp, path)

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
            open(os.path.join(DATA, f"replan_{a}.flag"), "w").write(str(int(time.time())))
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
    return {"ok": True}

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

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _auth(self):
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
        """No password: /healthz, /wa (WhatsApp click counter + redirect), and /img/<id>.png (cards Threads downloads)."""
        p = u.path
        if p == "/healthz" and self.command == "GET":
            self._send(200, json.dumps({"ok": True, "accounts": accounts(), "ts": int(time.time())}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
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
        m = re.fullmatch(r"/img/([0-9a-f]{6,40})\.png", p)
        if m:
            fp = os.path.join(DATA, "img", m.group(1) + ".png")
            if os.path.exists(fp):
                body = open(fp, "rb").read(); self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "public, max-age=86400"); self.end_headers()
                if self.command != "HEAD": self.wfile.write(body)
            else: self._send(404, b"not found", "text/plain")
            return True
        return False
    def do_HEAD(self):
        if not self._public(urlparse(self.path)): self.send_response(405); self.end_headers()
    def do_GET(self):
        if self._public(urlparse(self.path)): return
        if not self._auth(): return
        p = urlparse(self.path).path
        try:
            if p == "/api/data": self._send(200, json.dumps(collect(), ensure_ascii=False, default=str).encode(), "application/json")
            elif p == "/export.csv": self._send(200, to_csv(), "text/csv; charset=utf-8")
            else: self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        except Exception as e: self._send(500, str(e).encode(), "text/plain")
    def do_POST(self):
        if not self._auth(): return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            self._send(200, json.dumps(act(urlparse(self.path).path, body)).encode(), "application/json")
        except Exception as e: self._send(500, str(e).encode(), "text/plain")

def start():
    if not PASSWORD:
        print("admin disabled: ADMIN_PASSWORD not set", flush=True); return
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("admin panel on port", port, flush=True)

PAGE = r"""<!doctype html><html lang="kk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Studentswork · Лидтер</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Lora:ital,wght@0,500;0,600;0,700;1,500;1,600&family=Onest:wght@400;500;600;700&family=Caveat:wght@500;700&display=swap" rel="stylesheet">
<style>
:root{--paper:#f5efe4;--paper2:#efe6d6;--sheet:#fffdf8;--ink:#1f1c17;--ink2:#4a443a;--mu:#8b8273;--line:#e4d9c6;--ac:#c4553a;--ac-soft:#f6ddd2;--sage:#4f7a5b;--sage-soft:#dcebdd;--gold:#c99227;--gold-soft:#f6e7c4;--sky:#3f6f99;--sky-soft:#dde9f3;--rose-soft:#f3dada;--sh:0 1px 0 #e9dfcd,0 10px 30px -18px rgba(70,50,20,.35)}
*{box-sizing:border-box}html,body{margin:0}
body{background:var(--paper);color:var(--ink);font:15px/1.55 Onest,system-ui,sans-serif;min-height:100vh;-webkit-font-smoothing:antialiased}
body:before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;opacity:.5;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 .45 0 0 0 0 .35 0 0 0 0 .2 0 0 0 .09 0'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E")}
body:after{content:"";position:fixed;width:720px;height:720px;right:-220px;top:-260px;border-radius:50%;background:radial-gradient(closest-side,#f3c9b2 0,#f3c9b200 70%);filter:blur(10px);z-index:0;pointer-events:none;animation:drift 18s ease-in-out infinite alternate}
@keyframes drift{to{transform:translate(-80px,60px) scale(1.08)}}
.wrap{position:relative;z-index:1;display:grid;grid-template-columns:232px 1fr;min-height:100vh}
aside{position:sticky;top:0;height:100vh;padding:30px 18px;border-right:1px dashed #d9ccb5;display:flex;flex-direction:column;gap:6px}
.brand{font:700 22px/1.1 Lora,serif;letter-spacing:-.3px;padding:0 10px 4px}.brand i{color:var(--ac);font-style:italic}
.hand{font-family:Caveat,cursive;color:var(--ac);font-size:20px;line-height:1}
.brand+.hand{padding:0 10px 26px;transform:rotate(-2deg)}
aside button{all:unset;cursor:pointer;display:flex;align-items:center;gap:11px;padding:10px 12px;border-radius:12px;color:var(--ink2);font-weight:500;transition:background .2s,color .2s,transform .2s}
aside button:hover{background:#ece2d0;transform:translateX(2px)}aside button.on{background:var(--ink);color:var(--paper)}
aside button svg{width:18px;height:18px;flex:none}.cnt{margin-left:auto;background:var(--ac);color:#fff;border-radius:99px;font-size:11px;font-weight:700;padding:1px 7px}
aside .foot{margin-top:auto;font-size:12px;color:var(--mu);padding:0 10px}.dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--sage);margin-right:6px;box-shadow:0 0 0 0 #4f7a5b88;animation:pulse 2.2s infinite}
@keyframes pulse{70%{box-shadow:0 0 0 8px #4f7a5b00}100%{box-shadow:0 0 0 0 #4f7a5b00}}
main{padding:34px 44px 90px;max-width:1120px;width:100%}
.top{display:flex;align-items:flex-end;gap:18px;flex-wrap:wrap;margin-bottom:28px}
h1{font:600 40px/1.05 Lora,serif;letter-spacing:-1px;margin:0}h1 em{color:var(--ac)}
.sub{color:var(--mu);margin-top:6px}.sp{flex:1}
.ctrl{display:flex;gap:10px;align-items:center;flex-wrap:nowrap}.ctrl select{flex:none;width:auto}
select,input,textarea{font:inherit;color:var(--ink);background:var(--sheet);border:1px solid var(--line);border-radius:12px;padding:9px 12px;outline:none;transition:border-color .2s,box-shadow .2s}
input:focus,textarea:focus,select:focus{border-color:var(--ac);box-shadow:0 0 0 4px #c4553a1f}
.search{position:relative}.search input{padding-left:36px;width:220px}.search svg{position:absolute;left:12px;top:50%;transform:translateY(-50%);width:16px;color:var(--mu)}
.btn{all:unset;cursor:pointer;padding:9px 16px;border-radius:12px;font-weight:600;font-size:14px;transition:transform .15s,box-shadow .2s,background .2s;display:inline-flex;gap:7px;align-items:center;white-space:nowrap}
.btn:active{transform:scale(.97)}.btn.ink{background:var(--ink);color:var(--paper)}.btn.ink:hover{box-shadow:0 8px 18px -8px #1f1c17aa}
.btn.ghost{background:var(--sheet);border:1px solid var(--line)}.btn.ghost:hover{background:#fff}.btn.ok{background:var(--sage);color:#fff}.btn.no{color:var(--ac);background:var(--ac-soft)}
.kpis{display:grid;grid-template-columns:1.4fr 1fr 1fr 1fr;gap:16px;margin-bottom:22px}
.kpi{background:var(--sheet);border-radius:20px;padding:20px 22px;box-shadow:var(--sh);position:relative;overflow:hidden}
.kpi .n{font:600 46px/1 Lora,serif;letter-spacing:-1.5px}.kpi .l{color:var(--mu);font-size:13px;margin-top:8px}
.kpi.hero{background:var(--ink);color:var(--paper)}.kpi.hero .l{color:#bfb5a3}.kpi.hero .hand{position:absolute;right:18px;top:16px;color:#f0a68e;transform:rotate(4deg)}
.sheet{background:var(--sheet);border-radius:22px;box-shadow:var(--sh);padding:22px 24px;margin-bottom:16px}
.sheet h3{font:600 20px Lora,serif;margin:0 0 14px}
.two{display:grid;grid-template-columns:1fr 1.2fr;gap:16px}
.fun{display:grid;gap:12px}.fun .r{display:grid;grid-template-columns:110px 1fr 36px;align-items:center;gap:12px;font-size:14px}
.track{height:12px;background:var(--paper2);border-radius:99px;overflow:hidden}.track i{display:block;height:100%;border-radius:99px;width:0;transition:width 1.1s cubic-bezier(.2,.8,.2,1)}
.lead{display:grid;grid-template-columns:48px 1fr;gap:16px;padding:20px 22px;background:var(--sheet);border-radius:22px;box-shadow:var(--sh);margin-bottom:14px;transition:transform .25s,box-shadow .25s}
.lead:hover{transform:translateY(-2px);box-shadow:0 1px 0 #e9dfcd,0 18px 40px -20px rgba(70,50,20,.45)}
.av{width:48px;height:48px;border-radius:16px;display:grid;place-items:center;font:700 18px Lora,serif;color:#fff}
.who{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.who b{font-size:16px}.when{color:var(--mu);font-size:13px}
.pill{font-size:12px;font-weight:600;padding:3px 10px;border-radius:99px;background:var(--paper2);color:var(--ink2)}
.pill.new{background:var(--sky-soft);color:var(--sky)}.pill.contacted{background:var(--gold-soft);color:#94680f}.pill.won{background:var(--sage-soft);color:var(--sage)}.pill.lost{background:var(--rose-soft);color:#a23b3b}
.quote{font:italic 500 16px/1.55 Lora,serif;color:var(--ink2);margin:10px 0 0;white-space:pre-wrap}
.ours{margin-top:14px;padding:12px 16px;background:#fbf4ea;border-radius:14px;position:relative;white-space:pre-wrap}
.ours .hand{position:absolute;top:-13px;left:12px;font-size:19px;background:var(--sheet);padding:0 6px;border-radius:6px}
.acts{display:flex;gap:10px;align-items:center;margin-top:14px;flex-wrap:wrap}
.seg{display:inline-flex;background:var(--paper2);border-radius:12px;padding:3px}.seg button{all:unset;cursor:pointer;padding:6px 12px;border-radius:9px;font-size:13px;font-weight:600;color:var(--mu);transition:all .2s}
.seg button:hover{color:var(--ink)}.seg button.on{background:var(--sheet);color:var(--ink);box-shadow:0 2px 6px -2px #0002}
.note{flex:1;min-width:180px;font-family:Caveat,cursive;font-size:20px;padding:5px 12px;background:transparent;border:0;border-bottom:1.5px dashed var(--line);border-radius:0}.note:focus{box-shadow:none;border-color:var(--ac)}
a.lnk{color:var(--ac);font-weight:600;text-decoration:none;font-size:14px;background-image:linear-gradient(var(--ac),var(--ac));background-size:0 1.5px;background-position:0 100%;background-repeat:no-repeat;transition:background-size .3s}a.lnk:hover{background-size:100% 1.5px}
.empty{text-align:center;padding:70px 20px;color:var(--mu)}.empty .hand{font-size:34px;display:block;margin-bottom:8px;color:var(--ink2)}
.empty svg{width:120px;margin:0 auto 14px;display:block;color:#cdbfa6}
textarea{width:100%;min-height:76px;resize:vertical}
.ev{font:13px/1.5 ui-monospace,Menlo,monospace;padding:10px 14px;border-radius:12px;background:var(--sheet);margin-bottom:8px;box-shadow:var(--sh)}.ev.error{color:#a23b3b}
.stat{display:flex;gap:16px;color:var(--mu);font-size:13px;margin-top:10px}.stat b{color:var(--ink)}
.chip{font-size:12px;color:var(--mu);border:1px dashed var(--line);border-radius:99px;padding:2px 9px}
.in{opacity:0;transform:translateY(14px);animation:up .6s cubic-bezier(.2,.8,.2,1) forwards}
@keyframes up{to{opacity:1;transform:none}}
#toast{position:fixed;bottom:24px;left:50%;transform:translate(-50%,30px);opacity:0;background:var(--ink);color:var(--paper);padding:10px 18px;border-radius:14px;transition:all .35s cubic-bezier(.2,.8,.2,1);z-index:9;font-weight:500}#toast.on{opacity:1;transform:translate(-50%,0)}
.mob{display:none}main,.lead>div{min-width:0}.seg{max-width:100%;overflow-x:auto}
@media(max-width:860px){.wrap{grid-template-columns:1fr}aside{position:static;height:auto;flex-direction:row;flex-wrap:wrap;border-right:0;border-bottom:1px dashed #d9ccb5;padding:16px}.brand+.hand,aside .foot{display:none}main{padding:22px 16px 80px}.kpis,.two{grid-template-columns:1fr 1fr!important}.two{grid-template-columns:1fr!important}.ctrl{width:100%;flex-wrap:wrap}.search{flex:1}.search input{width:100%}h1{font-size:30px}.search input{width:150px}}
.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:10px;margin-bottom:6px}
.cal .wd{font-size:12px;color:var(--mu);text-align:center;font-weight:600;text-transform:uppercase;letter-spacing:.06em;padding-bottom:2px}
.day{all:unset;box-sizing:border-box;cursor:pointer;background:var(--sheet);border-radius:16px;padding:10px 12px;min-height:118px;box-shadow:var(--sh);display:flex;flex-direction:column;gap:3px;transition:transform .2s,box-shadow .2s,background .2s;position:relative;overflow:hidden;min-width:0}
.day:hover{transform:translateY(-2px);box-shadow:0 1px 0 #e9dfcd,0 16px 30px -18px rgba(70,50,20,.45)}
.day .dn{font:600 24px/1 Lora,serif}.day .th{font-size:12px;color:var(--ink2);line-height:1.3;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.day .pg{margin-top:auto;height:5px;background:var(--paper2);border-radius:9px;overflow:hidden}.day .pg i{display:block;height:100%;background:var(--sage);border-radius:9px}
.day.today{box-shadow:0 0 0 2px var(--ac),var(--sh)}.day.done{background:#eef4ea}.day.past:not(.done){opacity:.62}
.day.sel{background:var(--ink);color:var(--paper)}.day.sel .th,.day.sel .when{color:#d8cfbf}.day .ok{position:absolute;right:11px;top:9px;color:var(--sage);font-weight:700}
.idea{display:grid;grid-template-columns:180px 1fr 36px;gap:8px;margin-bottom:8px}
.x{all:unset;cursor:pointer;width:36px;height:40px;display:grid;place-items:center;border-radius:10px;color:var(--mu);font-size:18px;transition:all .2s}.x:hover{background:var(--ac-soft);color:var(--ac)}
.kb{display:grid;grid-template-columns:1fr auto;gap:10px 16px}.kb.off{opacity:.5}.kb textarea{min-height:110px}
.pill.k-price{background:var(--gold-soft);color:#94680f}.pill.k-fact{background:var(--sky-soft);color:var(--sky)}.pill.k-faq{background:var(--sage-soft);color:var(--sage)}
.pill.k-insight{background:var(--ac-soft);color:var(--ac)}.pill.k-trend{background:var(--rose-soft);color:#a23b3b}.pill.k-example_post,.pill.k-example_reply{background:#ebe3f0;color:#6d4a80}.pill.k-anti{background:var(--rose-soft);color:#a23b3b}
.bars{display:flex;align-items:flex-end;gap:5px;height:110px;margin-top:14px}.bars div{flex:1;background:var(--sage);border-radius:6px 6px 2px 2px;min-height:3px;position:relative;transition:height 1s cubic-bezier(.2,.8,.2,1)}
.bars div:hover:after{content:attr(data-t);position:absolute;bottom:calc(100% + 4px);left:50%;transform:translateX(-50%);background:var(--ink);color:var(--paper);font-size:11px;padding:2px 7px;border-radius:6px;white-space:nowrap}
.slots{display:flex;gap:8px;flex-wrap:wrap}.slot{padding:8px 14px;border-radius:12px;background:var(--paper2);font-weight:600;font-size:14px}.slot.done{background:var(--sage-soft);color:var(--sage)}
.slot.now{background:var(--ac);color:#fff;box-shadow:0 0 0 0 #c4553a66;animation:pulse3 2s infinite}@keyframes pulse3{70%{box-shadow:0 0 0 10px #c4553a00}}
.ins{display:flex;gap:10px;align-items:flex-start;padding:9px 0;border-top:1px dashed var(--line);font-size:14.5px}.ins .pill{flex:none}
.chips{display:flex;flex-wrap:wrap;gap:8px}.chipx{display:inline-flex;align-items:center;gap:4px;background:var(--paper2);padding:3px 4px 3px 12px;border-radius:99px;font-weight:600;font-size:14px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.bign{font:600 40px/1 Lora,serif;letter-spacing:-1px}
.feat{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px}.feat>div{padding:12px 14px;border-radius:14px;background:var(--paper2);font-size:14px}.feat b{display:block;font-size:13px}
.on1{color:var(--sage)}.off1{color:var(--mu)}
@media(max-width:860px){.cal{grid-template-columns:repeat(2,minmax(0,1fr))}.cal .wd,.cal .blank{display:none}.idea{grid-template-columns:1fr 36px}.idea select{grid-column:1/-1}.kb{grid-template-columns:1fr}aside button{padding:8px 10px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}.in{opacity:1;transform:none}}
</style></head><body>
<div class="wrap"><aside><div class="brand">Students<i>work</i></div><div class="hand">лидтер дәптері</div><div id="nav" style="display:contents"></div>
<div class="foot"><span class="dot"></span>агент жұмыс істеп тұр<br><span id="upd"></span></div></aside>
<main><div class="top"><div><h1 id="ttl"></h1><div class="sub" id="sub"></div></div><div class="sp"></div>
<div class="ctrl"><select id="acct"></select><label class="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="s" placeholder="Іздеу…"></label><a class="btn ghost" href="/export.csv">↓ CSV</a></div></div>
<div id="m"></div></main></div><div id="toast"></div>
<script>
const I={overview:'<path d="M3 13h4v8H3zM10 8h4v13h-4zM17 3h4v18h-4z"/>',leads:'<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6M17 11a3 3 0 1 0 0-6M22 21c0-3-2-5-5-5"/>',approvals:'<path d="M20 6 9 17l-5-5"/>',replies:'<path d="M21 12a8 8 0 0 1-12 7l-6 2 2-5a8 8 0 1 1 16-4z"/>',posts:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',health:'<path d="M3 12h4l3-8 4 16 3-8h4"/>',plan:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',kb:'<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zM4 19V5M9 7h6M9 11h5"/>',study:'<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.8.8 1 1.5 1 2.5h6c0-1 .2-1.7 1-2.5A6 6 0 0 0 12 3z"/>'};
const T=[["overview","Шолу","Апта қалай өтті"],["leads","Лидтер","Ізденіспен табылған адамдар"],["approvals","Бекіту","Агент сенен рұқсат сұрайды"],["replies","Жауаптар","Бағала — агент үйренеді"],["posts","Посттар","Не жарияланды, қалай көрді"],["plan","Жоспар","30 күндік контент-жоспар"],["kb","Білім","Агенттің білім қоры"],["study","Үйрену","Күніне 3 рет нарықты зерттейді"],["health","Денсаулық","Қателер мен оқиғалар"]];
const ST={new:"Жаңа",contacted:"Байланыстық",won:"Тапсырыс",lost:"Жоғалды"},SC={new:"var(--sky)",contacted:"var(--gold)",won:"var(--sage)",lost:"#b04848"};
const PAL=["#c4553a","#4f7a5b","#3f6f99","#c99227","#8a5a9e","#2f8a85","#9a6b3f"];
let D=null,tab=localStorage.tab||"leads",ac="all",last="";
const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dt=t=>{const d=new Date((t+18000)*1000),m=["қаң","ақп","нау","сәу","мам","мау","шіл","там","қыр","қаз","қар","жел"];return d.getUTCDate()+" "+m[d.getUTCMonth()]+", "+d.toISOString().slice(11,16)};
const col=s=>{let h=0;for(const c of String(s))h=(h*31+c.charCodeAt(0))>>>0;return PAL[h%PAL.length]};
function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),1800)}
async function load(anim){try{D=await (await fetch("/api/data")).json();render(anim);$("upd").textContent="жаңарды "+new Date().toTimeString().slice(0,5)}catch(e){toast("Байланыс жоқ, қайта көремін…")}}
async function post(p,b,msg){await fetch(p,{method:"POST",body:JSON.stringify(b)});toast(msg||"Сақталды ✓");await load(false)}
const F=l=>l.filter(x=>(ac=="all"||x.acct==ac)&&(!$("s").value||JSON.stringify(x).toLowerCase().includes($("s").value.toLowerCase())));
function go(k){tab=k;localStorage.tab=k;render(true);scrollTo({top:0,behavior:"smooth"})}
function render(anim){
 const pend=D.approvals.filter(a=>a.status=="pending").length,t=T.find(x=>x[0]==tab)||T[1];
 $("nav").innerHTML=T.map(([k,n])=>`<button class="${tab==k?"on":""}" onclick="go('${k}')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${I[k]}</svg>${n}${k=="approvals"&&pend?`<span class=cnt>${pend}</span>`:""}</button>`).join("");
 $("ttl").innerHTML=tab=="leads"?`Лид <em>базасы</em>`:esc(t[1]);$("sub").textContent=t[2];
 $("acct").innerHTML='<option value="all">Барлық аккаунт</option>'+D.accounts.map(a=>`<option ${a==ac?"selected":""}>${esc(a)}</option>`).join("");
 $("acct").onchange=e=>{ac=e.target.value;render(true)};$("s").oninput=()=>render(false);
 const ae=document.activeElement,keep=ae&&ae.id&&$("m").contains(ae)?ae.id:null;
 $("m").innerHTML=V[tab]();
 const items=$("m").querySelectorAll(".kpi,.sheet,.lead,.ev,.empty");
 if(anim)items.forEach((e,i)=>{e.classList.add("in");e.style.animationDelay=Math.min(i,12)*55+"ms"});
 requestAnimationFrame(()=>{$("m").querySelectorAll(".track i").forEach(e=>e.style.width=e.dataset.w);$("m").querySelectorAll("[data-h]").forEach(e=>e.style.height=e.dataset.h);
  $("m").querySelectorAll("[data-n]").forEach(e=>{const n=+e.dataset.n;if(!anim){e.textContent=n.toLocaleString("ru");return}const t0=performance.now();const f=t=>{const p=Math.min(1,(t-t0)/900),v=Math.round(n*(1-Math.pow(1-p,3)));e.textContent=v.toLocaleString("ru");if(p<1)requestAnimationFrame(f)};requestAnimationFrame(f)})});
 if(keep&&$(keep))$(keep).focus();
}
const emp=(h,t)=>`<div class=empty><svg viewBox="0 0 120 80" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M14 62c8-20 20-34 46-36 22-2 36 10 46 28"/><path d="M28 66c10-6 20-8 32-8s22 3 32 9" stroke-dasharray="4 6"/><circle cx="60" cy="24" r="6"/></svg><span class=hand>${h}</span>${t}</div>`;
const V={
overview(){const L=F(D.leads),P=F(D.posts),wk=D.now-7*86400,lw=L.filter(l=>l.ts>wk);
 const pw=P.filter(p=>p.ts>wk),views=pw.reduce((s,p)=>s+(p.views||0),0),likes=pw.reduce((s,p)=>s+(p.likes||0),0);
 const top=[...P].sort((a,b)=>(b.likes+3*b.replies+2*b.shares)-(a.likes+3*a.replies+2*a.shares)).slice(0,3),st=k=>L.filter(l=>(l.stage||"new")==k).length,mx=Math.max(1,...Object.keys(ST).map(st));
 return `<div class=kpis><div class="kpi hero"><span class=hand>осы апта</span><div class=n data-n="${lw.length}">0</div><div class=l>жаңа лид</div></div>
 <div class=kpi><div class=n data-n="${views}">0</div><div class=l>қаралым, 7 күн</div></div><div class=kpi><div class=n data-n="${likes}">0</div><div class=l>лайк, 7 күн</div></div><div class=kpi><div class=n data-n="${D.approvals.filter(a=>a.status=="pending").length}">0</div><div class=l>бекіту күтуде</div></div></div>
 <div class=two><div class=sheet><h3>Воронка</h3><div class=fun>${Object.entries(ST).map(([k,n])=>`<div class=r><span>${n}</span><div class=track><i data-w="${st(k)/mx*100}%" style="background:${SC[k]}"></i></div><b>${st(k)}</b></div>`).join("")}</div></div>
 <div class=sheet><h3>Үздік посттар</h3>${top.map((p,i)=>`<div style="padding:10px 0;${i?"border-top:1px dashed var(--line)":""}"><div class=quote style="margin:0;font-size:15px">${esc((p.text||"").slice(0,170))}${(p.text||"").length>170?"…":""}</div><div class=stat><span>👁 <b>${p.views||0}</b></span><span>♥ <b>${p.likes||0}</b></span><span>💬 <b>${p.replies||0}</b></span><span>↗ <b>${p.shares||0}</b></span></div></div>`).join("")||`<div class=hand style="color:var(--mu)">әлі дерек жоқ…</div>`}</div></div>`},
leads(){const L=F(D.leads);if(!L.length)return emp("әзірге бос","Агент Threads-тен 10:00–22:00 аралығында іздейді. Табылған адамдар осында түседі.");
 const c=k=>L.filter(l=>(l.stage||"new")==k).length;
 return `<div class=kpis style="grid-template-columns:repeat(4,1fr)">${Object.entries(ST).map(([k,n])=>`<div class=kpi><div class=n data-n="${c(k)}" style="color:${SC[k]}">0</div><div class=l>${n}</div></div>`).join("")}</div>`+
 L.map(l=>{const s=l.stage||"new",id=esc(l.acct+"_"+l.post_id);return `<div class=lead><div class=av style="background:${col(l.username)}">${esc((l.username||"?")[0].toUpperCase())}</div><div>
 <div class=who><b>@${esc(l.username)}</b><span class="pill ${s}">${ST[s]||s}</span>${l.hot?`<span class="pill lost">🔥 жауап берді</span>`:""}${l.service?`<span class=chip>${esc(l.service)}</span>`:""}${D.accounts.length>1?`<span class=chip>${esc(l.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(l.ts)}</span>${l.permalink?`<a class=lnk href="${esc(l.permalink)}" target=_blank>Threads ↗</a>`:""}</div>
 <div class=quote>${esc((l.text||"").slice(0,320))}</div>${l.comment?`<div class=ours><span class=hand>біздің жауап</span>${esc(l.comment)}</div>`:""}${l.hot_text?`<div class=ours style="background:#fdeee4;margin-top:18px"><span class=hand>оның жауабы</span>${esc(l.hot_text)}</div>`:""}
 <div class=acts><div class=seg>${Object.entries(ST).map(([k,n])=>`<button class="${s==k?"on":""}" onclick="setLead('${esc(l.acct)}','${esc(l.post_id)}','${k}')">${n}</button>`).join("")}</div>
 <input class=note id="n_${id}" data-acct="${esc(l.acct)}" data-pid="${esc(l.post_id)}" data-stage="${s}" value="${esc(l.note)}" placeholder="ескертпе жаз…" onchange="setNote(this)"></div></div></div>`}).join("")},
approvals(){const A=F(D.approvals);if(!A.length)return emp("бәрі таза ✓","Бекітуді күтетін жауап жоқ.");
 return A.map(a=>{const k=esc(a.acct+"_"+a.id),p=a.status=="pending";return `<div class=lead><div class=av style="background:${col(a.username)}">${esc((a.username||"?")[0].toUpperCase())}</div><div>
 <div class=who><b>@${esc(a.username)}</b><span class="pill ${p?"contacted":a.status=="rejected"?"lost":"won"}">${p?"күтуде":a.status=="rejected"?"қабылданбады":"жіберілді"}</span><span class=chip>${esc(a.reason)}</span><span class=sp></span><span class=when>${dt(a.ts)}</span></div>
 <div class=quote>«${esc(a.comment)}»</div>${p?`<div class=ours style="padding:16px 12px 10px"><span class=hand>агенттің нұсқасы</span><textarea id="a_${k}">${esc(a.answer)}</textarea></div>
 <div class=acts><button class="btn ok" onclick="post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'approve',answer:$('a_${k}').value},'Жіберуге кетті ✓')">Жіберу</button><button class="btn no" onclick="post('/api/approval',{acct:'${esc(a.acct)}',id:${+a.id},action:'reject'},'Қабылданбады')">Қабылдамау</button></div>`:`<div class=ours><span class=hand>жауап</span>${esc(a.answer)}</div>`}</div></div>`}).join("")},
replies(){const R=F(D.replies);if(!R.length)return emp("әлі жауап жоқ","Агент комментке жауап бергенде осында шығады.");
 return R.map(r=>`<div class=lead><div class=av style="background:${col(r.username)}">${esc((r.username||"?")[0].toUpperCase())}</div><div><div class=who><b>@${esc(r.username)}</b><span class=sp></span><span class=when>${dt(r.ts)}</span></div><div class=quote>«${esc(r.comment)}»</div><div class=ours><span class=hand>агент</span>${esc(r.answer)}</div>
 <div class=acts><button class="btn ${r.rating>0?"ok":"ghost"}" onclick="post('/api/rate',{acct:'${esc(r.acct)}',id:'${esc(r.id)}',rating:1},'Жақсы деп белгіленді')">👍 Жақсы</button><button class="btn ${r.rating<0?"no":"ghost"}" onclick="rateBad('${esc(r.acct)}','${esc(r.id)}')">👎 Жаман</button>${r.note?`<span class=hand style="font-size:20px">— ${esc(r.note)}</span>`:""}</div></div></div>`).join("")},
posts(){const P=F(D.posts);if(!P.length)return emp("пост жоқ","");return P.map(p=>`<div class=sheet><div class=who><span class=when>${dt(p.ts)}</span><span class=sp></span><div class=stat style="margin:0"><span>👁 <b>${p.views||0}</b></span><span>♥ <b>${p.likes||0}</b></span><span>💬 <b>${p.replies||0}</b></span><span>↗ <b>${p.shares||0}</b></span></div></div><div class=quote>${p.image?`<img src="/img/${esc(p.image)}.png" alt="" loading=lazy style="width:120px;border-radius:12px;float:right;margin:0 0 8px 14px;box-shadow:var(--sh)">`:""}${esc((p.text||"").slice(0,500))}</div>
 <div class=acts><button class="btn ${p.rating>0?"ok":"ghost"}" onclick="post('/api/post_rate',{acct:'${esc(p.acct)}',id:'${esc(p.id)}',rating:1},'Үлгі ретінде сақталды')">👍 Жақсы</button><button class="btn ${p.rating<0?"no":"ghost"}" onclick="ratePostBad('${esc(p.acct)}','${esc(p.id)}')">👎 Жаман</button>${p.deleted?`<span class="pill k-anti">өшірілген</span>`:""}${p.note?`<span class=hand style="font-size:20px">— ${esc(p.note)}</span>`:""}</div></div>`).join("")},
health(){const E=F(D.events),er=E.filter(e=>e.level=="error");return `<div class=sheet style="display:flex;align-items:center;gap:14px"><span style="font-size:30px">${er.length?"⚠️":"🌿"}</span><div><h3 style="margin:0">${er.length?`Соңғы 7 күнде ${er.length} қате`:"Бәрі жақсы, қате жоқ"}</h3><div class=when>оқиғалар журналы төменде</div></div></div>`+E.map(e=>`<div class="ev ${esc(e.level)}">${dt(e.ts)} · ${esc(e.kind)} — ${esc(e.msg)}</div>`).join("")}
};
const MN=["қаң","ақп","нау","сәу","мам","мау","шіл","там","қыр","қаз","қар","жел"],WD=["Дс","Сс","Ср","Бс","Жм","Сн","Жс"],SN={8:"таңғы",14:"түскі",21:"кешкі"};
const KN={faq:"Сұрақ-жауап",price:"Баға",fact:"Дерек",example_post:"Үлгі пост",example_reply:"Үлгі жауап",insight:"Инсайт",trend:"Тренд",case:"Кейс / нәтиже",anti:"Осылай жазба"};
let sel=null,kbk="all",EDIT=false;
const X=()=>(D.x||{})[ac=="all"?D.main:ac]||{},XA=()=>ac=="all"?D.main:ac;
const today=()=>new Date((D.now+18000)*1000).toISOString().slice(0,10);
const dshort=s=>{const d=new Date(String(s).slice(0,10)+"T00:00:00Z");return isNaN(d)?esc(s):d.getUTCDate()+" "+MN[d.getUTCMonth()]};
function ovx(){const x=X(),c=x.clicks||[],days=[];
 for(let i=13;i>=0;i--){const d=new Date((D.now+18000-i*86400)*1000).toISOString().slice(0,10);days.push([d,(c.find(r=>r.d==d)||{}).n||0])}
 const mx=Math.max(1,...days.map(d=>d[1])),c7=days.slice(7).reduce((s,d)=>s+d[1],0),c30=c.reduce((s,r)=>s+r.n,0);
 const fn=[["Комментке лид",x.commented||0,"var(--sky)"],["Жауап берді 🔥",x.hot||0,"var(--gold)"],["WhatsApp басу",c30,"var(--sage)"]],fm=Math.max(1,...fn.map(f=>f[1])),st=(x.study||[]).find(s=>s.summary);
 return `<div class=two><div class=sheet><h3>WhatsApp басулары</h3><div class=row style="gap:28px"><div><div class=bign data-n="${c7}">0</div><div class=when>7 күнде</div></div><div><div class=bign data-n="${c30}">0</div><div class=when>30 күнде</div></div></div>
 <div class=bars>${days.map(([d,n])=>`<div data-t="${dshort(d)}: ${n}" data-h="${Math.max(3,n/mx*100)}%" style="height:3px;${n?"":"background:var(--line)"}"></div>`).join("")}</div>
 ${D.features.wa?`<div class=when style="margin-top:10px">Bio сілтемесі: <b>${esc(location.origin)}/wa?s=bio</b></div>`:`<div class=hand style="margin-top:10px;font-size:19px">WA_LINK әлі қосылмаған — Railway-де қос</div>`}</div>
 <div class=sheet><h3>Лид → WhatsApp <span class=when style="font:13px Onest">30 күн</span></h3><div class=fun>${fn.map(([n,v,cl])=>`<div class=r style="grid-template-columns:130px 1fr 40px"><span>${n}</span><div class=track><i data-w="${v/fm*100}%" style="background:${cl}"></i></div><b>${v}</b></div>`).join("")}</div>
 ${st?`<div style="margin-top:18px;padding-top:12px;border-top:1px dashed var(--line)"><span class=hand>соңғы зерттеу · ${dshort(st.day)}</span><div class=quote style="font-size:14.5px;margin-top:4px">${esc(st.summary.slice(0,240))}</div><a class=lnk href="#" onclick="go('study');return false">Үйрену бөлімі →</a></div>`:""}</div></div>`}
function hx(){const x=X(),t=x.token||{},tc=x.token_caps||{},ks=x.api_search_status||{},f=D.features,left=t.expires?Math.round((t.expires-D.now)/86400):null,td=today();
 const tok=!f.secret?"App Secret жоқ"+(left!=null?` · токен ${left} күннен кейін бітеді`:""):left!=null?`Токен ${left} күннен кейін бітеді`:"Токен тексерілуде…";
 const cap=tc.ok===true?` · @${esc(tc.username||"")} ✓`:tc.ok===false?` · ⚠ token_audit: ${esc(String(tc.error||tc.code||"").slice(0,80))}`:"";
 const op=x.outreach_paused>0?` · ⏸ Outreach кідірісі (${Math.round(x.outreach_paused/3600)} сағ)`:"";
 const kwarn=ks.state==="blocked_403"?`<div class=sheet style="border-left:4px solid var(--bad,#c43026)"><h3 style="margin:0;color:var(--bad,#c43026)">⚠ Meta API іздеу бұғатталған (403)</h3><div class=when>${esc(ks.detail||"threads_keyword_search рұқсаты жоқ — Meta App Advanced Access керек. Офлайн бәсекелес базасы жұмыс істеп тұр.")}</div></div>`:ks.state==="own_only"?`<div class=sheet style="border-left:4px solid var(--gold,#b7791f)"><h3 style="margin:0">ℹ Іздеу шектеулі (тек өз посттар)</h3><div class=when>${esc(ks.detail||"")}</div></div>`:"";
 const bud=(x.budget||[]).filter(b=>b.day==td),used=w=>bud.filter(b=>b.who==w).reduce((s,b)=>s+b.n,0),week=(x.budget||[]).reduce((s,b)=>s+b.n,0);
 const L=[["Ұзақ мерзімді токен",f.secret,"THREADS_APP_SECRET"],["Telegram хабарлама",f.tg,"TG_BOT_TOKEN + TG_CHAT_ID"],["WhatsApp санағы",f.wa,"WA_LINK"],["Посттағы сурет",+f.img_ratio>0&&f.public,"IMG_RATIO = "+f.img_ratio],["Зерттеу сағаттары",f.study,f.study_hours.split(",").map(h=>h.trim()+":00").join(" · ")],["Outreach",f.outreach&&ks.state!=="blocked_403",ks.state==="blocked_403"?"403 — Meta рұқсаты жоқ":"10:00–22:00"],["Күніне 4–6 еркін пост",true,"рандом 08:30–23:45 · 1/2→2/2 ветка · 1 тег"],["Күнделікті карусель",f.carousel,(f.car_days||"0,1,2,3,4,5,6").split(",").length>=7?"күн сайын · еркін 10:00–22:40":(f.car_days).split(",").map(d=>["дс","сс","ср","бс","жм","сб","жс"][+d]).join(" · ")+" · 10:00–22:40"]];
 return `<div class=sheet style="display:flex;align-items:center;gap:14px"><span style="font-size:30px">${left!=null&&left<7?"⏳":"🔑"}</span><div><h3 style="margin:0">${esc(tok)}</h3><div class=when>${t.err?esc("соңғы жауап: "+t.err.slice(0,140)):"Threads токені"}${cap}${op}</div></div></div>${kwarn}
 <div class=sheet><h3>Мүмкіндіктер</h3><div class=feat>${L.map(([n,on,e])=>`<div><b class="${on?"on1":"off1"}">${on?"● қосулы":"○ өшірулі"}</b>${n}<div class=when>${esc(e)}</div></div>`).join("")}</div>
 <div class=when style="margin-top:12px">Іздеу лимиті бүгін: зерттеу <b>${used("study")}/${f.kw.study}</b> · outreach <b>${used("outreach")}/${f.kw.outreach}</b> · 7 күнде <b>${week}/${f.kw.week}</b> (Threads шегі ≈500/апта)</div></div>`}
const planHead=x=>{const p=x.plan||{},d=p.days||[];return `<div class=row><div><h3 style="margin:0">${d.length?`${dshort(d[0].date)} — ${dshort(d[d.length-1].date)}`:"Жоспар жоқ"}</h3><div class=when>${d.length} күн · ${d.reduce((s,y)=>s+(y.ideas||[]).length,0)} идея${p.created?" · құрылды "+dshort(p.created):""} · күнді бас — өңде</div></div><span class=sp></span>${x.replan?`<span class="pill contacted">қайта жоспарлау сұралды… 5–10 мин</span>`:`<button class="btn ink" onclick="replan()">↻ Қайта жоспарлау</button>`}</div>`};
const ideaRow=(i,fm,done)=>`<div class=idea data-angle="${esc(i.angle||"")}"><select onchange="EDIT=true">${[...new Set([...fm,i.format].filter(Boolean))].map(f=>`<option ${f==i.format?"selected":""}>${esc(f)}</option>`).join("")}</select><input value="${esc(i.topic||"")}" placeholder="тақырып…" oninput="EDIT=true" style="${done?"text-decoration:line-through;color:var(--mu)":""}" title="${done?"жарияланды":""}"><button class=x onclick="this.parentNode.remove();EDIT=true" title="өшіру">×</button></div>`;
function dayEditor(p,date){const d=(p.days||[]).find(y=>y.date==date);if(!d)return"";const isT=p.today&&p.today.date==date,ideas=(isT?p.today.ideas:d.ideas)||[],used=isT?(p.today.used||[]):[],posted=d.posted||[],pt=posted.map(y=>y.topic),fm=D.features.formats.length?D.features.formats:[...new Set(ideas.map(i=>i.format))],dd=new Date(date+"T00:00:00Z");
 return `<div class=sheet id=dayed style="margin-top:16px"><div class=row><h3 style="margin:0">${dshort(date)} · ${WD[(dd.getUTCDay()+6)%7]}</h3><span class=sp></span><button class="btn ghost" onclick="sel=null;EDIT=false;render(false)">Жабу</button></div>
 <div class=when style="margin:4px 0 14px">${isT?"Бүгінгі нақтыланған жоспар — агент посттарды осыдан алады":"Айлық жоспардағы күн"}</div>
 <label class=when>Күн тақырыбы</label><input id=dth style="width:100%;margin:4px 0 14px" value="${esc(d.theme||"")}" oninput="EDIT=true">
 <div id=ideas>${ideas.map((i,k)=>ideaRow(i,fm,used.includes(k)||pt.includes(i.topic))).join("")}</div>
 <div class=acts><button class="btn ghost" onclick="addIdea()">+ идея</button><span class=sp></span><button class="btn ok" onclick="saveDay('${date}')">Сақтау</button></div>
 ${posted.length?`<div style="margin-top:18px"><span class=hand>жарияланды</span>${posted.map(y=>`<div class=when>✓ ${esc(y.kind)} · ${esc(y.topic)} · ${dt(y.ts)}</div>`).join("")}</div>`:""}</div>`}
function addIdea(){$("ideas").insertAdjacentHTML("beforeend",ideaRow({format:D.features.formats[0]||"",topic:""},D.features.formats,false));EDIT=true}
function saveDay(date){const ideas=[...document.querySelectorAll("#ideas .idea")].map(r=>({format:r.querySelector("select").value,topic:r.querySelector("input").value,angle:r.dataset.angle||""}));EDIT=false;post('/api/plan',{acct:XA(),op:'edit',date,theme:$("dth").value,ideas},"Жоспар сақталды ✓")}
function pickDay(d){sel=sel==d?null:d;EDIT=false;render(false);setTimeout(()=>{const e=$("dayed");e&&e.scrollIntoView({behavior:"smooth",block:"start"})},60)}
function replan(){if(confirm("30 күндік жоспарды қайта құрайық па? Агент 5–10 минутта жаңасын жасайды."))post('/api/plan',{acct:XA(),op:'replan'},"Сұралды ✓")}
function kbEdit(id){const k=(X().knowledge||[]).find(e=>e.id==id),el=$("kb"+id).querySelector(".kbt");EDIT=true;
 el.innerHTML=`<textarea id=ke${id}>${esc(k.text)}</textarea><div class=row style="margin-top:8px"><select id=kk${id}>${Object.entries(KN).map(([v,n])=>`<option value="${v}" ${v==k.kind?"selected":""}>${n}</option>`).join("")}</select><label class=when>салмақ <input id=kw${id} type=number step=0.1 min=0 max=5 value="${k.weight||1}" style="width:80px"></label><button class="btn ok" onclick="EDIT=false;post('/api/knowledge',{acct:XA(),op:'edit',id:${id},text:$('ke${id}').value,kind:$('kk${id}').value,weight:$('kw${id}').value})">Сақтау</button><button class="btn ghost" onclick="EDIT=false;render(false)">Болдырмау</button></div>`}
function kbAdd(){const t=$("nt").value.trim();if(!t)return toast("Мәтін жаз");EDIT=false;post('/api/knowledge',{acct:XA(),op:'add',kind:$("nk").value,text:t},"Білім қосылды ✓")}
function addComp(u){const fromBtn=!!u;u=u||$("cu").value;if(!u.trim())return toast("Username жаз");post('/api/competitor',{acct:XA(),op:'add',username:u,note:fromBtn?"іздеуден табылды":$("cn").value},"Қосылды ✓")}
const sessCard=s=>{let I2=[];try{I2=JSON.parse(s.insights||"[]")}catch(e){}return `<div class=sheet><div class=who><b style="font:600 18px Lora,serif">${dshort(s.day)} · ${SN[s.slot]||"қолмен"} зерттеу</b><span class="pill ${s.status=="done"?"won":s.status=="error"?"lost":"contacted"}">${{done:"дайын",collecting:"жиналып жатыр",analysing:"талдауда",error:"қате"}[s.status]||esc(s.status)}</span><span class=sp></span><span class=when>${s.queries} іздеу · ${s.collected} пост</span></div>
 ${s.summary?`<div class=quote style="font-size:15px">${esc(s.summary)}</div>`:""}${I2.map(i=>`<div class=ins><span class="pill k-${esc(i.kind)}">${i.kind=="trend"?"тренд":"инсайт"}</span><span>${esc(i.text)}</span></div>`).join("")}</div>`};
Object.assign(V,{
plan(){const x=X(),p=x.plan||{},days=p.days||[],td=today();
 if(!days.length)return `<div class=sheet>${planHead(x)}</div>`+emp("жоспар әлі жоқ","Агент 30 күндік жоспарды өзі құрады немесе «Қайта жоспарлау» батырмасын бас.");
 const pad=(new Date(days[0].date+"T00:00:00Z").getUTCDay()+6)%7;
 const cell=d=>{const ideas=(d.date==td&&p.today&&p.today.date==td?p.today.ideas:d.ideas)||[],posted=(d.posted||[]).length,n=Math.max(1,ideas.length),done=posted>=n||(d.date<td&&posted>0),dd=new Date(d.date+"T00:00:00Z");
  return `<button class="day ${d.date==td?"today":""} ${done?"done":""} ${d.date<td?"past":""} ${sel==d.date?"sel":""}" onclick="pickDay('${d.date}')">${done?"<span class=ok>✓</span>":""}<span class=dn>${dd.getUTCDate()}</span><span class=when style="font-size:11px">${MN[dd.getUTCMonth()]} · ${WD[(dd.getUTCDay()+6)%7]}${d.date==td?" · бүгін":""}</span><span class=th>${esc(d.theme||"")}</span><span class=when style="font-size:11px">${posted}/${ideas.length} пост</span><span class=pg><i style="width:${Math.min(100,posted/n*100)}%"></i></span></button>`};
 return `<div class=sheet>${planHead(x)}</div><div class=cal>${WD.map(w=>`<div class=wd>${w}</div>`).join("")}${"<div class=blank></div>".repeat(pad)}${days.map(cell).join("")}</div>${sel?dayEditor(p,sel):""}`},
kb(){const x=X(),K=(x.knowledge||[]).map(k=>({...k,acct:XA()})),L=F(K).filter(k=>kbk=="all"||k.kind==kbk),cnt=k=>K.filter(e=>e.kind==k&&e.active).length;
 return `<div class=sheet><h3>Жаңа білім қосу</h3><div class=row style="align-items:stretch"><select id=nk>${Object.entries(KN).map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select><textarea id=nt style="flex:1;min-width:220px;min-height:46px" placeholder="Мысалы: дипломдық презентацияны 1 күнде жасаймыз…" oninput="EDIT=!!this.value"></textarea><button class="btn ink" onclick="kbAdd()">Қосу</button></div><div class=when style="margin-top:8px">Агент пост не жауап жазар алдында осы қордан ең қатыстысын (≈8 жазба) алады.</div></div>
 <div class=seg style="margin-bottom:14px"><button class="${kbk=="all"?"on":""}" onclick="kbk='all';render(false)">Барлығы ${K.filter(e=>e.active).length}</button>${Object.entries(KN).map(([k,n])=>`<button class="${kbk==k?"on":""}" onclick="kbk='${k}';render(false)">${n} ${cnt(k)}</button>`).join("")}</div>`+
 (L.length?L.slice(0,200).map(k=>`<div class="sheet kb ${k.active?"":"off"}" id="kb${k.id}"><div style="min-width:0"><div class=who><span class="pill k-${esc(k.kind)}">${KN[k.kind]||esc(k.kind)}</span><span class=chip>${esc(k.source||"")}</span><span class=when>${dt(k.ts)} · салмақ ${(+k.weight||1).toFixed(1)}</span></div><div class=kbt style="margin-top:8px;white-space:pre-wrap">${esc(k.text)}</div></div>
 <div class=row style="align-self:start"><button class="btn ghost" onclick="kbEdit(${+k.id})">Өңдеу</button><button class="btn ${k.active?"no":"ok"}" onclick="post('/api/knowledge',{acct:XA(),op:'toggle',id:${+k.id}},'${k.active?"Өшірілді":"Қосылды"}')">${k.active?"Өшіру":"Қосу"}</button></div></div>`).join(""):emp("бос","Бұл түрде білім жоқ."))},
study(){const x=X(),S=x.study||[],f=D.features,td=today(),hrs=f.study_hours.split(",").map(Number).filter(h=>!isNaN(h)),nowH=new Date((D.now+18000)*1000).getUTCHours();
 const sT=S.filter(s=>s.day==td),ins7=(x.knowledge||[]).filter(k=>["insight","trend"].includes(k.kind)&&k.ts>D.now-7*86400).length,bud=(x.budget||[]).filter(b=>b.day==td&&b.who=="study").reduce((s,b)=>s+b.n,0);
 const slots=hrs.map(h=>{const s=sT.find(z=>z.slot==String(h)),dn=s&&s.status=="done";return `<div class="slot ${dn?"done":nowH==h?"now":""}">${String(h).padStart(2,"0")}:00 · ${SN[h]||""}${dn?" ✓":nowH==h?" · қазір":""}</div>`}).join("");
 return `<div class=kpis><div class="kpi hero"><span class=hand>бүгін</span><div class=n data-n="${sT.filter(s=>s.status=="done").length}">0</div><div class=l>сессия / ${hrs.length}</div></div><div class=kpi><div class=n data-n="${ins7}">0</div><div class=l>жаңа инсайт, 7 күн</div></div><div class=kpi><div class=n data-n="${x.market_n||0}">0</div><div class=l>нарық посты, 7 күн</div></div><div class=kpi><div class=n data-n="${bud}">0</div><div class=l>іздеу бүгін / ${f.kw.study}</div></div></div>
 <div class=sheet><div class=row><h3 style="margin:0">Күнделікті кесте</h3><span class=sp></span><div class=slots>${slots}</div></div><div class=hand style="margin-top:12px;font-size:19px;color:var(--mu)">Threads API жеке «For you» лентасын бермейді — агент топ іздеу мен ұқсас аккаунттардың посттарын зерттейді.</div>
 ${x.kw_scope=="own"?`<div class="ev warn" style="margin-top:12px;color:#94680f;font-family:inherit">Threads іздеуі бөгде посттарды бермей тұр (тек өз посттарымыз). Meta app-та <b>threads_keyword_search</b> рұқсатына Advanced Access керек. Әзірге агент өз посттарымыз бен комменттерден үйренеді.</div>`:""}
 <div class=row style="margin-top:12px"><button class="btn ghost" onclick="diagSearch()">🔎 Іздеуді тексеру</button><span class=when id=diagr>${x.kw_stat?`бүгін ${x.kw_stat.calls} іздеу: ${x.kw_stat.raw} нәтиже, оның ${x.kw_stat.own} өзіміздікі`:""}</span></div></div>
 <div class=two><div>${S.length?S.map(sessCard).join(""):emp("әлі зерттеу жоқ","Алғашқы сессия "+hrs.map(h=>h+":00").join(", ")+" кезінде басталады.")}</div>
 <div><div class=sheet><h3>Тренд / бәсекелес постын жылдам қосу</h3>
  <div class=row style="margin-bottom:8px"><select id=ita><option value="${esc(XA())}">Тек @${esc(XA())}</option><option value="all">Барлық аккаунтқа (${D.accounts.length})</option></select><input id=itau placeholder="@автор (міндетті емес)" style="flex:1;min-width:130px"><input id=ittag placeholder="тег (мыс: диплом)" style="width:130px"></div>
  <textarea id=ittxt placeholder="Өтімді болған Threads постының мәтінін осында қойыңыз…" oninput="EDIT=!!this.value" style="min-height:84px"></textarea>
  <div class=row style="margin-top:8px"><input id=itwhy placeholder="Неге өтті? (мыс: 1/2→2/2 списки, көп бөлісу)" style="flex:2;min-width:180px"><input id=itlk type=number min=0 placeholder="лайк" style="width:90px"><button class="btn ink" onclick="importTrend()">Базаға қосу</button></div>
 </div>
 <div class=sheet><h3>Үздік хуктар (shares / views)</h3>${(x.hook_top||[]).length?(x.hook_top||[]).map((h,i)=>`<div style="padding:8px 0;${i?"border-top:1px dashed var(--line)":""}"><div class=who><span class=chip>${esc(h.kind)}</span><b>${h.share_pct}% share</b><span class=sp></span><span class=when>${h.views} көрілім · ${h.shares}↗ · ${h.replies}💬</span></div><div style="font-size:13.5px;margin-top:4px">${esc(h.hook)}</div></div>`).join(""):`<div class=when>Статистика жиналғанда үздік хуктар осында шығады.</div>`}</div>
 <div class=sheet><h3>Ұқсас аккаунттар</h3><div class=chips>${(x.competitors||[]).map(c=>`<span class=chipx title="${esc(c.note||"")}">@${esc(c.username)}<button class=x style="width:26px;height:26px;font-size:15px" onclick="post('/api/competitor',{acct:XA(),op:'del',username:'${esc(c.username)}'},'Өшірілді')">×</button></span>`).join("")||`<span class=when>әзірге жоқ — төменнен қос</span>`}</div>
 <div class=row style="margin-top:12px"><input id=cu placeholder="@username" style="flex:1;min-width:110px"><input id=cn placeholder="ескертпе" style="flex:1;min-width:110px"><button class="btn ink" onclick="addComp()">Қосу</button></div>
 ${(x.similar||[]).length?`<div class=when style="margin:14px 0 8px">Іздеуде жиі шығатындар — бір басумен қос:</div><div class=chips>${x.similar.map(s=>`<button class="btn ghost" style="padding:5px 12px" onclick="addComp('${esc(s.username)}')">+ @${esc(s.username)} <span class=when>${s.n}</span></button>`).join("")}</div>`:""}</div>
 <div class=sheet><h3>Нарықтағы топ-посттар</h3>${(x.market||[]).slice(0,12).map((m,i)=>`<div style="padding:10px 0;${i?"border-top:1px dashed var(--line)":""}"><div class=who><b>@${esc(m.username)}</b><span class=chip>${esc(m.query||"")}</span><span class=sp></span><span class=when>${m.likes?"♥ "+m.likes:"#"+m.rank}</span>${m.permalink?`<a class=lnk href="${esc(m.permalink)}" target=_blank>↗</a>`:""}</div><div class=quote style="font-size:14.5px;margin-top:4px">${esc((m.text||"").slice(0,200))}</div></div>`).join("")||`<div class=when>Зерттеу басталғанда осында шығады.</div>`}</div></div></div>`}
});
{const _o=V.overview,_h=V.health;V.overview=()=>_o()+ovx();V.health=()=>hx()+_h()}
function setLead(a,pid,stage){const n=document.querySelector(`.note[data-acct="${CSS.escape(a)}"][data-pid="${CSS.escape(pid)}"]`);post('/api/lead',{acct:a,post_id:pid,stage,note:n?n.value:""},"Статус: "+ST[stage])}
function setNote(e){post('/api/lead',{acct:e.dataset.acct,post_id:e.dataset.pid,stage:e.dataset.stage,note:e.value},"Ескертпе сақталды ✓")}
async function diagSearch(){const r=await (await fetch('/api/diag_search',{method:"POST",body:JSON.stringify({acct:XA(),q:"эссе"})})).json();$("diagr").textContent=r.ok?`«${r.q}»: ${r.raw} нәтиже, ${r.others} бөгде, ${r.own} өзіміздікі`:("Қате: "+r.error);toast("Тексерілді")}
async function importTrend(){const text=($("ittxt").value||"").trim();if(text.length<10)return toast("Мәтінді толық енгізіңіз");EDIT=false;await post('/api/import_trend',{acct:$("ita").value,author:$("itau").value,tag:$("ittag").value,text,why:$("itwhy").value,likes:$("itlk").value||0},"Тренд базаға қосылды ✓");$("ittxt").value="";$("itwhy").value="";$("itau").value="";$("ittag").value="";$("itlk").value=""}
function ratePostBad(a,id){const n=prompt("Неге ұнамады? Қысқаша жаз (міндетті емес), агент мұндай пост жазбайды");if(n!==null)post('/api/post_rate',{acct:a,id,rating:-1,note:n},"Агент ескереді ✓")}
function rateBad(a,id){const n=prompt("Неге жаман? Қысқаша жаз, агент соны ескереді");if(n!==null)post('/api/rate',{acct:a,id,rating:-1,note:n},"Агент ескереді ✓")}
load(true);setInterval(()=>{const a=document.activeElement;if(!EDIT&&(!a||!["TEXTAREA","INPUT","SELECT"].includes(a.tagName)))load(false)},30000);
</script></body></html>
"""
