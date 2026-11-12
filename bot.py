#!/usr/bin/env python3
"""Threads AI agent (multi-account). Add --account <username> to any command.
  python3 bot.py draft               generate a post (no publish)
  python3 bot.py post [--text ".."]  generate (or use text) and publish (small random delay)
  python3 bot.py reply [--dry]       answer new comments on recent posts (reads text, photo, video)
  python3 bot.py learn               weekly self-review from post stats -> lessons file
  python3 bot.py refresh             refresh the long-lived Threads token
"""
import os, sys, json, time, random, datetime, base64, subprocess, tempfile, requests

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

def claude(system, content, max_tokens=1200):
    key = os.environ["CLAUDE_API_KEY"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    body = {"model": MODEL, "max_tokens": max(max_tokens, 800), "system": system,
            "messages": [{"role": "user", "content": content}], "thinking": {"type": "between_tools"}}
    for attempt in range(3):
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=body, timeout=120,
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
        r.raise_for_status()
        return r.json()
    return _retry(call)

def publish(text, reply_to=None):
    t = token()
    data = {"media_type": "TEXT", "text": text[:500], "access_token": t}
    if reply_to:
        data["reply_to_id"] = reply_to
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
    import re
    if len(text) < 14 or random.random() > 0.07:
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

def reviewed(text, context):
    if not text or text.strip().upper() == "SKIP":
        return text
    ctx2 = context + ("\nБағалар мен сандарды ӨЗГЕРТПЕ." if is_biz() else "")
    out = claude(REVIEW, f"КОНТЕКСТ:\n{ctx2}\n\nМӘТІН:\n{text}", 1000) or text
    import re
    if re.search(r"[а-яәғқңөұүһіА-ЯӘҒҚҢӨҰҮҺІ][a-zA-Z]|[a-zA-Z][а-яәғқңөұүһі]", out):
        fix = claude(REVIEW, "Мәтінде латын және кирилл әріптері араласып кеткен сөз бар, түзет.\n\nМӘТІН:\n" + out, 1000)
        out = fix or out
    return out

# ---------------- commands ----------------

def make_post_biz():
    s = load_state()
    recent = "\n".join(f"- {p[:120]}" for p in s["posts"][-12:]) or "(әлі жоқ)"
    now = datetime.datetime.now(ALMATY)
    last_kinds = s.setdefault("kinds", [])[-4:]
    kinds = {"пайдалы тізім": 28, "студентке сұрақ": 25, "студенттік әзіл": 15, "кеңес қадамдар": 12, "прайс": 10, "стипендия": 10}
    pool = [k for k in kinds if not (k in ("прайс", "стипендия") and k in last_kinds)]
    kind = random.choices(pool, weights=[kinds[k] for k in pool])[0]
    LAST_KIND["v"] = kind
    how = {
        "пайдалы тізім": "Студенттерге пайдалы 5-8 пунктті тізім (нақты, шынайы құралдар мен сайттар: Google Scholar, Zotero, Canva, Grammarly, iLovePDF, Semantic Scholar, Connected Papers, OpenAlex, CORE, DOAJ, Crossref тәрізді НАҚТЫ бар нәрселер; ойдан сайт атауын қоспа). Басына назар аударатын «🆘» немесе сұрақ-хук. Әр пунктке 3-8 сөз түсініктеме.",
        "студентке сұрақ": "Студенттерді комментке тартатын бір қысқа сұрақ-пост (мысалы сессия, дедлайн, презентацияға кететін уақыт, қай пән қиын). «Досыңды белгіле» форматы да болады. 1-3 сөйлем.",
        "студенттік әзіл": "Студент өміріндегі күлкілі жағдай (сессия, дедлайн, куратор, түнгі жұмыс). 1-3 сөйлем, мем-тон.",
        "кеңес қадамдар": "Бір нақты жағдайға қысқа қадамдық кеңес (мысалы: мақала жазуға бір сағат қалса, не істеу; рефератты қалай тез құрастыру). 4-6 қадам, нақты және шынайы кеңес.",
        "прайс": "Прайстан 6-8 ең сұранысты позицияны (презентация, реферат, эссе, курстық, ҚМЖ, диплом) БАҒАСЫМЕН ДӘЛ көшіріп, «💸 ПРАЙС» тақырыбымен пост жаз, соңында «тапсырыс WhatsApp арқылы, профильдегі сілтеме». Бағаны өзгертпе. Прайстағы ChatGPT/AI туралы ескертуді соңына қоса аласың.",
        "стипендия": "84 000 теңге стипендия акциясы туралы қысқа, қызықты пост (шарттарды БИЗНЕС-ДЕРЕКТЕР бойынша өзгертпей), соңында «толық ақпарат парақшада».",
    }[kind]
    user = (
        f"Бүгін: {now:%Y-%m-%d}, {WEEKDAY_MOOD[now.weekday()]}, Алматы уақыты {now:%H:%M}.\n"
        f"Пост түрі: {kind}.\nТапсырма: {how}\n"
        f"Соңғы посттарың (қайталама):\n{recent}\n\n"
        "Тек пост мәтінін жаз, 450 таңбадан аз. Нақты сан/баға/мәлімет ойдан шығарма."
    )
    for _ in range(3):
        t = claude(system_prompt(), user, 1200)
        if t and len(t) > 20:
            s["kinds"] = (s.get("kinds", []) + [kind])[-10:]; save_state(s)
            return reviewed(t, f"Studentswork аккаунтының Threads посты ({kind})")[:500]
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
    text = humanize(text or make_post())
    pid = publish(text.replace("[OWNER]", "").strip())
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
            if known and known.get("hist"):
                memo = ("\nОсы адаммен бұрын сөйлескенсің (бұрыннан танисың, қайталап таныса берме, бірақ «о, тағы сен» деп білдіре аласың):\n"
                        + "\n".join(f"- ол: {a} → сен: {m}" for a, m in known["hist"][-3:]) + "\n")
            prompt = (
                f"{ctx}\n@{user} жаңа комментарийі: «{rp.get('text') or ''}» {note}\n{memo}"
                + ("(Комментке сурет/видео тіркелген, ол төменде. Ондағыны мұқият қарап, нақты сол туралы жауап бер.)\n" if blocks else "")
                + f"\nҚазіргі жағдай: {almaty_context()} (міндетті түрде айтпа).\n"
                + ("\nОсы комментке команда атынан жауап жаз: 1-3 сөйлем, қысқа, жылы, комментатордың тілінде. Баға сұраса прайстағы нақты бағаны айтып, «қанша бет, қашан керек?» деп сұра және WhatsApp-қа (профильдегі сілтеме) шақыр. Білмесең [OWNER]. Комментарий қысқа немесе түсініксіз болса (бір әріп, бір сөз, мағынасыз), «түсінбедім», «қайта жаз» деп ЖАЗБА: не сол мағынада қысқа жылы реакция бер («😄», «рахмет 🙌»), не SKIP. Спам, боқтық, қорлау, провокация болса тек SKIP деп жаз."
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
            if ans_clean.upper() != "SKIP" and not dry:
                try:
                    time.sleep(random.randint(1, 4))
                    rec["reply_id"] = publish(ans_clean, reply_to=rid)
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

OUTREACH_KEYWORDS = ["эссе", "реферат", "диплом", "дипломная работа", "курсовая", "курстық жұмыс", "презентация жасау", "презентация", "слайд", "ҚМЖ", "диссертация", "сессия тапсырма", "тапсырма", "дедлайн", "уақыт жоқ"]
AD_MARKERS = ("wa.me", "whatsapp", "тапсырыс беру", "тапсырыс қабылдаймыз", "жасап беремін", "жасап береміз", "прайс", "баға:", "скидка", "заказ принимаем")

def cmd_outreach():
    """Find fresh posts of students who need help and leave a short, honest, non-spammy comment from the brand account."""
    if os.environ.get("OUTREACH", "1") != "1":
        return
    nowd = datetime.datetime.now(ALMATY)
    if not (10 <= nowd.hour < 22):
        return
    s = load_state(); now = time.time(); day = nowd.date().isoformat()
    o = s.setdefault("outreach", {"day": day, "n": 0, "last": 0, "try": 0, "posts": [], "authors": {}})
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
        if (age > 72 * 3600 or a == MY_USERNAME or p["id"] in o["posts"] or len(txt) < 25
                or now - o["authors"].get(a, 0) < 7 * 86400 or any(m in txt.lower() for m in AD_MARKERS)):
            continue
        cands.append(p)
    random.shuffle(cands)
    for p in cands[:4]:
        verdict = claude("Сен жіктеушісің. Тек JSON қайтар.",
                         "Постты оқы. Автор өзі көмек іздеп тұр ма (эссе/реферат/диплом/курстық/презентация/сессия жұмысына қиналып тұр, ұсыныс сұрап тұр)? "
                         "Жарнама, әзіл, жаңалық, бәсекелес қызмет, басқа тақырып болса need=false.\nПост: «" + p["text"][:400] + "»\n"
                         'Жауап тек осы форматта: {"need": true} немесе {"need": false}', 60)
        try:
            need = bool(json.loads(verdict[verdict.find("{"):verdict.rfind("}") + 1]).get("need"))
        except Exception:
            need = False
        if not need:
            o["posts"].append(p["id"]); continue
        c = claude(system_prompt(),
                   "Мына постқа Studentswork командасы атынан бір қысқа комментарий жаз (1-2 сөйлем). Табиғи, жылы, қарапайым қазақша, сленг пен жасанды сөздерсіз. Постағы нақты бір детальға жауап бер, қиналып тұрса көмектесе алатынымызды айт және профильдегі WhatsApp сілтемесіне жазуға шақыр. Орынды болса ғана ай сайынғы 84 000 тг стипендия акциясын бір сөйлеммен ескер. Баға мен телефон нөмірін жазба, қысым жасама, антиплагиат/ChatGPT туралы жазба, әр рет басқаша сөйле.\nПост: «" + p["text"][:400] + "»", 300)
        c = humanize(reviewed(c, "Studentswork аккаунтының басқа адамның постына комментарийі"))
        o["posts"].append(p["id"])
        if not c or c.strip().upper() == "SKIP":
            continue
        try:
            pid = publish(c.replace("[OWNER]", "").strip(), reply_to=p["id"])
            o["n"] += 1; o["last"] = now; o["authors"][p.get("username")] = now
            print(json.dumps({"outreach_comment": pid, "to": p.get("username"), "text": c}, ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"outreach_error": str(e)[:200], "post": p["id"]}))
        break
    o["posts"] = o["posts"][-300:]
    o["authors"] = dict(list(o["authors"].items())[-300:])
    save_state(s)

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
