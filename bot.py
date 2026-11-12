#!/usr/bin/env python3
"""Threads AI agent (multi-account). Add --account <username> to any command.
  python3 bot.py draft               generate a post (no publish)
  python3 bot.py post [--text ".."]  generate (or use text) and publish (small random delay)
  python3 bot.py reply [--dry]       answer new comments on recent posts (reads text, photo, video)
  python3 bot.py learn               weekly self-review from post stats -> lessons file
  python3 bot.py refresh             refresh the long-lived Threads token
  python3 bot.py stats               update likes/replies of own posts in the database
  python3 bot.py monthplan [--force] build the 30-day content plan (Claude)
  python3 bot.py today               refine today's plan (Claude)
  python3 bot.py db                  short summary of the database (top posts, leads, plan)
"""
import os, sys, json, time, random, datetime, base64, subprocess, tempfile, sqlite3, re, requests

CODE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("DATA_DIR", CODE_DIR)  # token/state/lessons/persona live here (mount a volume)
# Multi-account: python3 bot.py <cmd> --account <threads_username>  (default: doushenggenshin)
ACCOUNT = sys.argv[sys.argv.index("--account") + 1] if "--account" in sys.argv else os.environ.get("THREADS_ACCOUNT", "doushenggenshin")
TOKEN_FILE = os.path.join(BASE, f"token_{ACCOUNT}.txt")
PERSONA_FILE = os.path.join(BASE, f"persona_{ACCOUNT}.md")
LESSONS_FILE = os.path.join(BASE, f"lessons_{ACCOUNT}.md")
STATE_FILE = os.path.join(BASE, f"state_{ACCOUNT}.json")
STYLE_FILE = os.path.join(BASE, f"style_{ACCOUNT}.md")
BUSINESS_FILE = os.path.join(BASE, f"business_{ACCOUNT}.md")
DB_FILE = os.path.join(BASE, f"agent_{ACCOUNT}.db")              # shared base: posts+stats, leads, topics, replies
CPLAN_FILE = os.path.join(BASE, f"content_plan_{ACCOUNT}.json")  # 30-day content plan + today's refined plan
GRAPH = "https://graph.threads.net/v1.0"
MODEL = "claude-sonnet-5-5"
MY_USERNAME = ACCOUNT
ALMATY = datetime.timezone(datetime.timedelta(hours=5))

# ---------------- helpers ----------------

def token():
    return open(TOKEN_FILE).read().strip()

def load_state():
    if os.path.exists(STATE_FILE):
        s = json.load(open(STATE_FILE))
    else:
        s = {}
    s.setdefault("replied", []); s.setdefault("posts", []); s.setdefault("reply_counts", {})
    s.setdefault("post_ids", [])
    s.setdefault("pending", {}); s.setdefault("people", {}); s.setdefault("followups", [])
    return s

def save_state(s):
    s["replied"] = s["replied"][-3000:]
    s["posts"] = s["posts"][-80:]
    s["post_ids"] = s["post_ids"][-80:]
    s["pending"] = dict(list(s["pending"].items())[-200:])
    s["people"] = dict(list(s["people"].items())[-300:])
    s["followups"] = s["followups"][-20:]
    json.dump(s, open(STATE_FILE, "w"), ensure_ascii=False, indent=1)

def read(path):
    return open(path).read() if os.path.exists(path) else ""

# ---------------- shared database (SQLite on the volume) ----------------

