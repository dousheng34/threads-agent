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
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}.in{opacity:1;transform:none}}
</style></head><body>
<div class="wrap"><aside><div class="brand">Students<i>work</i></div><div class="hand">лидтер дәптері</div><div id="nav" style="display:contents"></div>
<div class="foot"><span class="dot"></span>агент жұмыс істеп тұр<br><span id="upd"></span></div></aside>
<main><div class="top"><div><h1 id="ttl"></h1><div class="sub" id="sub"></div></div><div class="sp"></div>
<div class="ctrl"><select id="acct"></select><label class="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="s" placeholder="Іздеу…"></label><a class="btn ghost" href="/export.csv">↓ CSV</a></div></div>
<div id="m"></div></main></div><div id="toast"></div>
<script>
const I={overview:'<path d="M3 13h4v8H3zM10 8h4v13h-4zM17 3h4v18h-4z"/>',leads:'<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6M17 11a3 3 0 1 0 0-6M22 21c0-3-2-5-5-5"/>',approvals:'<path d="M20 6 9 17l-5-5"/>',replies:'<path d="M21 12a8 8 0 0 1-12 7l-6 2 2-5a8 8 0 1 1 16-4z"/>',posts:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',health:'<path d="M3 12h4l3-8 4 16 3-8h4"/>'};
const T=[["overview","Шолу","Апта қалай өтті"],["leads","Лидтер","Ізденіспен табылған адамдар"],["approvals","Бекіту","Агент сенен рұқсат сұрайды"],["replies","Жауаптар","Бағала — агент үйренеді"],["posts","Посттар","Не жарияланды, қалай көрді"],["health","Денсаулық","Қателер мен оқиғалар"]];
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
 requestAnimationFrame(()=>{$("m").querySelectorAll(".track i").forEach(e=>e.style.width=e.dataset.w);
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
 <div class=who><b>@${esc(l.username)}</b><span class="pill ${s}">${ST[s]||s}</span>${l.service?`<span class=chip>${esc(l.service)}</span>`:""}${D.accounts.length>1?`<span class=chip>${esc(l.acct)}</span>`:""}<span class=sp></span><span class=when>${dt(l.ts)}</span>${l.permalink?`<a class=lnk href="${esc(l.permalink)}" target=_blank>Threads ↗</a>`:""}</div>
 <div class=quote>${esc((l.text||"").slice(0,320))}</div>${l.comment?`<div class=ours><span class=hand>біздің жауап</span>${esc(l.comment)}</div>`:""}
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
posts(){const P=F(D.posts);if(!P.length)return emp("пост жоқ","");return P.map(p=>`<div class=sheet><div class=who><span class=when>${dt(p.ts)}</span><span class=sp></span><div class=stat style="margin:0"><span>👁 <b>${p.views||0}</b></span><span>♥ <b>${p.likes||0}</b></span><span>💬 <b>${p.replies||0}</b></span><span>↗ <b>${p.shares||0}</b></span></div></div><div class=quote>${esc((p.text||"").slice(0,500))}</div></div>`).join("")},
health(){const E=F(D.events),er=E.filter(e=>e.level=="error");return `<div class=sheet style="display:flex;align-items:center;gap:14px"><span style="font-size:30px">${er.length?"⚠️":"🌿"}</span><div><h3 style="margin:0">${er.length?`Соңғы 7 күнде ${er.length} қате`:"Бәрі жақсы, қате жоқ"}</h3><div class=when>оқиғалар журналы төменде</div></div></div>`+E.map(e=>`<div class="ev ${esc(e.level)}">${dt(e.ts)} · ${esc(e.kind)} — ${esc(e.msg)}</div>`).join("")}
};
function setLead(a,pid,stage){const n=document.querySelector(`.note[data-acct="${CSS.escape(a)}"][data-pid="${CSS.escape(pid)}"]`);post('/api/lead',{acct:a,post_id:pid,stage,note:n?n.value:""},"Статус: "+ST[stage])}
function setNote(e){post('/api/lead',{acct:e.dataset.acct,post_id:e.dataset.pid,stage:e.dataset.stage,note:e.value},"Ескертпе сақталды ✓")}
function rateBad(a,id){const n=prompt("Неге жаман? Қысқаша жаз, агент соны ескереді");if(n!==null)post('/api/rate',{acct:a,id,rating:-1,note:n},"Агент ескереді ✓")}
load(true);setInterval(()=>{const a=document.activeElement;if(!a||!["TEXTAREA","INPUT","SELECT"].includes(a.tagName))load(false)},30000);
</script></body></html>
"""
