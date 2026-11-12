"""Admin panel: lead base, approval queue, reply ratings, stats, health. Reads every DATA/agent_*.db (all accounts on this volume)."""
import os, json, glob, time, sqlite3, base64, hmac, csv, io, threading, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DATA = os.environ.get("DATA_DIR", "/data")
PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

def accounts():
    return sorted(os.path.basename(f)[6:-3] for f in glob.glob(os.path.join(DATA, "agent_*.db")))

def conn(acct):
    if acct not in accounts(): raise ValueError("bad account")
    c = sqlite3.connect(os.path.join(DATA, f"agent_{acct}.db"), timeout=30); c.row_factory = sqlite3.Row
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

def collect():
    out = {"accounts": accounts(), "leads": [], "approvals": [], "replies": [], "posts": [], "events": [], "now": int(time.time())}
    wk = int(time.time()) - 7 * 86400
    for a in out["accounts"]:
        for r in q(a, "SELECT * FROM leads WHERE relevant=1 OR status='commented' ORDER BY ts DESC LIMIT 500"): r["acct"] = a; out["leads"].append(r)
        for r in q(a, "SELECT * FROM approvals ORDER BY (status='pending') DESC, ts DESC LIMIT 100"): r["acct"] = a; out["approvals"].append(r)
        for r in q(a, "SELECT r.*, f.rating, f.note FROM replies r LEFT JOIN feedback f ON f.reply_id=r.id ORDER BY r.ts DESC LIMIT 100"): r["acct"] = a; out["replies"].append(r)
        for r in q(a, "SELECT * FROM posts ORDER BY ts DESC LIMIT 60"): r["acct"] = a; out["posts"].append(r)
        for r in q(a, "SELECT * FROM events WHERE ts>? ORDER BY ts DESC LIMIT 60", (wk,)): r["acct"] = a; out["events"].append(r)
        out.setdefault("total", {})[a] = {"irrelevant": (q(a, "SELECT COUNT(*) n FROM leads WHERE relevant=0") or [{"n": 0}])[0]["n"]}
    return out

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
    elif path == "/api/rate":
        r = q(a, "SELECT comment, answer FROM replies WHERE id=?", (body["id"],)) or q(a, "SELECT comment, answer FROM replies WHERE reply_id=?", (body["id"],))
        if r:
            run(a, "INSERT OR REPLACE INTO feedback(reply_id, ts, rating, note, comment, answer) VALUES(?,?,?,?,?,?)",
                (body["id"], int(time.time()), int(body["rating"]), body.get("note", "")[:300], r[0]["comment"], r[0]["answer"]))
    return {"ok": True}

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
    def do_GET(self):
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
<title>Studentswork · Admin</title>
<style>
:root{--bg:#0b0d12;--card:#141823;--line:#222839;--tx:#e8ebf4;--mu:#8a93ab;--ac:#7c5cff;--ac2:#22d3ee;--ok:#34d399;--bad:#f87171;--warn:#fbbf24}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 500px at 80% -10%,#1b1740 0,transparent 60%),var(--bg);color:var(--tx);font:14px/1.5 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{display:flex;align-items:center;gap:14px;padding:18px 28px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#0b0d12cc;backdrop-filter:blur(12px);z-index:5;flex-wrap:wrap}
.logo{font-weight:800;font-size:18px;background:linear-gradient(90deg,var(--ac),var(--ac2));-webkit-background-clip:text;color:transparent}
nav{display:flex;gap:6px;flex-wrap:wrap}nav button{background:none;border:0;color:var(--mu);padding:8px 14px;border-radius:10px;cursor:pointer;font:inherit;font-weight:600}
nav button.on{background:var(--card);color:var(--tx);box-shadow:inset 0 0 0 1px var(--line)}nav .b{background:var(--bad);color:#fff;border-radius:99px;padding:0 7px;font-size:11px;margin-left:6px}
select,input,textarea{background:#0f1320;border:1px solid var(--line);color:var(--tx);border-radius:10px;padding:8px 10px;font:inherit;outline:none}input:focus,textarea:focus,select:focus{border-color:var(--ac)}
main{max-width:1180px;margin:0 auto;padding:24px 28px 80px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:22px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px}.kpi .n{font-size:30px;font-weight:800;letter-spacing:-1px}.kpi .l{color:var(--mu);font-size:12px;text-transform:uppercase;letter-spacing:.06em}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.sp{flex:1}
.tag{display:inline-block;padding:2px 9px;border-radius:99px;font-size:11px;font-weight:700;background:#222a40;color:var(--mu)}
.tag.new{background:#1d3b63;color:#7cc0ff}.tag.contacted{background:#3d3410;color:var(--warn)}.tag.won{background:#0f3a2a;color:var(--ok)}.tag.lost{background:#3b1c1c;color:var(--bad)}.tag.acc{background:#2a2250;color:#b6a5ff}
.mu{color:var(--mu)}.q{color:#c9d0e4;margin:8px 0;white-space:pre-wrap}.me{border-left:3px solid var(--ac);padding-left:10px;margin:8px 0;white-space:pre-wrap}
button.a{background:var(--ac);border:0;color:#fff;border-radius:10px;padding:7px 14px;font-weight:700;cursor:pointer}button.g{background:#222a40;border:0;color:var(--tx);border-radius:10px;padding:7px 12px;cursor:pointer}button.a.ok{background:var(--ok);color:#052}button.r{background:#3b1c1c;color:var(--bad);border:0;border-radius:10px;padding:7px 12px;cursor:pointer}
a{color:var(--ac2);text-decoration:none}h2{margin:6px 0 14px;font-size:20px}.empty{color:var(--mu);text-align:center;padding:50px}.ev{font-family:ui-monospace,monospace;font-size:12px}.ev.error{color:var(--bad)}
textarea{width:100%;min-height:64px}.bar{height:8px;border-radius:9px;background:#222a40;overflow:hidden}.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--ac),var(--ac2))}
</style></head><body>
<header><div class="logo">◆ Studentswork Admin</div><nav id="nav"></nav><div class="sp"></div><select id="acct"></select><input id="s" placeholder="Іздеу…" style="width:180px"><a href="/export.csv"><button class="g">CSV</button></a></header>
<main id="m"></main>
<script>
const T=[["overview","Шолу"],["leads","Лидтер"],["approvals","Бекіту"],["replies","Жауаптар"],["posts","Посттар"],["health","Денсаулық"]];
let D=null,tab=localStorage.tab||"overview",ac="all";
const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const dt=t=>new Date((t+18000)*1000).toISOString().slice(5,16).replace("T"," ");
async function load(){D=await (await fetch("/api/data")).json();render()}
async function post(p,b){await fetch(p,{method:"POST",body:JSON.stringify(b)});await load()}
const F=l=>l.filter(x=>(ac=="all"||x.acct==ac)&&(!$("s").value||JSON.stringify(x).toLowerCase().includes($("s").value.toLowerCase())));
function render(){
 const pend=D.approvals.filter(a=>a.status=="pending").length;
 $("nav").innerHTML=T.map(([k,n])=>`<button class="${tab==k?"on":""}" onclick="tab='${k}';localStorage.tab=tab;render()">${n}${k=="approvals"&&pend?`<span class=b>${pend}</span>`:""}</button>`).join("");
 $("acct").innerHTML='<option value="all">Барлық аккаунт</option>'+D.accounts.map(a=>`<option ${a==ac?"selected":""}>${a}</option>`).join("");
 $("acct").onchange=e=>{ac=e.target.value;render()};$("s").oninput=render;
 $("m").innerHTML=V[tab]();
}
const V={
overview(){const L=F(D.leads),P=F(D.posts),wk=D.now-7*86400,lw=L.filter(l=>l.ts>wk&&l.status=="commented");
 const views=P.filter(p=>p.ts>wk).reduce((s,p)=>s+(p.views||0),0),likes=P.filter(p=>p.ts>wk).reduce((s,p)=>s+(p.likes||0),0);
 const top=[...P].sort((a,b)=>(b.likes+3*b.replies+2*b.shares)-(a.likes+3*a.replies+2*a.shares)).slice(0,3);
 const st=k=>L.filter(l=>l.stage==k).length;
 return `<h2>Апталық есеп</h2><div class=grid>${[["Жаңа лид (7 күн)",lw.length],["Қаралым (7 күн)",views],["Лайк (7 күн)",likes],["Бекіту күтуде",D.approvals.filter(a=>a.status=="pending").length]].map(([l,n])=>`<div class=kpi><div class=n>${n}</div><div class=l>${l}</div></div>`).join("")}</div>
 <div class=card><b>Лид воронкасы</b>${[["new","Жаңа"],["contacted","Байланыстық"],["won","Тапсырыс алдық"],["lost","Жоғалды"]].map(([k,n])=>`<div style="margin:10px 0"><div class=row><span>${n}</span><span class=sp></span><b>${st(k)}</b></div><div class=bar><i style="width:${L.length?st(k)/L.length*100:0}%"></i></div></div>`).join("")}</div>
 <div class=card><b>Үздік посттар</b>${top.map(p=>`<div class=q>${esc(p.text.slice(0,220))}<div class=mu>♥ ${p.likes} · 💬 ${p.replies} · ↗ ${p.shares} · 👁 ${p.views}</div></div>`).join("")||'<div class=mu>Дерек әлі жоқ</div>'}</div>`},
leads(){const L=F(D.leads);if(!L.length)return'<div class=empty>Лид әлі жоқ. Ізденіс 10:00–22:00 жұмыс істейді.</div>';
 return `<h2>Лид базасы <span class=mu>· ${L.length}</span></h2>`+L.map(l=>`<div class=card><div class=row><b>@${esc(l.username)}</b><span class="tag acc">${esc(l.acct)}</span><span class="tag ${l.stage}">${{new:"Жаңа",contacted:"Байланыстық",won:"Тапсырыс",lost:"Жоғалды"}[l.stage]||l.stage}</span><span class=tag>${esc(l.service||"")}</span><span class=sp></span><span class=mu>${dt(l.ts)}</span><a href="${esc(l.permalink)}" target=_blank>Threads ↗</a></div>
 <div class=q>${esc(l.text.slice(0,300))}</div>${l.comment?`<div class=me>${esc(l.comment)}</div>`:""}
 <div class=row><select onchange="post('/api/lead',{acct:'${l.acct}',post_id:'${l.post_id}',stage:this.value,note:document.getElementById('n${l.post_id}').value})">${["new","contacted","won","lost"].map(s=>`<option value=${s} ${l.stage==s?"selected":""}>${{new:"Жаңа",contacted:"Байланыстық",won:"Тапсырыс",lost:"Жоғалды"}[s]}</option>`).join("")}</select>
 <input id="n${l.post_id}" class=sp value="${esc(l.note)}" placeholder="Ескертпе…" onchange="post('/api/lead',{acct:'${l.acct}',post_id:'${l.post_id}',stage:'${l.stage}',note:this.value})"></div></div>`).join("")},
approvals(){const A=F(D.approvals);if(!A.length)return'<div class=empty>Бекітуге жауап жоқ ✓</div>';
 return `<h2>Бекіту кезегі</h2>`+A.map(a=>`<div class=card><div class=row><b>@${esc(a.username)}</b><span class="tag acc">${esc(a.acct)}</span><span class=tag>${esc(a.reason)}</span><span class="tag ${a.status=="pending"?"contacted":a.status=="rejected"?"lost":"won"}">${a.status}</span><span class=sp></span><span class=mu>${dt(a.ts)}</span></div>
 <div class=q>«${esc(a.comment)}»</div>${a.status=="pending"?`<textarea id="a${a.id}${a.acct}">${esc(a.answer)}</textarea><div class=row style="margin-top:8px"><button class="a ok" onclick="post('/api/approval',{acct:'${a.acct}',id:${a.id},action:'approve',answer:document.getElementById('a${a.id}${a.acct}').value})">Жіберу</button><button class=r onclick="post('/api/approval',{acct:'${a.acct}',id:${a.id},action:'reject'})">Қабылдамау</button></div>`:`<div class=me>${esc(a.answer)}</div>`}</div>`).join("")},
replies(){const R=F(D.replies);if(!R.length)return'<div class=empty>Жауап әлі жоқ</div>';
 return `<h2>Жауаптар · бағала, агент үйренеді</h2>`+R.map(r=>`<div class=card><div class=row><b>@${esc(r.username)}</b><span class="tag acc">${esc(r.acct)}</span><span class=sp></span><span class=mu>${dt(r.ts)}</span></div><div class=q>«${esc(r.comment)}»</div><div class=me>${esc(r.answer)}</div>
 <div class=row><button class="${r.rating>0?"a ok":"g"}" onclick="post('/api/rate',{acct:'${r.acct}',id:'${r.id}',rating:1})">👍 Жақсы</button><button class="${r.rating<0?"r":"g"}" onclick="rateBad('${r.acct}','${r.id}')">👎 Жаман</button>${r.note?`<span class=mu>${esc(r.note)}</span>`:""}</div></div>`).join("")},
posts(){const P=F(D.posts);return `<h2>Посттар</h2>`+P.map(p=>`<div class=card><div class=row><span class="tag acc">${esc(p.acct)}</span><span class=mu>${dt(p.ts)}</span><span class=sp></span><span>👁 ${p.views} · ♥ ${p.likes} · 💬 ${p.replies} · ↗ ${p.shares}</span></div><div class=q>${esc(p.text.slice(0,400))}</div></div>`).join("")},
health(){const E=F(D.events);const er=E.filter(e=>e.level=="error");return `<h2>Денсаулық</h2><div class=card>${er.length?`<b style="color:var(--bad)">⚠ Соңғы 7 күнде ${er.length} қате</b>`:`<b style="color:var(--ok)">✓ Қате жоқ</b>`}</div>`+E.map(e=>`<div class="card ev ${e.level}">${dt(e.ts)} · ${esc(e.acct)} · ${esc(e.kind)}<br>${esc(e.msg)}</div>`).join("")}
};
function rateBad(a,id){const n=prompt("Неге жаман? (қысқаша, агент соны ескереді)");if(n!==null)post('/api/rate',{acct:a,id:id,rating:-1,note:n})}
load();setInterval(()=>{if(!document.activeElement||!["TEXTAREA","INPUT"].includes(document.activeElement.tagName))load()},30000);
</script></body></html>"""