def db():
    c = sqlite3.connect(DB_FILE, timeout=30)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS posts(id TEXT PRIMARY KEY, ts INTEGER, kind TEXT, topic TEXT, text TEXT,
        views INTEGER DEFAULT 0, likes INTEGER DEFAULT 0, replies INTEGER DEFAULT 0, reposts INTEGER DEFAULT 0,
        quotes INTEGER DEFAULT 0, shares INTEGER DEFAULT 0, stats_ts INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS leads(post_id TEXT PRIMARY KEY, ts INTEGER, username TEXT, keyword TEXT, text TEXT,
        permalink TEXT, relevant INTEGER, lang TEXT, service TEXT, comment TEXT, comment_id TEXT, status TEXT);
    CREATE TABLE IF NOT EXISTS topics(ts INTEGER, day TEXT, kind TEXT, topic TEXT, post_id TEXT);
    CREATE TABLE IF NOT EXISTS replies(id TEXT PRIMARY KEY, ts INTEGER, post_id TEXT, username TEXT, comment TEXT,
        answer TEXT, reply_id TEXT);
    CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, comment_id TEXT, post_id TEXT,
        username TEXT, comment TEXT, answer TEXT, reason TEXT, status TEXT DEFAULT 'pending');
    CREATE TABLE IF NOT EXISTS feedback(reply_id TEXT PRIMARY KEY, ts INTEGER, rating INTEGER, note TEXT, comment TEXT, answer TEXT);
    CREATE TABLE IF NOT EXISTS events(ts INTEGER, level TEXT, kind TEXT, msg TEXT);
    """)
    for col in ("note TEXT DEFAULT ''", "stage TEXT DEFAULT 'new'"):
        try: c.execute("ALTER TABLE leads ADD COLUMN " + col)
        except Exception: pass
    return c

def log_event(level, kind, msg):
    db_exec("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)", (int(time.time()), level, kind, str(msg)[:600]))

RISKY = re.compile(r"(баға|бағас|прайс|қанша|цена|стоим|сколько|төле|оплат|предоплат|тапсырыс бер|заказ|договор|келісімшарт|"
                   r"\bии\b|\bжи\b|\bai\b|нейро|chatgpt|gpt|антиплагиат|плагиат|алдау|алаяқ|өтірік|обман|мошенн|развод|шағым|жалоб|возврат|қайтар)", re.I)

def feedback_block():
    good = db_rows("SELECT comment, answer FROM feedback WHERE rating>0 ORDER BY ts DESC LIMIT 6")
    bad = db_rows("SELECT comment, answer, note FROM feedback WHERE rating<0 ORDER BY ts DESC LIMIT 6")
    out = ""
    if good:
        out += "\nИЕСІНІҢ БЕКІТКЕН ЖАҚСЫ ЖАУАПТАРЫ (мәнерін үйрен, көшірме):\n" + "\n".join(f"- коммент: {c[:100]} → жауап: {a[:160]}" for c, a in good) + "\n"
    if bad:
        out += "\nЖАМАН деп белгіленген жауаптар (МҰНДАЙ ЖАЗБА):\n" + "\n".join(f"- коммент: {c[:100]} → жауап: {a[:160]} (неге жаман: {(n or '')[:120]})" for c, a, n in bad) + "\n"
    return out

def flush_approvals():
    """Replies approved (or edited) in the admin panel are published here."""
    for aid, cid, pid, user, com, ans in db_rows("SELECT id, comment_id, post_id, username, comment, answer FROM approvals WHERE status='approved' LIMIT 5"):
        try:
            rid = publish(ans, reply_to=cid)
            db_exec("UPDATE approvals SET status='sent' WHERE id=?", (aid,))
            db_exec("INSERT OR REPLACE INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)",
                    (cid, int(time.time()), pid, user, com[:500], ans, rid))
            print(json.dumps({"approved_sent": rid, "to": user}, ensure_ascii=False))
        except Exception as e:
            db_exec("UPDATE approvals SET status='error' WHERE id=?", (aid,)); log_event("error", "approval", e)

def db_exec(sql, args=()):
    try:
        c = db()
        with c:
            c.execute(sql, args)
        c.close()
    except Exception as e:
        print(json.dumps({"db_error": str(e)[:160]}))

def db_rows(sql, args=()):
    try:
        c = db(); rows = c.execute(sql, args).fetchall(); c.close(); return rows
    except Exception:
        return []

SCORE = "(likes + 3*replies + 2*reposts + 2*shares + quotes)"

def top_posts(n=5, kind=None):
    q = f"SELECT text, kind, likes, replies, reposts, shares, views FROM posts WHERE ts < ? AND {SCORE} > 0"
    a = [int(time.time()) - 12 * 3600]
    if kind:
        q += " AND kind = ?"; a.append(kind)
    return db_rows(q + f" ORDER BY {SCORE} DESC LIMIT ?", a + [n])

def recent_topics(n=80):
    return [r[0] for r in db_rows("SELECT topic FROM topics WHERE topic != '' ORDER BY ts DESC LIMIT ?", (n,))]

def fewshot_block(kind=None):
    """Best own posts (by likes/replies/shares) + competitor top posts, as style references."""
    rows = top_posts(3, kind) + top_posts(4)
    seen, lines = set(), []
    for t, k, lk, rp, rs, sh, vw in rows:
        if t in seen: continue
        seen.add(t)
        lines.append(f"- [{k or 'пост'} | {lk} лайк, {rp} жауап, {sh} жіберу] {t[:420]}")
        if len(lines) >= 5: break
    out = ""
    if lines:
        out += "\n\nБІЗДІҢ ЕҢ ЖАҚСЫ ПОСТТАРЫМЫЗ (базадан, нені ұнатқанын сезін, бірақ КӨШІРМЕ, тақырыбын қайталама):\n" + "\n".join(lines)
    out += "\n\nБӘСЕКЕЛЕСТЕРДІҢ ТОП-ПОСТТАРЫ (құрылымы мен ырғағы үшін, КӨШІРМЕ):\n" + "\n".join("- " + c for c in COMPETITOR_TOP)
    return out

COMPETITOR_TOP = [
    "[409 лайк, 226 жіберу] 🆘Студент болсаң, мына 5 нәрсені біліп жүр: / Презентация жасауға – Canva / Ғылыми дерек іздеуге – Google Scholar / Мәтінді тексеруге – Grammarly / PDF-пен жұмыс істеуге – iLovePDF / Әдебиеттерді рәсімдеуге – Zotero",
    "[1,1 мың лайк, 951 жіберу] Мақала жазуға көмектесетін 7 пайдалы сайт: 1. Google Scholar — ғылыми мақалаларды іздеуге 2. ResearchRabbit — байланысты зерттеулерді табуға 3. Connected Papers — ұқсас еңбектерді табуға 4. Semantic Scholar 5. Zotero — библиографияны реттеуге ...",
    "[522 лайк, 313 жіберу] 📝 Ғылыми мақала жазып жүргендерге пайдалы сайттар 📌 / 🔎 Google Scholar / 📚 OpenAlex / 🌐 DOAJ / 📖 CORE / 🔬 Semantic Scholar / 📑 Crossref / 📊 Our World in Data / 📈 Statista",
    "[114 лайк, 26 жауап] Студенттер, бір презентация жасауға қанша уақыттарың кетеді? 😭 Менде 2 сағат, иногда даже 3 сағат кетеді, нормба бұл. Сендер өздерің жасайсыңдар ма, әлде біреуге тапсырасыңдар ма?",
    "[182 лайк] ‼️Мақала жазуға бір сағат қалса тыңда: 1) Гугл академияға кір; 2) Ақпаратты ағылшын тілінен ал; 3) Аудар, перефраз қолдан; 4) Ғылыми стильде жаз; 5) Аңдатпа, кілт сөз, әдебиет 🤫 ‼️Ескерту: толық мақалаға бірнеше күн кетеді",
    "[8 мың лайк, 72 жауап] 🆘Қыздааар, ақша болса ең алдымен: 1) Жылына 2 рет чек-ап; 2) тіс тексеру; 3) Массаж айына 1 рет ... 10) Саяхаттт💚 (ұзын 10 пункттік релатабельді тізім)",
    "[1,5 мың лайк, 956 жіберу] Пайдалы құралдар: ① Perplexity ② Gamma ③ Tome ④ Descript ... ⑮ RecCloud (нөмірленген 15 құрал, әрқайсысына 2-3 сөз)",
]

def claude(system, content, max_tokens=1200, timeout=120):
    key = os.environ["CLAUDE_API_KEY"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    body = {"model": MODEL, "max_tokens": max(max_tokens, 800), "system": system,
            "messages": [{"role": "user", "content": content}], "thinking": {"type": "between_tools"}}
    for attempt in range(3):
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=body, timeout=timeout,
        )
        if r.status_code == 400 and "thinking" in r.text and "thinking" in body:
            body.pop("thinking"); continue          # model without that setting
        if r.status_code in (429, 500, 529):
            time.sleep(10 * (attempt + 1)); continue
        r.raise_for_status()
        txt = "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text").strip()
        if txt:
            return txt
    return ""

def _retry(fn, tries=3):
    for i in range(tries):
        try:
            return fn()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))

def g(path, **params):
    params["access_token"] = token()
    def call():
        r = requests.get(f"{GRAPH}/{path}", params=params, timeout=45)
        if not r.ok:
            raise RuntimeError(f"Threads {r.status_code} on {path}: {r.text[:300]}")
        return r.json()
    return _retry(call)

def publish(text, reply_to=None, poll=None):
    t = token()
    data = {"media_type": "TEXT", "text": text[:500], "access_token": t}
    if reply_to:
        data["reply_to_id"] = reply_to
    if poll:
        data["poll_attachment"] = json.dumps({k: v[:25] for k, v in zip(("option_a", "option_b", "option_c", "option_d"), poll)}, ensure_ascii=False)
    r = _retry(lambda: requests.post(f"{GRAPH}/me/threads", data=data, timeout=45))
    r.raise_for_status()
    cid = r.json()["id"]
    time.sleep(4)
    r = _retry(lambda: requests.post(f"{GRAPH}/me/threads_publish", data={"creation_id": cid, "access_token": t}, timeout=45))
    r.raise_for_status()
    return r.json()["id"]

# ---------------- human-like behaviour ----------------

WEEKDAY_MOOD = ["дүйсенбі, апта басы, ауыр", "сейсенбі, жұмыс ырғағында", "сәрсенбі, аптаның ортасы",
                "бейсенбі, демалысқа жақын", "жұма, көңіл-күй жақсы", "сенбі, демалыс", "жексенбі, ертең тағы дүйсенбі"]
HOLIDAYS = {(1, 1): "Жаңа жыл", (1, 2): "Жаңа жыл", (3, 8): "8 наурыз", (3, 21): "Наурыз", (3, 22): "Наурыз", (3, 23): "Наурыз",
            (5, 1): "1 мамыр", (5, 7): "Отан қорғаушы күні", (5, 9): "Жеңіс күні", (7, 6): "Астана күні",
            (8, 30): "Конституция күні", (10, 25): "Республика күні", (12, 1): "Тұңғыш Президент күні",
            (12, 16): "Тәуелсіздік күні", (12, 17): "Тәуелсіздік күні"}

def weather_kz():
    try:
        r = requests.get("https://api.open-meteo.com/v1/forecast",
                         params={"latitude": 43.25, "longitude": 76.95, "current": "temperature_2m,weather_code", "timezone": "Asia/Almaty"}, timeout=10)
        c = r.json()["current"]; code = c["weather_code"]; t = round(c["temperature_2m"])
        w = ("ашық" if code in (0, 1) else "бұлтты" if code in (2, 3) else "тұман" if code in (45, 48)
             else "жаңбыр" if 51 <= code <= 67 or 80 <= code <= 82 else "қар" if 71 <= code <= 77 or code in (85, 86)
             else "найзағай" if code >= 95 else "")
        return f"Алматыда қазір {t:+d}°C, {w}".strip(", ")
    except Exception:
        return ""

def almaty_context():
    now = datetime.datetime.now(ALMATY)
    parts = [weather_kz(), "Бүгін " + WEEKDAY_MOOD[now.weekday()]]
    h = HOLIDAYS.get((now.month, now.day))
    tm = now + datetime.timedelta(days=1)
    if h: parts.append(f"Бүгін мереке: {h}")
    elif (tm.month, tm.day) in HOLIDAYS: parts.append(f"Ертең мереке: {HOLIDAYS[(tm.month, tm.day)]}")
    return ". ".join(p for p in parts if p)

def humanize(text):
    """Rare tiny typo, like quick typing on a phone."""
    if is_biz() or len(text) < 14 or random.random() > 0.07:
        return text
    words = [m for m in re.finditer(r"[A-Za-zА-Яа-яӘәҒғҚқҢңӨөҰұҮүҺһІі]{5,}", text)]
    if not words:
        return text
    m = random.choice(words); w = m.group(0); i = random.randint(1, len(w) - 3)
    w2 = w[:i] + w[i + 1] + w[i] + w[i + 2:]
    return text[:m.start()] + w2 + text[m.end():]

def reply_due(now_ts):
    """Diyas rule: every reply goes out 2-5 minutes after the comment is first seen, any time of day."""
    return now_ts + random.randint(120, 300)

LAST_KIND = {"v": ""}

def is_biz():
    return os.path.exists(BUSINESS_FILE)


# ---------------- media (photo / video) ----------------

def _img_block(data, mime):
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}

def media_blocks(item):
    """Turn a reply's photo/video/gif/carousel into image blocks Claude can see."""
    blocks, notes = [], []
    mt = (item.get("media_type") or "").upper()
    urls = []
    if mt in ("IMAGE", "IMAGE_POST") and item.get("media_url"):
        urls.append(("img", item["media_url"]))
    elif mt in ("VIDEO", "VIDEO_POST") and item.get("media_url"):
        urls.append(("vid", item["media_url"]))
    elif mt.startswith("CAROUSEL"):
        for ch in (item.get("children") or {}).get("data", [])[:4]:
            if ch.get("media_url"):
                urls.append(("vid" if (ch.get("media_type") or "").upper().startswith("VIDEO") else "img", ch["media_url"]))
    if item.get("gif_url"):
        urls.append(("vid", item["gif_url"]))
    for kind, u in urls[:4]:
        try:
            raw = requests.get(u, timeout=60).content
            if kind == "img":
                mime = "image/png" if raw[:4] == b"\x89PNG" else ("image/webp" if raw[8:12] == b"WEBP" else "image/jpeg")
                blocks.append(_img_block(raw, mime))
            else:
                with tempfile.TemporaryDirectory() as d:
                    vp = os.path.join(d, "v.mp4"); open(vp, "wb").write(raw)
                    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", vp, "-vf", "fps=1/3,scale=640:-1",
                                    "-frames:v", "4", os.path.join(d, "f%02d.jpg")], timeout=120)
                    frames = sorted(f for f in os.listdir(d) if f.endswith(".jpg"))
                    for f in frames:
                        blocks.append(_img_block(open(os.path.join(d, f), "rb").read(), "image/jpeg"))
                    if frames:
                        notes.append(f"(видеодан {len(frames)} кадр алынды)")
        except Exception as e:
            notes.append(f"(медианы ашу мүмкін болмады: {str(e)[:80]})")
    return blocks, " ".join(notes)

# ---------------- prompts ----------------

def style_block():
    """Style guide (sections 1-4) + a fresh random sample of real-style examples each call."""
    s = read(STYLE_FILE)
    if not s:
        return ""
    i5, i6 = s.find("## 5"), s.find("## 6")
    guide = s[:i5] if i5 > 0 else s
    posts = [l[2:] for l in (s[i5:i6] if i5 > 0 and i6 > i5 else "").splitlines() if l.startswith("- ")]
    dials = [l[2:] for l in (s[i6:] if i6 > 0 else "").splitlines() if l.startswith("- ")]
    ex = "\n\nМЫСАЛ-ПОСТТАР (сезіну үшін, КӨШІРМЕ):\n" + "\n".join("- " + p for p in random.sample(posts, min(10, len(posts))))
    ex += "\n\nМЫСАЛ-ЖАУАПТАР (коммент → жауап):\n" + "\n".join("- " + d for d in random.sample(dials, min(14, len(dials))))
    return "\n\nСТИЛЬ НҰСҚАУЛЫҒЫ (нақты қазақстандық қолданушылардан):\n" + guide + ex

def system_prompt():
    lessons = read(LESSONS_FILE)
    if is_biz():
        return (
            "Сен Threads-те Studentswork командасының аккаунтын жүргізіп отырсың (студенттерге академиялық қызмет). Дауыс: «біз». "
            "Тілі: табиғи, тірі қазақша (қажет жерде орысша сөз араласады), қысқа, жылы, студентпен бір деңгейде. Калька мен ИИ-стиль жоқ.\n\n"
            "ҚАТАҢ ЕРЕЖЕЛЕР:\n"
            "1. Баға, мерзім, акция шарты, көрсеткіштер тек БИЗНЕС-ДЕРЕКТЕР бөлімінен. Ойдан ештеңе қоспа. Білмесең «менеджер WhatsApp-та нақтылайды» деп [OWNER] қос.\n"
            "2. Тапсырыс WhatsApp арқылы (профильдегі сілтеме). Комментке телефон нөмірін жазба.\n"
            "3. «Мен ИИ-мын» деп те, «мен адаммын» деп те айтпа. Біреу шын сұраса: «бұл команданың аккаунты, тапсырысты менеджер қабылдайды» + [OWNER].\n"
            "4. Сұраққа нақты жауап бер, қысымсыз, сыпайы, сатуға итермелеме.\n"
            "5. Тек дайын мәтінді қайтар (тырнақшасыз, түсініктемесіз). Пост форматында тізім мен нөмірлеуге рұқсат.\n\n"
            "МІНЕЗ:\n" + read(PERSONA_FILE) + "\n\nБИЗНЕС-ДЕРЕКТЕР:\n" + read(BUSINESS_FILE) + style_block()
            + ("\n\nӨЗ ТӘЖІРИБЕҢНЕН САБАҚТАР:\n" + lessons if lessons else "")
        )
    return (
        "Сен Threads-те өз аккаунтын жүргізіп отырған қазақ жігітісің. Ойыңды тікелей қазақша құр, орысшадан аударма жасама. "
        "Қазақ тілін C1 деңгейінде меңгергенсің: грамматика дұрыс, сөз тіркестері табиғи, калька жоқ.\n\n"
        "ҚАТАҢ ЕРЕЖЕЛЕР:\n"
        "1. Ойдан факт шығарма. Пост пен комментте жоқ нақты дерек (баға, күн, адам аты, статистика, оқиға) білмесең, ойдан құрастырма. "
        "Білмесең адамша айт: 'нақты білмеймін, қарап көрейін', 'оны дәл айта алмаймын'.\n"
        "2. Ешқашан 'мен ИИ-мын', 'тіл моделімін', 'менің мүмкіндігім жоқ', 'көмектесуге қуаныштымын' деме. "
        "Бір нәрсені істей алмасаң, адамша сыпайы түрде кейінге қалдыр: 'қазір қолым бос емес, кейін жазамын', "
        "'бұл жағын менің досым жақсы біледі, ол сізбен хабарласады'. Мұндай жағдайда жауаптың соңына [OWNER] белгісін қос.\n"
        "3. Біреу шын ниетпен 'сен ботсың ба / адамсың ба' деп сұраса, өтірік айтпа: 'аккаунтты жүргізуге көмекші қолданамын, "
        "иесі кейін өзі жазады' деген мағынада қысқа, жеңіл жауап бер және [OWNER] қос.\n"
        "4. Жауап логикалы, нақты, кәсіби әрі жылы болсын. Сұраққа тура жауап бер.\n"
        "5. Тек дайын мәтінді қайтар: тырнақшасыз, түсініктемесіз, тізімсіз, хэштег үйіндісіз. Эмодзиді адамша, орынды жерде қолдан.\n\n"
        "МІНЕЗ:\n" + read(PERSONA_FILE) + style_block() + ("\n\nӨЗ ТӘЖІРИБЕҢНЕН САБАҚТАР:\n" + lessons if lessons else "")
    )

REVIEW = (
    "Сен қазақ тілінің редакторы және әлеуметтік желі маманысың. Төмендегі мәтінді тексер:\n"
    "- қазақ грамматикасы мен сөз қолданысы C1 деңгейінде ме, калька бар ма;\n"
    "- ИИ жазғандай көріне ме (тым ресми, тым мінсіз, 'Әрине', тізім, симметрия);\n"
    "- ойдан шығарылған нақты факт бар ма;\n"
    "- контекстке логикалы сай ма;\n- тым тегіс, тым толық, тым сыпайы болса, қысқартып, адамша бұзып бер (кіші әріп, жеңіл емле), бірақ мағынасын сақта.\n"
    "Егер бәрі жақсы болса, мәтінді өзгеріссіз қайтар. Болмаса, сол мағынада, сол ұзындықта түзетілген нұсқасын ғана қайтар. "
    "[OWNER] немесе SKIP белгісі болса, сақта. Тек соңғы мәтінді жаз."
)

REVIEW_BIZ = (
    "Сен редакторсың (қазақ және орыс тілі) және Threads маманысың. Төмендегі мәтінді тексер:\n"
    "- емле, грамматика, тыныс белгісі дұрыс па (қазақ әріптері ә ғ қ ң ө ұ ү һ і толық), калька жоқ па;\n"
    "- тірі адам жазғандай ма: шаблонды «Әрине!», «Керемет сұрақ!», «Қуанышты көмектесеміз» сияқты ИИ-стиль сөздер болмасын, тым ресми болса жеңілдет;\n"
    "- ойдан шығарылған нақты факт, баға, көрсеткіш жоқ па; контекстке логикалы сай ма;\n"
    "- МАҒЫНА: адам оқыса бірден түсінікті ме? Түсініксіз, мағынасыз, бос әрі жасанды сөз тіркесі болса (мысалы «қайсың керек болар екен»), қарапайым нақты сөзбен қайта жаз. Мағынасыз бос комментке жауап қажет болмаса SKIP қайтар;\n"
    "МӘТІН ТІЛІН ӨЗГЕРТПЕ: орысша болса орысша, қазақша болса қазақша қалсын. Пост құрылымын (тізім, нөмірлеу, эмодзи-хук, жол үзілімі) сақта. "
    "Бәрі жақсы болса, өзгеріссіз қайтар, болмаса түзетілген нұсқасын ғана қайтар. [OWNER] немесе SKIP белгісі болса, сақта. Тек соңғы мәтінді жаз."
)

def reviewed(text, context):
    if not text or text.strip().upper() == "SKIP":
        return text
    ctx2 = context + ("\nБағалар мен сандарды ӨЗГЕРТПЕ." if is_biz() else "")
    out = claude(REVIEW_BIZ if is_biz() else REVIEW, f"КОНТЕКСТ:\n{ctx2}\n\nМӘТІН:\n{text}", 1000) or text
    if re.search(r"[а-яәғқңөұүһіА-ЯӘҒҚҢӨҰҮҺІ][a-zA-Z]|[a-zA-Z][а-яәғқңөұүһі]", out):
        fix = claude(REVIEW_BIZ if is_biz() else REVIEW, "Мәтінде латын және кирилл әріптері араласып кеткен сөз бар, түзет.\n\nМӘТІН:\n" + out, 1000)
        out = fix or out
    return out

# ---------------- content plan: 30 days + refined day plan ----------------

FORMATS = {
    "пайдалы тізім": "Студенттерге пайдалы 5-10 пунктті тізім: тақырып жолы (хук) + әр жолда бір НАҚТЫ бар құрал/сайт/әдіс және 3-8 сөз түсініктеме (Google Scholar, Zotero, Canva, Grammarly, iLovePDF, Semantic Scholar, Connected Papers, ResearchRabbit, OpenAlex, CORE, DOAJ, Crossref, Notion, Anki, Quizlet, Desmos, GeoGebra, Unsplash, Flaticon сияқты; ойдан сайт атауын қоспа). Нөмірлеу немесе эмодзи-маркер.",
    "SOS-тізім": "«🆘» хукпен басталатын қысқа релатабельді тізім (5-10 пункт, әр пункт бір жол): «🆘Студент болсаң, мына 5 нәрсені біліп жүр:», «🆘Сессия алдында міндетті түрде:» сияқты. Оқуға 10 секунд, сақтағың келетіндей.",
    "студент сұрағы": "Студенттің ауырған жерін басатын бір сұрақ-пост (презентацияға қанша уақыт кетеді, қай пән қадады, дедлайнды қалай қуасың). Алдымен өз жауабыңды бер («менде 2-3 сағат кетеді»), сосын «сендер ше?» деп сұра. 1-3 сөйлем, орыс сөзі табиғи араласа болады.",
    "мини-оқиға": "Студенттік өмірден 2-4 сөйлемдік мини-оқиға (түнгі 3-те курстық, куратордың хабарламасы, РК алдындағы паника). Соңы күлкілі немесе жылы, соңғы жолда жеңіл сұрақ. Нақты адам аты мен ойдан факт жоқ.",
    "сауалнама": "Сауалнама-пост: бір қысқа сұрақ (1-2 сөйлем) және ең соңғы жолда міндетті түрде: POLL: нұсқа1 | нұсқа2 | нұсқа3 (2-4 нұсқа, әрқайсысы 25 таңбадан қысқа). Мысалы: презентацияны өзің жасайсың ба, әлде тапсырасың ба.",
    "кеңес қадамдар": "Бір нақты жағдайға 4-6 қадамдық кеңес («‼️Мақалаға бір сағат қалса тыңда:», «📝Эссені 5 қадамда»). Нақты, шынайы, соңында бір жолдық ескерту.",
    "студенттік әзіл": "Студент өміріндегі күлкілі жағдай немесе «досыңды белгіле» пост. 1-2 сөйлем, мем-тон.",
    "прайс": "Прайстан 6-8 ең сұранысты позицияны БАҒАСЫМЕН ДӘЛ көшіріп «💸 ПРАЙС» постын жаз, соңында «тапсырыс WhatsApp арқылы, профильдегі сілтеме». Бағаны өзгертпе.",
    "стипендия": "84 000 теңге ай сайынғы стипендия акциясы туралы қысқа қызықты пост (шарттарды БИЗНЕС-ДЕРЕКТЕР бойынша өзгертпей), соңында «толық ақпарат парақшада».",
    "қызмет туралы": "Бір нақты қызмет туралы жұмсақ сату посты (мысалы курстық, ҚМЖ, дипломдық презентация): студенттің мәселесі → біз шеше аламыз → WhatsApp профильде. Баға тек прайстан, қысым жоқ, 2-4 сөйлем.",
}
SALES = ("прайс", "стипендия", "қызмет туралы")

def _json_from(txt):
    try:
        return json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
    except Exception:
        return None

def load_cplan():
    try:
        return json.load(open(CPLAN_FILE))
    except Exception:
        return {}

def save_cplan(p):
    tmp = CPLAN_FILE + ".tmp"
    json.dump(p, open(tmp, "w"), ensure_ascii=False, indent=1)
    os.replace(tmp, CPLAN_FILE)

def _perf_summary():
    rows = db_rows(f"SELECT kind, COUNT(*), AVG(likes), AVG(replies), AVG(shares) FROM posts WHERE kind != '' GROUP BY kind ORDER BY AVG{SCORE} DESC")
    return "\n".join(f"- {k}: {n} пост, орташа {lk or 0:.0f} лайк, {rp or 0:.1f} жауап, {sh or 0:.1f} жіберу" for k, n, lk, rp, sh in rows) or "(статистика әлі жоқ)"

def cmd_monthplan(force=False):
    """Once a month (or when the plan is about to run out): Claude writes a 30-day plan, saved on the volume."""
    if not is_biz():
        return {"monthplan": "skipped (not a business account)"}
    p = load_cplan()
    today = datetime.datetime.now(ALMATY).date()
    last = (p.get("days") or [{}])[-1].get("date", "")
    if not force and last and last >= (today + datetime.timedelta(days=3)).isoformat():
        return {"monthplan": "ok", "until": last}
    used = recent_topics(120)
    days = []
    for chunk in range(3):
        start = today + datetime.timedelta(days=10 * chunk)
        dates = [start + datetime.timedelta(days=i) for i in range(10)]
        info = "\n".join(f"{d.isoformat()} ({WEEKDAY_MOOD[d.weekday()].split(',')[0]})" + (f", мереке: {HOLIDAYS[(d.month, d.day)]}" if (d.month, d.day) in HOLIDAYS else "") for d in dates)
        planned = [i.get("topic", "") for d in days for i in d.get("ideas", [])]
        prompt = (
            "Studentswork.kz Threads аккаунтына 10 күндік контент-жоспар құр. Аудитория: Қазақстан студенттері (колледж, университет, магистратура), мұғалімдер (ҚМЖ).\n"
            f"Күндер:\n{info}\n\nФОРМАТТАР (тек осы атаулар):\n" + "\n".join(f"- {k}: {v[:140]}" for k, v in FORMATS.items())
            + "\n\nЕРЕЖЕЛЕР:\n- Әр күнге бір тақырып-идея (theme) және 8 пост идеясы.\n"
            "- Сату мен контентті кезектестір: күніне ең көбі 2 сату посты (прайс/стипендия/қызмет туралы), қалғаны пайдалы немесе қызықты контент. Прайс аптасына 1-2 рет, стипендия 2-3 күнде бір рет.\n"
            "- Форматтар араласып тұрсын: бір күнде бір формат 2 реттен артық емес, қатарынан бір формат келмесін. Пайдалы тізім мен SOS-тізім жиі (олар ең көп лайк пен жіберу жинайды), сауалнама мен студент сұрағы күн сайын.\n"
            "- Оқу күнтізбесін ескер: семестр басы, РК/рубежка, сессия, курстық пен дипломның дедлайны, каникул, мерекелер.\n"
            "- ТАҚЫРЫП ҚАЙТАЛАНБАСЫН: төмендегі бұрынғы тақырыптар мен жоспарланғандарды қайталама, әр идея нақты әрі бірегей болсын.\n"
            f"\nСТАТИСТИКА (қай формат жақсы жұмыс істейді):\n{_perf_summary()}\n"
            "\nБҰРЫН БОЛҒАН/ЖОСПАРЛАНҒАН ТАҚЫРЫПТАР:\n" + "\n".join("- " + t for t in (used + planned)[-150:]) +
            '\n\nТек JSON қайтар: {"days":[{"date":"YYYY-MM-DD","theme":"...","ideas":[{"format":"...","topic":"қысқа нақты тақырып, 5-12 сөз"}]}]}'
        )
        got = None
        for _ in range(2):
            got = _json_from(claude("Сен SMM-стратег және контент-жоспарлаушысың. Тек жарамды JSON қайтарасың.", prompt, 9000, timeout=300) or "")
            if got and got.get("days"):
                break
        for d in (got or {}).get("days", [])[:10]:
            d["ideas"] = [i for i in d.get("ideas", []) if i.get("format") in FORMATS and i.get("topic")]
            if d.get("date") and d["ideas"]:
                days.append(d)
    if not days:
        return {"monthplan": "failed"}
    keep_today = p.get("today") if (p.get("today") or {}).get("date") == today.isoformat() else None
    p = {"created": today.isoformat(), "days": days, "today": keep_today}
    save_cplan(p)
    return {"monthplan": "created", "days": len(days), "from": days[0]["date"], "until": days[-1]["date"],
            "ideas": sum(len(d["ideas"]) for d in days)}

def cmd_today(n=9, force=False):
    """Every morning: refine today's ideas from the month plan with fresh stats, weather, weekday."""
    if not is_biz():
        return {"today": "skipped"}
    p = load_cplan(); now = datetime.datetime.now(ALMATY); day = now.date().isoformat()
    if not force and (p.get("today") or {}).get("date") == day:
        return {"today": "ok"}
    base = next((d for d in p.get("days", []) if d.get("date") == day), None)
    yest = db_rows(f"SELECT kind, topic, likes, replies, shares FROM posts WHERE ts > ? ORDER BY {SCORE} DESC LIMIT 12",
                   (int(time.time()) - 36 * 3600,))
    prompt = (
        f"Бүгін {day}, {WEEKDAY_MOOD[now.weekday()]}. {almaty_context()}.\n"
        f"Айлық жоспардағы бүгінгі күн: {json.dumps(base, ensure_ascii=False) if base else '(жоқ, өзің құр)'}\n"
        "Кешегі посттардың нәтижесі:\n" + ("\n".join(f"- {k} | {t} | {lk} лайк, {rp} жауап, {sh} жіберу" for k, t, lk, rp, sh in yest) or "(жоқ)")
        + f"\n\nФОРМАТ НӘТИЖЕЛЕРІ:\n{_perf_summary()}\n"
        "\nСоңғы тақырыптар (қайталама):\n" + "\n".join("- " + t for t in recent_topics(40))
        + f"\n\nОсы негізде бүгінге дәл {n} пост идеясын нақтыла: жақсы жұмыс істеген форматты көбірек, нашарын азырақ; "
        "сату посттары ең көбі 2, қатар тұрмасын; әр идеяға нақты бұрыш (angle: хук немесе бірінші жол идеясы) қос. Форматтар тек: "
        + ", ".join(FORMATS) + '.\nТек JSON: {"theme":"...","ideas":[{"format":"...","topic":"...","angle":"..."}]}'
    )
    got = _json_from(claude("Сен SMM-стратегсің. Тек жарамды JSON қайтарасың.", prompt, 3000, timeout=200) or "")
    ideas = [i for i in (got or {}).get("ideas", []) if i.get("format") in FORMATS and i.get("topic")]
    if not ideas and base:
        ideas = base.get("ideas", [])
    if not ideas:
        return {"today": "failed"}
    p = load_cplan()
    p["today"] = {"date": day, "theme": (got or base or {}).get("theme", ""), "ideas": ideas, "used": []}
    save_cplan(p)
    return {"today": "refined", "theme": p["today"]["theme"], "ideas": [f"{i['format']}: {i['topic']}" for i in ideas]}

def next_idea():
    p = load_cplan(); day = datetime.datetime.now(ALMATY).date().isoformat()
    t = p.get("today") or {}
    if t.get("date") == day:
        for k, i in enumerate(t.get("ideas", [])):
            if k not in t.get("used", []):
                return k, i
    base = next((d for d in p.get("days", []) if d.get("date") == day), None)
    if base:
        used = (p.get("used_base") or {}).get(day, [])
        for k, i in enumerate(base.get("ideas", [])):
            if k not in used:
                return 100 + k, i
    return None, None

def mark_idea(k):
    if k is None:
        return
    p = load_cplan(); day = datetime.datetime.now(ALMATY).date().isoformat()
    if k < 100 and (p.get("today") or {}).get("date") == day:
        p["today"].setdefault("used", []).append(k)
    elif k >= 100:
        ub = p.setdefault("used_base", {}); ub = {d: v for d, v in ub.items() if d == day}
        ub.setdefault(day, []).append(k - 100); p["used_base"] = ub
    save_cplan(p)

def split_poll(t):
    lines = t.strip().splitlines(); poll = None
    for j in range(len(lines) - 1, -1, -1):
        m = re.match(r"\s*(POLL|ОПРОС|САУАЛНАМА)\s*:\s*(.+)", lines[j], re.I)
        if m:
            opts = [o.strip(" -•") for o in m.group(2).split("|") if o.strip(" -•")]
            if 2 <= len(opts) <= 4:
                poll = [o[:25] for o in opts]
            del lines[j]; break
    return "\n".join(lines).strip(), poll

# ---------------- commands ----------------

LAST_META = {"kind": "", "topic": "", "poll": None}

def make_post_biz():
    s = load_state()
    recent = "\n".join(f"- {p[:120]}" for p in s["posts"][-12:]) or "(әлі жоқ)"
    now = datetime.datetime.now(ALMATY)
    k_idea, idea = next_idea()
    if idea:
        kind = idea["format"]; topic = idea.get("topic", ""); angle = idea.get("angle", "")
    else:                                               # no plan yet: weighted random format
        last_kinds = s.setdefault("kinds", [])[-4:]
        w = {"пайдалы тізім": 22, "SOS-тізім": 16, "студент сұрағы": 18, "мини-оқиға": 10, "сауалнама": 10,
             "кеңес қадамдар": 8, "студенттік әзіл": 6, "прайс": 5, "стипендия": 5}
        pool = [k for k in w if not (k in SALES and k in last_kinds) and k != (last_kinds[-1:] or [""])[0]]
        kind = random.choices(pool, weights=[w[k] for k in pool])[0]; topic = ""; angle = ""
    LAST_KIND["v"] = kind
    user = (
        f"Бүгін: {now:%Y-%m-%d}, {WEEKDAY_MOOD[now.weekday()]}, Алматы уақыты {now:%H:%M}.\n"
        f"Пост форматы: {kind}.\nФормат талабы: {FORMATS[kind]}\n"
        + (f"Тақырып: {topic}\n" if topic else "") + (f"Бұрыш/хук идеясы: {angle}\n" if angle else "")
        + f"Соңғы посттарың (тақырыбын да, бірінші жолын да қайталама):\n{recent}\n"
        + fewshot_block(kind)
        + "\n\nКРЕАТИВ: рекомендацияға түсетіндей бірінші жолы күшті болсын (сан, 🆘/‼️/📌, релатабельді сұрақ). Сақтағың, досыңа жібергің келетіндей пайдалы не күлкілі болсын. "
        "Шаблонды кіріспе, хэштег үйіндісі жоқ. Тек пост мәтінін жаз, 450 таңбадан аз. Нақты сан/баға/мәлімет ойдан шығарма."
    )
    for _ in range(3):
        t = claude(system_prompt(), user, 1500)
        if t and len(t) > 20:
            body, poll = split_poll(t)
            if kind == "сауалнама" and not poll:
                poll = None
            s["kinds"] = (s.get("kinds", []) + [kind])[-10:]; save_state(s)
            mark_idea(k_idea)
            LAST_META.update(kind=kind, topic=topic or kind, poll=poll)
            return reviewed(body, f"Studentswork аккаунтының Threads посты ({kind})")[:500]
    raise RuntimeError("empty post")

def make_post():
    if is_biz():
        return make_post_biz()
    s = load_state()
    recent = "\n".join(f"- {p}" for p in s["posts"][-15:]) or "(әлі жоқ)"
    now = datetime.datetime.now(ALMATY)
    kinds = ["ой/пікір", "аудиторияға сұрақ", "күлкілі бақылау", "қысқа оқиға"]
    topics = ["Алматыдағы пробка/метро/баға", "жұмыс пен зарплата", "той мәдениеті мен туыстар", "футбол немесе UFC",
              "қазақ рэп/Q-pop/музыка", "ИИ мен технология", "пәтер жалдау", "кофе мен кофейнялар",
              "тау, Медеу, демалыс", "қазақ интернетіндегі тренд пен мем", "ақша, жинақ (кеңессіз)", "ойындар мен аниме",
              "студенттік өмір", "тамақ, базар, бешбармақ", "ауа райы мен маусым"]
    kind = random.choice(kinds); LAST_KIND["v"] = kind
    user = (
        f"Бүгін: {now:%Y-%m-%d}, Алматы уақыты {now:%H:%M}.\n"
        f"Қазіргі жағдай: {almaty_context()}. (Мұны тек табиғи шықса ғана, өте сирек, үш постта бірден аспай қолдан. Міндетті емес.)\n"
        f"Пост түрі: {kind}. Тақырып: {random.choice(topics)}.\n"
        f"Соңғы посттарың (қайталама):\n{recent}\n\n"
        "Бір жаңа Threads пост жаз. Негізінен қазақша, керек жерде орысша сөз араластыр. 1-2 қысқа сөйлем, көбіне 15-30 сөз, сенің ішкі өмірің мен тұрақты фактілерің (персонадағы БИО) бойынша, оларға қайшы келме, 300 таңбадан аз. 😅 эмодзиін өте сирек қолдан (бес постта бірден аспасын), эмодзиді көбіне мүлде қоспа. Уақытты (түнгі екі, таңғы бес т.б.) міндетті түрде айтпа, алдыңғы посттардың құрылымын қайталама. "
        "Нақты сандар мен жаңалықтарды ойдан шығарма, жеке тәжірибе мен ой түрінде жаз."
    )
    for _ in range(3):
        t = claude(system_prompt(), user, 1200)
        if t and len(t) > 20:
            return reviewed(t, "Threads пост, Алматылық жігіттің атынан")
    raise RuntimeError("empty post")

def cmd_draft():
    print(make_post())

def cmd_post(text=None, delay=True):
    if delay and not text:
        try:
            last = g("me/threads", fields="timestamp", limit=1).get("data", [])
            if last:
                ts = datetime.datetime.strptime(last[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                if (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds() < 3 * 3600:
                    print(json.dumps({"skipped": "posted less than 3h ago"})); return
        except Exception:
            pass
        time.sleep(random.randint(0, 600))  # not exactly on the minute, like a person
    LAST_META.update(kind="", topic="", poll=None)
    text = humanize(text or make_post())
    clean = text.replace("[OWNER]", "").strip(); poll = LAST_META.get("poll")
    if poll:
        try:
            pid = publish(clean, poll=poll)
        except requests.exceptions.HTTPError:          # poll not allowed for this app/account: list the options instead
            clean = (clean + "\n" + "\n".join(f"{chr(65 + i)}) {o}" for i, o in enumerate(poll)))[:500]
            pid = publish(clean)
    else:
        pid = publish(clean)
    text = clean
    kind = LAST_META.get("kind") or LAST_KIND["v"]
    db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)", (pid, int(time.time()), kind, LAST_META.get("topic") or "", text))
    db_exec("INSERT INTO topics(ts, day, kind, topic, post_id) VALUES(?,?,?,?,?)",
            (int(time.time()), datetime.datetime.now(ALMATY).date().isoformat(), kind, LAST_META.get("topic") or text[:80], pid))
    s = load_state(); s["posts"].append(text); s["post_ids"].append(pid)
    if "сұрақ" in LAST_KIND["v"] and random.random() < 0.7:   # later: "so what did you write me"
        s["followups"].append({"id": pid, "text": text, "due": time.time() + random.randint(2 * 3600, 5 * 3600)})
    save_state(s)
    print(json.dumps({"published": pid, "text": text}, ensure_ascii=False))

REPLY_FIELDS = "id,text,username,timestamp,media_type,media_url,thumbnail_url,gif_url,children{media_type,media_url},replied_to,root_post,is_reply_owned_by_me"

def thread_context(convo, rp, post):
    """Short chain: post -> parent comments -> this comment, so the answer stays logical."""
    by_id = {c["id"]: c for c in convo}
    chain, cur = [], rp
    for _ in range(4):
        pid = (cur.get("replied_to") or {}).get("id")
        if not pid or pid == post["id"] or pid not in by_id:
            break
        cur = by_id[pid]; chain.append(cur)
    chain.reverse()
    lines = [f"Сенің постың: «{post.get('text','')}»"]
    for c in chain:
        who = "сен" if c.get("username") == MY_USERNAME else "@" + str(c.get("username"))
        lines.append(f"{who}: «{c.get('text','')}»")
    return "\n".join(lines)

def cmd_reply(dry=False):
    if not dry: flush_approvals()
    s = load_state()
    out = []
    now_ts = time.time()
    posts = g("me/threads", fields="id,text,timestamp,media_type", limit=10).get("data", [])
    for p in posts:
        try:
            convo = g(f"{p['id']}/conversation", fields=REPLY_FIELDS, reverse="false", limit=100).get("data", [])
        except Exception as e:
            out.append({"error": str(e)[:200], "post": p["id"]}); continue
        # stateless safety: comments I already answered (a reply of mine points at them) are never answered twice
        answered = {(c.get("replied_to") or {}).get("id") for c in convo if c.get("username") == MY_USERNAME}
        for rp in convo:
            rid = rp.get("id")
            if not rid or rid in s["replied"] or rp.get("username") == MY_USERNAME:
                continue
            if rid in answered:
                s["replied"].append(rid); s["pending"].pop(rid, None); continue
            if not rp.get("text") and not rp.get("media_url") and not rp.get("gif_url") and not rp.get("children"):
                continue
            user = rp.get("username")
            ckey = f"{p['id']}:{user}"
            if s["reply_counts"].get(ckey, 0) >= (4 if is_biz() else 3):      # long dialogue fades out
                s["replied"].append(rid); s["pending"].pop(rid, None); continue
            if not dry:
                if rid not in s["pending"]:               # first sight: decide skip / schedule a human-like delay
                    txt = rp.get("text") or ""
                    s["pending"][rid] = reply_due(now_ts)
                    save_state(s); continue
                if s["pending"][rid] > now_ts + 900:      # old far-away schedule: answer soon
                    s["pending"][rid] = now_ts + random.randint(60, 180)
                if s["pending"][rid] > now_ts:
                    continue
            ctx = thread_context(convo, rp, p)
            blocks, note = media_blocks(rp)
            known = s["people"].get(user)
            memo = ""
            mine = [r[0] for r in db_rows("SELECT answer FROM replies ORDER BY ts DESC LIMIT 8")]
            if mine and is_biz():
                memo += "\nСоңғы жауаптарың (сөзбе-сөз де, басталуы да қайталанбасын):\n" + "\n".join("- " + m[:100] for m in mine) + "\n"
            if known and known.get("hist"):
                memo += ("\nОсы адаммен бұрын сөйлескенсің (бұрыннан танисың, қайталап таныса берме, бірақ «о, тағы сен» деп білдіре аласың):\n"
                        + "\n".join(f"- ол: {a} → сен: {m}" for a, m in known["hist"][-3:]) + "\n")
            memo += feedback_block() if is_biz() else ""
            prompt = (
                f"{ctx}\n@{user} жаңа комментарийі: «{rp.get('text') or ''}» {note}\n{memo}"
                + ("(Комментке сурет/видео тіркелген, ол төменде. Ондағыны мұқият қарап, нақты сол туралы жауап бер.)\n" if blocks else "")
                + f"\nҚазіргі жағдай: {almaty_context()} (міндетті түрде айтпа).\n"
                + ("\nОСЫ КОММЕНТКЕ ЖАУАП (команда атынан). Алдымен ойлан, содан кейін жаз:\n"
"1) Комментті ТҮСІН: адам не айтты, не сұрады, қандай көңіл-күйде? Жауап дәл сол ойға жауап болсын, жалпы сөз болмасын.\n"
"2) Мағынасыз/бос комментке (тек «бірінші», «+», «🔥», «бар», бір сөз, тег, өздігінен ештеңе сұрамайтын) ОЙДАН СҰРАҚ ҚОЙМА, философия жүргізбе: не бір қысқа жылы реакция («🙌», «рахмет 🤝», «сенікі де бірінші болсын 😄» тәрізді мағыналы), не SKIP. Тек мағынасы бар коммент болса ғана сөйлес.\n"
"3) Сөйлемдер мағыналы, грамматикасы таза әдеби қазақ тілінде (жалғау, септік, жіктік дұрыс; орыс тілінен сөзбе-сөз аударма-калька болмасын), бірақ ресми емес, тірі, ақылды, сыйлы адам сияқты. Бір сөйлем бір ойды айтсын. Мағынасы күмән тудыратын сөз тіркесін қолданба, қарапайым нақты сөзбен жаз. Мысалы «қайсың керек болар екен» сияқты ұйқассыз сөз тіркестері жарамайды.\n"
"4) Ұзындығы ҚАТАҢ 1-2 қысқа сөйлем (ең көбі 30 сөз), түсіндірме, кешірім сұрап ұзақ жазба. Комментатордың тілінде жаз (орысша жазса орысша, қазақша жазса қазақша). Шаблонсыз: «Рахмет пікіріңізге», «Әрине!», «Керемет сұрақ!» жоқ; әр жауап басқаша басталсын.\n"
"5) Мазмұны: пайдалы постқа рахмет айтса немесе тәжірибесін бөліссе, нақты сол тәжірибеге қысқа жылы пікір; қызықты жағдай болса бір ақылды ескерту немесе нақты қосымша кеңес бер. Сұрақ қойсаң, тек шынымен қажет болса және оның өз жағдайына қатысты.\n"
"6) Баға сұраса прайстағы нақты бағаны айтып, «қанша бет, қашан керек?» деп сұра, WhatsApp-қа (профильдегі сілтеме) шақыр. Тапсырыс, мерзім, төлем, жеңілдік немесе білмеген сұрақ болса [OWNER]. Біреу «ИИ-сыз ба?» деп сұраса: «бұл команданың аккаунты, тапсырысты менеджер қабылдайды» + [OWNER]. "
"Біреу бізге жазылатын мәселесін айтса (эссе, курстық, ҚМЖ, диплом керек), шақыруды табиғи түрде жаз: «бізге жазсаңыз болады, WhatsApp профильде».\n"
"7) Жібермес бұрын өзің оқып шық: адам оқыса мағынасы айқын ба, қате жоқ па. Болмаса қайта жаз. Спам, боқтық, қорлау, провокация болса тек SKIP деп жаз."
                   if is_biz() else
                   "\nОсы комментке жауап жаз: көбіне 1-8 сөз, кейде тек бір сөз немесе смайл, кейде қайта сұрақ. Комментатордың тілінде және мәнерінде, шын адам сияқты, кіші әріппен, жеңіл емлемен. "
                   "Сұрақ болса нақты, кәсіби жауап бер. Спам, боқтық, қорлау, провокация болса тек SKIP деп жаз.")
            )
            ans = claude(system_prompt(), [{"type": "text", "text": prompt}] + blocks, 1000) or "SKIP"
            ans = reviewed(ans, ctx + f"\nКоммент: {rp.get('text') or '(медиа)'}")
            needs_owner = "[OWNER]" in ans
            ans_clean = humanize(ans.replace("[OWNER]", "").strip())
            rec = {"post": p.get("text", "")[:80], "user": user, "comment": rp.get("text") or "(медиа)",
                   "answer": ans_clean, "needs_owner": needs_owner}
            if (is_biz() and os.environ.get("APPROVAL", "1") == "1" and ans_clean.upper() != "SKIP" and not dry
                    and (needs_owner or RISKY.search(rp.get("text") or "") or RISKY.search(ans_clean))):
                reason = "иесі керек" if needs_owner else "баға/төлем/тапсырыс/күмәнді тақырып"
                db_exec("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) VALUES(?,?,?,?,?,?,?)",
                        (int(time.time()), rid, p["id"], user, (rp.get("text") or "(медиа)")[:500], ans_clean, reason))
                rec["queued_for_approval"] = True
                s["replied"].append(rid); s["pending"].pop(rid, None); save_state(s); out.append(rec); continue
            if ans_clean.upper() != "SKIP" and not dry:
                try:
                    time.sleep(random.randint(1, 4))
                    rec["reply_id"] = publish(ans_clean, reply_to=rid)
                    db_exec("INSERT OR REPLACE INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)",
                            (rid, int(time.time()), p["id"], user, (rp.get("text") or "(медиа)")[:500], ans_clean, rec["reply_id"]))
                    pe = s["people"].setdefault(user, {"hist": []})
                    pe["hist"] = (pe["hist"] + [[(rp.get("text") or "(медиа)")[:80], ans_clean[:80]]])[-4:]
                except Exception as e:
                    rec["error"] = str(e)[:200]
            if "error" in rec and not dry:
                fails = s.setdefault("fails", {})
                fails[rid] = fails.get(rid, 0) + 1
                if fails[rid] < 4:                         # network glitch: try again in a few minutes
                    s["pending"][rid] = time.time() + 180
                    save_state(s); out.append(rec); continue
            if not dry:
                s["replied"].append(rid); s["pending"].pop(rid, None)
                s["reply_counts"][ckey] = s["reply_counts"].get(ckey, 0) + 1
                save_state(s)
            out.append(rec)
    if not dry: save_state(s)
    print(json.dumps(out, ensure_ascii=False, indent=1))

def cmd_followups():
    """A while after a question post: write a follow-up about what people answered."""
    s = load_state(); now = time.time(); keep = []
    for f in s["followups"]:
        if f["due"] > now:
            keep.append(f); continue
        try:
            convo = g(f"{f['id']}/conversation", fields="id,text,username", reverse="false", limit=50).get("data", [])
            others = [c for c in convo if c.get("username") != MY_USERNAME and c.get("text")]
            if len(others) < 2:
                continue
            sample = "\n".join("- " + c["text"][:100] for c in random.sample(others, min(5, len(others))))
            t = claude(system_prompt(), "Сен осы постты жазғансың: «" + f["text"] + "»\nЖауап бергендер:\n" + sample +
                       "\n\nСоған қарап жаңа қысқа пост жаз (1-2 сөйлем): жауаптарға реакция, «не жазыпсыңдар» сияқты, кімді де атама, жеке ақпарат қоспа. "
                       "Тек пост мәтінін қайтар.", 400)
            if t and len(t) > 10:
                t = humanize(reviewed(t, "Threads пост, өз постына жауаптарға реакция"))
                pid = publish(t.replace("[OWNER]", "").strip())
                s["posts"].append(t); s["post_ids"].append(pid)
                print(json.dumps({"followup": pid, "text": t}, ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"followup_error": str(e)[:200]}))
    s["followups"] = keep; save_state(s)

OUTREACH_KEYWORDS = [
    # kk
    "кім эссе жазады", "эссе жазып беретін", "эссе жазып беріңдер", "реферат кім жазады", "реферат жазып беретін",
    "курстық жұмыс кім", "курстық жазып", "диплом жазып беретін", "дипломдық жұмыс көмек", "презентация жасап беретін",
    "презентация кім жасайды", "ҚМЖ кім жазады", "ҚМЖ жазып беретін", "ғылыми мақала жазып", "СӨЖ кім жасайды",
    "практика есебі кім", "көмектесіңдерші реферат", "эссе көмек", "курстық көмек",
    # ru
    "кто пишет курсовые", "курсовая помогите", "помогите с курсовой", "кто напишет эссе", "напишите эссе",
    "кто пишет дипломные", "дипломная помогите", "помогите с дипломом", "кто сделает презентацию", "сделать презентацию срочно",
    "кто пишет рефераты", "реферат срочно", "помогите с рефератом", "кто напишет статью", "СРС кто делает", "отчет по практике помогите",
]
AD_MARKERS = ("wa.me", "whatsapp", "ватсап", "тапсырыс беру", "тапсырыс қабылдаймыз", "жасап беремін", "жасап береміз", "жазып беремін",
              "жазып береміз", "прайс", "баға:", "скидка", "заказ принимаем", "пишем", "выполняем", "недорого", "качественно и в срок")
OUT_BANNED = re.compile(r"\b(ии|жи|ai|бот|bot|нейро\w*|chatgpt|gpt|искусственн\w*|жасанды интеллект\w*|автомат\w*)\b", re.I)

def _lead_save(p, kw, relevant, lang="", service="", comment="", cid="", status=""):
    db_exec("INSERT OR REPLACE INTO leads(post_id, ts, username, keyword, text, permalink, relevant, lang, service, comment, comment_id, status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (p["id"], int(time.time()), p.get("username") or "", kw, (p.get("text") or "")[:1000],
                                                   p.get("permalink") or "", int(relevant), lang, service, comment, cid, status))

def cmd_outreach():
    """Keyword search on Threads: find people who need essay/coursework/diploma/presentation help and leave a short human comment."""
    if os.environ.get("OUTREACH", "1") != "1":
        return
    nowd = datetime.datetime.now(ALMATY)
    if not (10 <= nowd.hour < 22):
        return
    s = load_state(); now = time.time(); day = nowd.date().isoformat()
    o = s.setdefault("outreach", {"day": day, "n": 0, "last": 0, "try": 0, "posts": [], "authors": {}})
    o.setdefault("comments", [])
    if o.get("day") != day:
        o["day"] = day; o["n"] = 0
    if o["n"] >= int(os.environ.get("OUTREACH_MAX", "12")) or now - o["last"] < 8 * 60 or now - o.get("try", 0) < 6 * 60:
        return
    o["try"] = now
    kw = random.choice(OUTREACH_KEYWORDS)
    try:
        res = g("keyword_search", q=kw, search_type="RECENT", fields="id,text,username,timestamp,permalink").get("data", [])
    except Exception as e:
        if o.get("err_day") != day:
            print(json.dumps({"outreach": "keyword_search unavailable", "error": str(e)[:160]})); o["err_day"] = day
        save_state(s); return
    cands = []
    for p in res:
        try:
            age = now - datetime.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except Exception:
            continue
        txt = (p.get("text") or "").strip()
        a = (p.get("username") or "")
        if (age > 72 * 3600 or a == MY_USERNAME or p["id"] in o["posts"] or len(txt) < 12
                or now - o["authors"].get(a, 0) < 7 * 86400):
            continue
        if any(m in txt.lower() for m in AD_MARKERS):      # competitors / ads: remember and skip
            o["posts"].append(p["id"]); _lead_save(p, kw, 0, status="ad"); continue
        cands.append(p)
    random.shuffle(cands)
    for p in cands[:4]:
        verdict = claude("Сен қатаң жіктеушісің. Тек JSON қайтар.",
                         "Studentswork.kz студенттерге жазып/жасап береді: эссе, реферат, курстық, дипломдық жұмыс, диссертация, презентация, ҚМЖ, ғылыми мақала, баяндама, практика есебі, ағылшын тапсырмасы, Python тапсырмасы, бизнес-жоспар.\n"
                         "Постты оқы. need=true ТЕК егер автор өзі (немесе досына/баласына) осындай жұмысты жасап беретін адамды іздеп тұрса, көмек сұрап тұрса, "
                         "немесе үлгермей жатқанын айтып шешім іздеп тұрса. Әзіл, жай шағым, мем, жаңалық, кеңес бөлісу, мұғалімнің посты, басқа біреудің жарнамасы/қызмет ұсынысы, "
                         "басқа тақырып (жұмыс іздеу, сатып алу т.б.), немесе күмән болса need=false.\nПост: «" + p["text"][:500] + "»\n"
                         'Жауап тек осы форматта: {"need": true/false, "lang": "kk" немесе "ru", "service": "қай қызмет, 1-3 сөз"}', 120)
        v = _json_from(verdict or "") or {}
        need = bool(v.get("need")); lang = "ru" if str(v.get("lang", "")).lower().startswith("ru") else "kk"
        o["posts"].append(p["id"])
        if not need:
            _lead_save(p, kw, 0, status="irrelevant"); continue
        lang_rule = ("Жауапты ОРЫС тілінде жаз (автор орысша жазған), «вы» деп." if lang == "ru"
                     else "Жауапты ҚАЗАҚ тілінде жаз (автор қазақша жазған), «сіз» деп, қазақ әріптері толық.")
        prev = "\n".join("- " + c for c in o["comments"][-10:]) or "(жоқ)"
        ask = ("Мына постқа Studentswork командасы атынан бір қысқа комментарий жаз: 1-2 қысқа сөйлем, 6-25 сөз. " + lang_rule + "\n"
               "Тірі адам жазғандай, жылы, қарапайым: постағы нақты бір детальға (қай жұмыс, қашанға керек) сүйен, көмектесе алатынымызды айт, "
               "бізге жазуға шақыр («бізге жазсаңыз болады», «можете нам написать» мағынасында, бірақ әр жолы басқа сөзбен). "
               "Кейде профильдегі WhatsApp сілтемесін ескерт, кейде жоқ. Баға, телефон нөмірі, сілтеме, хэштег жазба. "
               "ИИ, ЖИ, бот, нейросеть, ChatGPT, автомат деген сөздерді МҮЛДЕМ қолданба. Жарнама мәтініне ұқсамасын, «Сәлеметсіз бе! Біз...» шаблонымен бастама. "
               f"Эмодзи 0-1.\nСоңғы комментарийлеріміз (бұлардан басқаша жаз, бастауы да басқа болсын):\n{prev}\n\nПост (@{p.get('username')}): «{p['text'][:500]}»\n"
               "Тек комментарий мәтінін қайтар. Егер пост шынымен біздің қызметке қатысы жоқ болса, тек SKIP деп жаз.")
        c = ""
        for _ in range(2):
            c = claude(system_prompt(), ask, 300)
            c = reviewed(c, f"Studentswork аккаунтының басқа адамның постына комментарийі. Тілі: {'орысша' if lang == 'ru' else 'қазақша'}, тілін өзгертпе.")
            if c and not OUT_BANNED.search(c):
                break
            c = ""
        c = (c or "").replace("[OWNER]", "").strip().strip("«»\"")
        if not c or c.upper() == "SKIP":
            _lead_save(p, kw, 1, lang, v.get("service", ""), status="skipped"); continue
        try:
            pid = publish(c, reply_to=p["id"])
            o["n"] += 1; o["last"] = now; o["authors"][p.get("username")] = now
            o["comments"] = (o["comments"] + [c])[-20:]
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, pid, "commented")
            print(json.dumps({"outreach_comment": pid, "to": p.get("username"), "kw": kw, "text": c}, ensure_ascii=False))
        except Exception as e:
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, "", "error")
            print(json.dumps({"outreach_error": str(e)[:200], "post": p["id"]}))
        break
    o["posts"] = o["posts"][-500:]
    o["authors"] = dict(list(o["authors"].items())[-300:])
    save_state(s)

def cmd_stats():
    """Pull likes/replies/reposts/shares of own posts into the database (used for few-shot and planning)."""
    try:
        posts = g("me/threads", fields="id,text,timestamp", limit=30).get("data", [])
    except Exception as e:
        print(json.dumps({"stats_error": str(e)[:160]})); return
    known = {r[0]: r[1] for r in db_rows("SELECT id, stats_ts FROM posts")}
    n = 0; now = int(time.time())
    for p in posts:
        try:
            ts = int(datetime.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
        except Exception:
            ts = now
        if p["id"] not in known:
            db_exec("INSERT OR IGNORE INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)", (p["id"], ts, "", "", p.get("text") or ""))
            known[p["id"]] = 0
        if now - ts > 30 * 86400 or now - known[p["id"]] < 3 * 3600:
            continue
        st = {}
        for metric in ("views,likes,replies,reposts,quotes,shares", "views,likes,replies,reposts,quotes"):
            try:
                ins = g(f"{p['id']}/insights", metric=metric).get("data", [])
                st = {m["name"]: (m.get("values") or [{}])[0].get("value", (m.get("total_value") or {}).get("value")) or 0 for m in ins}
                break
            except Exception:
                continue
        if st:
            db_exec("UPDATE posts SET views=?, likes=?, replies=?, reposts=?, quotes=?, shares=?, stats_ts=? WHERE id=?",
                    (st.get("views", 0), st.get("likes", 0), st.get("replies", 0), st.get("reposts", 0), st.get("quotes", 0), st.get("shares", 0), now, p["id"]))
            n += 1
    if n:
        print(json.dumps({"stats_updated": n}))

def cmd_db():
    print("TOP POSTS:")
    for r in top_posts(10):
        print(f"  {r[2]} лайк / {r[3]} жауап / {r[5]} жіберу | {r[1]} | {r[0][:90]!r}")
    for r in db_rows("SELECT status, COUNT(*) FROM leads GROUP BY status"):
        print("LEADS", r)
    for r in db_rows("SELECT ts, username, lang, service, comment FROM leads WHERE status='commented' ORDER BY ts DESC LIMIT 10"):
        print("  lead", datetime.datetime.fromtimestamp(r[0], ALMATY).strftime("%m-%d %H:%M"), r[1], r[2], r[3], "->", r[4])
    p = load_cplan()
    print("PLAN:", len(p.get("days", [])), "days", (p.get("days") or [{}])[0].get("date"), "->", (p.get("days") or [{}])[-1].get("date"))
    print("TODAY:", json.dumps(p.get("today"), ensure_ascii=False)[:1500])

def cmd_learn():
    posts = g("me/threads", fields="id,text,timestamp", limit=25).get("data", [])
    rows = []
    for p in posts:
        stats = {}
        try:
            ins = g(f"{p['id']}/insights", metric="views,likes,replies,reposts,quotes").get("data", [])
            stats = {m["name"]: (m.get("values") or [{}])[0].get("value", m.get("total_value", {}).get("value")) for m in ins}
        except Exception:
            pass
        rows.append({"text": p.get("text", ""), "time": p.get("timestamp"), **stats})
    if not rows:
        print(json.dumps({"learned": False, "reason": "no posts"})); return
    old = read(LESSONS_FILE)
    prompt = (
        "Төменде Threads-тегі соңғы посттарым және олардың статистикасы (көріліс, лайк, жауап):\n"
        + json.dumps(rows, ensure_ascii=False, indent=1)
        + "\n\nҚазіргі сабақтар тізімі:\n" + (old or "(жоқ)")
        + "\n\nТолық талдау жаса: қай тақырып, ұзындық, мәнер, уақыт көбірек жауап пен лайк жинады; қай посттар ИИ сияқты көрінді; "
        "қазақ тілі қай жерде әлсіз болды. Содан кейін жаңартылған сабақтар тізімін жаз: 8-15 қысқа нақты ереже, қазақша, "
        "тек '- ' деп басталатын жолдар. Ескі жақсы ережелерді сақта, қайшы келетінін түзет."
    )
    new = claude("Сен әлеуметтік желі аналитигі және қазақ тілінің маманысың.", prompt, 1500)
    if new and new.strip().startswith("-"):
        open(LESSONS_FILE, "w").write(new.strip() + "\n")
    print(json.dumps({"learned": bool(new), "posts_analyzed": len(rows), "lessons": new}, ensure_ascii=False))

def cmd_refresh():
    r = requests.get("https://graph.threads.net/refresh_access_token",
                     params={"grant_type": "th_refresh_token", "access_token": token()}, timeout=30)
    r.raise_for_status()
    j = r.json()
    open(TOKEN_FILE, "w").write(j["access_token"]); os.chmod(TOKEN_FILE, 0o600)
    print(json.dumps({"refreshed": True, "expires_in_days": round(j.get("expires_in", 0) / 86400)}))

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        print(__doc__); sys.exit(1)
    if a[0] == "draft": cmd_draft()
    elif a[0] == "post":
        cmd_post(a[a.index("--text") + 1] if "--text" in a else None, delay="--now" not in a)
    elif a[0] == "reply": cmd_reply(dry="--dry" in a)
    elif a[0] == "followups": cmd_followups()
    elif a[0] == "outreach": cmd_outreach()
    elif a[0] == "learn": cmd_learn()
    elif a[0] == "refresh": cmd_refresh()
    elif a[0] == "stats": cmd_stats()
    elif a[0] == "monthplan": print(json.dumps(cmd_monthplan(force="--force" in a), ensure_ascii=False))
    elif a[0] == "today": print(json.dumps(cmd_today(force=True), ensure_ascii=False))
    elif a[0] == "db": cmd_db()
