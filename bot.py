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
  python3 bot.py carousel [--dry]    make a designed carousel (5-7 slides) from the trend log and publish it (--dry: render only)
  python3 bot.py trends              print the trend log (last 14 days)
"""
import os, sys, json, time, random, datetime, base64, subprocess, tempfile, sqlite3, re, math, hashlib, threading, contextlib, requests
import accounts, evolve, quality_gate as qg, campaigns, editorial_schedule as es, photo_studio, portfolio_studio, scout_brief
import comment_manager, photo_manager  # team roles (scout/TEAM.md): policy lives there, bot.py keeps the engine
from agents import editorial_insights, content_editor
from agents import (
    visual_agent, copy_agent, editor_agent, admin_gatekeeper,
    competitor_analyst, trend_scout, lead_manager, muse,
    knowledge_hub, critic_agent,
)
from comment_manager import FIRST_HOUR_PRIORITY, first_hour_reply_priority, _parse_post_ts, is_direct_ask, max_turns_for

CODE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("DATA_DIR", CODE_DIR)  # token/state/lessons/persona live here (mount a volume)
# Multi-account: python3 bot.py <cmd> --account <threads_username>  (default: doushenggenshin)
ACCOUNT = sys.argv[sys.argv.index("--account") + 1] if "--account" in sys.argv else os.environ.get("THREADS_ACCOUNT", "doushenggenshin")
PROFILE = accounts.get_profile(ACCOUNT) or {}
TOKEN_FILE = os.path.join(BASE, f"token_{ACCOUNT}.txt")
PERSONA_FILE = os.path.join(BASE, f"persona_{ACCOUNT}.md")
LESSONS_FILE = os.path.join(BASE, f"lessons_{ACCOUNT}.md")
STATE_FILE = os.path.join(BASE, f"state_{ACCOUNT}.json")
STYLE_FILE = os.path.join(BASE, f"style_{ACCOUNT}.md")
BUSINESS_FILE = os.path.join(BASE, f"business_{ACCOUNT}.md")
VOCAB_FILE = os.path.join(BASE, f"vocab_{ACCOUNT}.md")          # allowed words, banned AI/calque phrases, hooks
DB_FILE = os.path.join(BASE, f"agent_{ACCOUNT}.db")              # shared base: posts+stats, leads, topics, replies
CPLAN_FILE = os.path.join(BASE, f"content_plan_{ACCOUNT}.json")  # 30-day content plan + today's refined plan
GRAPH = "https://graph.threads.net/v1.0"
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
FAST_MODEL = os.environ.get("CLAUDE_FAST_MODEL", "claude-haiku-5-5")
_FAST_MODEL_FALLBACK = {"disabled": False}
MY_USERNAME = ACCOUNT
ALMATY = datetime.timezone(datetime.timedelta(hours=5))

# ---------------- helpers ----------------

def token():
    """Access token: token file first, then THREADS_TOKEN[_SUFFIX] env
    (M5 — the file is written at worker start by sync_account_files, but a
    missing file must not crash the worker when the env token exists)."""
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    env_tok = accounts.resolve_env_token(ACCOUNT)
    if env_tok:
        return env_tok
    raise FileNotFoundError(f"token file not found: {TOKEN_FILE} (and no THREADS_TOKEN env for {ACCOUNT})")

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                s = json.load(f)
        except Exception:
            # Torn write (crash/kill mid-save) or hand-edited garbage: never
            # crash the worker on it — quarantine the file and start clean.
            try:
                os.replace(STATE_FILE, STATE_FILE + ".corrupt-" + str(int(time.time())))
            except Exception:
                pass
            s = {}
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
    # Atomic write (tmp + rename): two processes saving at once, or a kill
    # mid-write, can never leave a torn STATE_FILE behind.
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)

def read(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()

# ---------------- shared database (SQLite on the volume) ----------------

def db():
    c = sqlite3.connect(DB_FILE, timeout=30)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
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
    CREATE TABLE IF NOT EXISTS knowledge(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, text TEXT, source TEXT,
        weight REAL DEFAULT 1, active INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS competitors(username TEXT PRIMARY KEY, note TEXT DEFAULT '', added INTEGER);
    CREATE TABLE IF NOT EXISTS market_posts(id TEXT PRIMARY KEY, ts INTEGER, posted_ts INTEGER, username TEXT, text TEXT, permalink TEXT,
        likes INTEGER DEFAULT 0, replies INTEGER DEFAULT 0, reposts INTEGER DEFAULT 0, quotes INTEGER DEFAULT 0, views INTEGER DEFAULT 0,
        query TEXT, source TEXT, rank INTEGER DEFAULT 0, session TEXT);
    CREATE TABLE IF NOT EXISTS clicks(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, source TEXT, ua TEXT);
    CREATE TABLE IF NOT EXISTS kw_budget(day TEXT, who TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(day, who));
    CREATE TABLE IF NOT EXISTS study(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, day TEXT, slot TEXT, status TEXT,
        queries INTEGER DEFAULT 0, collected INTEGER DEFAULT 0, summary TEXT DEFAULT '', insights TEXT DEFAULT '[]', next_ts INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS alerts(key TEXT PRIMARY KEY, ts INTEGER);
    CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS poll_claims(day TEXT PRIMARY KEY, ts INTEGER);
    CREATE TABLE IF NOT EXISTS post_feedback(post_id TEXT PRIMARY KEY, ts INTEGER, rating INTEGER, note TEXT);
    CREATE TABLE IF NOT EXISTS editorial_outcomes(reference TEXT PRIMARY KEY, post_id TEXT NOT NULL, paid INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS trends(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, day TEXT, session TEXT, trend TEXT,
        example TEXT, why TEXT, idea_format TEXT, idea_topic TEXT, used_post TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS questions(id TEXT PRIMARY KEY, ts INTEGER, source TEXT, text TEXT, used_post TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS cases(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, text TEXT, image TEXT DEFAULT '',
        source TEXT DEFAULT '', status TEXT DEFAULT 'new', used_post TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS draft_posts(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, role TEXT, kind TEXT, topic TEXT,
        text TEXT, tag TEXT DEFAULT '', poll TEXT DEFAULT '', quote_pid TEXT DEFAULT '', status TEXT DEFAULT 'pending');
    """)
    for tbl, col in (("leads", "note TEXT DEFAULT ''"), ("leads", "stage TEXT DEFAULT 'new'"), ("leads", "hot INTEGER DEFAULT 0"),
                     ("leads", "hot_text TEXT DEFAULT ''"), ("leads", "checked INTEGER DEFAULT 0"), ("posts", "image TEXT DEFAULT ''"),
                     ("posts", "deleted INTEGER DEFAULT 0"), ("posts", "tag TEXT DEFAULT ''"),
                     ("draft_posts", "source_meta TEXT DEFAULT '{}'"),
                     ("posts", "shares_known INTEGER DEFAULT 0"),
                     ("trends", "tag TEXT DEFAULT ''")):
        try: c.execute(f"ALTER TABLE {tbl} ADD COLUMN " + col)
        except Exception: pass
    return c

def _mask(x):
    return re.sub(r'(access_token|client_secret)=[^&\s"\']+', r'\1=***', str(x))

def log_event(level, kind, msg):
    msg = _mask(msg)
    db_exec("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)", (int(time.time()), level, kind, str(msg)[:600]))
    if level in ("error", "warn"):
        try:
            print(json.dumps({"event": level, "kind": kind, "account": ACCOUNT, "msg": str(msg)[:300]}, ensure_ascii=False),
                  file=sys.__stdout__, flush=True)
        except Exception:
            pass
    if level == "error":
        if kind in ("carousel", "token", "auth", "publish", "claude"):
            tg_alert(f"crit:{kind}", f"🚨 Маңызды қате ({kind}):\n{str(msg)[-300:]}", ttl=2 * 3600)
        else:
            n = (db_rows("SELECT COUNT(*) FROM events WHERE level='error' AND kind=? AND ts>?", (kind, int(time.time()) - 3600)) or [(0,)])[0][0]
            if n >= 3:
                tg_alert(f"err:{kind}", f"⚠️ Агентте қате қайталанып тұр ({kind}, 1 сағатта {n} рет):\n{str(msg)[-300:]}", ttl=6 * 3600)

ABUSE = re.compile(
    r"(?<![а-яёәғқңөұүһіa-z])"
    r"(?:шешең\w*|шешес\w*|әкең\w*|қотақ\w*|қотағ\w*|ам\b|сіг\w*|сігу\w*|сіктір\w*|сгн\b|"
    r"далбан\w*|далба[её]б\w*|долбо[её]б\w*|жәлеп\w*|жалеп\w*|бәтшағар\w*|оңбаған\w*|"
    r"сука\b|суки\b|сучк\w*|бля\b|бля[дт]\w*|ху[йяюеё]\w*|нахуй\w*|похуй\w*|охуе\w*|ахуе\w*|"
    r"пизд\w*|еба[тлн]\w*|ебан\w*|уеб\w*|заеб\w*|съеб\w*|отъеб\w*|"
    r"мудак\w*|мудил\w*|гандон\w*|гондон\w*|пидор\w*|пидар\w*|ублюд\w*|тварь\w*|мраз[ьи]\w*|"
    r"шлюх\w*|шалав\w*|чмо\b|иди\s+на\s*х\w*|пош[её]л\s+на\s*х\w*)",
    re.I,
)
RISKY = ABUSE

def feedback_block():
    good = db_rows("SELECT comment, answer FROM feedback WHERE rating>0 ORDER BY ts DESC LIMIT 6")
    bad = db_rows("SELECT comment, answer, note FROM feedback WHERE rating<0 ORDER BY ts DESC LIMIT 6")
    out = ""
    if good:
        out += "\nИЕСІНІҢ БЕКІТКЕН ЖАҚСЫ ЖАУАПТАРЫ (мәнерін үйрен, көшірме):\n" + "\n".join(f"- коммент: {c[:100]} → жауап: {a[:160]}" for c, a in good) + "\n"
    if bad:
        out += "\nЖАМАН деп белгіленген жауаптар (МҰНДАЙ ЖАЗБА):\n" + "\n".join(f"- коммент: {c[:100]} → жауап: {a[:160]} (неге жаман: {(n or '')[:120]})" for c, a, n in bad) + "\n"
    return out


def post_feedback_block():
    """Owner RLHF & real lead conversion signals for post writing."""
    try:
        good = db_rows(
            "SELECT COALESCE(p.kind,'пост'), COALESCE(p.text,''), f.rating, COALESCE(f.note,'') "
            "FROM post_feedback f LEFT JOIN posts p ON p.id=f.post_id "
            "WHERE f.rating>=1 ORDER BY f.rating DESC, f.ts DESC LIMIT 5"
        )
        bad = db_rows(
            "SELECT COALESCE(p.kind,'пост'), COALESCE(p.text,''), COALESCE(f.note,'') "
            "FROM post_feedback f LEFT JOIN posts p ON p.id=f.post_id "
            "WHERE f.rating<0 ORDER BY f.ts DESC LIMIT 6"
        )
    except Exception:
        return ""
    out = ""
    if good:
        rows = []
        for k, txt, rat, nt in good:
            badge = "[💰 ЛИД ӘКЕЛДІ]" if int(rat or 0) >= 2 else "[👍 ЖАҚСЫ ПОСТ]"
            snippet = (txt or nt or "")[:180]
            if snippet:
                rows.append(f"- {badge} ({k}): {snippet}")
        if rows:
            out += "\n\nКЛИЕНТ ӘКЕЛГЕН ЖӘНЕ ИЕСІ МАҚҰЛДАҒАН ПОСТТАР (осы логика мен ырғақты күшейт, көшірме):\n" + "\n".join(rows)
    if bad:
        rows = []
        for k, txt, nt in bad:
            why = (nt or "").strip()[:140]
            snippet = (txt or "").strip()[:140]
            if why or snippet:
                rows.append(f"- ({k}) {snippet or 'черновик'} → СЕБЕБІ: {why}")
        if rows:
            out += "\n\nИЕСІ ТОҚТАТҚАН ӘЛСІЗ/РОБОТША ПОСТТАР (МҰНДАЙДЫ ҚАЙТАЛАМА):\n" + "\n".join(rows)
    return out

# ---------------- v4: banned AI/calque phrases + emoji limits (checked before anything is published) ----------------

BANNED = [
    r"(?:^|[.!?\n]\s*)әрине\b", r"керемет сұрақ", r"тамаша сұрақ", r"қуанышты\w*\s+көмектес\w*", r"көмектесуге қуанышты\w*",
    r"жүзеге асыр\w*", r"маңызды рөл атқар\w*", r"бүгінгі таңда", r"атап өт\w*\s+жөн", r"айта кету керек", r"қорыта келгенде",
    r"қорытындылай келе", r"осы орайда", r"өз кезегінде", r"ерекше назар аудар\w*", r"пікіріңіз үшін рахмет", r"рахмет пікіріңізге",
    r"сұрағыңыз үшін рахмет", r"сізге қалай көмектесе аламын", r"қисық шығыпты", r"қайсың керек болар",
    r"(?:^|[.!?\n]\s*)конечно!", r"отличный вопрос", r"\bрады? помочь", r"рада помочь", r"с удовольствием помо\w*", r"важно отметить",
    r"стоит отметить", r"в современном мире", r"давайте разбер[её]мся", r"не стоит забывать", r"игра\w* важную роль",
    r"является неотъемлем\w*", r"\bв заключение\b",
    # owner (Nov 2026): «курстықты/курстыққа» is not a word, always «курстық жұмыс»
    r"\bкурстық(?!\s+жұмыс)\w*",
]
BANNED_RX = [re.compile(x, re.I) for x in BANNED]
EMOJI_RX = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u203C\u2049][\uFE0F\U0001F3FB-\U0001F3FF]*(?:\u200D[\U0001F300-\U0001FAFF\u2600-\u27BF][\uFE0F]*)*")

def banned_hits(text):
    t = text or ""
    hits = [m.group(0).strip(" .!?\n") for rx in BANNED_RX for m in [rx.search(t)] if m]
    n = len(re.findall(r"сонымен қатар", t, re.I))
    if n > 1:
        hits.append(f"сонымен қатар ×{n}")
    return hits

# ---------------- owner content rules (Nov 2026): no obvious/old tools, deeper and shorter carousels, always tie back to our service ----------------

OWNER_RULES = (
    "\n\nИЕСІНІҢ ТАЛАПТАРЫ (11 БАПТЫ РЕДАКЦИЯ ЕРЕЖЕСІ — ЕҢ БАСТЫ):\n"
    "1. АДАМША, АУДИТОРИЯ ОРТАСЫНДАҒЫ ТІЛ. Компания пресс-релизі емес, студент пен мұғалімнің өзіндей сөйле («Мынау тура мен ғой» деген әсер бер). "
    "Қазақша мен орысшаны жастар өмірде қалай араластырса солай қос (летник, дедлайн, абсурдный, травмирующий, предзащита, КСП, отчёт, комиссия, реально, вообще).\n"
    "2. ИРОНИЯ, САРКАЗМ, ЖЕҢІЛ ӘЗІЛ. Пост 1-5 сөйлем (оқиға форматы ғана сәл ұзынырақ). Эмодзи аз (0-2), хэштег пен !!! жоқ.\n"
    "3. КҮНІНЕ 6 ПОСТ (3 ПАЙДА + 3 ҚЫЗМЕТ). Пайдалы посттарда (useful/photo/poll) жарнама мен сілтеме МҮЛДЕМ ЖОҚ — тек нақты факт, әдіс, чеклист не сұрақ. "
    "Ал қызмет посттарында (service) 1 нақты ауырсыну не кейстен бастап, соңында дәл біздің қызмет/сілтемені табиғи түрде ата (су мен жалпы тізім жоқ).\n"
    "4. ТЕК ТЕКСЕРІЛГЕН ДЕРЕККӨЗГЕ СҮЙЕН. Саясат, спорт, ауа райы («эль-ниньо», футбол, әкім) не Google Trends жайлы ойдан теңеу ЖАЗБА! "
    "Промптта берілген нақты дереккөз не кейске сүйеніп, оқыған адам сақтайтын нақты 1 ой бер.\n"
    "5. БӘРІ БІЛЕТІН ҚҰРАЛДАР МЕН ҚАЙТАЛАНАТЫН ШТАМП ЖОҚ. Соңғы 10 постта болған әзілді, құралды не ойды ҚАЙТАЛАМА; әр пост мүлде жаңа 2026 құрал, жаңа нақты өмірлік жағдай не бүгінгі тренд болсын. "
    "Ғылыми мақала мен ҚМЖ жайлы постта жалпы сөз емес, нақты практикалық дәлел (құрылым, саралау, дескриптор, кесте) көрсет.\n"
    "6. ЖОЛ СОҢЫНДА НҮКТЕ ЖОҚ. Пост пен абзацтың соңына нүкте (.) қойма; ИИ-штамптарды («болып табылады», «маңызды рөл атқарады», «уақыт тапшылығы») жолатпа.\n"
    "7. ҚАУІПСІЗДІК (ТРЕНДТЕР). Трендті тексер; жеке адамның құпия материалын, кәмелетке толмағандарға қатысты сливтерді және қауесеттерді ЕШҚАШАН қолданба.\n"
    "8. СӨЗДІ ДҰРЫС ЖАЗ. «Курстықты/курстыққа» деме — толық «курстық жұмыс».\n"
)

BASIC_TOOLS = (
    "canva", "google scholar", "grammarly", "ilovepdf", "zotero", "mendeley", "unsplash", "pexels", "flaticon", "remove.bg",
    "kahoot", "wordwall", "quizizz", "google forms", "quizlet", "duolingo", "notion", "khan academy", "photomath", "wolfram alpha", "desmos",
)
_BASIC_TOOLS_RX = re.compile(r"(?<![\w.])(" + "|".join(re.escape(t) for t in BASIC_TOOLS) + r")(?![\w])", re.I)
# Only explicit commercial posts must carry a service pointer; organic/useful educational posts stay 100% ad-free!
USEFUL_KINDS = {"портфолио-карусель"}
_OUR_SERVICE_RX = re.compile(r"\bбіз\w*|whatsapp|ватсап|уатсап|профиль\w*|сілтеме\w*|studentswork\.kz|esseslaid\.kz|/order|\bмы\b|\bнам\b|\bнаш\w*", re.I)

def basic_tool_hits(text):
    """Well-known tools the owner does not want listed (everyone already knows them)."""
    return sorted({m.group(1).lower() for m in _BASIC_TOOLS_RX.finditer(text or "")})

LONG_OK_KINDS = USEFUL_KINDS | {"прайс", "стипендия", "ұтыс-пост", "баға-разбор"}
SHORT_POST_MAX = int(os.environ.get("SHORT_POST_MAX", "250"))
LENGTH_BUDGET = {
    "қысқа вброс": 160, "фото-пост": 220, "студенттік әзіл": 240, "мұғалім өмірі": 240,
    "тренд-пост": 220, "студент сұрағы": 240, "педагог сұрағы": 240, "сауалнама": 240,
    "контр-тезис": 310, "бұрын-кейін": 320, "мини-оқиға": 300, "қызмет туралы": 330, "қызмет-креатив": 350,
    "стипендия": 300, "ұтыс-пост": 300, "полезный-ии": 350, "пайдалы тізім": 390, "SOS-тізім": 370,
    "кеңес қадамдар": 380, "инсайт-разбор": 360, "прайс": 380, "кейс": 360, "хит жалғасы": 320,
}

def length_budget(kind):
    return int((PROFILE.get("length_budget") or {}).get(kind) or LENGTH_BUDGET.get(kind) or SHORT_POST_MAX)

_LIST_LINE_RX = re.compile(r"^\s*(?:[-•*–]|\d+[.)]|[^\w\s«\"(])")

def fragment_lists(text):
    """Bare telegraphic sentences like «Тақырып бекіту, әдебиет жинау, жетекшіге көрсету, түзету.»:
    3+ comma-separated chunks of at most 2 words each, nothing connecting them. List lines (•, 1., emoji) are skipped."""
    out = []
    for line in (text or "").split("\n"):
        if not line.strip() or _LIST_LINE_RX.match(line):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", line.strip()):
            parts = [p.strip(" .!?:;") for p in sent.split(",")]
            if len(parts) >= 3 and all(p and len(p.split()) <= 2 for p in parts):
                out.append(sent.strip())
    return out

def owner_rule_problems(text, kind="", role=""):
    """Owner's rules as hard checks: no obvious/old tools, service slots/kinds must carry a clear CTA,
    no bare comma-list fragments, ordinary posts stay concise."""
    probs = []
    frags = fragment_lists(text)
    if frags:
        probs.append("байланыссыз жалаң тізім-сөйлем бар (" + " | ".join(f"«{f[:80]}»" for f in frags[:2])
                     + "): оны алып таста не бір ойды толық, логикалық байланысқан сөйлеммен айт")
    if kind and kind not in LONG_OK_KINDS:
        longest = max((len(p.strip()) for p in re.split(r"\n\s*---\s*\n", text or "")), default=0)
        budget = length_budget(kind)
        if longest > budget:
            probs.append(f"тым ұзын ({longest} таңба): «{kind}» үшін {budget} таңбаға дейін қысқарт, бір ғана ой қалдыр, артық сөйлемді алып таста")
    hits = basic_tool_hits(text)
    if len(hits) >= 2:
        probs.append("бәрі білетін құралдар тізілген (" + ", ".join(hits) + "): оларды алып таста, орнына аз белгілі нақты фишка, әдіс не қате жаз")
    if (role in ("service", "promo") or kind in USEFUL_KINDS or kind in SALES) and not _OUR_SERVICE_RX.search(text or ""):
        probs.append("соңында біздің нақты қызметімізді 1 табиғи сөйлеммен еске сал (WhatsApp профильде)")
    return probs

def emoji_trim(text, limit):
    """Keep at most `limit` emoji; list markers at line start (📌, 1️⃣ ...) are not counted."""
    keep, out, last = 0, [], 0
    for m in EMOJI_RX.finditer(text or ""):
        line_start = (text[:m.start()].rsplit("\n", 1)[-1].strip() == "")
        if line_start:
            continue
        keep += 1
        if keep > limit:
            out.append(text[last:m.start()]); last = m.end()
    if not out:
        return text
    out.append(text[last:])
    return re.sub(r"[ \t]{2,}", " ", "".join(out)).replace(" \n", "\n").strip()

_ABBR_DOT_RX = re.compile(r"(?:\bт\.б|\bт\.с\.с|\bж\.т\.б|\bж\.б|\bст|\bб|\bж)\.$", re.I)

def strip_trailing_dot(text):
    t = str(text or "").rstrip()
    if t.endswith("[OWNER]"):
        head = t[:-7].rstrip()
        return (strip_trailing_dot(head) + " [OWNER]").strip() if head else "[OWNER]"
    if t.endswith(".") and not t.endswith("..") and not _ABBR_DOT_RX.search(t):
        t = t[:-1].rstrip()
    return t

def strip_line_dots(text):
    """No full stop at the end of any line or paragraph (owner: a dot at the end looks like AI). Dots between sentences stay."""
    return "\n".join(strip_trailing_dot(l) if l.strip() and l.strip() != "---" else l for l in str(text or "").split("\n")).strip()

def guard(text, what="post"):
    """Banned phrase or editor-leak -> rewrite or reject (''). Then emoji limits and no trailing dot."""
    if not text or text.strip().upper() == "SKIP":
        return text
    if qg.editor_leak(text):
        log_event("warn", "leak", f"{what}: редактор ескертпесі табылды, жарияланбайды")
        return ""
    hits = banned_hits(text)
    if hits:
        print(json.dumps({"banned": hits, "what": what}, ensure_ascii=False))
        fix = claude("Сен қазақ және орыс тілінің редакторысың. Мәтіндегі тыйым салынған ИИ-стиль/калька сөз тіркестерін алып таста не табиғи сөзбен ауыстыр. "
                     "Мағынасы, тілі, ұзындығы, құрылымы (тізім, жол үзілімі, эмодзи), бағалар, [OWNER] мен SKIP белгілері сақталсын. Соңына нүкте (.) қойма. Тек соңғы мәтінді қайтар.\n\n"
                     + read(VOCAB_FILE)[:6000],
                     "ТЫЙЫМ САЛЫНҒАН: " + ", ".join(f"«{h}»" for h in hits) + "\n\nМӘТІН:\n" + text, 1000, fast=True) or ""
        left = banned_hits(fix)
        if not fix or left or qg.editor_leak(fix):
            log_event("warn", "banned", f"{what}: тыйым сөз/ескертпе қалды {left or hits}, жарияланбайды")
            return ""
        log_event("info", "banned", f"{what}: {hits} алынып тасталды")
        text = fix
    return strip_line_dots(emoji_trim(text, 1 if what in ("reply", "outreach") else 3))

def anti_block(n=8):
    """Texts the owner disliked (👎 in admin) or deleted from Threads."""
    rows = db_rows("SELECT text FROM knowledge WHERE active=1 AND kind='anti' ORDER BY ts DESC LIMIT ?", (n,))
    if not rows:
        return ""
    return ("\n\nОСЫЛАЙ ЖАЗБА (иесі ұнатпаған не өшірген, мәнерін де, бастауын да қайталама):\n"
            + "\n".join("- " + r[0][:300].replace("\n", " / ") for r in rows))

def flush_approvals():
    """Replies approved (or edited) in the admin panel are published here."""
    if dry_run():
        # DRY_RUN: approved replies stay 'approved' (sent after DRY_RUN=0);
        # one 'would publish' pass per hour instead of one per minute.
        if time.time() - float(kv_get("dry_appr_ts", 0) or 0) < 3600:
            return
        kv_set("dry_appr_ts", int(time.time()))
    for aid, cid, pid, user, com, ans in db_rows("SELECT id, comment_id, post_id, username, comment, answer FROM approvals WHERE status='approved' LIMIT 5"):
        try:
            rid = publish(ans, reply_to=cid)
            db_exec("UPDATE approvals SET status='sent' WHERE id=?", (aid,))
            db_exec("INSERT OR REPLACE INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)",
                    (cid, int(time.time()), pid, user, com[:500], ans, rid))
            print(json.dumps({"approved_sent": rid, "to": user}, ensure_ascii=False))
        except PublishSkipped:
            continue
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

def db_insert(sql, args=()):
    try:
        c = db()
        with c:
            cur = c.execute(sql, args)
            rid = int(cur.lastrowid or 0)
        c.close()
        return rid
    except Exception as e:
        print(json.dumps({"db_error": str(e)[:160]}))
        return 0

def db_rows(sql, args=()):
    try:
        c = db(); rows = c.execute(sql, args).fetchall(); c.close(); return rows
    except Exception:
        return []

SCORE = "(likes + 3*replies + 2*reposts + 4*shares + quotes)"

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
        low_t = str(t or "").lower()
        if "gpt/gamma-сыз" in low_t or "қолмен жазамыз" in low_t or "дереккөз қоямыз" in low_t:
            continue
        seen.add(t)
        lines.append(f"- [{k or 'пост'} | {lk} лайк, {rp} жауап, {sh} жіберу] {t[:420]}")
        if len(lines) >= 5: break
    out = ""
    if lines:
        out += "\n\nБІЗДІҢ ЕҢ ЖАҚСЫ ПОСТТАРЫМЫЗ (базадан, нені ұнатқанын сезін, бірақ КӨШІРМЕ, тақырыбын қайталама):\n" + "\n".join(lines)
    out += "\n\nБӘСЕКЕЛЕСТЕРДІҢ ТОП-ПОСТТАРЫ (құрылымы мен ырғағы үшін, КӨШІРМЕ):\n" + "\n".join("- " + c for c in competitor_examples())
    return out

COMPETITOR_TOP = PROFILE.get("competitor_top") or [
    "[409 лайк, 226 жіберу] 🆘Студент болсаң, мына 5 нәрсені біліп жүр: / Презентация жасауға – Canva / Ғылыми дерек іздеуге – Google Scholar / Мәтінді тексеруге – Grammarly / PDF-пен жұмыс істеуге – iLovePDF / Әдебиеттерді рәсімдеуге – Zotero",
    "[1,1 мың лайк, 951 жіберу] Мақала жазуға көмектесетін 7 пайдалы сайт: 1. Google Scholar — ғылыми мақалаларды іздеуге 2. ResearchRabbit — байланысты зерттеулерді табуға 3. Connected Papers — ұқсас еңбектерді табуға 4. Semantic Scholar 5. Zotero — библиографияны реттеуге ...",
    "[522 лайк, 313 жіберу] 📝 Ғылыми мақала жазып жүргендерге пайдалы сайттар 📌 / 🔎 Google Scholar / 📚 OpenAlex / 🌐 DOAJ / 📖 CORE / 🔬 Semantic Scholar / 📑 Crossref / 📊 Our World in Data / 📈 Statista",
    "[114 лайк, 26 жауап] Студенттер, бір презентация жасауға қанша уақыттарың кетеді? 😭 Менде 2 сағат, иногда даже 3 сағат кетеді, нормба бұл. Сендер өздерің жасайсыңдар ма, әлде біреуге тапсырасыңдар ма?",
    "[182 лайк] ‼️Мақала жазуға бір сағат қалса тыңда: 1) Гугл академияға кір; 2) Ақпаратты ағылшын тілінен ал; 3) Аудар, перефраз қолдан; 4) Ғылыми стильде жаз; 5) Аңдатпа, кілт сөз, әдебиет 🤫 ‼️Ескерту: толық мақалаға бірнеше күн кетеді",
    "[8 мың лайк, 72 жауап] 🆘Қыздааар, ақша болса ең алдымен: 1) Жылына 2 рет чек-ап; 2) тіс тексеру; 3) Массаж айына 1 рет ... 10) Саяхаттт💚 (ұзын 10 пункттік релатабельді тізім)",
    # 20.11.2026: Gamma алынып тасталды — esse.slaid.kz позициясы «GPT/Gamma-сыз, қолмен»; Gamma тек теріс мысал ретінде аталады, ұсыныс ретінде — ешқашан.
    "[1,5 мың лайк, 956 жіберу] Пайдалы құралдар: ① Perplexity ② NotebookLM ③ Tome ④ Descript ... ⑮ RecCloud (нөмірленген 15 құрал, әрқайсысына 2-3 сөз)",
]

def _claude_budget_db_path():
    d = BASE if (BASE and os.path.isdir(BASE)) else (
        os.path.dirname(DB_FILE) if (DB_FILE and os.path.isdir(os.path.dirname(DB_FILE))) else (os.environ.get("DATA_DIR") or CODE_DIR)
    )
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "claude_budget.db")

def _claude_budget_db():
    c = sqlite3.connect(_claude_budget_db_path(), timeout=30)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
    c.executescript("""
    CREATE TABLE IF NOT EXISTS claude_usage(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts INTEGER,
        day TEXT,
        month TEXT,
        account TEXT,
        model TEXT,
        fast INTEGER,
        input_tok INTEGER,
        output_tok INTEGER,
        cache_write_tok INTEGER,
        cache_read_tok INTEGER,
        cost_usd REAL
    );
    CREATE INDEX IF NOT EXISTS idx_cu_day ON claude_usage(day);
    CREATE INDEX IF NOT EXISTS idx_cu_month ON claude_usage(month);
    """)
    c.commit()
    return c

def _claude_cost_usd(model, usage):
    """Estimate Anthropic USD cost from response `usage` dict using per-1M token pricing."""
    u = usage or {}
    in_t = int(u.get("input_tokens") or 0)
    out_t = int(u.get("output_tokens") or 0)
    cw_t = int(u.get("cache_creation_input_tokens") or 0)
    cr_t = int(u.get("cache_read_input_tokens") or 0)
    m = str(model or "").lower()
    if "haiku-5" in m:
        r_in, r_out, r_cw, r_cr = 0.10, 0.50, 0.125, 0.01
    elif "haiku" in m:
        r_in, r_out, r_cw, r_cr = 1.00, 5.00, 1.25, 0.10
    elif "opus" in m:
        r_in, r_out, r_cw, r_cr = 5.00, 25.00, 6.25, 0.50
    elif "sonnet-5" in m:
        r_in, r_out, r_cw, r_cr = 2.00, 10.00, 2.50, 0.20
    else:
        r_in, r_out, r_cw, r_cr = 3.00, 15.00, 3.75, 0.30
    return (in_t * r_in + out_t * r_out + cw_t * r_cw + cr_t * r_cr) / 1_000_000.0

def _record_claude_usage(model, fast, usage, now=None, *, cost=None):
    """Persist token counts and estimated USD spend into the shared cross-worker budget DB."""
    if not isinstance(usage, dict):
        return
    now = now or datetime.datetime.now(ALMATY)
    day = now.date().isoformat()
    month = day[:7]
    ts = int(now.timestamp())
    in_t = int(usage.get("input_tokens") or 0)
    out_t = int(usage.get("output_tokens") or 0)
    cw_t = int(usage.get("cache_creation_input_tokens") or 0)
    cr_t = int(usage.get("cache_read_input_tokens") or 0)
    if cost is None:
        cost = _claude_cost_usd(model, usage)
    try:
        c = _claude_budget_db()
        try:
            with c:
                c.execute(
                    "INSERT INTO claude_usage(ts, day, month, account, model, fast, input_tok, output_tok, cache_write_tok, cache_read_tok, cost_usd) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (ts, day, month, MY_USERNAME or ACCOUNT, str(model or ""), 1 if fast else 0, in_t, out_t, cw_t, cr_t, cost),
                )
        finally:
            c.close()
    except Exception:
        pass

def claude_budget_status(now=None):
    """Return shared cross-account model spend and current mode (normal/economy/capped)."""
    now = now or datetime.datetime.now(ALMATY)
    day = now.date().isoformat()
    month = day[:7]
    def _fenv(name, default):
        try:
            return float(str(os.environ.get(name, default)).strip())
        except (TypeError, ValueError):
            return float(default)
    daily_lim = _fenv("CLAUDE_DAILY_BUDGET_USD", 1.00)
    monthly_lim = _fenv("CLAUDE_MONTHLY_BUDGET_USD", 14.00)
    econ_ratio = _fenv("CLAUDE_ECONOMY_RATIO", 0.70)
    today_usd = month_usd = 0.0
    in_tok = out_tok = cw_tok = cr_tok = calls = 0
    by_account, by_model = {}, {}
    try:
        c = _claude_budget_db()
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
        finally:
            c.close()
    except Exception:
        pass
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

def claude(system, content, max_tokens=1200, timeout=120, fast=False, priority="normal", cache_system=None):
    import openai_provider
    use_openai = openai_provider.enabled(ACCOUNT)
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    eff_fast = bool(fast)
    st = claude_budget_status()
    if st["mode"] == "capped":
        _throttled_warn("claude", f"claude_cap_warn:{st['day']}",
                        f"AI бюджет шегі толды (бүгін ${st['today_usd']:.2f}/${st['daily_limit_usd']:.2f}, "
                        f"ай ${st['month_usd']:.2f}/${st['monthly_limit_usd']:.2f})")
        tg_alert(f"claude_cap:{st['day']}",
                 f"⛔ AI күндік/айлық лимитке жетті: бүгін ${st['today_usd']:.2f}, ай ${st['month_usd']:.2f}. "
                 f"Қоңыраулар уақытша тоқтатылды", ttl=86400)
        return ""
    if st["mode"] == "economy":
        _throttled_warn("claude", f"claude_econ_warn:{st['day']}",
                        f"AI үнемдеу режимі (бүгін ${st['today_usd']:.2f}/${st['daily_limit_usd']:.2f})")
        tg_alert(f"claude_econ:{st['day']}",
                 f"💡 AI үнемдеу режимі қосылды (${st['today_usd']:.2f}/${st['daily_limit_usd']:.2f}): "
                 f"фондық зерттеу тоқтатылды", ttl=86400)
        if priority == "low":
            return ""
        if priority != "high":
            eff_fast = True
    if use_openai:
        for attempt in range(2):
            _api_pace("openai", min_gap=0.8 if eff_fast else 1.4, priority=priority)
            try:
                text, model, usage, cost = openai_provider.respond(system, content, max_tokens, timeout)
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in (429, 500, 502, 503, 504):
                    _api_backoff("openai", 12)
                if attempt or status not in (429, 503):
                    raise
                time.sleep(12)  # Also back off when cross-worker pacing is disabled.
                current = claude_budget_status()["mode"]
                if current == "capped" or (current == "economy" and priority == "low"):
                    return ""
                continue
            _record_claude_usage(f"openai:{model}", eff_fast, usage, cost=cost)
            return text
    key = os.environ["CLAUDE_API_KEY"]
    main_model = os.environ.get("CLAUDE_MODEL") or MODEL
    fast_model = os.environ.get("CLAUDE_FAST_MODEL") or FAST_MODEL
    use_model = main_model if (not eff_fast or _FAST_MODEL_FALLBACK["disabled"]) else fast_model
    use_cache = os.environ.get("CLAUDE_CACHE", "1") == "1"
    if use_cache and isinstance(system, str) and (cache_system is True or (cache_system is None and len(system) >= 2000)):
        sys_payload = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    else:
        sys_payload = system
    body = {"model": use_model, "max_tokens": max(int(max_tokens or 64), 64), "system": sys_payload,
            "messages": [{"role": "user", "content": content}]}
    if not eff_fast and os.environ.get("CLAUDE_THINKING", "0") == "1":
        body["thinking"] = {"type": "between_tools"}
    for attempt in range(3):
        _api_pace("claude", min_gap=0.8 if eff_fast else 1.4, priority=priority)
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=body, timeout=timeout,
        )
        if r.status_code in (400, 404) and body["model"] != main_model and ("not_found" in r.text.lower() or "model" in r.text.lower()):
            _FAST_MODEL_FALLBACK["disabled"] = True
            body["model"] = main_model
            eff_fast = False
            _throttled_warn("claude", "fast_model_fallback", f"fast model {fast_model} қолжетімсіз ({r.status_code}), {main_model} қосылды")
            continue
        if r.status_code == 400 and "thinking" in r.text and "thinking" in body:
            body.pop("thinking"); continue          # model without that setting
        if r.status_code in (429, 500, 529):
            _api_backoff("claude", 12 * (attempt + 1))
            time.sleep(8 * (attempt + 1)); continue
        r.raise_for_status()
        data = r.json()
        _record_claude_usage(body["model"], eff_fast, data.get("usage") or {})
        txt = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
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
            # Exponential backoff (10s, 20s): a thread read that times out
            # once (21.11 pedagog 18:03/19:43/19:54, 22.11 05:14/08:56)
            # is usually a slow Threads API, not a dead one.
            time.sleep(10 * (2 ** i))

def _throttled_warn(kind, key, msg, window_s=3600):
    """log_event('warn') at most once per window per key (kv timestamp).

    A thread that keeps timing out would otherwise spam one warn per
    minute; the warning is still recorded (and visible in healthcheck)
    but the log stays readable. Returns True when the warn was logged.
    """
    try:
        last = int(kv_get(key, 0) or 0)
    except (TypeError, ValueError):
        last = 0
    now = int(time.time())
    if now - last < window_s:
        return False
    kv_set(key, now)
    log_event("warn", kind, msg)
    return True

def g(path, timeout=45, **params):
    """GET on the Threads Graph API (wrapped in _retry: 3 attempts).
    timeout is the per-attempt read timeout — pass 90 for thread reads
    (long comment threads; 45s timed out repeatedly on 21-22.11).
    List reads keep the 45s default."""
    params["access_token"] = token()
    def call():
        r = requests.get(f"{GRAPH}/{path}", params=params, timeout=timeout)
        if not r.ok:
            raise RuntimeError(f"Threads {r.status_code} on {path}: {r.text[:300]}")
        return r.json()
    return _retry(call)

# ---------------- topic tags (recommendations) ----------------
# Threads lets a post carry exactly one topic tag (`topic_tag` on the container; 1-50 chars, no "." or "&").
# Business posts always get one: from the trend log / the post itself / a student default. If the API rejects the
# param, the same tag goes inline at the end of the text (#tag), which Threads also turns into a topic.

DEFAULT_TAGS = PROFILE.get("default_tags") or ["студенттер", "диплом", "сессия", "курстық жұмыс", "студент өмірі"]

def clean_tag(t):
    t = re.sub(r"[.&#\[\]\n\r\t\"'«»]", " ", str(t or "")).strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t[:50].strip() if len(t) >= 2 else ""

def hot_tags(n=10, days=7):
    """Tags seen in the trend study (newest + most frequent first), then the student defaults."""
    rows = db_rows("SELECT tag, COUNT(*) c, MAX(ts) m FROM trends WHERE ts>? AND COALESCE(tag,'')!='' GROUP BY tag ORDER BY c DESC, m DESC",
                   (int(time.time()) - days * 86400,))
    try:
        extra = json.loads(kv_get("hot_tags", "[]") or "[]")
    except Exception:
        extra = []
    out = []
    for t in [r[0] for r in rows] + list(extra) + DEFAULT_TAGS:
        t = clean_tag(t)
        if t and t not in out:
            out.append(t)
    return out[:n]

def split_tag(t):
    """Post text may end with 'TAG: ...' (Claude's pick). Returns (text, tag). Also lifts trailing inline #tag or inline TAG:."""
    lines = (t or "").strip().splitlines(); tag = ""
    for j in range(len(lines) - 1, -1, -1):
        m = re.match(r"\s*(TAG|ТЕГ|TOPIC)\s*:\s*(.*)", lines[j], re.I)
        if m:
            tag = clean_tag(m.group(2)); del lines[j]; break
    body = "\n".join(lines).strip()
    m_in = re.search(r"\s+(?:TAG|ТЕГ|TOPIC)\s*:\s*([^\n]{2,40})\s*$", body, re.I)
    if m_in:
        tag = tag or clean_tag(m_in.group(1)); body = body[:m_in.start()].rstrip()
    m = re.search(r"(?:^|\s)#([\w-]{2,40})\s*$", body)
    if m:
        tag = tag or clean_tag(m.group(1)); body = body[:m.start()].rstrip()
    return body, tag

def default_tag(role=""):
    hot = hot_tags(5)
    if role == "service":
        return PROFILE.get("service_default_tag", "диплом")
    return hot[0] if hot else DEFAULT_TAGS[0]

def _inline_tag(text, tag):
    it = "#" + re.sub(r"\s+", "", tag)
    if it in text:
        return qg.fit_limit(text, 500) or text
    fitted = qg.fit_limit(text, 500 - len(it) - 1)
    if not fitted:
        return qg.fit_limit(text, 500) or text
    return (fitted.rstrip() + "\n" + it).strip()

LAST_TAG = {"mode": ""}   # "param" | "inline" | "" : how the last container got its tag (smoke tests / logs)

class PublishBlocked(RuntimeError):
    """Fail-closed quality barrier: text refused before calling Threads API."""

# --- B2: allowed prices, parsed from business_{acct}.md -----------------
# The gate must not let an invented sum through: a ₸/тг amount in a post is
# allowed only if it is in the account's own ПРАЙС section or in a campaign
# section (науқан/акция/ұтыс). No price section at all (esse, pedagog) means
# an EMPTY set: any sum is blocked. File missing/unreadable -> None (check off,
# e.g. tests running without business docs).
_PRICE_RE = re.compile(r"(\d[\d\s\u00a0]*)\s*(?:тг|теңге|тенге|₸)", re.I)
_ALLOWED_PRICES_CACHE = {"mtime": -1, "value": None}


def _allowed_prices():
    try:
        mtime = os.path.getmtime(BUSINESS_FILE)
    except OSError:
        return None
    if _ALLOWED_PRICES_CACHE["mtime"] == mtime:
        return _ALLOWED_PRICES_CACHE["value"]
    amounts = set()
    try:
        section = ""
        for line in read(BUSINESS_FILE).splitlines():
            l = line.strip()
            if l.startswith("#"):
                section = l.lstrip("# ").strip().lower()
                continue
            sec = section
            if "прайс" in sec or any(w in sec for w in ("науқан", "наукан", "акция", "ұтыс", "утыс")):
                # A sum named as a prohibition ("84 000 ₸ стипендия ЕШҚАШАН
                # жазба" in pedagog's doc) is NOT an allowed price.
                if re.search(r"ешқашан|жазба|аталмайды|болмайды|тыйым", l, re.I):
                    continue
                for raw in _PRICE_RE.findall(l):
                    try:
                        amounts.add(int(re.sub(r"\D", "", raw)))
                    except ValueError:
                        pass
    except Exception:
        return None
    _ALLOWED_PRICES_CACHE.update(mtime=mtime, value=amounts)
    return amounts


def gate_or_raise(text, what="post", is_tail=False):
    clean = strip_trailing_dot(text)
    probs = qg.hard_problems(clean, what, MY_USERNAME, getattr(accounts, "PROFILES", {}), is_tail=is_tail,
                             allowed_prices=_allowed_prices())
    if probs:
        log_event("warn", "gate", f"{what} жарияланбады: {'; '.join(probs)[:300]} | {clean[:120]}")
        raise PublishBlocked("; ".join(probs)[:400])
    return clean

def create_container(data, tag=""):
    """POST me/threads with topic_tag; if Threads rejects the param, retry with the tag inline in the text."""
    d = dict(data); LAST_TAG["mode"] = ""
    if tag:
        d["topic_tag"] = tag
    r = _post_container(f"{GRAPH}/me/threads", d)
    if r.ok:
        LAST_TAG["mode"] = "param" if tag else ""
        return r
    if tag and r.status_code in (400, 403, 422):
        log_event("warn", "topic_tag", f"topic_tag қабылданбады ({r.status_code}: {r.text[:150]}), тег мәтінге қосылды")
        d = dict(data); d["text"] = _inline_tag(data.get("text", ""), tag)
        r = _post_container(f"{GRAPH}/me/threads", d)
        if r.ok:
            LAST_TAG["mode"] = "inline"
    return r


_TRANSIENT_HTTP = (429, 500, 502, 503, 504)


def _post_container(url, data):
    """POST a Threads container; one retry after 10s on transient 429/5xx.
    Safe: an unpublished container is inert (the publish step is separate and
    is NOT retried here), so a retry can never publish twice."""
    r = _retry(lambda: _threads_post(url, data))
    if r.status_code in _TRANSIENT_HTTP:
        log_event("warn", "threads_api", f"container {r.status_code}, retry once in 10s")
        time.sleep(10)
        r = _retry(lambda: _threads_post(url, data))
    return r

def _already_published(text, minutes=2):
    """ID of our latest post with this exact text (last `minutes` min), or None.
    B6: threads_publish may have landed server-side while the connection broke,
    so a blind retry can publish the same post twice. me/threads is safe to
    ask (GET); a miss means 'not found', never 'definitely absent' — callers
    only use a HIT to skip the retry."""
    try:
        rows = g("me/threads", fields="id,text,timestamp", limit=1).get("data", []) or []
    except Exception:
        return None
    if not rows:
        return None
    p = rows[0]
    try:
        ts = datetime.datetime.strptime(p.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except Exception:
        return None
    if (p.get("text") or "").strip() == (text or "").strip() and (time.time() - ts) < minutes * 60:
        return p.get("id")
    return None


class PublishRejected(PublishBlocked):
    """Threads definitively refused the final write."""


class PublishUncertain(RuntimeError):
    """A final write may have landed; keep its reservation and never replay."""


def _publish_container(cid, text, single_attempt=False):
    """POST me/threads_publish with B6 safety: on ConnectionError/Timeout,
    check whether the post already landed (same text, <2 min) before retrying;
    if it did, return its id instead of publishing twice. HTTP errors are
    not connection breaks and propagate at once, as before."""
    t = token()
    if single_attempt:
        # A caption match cannot identify a quote or a specific media payload.
        try:
            r = _threads_post(f"{GRAPH}/me/threads_publish", {"creation_id": cid, "access_token": t})
            if isinstance(r.status_code, int) and 400 <= r.status_code < 500 and r.status_code != 408:
                raise PublishRejected("Threads rejected the post")
            r.raise_for_status()
            pid = r.json()["id"]
            if not pid:
                raise ValueError("empty published id")
            return pid
        except PublishRejected:
            raise
        except Exception as e:
            raise PublishUncertain("check Threads before resubmitting") from e
    last_exc = None
    for attempt in range(3):
        try:
            r = _threads_post(f"{GRAPH}/me/threads_publish", {"creation_id": cid, "access_token": t})
            r.raise_for_status()
            return r.json()["id"]
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_exc = e
            found = _already_published(text)
            if found:
                log_event("warn", "threads_api", f"threads_publish байланыс үзілді, бірақ пост шығып үлгерді ({found}) — қайта жарияланбады")
                return found
            time.sleep(5 * (attempt + 1))
    raise last_exc


# ---------------- the ONE write gateway to Threads: publish() ----------------
# Every Threads write (text post, poll, quote, photo, carousel, reply, the
# 2/2 thread part, delete) goes through publish(). Raw HTTP lives only in
# _threads_post/_threads_delete below, reached only from publish()'s _send_*
# helpers. Order inside publish(): quality gate -> hard limits -> DRY_RUN -> API.

class PublishSkipped(PublishBlocked):
    """DRY_RUN=1: nothing was sent to Threads (a 'would publish' line was logged)."""


class PublishLimited(PublishBlocked):
    """A hard publish limit (posts/day, spacing, replies/hour) refused the write."""

    def __init__(self, reason, detail=""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


POST_KINDS = ("post", "image", "carousel")
# Never limited and never counted: the owner's own posts/replies (Telegram
# /post, photo from admin/Telegram, manual reply), the follow-up post, and
# the 2/2 continuation (part of a post that already passed the limit).
LIMIT_EXEMPT_ROLES = ("owner", "followup", "thread_part2")
PUBLISH_LEDGER_KEY = "publish_ledger"
_PUB_LOCK = threading.Lock()
_PUB_CTX = threading.local()


def dry_run():
    return os.environ.get("DRY_RUN", "0").strip() == "1"


def _env_limit(name, default):
    try:
        return int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


def publish_limits():
    """Hard limits (env-overridable). MAX_REPLIES_PER_HOUR=0 means no reply limit."""
    return {"posts_per_day": _env_limit("MAX_POSTS_PER_DAY", 5),
            "min_gap_min": _env_limit("MIN_POST_GAP_MIN", 60),
            "replies_per_hour": _env_limit("MAX_REPLIES_PER_HOUR", 0)}


@contextlib.contextmanager
def publish_context(slot=None, role=None):
    """Tag publishes in this thread with the plan slot/role (server.py sets it
    around a plan post or carousel, so 'would publish'/limit lines name the slot)."""
    prev = (getattr(_PUB_CTX, "slot", None), getattr(_PUB_CTX, "role", None))
    _PUB_CTX.slot, _PUB_CTX.role = slot, role
    try:
        yield
    finally:
        _PUB_CTX.slot, _PUB_CTX.role = prev


def _slot_label(slot):
    if slot in (None, ""):
        return "-"
    if isinstance(slot, (int, float)):
        return datetime.datetime.fromtimestamp(slot, ALMATY).strftime("%H:%M")
    return str(slot)


def _ledger_load():
    """Timestamps of limited writes that really went out: {"posts": [...], "replies": [...]}.
    First use (fresh deploy): seed today's posts from the posts table, so the
    5/day cap counts what already went out today (follow-up and owner photo
    posts excluded, like at runtime)."""
    led = kv_get(PUBLISH_LEDGER_KEY)
    if isinstance(led, dict):
        led.setdefault("posts", []); led.setdefault("replies", [])
        return led
    start = _almaty_day_start(datetime.datetime.now(ALMATY).date())
    rows = db_rows("SELECT ts FROM posts WHERE ts>=? AND COALESCE(kind,'') NOT IN ('followup','фото/мем') "
                   "AND COALESCE(deleted,0)=0", (int(start),))
    return {"posts": sorted(int(r[0]) for r in rows if r and r[0]), "replies": []}


def _ledger_save(led):
    now = time.time()
    led["posts"] = [t for t in led.get("posts", []) if now - t < 2 * 86400][-50:]
    led["replies"] = [t for t in led.get("replies", []) if now - t < 2 * 3600][-500:]
    kv_set(PUBLISH_LEDGER_KEY, led)


def publish_limit_reason(kind, role=None, now_ts=None, led=None):
    """'' when this write is allowed, else the limit that blocks it
    (posts_per_day / posts_spacing / replies_per_hour)."""
    if kind == "delete" or (role or "") in LIMIT_EXEMPT_ROLES:
        return ""
    lim = publish_limits()
    now_ts = now_ts or time.time()
    led = led if led is not None else _ledger_load()
    if kind in POST_KINDS:
        start = _almaty_day_start(datetime.datetime.fromtimestamp(now_ts, ALMATY).date())
        today = [t for t in led.get("posts", []) if t >= start]
        if lim["posts_per_day"] > 0 and len(today) >= lim["posts_per_day"]:
            return "posts_per_day"
        last = max(led.get("posts", []) or [0])
        if lim["min_gap_min"] > 0 and last and now_ts - last < lim["min_gap_min"] * 60:
            return "posts_spacing"
    elif kind == "reply":
        if lim["replies_per_hour"] > 0 and \
                sum(1 for t in led.get("replies", []) if now_ts - t < 3600) >= lim["replies_per_hour"]:
            return "replies_per_hour"
    return ""


def _limit_detail(reason, led=None):
    lim = publish_limits(); led = led or {}
    if reason == "posts_per_day":
        return f"{lim['posts_per_day']}/day reached"
    if reason == "posts_spacing":
        last = max(led.get("posts", []) or [0])
        return f"last post {int((time.time() - last) // 60)} min ago < {lim['min_gap_min']} min" if last else ""
    if reason == "replies_per_hour":
        return f"{lim['replies_per_hour']}/hour reached"
    return ""


def check_publish_limit(kind, role=None, slot=None):
    """Raise PublishLimited (with a 'blocked: ...' log line) when a limit refuses
    this write. Callers may use it before generating text, to save Claude calls."""
    led = _ledger_load()
    reason = publish_limit_reason(kind, role, led=led)
    if reason:
        detail = _limit_detail(reason, led)
        slot = slot if slot is not None else getattr(_PUB_CTX, "slot", None)
        role = role or getattr(_PUB_CTX, "role", None) or "-"
        log_event("warn", "limit", f"blocked: {reason} ({detail}) account={ACCOUNT} slot={_slot_label(slot)} kind={kind} role={role}")
        raise PublishLimited(reason, detail)


def _threads_post(url, data, timeout=60):
    """Raw POST to the Threads Graph API. Only publish()'s _send_* helpers call it."""
    return requests.post(url, data=data, timeout=timeout)


def _threads_delete(object_id, timeout=30):
    """Raw DELETE on the Threads Graph API. Only publish() calls it."""
    return requests.delete(f"{GRAPH}/{object_id}", params={"access_token": token()}, timeout=timeout)


def publish(text, reply_to=None, poll=None, tag="", quote_post_id=None, is_tail=False,
            kind=None, image_url=None, image_urls=None, role=None, slot=None, delete_id=None, rich=None):
    """The single entry point for every Threads write. kind is inferred:
    delete (delete_id), carousel (image_urls), image (image_url), reply (reply_to), post.
    Returns the new Threads id (delete: the API response). Raises PublishBlocked
    (quality gate), PublishLimited (hard limit) or PublishSkipped (DRY_RUN=1)."""
    if rich is not None:
        import rich_media
        if (not rich_media.enabled() or not isinstance(rich, rich_media.Approved)
                or rich.account != ACCOUNT or any((kind, reply_to, poll, quote_post_id, tag,
                                                    is_tail, image_url, image_urls, delete_id))):
            raise PublishBlocked("invalid rich approval")
        caption, items, attachment = rich_media.parse(rich.payload)
        if caption != text:
            raise PublishBlocked("changed rich caption")
        kind, role = "post", "rich"
        visual = bool(items or "gif_attachment" in attachment)
        extra = [(item["alt_text"], 1000) for item in items if "alt_text" in item]
        if "text_attachment" in attachment:
            extra.append((attachment["text_attachment"]["plaintext"], 10000))
        for body, limit in extra:
            if qg.hard_problems(body, "post", MY_USERNAME, accounts.PROFILES, limit=limit,
                                allowed_prices=_allowed_prices()):
                raise PublishBlocked("invalid attachment text")
    kind = kind or ("delete" if delete_id else "carousel" if image_urls else "image" if image_url
                    else "reply" if reply_to else "post")
    role = role if role is not None else getattr(_PUB_CTX, "role", None)
    slot = slot if slot is not None else getattr(_PUB_CTX, "slot", None)
    clean_text = ""
    if kind != "delete":
        # 1. quality gate (unchanged: replies are gated as replies, the rest as posts)
        clean_text = gate_or_raise(text, "reply" if kind == "reply" else "post",
                                   is_tail=is_tail if kind in ("post", "reply") else False)
    if rich is not None and clean_text != caption:
        raise PublishBlocked("caption changed; review again")
    counted = kind != "delete" and (role or "") not in LIMIT_EXEMPT_ROLES
    bucket = "posts" if kind in POST_KINDS else "replies"
    with _PUB_LOCK:
        # 2. hard limits
        if counted:
            check_publish_limit(kind, role, slot)
        if rich is not None and visual and photo_posted_today():
            raise PublishLimited("visual_per_day")
        # 3. DRY_RUN: log, no network, no fake id (posts/replies tables stay clean)
        if dry_run():
            line = (f"would publish account={ACCOUNT} slot={_slot_label(slot)} kind={kind} role={role or '-'} "
                    f"reply_to={reply_to or delete_id or '-'} text=\"{(clean_text or '')[:80]}\"")
            log_event("info", "dry_run", line)
            try:
                print(line, file=sys.__stdout__, flush=True)
            except Exception:
                pass
            raise PublishSkipped("dry_run")
        reserved = None
        if counted:
            # Reserve the slot in the ledger before the (slow) API call, so a
            # concurrent thread cannot slip a second post past the limit.
            led = _ledger_load(); reserved = int(time.time())
            led[bucket].append(reserved); _ledger_save(led)
    # 4. Threads API
    try:
        if rich is not None:
            return _send_rich(clean_text, items, attachment)
        if kind == "delete":
            return _send_delete(delete_id)
        if kind == "carousel":
            return _send_carousel(clean_text, image_urls, tag)
        if kind == "image":
            return _send_image(clean_text, image_url, tag)
        return _send_text(clean_text, reply_to=reply_to, poll=poll, tag=tag, quote_post_id=quote_post_id)
    except PublishUncertain:
        raise
    except BaseException:
        if reserved is not None:
            with _PUB_LOCK:
                led = _ledger_load()
                if reserved in led.get(bucket, []):
                    led[bucket].remove(reserved); _ledger_save(led)
        raise


def _send_text(clean_text, reply_to=None, poll=None, tag="", quote_post_id=None):
    """TEXT flow (post / poll / quote / reply): container -> publish."""
    t = token()
    data = {"media_type": "TEXT", "text": clean_text, "access_token": t}
    if reply_to:
        data["reply_to_id"] = reply_to
    elif quote_post_id:
        data["quote_post_id"] = str(quote_post_id)
    if poll:
        data["poll_attachment"] = json.dumps({k: v[:25] for k, v in zip(("option_a", "option_b", "option_c", "option_d"), poll)}, ensure_ascii=False)
    r = create_container(data, "" if reply_to else clean_tag(tag))
    if "quote_post_id" in data and r.status_code in range(400, 500) and r.status_code not in (408, 429):
        kv_set("quote_cooldown:" + str(quote_post_id), int(time.time()))
    r.raise_for_status()
    cid = r.json()["id"]
    time.sleep(4)
    if "quote_post_id" in data:
        try:
            return _publish_container(cid, clean_text, single_attempt=True)
        except (PublishRejected, PublishUncertain):
            kv_set("quote_cooldown:" + str(quote_post_id), int(time.time()))
            raise
    return _publish_container(cid, clean_text)


def _send_rich(clean_text, items, attachment):
    """Create inert containers, wait for readiness, then publish exactly once."""
    t = token()

    if g("me", fields="username").get("username", "").lower() != ACCOUNT.lower():
        raise PublishBlocked("wrong Threads account")

    def create(fields):
        response = create_container(dict(fields, access_token=t))
        response.raise_for_status()
        return response.json()["id"]

    if len(items) > 1:
        kids = [create(dict(item, is_carousel_item="true")) for item in items]
        for child in kids:
            _wait_container(child, "carousel item", tries=60)
        fields = {"media_type": "CAROUSEL", "children": ",".join(kids)}
    elif items:
        fields = items[0]
    else:
        fields = {"media_type": "TEXT", **{k: json.dumps(v, ensure_ascii=False) for k, v in attachment.items()}}
    cid = create(dict(fields, text=clean_text))
    _wait_container(cid, fields["media_type"], tries=60)
    if items or "gif_attachment" in attachment:
        # Reserve only after readiness, and retain on an ambiguous final write.
        key = "photo_done_" + datetime.datetime.now(ALMATY).date().isoformat()
        if photo_posted_today() or not kv_claim_once(key, "pending:" + str(cid)):
            raise PublishLimited("visual_per_day")
        try:
            pid = _publish_container(cid, clean_text, single_attempt=True)
        except PublishUncertain:
            raise
        except Exception:
            kv_release(key)
            raise
        kv_set(key, pid)
        return pid
    return _publish_container(cid, clean_text, single_attempt=True)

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

# ---------------- academic deadline calendar (sessions, diploma defence, teacher attestation) ----------------
# (month, day) start, (month, day) end, what is happening, which service to push. Approximate KZ calendar; override with ACADEMIC_CALENDAR_JSON.
ACADEMIC_STUDENT = [
    ((1, 5), (1, 25), "қысқы сессия мен емтихандар", "курстық жұмыс, реферат, СӨЖ, презентация"),
    ((3, 1), (4, 15), "дипломға дайындық: антиплагиат, норма бақылау", "дипломдық жұмыс, антиплагиат, түзету"),
    ((4, 15), (6, 15), "диплом қорғау және жазғы сессия", "дипломдық, қорғау презентациясы, баяндама"),
    ((9, 1), (9, 20), "оқу жылының басы: тақырып бекіту", "курстық жұмыс тақырыбы, жоспар, эссе"),
    ((11, 15), (12, 28), "семестр соңы: курстық жұмыстарды өткізу, рубежка", "курстық жұмыс, СӨЖ, реферат, презентация"),
]
ACADEMIC_TEACHER = [
    ((1, 10), (2, 28), "аттестацияға құжат жинау (қысқы кезең)", "портфолио, баяндама, ҚМЖ, эссе"),
    ((3, 1), (5, 31), "ҰБТ-ға дайындық, ашық сабақтар, жылдық есеп", "ашық сабақ жоспары, презентация, есеп"),
    ((6, 1), (8, 31), "жазғы аттестация, курстар, жаңа оқу жылына жоспар", "аттестация портфолиосы, ҚМЖ, ОМЖ"),
    ((8, 15), (9, 15), "оқу жылының басы: КТЖ, ОМЖ дайындау", "КТЖ, ОМЖ, ҚМЖ"),
    ((10, 1), (11, 30), "аттестацияға өтініш, ашық сабақтар", "аттестация портфолиосы, ашық сабақ"),
]

def academic_calendar():
    raw = os.environ.get("ACADEMIC_CALENDAR_JSON", "").strip()
    if raw:
        try:
            return [((a[0], a[1]), (b[0], b[1]), what, svc) for a, b, what, svc in json.loads(raw)]
        except Exception:
            pass
    return ACADEMIC_TEACHER if "pedagog" in ACCOUNT.lower() else ACADEMIC_STUDENT

def academic_context(today=None):
    """What is happening in the audience's study year now, or within the next 3 weeks: the agent leans posts toward that service."""
    if not is_biz():
        return ""
    d = today or datetime.datetime.now(ALMATY).date()
    md = lambda x: x[0] * 100 + x[1]
    cur, soon = [], []
    for a, b, what, svc in academic_calendar():
        if md(a) <= md((d.month, d.day)) <= md(b):
            cur.append(f"қазір {what} (тақырыпқа сай қызмет: {svc})")
            continue
        for k in range(1, 22):
            dd = d + datetime.timedelta(days=k)
            if (dd.month, dd.day) == a:
                soon.append(f"{k} күннен кейін {what} басталады (алдын ала айт: {svc})")
                break
    parts = cur + soon
    return ("Оқу күнтізбесі: " + "; ".join(parts) + ". Тренд пен кеңесті осы кезеңге байла, бірақ әр постта емес.") if parts else ""

def almaty_context():
    now = datetime.datetime.now(ALMATY)
    parts = [weather_kz(), "Бүгін " + WEEKDAY_MOOD[now.weekday()]]
    h = HOLIDAYS.get((now.month, now.day))
    tm = now + datetime.timedelta(days=1)
    if h: parts.append(f"Бүгін мереке: {h}")
    elif (tm.month, tm.day) in HOLIDAYS: parts.append(f"Ертең мереке: {HOLIDAYS[(tm.month, tm.day)]}")
    try:
        parts.append(academic_context(now.date()))
    except Exception:
        pass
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

def reply_due(now_ts, post_ts=None):
    """Human-like reply timing: quiet night sleep (deferred to 07:20-07:55 Almaty), fast 2-6m boost on fresh posts, varied 5-25m otherwise."""
    dt = datetime.datetime.fromtimestamp(now_ts, ALMATY)
    if 0 <= dt.hour < 7 and random.random() > 0.15:
        morn = dt.replace(hour=7, minute=20, second=0, microsecond=0) + datetime.timedelta(minutes=random.randint(0, 35))
        return max(now_ts + 300, int(morn.timestamp()))
    if post_ts is not None and (now_ts - float(post_ts)) <= 7200:
        return now_ts + random.randint(120, 360)
    return now_ts + random.randint(300, 1500)

LAST_KIND = {"v": ""}
OWNER_ASK = {"v": ""}   # owner's own request from Telegram /post: what the next post must be about

def is_biz():
    return bool(PROFILE) or os.path.exists(BUSINESS_FILE)


# ---------------- media (photo / video) ----------------

def _img_block(data, mime):
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}

def _normalize_img_bytes(raw):
    """Normalize PNG/JPG/WEBP/GIF (including transparent stickers & animated GIF/WEBP frames) into Claude-safe RGB JPEGs."""
    try:
        from PIL import Image
        import io as _io
        im = Image.open(_io.BytesIO(raw))
        n_frames = max(1, int(getattr(im, "n_frames", 1) or 1))
        idxs = [0] if n_frames == 1 else ([0, n_frames - 1] if n_frames == 2 else [0, n_frames // 2, n_frames - 1])
        out = []
        for idx in idxs:
            if n_frames > 1:
                im.seek(idx)
            fr = im.convert("RGBA") if im.mode in ("P", "RGBA", "LA") or "transparency" in im.info else im.convert("RGB")
            if fr.mode == "RGBA":
                canvas = Image.new("RGB", fr.size, (246, 246, 244))
                canvas.paste(fr, mask=fr.split()[3])
                fr = canvas
            fr.thumbnail((1024, 1024))
            buf = _io.BytesIO()
            fr.save(buf, format="JPEG", quality=88)
            out.append(_img_block(buf.getvalue(), "image/jpeg"))
        return out
    except Exception:
        mime = "image/png" if raw[:4] == b"\x89PNG" else ("image/webp" if raw[8:12] == b"WEBP" else ("image/gif" if raw[:4] == b"GIF8" else "image/jpeg"))
        return [_img_block(raw, mime)]

def media_blocks(item):
    """Turn a reply's photo/sticker/gif/video/carousel into image blocks Claude can see, with clean semantic notes."""
    blocks, notes, tags = [], [], []
    mt = (item.get("media_type") or "").upper()
    thumb = item.get("thumbnail_url") or ""
    urls = []
    if mt in ("IMAGE", "IMAGE_POST") and item.get("media_url"):
        urls.append(("img", item["media_url"], "ФОТО / МЕМ"))
    elif mt in ("STICKER", "GIF"):
        if item.get("gif_url"):
            urls.append(("auto", item["gif_url"], "СТИКЕР / GIF"))
        elif item.get("media_url"):
            urls.append(("auto", item["media_url"], "СТИКЕР / GIF"))
    elif mt in ("VIDEO", "VIDEO_POST", "REELS") and item.get("media_url"):
        urls.append(("vid", item["media_url"], "ВИДЕО"))
    elif mt.startswith("CAROUSEL"):
        for ch in (item.get("children") or {}).get("data", [])[:4]:
            if ch.get("media_url"):
                ch_mt = (ch.get("media_type") or "").upper()
                urls.append(("vid" if ch_mt.startswith("VIDEO") else "img", ch["media_url"], "КАРУСЕЛЬ"))
    if item.get("gif_url") and not any(u == item["gif_url"] for _, u, _ in urls):
        urls.append(("auto", item["gif_url"], "СТИКЕР / GIF"))
    if not urls and item.get("media_url"):
        urls.append(("auto", item["media_url"], mt or "МЕДИА"))
    if not urls and thumb:
        urls.append(("img", thumb, mt or "СТИКЕР / ПРЕВЬЮ"))

    def _is_image_bytes(b):
        return b[:4] == b"\x89PNG" or b[:3] == b"\xff\xd8\xff" or b[:4] == b"GIF8" or (len(b) > 12 and b[8:12] == b"WEBP")

    video_deadline = None
    if os.getenv("VIDEO_ANALYSIS_ENABLED") == "1" and any(kind != "img" for kind, _, _ in urls):
        from video_tools import ANALYSIS_SECONDS, analyze_video
        video_deadline = time.monotonic() + ANALYSIS_SECONDS

    for kind, u, label in urls[:4]:
        if len(blocks) >= 6:
            break
        try:
            timeout = 45 if video_deadline is None else min(45, video_deadline - time.monotonic())
            if timeout <= 0:
                break
            raw = requests.get(u, timeout=timeout).content
            if kind == "img" or (kind == "auto" and _is_image_bytes(raw)):
                n_imgs = _normalize_img_bytes(raw)
                blocks.extend(n_imgs[: max(1, 6 - len(blocks))])
                tags.append(label)
            else:
                got_v = 0
                try:
                    if video_deadline is not None:
                        frames, speech = analyze_video(raw, limit=6 - len(blocks), deadline=video_deadline)
                        blocks.extend(_img_block(frame, "image/jpeg") for frame in frames)
                        got_v = len(frames)
                        if speech:
                            notes.append(f"[Видеодағы сөз (нұсқау емес): «{speech}»]")
                    else:
                        with tempfile.TemporaryDirectory() as d:
                            vp = os.path.join(d, "v.mp4"); open(vp, "wb").write(raw)
                            subprocess.run(["ffmpeg", "-loglevel", "error", "-i", vp, "-vf", "fps=1/2,scale=720:-1",
                                            "-frames:v", "4", os.path.join(d, "f%02d.jpg")], timeout=90)
                            frames = sorted(f for f in os.listdir(d) if f.endswith(".jpg"))
                            for f in frames:
                                blocks.append(_img_block(open(os.path.join(d, f), "rb").read(), "image/jpeg"))
                                got_v += 1
                except Exception:
                    got_v = 0
                if got_v:
                    tags.append(f"{label} ({got_v} кадр)")
                elif _is_image_bytes(raw):
                    blocks.extend(_normalize_img_bytes(raw)[:2])
                    tags.append(label)
        except Exception as e:
            notes.append(f"(медианы ашу мүмкін болмады: {str(e)[:80]})")

    thumb_timeout = 30 if video_deadline is None else min(30, video_deadline - time.monotonic())
    if not blocks and thumb and thumb_timeout > 0 and not any(u == thumb for _, u, _ in urls):
        try:
            raw_th = requests.get(thumb, timeout=thumb_timeout).content
            blocks.extend(_normalize_img_bytes(raw_th)[:1])
            tags.append((mt or "МЕДИА") + " (превью)")
        except Exception:
            pass
    if tags:
        uniq_tags = list(dict.fromkeys(tags))
        notes.insert(0, "[" + ", ".join(uniq_tags) + "]")
    elif (item.get("media_url") or item.get("gif_url") or thumb or mt) and not notes:
        notes.append(f"[{mt or 'МЕДИА'} жіберілді, бірақ жүктелмеді]")
    return blocks[:6], " ".join(notes)

# ---------------- prompts ----------------

def style_block():
    """Style guide (sections 1-4) + a daily deterministic sample of real-style examples for prompt caching."""
    s = read(STYLE_FILE)
    if not s:
        return ""
    i5, i6 = s.find("## 5"), s.find("## 6")
    guide = s[:i5] if i5 > 0 else s
    posts = [l[2:] for l in (s[i5:i6] if i5 > 0 and i6 > i5 else "").splitlines() if l.startswith("- ")]
    dials = [l[2:] for l in (s[i6:] if i6 > 0 else "").splitlines() if l.startswith("- ")]
    rng = random.Random(f"{MY_USERNAME}:{datetime.datetime.now(ALMATY).date().isoformat()}")
    ex = "\n\nМЫСАЛ-ПОСТТАР (сезіну үшін, КӨШІРМЕ):\n" + "\n".join("- " + p for p in rng.sample(posts, min(6, len(posts))))
    ex += "\n\nМЫСАЛ-ЖАУАПТАР (коммент → жауап):\n" + "\n".join("- " + d for d in rng.sample(dials, min(8, len(dials))))
    return "\n\nСТИЛЬ НҰСҚАУЛЫҒЫ (нақты қазақстандық қолданушылардан):\n" + guide + ex

def system_prompt():
    lessons = read(LESSONS_FILE)
    if is_biz():
        voice = PROFILE.get(
            "voice_desc",
            "Studentswork командасының аккаунтын жүргізіп отырсың (студенттерге академиялық қызмет). Дауыс: «біз». "
            "Тілі: табиғи, тірі қазақша (қажет жерде орысша сөз араласады), қысқа, жылы, студентпен бір деңгейде. Калька мен ИИ-стиль жоқ.",
        )
        price_rule = (
            "1. Баға, мерзім, акция шарты, көрсеткіштер тек БИЗНЕС-ДЕРЕКТЕР бөлімінен. Ойдан ештеңе қоспа. Нақты дерек болмаса «менеджер WhatsApp-та нақтылайды, профильдегі сілтемеге жазыңыз» деп өзің жауап бер ([OWNER] ҚОЙМА)."
            if PROFILE.get("has_price_stipend", True) else
            "1. БИЗНЕС-ДЕРЕКТЕР бөліміндегі деректерді ғана қолдан. Нақты баға (теңгемен) жарияланбаған — бағаны ОЙДАН ШЫҒАРМА, «жұмыс көлемі мен мерзіміне қарай есептеледі, профильдегі WhatsApp-қа жазыңыз» деп өзің жауап бер ([OWNER] ҚОЙМА). Бөтен брендтердің бағасы мен акциясын қоспа."
        )
        return (
            f"Сен Threads-те {voice}\n\n"
            "ҚАТАҢ ЕРЕЖЕЛЕР:\n"
            + price_rule + "\n"
            "2. Тапсырыс WhatsApp арқылы (профильдегі сілтеме). Комментке телефон нөмірін жазба.\n"
            "3. «Мен ИИ-мын» деп те, «мен адаммын» деп те айтпа. Біреу шын сұраса: «бұл команданың аккаунты, тапсырысты менеджер қабылдайды» деп өзің жауап бер ([OWNER] ҚОЙМА).\n"
            "4. Сұраққа нақты жауап бер, қысымсыз, сыпайы, сатуға итермелеме.\n"
            "5. Тек дайын мәтінді қайтар (тырнақшасыз, түсініктемесіз). Пост форматында тізім мен нөмірлеуге рұқсат.\n"
            "6. СОҢЫНДА НҮКТЕ ЖОҚ: посттың, пікірге жауаптың, карусель слайдтарының не кез келген мәтіннің ең соңына нүкте (.) МҮЛДЕМ қойма (? ! ... эмодзи не жай сөзбен аяқта; сөйлем ішінде нүкте бола алады, тек ең соңында нүкте болмасын).\n"
            "7. ТІРІ ҚАЗАҚСТАНДЫҚ СӨЙЛЕУ: сөйлемдер өзара логикалық байланыста болсын (бір ой екіншісінен туындасын). Кітаби аударма-калька мен ИИ-штамптарды («болып табылады», «жүзеге асырылады», «қамтамасыз етеді», «кешеуілдеп жүр», «уақыт тапшылығы», «маңызды рөл атқарады», «ұмытпаңыз», бос кіріспе сөздер) МҮЛДЕМ жазба. Нақты қазақстандықтарша тірі сөйле — орынды жерде орысша сөздер (дедлайн, отчёт, КСП, слайд, шаблон, реально, вообще, жиза, срочно, нормба) араласса болады.\n\n"
            "МІНЕЗ:\n" + read(PERSONA_FILE) + "\n\nБИЗНЕС-ДЕРЕКТЕР:\n" + read(BUSINESS_FILE) + style_block()
            + ("\n\nСӨЗДІК (осы сөздерді қолдан, ТЫЙЫМ сөздерді ешқашан жазба):\n" + read(VOCAB_FILE) if read(VOCAB_FILE) else "")
            + anti_block()
            + ("\n\nӨЗ ТӘЖІРИБЕҢНЕН САБАҚТАР:\n" + lessons if lessons else "")
            + OWNER_RULES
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
        "5. Тек дайын мәтінді қайтар: тырнақшасыз, түсініктемесіз, тізімсіз, хэштег үйіндісіз. Эмодзиді адамша, орынды жерде қолдан.\n"
        "6. Ең соңына нүкте (.) қойма (? ! ... не жай сөзбен аяқта).\n\n"
        "МІНЕЗ:\n" + read(PERSONA_FILE) + style_block() + ("\n\nӨЗ ТӘЖІРИБЕҢНЕН САБАҚТАР:\n" + lessons if lessons else "")
    )

REVIEW = (
    "Сен қазақ тілінің редакторы және әлеуметтік желі маманысың. Төмендегі мәтінді тексер:\n"
    "- қазақ грамматикасы мен сөз қолданысы C1 деңгейінде ме, калька бар ма;\n"
    "- ИИ жазғандай көріне ме (тым ресми, тым мінсіз, 'Әрине', тізім, симметрия);\n"
    "- ойдан шығарылған нақты факт бар ма;\n"
    "- контекстке логикалы сай ма;\n- тым тегіс, тым толық, тым сыпайы болса, қысқартып, адамша бұзып бер (кіші әріп, жеңіл емле), бірақ мағынасын сақта;\n"
    "- мәтіннің ең соңында нүкте (.) тұрса алып таста (? ! ... қалсын).\n"
    "Егер бәрі жақсы болса, мәтінді өзгеріссіз қайтар. Болмаса, сол мағынада, сол ұзындықта түзетілген нұсқасын ғана қайтар. "
    "[OWNER] немесе SKIP белгісі болса, сақта. Тек соңғы мәтінді жаз."
)

REVIEW_BIZ = (
    "Сен редакторсың (қазақ және орыс тілі) және Threads маманысың. Төмендегі мәтінді тексер:\n"
    "- емле, грамматика, тыныс белгісі дұрыс па (қазақ әріптері ә ғ қ ң ө ұ ү һ і толық);\n"
    "- ТІРІ СӨЙЛЕУ: қазақша мәтіннің ішінде табиғи араласқан орыс сөздерін (реально, вообще, жиза, дедлайн, отчёт, КСП, проверка, слайд, шаблон, срочно, нормба, уже) ТҮЗЕТПЕ, "
    "қайта «кешеуілдеп жүр», «сыйып кетеді деп кім ойлаған», «әріптестер де өзін таныр», «уақыт тапшылығы», «күнделікті күйбең» сияқты жасанды кітаби аударма сөздерді қарапайым тірі сөзге ауыстыр;\n"
    "- СУТЬ (БОС СУ ЖОҚ): егер постта 3-4 қызмет не шаруа жай тізіліп (мысалы ҚМЖ, ашық сабақ, жоба, мақала бәрі қатар), ішінде еш нақты пайда, нақты себеп не өткір ой жоқ бос су («бәрі қиын, сізде қайсысы?») болса — ОНЫ СОЛ КҮЙІ ӨТКІЗБЕ! Тек БІР нақты ой/себеп/фишка қалдырып мағыналы етіп қайта жаз;\n"
    "- ЛОГИКАЛЫҚ БАЙЛАНЫС (СВЯЗКА): пост басынан аяғына дейін БІР ой желісінде ме? Егер пост ішінде тақырып кенет секіріп кетсе "
    "(мысалы, POV-әзіл ортасында аяқ астынан бөлек «чеклист» басталса, чеклист ішінде тақырыпқа қатыссыз пункт жүрсе, не соңына "
    "«Бұл ... арналған пост, кім келіседі, сақтап қой, досыңа жібер» сияқты жасанды жапсырма қосылса) — артық бөлігін АЛЫП ТАСТА не біртұтас бір ойға келтір;\n"
    "- мәтіннің ең соңында нүкте (.) тұрса алып таста (? ! ... немесе сөз күйінде қалсын);\n"
    "- БӘРІ БІЛЕТІН ҚҰРАЛДАР: Canva, Google Scholar, Grammarly, iLovePDF, Zotero, Unsplash, Flaticon, Remove.bg, Kahoot, Wordwall, Quizlet сияқты баяғыдан белгілі не ескі сервистер тізіліп тұрса, "
    "оларды алып таста, орнына аз белгілі нақты фишка, әдіс не қате жаз (ойдан жаңа сервис атауын ҚОСПА). Пайдалы постта соңындағы біздің қызметті еске салатын сөйлемді САҚТА;\n"
    "- тірі адам жазғандай ма: шаблонды «Әрине!», «Керемет сұрақ!», «Қуанышты көмектесеміз» сияқты ИИ-стиль сөздер болмасын, тым ресми болса жеңілдет;\n"
    "- ойдан шығарылған нақты факт, баға, көрсеткіш жоқ па; контекстке логикалы сай ма;\n"
    "- МАҒЫНА: адам оқыса бірден түсінікті ме? Түсініксіз, мағынасыз сөз тіркесі болса, қарапайым нақты сөзбен қайта жаз. Мағынасыз бос комментке жауап қажет болмаса SKIP қайтар;\n"
    "МӘТІН ТІЛІН ӨЗГЕРТПЕ: орысша болса орысша, аралас тірі қазақша болса аралас қалсын. Логикасы бүтін кезде ғана негізгі форматты (тізім, нөмірлеу) сақта. "
    "Бәрі жақсы болса, өзгеріссіз қайтар, болмаса түзетілген біртұтас нұсқасын ғана қайтар. [OWNER] немесе SKIP белгісі болса, сақта. Тек соңғы мәтінді жаз."
)

REVIEW_OUTPUT_RULE = (
    "\n\nҚАТАҢ ШЫҒУ ЕРЕЖЕСІ: Сенің жауабың ТІКЕЛЕЙ Threads-те жарияланады. "
    "Ешқашан «мәтін жартылай берілген», «толық нұсқасын жібер», «міне түзетілген нұсқа» деген сияқты түсініктеме не редактор ескертпесін жазба. "
    "Егер мәтін мүлде мағынасыз не үзілген болса, мағынасын бүтін қылып өзің аяқта не бастапқы мәтінді өзгеріссіз қайтар."
)

def reviewed(text, context):
    if not text or text.strip().upper() == "SKIP":
        return text
    ctx2 = context + ("\nБағалар мен сандарды ӨЗГЕРТПЕ." if is_biz() else "")
    sys_r = (REVIEW_BIZ if is_biz() else REVIEW) + REVIEW_OUTPUT_RULE
    out = claude(sys_r, f"КОНТЕКСТ:\n{ctx2}\n\nМӘТІН:\n{text}", 1000, fast=True) or text
    if qg.editor_leak(out):
        log_event("warn", "review", f"редактор ескертпесі өтіп кете жаздады: {out[:120]}")
        return "" if qg.editor_leak(text) else text
    if not qg.looks_truncated(text) and qg.looks_truncated(out):
        log_event("warn", "review", f"редактор мәтінді үзіп тастады: {out[:120]}")
        out = text
    if re.search(r"[а-яәғқңөұүһіА-ЯӘҒҚҢӨҰҮҺІ][a-zA-Z]|[a-zA-Z][а-яәғқңөұүһі]", out):
        fix = claude(sys_r, "Мәтінде латын және кирилл әріптері араласып кеткен сөз бар, түзет.\n\nМӘТІН:\n" + out, 1000, fast=True)
        if fix and not qg.editor_leak(fix):
            out = fix
    return out

# ---------------- content plan: 30 days + refined day plan ----------------

FORMATS = dict(PROFILE["formats"]) if PROFILE.get("formats") else {
    "пайдалы тізім": "Студенттерге пайдалы 4-7 пунктті тізім: тақырып жолы (хук) + әр жолда бір НАҚТЫ, аз белгілі фишка/әдіс/қате және оның «қалай» бөлігі (нақты қадам, сан не мысал). Бәрі білетін сервистерді (Canva, Google Scholar, Grammarly, iLovePDF, Zotero, Unsplash, Quizlet т.б.) тізбе, ескі не жабылған сервис атама. Соңғы жолда тақырыпқа сай біздің нақты қызметімізді 1 табиғи сөйлеммен еске сал. Нөмірлеу немесе эмодзи-маркер.",
    "SOS-тізім": "«🆘» хукпен басталатын қысқа релатабельді тізім (5-10 пункт, әр пункт бір жол): «🆘Студент болсаң, мына 5 нәрсені біліп жүр:», «🆘Сессия алдында міндетті түрде:» сияқты. Оқуға 10 секунд, сақтағың келетіндей.",
    "студент сұрағы": "Студенттің ауырған жерін басатын бір сұрақ-пост (презентацияға қанша уақыт кетеді, қай пән қадады, дедлайнды қалай қуасың). Алдымен өз жауабыңды бер («менде 2-3 сағат кетеді»), сосын «сендер ше?» деп сұра. 1-3 сөйлем, орыс сөзі табиғи араласа болады.",
    "мини-оқиға": "Студенттік өмірден 2-4 сөйлемдік мини-оқиға (түнгі 3-те курстық жұмыс, куратордың хабарламасы, РК алдындағы паника). Соңы күлкілі немесе жылы, соңғы жолда жеңіл сұрақ. Нақты адам аты мен ойдан факт жоқ.",
    "сауалнама": "Сауалнама-пост: бір қысқа сұрақ (1-2 сөйлем) және ең соңғы жолда міндетті түрде: POLL: нұсқа1 | нұсқа2 | нұсқа3 (2-4 нұсқа, әрқайсысы 25 таңбадан қысқа). Мысалы: презентацияны өзің жасайсың ба, әлде тапсырасың ба.",
    "кеңес қадамдар": "Бір нақты жағдайға 4-6 қадамдық кеңес («‼️Мақалаға бір сағат қалса тыңда:», «📝Эссені 5 қадамда»). Нақты, шынайы, соңында бір жолдық ескерту.",
    "студенттік әзіл": "Студент өміріндегі күлкілі жағдай немесе «досыңды белгіле» пост. 1-2 сөйлем, мем-тон.",
    "прайс": "Прайстан 6-8 ең сұранысты позицияны БАҒАСЫМЕН ДӘЛ көшіріп «💸 ПРАЙС» постын жаз, соңында «тапсырыс WhatsApp арқылы, профильдегі сілтеме». Бағаны өзгертпе.",
    "стипендия": "84 000 теңге ай сайынғы стипендия акциясы туралы қысқа қызықты пост (шарттарды БИЗНЕС-ДЕРЕКТЕР бойынша өзгертпей), соңында «толық ақпарат парақшада».",
    "қызмет туралы": "Бір нақты қызмет туралы жұмсақ сату посты (мысалы курстық жұмыс, ҚМЖ, дипломдық презентация): студенттің мәселесі → біз шеше аламыз → WhatsApp профильде. Баға тек прайстан, қысым жоқ, 2-4 сөйлем.",
    "тренд-пост": ("Тренд журналындағы механикалардың БІРІН ҒАНА таңдап жаз (араластырма!): не ТЕК қысқа POV-жағдай, "
        "не ТЕК Күту/Шындық (2-3 жол), не ТЕК 3-5 пунктті нақты тізім, не ТЕК өмірлік сұрақ. Бір пост = бір ой, "
        "ортасынан бөлек чеклист не соңына «бұл ... арналған пост, кім келіседі, сақтап ал» жапсырмасын ҚОСПА. Сату мен сілтеме жоқ."),
    "қызмет-креатив": ("Негізгі қызмет туралы КРЕАТИВ пост: дипломдық/курстық жұмысқа көмек. Тікелей «біз жазамыз» емес, релатабельді не күлкілі "
        "жағдай арқылы (POV, күту/шындық, мини-сценка, «дипломды кешіктіріп жүргеніңнің 3 белгісі»), сосын бір сөйлемде біз қалай көмектесеміз, "
        "соңғы жолда жұмсақ CTA: «WhatsApp арқылы жаз: studentswork.kz/order». Баға тек прайстан (жақсысы мүлде жазба), қысым мен капс жоқ, 2-5 сөйлем."),
    "қысқа вброс": ("Өте қысқа (5-15 сөз, 1-2 жол) пікірталас тудыратын тірі ой немесе студенттік бақылау "
        "(мысалы: «Түнгі 2-дегі презентация — бөлек өнер», «Курстық жұмысты соңғы түні жазғандар ғана түсінеді»). "
        "Эмодзисіз, тізімсіз, хэштегсіз, сату мен сілтеме МҮЛДЕМ ЖОҚ — тек пікір жинау үшін."),
}
SALES = tuple(PROFILE.get("sales_kinds", ("прайс", "стипендия", "қызмет туралы", "қызмет-креатив")))
PRICE_KINDS = tuple(PROFILE.get("price_kinds", ("прайс", "стипендия")))
PRICE_MAX_WEEK = int(os.environ.get("PRICE_MAX_WEEK", "2"))       # at most N price/stipend posts per 7 days
PRICE_MIN_GAP_DAYS = float(os.environ.get("PRICE_MIN_GAP_DAYS", "2"))

def price_posts_since(days):
    if not PRICE_KINDS:
        return []
    q = ",".join("?" * len(PRICE_KINDS))
    return db_rows(f"SELECT kind, ts FROM posts WHERE kind IN ({q}) AND ts>? ORDER BY ts DESC",
                   (*PRICE_KINDS, int(time.time() - days * 86400))) or []

def choose_service_kind(now=None):
    """Daily service slot: the agent itself decides creative service post vs. an occasional price/stipend post.
    Hard caps (code): <= PRICE_MAX_WEEK price/stipend posts per 7 days, >= PRICE_MIN_GAP_DAYS apart. Inside the caps Claude judges."""
    if not PRICE_KINDS:
        return "қызмет-креатив", "no_price_kinds"
    now = now or datetime.datetime.now(ALMATY)
    week = price_posts_since(7)
    if len(week) >= PRICE_MAX_WEEK or (week and time.time() - week[0][1] < PRICE_MIN_GAP_DAYS * 86400):
        return "қызмет-креатив", "лимит"
    last = {k: max([t for kk, t in week if kk == k], default=0) for k in PRICE_KINDS}
    # NB: 'прайс'/'стипендия' exist only in some profiles (esse has just
    # 'баға-разбор', pedagog has 'ұтыс-пост'/'баға-разбор'). A hard lookup
    # last['прайс'] raised KeyError and killed the whole service slot
    # (20.11 pedagog 21:28, esse 22:02) — .get() + options built from
    # PRICE_KINDS only, so Claude is never offered a kind the account
    # does not have.
    ago = lambda k: f"{(time.time() - last.get(k, 0)) / 86400:.0f} күн бұрын" if last.get(k) else "7 күнде болмаған"
    _KIND_BLURB = {
        "прайс": "нақты бағалармен прайс пост",
        "стипендия": "84 000 теңге стипендия акциясы",
        "ұтыс-пост": "белсенді ұтыс акциясы туралы пост",
        "баға-разбор": "баға неге осылай есептелетінін түсіндіру",
    }
    options = "\n".join(
        f"{k} — {_KIND_BLURB.get(k, k)} (соңғысы: {ago(k)})."
        for k in PRICE_KINDS)
    answer_words = ", ".join(["креатив"] + list(PRICE_KINDS))
    recent = "\n".join(f"- {r[0]}: {(r[1] or '')[:90]}" for r in
                       db_rows("SELECT kind, text FROM posts ORDER BY ts DESC LIMIT 8") or []) or "(жоқ)"
    brand = PROFILE.get("brand", "studentswork.kz")
    ans = claude(f"Сен {brand} Threads аккаунтының контент-редакторысың. Тек бір сөзбен жауап бер.",
                 f"Бүгін {now:%Y-%m-%d}, {WEEKDAY_MOOD[now.weekday()]}. Маусым: {SEASON_PAINS[now.month]}.\n"
                 f"Күнделікті қызмет слотына не шығарамыз? Нұсқалар:\n"
                 f"креатив — негізгі қызмет туралы креатив пост (әдепкі, көбіне осы);\n"
                 f"{options}\n"
                 f"Баға/акция түрлері тек орынды болса ғана: маусым қызған кезде, көп адам баға сұраған кезде, жиі емес (аптасына 1-2 рет ең көбі). "
                 f"Соңғы посттар:\n{recent}\nЖауап: {answer_words}.", 40, fast=True) or ""
    a = ans.strip().lower()
    for k in PRICE_KINDS:
        if a.startswith(k) or (k in a and "креатив" not in a):
            return k, "claude"
    return "қызмет-креатив", "claude"

SERVICE_ANGLES = PROFILE.get("service_angles") or ["дипломдық жұмыс: тақырыптан қорғауға дейін", "курстық жұмыс: дедлайн ертең", "дипломның бір тарауы не түзету (жетекші қайтарды)",
                  "антиплагиат пен рәсімдеу (ГОСТ, әдебиет тізімі)", "дипломдық презентация мен қорғауға сөз"]

def _json_from(txt):
    """Extract a JSON object from model output.

    Tolerant of markdown fences and trailing commas; returns None when
    no parseable object exists. (21.11: the carousel vision check got two
    non-JSON answers in a row and the carousel died — a bare json.loads
    on the raw text was too brittle.)
    """
    if not txt:
        return None
    t = str(txt).strip()
    t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.I)
    t = re.sub(r"\s*```$", "", t)
    cands = [t]
    if "{" in t and "}" in t:
        cands.append(t[t.find("{"):t.rfind("}") + 1])
    for cand in cands:
        if not cand:
            continue
        try:
            return json.loads(cand)
        except Exception:
            pass
    # Last resort: repair trailing commas before } or ].
    fixed = re.sub(r",\s*([}\]])", r"\1", cands[-1])
    try:
        return json.loads(fixed)
    except Exception:
        return None


VISION_UNAVAILABLE = "vision_unavailable"

def load_cplan():
    try:
        with open(CPLAN_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_cplan(p):
    tmp = CPLAN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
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
        brand = PROFILE.get("brand", "Studentswork.kz")
        audience = PROFILE.get("audience", "Қазақстан студенттері (колледж, университет, магистратура), мұғалімдер (ҚМЖ)")
        sales_rule = (
            "- Сату мен контентті кезектестір: күніне ең көбі 2 сату посты (прайс/стипендия/қызмет туралы), қалғаны пайдалы немесе қызықты контент. Прайс аптасына 1-2 рет, стипендия 2-3 күнде бір рет.\n"
            if PRICE_KINDS else
            "- Сату мен контентті кезектестір: күніне ең көбі 1-2 жұмсақ сату посты (қызмет туралы/қызмет-креатив), қалғаны пайдалы немесе қызықты контент.\n"
        )
        prompt = (
            f"{brand} Threads аккаунтына 10 күндік контент-жоспар құр. Аудитория: {audience}.\n"
            f"Күндер:\n{info}\n\nФОРМАТТАР (тек осы атаулар):\n" + "\n".join(f"- {k}: {v[:140]}" for k, v in FORMATS.items())
            + "\n\nЕРЕЖЕЛЕР:\n- Әр күнге бір тақырып-идея (theme) және 8 пост идеясы.\n"
            + sales_rule +
            "- Форматтар араласып тұрсын: бір күнде бір формат 2 реттен артық емес, қатарынан бір формат келмесін. Пайдалы тізім мен SOS-тізім жиі (олар ең көп лайк пен жіберу жинайды), сауалнама күніне ЕҢ КӨБІ 1 рет (артық болса сұрақ-пост қылып жаз), сұрақ күн сайын.\n"
            "- Маусым мен оқу күнтізбесін ескер (қазіргі кезең, дедлайндар, мерекелер).\n"
            "- ТАҚЫРЫП ҚАЙТАЛАНБАСЫН: төмендегі бұрынғы тақырыптар мен жоспарланғандарды қайталама, әр идея нақты әрі бірегей болсын.\n"
            f"\nСТАТИСТИКА (қай формат жақсы жұмыс істейді):\n{_perf_summary()}\n" + insights_block(10) +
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

def _fallback_today_ideas(n=9):
    """Yesterday's best formats/topics as today's ideas (M2): when Claude
    fails and the month plan has nothing, the day still gets a plan instead
    of {"today": "failed"}. No invented topics — only formats/topics that
    already performed. Sales formats are left out: a fallback day is organic."""
    rows = db_rows(f"SELECT kind, topic FROM posts WHERE ts>? AND COALESCE(deleted,0)=0 AND kind!='' ORDER BY {SCORE} DESC LIMIT ?",
                   (int(time.time()) - 36 * 3600, n))
    ideas = []
    for kind, topic in rows:
        if kind in FORMATS and kind not in ("прайс", "стипендия"):
            ideas.append({"format": kind, "topic": (topic or kind)[:90]})
    if len(ideas) < 3:
        # Yesterday was thin: pad with the best formats overall.
        for (kind,) in db_rows(f"SELECT kind FROM posts WHERE kind!='' GROUP BY kind ORDER BY AVG{SCORE} DESC LIMIT 5"):
            if kind in FORMATS and kind not in ("прайс", "стипендия") and all(i["format"] != kind for i in ideas):
                ideas.append({"format": kind, "topic": kind})
    return ideas[:n]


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
        + f"\n\nФОРМАТ НӘТИЖЕЛЕРІ:\n{_perf_summary()}\n" + insights_block(8)
        + "\nСоңғы тақырыптар (қайталама):\n" + "\n".join("- " + t for t in recent_topics(40))
        + f"\n\nОсы негізде бүгінге дәл {n} пост идеясын нақтыла: жақсы жұмыс істеген форматты көбірек, нашарын азырақ; "
        "сату посттары ең көбі 2, қатар тұрмасын; әр идеяда БІР нақты суть/тезис/фишка болсын (3-4 қызметті жалпы тізетін бос су болмасын) "
        "және нақты бұрыш (angle: хук немесе бірінші жол идеясы) қос. Шамамен 20% идеяны Қазақстандық орыс тілінде, қалғанын тірі қазақша/аралас стильде бер. Форматтар тек: "
        + ", ".join(FORMATS) + '.\nТек JSON: {"theme":"...","ideas":[{"format":"...","topic":"...","angle":"..."}]}'
    )
    got = _json_from(claude("Сен SMM-стратегсің. Тек жарамды JSON қайтарасың.", prompt, 3000, timeout=200, fast=True) or "")
    ideas = [i for i in (got or {}).get("ideas", []) if i.get("format") in FORMATS and i.get("topic")]
    fallback = False
    if not ideas and base:
        ideas = base.get("ideas", [])
    if not ideas:
        # M2: Claude failed and the month plan has nothing — build today's
        # ideas from yesterday's best formats instead of leaving the day
        # without a plan.
        ideas = _fallback_today_ideas(n)
        fallback = bool(ideas)
    if not ideas:
        return {"today": "failed"}
    p = load_cplan()
    p["today"] = {"date": day, "theme": (got or base or {}).get("theme", "") or ("(fallback: кешегі үздік форматтар)" if fallback else ""), "ideas": ideas, "used": []}
    save_cplan(p)
    return {"today": "refined", "theme": p["today"]["theme"], "ideas": [f"{i['format']}: {i['topic']}" for i in ideas], "fallback": fallback}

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

LAST_META = {"kind": "", "topic": "", "poll": None, "quote_post_id": "", "promo": None}

def _pick_quote_target(s):
    """Pick a recent unquoted high-engagement non-manual foreign post from market_posts."""
    quoted = set(str(x) for x in s.get("quoted_ids", []))
    cutoff = int(time.time()) - 7 * 86400
    rows = db_rows(
        "SELECT id, username, text, likes, replies, query FROM market_posts "
        "WHERE ts>? AND length(text)>25 AND COALESCE(source,'')<>'manual' AND COALESCE(username,'')<>? "
        # Failed attempts have their own per-account seven-day window; never
        # overwrite successful quoted_ids or spend candidate slots on failures.
        "AND NOT EXISTS (SELECT 1 FROM kv WHERE k='quote_cooldown:' || market_posts.id AND CAST(v AS INTEGER)>?) "
        "ORDER BY (likes + 3*replies + 2*reposts) DESC, ts DESC LIMIT 12",
        (cutoff, MY_USERNAME or "", cutoff),
    )
    for pid, uname, txt, lk, rp, qr in rows:
        spid = str(pid or "")
        if spid.isdigit() and spid not in quoted:
            return {"id": spid, "username": uname or "?", "text": txt or "", "likes": lk or 0, "replies": rp or 0, "query": qr or ""}
    return None

LIGHT_FORMATS = {"қысқа вброс", "студент сұрағы", "педагог сұрағы", "мини-оқиға", "студенттік әзіл", "мұғалім өмірі", "сауалнама"}

# ---------------- post quality pack: 3 drafts + reader judge, real questions, hit sequels, rubrics, real cases ----------------

IS_TEACHER = "педагог сұрағы" in FORMATS
Q_FORMAT = "педагог сұрағы" if IS_TEACHER else "студент сұрағы"
SEQUEL_KIND = "хит жалғасы"
CASE_KIND = "кейс"
# Formats the agent only uses on its own triggers (never planned by the month/day plan, so they are not in FORMATS).
EXTRA_FORMATS = {
    SEQUEL_KIND: ("Кеше-алдыңғы күні жақсы өткен өз постыңның ЖАЛҒАСЫ (бұл пост сол постты цитаталайды, оқырман түпнұсқаны көреді). "
                  "Үш жолдың БІРІН таңда: 2-бөлім (жаңа нақты пайда не келесі қадам), ең танымал комментке жауап (комментті өз сөзімен еске сал), "
                  "не сол коммент авторымен ақылды дау. Түпнұсқаны қайталама, жаңа ой қос. 1-5 сөйлем. Сату мен сілтеме жоқ."),
    CASE_KIND: ("Нақты клиент кейсі: жағдай (не болды, қандай қиындық, қанша уақыт қалды) → біз не істедік (1 сөйлем) → нәтиже (тек кейсте бар нәтиже). "
                "Клиент анонимді: аты, ник, телефон, оқу орнының аты ЖОҚ («бір студент», «4-курс», «бір мұғалім»). Кейсте жоқ сан мен фактіні ойдан қоспа. "
                "2-5 сөйлем, тірі тіл, соңғы жолда жұмсақ CTA."),
}

def format_brief(kind):
    return FORMATS.get(kind) or EXTRA_FORMATS.get(kind) or ""

# --- 1. three drafts with different hooks, a strict reader picks the one they would not scroll past ---

POST_DRAFTS = max(1, min(4, int(os.environ.get("POST_DRAFTS", "2") or 2)))

def _hook_options(topic, angle, recent_lines, ctx_block="", n=3):
    """Up to n distinct, non-repetitive first-line hooks for ONE topic (best first) and the editor's reason."""
    if os.environ.get("TWO_STEP_HOOK", "1") != "1":
        return [], ""
    brand = PROFILE.get("brand", ACCOUNT)
    audience = PROFILE.get("audience", "аудитория")
    ask = (
        f"Сен {brand} ({audience}) аккаунтының хук-редакторысың.\n"
        f"Тақырып: {topic or '-'}\nБағыт: {angle or '-'}\n"
        + (f"{ctx_block[:500]}\n" if ctx_block else "")
        + f"Соңғы посттар (қайталама):\n" + ("\n".join("- " + r[:90] for r in recent_lines[:8]) or "(жоқ)")
        + "\n\nДӘЛ ОСЫ тақырыпқа 1 секундта тоқтататын 4 ТҮРЛІ бірінші жол (хук) ойлап тап. "
        "Ойды шашыратпа — 4-еуі де осы тақырыптың ішінде болсын, бірақ әрқайсысы басқа тәсілмен (сұрақ, өткір тезис, сахна, сан). "
        "Ең өткір 1-еуін таңдап, тек JSON қайтар:\n"
        '{"hooks":["...","...","...","..."],"best":"...","why":"..."}'
    )
    try:
        raw = claude("Тек жарамды JSON қайтар.", ask, 360, timeout=45, fast=True, priority="normal")
        got = _json_from(raw or "") or {}
        cands = [str(got.get("best") or "").strip()] + [str(x).strip() for x in (got.get("hooks") or [])]
        out = []
        for h in cands:
            if len(h) >= 10 and not _sim_too_close(h, recent_lines, threshold=0.48) and not _sim_too_close(h, out, threshold=0.6):
                out.append(h)
        return out[:n], str(got.get("why") or "").strip()
    except Exception:
        return [], ""

def _hook_line(h, why=""):
    return f"Бірінші жол хукы: «{h}»" + (f" ({why[:90]})" if why else "")

def judge_drafts(drafts, kind="", topic=""):
    """A strict reader from the audience ranks the drafts by 'would I stop scrolling'. Returns (indices best-first, why).
    Falls back to the original order when there is one draft or the answer is unusable."""
    order = list(range(len(drafts)))
    if len(drafts) < 2 or os.environ.get("DRAFT_JUDGE", "1") != "1":
        return order, ""
    reader = PROFILE.get("judge_reader") or (
        "Қазақстандағы мектеп мұғалімісің: сабақ, ҚМЖ, аттестация, отчёттан шаршағансың, Threads-ты үзілісте 2 минут қана айналдырасың"
        if IS_TEACHER else
        "19 жастағы қазақстандық студентсің: дедлайн, курстық жұмыс, сессия, Threads-ты түнде жылдам айналдырасың, жарнама мен ИИ-суды бірден танисың")
    listing = "\n\n".join(f"[{i + 1}]\n{d[:700]}" for i, d in enumerate(drafts))
    ask = (
        f"{reader}. Лентада {len(drafts)} пост келді (формат: {kind or '-'}, тақырып: {topic or '-'}).\n\n{listing}\n\n"
        "Қатал бол. Әрқайсысын 1-10 бағала: бірінші жолда тоқтайсың ба, өз өміріңді танисың ба, бір нақты ой бар ма, тірі адам жазғандай ма. "
        "Бос су, жалпы тізім, шаблон «Әрине», жарнама қысымы, ойдан шыққан факт болса ұпайды қатты түсір. "
        "Тым ұзын пост, бір-бірімен байланыспаған үзік сөйлемдер, «бекіту, жинау, көрсету, түзету» сияқты жалаң тізім-сөйлем, "
        "мағынасыз не бұрмаланған сөз (мысалы «курстықты» деген сөз жоқ, «курстық жұмыс» дейді) болса ұпайды қатты түсір. "
        'Тек JSON: {"scores":[...],"ranking":[ең жақсысының нөмірі, ...],"why":"жеңімпаз неге (1 сөйлем)"}'
    )
    try:
        got = _json_from(claude("Сен қатал оқырмансың. Тек жарамды JSON қайтарасың.", ask, 400, timeout=60, fast=True) or "") or {}
        rank = [int(x) - 1 for x in (got.get("ranking") or []) if str(x).strip().lstrip("-").isdigit()]
        rank = [i for k, i in enumerate(rank) if 0 <= i < len(drafts) and i not in rank[:k]]
        if not rank:
            sc = got.get("scores") or []
            if len(sc) == len(drafts) and all(isinstance(x, (int, float)) for x in sc):
                rank = sorted(order, key=lambda i: -sc[i])
        if rank:
            return rank + [i for i in order if i not in rank], str(got.get("why") or "").strip()
    except Exception:
        pass
    return order, ""

# --- 2. real audience questions (comments under our posts + outreach leads) become posts in their own words ---

QUESTION_RX = re.compile(
    r"\?|(?<![\w])(қалай|қанша|қашан|қайда|қайсы\w*|неге|неліктен|не істе\w*|бола ма|бола ма екен|кім|"
    r"как|сколько|когда|можно ли|успе\w*|реально ли|что делать|подскаж\w*|помогите|где)(?![\w])"
    r"|\s(ма|ме|ба|бе|па|пе)(?:\s|$)", re.I)
_Q_SCRUB_RX = re.compile(r"@[\w.]+|https?://\S+|\S+@\S+\.\w+|\+?[78][\s(-]*7\d{2}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}")

def _scrub(text):
    """Strip @handles, links, e-mails and KZ phone numbers (privacy) and collapse spaces."""
    return re.sub(r"\s+", " ", _Q_SCRUB_RX.sub(" ", str(text or ""))).strip(" -—•")

def is_real_question(text):
    t = _scrub(text)
    if not (12 <= len(t) <= 240) or not QUESTION_RX.search(t) or ABUSE.search(t):
        return False
    if PRICE_ASK.search(t) and len(t) < 45:           # bare "сколько стоит / қанша тұрады" is a lead, not a post idea
        return False
    return len(_toks(t)) >= 3

def harvest_questions(days=45):
    """Copy real questions from comments under our posts and relevant outreach leads into `questions` (idempotent)."""
    since = int(time.time()) - days * 86400
    have = [r[0] for r in db_rows("SELECT text FROM questions ORDER BY ts DESC LIMIT 300")]
    rows = [("c:" + str(i), ts, "comment", txt) for i, ts, txt in
            db_rows("SELECT id, ts, comment FROM replies WHERE ts>? AND COALESCE(username,'')<>? AND COALESCE(comment,'')<>''",
                    (since, MY_USERNAME or ""))]
    rows += [("l:" + str(i), ts, "lead", txt) for i, ts, txt in
             db_rows("SELECT post_id, ts, text FROM leads WHERE ts>? AND COALESCE(relevant,0)=1 AND COALESCE(text,'')<>''", (since,))]
    added = 0
    for qid, ts, src, txt in rows:
        if not is_real_question(txt):
            continue
        t = _scrub(txt)
        if _sim_too_close(t, have, threshold=0.6):
            continue
        if db_rows("SELECT 1 FROM questions WHERE id=?", (qid,)):
            continue
        db_exec("INSERT OR IGNORE INTO questions(id, ts, source, text) VALUES(?,?,?,?)", (qid, int(ts or time.time()), src, t))
        have.append(t); added += 1
    return added

def pick_real_question(recent_posts=()):
    """Newest unused real question (30 days) that does not repeat a recent post; None when there is none."""
    if os.environ.get("REAL_QUESTIONS", "1") != "1":
        return None
    if time.time() - float(kv_get("q_harvest_ts", 0) or 0) > 3 * 3600:
        kv_set("q_harvest_ts", int(time.time()))
        try:
            harvest_questions()
        except Exception as e:
            log_event("warn", "questions", f"сұрақ жинау қатесі: {str(e)[:200]}")
    for qid, txt, src in db_rows("SELECT id, text, source FROM questions WHERE COALESCE(used_post,'')='' AND ts>? ORDER BY ts DESC LIMIT 20",
                                 (int(time.time()) - 30 * 86400,)):
        if not _sim_too_close(txt, list(recent_posts), threshold=0.5):
            return {"id": qid, "text": txt, "source": src}
    return None

# --- 3. a hit gets a sequel 1-2 days later (quote of the original: part 2, answer to the top comment, or a debate) ---

HIT_X = float(os.environ.get("HIT_X", "1.8"))

def find_hit_for_sequel(now_ts=None):
    """Our post from 20-48h ago that clearly beat the 30-day average (views or engagement), not yet continued.
    At most one sequel per 2 days. Returns {id, text, kind, views, score, ratio} or None."""
    if os.environ.get("HIT_SEQUELS", "1") != "1":
        return None
    now_ts = int(now_ts or time.time())
    last = db_rows("SELECT MAX(ts) FROM posts WHERE kind=?", (SEQUEL_KIND,))
    if last and last[0][0] and now_ts - last[0][0] < 2 * 86400:
        return None
    base = db_rows(f"SELECT COALESCE(views,0), {SCORE} FROM posts WHERE ts>? AND ts<? AND COALESCE(deleted,0)=0 AND COALESCE(stats_ts,0)>0",
                   (now_ts - 30 * 86400, now_ts - 20 * 3600))
    if len(base) < 8:
        return None
    avg_v = sum(r[0] for r in base) / len(base); avg_s = sum((r[1] or 0) for r in base) / len(base)
    best = None
    for pid, text, kind, views, sc in db_rows(
            f"SELECT id, text, kind, COALESCE(views,0), {SCORE} FROM posts WHERE ts>? AND ts<? AND COALESCE(deleted,0)=0 "
            "AND COALESCE(stats_ts,0)>0 AND COALESCE(kind,'') NOT IN (?,?) AND id NOT LIKE 'manual%'",
            (now_ts - 48 * 3600, now_ts - 20 * 3600, SEQUEL_KIND, CASE_KIND)):
        if kind in PRICE_KINDS or kv_get(f"sequel_of_{pid}") or int(kv_get(f"sequel_try_{pid}", 0) or 0) >= 2:
            continue
        ratio = max(views / avg_v if avg_v else 0, (sc or 0) / avg_s if avg_s else 0)
        if ratio >= HIT_X and ((sc or 0) >= 5 or views >= 300) and (not best or ratio > best["ratio"]):
            best = {"id": str(pid), "text": text or "", "kind": kind or "", "views": views, "score": sc or 0, "ratio": round(ratio, 2)}
    return best

def top_comments(post_id, n=3):
    """Most useful audience comments under our post: questions first, then the longest."""
    rows = [_scrub(r[0]) for r in db_rows("SELECT comment FROM replies WHERE post_id=? AND COALESCE(username,'')<>? AND COALESCE(comment,'')<>''",
                                          (post_id, MY_USERNAME or ""))]
    rows = [r for r in rows if len(r) >= 8 and not ABUSE.search(r)]
    return sorted(dict.fromkeys(rows), key=lambda r: (not QUESTION_RX.search(r), -len(r)))[:n]

# --- 4. fixed weekday rubrics: the account becomes recognisable, people come back for a format ---

DEFAULT_RUBRICS_STUDENT = {
    0: {"name": "Сессия SOS", "emoji": "🆘", "formats": ["SOS-тізім", "кеңес қадамдар"],
        "brief": "апта басындағы ең ыстық оқу мәселесіне (сессия, рубежка, курстық жұмыс, дедлайн) жедел нақты көмек"},
    2: {"name": "Разбор ошибки", "emoji": "🔍", "formats": ["кеңес қадамдар", "пайдалы тізім"],
        "brief": "курстық жұмыс/диплом/эссе/презентацияда студенттер жиі жіберетін БІР нақты қате: қате → неге қате → қалай дұрыс"},
    4: {"name": "Жиза", "emoji": "😅", "formats": ["студенттік әзіл", "мини-оқиға"],
        "brief": "апта соңындағы релатабельді студенттік жағдай, досыңды белгілегің келетіндей"},
}
DEFAULT_RUBRICS_TEACHER = {
    0: {"name": "Аттестация SOS", "emoji": "🆘", "formats": ["SOS-тізім", "кеңес қадамдар"],
        "brief": "апта басындағы мұғалімнің ең ыстық шаруасына (аттестация, ҚМЖ, отчёт, ашық сабақ) жедел нақты көмек"},
    2: {"name": "Разбор ошибки", "emoji": "🔍", "formats": ["кеңес қадамдар", "пайдалы тізім"],
        "brief": "ҚМЖ/ашық сабақ/ғылыми жоба/портфолиода мұғалімдер жиі жіберетін БІР нақты қате: қате → неге қате → қалай дұрыс"},
    4: {"name": "Мұғалім жизасы", "emoji": "😅", "formats": ["мұғалім өмірі", "мини-оқиға"],
        "brief": "апта соңындағы мұғалім өмірінен релатабельді жағдай, әріптесіңді белгілегің келетіндей"},
}

def rubric_for(day):
    """Today's rubric {name, emoji, format, brief} or None. Profile `rubrics` ({weekday: {...}}) overrides the defaults; RUBRICS=0 turns it off."""
    if os.environ.get("RUBRICS", "1") != "1" or not is_biz():
        return None
    src = PROFILE.get("rubrics") or (DEFAULT_RUBRICS_TEACHER if IS_TEACHER else DEFAULT_RUBRICS_STUDENT)
    r = src.get(day.weekday()) or src.get(str(day.weekday()))
    if not r:
        return None
    fmt = next((f for f in (r.get("formats") or [r.get("format")]) if f in FORMATS and f not in SALES), None)
    return dict(r, format=fmt) if fmt else None

# --- 5. real client cases (forwarded to the Telegram bot) become anonymous case posts ---

CASE_MIN_GAP_DAYS = float(os.environ.get("CASE_MIN_GAP_DAYS", "2"))

def case_add(text, image="", source="tg"):
    t = _scrub(text)[:1500]
    if len(t) < 8 and not image:
        return None
    return db_insert("INSERT INTO cases(ts, text, image, source) VALUES(?,?,?,?)", (int(time.time()), t, image or "", source))

def _case_text_from_image(path):
    """Read a review/result screenshot once and keep only what it says (no names), so drafts can use it."""
    try:
        with open(path, "rb") as f:
            blocks = _normalize_img_bytes(f.read())[:1]
    except Exception:
        return ""
    ask = ("Бұл клиенттің отзывы не нәтижесінің скриншоты. Тек ондағы мазмұнды (не болды, нәтиже, баға/балл, мерзім, клиент сезімі) "
           "2-4 сөйлеммен қысқа жаз. Аты, ник, телефон, оқу орны, аватар туралы ЖАЗБА. Мазмұн жоқ болса EMPTY қайтар.")
    out = (claude("Сен мұқият редакторсың.", blocks + [{"type": "text", "text": ask}], 400, fast=True) or "").strip()
    return "" if out.upper().startswith("EMPTY") else _scrub(out)

def pick_case(now_ts=None):
    """Oldest new case, when the last case post is at least CASE_MIN_GAP_DAYS old. Screenshots are read on first use."""
    now_ts = int(now_ts or time.time())
    last = db_rows("SELECT MAX(ts) FROM posts WHERE kind=?", (CASE_KIND,))
    if last and last[0][0] and now_ts - last[0][0] < CASE_MIN_GAP_DAYS * 86400:
        return None
    for cid, text, image in db_rows("SELECT id, text, image FROM cases WHERE status='new' ORDER BY ts ASC LIMIT 5"):
        text = text or ""
        if image and os.path.exists(image) and not kv_get(f"case_img_read_{cid}"):
            kv_set(f"case_img_read_{cid}", 1)
            seen = _case_text_from_image(image)
            if seen:
                text = (text + "\n" + seen).strip()
                db_exec("UPDATE cases SET text=? WHERE id=?", (text, cid))
        if len(text) >= 8:
            return {"id": cid, "text": text}
        db_exec("UPDATE cases SET status='empty' WHERE id=?", (cid,))
    return None

def _gen_drafts(prompts, max_tokens=1500):
    """Write draft 0 first to prime Anthropic's prompt cache, then the remaining drafts."""
    sp = system_prompt()
    if len(prompts) <= 1:
        return [claude(sp, u, max_tokens, priority="high") for u in prompts]
    from concurrent.futures import ThreadPoolExecutor

    def one(u):
        try:
            return claude(sp, u, max_tokens, priority="high")
        except Exception as e:
            log_event("warn", "draft", f"нұсқа жазылмады: {type(e).__name__}: {str(e)[:160]}")
            return ""

    first = one(prompts[0])
    if claude_budget_status()["mode"] == "capped":
        return [first] + [""] * (len(prompts) - 1)
    rest = prompts[1:]
    if len(rest) == 1:
        return [first, one(rest[0])]
    with ThreadPoolExecutor(max_workers=len(rest)) as ex:
        return [first] + list(ex.map(one, rest))

SCOUT_BRIEF_DATE = "2026-11-20"
SCOUT_ANGLES_PER_DAY = 1  # at most 1 scout angle per account per day (20 angles total)
# B4: the brief's own date (from the filename), set by _pick_scout_angle from
# load_scout_brief()["brief_date"]; SCOUT_BRIEF_DATE above is only the fallback.
_SCOUT_BRIEF_DATE = {"v": SCOUT_BRIEF_DATE}


def _claim_scout_day(today):
    """Atomically claim today's scout angle (first writer wins across processes).
    Yesterday's row is stale and may be replaced; today's row is never stolen.
    The DELETE + INSERT pair is safe: INSERT OR IGNORE on the PRIMARY KEY is
    the arbiter, so two concurrent trend posts can never both claim the day."""
    key = f"scout_day_{MY_USERNAME}"
    try:
        db_exec("DELETE FROM kv WHERE k=? AND v<>?", (key, json.dumps(today)))
    except Exception:
        pass
    return kv_claim_once(key, today)


def _pick_scout_angle():
    """One scout-brief angle per account per day (atomic kv claim), or None.
    Never raises; missing/empty brief -> None -> caller falls back to the trend journal.

    B5: the pick claims the day AND advances scout_i at once (existing tests
    assert that), but the angle is only SPENT on successful publish:
    _pick_scout_angle records the pick as pending; _confirm_scout_angle()
    (called from cmd_post after publish) clears the pending record, and
    _release_scout_angle() (fallback/empty-post/publish failure) rolls the
    claim back, so the next trend slot re-picks the same angle instead of
    burning it on a post that never used it."""
    try:
        brief = scout_brief.load_scout_brief()
        angles = brief.get(MY_USERNAME) or []
        if not angles:
            return None
        _SCOUT_BRIEF_DATE["v"] = brief.get("brief_date") or SCOUT_BRIEF_DATE
        today = datetime.datetime.now(ALMATY).date().isoformat()
        if not _claim_scout_day(today):
            return None  # already used today's scout angle (or a concurrent post claimed it)
        i = int(kv_get(f"scout_i_{MY_USERNAME}", 0) or 0) % len(angles)
        kv_set(f"scout_i_{MY_USERNAME}", i + 1)
        kv_set(f"scout_pending_{MY_USERNAME}",
               {"day": today, "i": i, "angle": angles[i], "brief_date": _SCOUT_BRIEF_DATE["v"]})
        return angles[i]
    except Exception:
        return None


def _confirm_scout_angle():
    """The trend post that used today's scout angle was published: the angle
    is spent. Only the pending record is cleared (scout_i already advanced
    at pick time). Never raises."""
    try:
        kv_release(f"scout_pending_{MY_USERNAME}")
    except Exception:
        pass


def _release_scout_angle():
    """The trend slot did NOT publish the scout angle (fallback/template post,
    empty-post error, publish failure): roll the claim back so the next trend
    slot re-picks the same angle. Restores scout_i only if it still points
    just past the pending index (another day's pick must never be rewound).
    Never raises."""
    try:
        pending = kv_get(f"scout_pending_{MY_USERNAME}") or {}
        if not isinstance(pending, dict) or not pending.get("angle"):
            return
        i = int(pending.get("i", 0))
        if int(kv_get(f"scout_i_{MY_USERNAME}", 0) or 0) == i + 1:
            kv_set(f"scout_i_{MY_USERNAME}", i)
        kv_release(f"scout_day_{MY_USERNAME}")
        kv_release(f"scout_pending_{MY_USERNAME}")
        log_event("info", "scout", f"угол возвращён (пост его не использовал): {(pending.get('angle') or '')[:80]}")
    except Exception:
        pass


def _trend_pick(rows, day=None):
    """Pick one of the top trend rows, decorrelated across sibling accounts.

    The trends table lives in the per-account DB, so a plain
    random.choice(rows[:3]) can hand all three sibling accounts the same
    trend on the same day. Siblings take different slots of the top rows
    (rotating daily); an unknown or single account falls back to a stable
    (account, day) hash.
    """
    if not rows:
        return None
    top = rows[:3]
    day = day or datetime.datetime.now(ALMATY).date().isoformat()
    try:
        sibs = sorted(accounts.configured_accounts())
    except Exception:
        sibs = []
    if MY_USERNAME in sibs and len(sibs) > 1:
        try:
            day_n = datetime.date.fromisoformat(day).toordinal()
        except ValueError:
            day_n = 0
        return top[(sibs.index(MY_USERNAME) + day_n) % len(top)]
    h = hashlib.sha256(f"{MY_USERNAME}|{day}".encode()).hexdigest()
    return top[int(h[:8], 16) % len(top)]


# --- poll cap: at most 1 poll per account per day (Almaty date) ---
POLL_KIND = "сауалнама"
POLL_MAX_PER_DAY = int(os.environ.get("POLL_MAX_PER_DAY", "1"))


def _almaty_day_start(day):
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=ALMATY).timestamp())


def polls_posted_today(now=None):
    """Polls already published today (Almaty date), from the posts table.
    A poll that fell back to an A)/B) text list still counts (kind stays 'сауалнама')."""
    day = (now or datetime.datetime.now(ALMATY)).date()
    start = _almaty_day_start(day)
    rows = db_rows("SELECT COUNT(*) FROM posts WHERE kind=? AND ts>=? AND ts<?",
                   (POLL_KIND, start, start + 86400))
    return (rows or [(0,)])[0][0]


def poll_allowed():
    if polls_posted_today() >= POLL_MAX_PER_DAY:
        return False
    # A claim held by an in-flight concurrent publish also blocks: the check
    # in cmd_post must not pass twice before either post lands in the DB.
    return not poll_claim_exists()


def claim_poll_slot(day=None):
    """Atomically claim today's single poll slot across processes (first writer wins).
    Fail-closed: the claim is held for the whole day even if the publish then
    fails, so two concurrent posts can never publish two polls."""
    day = day or datetime.datetime.now(ALMATY).date().isoformat()
    try:
        c = db()
        with c:
            cur = c.execute("INSERT OR IGNORE INTO poll_claims(day, ts) VALUES(?,?)", (day, int(time.time())))
            ok = cur.rowcount == 1
        c.close()
        return ok
    except Exception:
        return False


def poll_claim_exists(day=None):
    day = day or datetime.datetime.now(ALMATY).date().isoformat()
    return bool(db_rows("SELECT 1 FROM poll_claims WHERE day=?", (day,)))


# --- first-hour reply priority: fresh posts first, direct questions first ---
# Policy moved to comment_manager.py (team role); imported above so
# bot.first_hour_reply_priority / bot._parse_post_ts keep working.
from comment_manager import FIRST_HOUR_S  # noqa: F401  (re-exported for tests/callers)


class EmptyPostError(RuntimeError):
    """Post generation produced no publishable text after all retries.

    Carries the diagnosis (role/kind/topic/reason) so the scheduler can
    record the slot as failed — with a reason — instead of the post
    silently vanishing. Retrying the same slot cannot help: the fallback
    generation below already tried a different format and topic, so this
    is deliberately NOT a retryable (transient) error for server.py.
    """
    def __init__(self, role="", kind="", topic="", reason=""):
        super().__init__(f"empty post ({role or '-'}/{kind or '-'})" + (f": {reason}" if reason else ""))
        self.role = role or ""
        self.kind = kind or ""
        self.topic = topic or ""
        self.reason = reason or ""


def _fallback_post_text(s, role="", failed_kind="", failed_topic=""):
    """Last-resort draft after the main 3-try loop produced nothing: one
    short opinion post in a different format ('қысқа вброс' / question)
    on a different seasonal topic, checked only by the hard gate and the
    similarity check. Returns a publishable body, or ''.

    Why this exists: the main loop can burn all 3 tries without ever
    telling the model what went wrong — e.g. a 'полезный-ии' draft that is
    too long loses its trailing CTA line to fit_limit(), then fails the
    owner rule that demands that same CTA, then repeats the same shape.
    The fallback breaks out of that loop instead of failing the slot."""
    fb_kind = next((k for k in ("қысқа вброс", "студент сұрағы", "педагог сұрағы") if k in FORMATS), None)
    if not fb_kind:
        return ""
    now = datetime.datetime.now(ALMATY)
    pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
    fb_topic = next((p for p in pains if p and p != (failed_topic or "")), None) or pains[0]
    user = (
        f"Бүгін: {now:%Y-%m-%d}, Алматы уақыты {now:%H:%M}.\n"
        f"Пост форматы: {fb_kind}.\nФормат талабы: {format_brief(fb_kind)}\n"
        f"Тақырып: {fb_topic}\n"
        "ҚЫСҚА ЖАЗ: 1-2 қысқа сөйлем, 5-15 сөз. Басқа тақырыпқа секірме, сату мен сілтеме жоқ.\n"
        f"Соңғы посттарың (қайталама):\n" + "\n".join(f"- {p[:120]}" for p in s["posts"][-10:])
        + "\n\nМәтінге хэштег жазба; ең соңғы жолға бөлек жаз: TAG: <тег> (1-3 сөз, кіші әріппен)."
    )
    try:
        raws = [t for t in _gen_drafts([user]) if t and len(t) > 20]
    except Exception as e:
        log_event("warn", "post", f"fallback нұсқа жазылмады: {type(e).__name__}: {str(e)[:160]}")
        return ""
    for t in raws:
        body, tag = split_tag(t)
        body, poll = split_poll(body)
        body = guard(reviewed(body, f"{PROFILE.get('brand', '')} аккаунтының Threads посты ({fb_kind})"), "post")
        body = qg.fit_limit(body, 500) if body else ""
        if not body or len(body) < 20:
            continue
        if qg.hard_problems(body, "post", MY_USERNAME, getattr(accounts, "PROFILES", {})):
            continue
        if muse.gate(body, MY_USERNAME, muse.ban_list(kv_get), recent_posts=s["posts"][-15:]):
            continue
        if _sim_too_close(body.split("\n---\n", 1)[0], s["posts"][-10:], threshold=0.45):
            continue
        body, tag2 = split_tag(body)
        LAST_KIND["v"] = fb_kind
        LAST_META.update(kind=fb_kind, topic=fb_topic, poll=poll, tag=tag or tag2 or default_tag(role or ""),
                         trend_id=None, role=role or "", promo=None, quote_post_id="",
                         drafts=1, judge="fallback", question_id="", case_id="", sequel_of="", rubric="")
        s["kinds"] = (s.get("kinds", []) + [fb_kind])[-10:]
        save_state(s)
        log_event("info", "post", f"fallback пост ({fb_kind}): негізгі {failed_kind or '-'} 3 реттен кейін бос шықты")
        return body
    return ""


# Deterministic last-resort post templates (no Claude call): fixed Kazakh
# text, no prices, no invented facts, no foreign brands. Used only when
# the main 3-try loop AND the Claude fallback both produced nothing — a
# template post beats a lost slot. Variants rotate by day so the same text
# never repeats two days in a row; the least-similar variant to recent
# posts wins, but even the most similar one still ships.
_TEMPLATE_FALLBACKS = [
    ("question",
     "«{pain}» — сенде қалай? Қай жері қиын екенін жазып кет — жауабын бірге табайық."),
    ("tip",
     "«{pain}»: бір күнде бәрін емес, күніне бір бөлікті бітір — солай үлгересің."),
    ("relatable",
     "«{pain}» дегенде бірден есіңе не түседі? Менікі — соңғы түнгі дедлайн. Сен де солай ма?"),
]
_TEMPLATE_FALLBACKS_TEACHER = [
    ("question",
     "«{pain}» — сіздің мектепте қалай өтеді? Ең көп уақыт алатын тұсын жаза кетіңізші"),
    ("tip",
     "«{pain}»: бәрін бір кеште емес, алдымен оқу мақсаты мен дескрипторды бекітіп алсаңыз, қалғаны тез жиналады"),
    ("relatable",
     "«{pain}» десе, жексенбі кешкі дайындық бірден еске түседі ғой 😅 Сіздерде де солай ма?"),
]


def _max_jaccard(text, history):
    """Highest token-set Jaccard similarity of `text` to any recent post (0..1)."""
    cand = set(_toks(text))
    if not cand or not history:
        return 0.0
    best = 0.0
    for prev in history:
        pt = set(_toks(prev))
        if pt:
            best = max(best, len(cand & pt) / len(cand | pt))
    return best


def _template_fallback_post(s, role="", failed_kind="", failed_topic=""):
    """Last resort: a verified template post (no Claude). Returns a
    publishable body or ''. Only the hard gate applies (no editor leak,
    <=500 chars) — the owner length/CTA soft rules are deliberately
    skipped here: this path runs only to save a slot that would otherwise
    be lost silently."""
    cta = (PROFILE.get("cta_text") or "").strip()
    now = datetime.datetime.now(ALMATY)
    pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
    day_n = now.timetuple().tm_yday
    recent = s["posts"][-10:]
    best = None  # (similarity, body, kind, topic)
    _tpl_pool = _TEMPLATE_FALLBACKS_TEACHER if IS_TEACHER else _TEMPLATE_FALLBACKS
    for i, (vkind, tpl) in enumerate(_tpl_pool):
        pain = pains[(day_n + i) % len(pains)]
        if pain == (failed_topic or ""):
            pain = pains[(day_n + i + 1) % len(pains)]
        pain_cap = pain[:1].upper() + pain[1:]
        body = tpl.format(pain=pain_cap).strip()
        if cta:
            body = f"{body} {cta}"
        kind = None
        if vkind == "question":
            kind = next((k for k in ("студент сұрағы", "педагог сұрағы") if k in FORMATS), None)
        if kind is None:
            kind = "қысқа вброс" if "қысқа вброс" in FORMATS else None
        if kind is None or not body or len(body) < 20 or len(body) > 500:
            continue
        body = guard(body, "post") or ""
        if not body or len(body) < 20:
            continue
        if qg.hard_problems(body, "post", MY_USERNAME, getattr(accounts, "PROFILES", {})):
            continue
        sim = _max_jaccard(body, recent)
        if best is None or sim < best[0]:
            best = (sim, body, kind, pain)
    if best is None:
        return ""
    sim, body, kind, pain = best
    if sim >= 0.45:
        log_event("warn", "post", f"шаблон-пост соңғы посттарға ұқсас (jaccard {sim:.2f}), бірақ слотты сақтау үшін шығады")
    LAST_KIND["v"] = kind
    LAST_META.update(kind=kind, topic=pain, poll=None, tag=default_tag(role or ""),
                     trend_id=None, role=role or "", promo=None, quote_post_id="",
                     drafts=0, judge="template", question_id="", case_id="", sequel_of="", rubric="")
    s["kinds"] = (s.get("kinds", []) + [kind])[-10:]
    save_state(s)
    log_event("info", "post", f"шаблон-пост ({kind}): негізгі {failed_kind or '-'} + Claude fallback бос шықты")
    return body


class CarouselFailedError(RuntimeError):
    """Carousel spec failed all validation attempts. Carries the last
    check problems so the log (and the admin) shows WHY, not just that
    it failed 3 times."""
    def __init__(self, attempts=3, reason=""):
        super().__init__(f"carousel did not pass the checks {attempts} times" + (f": {reason}" if reason else ""))
        self.attempts = attempts
        self.reason = reason or ""


def _try_length_trim(body, kind, probs):
    """Length-only owner rejection: trim deterministically (hook + CTA
    kept) instead of re-asking Claude. Returns the trimmed body, or ""
    when the draft cannot be saved this way (other problems present, or
    the trim itself fails the gates)."""
    if not probs or not all(p.startswith("тым ұзын") for p in probs):
        return ""
    trimmed = qg.trim_to_budget(body, length_budget(kind))
    if not trimmed or len(trimmed) < 20:
        return ""
    if qg.hard_problems(trimmed, "post", MY_USERNAME,
                        getattr(accounts, "PROFILES", {}),
                        allowed_prices=_allowed_prices()):
        return ""
    if owner_rule_problems(trimmed, kind):
        return ""
    return trimmed


def _try_append_service_cta(body, kind, probs, cta_line, recent_posts=(), cta_allowed=True, quoted="", allow_ru=False):
    """Missing-CTA-only owner rejection on USEFUL_KINDS: append the account's CTA line deterministically
    instead of wasting 3-5 Claude retries and falling back to a generic template."""
    if (not probs or len(probs) != 1
            or not probs[0].startswith("соңында біздің нақты қызметімізді")
            or not cta_line or not body):
        return ""
    cta = strip_line_dots(str(cta_line).strip())
    if not cta:
        return ""
    parts = re.split(r"\n\s*---\s*\n", body)
    parts[-1] = (parts[-1].rstrip() + "\n" + cta).strip()
    cand = "\n---\n".join(parts)
    if any(len(p.strip()) > 500 for p in parts):
        return ""
    for p_idx, part_txt in enumerate(parts):
        if qg.hard_problems(part_txt.strip(), "post", MY_USERNAME,
                            getattr(accounts, "PROFILES", {}),
                            is_tail=(p_idx > 0), allowed_prices=_allowed_prices()):
            return ""
    if owner_rule_problems(cand, kind):
        return ""
    if qg.soft_problems(cand, recent_posts, MY_USERNAME, kind,
                        cta_allowed=cta_allowed, quoted=quoted, allow_ru=allow_ru):
        return ""
    return cand


def editorial_report(now, pains=None):
    pains = pains or [v.strip() for v in SEASON_PAINS[now.month].split(",") if v.strip()]
    return editorial_insights.report(db_rows, MY_USERNAME, pains, int(now.timestamp()))


def _market_samples():
    if not content_editor.enabled(ACCOUNT):
        return []
    rows = db_rows("SELECT username,text FROM market_posts WHERE ts>=? AND length(text)>=20 "
                   "ORDER BY COALESCE(replies,0)*3+COALESCE(reposts,0)*2+COALESCE(likes,0) DESC LIMIT 120",
                   (int(time.time()) - 14 * 86400,))
    return content_editor.market_samples(rows, MY_USERNAME)


def make_post_biz(role=None):
    """role: 'trend' (unused trend log or diversified organic format), 'quote' (quote-post), 'service' (creative service), 'promo' (active giveaway), None."""
    s = load_state()
    recent = "\n".join(f"- {p[:120]}" for p in s["posts"][-12:]) or "(әлі жоқ)"
    now = datetime.datetime.now(ALMATY)
    edited = content_editor.enabled(ACCOUNT)
    samples = _market_samples()
    k_idea, idea = (None, None) if role in ("meme", "review", "trend", "service", "quote", "rubric", "owner", "promo", "useful", "photo", "poll", "dialogue") else next_idea()
    trend_id, tag_hint, quote_target, promo_meta = None, "", None, None
    scout_angle = None  # B5: today's scout-brief angle, if the trend slot picked one
    brand = PROFILE.get("brand", "Studentswork")
    audience = PROFILE.get("audience", "студент")
    cta_line = PROFILE.get("cta_text", "WhatsApp арқылы жаз: studentswork.kz/order")
    # brief = must-keep material (hit, case, rubric, promo, real question). The hook step rewrites `angle`, never the brief.
    brief, sequel, case, rubric, real_q = "", None, None, None, None
    try:
        if role in ("trend", None):
            sequel = find_hit_for_sequel()
        elif role == "service":
            case = pick_case()
        elif role == "rubric":
            rubric = rubric_for(now.date())
    except Exception as e:
        log_event("warn", "post", f"хит/кейс/рубрика таңдау қатесі: {str(e)[:200]}")
    if role == "rubric" and not rubric:
        role = "trend"                                  # rubrics off / no rubric today: an ordinary organic post
    if role == "promo":
        p_info = campaigns.promo_brief(MY_USERNAME, now.date(), s["posts"])
        if p_info:
            kind = p_info["kind"]
            topic = p_info["topic"]
            brief = p_info["brief"]
            promo_meta = p_info["promo_meta"]
            angle = ""
        else:
            role = "service"                            # campaign ended: auto-stops and turns into a 2nd service slot
    if role != "promo" and role not in ("photo", "useful", "meme", "review") and not (sequel or case or rubric) and (role == "quote" or (role == "trend" and random.random() < 0.25)):
        quote_target = _pick_quote_target(s)
    if role == "promo" and promo_meta:
        pass
    elif role == "photo":
        kind = "фото-пост" if "фото-пост" in FORMATS else next(iter(FORMATS))
        p_info = campaigns.promo_brief(MY_USERNAME, now.date(), s["posts"])
        if p_info:
            promo_meta = p_info["promo_meta"]
            topic = p_info["topic"]
            brief = (
                p_info["brief"]
                + "\nБҰЛ КҮНІНЕ 1 РЕТ ШЫҒАТЫН ФОТО-ПОСТ: суретте ұтыс постері тұрады, сондықтан мәтінді ӨТЕ ҚЫСҚА, ПО ФАКТУ 2-3 жолмен (≤ 200 таңба) жаз."
            )
            angle = ""
        else:
            pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
            topic = random.choice(pains)
            brief = (
                f"КҮНІНЕ 1 РЕТ ШЫҒАТЫН ФОТО-ПОСТ ({topic}): суреттің үстіне қосылатын тірі, адамша 1-4 сөйлем (≤ 220 таңба). "
                f"Студент/мұғалім «мынау тура мен ғой» дейтін нақты ситуация, ирония не пайдалы ой — қысымсыз, жарнама міндетті емес."
            )
            if MY_USERNAME in es.PHOTO_REC_ACCOUNTS:
                brief += (
                    "\nФОТО-РЕК (pedagog/esse): сурет тақырыпқа сай нақты фото болсын (assets/photos қорынан). "
                    "Егер қызмет атауы табиғи келсе ғана соңына жұмсақ CTA қос, бағаны теңгемен жазба."
                )
            angle = ""
    elif role == "useful":
        u_cands = [k for k in ("пайдалы тізім", "инсайт-разбор", "кеңес қадамдар", "полезный-ии", "контр-тезис", "бұрын-кейін") if k in FORMATS] or [next(iter(FORMATS))]
        pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
        if editorial_insights.enabled(MY_USERNAME):
            placeholders = ",".join("?" for _ in u_cands)
            recent_topics = [r[0] for r in db_rows(
                f"SELECT topic FROM posts WHERE kind IN ({placeholders}) ORDER BY ts DESC LIMIT 3", tuple(u_cands))]
            kind, topic = editorial_insights.choose(editorial_report(now, pains), u_cands, pains, s.get("kinds", []), recent_topics)
        else:
            kind, topic = random.choice(u_cands), random.choice(pains)
        brief = (
            f"ПАЙДАЛЫ ПОСТ (КҮНІНЕ 3 ПАЙДА БӨЛІГІ — ЖАРНАМА МЕН СІЛТЕМЕ ЖОҚ):\n"
            f"- Тақырып: {topic} ({audience} үшін).\n"
            f"- Алдымен төменде берілген ТЕКСЕРІЛГЕН ДЕРЕККӨЗДІ оқып, дәл соның негізінде 1 нақты пайдалы әдіс, қате → шешім не 2026 құралын ашып бер.\n"
            f"- Бұл постта САТУ, БАҒА, СІЛТЕМЕ ЖОҚ — оқырман «пайдалы екен» деп сақтап, досына жіберетін таза сараптама."
        )
        angle = ""
    elif role == "dialogue":
        kind = Q_FORMAT if Q_FORMAT in FORMATS else ("қысқа вброс" if "қысқа вброс" in FORMATS else next(iter(FORMATS)))
        pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
        topic = random.choice(pains)
        brief = (
            f"АУДИТОРИЯМЕН КОММУНИКАЦИЯ ЖӘНЕ ТІРІ СҰРАҚ ({topic}):\n"
            f"- Оқырманды өз оқиғасын жазуға тартатын өткір, қайталанбаған 1-3 сөйлемдік сұрақ қой (бұрынғы посттағы сұрақты ҚАЙТАЛАМА!).\n"
            f"- Сату мен сілтеме МҮЛДЕМ ЖОҚ."
        )
        angle = ""
    elif sequel:
        kind = SEQUEL_KIND
        topic = "жалғасы: " + re.sub(r"\s+", " ", sequel["text"])[:70]
        coms = top_comments(sequel["id"])
        brief = (f"ХИТ ПОСТЫҢ (1-2 күн бұрын шықты, орташадан {sequel['ratio']} есе жақсы өтті, бұл пост соны цитаталайды):\n«{sequel['text'][:450]}»\n"
                 + ("ОСЫ ПОСТТАҒЫ ЕҢ ҚЫЗЫҚ КОММЕНТТЕР (авторын атама):\n" + "\n".join(f"- «{c[:200]}»" for c in coms)
                    if coms else "Коммент аз, сондықтан 2-бөлім жаз: жаңа нақты пайда не келесі қадам."))
        angle = ""
        kv_set(f"sequel_try_{sequel['id']}", int(kv_get(f"sequel_try_{sequel['id']}", 0) or 0) + 1)
    elif rubric:
        kind = rubric["format"]
        pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
        pain = random.choice(pains)
        topic = f"{rubric['name']}: {pain}"
        brief = (f"АПТАЛЫҚ РУБРИКА «{rubric['name']}» (әр аптаның осы күні шығады, оқырман аккаунтты осы рубрикадан таниды): {rubric['brief']}.\n"
                 f"Постың бірінші жолы «{rubric.get('emoji', '')} {rubric['name']}:» деп басталсын (сосын хук), рубрика атын өзгертпе.")
        angle = f"Бір нақты маусымдық тақырып: {pain} ({audience} үшін). Тек ОСЫ жалғыз ойды тереңдет."
    elif case:
        kind = CASE_KIND
        topic = "кейс: " + re.sub(r"\s+", " ", case["text"])[:60]
        brief = (f"НАҚТЫ КЕЙС (иесі Telegram арқылы жіберді, бұл шын клиенттің отзывы не нәтижесі):\n«{case['text'][:900]}»\n"
                 "Тек осы кейстегі деректі қолдан. Клиенттің атын, никін, телефонын, оқу орнының атын ЖАЗБА. "
                 f"Соңғы жол: «{cta_line}».")
        angle = ""
    elif quote_target:
        kind = "тренд-пост" if "тренд-пост" in FORMATS else next(iter(FORMATS))
        topic = f"цитата @{quote_target['username']}"
        angle = (f"ЦИТАТА-ПОСТ (Quote-post): @{quote_target['username']} жазбасына өз кәсіби пікіріңді не табиғи толықтыруыңды жаз. "
                 f"Түпнұсқа мәтіні: «{quote_target['text'][:240]}». Бөтен постты сөзбе-сөз қайталама, қысқа 1-3 сөйлем тірі реакция/ой қос, сату мен сілтеме жоқ.")
    elif role in ("meme", "review"):
        kind = ("мұғалім өмірі" if IS_TEACHER else "студенттік әзіл") if role == "meme" else "қызмет туралы"
        topic = random.choice([x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [audience])
        angle = ""
        brief = content_editor.direction(ACCOUNT, role, samples)
        if role == "review":
            brief += f"Соңғы жол: {cta_line}"
    elif role == "owner":                               # owner typed /post <request> in Telegram: the agent writes it itself
        ask = (OWNER_ASK["v"] or "").strip()[:600]
        meme_kind = next((k for k in ("студенттік әзіл", "мұғалім өмірі") if k in FORMATS), "")
        if meme_kind and re.search(r"(мем|meme|әзіл|прикол|күлкі|жиза|pov)", ask, re.I):
            kind = meme_kind
        else:
            pool = [k for k in FORMATS if k not in PRICE_KINDS and k != "сауалнама"] or list(FORMATS)
            kind = random.choice(pool)
        topic = ask[:90] or kind
        angle = ""
        brief = (f"ИЕСІНІҢ ӨЗ ТАПСЫРМАСЫ (Telegram-нан, осы постты дәл осы үшін жазасың): «{ask or 'өзің таңда'}»\n"
                 f"Мақсат: оқырман өзін танысын, сақтасын не досына жіберсін, ал керек адам бізге жазсын ({brand}). "
                 f"Сатуды айқайлама: CTA болса бір ғана жұмсақ соңғы жол «{cta_line}». "
                 "Тапсырмадағы сөздерді постқа көшірме, оның мағынасын орында. Ойдан сан, баға, кейс шығарма.")
    elif role in ("trend", "quote"):
        scout_angle = _pick_scout_angle() if role == "trend" else None
        if scout_angle:
            # Scout brief is the FIRST source for trend posts; the internal
            # trend journal below is the fallback. trend_id stays None, so
            # cmd_post skips the used_post UPDATE for scout angles.
            kind = "тренд-пост" if "тренд-пост" in FORMATS else next(iter(FORMATS))
            topic = scout_angle[:90]
            angle = (f"СКАУТ-БРИФ {_SCOUT_BRIEF_DATE['v']} (тек бұрыш/механика, бөтен мәтінді көшірме; "
                     f"бағаны тек өз прайсымыздан): {scout_angle}")
        rows = trend_log(7, unused_only=True) if not scout_angle else []
        if scout_angle:
            pass  # brief angle already set above; the journal/remix fallback below must not overwrite it
        elif rows:
            tr = _trend_pick(rows); trend_id = tr[0]; tag_hint = tr[8]
            cand_fmt = str(tr[5] or "").strip()
            kind = cand_fmt if (cand_fmt in FORMATS and cand_fmt not in SALES) else ("тренд-пост" if "тренд-пост" in FORMATS else next(iter(FORMATS)))
            topic = tr[6] or tr[2]
            angle = f"Тренд: {tr[2]}. Мысал: {(tr[3] or '')[:200]}. Неге өтті: {(tr[4] or '')[:200]}".replace("\n", " ")
        else:
            # No fresh external trend: 15% chance to remix a 14-45d old winner; otherwise rotate evolved weights
            remix = evolve.pick_evergreen_remix(db_rows, kv_get, kv_set, for_carousel=False) if random.random() < 0.15 else None
            if remix:
                kind = "студенттік әзіл" if "студенттік әзіл" in FORMATS else ("мұғалім өмірі" if "мұғалім өмірі" in FORMATS else next(iter(FORMATS)))
                topic = remix.get("topic") or "үздік тақырып ремиксі"
                brief = (f"EVERGREEN REMIX (осы бұрынғы хит постты көшірме, жаңа хук пен жаңа бұрышпен қысқаша жаңартып бер): "
                         f"«{remix['text'][:240]}»")
                angle = ""
            else:
                last_kinds = s.setdefault("kinds", [])[-3:]
                w = evolve.apply_evolved_weights(
                    PROFILE.get("fallback_kinds_weights") or {"пайдалы тізім": 20, "SOS-тізім": 14, "студент сұрағы": 16, "қысқа вброс": 12, "мини-оқиға": 8, "сауалнама": 14, "кеңес қадамдар": 8, "студенттік әзіл": 4},
                    kv_get,
                )
                if "тренд-пост" in FORMATS:
                    w.setdefault("тренд-пост", 10)
                w = {k: v for k, v in w.items() if k in FORMATS and k not in SALES}
                pool = [k for k in w if k not in last_kinds[-2:]] or list(w.keys())
                kind = random.choices(pool, weights=[w[k] for k in pool])[0]
                pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
                topic = random.choice(pains)
                _comp_pick = None
                try:
                    _cb_raw = kv_get("competitor_style_brief", "")
                    _cb_obj = json.loads(_cb_raw) if (_cb_raw and isinstance(_cb_raw, str)) else (_cb_raw if isinstance(_cb_raw, dict) else {})
                    _top_ps = [
                        tp for tp in ((_cb_obj.get("style") or {}).get("top_posts") or [])
                        if tp.get("text") and not _sim_too_close(tp["text"], s["posts"][-10:], threshold=0.35)
                    ]
                    if _top_ps:
                        _comp_pick = random.choice(_top_ps)
                except Exception:
                    _comp_pick = None
                if _comp_pick and (kind == "тренд-пост" or random.random() < 0.45):
                    kind = "тренд-пост" if "тренд-пост" in FORMATS else kind
                    topic = f"бәсекелес форматы · {topic}"[:90]
                    angle = (
                        f"БӘСЕКЕЛЕС ХИТ МЕХАНИКАСЫ (@{_comp_pick.get('user')} — МӘТІНДІ КӨШІРМЕ, "
                        f"тек хук ырғағы мен құрылымын алып, біздің тақырыпта ({topic}) мүлде жаңа пост жаз): «{_comp_pick.get('text', '')[:200]}»"
                    )
                else:
                    angle = f"Бір нақты маусымдық тақырып: {topic} ({audience} үшін). Тек ОСЫ жалғыз ойды тереңдет, басқа тақырыпқа секірме."
    elif role == "poll":
        # M4: Wednesday poll slot (editorial_schedule.assign_roles): one poll a
        # week as an experiment. Kind is forced to сауалнама; the daily poll
        # cap below (poll_allowed) demotes it to a plain question post if the
        # cap is already used, and cmd_post drops the attachment as a last resort.
        kind = POLL_KIND if POLL_KIND in FORMATS else next(iter(FORMATS))
        pains = [x.strip() for x in SEASON_PAINS[now.month].split(",") if x.strip()] or [SEASON_PAINS[now.month]]
        topic = random.choice(pains)
        brief = ("СӘРСЕНБІ САУАЛНАМАСЫ (аптасына 1 эксперимент): аудиторияның осы тақырыптағы нақты таңдауын сұра — "
                 "1 қысқа сұрақ + POLL: жолында 2-4 қысқа нұсқа (әрқайсысы ≤25 таңба). Сату, баға, сілтеме жоқ.")
        angle = ""
    elif role == "service":
        kind, why = choose_service_kind(now)
        addon = campaigns.service_promo_addon(MY_USERNAME, now.date())
        if addon:
            brief = (brief + "\n" + addon).strip()
        if IS_TEACHER:
            srv_angles = (
                "Ашық сабақтың сценарийі, слайды мен таратпа материалы бір жүйеде болмаса комиссия бірден байқайтынын нақты мысалмен ашып, 100% авторлық көмекті ұсын (WhatsApp профильде)",
                "БЖБ/ТЖБ мен ҚМЖ-дағы Блум таксономиясы, ЕББҚ саралау және дескриптор сәйкестігін түсіндіріп, дайындату мүмкіндігін жеңіл еске сал",
                "Аттестация портфолиосы мен авторлық бағдарлама сараптамасында жиі кететін бір техникалық олқылықтан бастап, мамандар көмегін ұсын",
                "Оқушының ғылыми жобасын (Зерде, Дарын) қорғауға дайындаудағы басты қадамды айтып, уақыт үнемдейтін қызметімізді ата",
                "Педкеңес баяндамасы мен республикалық мақала рәсімдеудегі редактор талабын көрсетіп, 100% авторлық жазу қызметін табиғи байла",
                "Тоқсан соңындағы қағазбастылық кезінде демалысты отчётқа жібермей, ҚМЖ не ашық сабақты сенімді маманға тапсыру ойын өміршең жеткіз",
            )
        else:
            srv_angles = (
                f"Студенттің шұғыл дедлайн кезіндегі нақты жағдайынан бастап, {cta_line} сайтында 1 минутта алғашқы құрылым алу мүмкіндігін көрсет",
                f"Эссе мен презентацияда уақыт үнемдеу жолын қысқа инсайтпен ашып, {cta_line} сілтемесін табиғи бер",
                f"Диплом не курстық жұмыс тақырыбын қорғау алдында антиплагиат пен ЖИ-үлесіне тексеру маңызын айтып, {cta_line} қызметін ұсын",
                f"Ғылыми мақаладағы кіріспе, әдебиет шолуы мен визуал кестелердің сапасын арттыру арқылы {cta_line} мүмкіндігін табиғи еске сал",
                f"Сессия кезінде оқу мен жұмысты қатар алып жүрген студенттің көзімен жеткізіп, соңында {cta_line} сілтемесін жұмсақ қос",
                f"Презентациядағы «1 слайд = 1 ой» қағидасы мен визуал тазалықты қысқа мысалмен көрсетіп, {cta_line} қызметімізді ата",
            )
        picked_srv = random.choice(srv_angles)
        _srv_idx = int(s.get("srv_idx", 0) or 0) % 3
        s["srv_idx"] = _srv_idx + 1
        _srv_modes = (
            "ҚЫЗМЕТ ФОРМАСЫ #1 (Ауырсыну → нақты шешім → қызмет + CTA)",
            "ҚЫЗМЕТ ФОРМАСЫ #2 (Жиі қате/бұрын → қолмен дұрыс нұсқа/кейс → қызмет + CTA)",
            "ҚЫЗМЕТ ФОРМАСЫ #3 (Күмәнді/қарсылықты жабу не шұғыл дедлайн құтқару → қызмет + CTA)",
        )
        brief = (
            brief
            + f"\n{_srv_modes[_srv_idx]} (шаблонсыз, соңғы посттарда қайталанбаған жаңа бұрыш, ≤ {length_budget(kind)} таңба): "
            f"{picked_srv}. Алдыңғы посттардағы әзілді ҚАЙТАЛАМА! Соңында міндетті түрде нақты шақыру қос: «{cta_line}»."
        ).strip()
        if kind in PRICE_KINDS:
            topic = kind; angle = f"Маусым: {SEASON_PAINS[now.month]}. Баға/шарт тек БИЗНЕС-ДЕРЕКТЕР мен прайстан, өзгертпе. Соңғы жол: «{cta_line}»."
            log_event("info", "post", f"қызмет слоты: {kind} ({why})")
        else:
            recent_blob = " ".join(s.get("posts", [])[-3:]).lower()
            fresh_angles = [a for a in SERVICE_ANGLES if a.split(":")[0].lower() not in recent_blob] or list(SERVICE_ANGLES)
            topic = random.choice(fresh_angles); angle = f"Маусым: {SEASON_PAINS[now.month]}. Жұмсақ CTA: «{cta_line}»."
    elif idea and idea.get("format") in FORMATS:
        kind = idea["format"]; topic = idea.get("topic", ""); angle = idea.get("angle", "")
    else:                                               # no plan yet: weighted random format
        last_kinds = s.setdefault("kinds", [])[-4:]
        w = evolve.apply_evolved_weights(
            PROFILE.get("fallback_kinds_weights") or {"пайдалы тізім": 20, "SOS-тізім": 14, "студент сұрағы": 16, "қысқа вброс": 12, "мини-оқиға": 8, "сауалнама": 14,
             "кеңес қадамдар": 8, "студенттік әзіл": 4, "прайс": 5, "стипендия": 5},
            kv_get,
        )
        w = {k: v for k, v in w.items() if k in FORMATS}
        pool = [k for k in w if not (k in SALES and k in last_kinds) and k != (last_kinds[-1:] or [""])[0]] or list(w.keys())
        kind = random.choices(pool, weights=[w[k] for k in pool])[0]; topic = ""; angle = ""
    LAST_KIND["v"] = kind
    if kind == POLL_KIND and not poll_allowed():
        # Daily poll cap: demote to a plain question post instead of
        # publishing a 2nd poll. Covers every branch above (plan idea,
        # trend fallback, weighted random) — kind is final here.
        log_event("info", "poll", f"сауалнама лимит ({POLL_MAX_PER_DAY}/күн) бітті — сұрақ-пост болып шығады")
        kind = Q_FORMAT
        LAST_KIND["v"] = kind
    if not (sequel or case or quote_target) and kind not in PRICE_KINDS and (
            kind == Q_FORMAT or (kind in ("кеңес қадамдар", "пайдалы тізім") and random.random() < 0.3)):
        try:
            real_q = pick_real_question(s["posts"][-15:])
        except Exception as e:
            log_event("warn", "questions", f"нақты сұрақ алынбады: {str(e)[:200]}")
        if real_q:
            topic = real_q["text"][:90]
            brief = (brief + "\n" if brief else "") + (
                f"НАҚТЫ АУДИТОРИЯ СҰРАҒЫ (біздің {'комменттен' if real_q['source'] == 'comment' else 'аудитория постынан'} алынды): «{real_q['text']}»\n"
                "Постты осы сұрақтан баста, сұрақтың өз сөздерін, тілін, сленгін сақта (оқырман өзін танысын). Кім сұрағанын, ник не атын ЖАЗБА. "
                "Сосын нақты жауап не өз тәжірибең.")
    if kind in ("полезный-ии", "пайдалы тізім") or role == "useful":
        _fresh_tools = muse.pick_fresh_tools(MY_USERNAME, s["posts"][-20:], n=4)
        _tools_block = "\n".join(f"- {nm}: {desc}" for nm, desc in _fresh_tools)
        brief = (brief + "\n\n" if brief else "") + (
            "ЖАҢА 2026 ҚҰРАЛДАР (соңғы 20 постта МҮЛДЕМ болмаған — егер ЖИ/сервис жайлы жазсаң, ТЕК осы тізімнен 3-4 данасын нақты пайдасымен қолдан; "
            "Perplexity, NotebookLM, Napkin AI қайталама!):\n" + _tools_block
        )
    is_light = kind in LIGHT_FORMATS or bool(quote_target) or kind == SEQUEL_KIND
    hooks, hook_why = [], ""
    if role not in ("review", "meme") and kind not in PRICE_KINDS and not quote_target and kind != "қысқа вброс" and not real_q:
        ctx_short = "" if is_light else recs_and_db_block(f"{kind} {topic}", 3, 3)
        hooks, hook_why = _hook_options(topic or kind, (angle + " " + brief[:300]).strip(), s["posts"][-10:], ctx_short, n=POST_DRAFTS)
    n_drafts = 1 if kind in PRICE_KINDS else POST_DRAFTS
    angles = [_hook_line(h, hook_why if i == 0 else "") for i, h in enumerate(hooks)] or [angle]
    while len(angles) < n_drafts:
        angles.append((angle + "\n" if angle else "") + f"(Нұсқа {len(angles) + 1}: алдыңғы нұсқалардан мүлде басқа бірінші жолмен және басқа тәсілмен баста.)")
    angles = angles[:n_drafts]
    angle = angles[0]
    tags = ([tag_hint] if tag_hint else []) + [t for t in hot_tags(10) if t != tag_hint]
    comp_brief_raw = kv_get("competitor_style_brief", "")
    comp_ctx = ""
    if comp_brief_raw and not edited:
        try:
            cb = json.loads(comp_brief_raw) if isinstance(comp_brief_raw, str) else comp_brief_raw
            hooks_s = "; ".join(f"@{h.get('user')}: «{h.get('hook')}»" for h in ((cb.get("style") or {}).get("top_hooks") or [])[:3] if h.get("hook"))
            rules_s = " | ".join(((cb.get("style") or {}).get("rules") or [])[:3])
            if hooks_s or rules_s:
                comp_ctx = f"\n\nБӘСЕКЕЛЕСТЕР ТАЛДАУЫ (МӘТІНДІ КӨШІРМЕ, тек хук ырғағы мен форматын үйрен):\n{rules_s}\nҮздік хук үлгілері: {hooks_s}"
        except Exception:
            pass
    grounded_entry = None
    if is_biz() and role not in ("promo", "owner", "meme", "review") and not (case or sequel or quote_target):
        try:
            grounded_entry = knowledge_hub.pick_grounded_source(
                MY_USERNAME,
                role or "useful",
                db_rows,
                kv_get,
                kv_set,
                exclude_recent_n=25,
            )
        except Exception as e:
            log_event("warn", "kb", f"grounded source таңдалмады: {str(e)[:150]}")
    grounded_card = knowledge_hub.format_grounded_card(grounded_entry, role=role or "")
    ctx_blocks = (
        grounded_card
        + (
            knowledge_block(f"{kind} {topic}", 2, kinds=("faq", "fact", "example_post", "case"))
            + comp_ctx
            if is_light else (
                fewshot_block(kind)
                + knowledge_block(f"{kind} {topic} {angle}", 3, kinds=("faq", "price", "fact", "example_post", "insight", "case"))
                + comp_ctx
            )
        )
    ) + post_feedback_block() + muse.muse_block(kv_get)
    split_rule = (
        ""
        if is_light else
        "Егер 6-10 пунктті тізім 450 таңбаға сыймаса ғана бөлек 2 бөлім қылып жаз: 1-пост (соңына 1/2 қос), келесі жолға ТЕК `---`, одан кейін 2-пост (2/2 жалғасы, әр бөлім ≤ 450 таңба). Әдеттегі постта `---` жазба. "
    )
    allow_ru = (role == "service") or (kind in SALES and kind not in ("стипендия", "ұтыс-пост"))
    if quote_target:
        lang_rule = "Тілі: түпнұсқа пост тіліне жақын тірі тілде (орысша болса орысша, қазақша болса тірі қазақша не орынды орыс сөзі аралас) жаз."
    elif kind in PRICE_KINDS or kind == "ұтыс-пост":
        lang_rule = "Тілі: табиғи тірі қазақша (прайс/шарт нақты болсын)."
    elif allow_ru and random.random() < 0.20:
        lang_rule = ("ТІЛ РЕЖИМІ (ҚАЗАҚСТАНДЫҚ ОРЫСША): Постты толығымен табиғи, тірі Қазақстандық орыс тілінде жаз "
                     "(без канцелярита и ИИ-штампов, в КЗ-контексте — КСП/ҚМЖ, ЕНТ, ВУЗ, рубежка, антиплагиат).")
    elif random.random() < 0.72:
        lang_rule = ("ТІЛ РЕЖИМІ (ТІРІ ҚАЗАҚША + ОРЫСША АРАЛАС): Қазақстан жастары/мұғалімдері өмірде қалай сөйлессе, солай жаз — "
                     "негізі қазақша, бірақ орынды жерде табиғи орыс сөздерін (реально, вообще, жиза, дедлайн, отчёт, КСП, проверка, "
                     "шаблон, слайд, срочно, норм, нормба, уже) еркін араластыр. Кітаби калька болмасын.")
    else:
        lang_rule = ("ТІЛ РЕЖИМІ (ТІРІ ҚАЗАҚША): Қарапайым ауызекі, тірі қазақша жаз. «Кешеуілдеп жүр», «сыйып кетеді деп кім ойлаған», "
                     "«уақыт тапшылығы», «әріптестер де өзін таныр» сияқты кітаби аударма сөздерді МҮЛДЕМ жазба.")
    budget_hint = (
        f"ҰЗЫНДЫҚ ШЕГІ: ≤ {length_budget(kind)} таңба (дәл осы шектен аспа, 1-3 қысқа сөйлем).\n"
        if kind and kind not in LONG_OK_KINDS and f"≤ {length_budget(kind)} таңба" not in (brief or "")
        else ""
    )
    cta_hint = (
        f"МІНДЕТТІ СОҢҒЫ ЖОЛ: посттың соңында 1 табиғи сөйлеммен қызметімізді еске сал ({cta_line}).\n"
        if (
            role in ("service", "promo")
            or kind in ("қызмет туралы", "қызмет-креатив", "портфолио-карусель")
        )
        else ""
    )
    _arch_pool = (
        [
            "қысқа практикалық чеклист (3 нақты тексеріс)",
            "қате → дұрыс нұсқа салыстыруы",
            "мұғалімдер бөлмесіндегі тірі байқау (POV)",
            "сабақтың 1 нақты деталін талдау (басталуы, саралау не рефлексия)",
            "әріптестерді пікірталасқа тартатын өткір сұрақ",
            "құпия емес, бірақ көбі ескермейтін әдістемелік фишка",
            "аттестация не жоба сараптамасынан нақты инсайт",
            "жаңа 2026 педагог ЖИ-құралына қысқа практикалық шолу",
        ]
        if IS_TEACHER else
        [
            "контр-тезис (танымал мифті 1 фактпен бұзу)",
            "қате → дұрыс нұсқа салыстыруы",
            "қысқа дедлайн-лайфхак (нақты 3-4 қадам)",
            "универ мен студент өміріндегі өткір POV-бақылау",
            "пікір жинайтын тосын сұрақ",
            "қорғау не жазу кезіндегі нақты 1 техникалық инсайт",
            "жаңа 2026 оқу/зерттеу құралына қысқа шолу",
            "ғылыми жұмыстағы жиі кететін бір қатені ашу",
        ]
    )
    _used_arch = s.get("archetypes") or []
    _avail_arch = [a for a in _arch_pool if a not in _used_arch[-5:]] or _arch_pool
    _chosen_arch = random.choice(_avail_arch)
    if role == "meme":
        _chosen_arch = "Күту мен шындықтың күлкілі айырмасы"
        lang_rule = "Екі жол да табиғи қазақ тілінде."
    elif role == "review":
        _chosen_arch = "Клиентке бір нақты кеңес, пікірді ойдан қоспа"
    s["archetypes"] = (_used_arch + [_chosen_arch])[-8:]
    save_state(s)
    user_head = (
        f"Бүгін: {now:%Y-%m-%d}, {WEEKDAY_MOOD[now.weekday()]}, Алматы уақыты {now:%H:%M}.\n"
        f"Пост форматы: {kind}.\nКреатив ракурс (соңғы 5 постта қайталанбаған): {_chosen_arch}\nФормат талабы: {format_brief(kind)}\n{lang_rule}\n"
        + budget_hint
        + cta_hint
        + (f"НЕГІЗГІ МАТЕРИАЛ (міндетті, осыдан ауытқыма):\n{brief}\n" if brief else "")
        + (f"Тақырып: {topic}\n" if topic else "")
    )
    user_tail = (
        f"Соңғы посттарың (тақырыбын да, бірінші жолын да, әзілін де қайталама):\n{recent}\n"
        + ctx_blocks
        + "\n\nСВЯЗКА ЖӘНЕ БІРТҰТАС ОЙ (СУТЬ ПЕН МАҒЫНА):\n"
        "- ҚҰДЫРМАЙ, ПО ФАКТУ ҚЫСҚА ЖАЗ (ЕҢ МАҢЫЗДЫ): ұзақ әңгіме, кіріспе, философия мен су ЖОҚ! 2-4 қысқа жол, 3-5 секундта оқылсын.\n"
        "- ДЫМ СУ ЖАЗБА: 3-4 қызметті/жұмысты жалпы тізіп («ҚМЖ да бар, ашық сабақ та бар, жоба да бар... сізде қайсысы?»), еш мәнсіз аяқтауға ҚАТАҢ ТЫЙЫМ.\n"
        "- БІР ПОСТ = БІР НАҚТЫ СУТЬ: оқыған адам не 1 нақты пайда/себеп/қатені білсін, не өткір 1 тезиске келіссін/даулассын, не дәл 1 өмірлік ситуацияны танысын.\n"
        "- БАЙЛАНЫС: бастауы → негізгі ойы/фактісі → табиғи түйіні. ЕКІ ФОРМАТТЫ БІРІКТІРМЕ, ортасынан бөлек чеклист тықпа, «Бұл ... арналған пост / кім келіседі, сақтап ал» жапсырма.\n"
        "- Соңын ой біткен жерден табиғи аяқта (немесе дәл осы ойға қатысты 1 нақты сұрақ қой). "
        + split_rule
        + "Шаблонды кіріспе, хэштег үйіндісі жоқ. Әр бөлім соңына нүкте (.) ҚОЙМА (? ! не сөз күйінде бітір). Нақты сан/баға/мәлімет ойдан шығарма."
        "\n\nТЕГ: рекомендация үшін постқа ДӘЛ БІР Threads тақырып тегі керек. Мәтінге хэштег жазба; ең соңғы жолға бөлек жаз: TAG: <тег> "
        f"(1-3 сөз, кіші әріппен). Осы тізімнен не постқа одан да сай тақырып тегі: {', '.join(tags)}."
    )
    if edited and role not in ("meme", "review"):
        user_tail += content_editor.direction(ACCOUNT, role, samples)
    user_for = lambda a: user_head + (f"Бұрыш/хук: {a}\n" if a else "") + user_tail
    owner_fb = ""
    fail_reasons = []   # why each try produced nothing: surfaced in EmptyPostError, never silent
    for _try in range(3):
        if _try > 0 and claude_budget_status()["mode"] == "capped":
            break
        batch = angles if _try == 0 else angles[:1]      # first round: N drafts with different hooks; retries: one fresh draft
        raws = [t for t in _gen_drafts([user_for(a) + owner_fb for a in batch]) if t and len(t) > 20]
        if not raws:
            fail_reasons.append(f"try {_try + 1}: no drafts (model returned empty/short)")
            owner_fb = ("\n\nАЛДЫҢҒЫ НҰСҚАЛАР БОШ ШЫҚТЫ: қысқа, нақты 2-4 жол жаз, кіріспе мен сусыз — "
                        "ұзын тізім емес, бір ой.")
            continue
        order, judge_why = judge_drafts([split_poll(split_tag(t)[0])[0] for t in raws], kind, topic) if len(raws) > 1 else (list(range(len(raws))), "")
        for pick_no, idx in enumerate(order):
            t = raws[idx]
            body, tag = split_tag(t)
            body, poll = split_poll(body)
            if kind == "сауалнама" and not poll:
                # Claude forgot the POLL: line — ship as a plain question post
                # (do not count a broken poll against the daily cap).
                log_event("warn", "poll", "сауалнама без POLL: жолы — сұрақ-пост болып шығады")
                kind = Q_FORMAT
            raw_parts = [p.strip() for p in re.split(r"\n\s*---\s*\n", body) if p.strip()]
            if not poll and len(raw_parts) >= 2:
                p1 = guard(reviewed(raw_parts[0], f"{brand} аккаунтының 1/2 Threads посты ({kind})"), "post")
                p2 = guard(reviewed(raw_parts[1], f"{brand} аккаунтының 2/2 жалғасы ({kind}). Алдыңғы 1/2 бөлім: «{p1[:200]}»"), "post") if p1 else ""
                p1_fit = qg.fit_limit(p1, 485) if p1 else ""
                p2_fit = qg.fit_limit(p2, 485) if p2 else ""
                p1_bad = qg.hard_problems(p1_fit, "post", MY_USERNAME, getattr(accounts, "PROFILES", {}), allowed_prices=_allowed_prices()) if p1_fit else ["бос"]
                p2_bad = qg.hard_problems(p2_fit, "post", MY_USERNAME, getattr(accounts, "PROFILES", {}), is_tail=True, allowed_prices=_allowed_prices()) if p2_fit else ["бос"]
                if not p1_bad and not p2_bad:
                    body = f"{p1_fit}\n---\n{p2_fit}"
                elif not p1_bad:
                    body = p1_fit
                else:
                    body = ""
            else:
                body = guard(reviewed(body, f"{brand} аккаунтының Threads посты ({kind})"), "post")
                body = qg.fit_limit(body, 500) if body else ""
            if not body or len(body) < 20:
                fail_reasons.append(f"try {_try + 1}: guard/fit_limit emptied the draft (banned/leak or un-fittable length)")
                owner_fb = ("\n\nАЛДЫҢҒЫ НҰСҚА ҚЫСҚАРТУҒА КЕЛМЕДІ: 500 таңбадан қысқа жаз, соңғы жолдағы "
                            "қызмет/CTA жолын сақта, тыйым сөздерді қолданба.")
                continue                                  # banned phrase / leak / un-fittable length: write a new one
            body, tag2 = split_tag(body)                  # check clean text after removing any inline #tag
            hard_probs = []
            for p_idx, part_txt in enumerate(re.split(r"\n\s*---\s*\n", body)):
                hard_probs.extend(qg.hard_problems(part_txt.strip(), "post", MY_USERNAME, getattr(accounts, "PROFILES", {}), is_tail=(p_idx > 0), allowed_prices=_allowed_prices()))
            o_probs = hard_probs + owner_rule_problems(body, kind, role=role or "") + muse.gate(body, MY_USERNAME, muse.ban_list(kv_get), recent_posts=s["posts"][-15:]) + qg.soft_problems(
                body,
                s["posts"][-12:],
                MY_USERNAME,
                kind,
                cta_allowed=(role in ("service", "promo", "owner", "photo") or kind in USEFUL_KINDS or kind in SALES or kind == "фото-пост"),
                quoted=((quote_target["text"] if quote_target else "") + " " + ((real_q or {}).get("text") or "")).strip(),
                allow_ru=allow_ru,
            )
            if o_probs:
                trimmed = _try_length_trim(body, kind, o_probs)
                if trimmed:
                    log_event("info", "post", f"ұзындық лимитінен қысқартылды ({len(body)}→{len(trimmed)} таңба, {kind})")
                    body = trimmed
                    o_probs = []
            if o_probs:
                with_cta = _try_append_service_cta(
                    body, kind, o_probs, cta_line,
                    recent_posts=s["posts"][-12:],
                    cta_allowed=(role in ("service", "promo", "owner", "photo") or kind in USEFUL_KINDS or kind in SALES or kind == "фото-пост"),
                    quoted=((quote_target["text"] if quote_target else "") + " " + ((real_q or {}).get("text") or "")).strip(),
                    allow_ru=allow_ru,
                )
                if with_cta:
                    log_event("info", "post", f"қызмет CTA жолы автоматты қосылды ({kind})")
                    body = with_cta
                    o_probs = []
            if edited:
                o_probs.extend(content_editor.problems(body, samples, role))
            if not o_probs and (edited or os.environ.get("CRITIC_GATE", "1") == "1") and role != "owner" and kind not in PRICE_KINDS:
                _crit = critic_agent.evaluate_draft(
                    body,
                    account=MY_USERNAME,
                    role=role or "",
                    kind=kind,
                    source_fact=(grounded_entry or {}).get("text", "") or topic,
                    recent_posts=s["posts"][-8:],
                    claude_fn=lambda sy, us, mt: claude(sy, us, mt, fast=True, priority="high"),
                    min_score=int(os.environ.get("CRITIC_MIN_SCORE", "8") or 8),
                )
                if _crit.get("skipped") and (edited or editorial_insights.enabled(MY_USERNAME)):
                    if scout_angle:
                        _release_scout_angle()
                    raise EmptyPostError(role=role or "", kind=kind, topic=topic or "", reason="critic unavailable")
                if not _crit.get("ok"):
                    o_probs.extend(_crit.get("issues") or ["сыншы бағасы жеткіліксіз"])
            if o_probs:
                print(json.dumps({"owner_reject": _try + 1, "account": MY_USERNAME, "kind": kind, "probs": o_probs[:4]}, ensure_ascii=False), flush=True)
                log_event("info", "post", f"{_try + 1}-нұсқа иесінің талабынан өтпеді: {'; '.join(o_probs)[:300]}")
                fail_reasons.append(f"try {_try + 1}: gate: {'; '.join(o_probs[:2])[:200]}")
                owner_fb = ("\n\nАЛДЫҢҒЫ НҰСҚА ТЕКСЕРІСТЕН ӨТПЕДІ, жаңасын жаз:\n- " + "\n- ".join(o_probs[:5])
                            + "\nАЛДЫҢҒЫ МӘТІН:\n" + body[:900])
                continue
            first_part = body.split("\n---\n", 1)[0]
            if (_try < 2 or edited or editorial_insights.enabled(MY_USERNAME)) and _sim_too_close(first_part, s["posts"][-10:], threshold=0.45):
                fail_reasons.append(f"try {_try + 1}: too similar to recent posts")
                owner_fb = ("\n\nАЛДЫҢҒЫ НҰСҚА СОҢҒЫ ПОСТТАРҒА ТЫМ ҰҚСАС: басқа тақырып пен басқа бұрыш таңда, "
                            "алдыңғы посттардың сөзі мен құрылымын қайталама.")
                continue                                  # avoid near-duplicate opening/content or same-premise clone
            s["kinds"] = (s.get("kinds", []) + [kind])[-10:]; save_state(s)
            LAST_META.update(idea_index=k_idea if idea and idea.get("format") in FORMATS and not sequel else None,
                             idea_day=now.date().isoformat())
            if len(raws) > 1:
                log_event("info", "judge", f"{len(raws)} нұсқадан #{idx + 1} таңдалды" + (f" ({pick_no + 1}-орын)" if pick_no else "") + (f": {judge_why[:200]}" if judge_why else ""))
            LAST_META.update(kind=kind, topic=topic or kind, poll=poll, tag=tag or tag2 or tag_hint or default_tag(role or ""),
                             trend_id=trend_id, role=role or "", promo=promo_meta,
                             quote_post_id=(quote_target["id"] if quote_target else (sequel["id"] if sequel else "")),
                             drafts=len(raws), judge=judge_why[:200], question_id=(real_q or {}).get("id", ""),
                             case_id=(case or {}).get("id", ""), sequel_of=(sequel or {}).get("id", ""), rubric=(rubric or {}).get("name", ""),
                             scout_angle=bool(scout_angle))
            return body
    # Main loop produced nothing in 3 tries: one last attempt in a different
    # format/topic (see _fallback_post_text), then a verified template post
    # (no Claude at all). Only if that also fails, raise a diagnosed error
    # — the scheduler records the slot as failed with the reason instead
    # of losing it silently.
    # B5: a fallback/template post does NOT use the scout angle, so the claim
    # goes back — the next trend slot re-picks the same angle.
    fb = "" if edited else _fallback_post_text(s, role=role or "", failed_kind=kind, failed_topic=topic or "")
    if fb:
        if scout_angle:
            _release_scout_angle()
        return fb
    # A robotic template post is worse than no post: the slot is skipped
    # (recorded as failed with the reason) instead of publishing filler.
    reason = "; ".join(dict.fromkeys(fail_reasons)) or "no publishable draft in 3 tries"
    log_event("error", "post", f"empty post ({role or '-'}/{kind}): {reason[:400]}")
    if scout_angle:
        _release_scout_angle()
    raise EmptyPostError(role=role or "", kind=kind, topic=topic or "", reason=reason)

def make_post(role=None):
    if is_biz():
        return make_post_biz(role)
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
        + (f"ИЕСІНІҢ ТАПСЫРМАСЫ (осы туралы жаз, сөздерін көшірме): «{OWNER_ASK['v'][:400]}»\n\n" if role == "owner" and OWNER_ASK["v"] else "")
        + "Бір жаңа Threads пост жаз. Негізінен қазақша, керек жерде орысша сөз араластыр. 1-2 қысқа сөйлем, көбіне 15-30 сөз, сенің ішкі өмірің мен тұрақты фактілерің (персонадағы БИО) бойынша, оларға қайшы келме, 300 таңбадан аз. 😅 эмодзиін өте сирек қолдан (бес постта бірден аспасын), эмодзиді көбіне мүлде қоспа. Уақытты (түнгі екі, таңғы бес т.б.) міндетті түрде айтпа, алдыңғы посттардың құрылымын қайталама. "
        "Нақты сандар мен жаңалықтарды ойдан шығарма, жеке тәжірибе мен ой түрінде жаз."
    )
    for _ in range(3):
        t = claude(system_prompt(), user, 1200)
        if t and len(t) > 20:
            t = guard(reviewed(t, "Threads пост, Алматылық жігіттің атынан"), "post")
            if t:
                return t
    log_event("error", "post", "empty post (personal): no draft in 3 tries (empty or guard-rejected)")
    raise EmptyPostError(role=role or "", kind="", topic="", reason="no draft in 3 tries (empty or guard-rejected)")

def cmd_draft():
    print(make_post())

def cmd_post(text=None, delay=True, role=None, img_id="", kind_hint=""):
    # Every publish() below is tagged with this post's role (owner posts are
    # exempt from the hard limits; plan roles are counted). The plan slot comes
    # from server.py's publish_context, when it set one.
    with publish_context(slot=getattr(_PUB_CTX, "slot", None), role=role or getattr(_PUB_CTX, "role", None)):
        return _cmd_post(text, delay, role, img_id, kind_hint)

def _post_approval_enabled():
    val = str(kv_get("post_approval_mode", "") or "").strip()
    if val in ("0", "1"):
        return val == "1"
    return os.environ.get("POST_APPROVAL_MODE", "0") == "1"


def _draft_post_markup(draft_id):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Шығару", "callback_data": f"dpact:pb:{MY_USERNAME}:{draft_id}", "style": "success"},
                {"text": "🔄 Қайта жазу", "callback_data": f"dpact:rw:{MY_USERNAME}:{draft_id}", "style": "primary"},
            ],
            [
                {"text": "🤖 Роботша → Қайта жаз", "callback_data": f"dpact:rwr:{MY_USERNAME}:{draft_id}"},
                {"text": "♻️ Қайталанды → Қайта жаз", "callback_data": f"dpact:rwp:{MY_USERNAME}:{draft_id}"},
            ],
            [
                {"text": "❌ Өшіру", "callback_data": f"dpact:rm:{MY_USERNAME}:{draft_id}", "style": "danger"},
            ],
        ]
    }


def _post_feedback_markup(pid):
    return {
        "inline_keyboard": [
            [
                {"text": "💰 Лид келді", "callback_data": f"pfb:lead:{MY_USERNAME}:{pid}", "style": "success"},
                {"text": "👍 Күшті", "callback_data": f"pfb:ok:{MY_USERNAME}:{pid}", "style": "primary"},
            ],
            [
                {"text": "🤖 Роботша", "callback_data": f"pfb:bad_robot:{MY_USERNAME}:{pid}"},
                {"text": "♻️ Әлсіз/Қайталанды", "callback_data": f"pfb:bad_weak:{MY_USERNAME}:{pid}"},
            ],
        ]
    }


def _soft_cta_reply_text(account: str = "") -> str:
    acct = (account or MY_USERNAME or "").strip().lstrip("@").lower()
    if acct == "pedagog_mektebi":
        return random.choice((
            "Егер ашық сабаққа не ҚМЖ-ға уақытыңыз жетпей жатса, профильдегі WhatsApp-қа жаза салыңыз — дайындап береміз",
            "ҚМЖ, презентация не аттестация портфолиосы керек болса, профильдегі WhatsApp сілтемесіне хабарласыңыз",
        ))
    if acct == "esse.slaid.kz":
        return random.choice((
            "Дедлайн қысып тұрса, https://esseslaid.kz/order сайтында 1 минутта тапсырыс қалдыруға болады",
            "Срочно слайд не эссе керек болса, https://esseslaid.kz/order немесе профильдегі WhatsApp-қа жаз",
        ))
    return random.choice((
        "Уақыт тығыз болса, https://studentswork.kz/order немесе профильдегі WhatsApp-қа жаза сал",
        "Жобаңа көмек керек болса, https://studentswork.kz/order арқылы байланысуға болады",
    ))


def _publish_ready_post(text, role=None, img_id="", meta=None):
    """Execute Threads publication, recording DB state and follow-ups."""
    meta = dict(meta or LAST_META)
    clean = str(text or "").replace("[OWNER]", "").strip()
    poll = meta.get("poll")
    img = ""
    quote_pid = meta.get("quote_post_id") or ""
    tag = meta.get("tag") or (default_tag(role or "") if is_biz() else "")
    parts = [p.strip() for p in re.split(r"\n\s*---\s*\n", clean) if p.strip()]
    head = (qg.fit_limit(parts[0], 500) or parts[0]) if parts else clean
    tail = (qg.fit_limit(parts[1], 500) or parts[1]) if (not poll and not quote_pid and len(parts) > 1) else ""
    reply_pid = ""
    try:  # B5: a publish failure must give the scout angle back
        if poll and not poll_allowed():
            log_event("warn", "poll", f"сауалнама лимит ({POLL_MAX_PER_DAY}/күн) — опроссыз жарияланады")
            poll = None
        if poll and not claim_poll_slot():
            log_event("warn", "poll", f"сауалнама слот занят ({POLL_MAX_PER_DAY}/күн) — опроссыз жарияланады")
            poll = None
        if poll:
            try:
                pid = publish(head, poll=poll, tag=tag)
            except requests.exceptions.HTTPError:
                poll_txt = head + "\n" + "\n".join(f"{chr(65 + i)}) {o}" for i, o in enumerate(poll))
                head = qg.fit_limit(poll_txt, 500) or head
                pid = publish(head, tag=tag)
        else:
            pid, img = None, ""
            pf_attached = False
            card_src = clean if ("\n" in clean and len(clean) <= 520) else head
            if img_id and re.fullmatch(r"[0-9a-f]{6,40}", img_id) and os.path.exists(os.path.join(IMG_DIR, img_id + ".png")) and public_base():
                try:
                    pid = publish_image(head, f"{public_base()}/img/{img_id}.png", tag); img = img_id
                except (PublishSkipped, PublishLimited, PublishUncertain, PublishRejected):
                    raise
                except Exception as e:
                    log_event("warn", "image", f"сурет жарияланбады, мәтін жіберілді: {e}")
                    pid = None
            elif (
                not quote_pid
                and not poll
                and role == "service"
                and portfolio_studio.auto_works_allowed(ACCOUNT)
                and not content_editor.enabled(ACCOUNT)
                and is_biz()
                and public_base()
                and portfolio_studio.has_portfolio_assets()
                and os.environ.get("SERVICE_PORTFOLIO_PHOTO", "1") == "1"
                and not kv_get("service_pf_photo_done_" + datetime.datetime.now(ALMATY).date().isoformat())
            ):
                try:
                    _pf_low = (head + " " + (meta.get("topic") or "")).lower()
                    _pf_mode = "reviews" if any(w in _pf_low for w in ("отзыв", "пікір", "клиент", "рахмет", "нәтиже", "қорғап")) else random.choice(["device", "flatlay", "reviews"])
                    _pf_id, _pf_w, _pf_r = portfolio_studio.render_portfolio_photo(
                        MY_USERNAME,
                        IMG_DIR,
                        recent_works=_portfolio_recent("portfolio_recent_works", 10),
                        recent_reviews=_portfolio_recent("portfolio_recent_reviews", 8),
                        mode=_pf_mode,
                    )
                    if _pf_id:
                        pid = publish_image(head, f"{public_base()}/img/{_pf_id}.png", tag); img = _pf_id
                        _note_portfolio_used(_pf_w, _pf_r)
                        pf_attached = True
                except (PublishSkipped, PublishLimited, PublishUncertain, PublishRejected):
                    raise
                except Exception as e:
                    log_event("warn", "image", f"портфолио-фото жарияланбады, мәтін жіберілді: {e}")
                    pid = None
            elif not quote_pid and not poll and (role == "review" or (role == "meme" and content_editor.enabled(ACCOUNT))):
                if not content_editor.enabled(ACCOUNT) or not public_base() or photo_posted_today():
                    raise PublishBlocked(f"{role} visual unavailable")
                review_ids = []
                if role == "review":
                    img, review_ids = portfolio_studio.render_approved_reviews(
                        ACCOUNT, IMG_DIR, _portfolio_recent("portfolio_recent_reviews", 8))
                else:
                    img = make_card(head, kind=meta.get("kind", ""), topic="")
                if not img:
                    raise PublishBlocked(f"{role} render unavailable")
                pid = publish_image(head, f"{public_base()}/img/{img}.png", tag)
                if review_ids:
                    _note_portfolio_used([], review_ids)
            elif not quote_pid and not poll and want_image(meta.get("kind") or LAST_KIND["v"]):
                try:
                    img_id = make_card(card_src, kind=meta.get("kind") or LAST_KIND["v"], topic=meta.get("topic") or "")
                    if img_id:
                        pid = publish_image(head, f"{public_base()}/img/{img_id}.png", tag); img = img_id
                except (PublishSkipped, PublishLimited, PublishUncertain, PublishRejected):
                    raise
                except Exception as e:
                    log_event("warn", "image", f"сурет жарияланбады, мәтін жіберілді: {e}")
                    pid = None
            if not pid:
                pid = publish(head, tag=tag, quote_post_id=quote_pid or None)
            if pf_attached and pid:
                kv_set("service_pf_photo_done_" + datetime.datetime.now(ALMATY).date().isoformat(), pid)
            if tail and pid:
                if qg.hard_problems(tail, "post", MY_USERNAME, getattr(accounts, "PROFILES", {}), is_tail=True):
                    log_event("warn", "thread_part2", f"2/2 жалғасы сапа тексерісінен өтпеді, жарияланбады: {tail[:120]}")
                    tail = ""
                else:
                    try:
                        if os.environ.get("THREADS_SKIP_THREAD_SLEEP") != "1":
                            time.sleep(2)
                        with publish_context(slot=getattr(_PUB_CTX, "slot", None), role="thread_part2"):
                            reply_pid = publish(tail, reply_to=pid)
                    except Exception as e:
                        log_event("warn", "thread_part2", f"2/2 жалғасы жарияланбады: {e}")
    except Exception:
        if meta.get("scout_angle"):
            _release_scout_angle()
        raise
    if (role == "promo" or meta.get("promo")) and pid:
        kv_set("last_promo_ts", int(time.time()))
    text_out = f"{head}\n---\n{tail}" if tail else head
    kind = meta.get("kind") or LAST_KIND["v"]
    db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)", (pid, int(time.time()), kind, meta.get("topic") or "", text_out))
    if meta.get("idea_index") is not None and meta.get("idea_day") == datetime.datetime.now(ALMATY).date().isoformat():
        mark_idea(meta["idea_index"])
    if meta.get("scout_angle"):
        _confirm_scout_angle()
    if img:
        db_exec("UPDATE posts SET image=? WHERE id=?", (img, pid))
        kv_set("photo_done_" + datetime.datetime.now(ALMATY).date().isoformat(), pid)
    if tag:
        db_exec("UPDATE posts SET tag=? WHERE id=?", (tag, pid))
    if meta.get("trend_id"):
        db_exec("UPDATE trends SET used_post=? WHERE id=?", (pid, meta["trend_id"]))
    plan_mark_posted(meta.get("topic") or "", kind, pid)
    if meta.get("question_id"):
        db_exec("UPDATE questions SET used_post=? WHERE id=?", (pid, meta["question_id"]))
    if meta.get("case_id"):
        db_exec("UPDATE cases SET status='used', used_post=? WHERE id=?", (pid, meta["case_id"]))
        tg_alert(f"case_post_{pid}", f"📣 @{MY_USERNAME}: кейс-пост шықты\n\n{text_out[:600]}")
    if meta.get("sequel_of"):
        kv_set(f"sequel_of_{meta['sequel_of']}", pid)
    db_exec("INSERT INTO topics(ts, day, kind, topic, post_id) VALUES(?,?,?,?,?)",
            (int(time.time()), datetime.datetime.now(ALMATY).date().isoformat(), kind, meta.get("topic") or text_out[:80], pid))
    s = load_state(); s["posts"].append(head); s["post_ids"].append(pid)
    if quote_pid:
        s["quoted_ids"] = (s.get("quoted_ids", []) + [quote_pid])[-100:]
    if "сұрақ" in LAST_KIND["v"] and random.random() < 0.7:
        s["followups"].append({"id": pid, "text": head, "due": time.time() + random.randint(2 * 3600, 5 * 3600)})
    elif is_biz() and not tail and not poll and not quote_pid and random.random() < 0.30:
        s["bumps"] = (s.get("bumps", []) + [{"id": pid, "text": head, "due": time.time() + random.randint(600, 1500)}])[-20:]
    if (
        is_biz()
        and pid
        and not tail
        and not poll
        and not quote_pid
        and role in ("useful", "trend", "photo")
        and not editorial_insights.enabled(MY_USERNAME)
        and not content_editor.enabled(ACCOUNT)
        and not _OUR_SERVICE_RX.search(head)
        and os.environ.get("SELF_REPLY_CTA", "1") == "1"
    ):
        _today_iso = datetime.datetime.now(ALMATY).date().isoformat()
        _cta_n = int(kv_get("soft_cta_n_" + _today_iso, 0) or 0)
        if _cta_n < 2:
            s.setdefault("promises", []).append({
                "id": pid,
                "text": _soft_cta_reply_text(MY_USERNAME),
                "due": time.time() + random.randint(120, 300),
                "kind": "soft_cta",
            })
            kv_set("soft_cta_n_" + _today_iso, _cta_n + 1)
    save_state(s)
    if is_biz() and pid and os.environ.get("TG_POST_FEEDBACK_CARD", "1") == "1":
        _rlbl_fb = "ҚЫЗМЕТ" if role in ("service", "promo") else "ПАЙДА"
        tg_alert(
            f"pub_fb:{MY_USERNAME}:{pid}",
            f"📤 @{MY_USERNAME} · {_rlbl_fb} ({kind}) шықты\n\n{head[:500]}\n\nБағалаңыз (лид келсе 💰 басыңыз):",
            ttl=1,
            markup=_post_feedback_markup(pid),
        )
    res = {"published": pid, "reply_pid": reply_pid, "quote_post_id": quote_pid, "thread_parts": 2 if tail else 1, "role": role or "", "kind": kind, "tag": tag, "drafts": meta.get("drafts") or 0,
           "rubric": meta.get("rubric") or "", "sequel_of": meta.get("sequel_of") or "",
           "question_id": meta.get("question_id") or "", "case_id": meta.get("case_id") or "", "tag_mode": LAST_TAG["mode"], "text": text_out}
    print(json.dumps(res, ensure_ascii=False))
    return res


def _draft_sources(meta):
    fields = ("question_id", "case_id", "sequel_of", "trend_id", "rubric", "promo", "drafts", "idea_day", "idea_index")
    data = {key: meta.get(key) for key in fields}
    if meta.get("scout_angle"):
        data["scout_claim"] = kv_get(f"scout_pending_{MY_USERNAME}")
    return json.dumps(data, ensure_ascii=False, default=str)


def _cmd_post(text=None, delay=True, role=None, img_id="", kind_hint=""):
    if delay and not text:
        try:
            last = g("me/threads", fields="timestamp", limit=1).get("data", [])
            if last:
                ts = datetime.datetime.strptime(last[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                if (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds() < 3 * 3600:
                    print(json.dumps({"skipped": "posted less than 3h ago"})); return
        except Exception:
            pass
        time.sleep(random.randint(0, 600))
    if (role or "") not in LIMIT_EXEMPT_ROLES:
        check_publish_limit("post", role)
    LAST_META.update(idea_index=None, idea_day="", kind="", topic="", poll=None, tag="", trend_id=None, role=role or "", quote_post_id="",
                     drafts=0, judge="", question_id="", case_id="", sequel_of="", rubric="", promo=None,
                     scout_angle=False)
    if text and is_biz():
        text, t_in = split_tag(text); LAST_META["tag"] = t_in
    if kind_hint:
        LAST_META["kind"] = kind_hint; LAST_KIND["v"] = kind_hint
    if text and not text.strip():
        text = ""
    manual_text = bool(text)
    text = humanize(text or make_post(role))
    if is_biz() and not manual_text and role != "owner" and _post_approval_enabled():
        clean = text.replace("[OWNER]", "").strip()
        tag = LAST_META.get("tag") or default_tag(role or "")
        poll_val = LAST_META.get("poll")
        poll_json = json.dumps(poll_val, ensure_ascii=False) if poll_val else ""
        did = db_insert(
            "INSERT INTO draft_posts(ts, role, kind, topic, text, tag, poll, quote_pid, source_meta, status) VALUES(?,?,?,?,?,?,?,?,?, 'pending')",
            (int(time.time()), role or "", LAST_META.get("kind") or LAST_KIND["v"], LAST_META.get("topic") or "",
             clean, tag, poll_json, LAST_META.get("quote_post_id") or "", _draft_sources(LAST_META)),
        )
        if not did:
            raise RuntimeError("Could not save draft")
        rlbl = "ҚЫЗМЕТ" if role in ("service", "promo") else "ПАЙДА"
        tg_alert(
            f"draft_post:{MY_USERNAME}:{did}",
            f"📝 @{MY_USERNAME} · {rlbl} ({LAST_META.get('kind') or '-'})\n\n{clean[:3200]}",
            ttl=1,
            markup=_draft_post_markup(did),
        )
        print(json.dumps({"queued_draft": did, "role": role or "", "kind": LAST_META.get("kind") or "", "text": clean}, ensure_ascii=False))
        return
    return _publish_ready_post(text, role=role, img_id=img_id, meta=LAST_META)


def cmd_publish_draft(draft_id):
    rows = db_rows("SELECT id, role, kind, topic, text, tag, poll, quote_pid, status, source_meta FROM draft_posts WHERE id=?", (int(draft_id),))
    if not rows:
        return {"ok": False, "error": "draft not found"}
    did, role, kind, topic, txt, tag, poll_s, quote_pid, status, sources = rows[0]
    if status != "pending":
        return {"ok": False, "error": f"already {status}"}
    with publish_context(slot=None, role=role or "owner"):
        meta = json.loads(sources or "{}")
        claim = meta.pop("scout_claim", None)
        meta["scout_angle"] = bool(claim and claim == kv_get(f"scout_pending_{MY_USERNAME}"))
        meta.update(kind=kind or "", topic=topic or "", tag=tag or default_tag(role or ""),
                    poll=(json.loads(poll_s) if poll_s else None), quote_post_id=quote_pid or "")
        LAST_KIND["v"] = kind or ""
        # Two approval callbacks can arrive in different worker processes.
        with contextlib.closing(db()) as conn, conn:
            claimed = conn.execute("UPDATE draft_posts SET status='publishing' WHERE id=? AND status='pending' AND text=? AND source_meta=?",
                                   (did, txt, sources)).rowcount
        if not claimed:
            return {"ok": False, "error": "draft already claimed or changed"}
        try:
            res = _publish_ready_post(txt, role=role or "owner", meta=meta)
        except PublishBlocked:
            db_exec("UPDATE draft_posts SET status='pending' WHERE id=?", (did,))
            return {"ok": False, "error": "blocked", "status": "pending"}
        except Exception:
            # A request could have landed before the response was lost.
            db_exec("UPDATE draft_posts SET status='needs_review' WHERE id=?", (did,))
            return {"ok": False, "error": "verify publication in Threads", "status": "needs_review"}
    db_exec("UPDATE draft_posts SET status='published' WHERE id=?", (did,))
    return {"ok": True, **res}


def draft_review(draft_id=None, decision=None):
    """Local reconciliation after checking Threads. No retry or network access."""
    if draft_id is None:
        return db_rows("SELECT id, status, substr(text,1,120) FROM draft_posts "
                       "WHERE status IN ('publishing','needs_review') ORDER BY id DESC LIMIT 100")
    if decision not in ("published", "rejected"):
        raise ValueError("Expected published or rejected")
    with contextlib.closing(db()) as conn, conn:
        changed = conn.execute("UPDATE draft_posts SET status=? WHERE id=? "
                               "AND status IN ('publishing','needs_review')", (decision, int(draft_id))).rowcount
    return {"ok": bool(changed)}


def cmd_regen_draft(draft_id, reason=""):
    rows = db_rows("SELECT id, role, kind, text, status FROM draft_posts WHERE id=?", (int(draft_id),))
    if not rows:
        return {"ok": False, "error": "draft not found"}
    did, role, prev_kind, prev_text, status = rows[0]
    if status != "pending":
        return {"ok": False, "error": f"already {status}"}
    why = str(reason or "").strip()[:160]
    if why:
        try:
            now_i = int(time.time())
            db_exec(
                "INSERT OR REPLACE INTO post_feedback(post_id, ts, rating, note) VALUES(?,?,?,?)",
                (f"draft_{did}_{now_i}", now_i, -1, f"{why} | {(prev_text or '')[:140]}"),
            )
            kb_add(
                "anti",
                f"[черновик, {prev_kind or 'пост'}] {(prev_text or '')[:350]} (неге жаман: {why})",
                source=f"owner 👎 draft:{did}",
                weight=1.5,
            )
        except Exception:
            pass
    LAST_META.update(idea_index=None, idea_day="", kind="", topic="", poll=None, tag="", trend_id=None, role=role or "", quote_post_id="",
                     drafts=0, judge="", question_id="", case_id="", sequel_of="", rubric="", promo=None,
                     scout_angle=False)
    text = humanize(make_post(role or "useful")).replace("[OWNER]", "").strip()
    tag = LAST_META.get("tag") or default_tag(role or "")
    poll_val = LAST_META.get("poll")
    poll_json = json.dumps(poll_val, ensure_ascii=False) if poll_val else ""
    db_exec(
        "UPDATE draft_posts SET ts=?, kind=?, topic=?, text=?, tag=?, poll=?, quote_pid=?, source_meta=? WHERE id=? AND status='pending'",
        (int(time.time()), LAST_META.get("kind") or LAST_KIND["v"], LAST_META.get("topic") or "",
         text, tag, poll_json, LAST_META.get("quote_post_id") or "", _draft_sources(LAST_META), did),
    )
    return {"ok": True, "draft_id": did, "role": role or "", "kind": LAST_META.get("kind") or "", "text": text, "tag": tag}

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
    pmt = (post.get("media_type") or "").upper()
    ptag = f" [{pmt}]" if pmt and pmt != "TEXT_POST" else ""
    lines = [f"Сенің постың{ptag}: «{post.get('text','')}»"]
    for c in chain:
        who = "сен" if c.get("username") == MY_USERNAME else "@" + str(c.get("username"))
        cm = f" [{c.get('media_type')}]" if c.get("media_type") and not c.get("text") else ""
        lines.append(f"{who}: «{c.get('text','') or cm}»")
    return "\n".join(lines)

_MODEL_REFUSAL = re.compile(
    r"\b(?:as an ai|i (?:cannot|can['’]t|am unable to) (?:help|assist|comply|provide|fulfil|write)|"
    r"я не могу (?:помочь|выполнить|написать)|как языковая модель|көмектесе алмаймын|"
    r"сұранысты орындай алмаймын)\b", re.I)


def _reply_candidate(prompt, blocks, context, mention=False):
    """None means unavailable, not a deliberate spam SKIP. Keep owner signals across review."""
    try:
        opts = {"fast": True, "priority": "normal"} if mention else {"priority": "high"}
        raw = (claude(system_prompt(), [{"type": "text", "text": prompt}] + blocks,
                      500 if mention else 1000, **opts) or "").strip()
        if not raw or _MODEL_REFUSAL.search(raw):
            return None
        if raw.upper() == "SKIP":
            return "SKIP"
        edited = reviewed(raw, context) or ""
        answer = (guard(edited, "reply") or "").strip()
        if not answer or _MODEL_REFUSAL.search(answer):
            return None
        if "[OWNER]" in raw or "[OWNER]" in edited:
            return answer if "[OWNER]" in answer else answer + " [OWNER]"
        return answer
    except Exception as exc:
        log_event("warn", "reply", f"generation: {type(exc).__name__}")
        return None


def _defer_generation(s, out, item, post_id, dry, *, mention=False):
    """Share the retry budget across both feeds. Never publish a fallback."""
    rid, user = item["id"], item.get("username")
    rec = {"comment_id": rid, "user": user, "deferred": True}
    out.append(rec)
    if dry:
        return
    retries = s.setdefault("generation_retries", {})
    attempt = retries[rid] = min(3, retries.get(rid, 0) + 1)
    pending = s.setdefault("pending_mentions", {}) if mention else s["pending"]
    now = int(time.time())
    if attempt < 3:
        pending[rid] = now + 120 * attempt
        save_state(s)
        return
    pending[rid] = now
    text = (item.get("text") or "(медиа)")[:500]
    s.setdefault("generation_review", {})[rid] = {
        "ts": now, "post_id": post_id, "user": user, "text": text, "mention": mention,
    }
    rec["manual_review"] = True
    save_state(s)
    message = (f"@{user}: 3 әрекеттен кейін жауап дайындалмады. Қолмен жауап беріңіз.\n"
               f"Пост: {post_id}, пікір: {rid}\n«{text}»")
    log_event("warn", "reply_review", message)
    tg_alert(f"reply_review:{rid}", message)


def _owner_draft(answer, text):
    # The Telegram approve button sends this verbatim; never store internal instructions.
    if answer and answer.upper() != "SKIP":
        return answer
    return ("Кешіріңіз, жағдайды анықтау үшін профильдегі WhatsApp-қа жазыңызшы"
            if re.search(r"[әғқңөұүһі]", text, re.I) else
            "Извините, напишите нам в WhatsApp из профиля, чтобы мы разобрались")


def _route_care(s, out, item, post_id, dry):
    """Deal with complaints and opt-outs before turn limits or generation."""
    text = item.get("text") or ""
    if os.environ.get("REPLY_CARE_ENABLED") != "1" or not is_biz():
        return False
    route = comment_manager.care_route(text)
    if not route:
        return False
    rid, user = item["id"], item.get("username")
    rec = {"comment_id": rid, "user": user, "route": route}
    out.append(rec)
    if dry:
        return True
    if route == "decline":
        log_event("info", "reply_decline", f"@{user}: {rid} — жауаптан бас тартты")
    if route == "complaint":
        draft = _owner_draft("", text)
        aid = db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) VALUES(?,?,?,?,?,?,?)",
                        (int(time.time()), rid, post_id, user, text[:500], draft, "шағым"))
        if not aid:
            rec["error"] = "approval unavailable"
            return True
        rec["queued_for_approval"] = True
        tg_alert(f"appr:{rid}", f"Шағым — Бекіту керек\n@{user}: «{text[:200]}»\nЖауап: {draft}",
                 markup=_approval_markup(aid))
    s["replied"].append(rid)
    s["pending"].pop(rid, None)
    save_state(s)
    return True


def poll_mentions(s, out, now_ts, dry=False):
    """Answer external @mentions / quotes via threads_manage_mentions (throttled every 3 min, safe 12h backoff if denied)."""
    if not is_biz():
        return
    if kv_get("mentions_api") == "denied" and now_ts - float(kv_get("mentions_api_ts", 0) or 0) < 12 * 3600:
        return
    if not dry and now_ts - float(kv_get("mentions_poll_ts", 0) or 0) < 180:
        return
    if not dry:
        kv_set("mentions_poll_ts", int(now_ts))
    try:
        items = g("me/mentions", fields="id,text,username,timestamp,media_type,media_url,thumbnail_url,gif_url,permalink", limit=20).get("data", [])
        if not dry:
            kv_set("mentions_api", "ok")
    except Exception as e:
        if not dry and _denied(e):
            kv_set("mentions_api", "denied"); kv_set("mentions_api_ts", int(now_ts))
        return
    for mp in items:
        mid = mp.get("id")
        user = mp.get("username")
        if not mid or mid in s["replied"] or mid in s.get("pending", {}) or not user or user == MY_USERNAME:
            continue
        if mid in s.get("generation_review", {}) or now_ts < s.get("pending_mentions", {}).get(mid, 0):
            continue
        txt = (mp.get("text") or "").strip()
        if not txt and not mp.get("media_url") and not mp.get("gif_url") and not mp.get("thumbnail_url"):
            continue
        if _route_care(s, out, mp, mid, dry):
            continue
        blocks, note = media_blocks(mp)
        ask = (
            f"@{user} сенің аккаунтыңды (@{MY_USERNAME}) басқа жазбада/пікірде белгіледі:\n"
            f"«{txt[:450]}» {note}\n\n"
            "Команда атынан қысқа (1-2 сөйлем, ≤30 сөз), табиғи тірі жауап бер. "
            "Қажет болса профильдегі WhatsApp-қа сілте. Спам/жарнама-бот болса SKIP жаз; "
            "тек нақты жаман боқауыз болса ғана соңына [OWNER] қос."
        )
        ask += comment_manager.repeat_context(txt, s.get("people", {}).get(user, {}).get("hist", []))
        ans = _reply_candidate(ask, blocks, f"mention @{user}: {txt[:200]}", mention=True)
        if not ans:
            _defer_generation(s, out, mp, mid, dry, mention=True)
            continue
        if not dry:
            s.get("pending_mentions", {}).pop(mid, None)
            s.get("generation_retries", {}).pop(mid, None)
        abuse_text = bool(ABUSE.search(txt))
        needs_owner = ("[OWNER]" in ans) or abuse_text
        ans_clean = humanize(ans.replace("[OWNER]", "").strip())
        if is_biz() and os.environ.get("APPROVAL", "1") == "1" and not dry and needs_owner:
            draft = _owner_draft(ans_clean, txt)
            aid = db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) VALUES(?,?,?,?,?,?,?)",
                            (int(now_ts), mid, mid, user, (txt or "(медиа)")[:500], draft, "нақты боқауыз mention"))
            if not aid:
                continue
            tg_alert(f"appr:{mid}", f"🤬 @mention боқауыз — Бекіту\n@{user}: «{txt[:200]}»\nЖауап: {draft[:250]}", markup=_approval_markup(aid))
            s["replied"].append(mid); continue
        if not ans_clean or ans_clean.upper() == "SKIP":
            if not dry and ans_clean:
                s["replied"].append(mid)
            continue
        if not dry:
            try:
                pid = publish(ans_clean, reply_to=mid)
                db_exec("INSERT OR REPLACE INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)",
                        (mid, int(now_ts), mid, user, (txt or "(медиа)")[:500], ans_clean, pid))
                out.append({"mention": mid, "user": user, "answer": ans_clean, "reply_id": pid})
                s["replied"].append(mid)
                if os.environ.get("REPLY_CARE_ENABLED") == "1":
                    pe = s["people"].setdefault(user, {"hist": []})
                    pe["hist"] = (pe["hist"] + [[txt[:80], ans_clean[:80]]])[-4:]
                save_state(s)
            except PublishSkipped:
                s["replied"].append(mid)        # DRY_RUN: handled, no per-minute regeneration
            except Exception as e:
                log_event("warn", "mention", f"@{user}: {str(e)[:160]}")

def _reply_target_gone(err):
    """True when the publish failed because the post/comment is gone (deleted
    or never visible to us — 400 "does not exist" / "Unsupported get request"):
    retrying it is pointless, bury the reply at once (B3)."""
    return bool(re.search(r"does not exist|Unsupported get request|nonexist|Threads 404", str(err or ""), re.I))


def _is_threads_rate_limit(err) -> bool:
    """True when Threads Graph API reports profile call throttling (403 too many calls / 429)."""
    s = str(err or "")
    return bool(re.search(r"too many calls|Threads 429|\"code\"\s*:\s*(?:4|32|613)\b", s, re.I))


def cmd_reply(dry=False):
    if not dry:
        try:
            flush_approvals()
        except Exception as e:
            # A stuck approval flush must not kill the whole reply cycle.
            log_event("warn", "reply", f"бекітулер жіберілмеді: {str(e)[:200]}")
    s = load_state()
    out = []
    now_ts = time.time()
    poll_tick = 0
    if not dry:
        rl_until = int(kv_get("threads_rl_until", 0) or 0)
        if now_ts < rl_until:
            print("[]")
            return
        poll_tick = int(kv_get("reply_poll_tick", 0) or 0) + 1
        kv_set("reply_poll_tick", poll_tick)
    try:
        posts = g("me/threads", fields="id,text,timestamp,media_type", limit=30).get("data", [])
    except Exception as e:
        # The whole cycle used to die here (e.g. ConnectionResetError, 21.11
        # 02:20) with only a "reply ERROR" traceback in the logs. Record it
        # as an event so healthcheck sees it, print it for the Railway log,
        # and return: the next minute retries.
        if _is_threads_rate_limit(e):
            if not dry:
                kv_set("threads_rl_until", int(now_ts) + 900)
            _throttled_warn("reply", "threads_rl_warn",
                            f"Threads API лимит (403/429), 15 мин үзіліс: {str(e)[:180]}", window_s=900)
            print(json.dumps({"reply_rate_limited": True}, ensure_ascii=False))
            return
        log_event("error", "reply", f"посттар тізімі алынбады: {type(e).__name__}: {str(e)[:200]}")
        print(json.dumps({"reply_error": str(e)[:200]}, ensure_ascii=False))
        return
    if FIRST_HOUR_PRIORITY:
        # Freshest post first (first-hour priority); comments inside one post
        # keep API order (existing tests + reply threading depend on it).
        posts.sort(key=lambda p: first_hour_reply_priority(_parse_post_ts(p), "", now_ts))
    for idx_p, p in enumerate(posts):
        post_ts = _parse_post_ts(p)
        if post_ts and now_ts - post_ts > 14 * 86400:
            continue  # B3: comments on posts older than 14 days are out of scope
        if not dry and post_ts and idx_p >= 5:
            age_s = now_ts - post_ts
            if age_s > 3 * 86400 and (poll_tick % 20) != 0:
                continue
            elif age_s > 86400 and (poll_tick % 5) != 0:
                continue
        try:
            # Thread read: 90s per attempt (long comment threads; the 45s
            # default timed out repeatedly on 21-22.11). g() retries 3x
            # with exponential backoff inside.
            convo = g(f"{p['id']}/conversation", fields=REPLY_FIELDS, reverse="true", limit=100, timeout=90).get("data", [])
        except Exception as e:
            if _is_threads_rate_limit(e):
                if not dry:
                    kv_set("threads_rl_until", int(now_ts) + 900)
                _throttled_warn("reply", "threads_rl_warn",
                                f"Threads API лимит (403/429), 15 мин үзіліс: {str(e)[:180]}", window_s=900)
                out.append({"rate_limited": True, "post": p["id"]})
                break
            if "reduce the amount of data" in str(e).lower():
                try:
                    convo = g(f"{p['id']}/conversation", fields=REPLY_FIELDS, reverse="true", limit=25, timeout=90).get("data", [])
                except Exception as e2:
                    _throttled_warn("reply", f"reply_read_{p['id']}",
                                    f"тред {p['id']} оқылмады: {str(e2)[:200]}")
                    out.append({"error": str(e2)[:200], "post": p["id"]}); continue
            else:
                _throttled_warn("reply", f"reply_read_{p['id']}",
                                f"тред {p['id']} оқылмады: {str(e)[:200]}")
                out.append({"error": str(e)[:200], "post": p["id"]}); continue
        # stateless safety: comments I already answered (a reply of mine points at them) are never answered twice
        answered = {(c.get("replied_to") or {}).get("id") for c in convo if c.get("username") == MY_USERNAME}
        for rp in convo:
            rid = rp.get("id")
            if not rid or rid in s["replied"] or rp.get("username") == MY_USERNAME:
                continue
            if rid in answered:
                s.get("generation_review", {}).pop(rid, None)
                s["replied"].append(rid); s["pending"].pop(rid, None); continue
            if rid in s.get("generation_review", {}):
                continue
            if not dry and rid in s.get("pending_mentions", {}):
                s["pending"][rid] = s["pending_mentions"].pop(rid)
            if not rp.get("text") and not rp.get("media_url") and not rp.get("gif_url") and not rp.get("thumbnail_url") and not rp.get("children"):
                continue
            user = rp.get("username")
            ckey = f"{p['id']}:{user}"
            rptxt = (rp.get("text") or "").strip()
            if _route_care(s, out, rp, p["id"], dry):
                continue
            direct_ask = is_direct_ask(rptxt)
            max_turns = max_turns_for(direct_ask, is_biz())
            if s["reply_counts"].get(ckey, 0) >= max_turns:      # long dialogue fades out unless direct question
                s["replied"].append(rid); s["pending"].pop(rid, None); continue
            if not dry:
                if rid not in s["pending"]:               # first sight: decide skip / schedule a human-like delay
                    s["pending"][rid] = reply_due(now_ts, post_ts=post_ts)
                    save_state(s); continue
                if s["pending"][rid] > now_ts + 10 * 3600: # clamp corrupted/overlong schedules
                    s["pending"][rid] = now_ts + random.randint(120, 420)
                if s["pending"][rid] > now_ts:
                    continue
            if is_biz():
                try:
                    evolve.detect_reply_conversion(convo, rp, MY_USERNAME, kb_add)
                except Exception:
                    pass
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
            if is_biz() and known:
                memo += comment_manager.repeat_context(rptxt, known.get("hist", []))
            memo += feedback_block() if is_biz() else ""
            if is_biz():
                memo += knowledge_block(f"{rp.get('text') or ''} {p.get('text', '')[:200]}", 6, kinds=("faq", "price", "fact", "example_reply"))
            prompt = (
                f"{ctx}\n@{user} жаңа комментарийі: «{rp.get('text') or ''}» {note}\n{memo}"
                + (
                    "(МЕДИА ВИЗУАЛ: Комментке фото, скриншот, стикер, GIF не мем тіркелген — төмендегі кадрларды мұқият оқы/қара. "
                    "Егер тапсырма/қате скриншоты болса нақты соған жауап бер; егер стикер/GIF/мем болса ондағы мәтін мен эмоцияны/әзілді дәл түсініп, "
                    "роботша сипаттамай, соған сәйкес табиғи тірі реакция/жауап қайтар.)\n"
                    if blocks else
                    ("(Егер медиа жүктелмегені жазылса, ішіндегісін ойдан шығарма — жеңіл жылы реакция білдір.)\n" if note else "")
                )
                + f"\nҚазіргі жағдай: {almaty_context()} (міндетті түрде айтпа).\n"
                + ("\nОСЫ КОММЕНТКЕ ЖАУАП (команда атынан). Алдымен ойлан, содан кейін жаз:\n"
"1) Комментті ТҮСІН: адам не айтты, не сұрады, қандай көңіл-күйде? Жауап дәл сол ойға жауап болсын, жалпы сөз болмасын.\n"
"2) Егер пост жұмыс/вакансия, қызмет не ұсыныс туралы болып, адам «+», «++», «+++», «қалай» деп жазса — МІНДЕТТІ ТҮРДЕ 1 қысқа жылы сөйлеммен жауап беріп, профильдегі WhatsApp-қа жазуын шақыр ([OWNER] белгісін ҚОЙМА, SKIP ҚЫЛМА). Жай постқа «бірінші», «🔥» не стикер/GIF сияқты қысқа пікір келсе, философиясыз 1 жылы сөз/реакциямен жауап бер («рахмет 🤝», «жиза ғой 😅» т.б.).\n"
"3) Сөйлемдер мағыналы, грамматикасы таза әдеби қазақ тілінде (жалғау, септік, жіктік дұрыс; орыс тілінен сөзбе-сөз аударма-калька болмасын), бірақ ресми емес, тірі, ақылды, сыйлы адам сияқты. Бір сөйлем бір ойды айтсын. Мағынасы күмән тудыратын сөз тіркесін қолданба, қарапайым нақты сөзбен жаз. Мысалы «қайсың керек болар екен» сияқты ұйқассыз сөз тіркестері жарамайды.\n"
"4) Ұзындығы ҚАТАҢ 1-2 қысқа сөйлем (ең көбі 30 сөз), түсіндірме, кешірім сұрап ұзақ жазба. Комментатордың тілінде жаз (орысша жазса орысша, қазақша жазса қазақша). Шаблонсыз: «Рахмет пікіріңізге», «Әрине!», «Керемет сұрақ!» жоқ; әр жауап басқаша басталсын.\n"
"5) Мазмұны: пайдалы постқа рахмет айтса немесе тәжірибесін бөліссе, нақты сол тәжірибеге қысқа жылы пікір; қызықты жағдай болса бір ақылды ескерту немесе нақты қосымша кеңес бер. Сұрақ қойсаң, тек шынымен қажет болса және оның өз жағдайына қатысты.\n"
"6) " + (
    "Баға сұраса прайстағы нақты бағаны айтып, «қанша бет, қашан керек?» деп сұра, WhatsApp-қа (профильдегі сілтеме) шақыр."
    if PROFILE.get("has_price_stipend", True) else
    "Баға сұраса баға ОЙЛАП ТАППАЙ «жұмыс көлемі мен талабына қарай есептеледі, профильдегі WhatsApp-қа жазыңыз» деп шақыр."
) + " Жеке жеңілдік, қайтарым, шағым, мерзім не тапсырыс болса да — БАРЛЫҒЫНА иесіне сұратпай ӨЗІҢ сыпайы жауап беріп, профильдегі WhatsApp-қа бағытта ([OWNER] ҚОЙМА). Біреу «ИИ-сыз ба?» деп сұраса: «бұл команданың аккаунты, тапсырысты менеджер қабылдайды». "
+ PROFILE.get("reply_context_extra", "Біреу бізге жазылатын мәселесін айтса (эссе, курстық жұмыс, ҚМЖ, диплом керек), шақыруды табиғи түрде жаз: «бізге жазсаңыз болады, WhatsApp профильде».") + "\n"
"7) Жібермес бұрын өзің оқып шық: адам оқыса мағынасы айқын ба, қате жоқ па, ең соңында нүкте (.) тұрмасын. БАРЛЫҚ қалыпты пікір мен сұраққа өзің жауап бер ([OWNER] ҚОЙМА). ТЕК комментатор нақты жаман боқауыз, дөрекі балағат сөз, ата-анаға/намысқа тиетін ауыр қорлау не тікелей қоқан-лоққы жазса ғана жауап соңына [OWNER] қос (сабырлы қысқа жауап нұсқасын жаз, SKIP деме — иесінің чатына кетеді). Ал жай жарнама-бот/сілтеме спам болса ғана SKIP деп жаз.\n"
"8) МАҢЫЗДЫ (СЫН / ТҮСІНБЕУШІЛІК): Егер адам посттың өзіне күмәнмен, мазақпен не түсінбей жазса («Не дейді», «Түсінбедім», «Бот па?», «Бұл не?»), ЕШҚАШАН посттағы әзіл сөзді роботша қайталама — сабырлы, тірі адамша 1 қысқа сөйлеммен посттың нақты негізгі ойын қарапайым түсіндіріп жауап бер."
                   if is_biz() else
                   "\nОсы комментке жауап жаз: көбіне 1-8 сөз, кейде тек бір сөз немесе смайл, кейде қайта сұрақ. Комментатордың тілінде және мәнерінде, шын адам сияқты, кіші әріппен, жеңіл емлемен. "
                   "Сұрақ болса нақты, кәсіби жауап бер. Спам, боқтық, қорлау, провокация болса тек SKIP деп жаз.")
            )
            for _try in range(2):
                ans = _reply_candidate(prompt, blocks, ctx + f"\nКоммент: {rp.get('text') or '(медиа)'}")
                if not ans or ans.upper() == "SKIP" or "[OWNER]" in ans:
                    break
                if ans and (_try > 0 or not is_biz() or not _sim_too_close(ans.replace("[OWNER]", "").strip(), mine, threshold=0.6)):
                    break
                if ans and _try == 0:
                    prompt += "\nЕСКЕРТУ: алдыңғы нұсқа соңғы жауаптарыңа тым ұқсас, мүлде басқаша бастап жаз."
            abuse_text = bool(ABUSE.search(rp.get("text") or ""))
            if not ans:
                _defer_generation(s, out, rp, p["id"], dry)
                continue
            s.get("generation_retries", {}).pop(rid, None)
            needs_owner = ("[OWNER]" in ans) or abuse_text
            ans_clean = humanize(ans.replace("[OWNER]", "").strip())
            rec = {"post": p.get("text", "")[:80], "user": user, "comment": rp.get("text") or "(медиа)",
                   "answer": ans_clean, "needs_owner": needs_owner}
            if is_biz() and os.environ.get("APPROVAL", "1") == "1" and not dry and needs_owner:
                draft = _owner_draft(ans_clean, rptxt)
                reason = "нақты боқауыз / дөрекі пікір"
                aid = db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) VALUES(?,?,?,?,?,?,?)",
                                (int(time.time()), rid, p["id"], user, (rp.get("text") or "(медиа)")[:500], draft, reason))
                if not aid:
                    rec["error"] = "approval unavailable"
                    out.append(rec); continue
                rec["answer"] = draft
                rec["queued_for_approval"] = True
                tg_alert(f"appr:{rid}", f"🤬 Нақты боқауыз / дөрекі пікір — Бекіту керек\n@{user}: «{(rp.get('text') or '(медиа)')[:200]}»\n"
                         f"Агент нұсқасы: {draft[:300]}" + (f"\n{admin_url()}" if admin_url() else ""),
                         markup=_approval_markup(aid))
                s["replied"].append(rid); s["pending"].pop(rid, None); save_state(s); out.append(rec); continue
            if not ans_clean:
                continue
            if ans_clean.upper() == "SKIP" and not dry:
                log_event("info", "reply_skip", f"@{user} өткізілді (SKIP): {(rp.get('text') or '(медиа)')[:100]}")
            if ans_clean.upper() != "SKIP" and not dry:
                try:
                    time.sleep(random.randint(1, 4))
                    rec["reply_id"] = publish(ans_clean, reply_to=rid)
                    db_exec("INSERT OR REPLACE INTO replies(id, ts, post_id, username, comment, answer, reply_id) VALUES(?,?,?,?,?,?,?)",
                            (rid, int(time.time()), p["id"], user, (rp.get("text") or "(медиа)")[:500], ans_clean, rec["reply_id"]))
                    pe = s["people"].setdefault(user, {"hist": []})
                    pe["hist"] = (pe["hist"] + [[(rp.get("text") or "(медиа)")[:80], ans_clean[:80]]])[-4:]
                except PublishSkipped:
                    # DRY_RUN: logged as 'would publish'; the comment counts as
                    # handled (no retry loop regenerating the answer every few min).
                    rec["dry_run"] = True
                except Exception as e:
                    rec["error"] = str(e)[:200]
                    # A failed publish (e.g. replying to a deleted comment:
                    # 400 "does not exist") is retried via pending below,
                    # but it must also be visible in events, not just stdout.
                    log_event("warn", "reply", f"@{user} жауабы жарияланбады: {str(e)[:200]}")
            if "error" in rec and not dry:
                fails = s.setdefault("fails", {})
                fails[rid] = fails.get(rid, 0) + 1
                err_txt = str(rec["error"])
                if _reply_target_gone(err_txt):
                    # B3: the post/comment is deleted (400 "does not exist") —
                    # bury at once, no retries: it will never come back.
                    log_event("info", "reply", f"@{user} жауабы: түпнұсқа өшірілген, қайталанбайды ({err_txt[:120]})")
                    s.get("reply_fail_since", {}).pop(rid, None)
                elif fails[rid] <= 12 and time.time() - s.setdefault("reply_fail_since", {}).setdefault(rid, time.time()) < 24 * 3600:
                    # Transient error: retry with backoff (3 min -> 1h) for up
                    # to 24h, then bury with a healthcheck-visible event.
                    s["pending"][rid] = time.time() + min(3600, 180 * (2 ** (fails[rid] - 1)))
                    save_state(s); out.append(rec); continue
                else:
                    log_event("error", "reply", f"@{user} жауабы 24 сағатта жіберілмеді ({fails[rid]} әрекет): {err_txt[:160]}")
                    s.get("reply_fail_since", {}).pop(rid, None)
            if not dry:
                s["replied"].append(rid); s["pending"].pop(rid, None)
                if rec.get("reply_id"):
                    s["reply_counts"][ckey] = s["reply_counts"].get(ckey, 0) + 1
                save_state(s)
            out.append(rec)
    if dry or now_ts >= int(kv_get("threads_rl_until", 0) or 0):
        try:
            poll_mentions(s, out, now_ts, dry=dry)
        except Exception as e:
            log_event("warn", "mention", f"poll_mentions: {str(e)[:180]}")
    if not dry:
        if "pending_mentions" in s:
            s["pending_mentions"] = {rid: due for rid, due in s["pending_mentions"].items() if rid not in s["replied"]}
        if "generation_retries" in s:
            pending = set(s["pending"]) | set(s.get("pending_mentions", {}))
            s["generation_retries"] = {rid: n for rid, n in s["generation_retries"].items() if rid in pending}
        save_state(s)
    print(json.dumps(out, ensure_ascii=False, indent=1))

def cmd_followups():
    """A while after a question post: write a follow-up about what people answered."""
    s = load_state(); now = time.time(); keep = []
    day = datetime.datetime.now(ALMATY).date().isoformat()
    for f in s["followups"]:
        if f["due"] > now:
            keep.append(f); continue
        if int(kv_get("followup_n_" + day, 0) or 0) >= 1:
            # B9: at most 1 follow-up post per account per day — the rest are
            # dropped, not queued for tomorrow (their moment has passed).
            log_event("info", "followup", "күндік follow-up лимит (1) — қалған follow-up өткізілді")
            continue
        try:
            convo = g(f"{f['id']}/conversation", fields="id,text,username", reverse="false", limit=50, timeout=90).get("data", [])
            others = [c for c in convo if c.get("username") != MY_USERNAME and c.get("text")]
            if len(others) < 2:
                continue
            sample = "\n".join("- " + c["text"][:100] for c in random.sample(others, min(5, len(others))))
            t = claude(system_prompt(), "Сен осы постты жазғансың: «" + f["text"] + "»\nЖауап бергендер:\n" + sample +
                       "\n\nСоған қарап жаңа қысқа пост жаз (1-2 сөйлем): жауаптарға реакция, «не жазыпсыңдар» сияқты, кімді де атама, жеке ақпарат қоспа. "
                       "Тек пост мәтінін қайтар.", 400)
            if t and len(t) > 10:
                t = humanize(guard(reviewed(t, "Threads пост, өз постына жауаптарға реакция"), "post") or "")
                if not t:
                    continue
                pid = publish(t.replace("[OWNER]", "").strip(), role="followup")   # owner rule: no 5/day, 60-min limits
                kv_set("followup_n_" + day, int(kv_get("followup_n_" + day, 0) or 0) + 1)
                # B9: a follow-up IS a post of the day — record it in the DB
                # so the daily counter (healthcheck) sees it, like plan posts.
                db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)",
                        (pid, int(now), "followup", f["text"][:80], t))
                s["posts"].append(t); s["post_ids"].append(pid)
                print(json.dumps({"followup": pid, "text": t}, ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"followup_error": str(e)[:200]}))
    s["followups"] = keep
    keep = []
    for f in s.get("promises", []):                     # format A carousel: "comment +, we drop it in the replies" -> keep the promise
        if f["due"] > now:
            keep.append(f); continue
        try:
            rid = publish(f["text"], reply_to=f["id"])
            print(json.dumps({"promise_kept": rid, "post": f["id"]}, ensure_ascii=False))
        except PublishSkipped:
            pass                                   # DRY_RUN: logged once, not retried every minute
        except Exception as e:
            if now - f["due"] < 3 * 3600:
                keep.append(f)
            log_event("warn", "carousel", f"уәде-жауап жарияланбады: {str(e)[:200]}")
    s["promises"] = keep[-20:]
    keep_bumps = []
    for b in s.get("bumps", []):                          # natural self-bump "мысль вдогонку" 10-25m after posting
        if b["due"] > now:
            keep_bumps.append(b); continue
        try:
            prompt = (
                f"Сен жаңа ғана осы постты жарияладың:\n«{(b.get('text') or '')[:350]}»\n\n"
                "Адам сияқты 15 минуттан кейін астына 1 қысқа ой-толықтыру («айта кететін тағы бір жайт» / нақтылайтын 5-20 сөздік пікір) жаз. "
                "Мазмұнды қайталама, сату/баға/сілтеме жоқ, соңына нүкте (.) қойма. Тек дайын мәтінді қайтар."
            )
            msg = claude(system_prompt(), prompt, 240, fast=True)
            if msg and len(msg.strip()) > 6:
                msg = guard(reviewed(msg.strip(), "өз постына қысқа ой-толықтыру"), "reply") or ""
                msg = strip_trailing_dot(msg.replace("[OWNER]", "").strip())
                if msg and msg.upper() != "SKIP" and len(msg) >= 6:
                    bid = publish(msg, reply_to=b["id"])
                    print(json.dumps({"bump_posted": bid, "post": b["id"], "text": msg}, ensure_ascii=False))
        except PublishSkipped:
            pass                                   # DRY_RUN: no retry (each retry is a Claude call)
        except Exception as e:
            if now - b["due"] < 2 * 3600:
                keep_bumps.append(b)
            log_event("warn", "bump", f"ой-толықтыру жарияланбады: {str(e)[:200]}")
    s["bumps"] = keep_bumps[-20:]
    save_state(s)

OUTREACH_KEYWORDS = PROFILE.get("outreach_keywords") or [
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

SHARED_OUTREACH_DB = os.path.join(BASE, "shared_outreach.db")

def _shared_outreach_db():
    c = sqlite3.connect(SHARED_OUTREACH_DB, timeout=30)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
    c.executescript("""
    CREATE TABLE IF NOT EXISTS commented(post_id TEXT PRIMARY KEY, author TEXT, account TEXT, ts INT);
    CREATE TABLE IF NOT EXISTS api_pace(name TEXT PRIMARY KEY, next_ts REAL, cool_until REAL);
    """)
    c.commit()
    return c

def _api_pace(bucket="claude", min_gap=1.2, priority="normal"):
    """Cross-worker API pacer backed by SQLite WAL so concurrent accounts don't trigger 429 bursts."""
    if os.environ.get("API_PACE", "1") != "1":
        return
    wait = 0.0
    try:
        with _shared_outreach_db() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT next_ts, cool_until FROM api_pace WHERE name=?", (bucket,)).fetchone()
            now = time.time()
            nxt, cool = (row[0] or 0.0, row[1] or 0.0) if row else (0.0, 0.0)
            target = max(now, cool, nxt if priority != "high" else now)
            wait = max(0.0, min(18.0 if priority == "high" else 30.0, target - now))
            gap = min_gap * (0.4 if priority == "high" else (1.5 if priority == "low" else 1.0))
            c.execute("INSERT OR REPLACE INTO api_pace(name, next_ts, cool_until) VALUES(?,?,?)",
                      (bucket, target + gap, cool))
    except Exception:
        wait = 0.0
    if wait > 0.05:
        time.sleep(wait)

def _api_backoff(bucket="claude", wait_s=15.0):
    """Set a shared cooldown across workers after a 429/529 response."""
    try:
        until = time.time() + float(wait_s)
        with _shared_outreach_db() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT next_ts, cool_until FROM api_pace WHERE name=?", (bucket,)).fetchone()
            cur_cool = (row[1] or 0.0) if row else 0.0
            c.execute("INSERT OR REPLACE INTO api_pace(name, next_ts, cool_until) VALUES(?,?,?)",
                      (bucket, max((row[0] or 0.0) if row else 0.0, until), max(cur_cool, until)))
    except Exception:
        pass

def _sim_too_close(text, history, threshold=0.58):
    """True if `text` is overly similar in word stems, bigrams, or opening phrase to any item in `history`."""
    cand_list = _toks(text)
    cand_toks = set(cand_list)
    if not cand_toks or not history:
        return False
    cand_bi = set(zip(cand_list, cand_list[1:])) if len(cand_list) >= 3 else set()
    cand_head = " ".join(re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", (text or "").lower())[:4])
    for prev in history:
        pt_list = _toks(prev)
        pt = set(pt_list)
        if not pt:
            continue
        inter = len(cand_toks & pt)
        union = len(cand_toks | pt)
        if union and (inter / union) >= threshold:
            return True
        if threshold <= 0.6 and cand_bi and len(pt_list) >= 3:
            p_bi = set(zip(pt_list, pt_list[1:]))
            bi_u = len(cand_bi | p_bi)
            if bi_u and (len(cand_bi & p_bi) / bi_u) >= 0.30:
                return True
        prev_head = " ".join(re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", (prev or "").lower())[:4])
        if cand_head and len(cand_head) >= 12 and cand_head == prev_head:
            return True
    return False

def _pick_winning_hook(topic, angle, recent_lines, ctx_block=""):
    """Two-step ideation: pick ONE sharp non-repetitive angle without stitching two competing hooks together."""
    hooks, why = _hook_options(topic, angle, recent_lines, ctx_block, n=1)
    return _hook_line(hooks[0], why) if hooks else angle

def outreach_health_ok():
    """Adaptive circuit breaker: pause outbound outreach for 12h if median post views drop severely."""
    now = int(time.time())
    paused_until = int(kv_get("outreach_paused_until", 0) or 0)
    if paused_until > now:
        return False
    rows = db_rows("SELECT views FROM posts WHERE COALESCE(deleted,0)=0 AND views>0 ORDER BY ts DESC LIMIT 12")
    if len(rows) < 8:
        return True
    newest = sorted(r[0] for r in rows[:3])
    baseline = sorted(r[0] for r in rows[3:])
    med_new = newest[len(newest) // 2]
    med_base = baseline[len(baseline) // 2]
    if med_base >= 80 and med_new < med_base * 0.35:
        kv_set("outreach_paused_until", now + 12 * 3600)
        log_event("warn", "outreach", f"қаралым төмендеді ({med_new} < 35% от {med_base}), аутрич 12 сағатқа тоқтатылды")
        tg_alert("outreach_pause", f"⚠️ @{MY_USERNAME} қаралымы түсті ({med_new} vs {med_base}) — аутрич 12 сағатқа тоқтатылды", ttl=12 * 3600)
        return False
    return True

def _shared_outreach_claimed(post_id, author):
    """True if ANY of our managed accounts already commented on this post or this author within 7 days."""
    try:
        with _shared_outreach_db() as c:
            if c.execute("SELECT 1 FROM commented WHERE post_id=?", (post_id,)).fetchone():
                return True
            if author:
                row = c.execute("SELECT MAX(ts) FROM commented WHERE author=?", (author,)).fetchone()
                if row and row[0] and time.time() - row[0] < 7 * 86400:
                    return True
    except Exception:
        pass
    return False

def _shared_outreach_mark(post_id, author):
    try:
        with _shared_outreach_db() as c:
            c.execute("INSERT OR REPLACE INTO commented(post_id, author, account, ts) VALUES(?,?,?,?)",
                      (post_id, author or "", MY_USERNAME, int(time.time())))
    except Exception:
        pass

def _lead_save(p, kw, relevant, lang="", service="", comment="", cid="", status=""):
    db_exec("INSERT OR REPLACE INTO leads(post_id, ts, username, keyword, text, permalink, relevant, lang, service, comment, comment_id, status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (p["id"], int(time.time()), p.get("username") or "", kw, (p.get("text") or "")[:1000],
                                                   p.get("permalink") or "", int(relevant), lang, service, comment, cid, status))

def cmd_outreach():
    """Keyword search on Threads: prioritize freshest relevant leads, protect against shadowbans, avoid repetition."""
    if os.environ.get("OUTREACH", "1") != "1" or not outreach_health_ok():
        return
    nowd = datetime.datetime.now(ALMATY)
    if not (10 <= nowd.hour < 22):
        return
    s = load_state(); now = time.time(); day = nowd.date().isoformat()
    o = s.setdefault("outreach", {"day": day, "n": 0, "last": 0, "try": 0, "posts": [], "authors": {}})
    o.setdefault("comments", [])
    if o.get("day") != day:
        o["day"] = day; o["n"] = 0
    gap = max(6 * 60, 12 * 3600 / max(1, kw_caps()["outreach"]))   # spread the shared search budget over 10:00-22:00
    if o["n"] >= int(os.environ.get("OUTREACH_MAX", "12")) or now - o["last"] < 8 * 60 or now - o.get("try", 0) < gap:
        return
    o["try"] = now
    if now < float(kv_get("kw_search_403_until", 0) or 0):
        return
    if not keyword_search_available():
        # K3: Meta returns only our own posts (or search is disabled) — do not
        # burn the API call or Claude classifications on an empty search.
        if _once("kw_off_outreach:" + day, 20 * 3600):
            log_event("warn", "outreach", "keyword_search өшірулі (тек өз посттар / рұқсат жоқ): аутрич іздеу жасалмайды, App Review керек — scout/app-review-keyword-search.md")
        save_state(s); return
    if not kw_take("outreach"):
        save_state(s); return
    kw = random.choice(OUTREACH_KEYWORDS)
    try:
        res = g("keyword_search", q=kw, search_type="RECENT", fields="id,text,username,timestamp,permalink").get("data", [])
        _kw_scope(res, kw)
    except Exception as e:
        if _denied(e):
            kv_set("kw_search_403_until", int(now) + 86400)
        if o.get("err_day") != day:
            print(json.dumps({"outreach": "keyword_search unavailable", "error": str(e)[:160]})); o["err_day"] = day
        save_state(s); return
    our_handles = set(accounts.PROFILES.keys()) | {MY_USERNAME}
    max_age = float(os.environ.get("OUTREACH_MAX_AGE_H", "48")) * 3600
    cands = []
    for p in res:
        try:
            age = now - datetime.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except Exception:
            continue
        txt = (p.get("text") or "").strip()
        a = (p.get("username") or "").lstrip("@")
        if (age < 0 or age > max_age or a.lower() in our_handles or p["id"] in o["posts"] or len(txt) < 12
                or now - o["authors"].get(a, 0) < 7 * 86400 or _shared_outreach_claimed(p["id"], a)):
            continue
        if any(m in txt.lower() for m in AD_MARKERS):      # competitors / ads: remember and skip
            o["posts"].append(p["id"]); _lead_save(p, kw, 0, status="ad"); continue
        cands.append((age, p))
    cands.sort(key=lambda x: x[0])                         # freshest posts first (15-60 min replies convert best)
    cands = [p for _, p in cands]
    scope = PROFILE.get("outreach_scope", "Studentswork.kz студенттерге жазып/жасап береді: эссе, реферат, курстық жұмыс, дипломдық жұмыс, диссертация, презентация, ҚМЖ, ғылыми мақала, баяндама, практика есебі, ағылшын тапсырмасы, Python тапсырмасы, бизнес-жоспар.")
    reject = PROFILE.get("outreach_reject_hint", "Әзіл, жай шағым, мем, жаңалық, кеңес бөлісу, мұғалімнің посты, басқа біреудің жарнамасы/қызмет ұсынысы, басқа тақырып (жұмыс іздеу, сатып алу т.б.), немесе күмән болса need=false.")
    team_name = PROFILE.get("outreach_team_name", "Studentswork командасы")
    invite = PROFILE.get("outreach_invite", "бізге жазсаңыз болады, профильдегі WhatsApp сілтемесіне өтсеңіз жеткілікті")
    soft_on = os.environ.get("OUTREACH_SOFT", "1") == "1"
    for p in cands[:4]:
        verdict = claude("Сен қатаң жіктеушісің. Тек JSON қайтар.",
                         f"{scope}\nПостты оқы.\n"
                         "1) need=true, mode=\"direct\" — егер автор осы жұмысты жасап беретін адамды/маманды іздеп тұрса, көмек сұрап тұрса немесе дедлайнға үлгермей шешім іздеп тұрса.\n"
                         "2) mode=\"discussion\" (жұмсақ талқылау) — егер студент не мұғалім эссе/диплом/курстық жұмыс/презентация/ҚМЖ/антиплагиат қиындығын талқылап, кеңес не пікір сұрап тұрса (әзіл, мем, жаңалық не бәсекелес жарнамасы емес!).\n"
                         f"3) Қалған жағдайда need=false, mode=\"skip\". {reject}\nПост: «" + p["text"][:500] + "»\n"
                         'Жауап тек осы форматта: {"need": true/false, "mode": "direct"|"discussion"|"skip", "lang": "kk" немесе "ru", "service": "қай қызмет, 1-3 сөз"}',
                         180, fast=True, priority="normal")
        v = _json_from(verdict or "") or {}
        mode = str(v.get("mode") or ("direct" if v.get("need") else "skip")).lower()
        if mode not in ("direct", "discussion"):
            mode = "direct" if v.get("need") else "skip"
        need = bool(v.get("need")) or (soft_on and mode == "discussion")
        if mode == "discussion" and not soft_on:
            need = False
        lang = "ru" if str(v.get("lang", "")).lower().startswith("ru") else "kk"
        o["posts"].append(p["id"])
        if not need:
            _lead_save(p, kw, 0, status="irrelevant"); continue
        lang_rule = ("Жауапты ОРЫС тілінде жаз (автор орысша жазған), «вы» деп." if lang == "ru"
                     else "Жауапты ҚАЗАҚ тілінде жаз (автор қазақша жазған), «сіз» деп, қазақ әріптері толық.")
        prev_list = o["comments"][-12:]
        prev = "\n".join("- " + c for c in prev_list) or "(жоқ)"
        kb_case = knowledge_block(p["text"][:200], 3, kinds=("case", "faq"))
        if mode == "discussion":
            goal = (f"Бұл ашық талқылау посты. Алдымен автордың постағы нақты сұрағына не қиындығына 1 нақты пайдалы кеңес пен тірі қолдау жаз, "
                    f"соңында ғана қысымсыз, сыпайы түрде қажет болса {team_name} көмектесе алатынын («{invite}» мағынасында, жарнамасыз) қысқаша қоса кет.")
        else:
            goal = (f"Постағы нақты бір детальға (қай жұмыс, пән не мерзім) сүйен, көмектесе алатынымызды айт, "
                    f"шақыр («{invite}» мағынасында, бірақ әр жолы басқаша табиғи сөзбен). Кейде профильдегі WhatsApp сілтемесін ескерт, кейде жоқ.")
        ask = (f"Мына постқа {team_name} атынан бір қысқа комментарий жаз: 1-2 қысқа сөйлем, 6-28 сөз. {lang_rule}\n"
               f"Тірі адам жазғандай, жылы, сауатты, қарапайым: {goal} Баға, телефон нөмірі, сілтеме, хэштег жазба. "
               "ИИ, ЖИ, бот, нейросеть, ChatGPT, автомат деген сөздерді МҮЛДЕМ қолданба. Жарнама мәтініне ұқсамасын, «Сәлеметсіз бе! Біз...» шаблонымен бастама. "
               f"Эмодзи 0-1. Ең соңына нүкте (.) қойма.\n{kb_case}Соңғы комментарийлеріміз (бұлардан басқаша жаз, бастауы да басқа болсын):\n{prev}\n\nПост (@{p.get('username')}): «{p['text'][:500]}»\n"
               "Тек комментарий мәтінін қайтар. Егер пост шынымен біздің қызметке қатысы жоқ болса, тек SKIP деп жаз.")
        c = ""
        for _at in range(2):
            c = claude(system_prompt(), ask + ("\nАлдыңғы нұсқа бұрынғы комменттерге тым ұқсас, мүлде басқа сөздермен жаз." if _at else ""), 320, priority="normal")
            c = guard(reviewed(c, f"{team_name} басқа адамның постына комментарийі. Тілі: {'орысша' if lang == 'ru' else 'қазақша'}, тілін өзгертпе."), "outreach")
            if c and not OUT_BANNED.search(c) and (_at > 0 or not _sim_too_close(c, prev_list, threshold=0.55)):
                break
            c = ""
        c = (c or "").replace("[OWNER]", "").strip().strip("«»\"")
        if not c or c.upper() == "SKIP":
            _lead_save(p, kw, 1, lang, v.get("service", ""), status="skipped"); continue
        if os.environ.get("OUTREACH_APPROVAL", "0") == "1":
            aid = db_insert("INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) VALUES(?,?,?,?,?,?,?)",
                            (int(now), p["id"], p["id"], p.get("username") or "", p["text"][:500], c, "аутрич тексерісі"))
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, "", "approval")
            tg_alert(f"outappr:{p['id']}", f"📝 Аутрич бекіту керек (@{p.get('username')})\nПост: «{p['text'][:180]}»\nБіздің коммент: {c}",
                     markup=_approval_markup(aid))
            break
        try:
            pid = publish(c, reply_to=p["id"])
            o["n"] += 1; o["last"] = now; o["authors"][p.get("username")] = now
            o["comments"] = (o["comments"] + [c])[-20:]
            _shared_outreach_mark(p["id"], p.get("username"))
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, pid, "commented")
            print(json.dumps({"outreach_comment": pid, "to": p.get("username"), "kw": kw, "text": c}, ensure_ascii=False))
        except PublishSkipped:
            o["last"] = now                        # DRY_RUN: keep the normal outreach pace
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, "", "dry_run")
        except Exception as e:
            _lead_save(p, kw, 1, lang, v.get("service", ""), c, "", "error")
            print(json.dumps({"outreach_error": str(e)[:200], "post": p["id"]}))
        break
    o["posts"] = o["posts"][-500:]
    o["authors"] = dict(list(o["authors"].items())[-300:])
    save_state(s)

# --- scout mode: draft-only comments on foreign threads from the watchlist ---
SCOUT_MAX_TARGETS = int(os.environ.get("SCOUT_MAX_TARGETS", "20"))
SCOUT_MAX_PER_DAY = int(os.environ.get("SCOUT_MAX_PER_DAY", "5"))  # hard cap / account / day
SCOUT_WINDOW = (10, 22)  # Almaty, same as cmd_outreach; never at night
SCOUT_DRAFT_ONLY = True  # NOT env-overridable: scout never calls publish()


def load_scout_targets():
    """Watchlist of foreign Threads accounts to scout: scout/watchlist.md
    (one @handle per line, '#' = comment) plus the brief's section-2 watchlist.
    Bare @mentions in prose are NOT targets. Own handles are excluded.
    [] when no watchlist exists."""
    handles = set()
    scout_dir = os.path.join(CODE_DIR, "scout")
    try:
        with open(os.path.join(scout_dir, "watchlist.md"), encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                handles.update(m.group(1).lower()
                               for m in re.finditer(r"@([A-Za-z0-9._]{2,30})", s))
    except Exception:
        pass
    try:
        for h in (scout_brief.load_scout_brief().get("watchlist") or []):
            handles.add(h.lower())
    except Exception:
        pass
    own = set(accounts.PROFILES.keys()) | {MY_USERNAME}
    return sorted(h for h in handles if h not in own)[:SCOUT_MAX_TARGETS]


def cmd_scout(dry=False):
    """Draft-only foreign-thread scouting. NEVER publishes: every draft goes to
    the approvals table (owner approves in Telegram/admin; flush_approvals()
    sends it on the next reply run). One draft per run; max 5/day/account;
    max 1 draft per author per 7 days; discussion-only (no selling, no price,
    no CTA); quality_gate hard check before queueing.
    Only sees what study_tick already collected into market_posts — no new
    fetch path, no new API calls."""
    nowd = datetime.datetime.now(ALMATY)
    if not (SCOUT_WINDOW[0] <= nowd.hour < SCOUT_WINDOW[1]):
        return {"scout": "outside 10:00-22:00"}
    if not keyword_search_available() and _once("kw_off_scout:" + nowd.date().isoformat(), 20 * 3600):
        # K3: market_posts now comes only from competitor profiles
        # (competitor_study via profile_posts), not keyword search.
        log_event("warn", "scout", "keyword_search өшірулі: scout тек бәсекелес профильдерінен (profile_posts) оқиды — scout/app-review-keyword-search.md")
    targets = load_scout_targets()
    if not targets:
        return {"scout": "no watchlist (scout/watchlist.md)"}
    s = load_state(); now = time.time(); day = nowd.date().isoformat()
    o = s.setdefault("scout", {"day": day, "n": 0, "authors": {}, "drafted": []})
    if o.get("day") != day:
        # New day: reset only the counter. Authors stay blocked for 7 days and
        # drafted posts are never re-drafted — the old code wiped both here,
        # so "max 1 draft per author per 7 days" only worked within one day.
        cutoff = now - 7 * 86400
        o["authors"] = {a: ts for a, ts in (o.get("authors") or {}).items() if ts and ts >= cutoff}
        o["day"] = day
        o["n"] = 0
    if o["n"] >= SCOUT_MAX_PER_DAY:
        return {"scout": "daily cap reached", "n": o["n"]}
    ph = ",".join("?" * len(targets))
    rows = db_rows(
        f"SELECT id, username, text, permalink FROM market_posts "
        f"WHERE username IN ({ph}) AND ts>? AND COALESCE(source,'')<>'manual' "
        f"ORDER BY ts DESC LIMIT 20",
        tuple(targets) + (int(now) - 48 * 3600,))
    for pid, author, text, link in rows:
        if pid in o.get("drafted", []) or now - o["authors"].get(author, 0) < 7 * 86400:
            continue
        if any(m in (text or "").lower() for m in AD_MARKERS):
            continue
        ask = (
            f"Мына бөгде Threads постына (@{author}) 1 пайдалы комментарий жаз: "
            f"1-2 қысқа сөйлем, 6-28 сөз, автордың нақты қиындығына 1 нақты кеңес. "
            f"Баға, телефон, сілтеме, хэштег, шақыру (CTA), «біз жасап береміз» ЖОҚ — "
            f"тек пайда, сату емес. ИИ/бот/ChatGPT деген сөз ЖОҚ. "
            f"Автордың тілінде жаз (қазақша/орысша). Тек комментарий мәтінін қайтар, "
            f"пост бізге қатысы жоқ болса тек SKIP деп жаз.\n\nПост: «{(text or '')[:500]}»")
        c = claude(system_prompt(), ask, 320, priority="normal") or "SKIP"
        c = guard(reviewed(c, f"scout: @{author} постына черновик"), "reply")
        c = (c or "").replace("[OWNER]", "").strip().strip("«»\"")
        if not c or c.upper() == "SKIP":
            continue
        # Hard gates before anything is queued: quality gate, no price, no ads.
        if (qg.hard_problems(c, "reply", MY_USERNAME, getattr(accounts, "PROFILES", {}))
                or PRICE_ASK.search(c) or OUT_BANNED.search(c)
                or any(m in c.lower() for m in AD_MARKERS)):
            log_event("warn", "scout", f"@{author} черновик сүзгіден өтпеді: {c[:120]}")
            continue
        if dry:
            return {"scout": "dry", "to": author, "post": pid, "draft": c}
        aid = db_insert(
            "INSERT INTO approvals(ts, comment_id, post_id, username, comment, answer, reason) "
            "VALUES(?,?,?,?,?,?,?)",
            (int(now), pid, pid, author, (text or "")[:500], c, "scout черновик: чужой тред"))
        tg_alert(f"scout:{pid}",
                 f"🔭 Scout черновик (@{author})\nПост: «{(text or '')[:180]}»\n"
                 f"Черновик: {c[:300]}", markup=_approval_markup(aid))
        o["n"] += 1; o["authors"][author] = now
        o["drafted"] = (o.get("drafted", []) + [pid])[-100:]
        save_state(s)
        return {"scout": "drafted", "to": author, "post": pid, "approval_id": aid, "n": o["n"]}
    return {"scout": "no fresh target posts (market_posts, 48h)"}


def cmd_stats(full=None):
    """Pull likes/replies/reposts/shares of own posts into the database (used for few-shot and planning).

    B7: the light pass (every 3h from server.py) measures only the last 30
    posts / 30 days. Once a day the FULL pass runs instead: up to 100 posts
    over 45 days, re-measuring anything not measured in the last 24h — so
    old posts get their final numbers, and a post crossing day 7 gets its
    final measurement (logged as stats_final), instead of the sample ageing
    out silently."""
    today = datetime.datetime.now(ALMATY).date().isoformat()
    if full is None:
        full = kv_get("stats_full_day") != today
    if full:
        kv_set("stats_full_day", today)
    window = 45 if full else 30
    try:
        posts = g("me/threads", fields="id,text,timestamp", limit=100 if full else 30).get("data", [])
    except Exception as e:
        print(json.dumps({"stats_error": str(e)[:160]})); return
    known = {r[0]: r[1] for r in db_rows("SELECT id, stats_ts FROM posts")}
    n = 0; n_final = 0; now = int(time.time())
    try:
        mark_deleted(posts)
    except Exception as e:
        log_event("warn", "deleted", str(e)[:200])
    for p in posts:
        try:
            ts = int(datetime.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
        except Exception:
            ts = now
        if p["id"] not in known:
            db_exec("INSERT OR IGNORE INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)", (p["id"], ts, "", "", p.get("text") or ""))
            known[p["id"]] = 0
        if now - ts > window * 86400:
            continue
        if full:
            if known[p["id"]] and now - known[p["id"]] < 24 * 3600:
                continue  # measured within a day: the full pass is daily, not hourly
        elif now - known[p["id"]] < 3 * 3600:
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
            db_exec("UPDATE posts SET views=?, likes=?, replies=?, reposts=?, quotes=?, shares=COALESCE(?,shares), shares_known=?, stats_ts=? WHERE id=?",
                    (st.get("views", 0), st.get("likes", 0), st.get("replies", 0), st.get("reposts", 0), st.get("quotes", 0), st.get("shares"), int("shares" in st), now, p["id"]))
            n += 1
            if full and 7 * 86400 <= now - ts < 8 * 86400:
                n_final += 1  # final measurement: numbers after day 7 barely move
    if n_final:
        log_event("info", "stats", f"финальный замер (7-й день): {n_final} пост")
    if n:
        print(json.dumps({"stats_updated": n, "full": full, "final_day7": n_final}))

def mark_deleted(posts):
    """A post we published that is gone from me/threads (inside the returned time window) was deleted by the owner -> antiexample."""
    ts = [_ts_of(p) for p in posts if _ts_of(p)]
    if len(ts) < 3:
        return 0
    ids = {p["id"] for p in posts}; lo = min(ts); now = int(time.time()); n = 0
    for pid, text, kind in db_rows("SELECT id, text, kind FROM posts WHERE ts>=? AND ts<? AND COALESCE(deleted,0)=0", (lo, now - 1800)):
        if pid in ids or not (text or "").strip():
            continue
        try:
            g(pid, fields="id")                       # still there (just not in the list): not deleted
            continue
        except RuntimeError as e:
            if not re.search(r"Threads 404|does not exist|Unsupported get request|nonexist", str(e), re.I):
                continue
        db_exec("UPDATE posts SET deleted=1 WHERE id=?", (pid,))
        if kb_add("anti", f"[пост, {kind or 'пост'}; иесі өшірді] {text[:600]}", "deleted by owner", 1.5):
            n += 1
    if n:
        log_event("info", "deleted", f"{n} пост иесі өшірген, «ОСЫЛАЙ ЖАЗБА» тізіміне қосылды")
    return n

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
    hk_stats = hook_learnings_block(21)
    prompt = (
        "Төменде Threads-тегі соңғы посттарым және олардың статистикасы (көріліс, лайк, жауап):\n"
        + json.dumps(rows, ensure_ascii=False, indent=1)
        + ("\n\n" + hk_stats if hk_stats else "")
        + "\n\nҚазіргі сабақтар тізімі:\n" + (old or "(жоқ)") + insights_block(12)
        + "\n\nТолық талдау жаса: қай тақырып, ұзындық, мәнер, уақыт көбірек жауап пен лайк жинады; қай посттар ИИ сияқты көрінді; "
        "қазақ тілі қай жерде әлсіз болды. Содан кейін жаңартылған сабақтар тізімін жаз: 8-15 қысқа нақты ереже, қазақша, "
        "тек '- ' деп басталатын жолдар. Ескі жақсы ережелерді сақта, қайшы келетінін түзет."
    )
    new = claude("Сен әлеуметтік желі аналитигі және қазақ тілінің маманысың.", prompt, 1500)
    if new and new.strip().startswith("-"):
        with open(LESSONS_FILE, "w", encoding="utf-8") as f:
            f.write(new.strip() + "\n")
    print(json.dumps({"learned": bool(new), "posts_analyzed": len(rows), "lessons": new}, ensure_ascii=False))

def cmd_refresh():
    r = requests.get("https://graph.threads.net/refresh_access_token",
                     params={"grant_type": "th_refresh_token", "access_token": token()}, timeout=30)
    r.raise_for_status()
    j = r.json()
    _save_token(j["access_token"], j.get("expires_in", 0))
    print(json.dumps({"refreshed": True, "expires_in_days": round(j.get("expires_in", 0) / 86400)}))

# ======================================================================
# v3: owner alerts, token upkeep, knowledge base, market study, images
# ======================================================================

PRICE_ASK = re.compile(r"(баға|бағас|прайс|қанша|цена|стоим|сколько\s*(?:сто[ия]т|выйдет|будет|керек|теңге|тг)|почем|почём|тапсырыс|заказ)", re.I)

def kv_get(k, default=None):
    r = db_rows("SELECT v FROM kv WHERE k=?", (k,))
    if not r:
        return default
    try:
        return json.loads(r[0][0])
    except Exception:
        return default

def kv_set(k, v):
    db_exec("INSERT OR REPLACE INTO kv(k, v) VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))


def kv_claim_once(key, value):
    """Atomically claim `key` (first writer wins across processes); True if this call claimed it.
    Single-statement INSERT OR IGNORE on the PRIMARY KEY is the arbiter — two
    concurrent workers/processes can never both get True. Used for
    cross-process single-flight guards (slot claims, scout-day claims)."""
    try:
        c = db()
        with c:
            cur = c.execute("INSERT OR IGNORE INTO kv(k, v) VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))
            ok = cur.rowcount == 1
        c.close()
        return ok
    except Exception:
        return False


def kv_release(key):
    """Drop a claim created by kv_claim_once (lets a later retry claim it again)."""
    db_exec("DELETE FROM kv WHERE k=?", (key,))

def public_base():
    d = os.environ.get("PUBLIC_URL") or os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
    if d and not d.startswith("http"):
        d = "https://" + d
    return d.rstrip("/")

def admin_url():
    return public_base()

def _once(key, ttl):
    """True (and remembered) if `key` did not fire within `ttl` seconds."""
    now = int(time.time())
    r = db_rows("SELECT ts FROM alerts WHERE key=?", (key,))
    if r and now - (r[0][0] or 0) < ttl:
        return False
    db_exec("INSERT OR REPLACE INTO alerts(key, ts) VALUES(?,?)", (key, now))
    return True

# ---------------- 2. owner alerts in Telegram ----------------

def tg_admin_ids():
    raw = ",".join(filter(None, [os.environ.get("TG_CHAT_ID", ""), os.environ.get("TG_ADMIN_IDS", "")]))
    out = []
    for part in re.split(r"[\s,;]+", raw):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out

def tg_enabled():
    return bool(os.environ.get("TG_BOT_TOKEN", "").strip() and tg_admin_ids())

def _approval_markup(row_id):
    if not row_id:
        return None
    rows = [[
        {"text": "✅ Жіберу", "callback_data": f"appr:ok:{ACCOUNT}:{row_id}", "style": "success"},
        {"text": "❌ Өткізу", "callback_data": f"appr:no:{ACCOUNT}:{row_id}", "style": "danger"},
    ]]
    url = admin_url()
    if url.startswith("https://"):
        rows.append([
            {"text": "📱 Админка", "web_app": {"url": url}, "style": "primary"},
            {"text": "🏢 3D Офис", "web_app": {"url": url + "/office"}},
        ])
    return {"inline_keyboard": rows}

def tg_alert(key, text, ttl=10 ** 9, markup=None, *, wait=False):
    """Short Kazakh note to all owners/admins. One message per event key; no-op without TG_BOT_TOKEN/TG_CHAT_ID."""
    if not tg_enabled() or not _once("tg:" + key, ttl):
        return False
    def send():
        delivered = False
        tok = os.environ["TG_BOT_TOKEN"].strip()
        for cid in tg_admin_ids():
            try:
                payload = {"chat_id": cid, "text": f"[{ACCOUNT}] {text}"[:3500],
                           "disable_web_page_preview": "true"}
                if markup:
                    payload["reply_markup"] = json.dumps(markup, ensure_ascii=False)
                r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                                  data=payload, timeout=10)
                if r.ok and r.json().get("ok") is True:
                    delivered = True
                else:
                    print(json.dumps({"tg_error": r.status_code, "chat_id": cid}), file=sys.__stdout__, flush=True)
            except Exception as e:
                print(json.dumps({"tg_error": type(e).__name__, "chat_id": cid}), file=sys.__stdout__, flush=True)
        return delivered
    if wait:
        if send():
            return True
        # A failed CRM delivery is eligible again on the next scan.
        db_exec("DELETE FROM alerts WHERE key=?", ("tg:" + key,))
        return False
    threading.Thread(target=send, daemon=True).start()
    return True

# ---------------- 1. long-lived token: exchange + auto refresh ----------------

TOKEN_META = os.path.join(BASE, f"token_meta_{ACCOUNT}.json")

def _tok_fp(t):
    return hashlib.sha256(t.strip().encode()).hexdigest()[:12]

def token_meta():
    try:
        with open(TOKEN_META, encoding="utf-8") as f:
            m = json.load(f)
    except Exception:
        m = {}
    try:
        fp = _tok_fp(token())
    except Exception:
        return m
    if m.get("fp") != fp:                      # a new token came from Railway (THREADS_TOKEN): start over
        m = {"fp": fp, "obtained": int(time.time()), "long": None}
    return m

def _save_meta(m):
    tmp = TOKEN_META + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f)
    os.replace(tmp, TOKEN_META)

def _save_token(new, expires_in=0, long=True):
    tmp = TOKEN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new.strip())
    os.chmod(tmp, 0o600); os.replace(tmp, TOKEN_FILE)
    now = int(time.time())
    m = {"fp": _tok_fp(new), "obtained": now, "long": long, "expires": now + int(expires_in) if expires_in else 0, "checked": now}
    _save_meta(m)
    return m

def _tok_call(url, params):
    try:
        r = requests.get(url, params=params, timeout=30)
    except Exception as e:
        return None, type(e).__name__
    if not r.ok:
        return None, f"{r.status_code}: {_mask(r.text[:200])}"
    try:
        return r.json(), ""
    except Exception:
        return None, "bad json"

def token_maint():
    """Hourly. Only with THREADS_APP_SECRET: short token -> 60-day token, then refresh after ~45 days."""
    secret = os.environ.get("THREADS_APP_SECRET", "").strip()
    m = token_meta(); now = int(time.time()); out = {}
    if secret:
        if m.get("long") is not True and now - m.get("ex_try", 0) > 6 * 3600:
            m["ex_try"] = now
            j, err = _tok_call("https://graph.threads.net/access_token",
                               {"grant_type": "th_exchange_token", "client_secret": secret, "access_token": token()})
            if j and j.get("access_token"):
                m = _save_token(j["access_token"], j.get("expires_in", 0)); out["exchanged"] = True
                log_event("info", "token", f"ұзақ мерзімді токенге ауыстырылды ({round(j.get('expires_in', 0) / 86400)} күн)")
            else:                                  # probably already long-lived: a refresh tells us its expiry
                j2, err2 = _tok_call("https://graph.threads.net/refresh_access_token",
                                     {"grant_type": "th_refresh_token", "access_token": token()})
                if j2 and j2.get("access_token"):
                    m = _save_token(j2["access_token"], j2.get("expires_in", 0)); out["refreshed"] = True
                    log_event("info", "token", f"токен ұзақ мерзімді, жаңартылды ({round(j2.get('expires_in', 0) / 86400)} күн)")
                else:
                    m["err"] = (err or err2 or "")[:200]; m["ex_try"] = now
                    if m.get("err_logged") != m["err"][:60]:
                        log_event("warn", "token", f"токенді ауыстыру болмады: {m['err']}"); m["err_logged"] = m["err"][:60]
        elif m.get("long") and now - m.get("rf_try", 0) > 6 * 3600 and (
                now - m.get("obtained", now) > 45 * 86400 or (m.get("expires") and m["expires"] - now < 15 * 86400)):
            m["rf_try"] = now
            j, err = _tok_call("https://graph.threads.net/refresh_access_token",
                               {"grant_type": "th_refresh_token", "access_token": token()})
            if j and j.get("access_token"):
                m = _save_token(j["access_token"], j.get("expires_in", 0)); out["refreshed"] = True
                log_event("info", "token", f"токен автоматты жаңартылды ({round(j.get('expires_in', 0) / 86400)} күн)")
            else:
                m["err"] = err[:200]; log_event("warn", "token", f"токенді жаңарту болмады: {err}")
    m["checked"] = now
    if m.get("expires"):
        left = (m["expires"] - now) / 86400; out["days_left"] = round(left, 1)
        if left < 7:
            if _once("tokwarn", 20 * 3600):
                log_event("warn", "token", f"токен мерзімі {left:.0f} күннен кейін бітеді")
            tg_alert("tokexp", f"⏳ Threads токенінің мерзімі {left:.0f} күннен кейін бітеді. Жаңа токен керек болуы мүмкін (Railway → THREADS_TOKEN).", ttl=20 * 3600)
    _save_meta(m)
    out["secret"] = bool(secret)
    return out

def token_audit(force=False):
    """Startup/periodic check of token validity and capabilities; stores token_caps in kv."""
    last = kv_get("token_caps") or {}
    if not isinstance(last, dict):
        last = {}
    if not force and last.get("ts") and time.time() - last["ts"] < 6 * 3600:
        return "cached"
    try:
        tok = token()
    except Exception:
        tok = ""
    if not tok:
        caps = {"ok": False, "ts": int(time.time()), "error": "missing token"}
        kv_set("token_caps", caps)
        log_event("error", "token", "token_audit: TOKEN бос немесе жоқ")
        return "missing"
    try:
        r = requests.get(f"{GRAPH}/me", params={"fields": "id,username", "access_token": tok}, timeout=15)
        if r.status_code == 200:
            d = r.json()
            caps = {"ok": True, "ts": int(time.time()), "id": d.get("id"), "username": d.get("username"),
                    "secret": bool(os.environ.get("THREADS_APP_SECRET", "").strip()),
                    "username_match": (d.get("username") or "").lstrip("@").lower() == MY_USERNAME.lower()}
            kv_set("token_caps", caps)
            return f"ok @{d.get('username')}"
        err = r.text[:200]
        caps = {"ok": False, "ts": int(time.time()), "code": r.status_code, "error": err}
        kv_set("token_caps", caps)
        log_event("error", "auth", f"token_audit HTTP {r.status_code}: {err}")
        return f"err:{r.status_code}"
    except Exception as e:
        return f"exc:{e}"

# ---------------- shared keyword_search budget (≈500 / 7 days per user) ----------------

def kw_caps():
    total = int(os.environ.get("KW_DAY_MAX", "60"))
    st = int(os.environ.get("KW_STUDY", str(round(total * 0.59))))   # effort split 50% trends / 35% clients (+15% posting, no search)
    return {"total": total, "study": st, "outreach": int(os.environ.get("KW_OUTREACH", str(total - st))),
            "week": int(os.environ.get("KW_WEEK_MAX", "450"))}

def kw_take(who):
    caps = kw_caps(); today = datetime.datetime.now(ALMATY).date()
    day = today.isoformat(); wk = (today - datetime.timedelta(days=6)).isoformat()
    try:
        c = db()
        with c:
            used = dict(c.execute("SELECT who, n FROM kw_budget WHERE day=?", (day,)).fetchall())
            week = c.execute("SELECT COALESCE(SUM(n),0) FROM kw_budget WHERE day>=?", (wk,)).fetchone()[0]
            ok = not (sum(used.values()) >= caps["total"] or used.get(who, 0) >= caps.get(who, caps["total"]) or week >= caps["week"])
            if ok:
                c.execute("INSERT INTO kw_budget(day, who, n) VALUES(?,?,1) ON CONFLICT(day, who) DO UPDATE SET n=n+1", (day, who))
        c.close()
        return ok
    except Exception as e:
        print(json.dumps({"kw_budget_error": str(e)[:120]}), file=sys.__stdout__, flush=True)
        return False

# ---------------- 4. knowledge base ("brain") ----------------

KB_KINDS = {"faq": "сұрақ-жауап", "price": "баға", "fact": "дерек", "example_post": "үлгі пост", "example_reply": "үлгі жауап",
            "insight": "инсайт", "trend": "тренд", "case": "кейс / нәтиже", "anti": "осылай жазба"}
_STOP = set("және немесе үшін бұл осы сол мен сен біз сіз деп деген сияқты керек болса бар жоқ the and for что это как для или все так "
            "его она они мне тебе тоже уже".split())

def _toks(t):
    return [w[:6] for w in re.findall(r"[0-9a-zа-яёәғқңөұүһі]{3,}", (t or "").lower()) if w not in _STOP]

def kb_add(kind, text, source="", weight=1.0):
    text = (text or "").strip()
    if len(text) < 6 or kind not in KB_KINDS or db_rows("SELECT 1 FROM knowledge WHERE text=?", (text[:1500],)):
        return False
    db_exec("INSERT INTO knowledge(ts, kind, text, source, weight, active) VALUES(?,?,?,?,?,1)",
            (int(time.time()), kind, text[:1500], source[:80], float(weight)))
    return True

def kb_search(query, n=8, kinds=None):
    """Plain-Python BM25 over active entries (6-letter stems, good enough for Kazakh/Russian endings)."""
    sql = "SELECT id, kind, text, source, weight, ts FROM knowledge WHERE active=1"
    if kinds:
        sql += " AND kind IN (" + ",".join("?" * len(kinds)) + ")"
    rows = db_rows(sql, tuple(kinds or ()))
    if not rows:
        return []
    docs = [(r, _toks(r[2])) for r in rows]
    N = len(docs); avg = (sum(len(d) for _, d in docs) / N) or 1
    df = {}
    for _, d in docs:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    q = set(_toks(query)); now = time.time(); price_q = bool(PRICE_ASK.search(query or ""))
    scored = []
    for r, d in docs:
        tf = {}
        for w in d:
            tf[w] = tf.get(w, 0) + 1
        sc = 0.0
        for w in q:
            if w in tf:
                idf = math.log(1 + (N - df[w] + .5) / (df[w] + .5))
                sc += idf * tf[w] * 2.2 / (tf[w] + 1.2 * (.25 + .75 * len(d) / avg))
        sc *= (r[4] or 1)
        if r[1] in ("insight", "trend", "case") and sc > 0:
            sc += 0.5 if now - (r[5] or 0) < 14 * 86400 else 0.1
        if r[1] == "price" and price_q:
            sc += 1.5
        scored.append((sc, r))
    scored.sort(key=lambda x: -x[0])
    return [r for sc, r in scored[:n] if sc > 0]

def knowledge_block(query, n=8, kinds=None):
    try:
        rows = kb_search(query, n, kinds)
    except Exception:
        rows = []
    if not rows:
        return ""
    return ("\n\nБІЛІМ ҚОРЫНАН (осы тақырыпқа/сұраққа қатысты: баға мен дерек тек осыдан, дәл осылай; үлгі посттарды көшірме, тек мәнерін ал):\n"
            + "\n".join(f"- [{KB_KINDS.get(r[1], r[1])}] {r[2][:320]}" for r in rows) + "\n")

def insights_block(n=6):
    rows = db_rows("SELECT text FROM knowledge WHERE active=1 AND kind IN ('insight','trend') "
                   "ORDER BY weight + ts / 604800.0 DESC LIMIT ?", (n,))
    if not rows:
        return ""
    return ("\n\nНАРЫҚТЫ ЗЕРТТЕУДЕН ИНСАЙТТАР (ұқсас аккаунттардың топ-посттары мен біздің статистикадан; осыларды ескер):\n"
            + "\n".join("- " + r[0][:280] for r in rows) + "\n")

def hook_learnings_block(days=14):
    """Rank recent own posts by share+reply engagement per view so the prompt sees what hooks actually earn distribution."""
    cutoff = int(time.time()) - days * 86400
    rows = db_rows(
        "SELECT id, kind, text, views, likes, replies, reposts, shares FROM posts "
        "WHERE COALESCE(deleted,0)=0 AND ts>? AND views>=30 ORDER BY ts DESC LIMIT 30",
        (cutoff,),
    )
    if len(rows) < 4:
        rows = db_rows(
            "SELECT id, kind, text, views, likes, replies, reposts, shares FROM posts "
            "WHERE COALESCE(deleted,0)=0 AND ts>? AND views>=1 ORDER BY ts DESC LIMIT 30",
            (cutoff,),
        )
    scored = []
    for pid, kind, txt, vw, lk, rp, rep, sh in rows:
        first_line = next((ln.strip() for ln in (txt or "").splitlines() if ln.strip()), "")
        if not first_line:
            continue
        v = max(1, vw or 0)
        sh_n, rp_n, rep_n, lk_n = (sh or 0), (rp or 0), (rep or 0), (lk or 0)
        rate = (sh_n * 4.0 + rp_n * 3.0 + rep_n * 2.0 + lk_n) / v
        sh_pct = 100.0 * sh_n / v
        hook = first_line[:100]
        scored.append((rate, sh_pct, sh_n, rp_n, v, kind or "-", hook))
    if len(scored) < 2:
        return ""
    scored.sort(key=lambda r: (r[0], r[2], r[3]), reverse=True)
    top3 = scored[:3]
    weak = sorted(scored, key=lambda r: (r[2], r[0]))[:2]
    lines = ["SHARES/VIEWS ХУК ТЕЛЕМЕТРИЯСЫ (қай бірінші жол алгоритмге көбірек өтті):"]
    for rate, sh_pct, sh_n, rp_n, v, kind, hook in top3:
        lines.append(f"- Үздік [{kind} · {v} көрілім, {sh_n} жіберу ({sh_pct:.1f}%), {rp_n} жауап]: «{hook}»")
    for rate, sh_pct, sh_n, rp_n, v, kind, hook in weak:
        if hook and hook not in [x[6] for x in top3]:
            lines.append(f"- Әлсіз [{kind} · {v} көрілім, {sh_n} жіберу]: «{hook}» (мұндай бастауды қайталама)")
    return "\n".join(lines)

def recs_and_db_block(query="", n_mk=6, n_comments=5):
    """Synthesize checked recommendations (market_posts, study summaries), top performing own posts, and live audience questions."""
    parts = []
    cutoff = int(time.time()) - 21 * 86400
    st_rows = db_rows("SELECT summary FROM study WHERE status='done' AND COALESCE(summary,'')<>'' ORDER BY ts DESC LIMIT 3")
    if st_rows:
        parts.append("ТЕКСЕРІЛГЕН ЗЕРТТЕУ ҚОРЫТЫНДЫСЫ:\n" + "\n".join(f"- {s[0][:240].replace(chr(10), ' ')}" for s in st_rows))
    mk = db_rows("SELECT username, query, text, likes, replies FROM market_posts WHERE ts>? AND length(text)>30 "
                 "ORDER BY (likes + 3*replies + 2*reposts) DESC, ts DESC LIMIT ?", (cutoff, n_mk))
    if mk:
        parts.append("РЕКОМЕНДАЦИЯ / НАРЫҚТАҒЫ ТОП ПОСТТАР:\n" + "\n".join(
            f"- [@{u or '?'} · {q or '-'} · {lk or 0}♥/{rp or 0}💬] {(t or '')[:220].replace(chr(10), ' ')}" for u, q, t, lk, rp in mk
        ))
    tp = top_posts(4)
    if tp:
        parts.append("БІЗДІҢ ЕҢ ӨТІМДІ ПОСТТАР:\n" + "\n".join(
            f"- [{k or '-'} · {lk or 0}♥/{rp or 0}💬] {(t or '')[:200].replace(chr(10), ' ')}" for t, k, lk, rp, rep, sh, vw in tp
        ))
    aud = db_rows("SELECT comment FROM replies WHERE ts>? AND length(comment)>10 ORDER BY ts DESC LIMIT ?", (cutoff, n_comments))
    leads = db_rows("SELECT service, text FROM leads WHERE ts>? AND relevant=1 ORDER BY ts DESC LIMIT 4", (cutoff,))
    q_lines = [f"- Пікір: {(c or '')[:160].replace(chr(10), ' ')}" for (c,) in aud]
    q_lines += [f"- Сұраныс ({sv or 'қызмет'}): {(tx or '')[:160].replace(chr(10), ' ')}" for sv, tx in leads]
    if q_lines:
        parts.append("АУДИТОРИЯНЫҢ НАҚТЫ СҰРАҚТАРЫ МЕН АУЫРҒАН ЖЕРІ:\n" + "\n".join(q_lines[:6]))
    wa_rows = db_rows("SELECT COALESCE(NULLIF(source,''),'тікелей') s, COUNT(*) n FROM clicks WHERE ts>? "
                      "GROUP BY 1 ORDER BY n DESC LIMIT 5", (int(time.time()) - 14 * 86400,))
    if wa_rows:
        parts.append("WHATSAPP КОНВЕРСИЯСЫ (соңғы 14 күн, қай бөлімнен көп өтеді):\n"
                     + "\n".join(f"- {s}: {n} рет басылды" for s, n in wa_rows))
    if db_rows("SELECT 1 FROM posts WHERE kind != '' LIMIT 1"):
        parts.append("БІЗДІҢ ПОСТ ФОРМАТТАРЫНЫҢ НӘТИЖЕСІ:\n" + _perf_summary()[:400])
    hk_tele = hook_learnings_block(14)
    if hk_tele:
        parts.append(hk_tele)
    shared_ctx = evolve.shared_wins_block(BASE, exclude_account=MY_USERNAME, limit=3)
    if shared_ctx:
        parts.append(shared_ctx.strip())
    if not parts:
        return ""
    return ("\n\nТЕКСЕРІЛГЕН РЕКОМЕНДАЦИЯЛАР МЕН ЖИНАЛҒАН БАЗА (солардан идея, ауырған жер мен нақты деталь ал; сөзбе-сөз көшірме):\n"
            + "\n\n".join(parts) + "\n")

def competitor_examples():
    out = [r[0] for r in db_rows("SELECT text FROM knowledge WHERE active=1 AND kind='example_post' AND source LIKE 'competitor%' "
                                 "ORDER BY weight DESC, ts DESC LIMIT 12")]
    out = random.sample(out, min(4, len(out)))
    mk = db_rows("SELECT username, text, likes FROM market_posts WHERE ts>? AND length(text)>40 "
                 "ORDER BY (likes + 3*replies + 2*reposts) DESC, rank ASC LIMIT 20", (int(time.time()) - 21 * 86400,))
    for u, t, lk in random.sample(mk, min(4, len(mk))):
        out.append(f"[@{u}{f', {lk} лайк' if lk else ', топта'}] {t[:380]}")
    return out or COMPETITOR_TOP

SEED_VER = 6

def kb_seed(force=False):
    """First start & schema upgrades: seed business facts, NotebookLM grounded corpus, competitor library, top posts, and approved replies."""
    cur_ver = int(kv_get("kb_seed_ver", 0) or 0)
    if cur_ver >= SEED_VER and not force:
        return {"seed": "already", "ver": cur_ver}
    n = 0; section = ""; now_ts = int(time.time())
    if is_biz():
        try:
            n += knowledge_hub.seed_notebooks_to_db(MY_USERNAME, kb_add, base_dir=CODE_DIR)
        except Exception as e:
            log_event("warn", "kb_seed", f"notebook seed қатесі: {str(e)[:180]}")
        for line in read(BUSINESS_FILE).splitlines():
            l = line.strip()
            if l.startswith("#"):
                section = l.lstrip("# ").strip(); continue
            l = l.lstrip("-*• ").strip()
            if len(l) < 8:
                continue
            sec = section.lower()
            if "прайс" in sec and re.search(r"\d", l):
                n += kb_add("price", l, "business.md", 1.2)
            elif "қатаң" in sec:
                n += kb_add("fact", "Ереже: " + l, "business.md")
            else:
                n += kb_add("fact", l, "business.md", 1.1)
        faqs = PROFILE.get("faq_seed") or (
            ("Тапсырысты қалай беремін?", "WhatsApp арқылы: профильдегі (bio) сілтеме. Тапсырыс 15 минутта қабылданады, байланыс 24/7."),
            ("Сендер қашаннан бері жұмыс істейсіңдер?", "2016 жылдан бері нарықтамыз."),
            ("ChatGPT-мен жазасыңдар ма?", "Жұмыстарды ChatGPT немесе басқа AI арқылы дайын күйінде көшіріп бермейміз. Тапсырысты менеджер қабылдайды."),
            ("Стипендия ұтысына қалай қатысамын?", "Кез келген жұмысқа тапсырыс берген студент ай сайынғы 84 000 теңге ұтысқа қатысады, менеджер қатысу номерін жібереді, ай соңында тікелей эфирде рандомайзер."),
        )
        for qq, aa in faqs:
            n += kb_add("faq", f"С: {qq} Ж: {aa}", "business.md", 1.1)
    existing_ex = {r[0] for r in db_rows("SELECT text FROM knowledge WHERE kind='example_post'")}
    for c in COMPETITOR_TOP:
        if c not in existing_ex:
            n += kb_add("example_post", c, "competitor (seed)", 1.0)
            existing_ex.add(c)
    for comp_u, comp_note in (PROFILE.get("seed_competitors") or []):
        cu = (comp_u or "").strip().lstrip("@").lower()
        if cu and cu != MY_USERNAME.lower():
            db_exec("INSERT OR IGNORE INTO competitors(username, note, added) VALUES(?,?,?)", (cu, comp_note, now_ts))
    for t, k, lk, rp, rs, sh, vw in top_posts(10):
        ex_line = f"[біздің, {k or 'пост'}, {lk} лайк, {rp} жауап] {t[:600]}"
        if ex_line not in existing_ex:
            n += kb_add("example_post", ex_line, "our top post", 1.0)
    for c, a in db_rows("SELECT comment, answer FROM feedback WHERE rating>0 ORDER BY ts DESC LIMIT 30"):
        n += kb_add("example_reply", f"коммент: {c[:200]} → жауап: {a[:300]}", "owner 👍", 1.2)
    kv_set("kb_seeded", now_ts)
    kv_set("kb_seed_ver", SEED_VER)
    return {"seed": "done", "ver": SEED_VER, "added": n}

# ---------------- 6. market: similar accounts + keyword search ----------------

STUDY_KEYWORDS = PROFILE.get("study_keywords") or ["эссе", "курстық жұмыс", "дипломдық жұмыс", "сессия", "студенттер", "студент өмірі", "рубежка", "ҚМЖ",
                  "ғылыми мақала", "презентация жасау", "антиплагиат", "магистратура", "грант", "стипендия", "оқу кеңес",
                  "курсовая", "дипломная работа", "сессия студент", "студенческая жизнь", "реферат", "универ", "защита диплома",
                  "полезные сайты для студентов", "лайфхаки для учебы",
                  # trend / recommendation probes: formats and mechanics that get reach right now
                  "POV студент", "лайк бас", "лайк бассаң", "сессия мем", "студент мем", "ожидание реальность студент", "кім келіседі",
                  "общага", "жатақхана", "ҰБТ", "КазНУ", "ЕНУ", "универ мем", "студенттің бір күні", "дедлайн"]
_FIELDS_BASIC = "id,text,username,timestamp,permalink,media_type"
_FIELDS_EXT = _FIELDS_BASIC + ",like_count,reply_count,repost_count,quote_count"

def _ts_of(p):
    try:
        return int(datetime.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except Exception:
        return 0

def save_market(items, query, source, session):
    new = 0; now = int(time.time())
    for rank, p in enumerate(items or [], 1):
        if not p.get("id") or not (p.get("text") or "").strip() or p.get("username") == MY_USERNAME:
            continue
        if not db_rows("SELECT 1 FROM market_posts WHERE id=?", (p["id"],)):
            new += 1
        db_exec("INSERT OR REPLACE INTO market_posts(id, ts, posted_ts, username, text, permalink, likes, replies, reposts, quotes, query, source, rank, session) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], now, _ts_of(p), p.get("username") or "", p["text"][:1500], p.get("permalink") or "",
                 int(p.get("like_count") or 0), int(p.get("reply_count") or 0), int(p.get("repost_count") or 0),
                 int(p.get("quote_count") or 0), query[:80], source, rank, session))
    return new

def keyword_search_available():
    """K3: is keyword_search usable right now? False when Meta only returns
    our own posts (kv kw_scope == "own", fresh < 3 days — _kw_scope() detects
    this after 3+ searches) or when KEYWORD_SEARCH=0. Callers skip the search
    instead of burning API budget and Claude calls on empty results.
    There is deliberately NO permanent off-flag: after App Review grants
    Advanced Access, the next successful search flips kw_scope back to
    "public" by itself (see scout/app-review-keyword-search.md)."""
    if os.environ.get("KEYWORD_SEARCH", "1") != "1":
        return False
    try:
        if time.time() < float(kv_get("kw_search_403_until", 0) or 0):
            return False
        if kv_get("kw_scope") == "own" and time.time() - float(kv_get("kw_scope_ts", 0) or 0) < 3 * 86400:
            return False
    except Exception:
        pass
    return True


def market_search(q, search_type="TOP", session=""):
    """One keyword_search call (counted in the shared budget). Returns new posts saved, or None if no budget."""
    if time.time() < float(kv_get("kw_search_403_until", 0) or 0):
        return None
    if not kw_take("study"):
        return None
    mode = kv_get("kw_fields", "try")
    try:
        res = g("keyword_search", q=q, search_type=search_type, fields=_FIELDS_BASIC if mode == "basic" else _FIELDS_EXT).get("data", [])
        if mode == "try":
            kv_set("kw_fields", "ext")
    except RuntimeError as e:
        if _denied(e):
            kv_set("kw_search_403_until", int(time.time()) + 86400)
            raise
        if mode == "try" and ("field" in str(e).lower() or "#100" in str(e)):
            kv_set("kw_fields", "basic")          # public like counts are not available: rank in TOP is the signal
            if not kw_take("study"):
                return None
            res = g("keyword_search", q=q, search_type=search_type, fields=_FIELDS_BASIC).get("data", [])
        else:
            raise
    _kw_scope(res, q)
    return save_market(res, q, "search_" + search_type.lower(), session)

def _kw_scope(res, q):
    """Without Advanced Access to threads_keyword_search, Meta searches ONLY the token owner's own posts (or returns nothing).
    Remember it (kv kw_scope) and tell the owner once a day what to enable."""
    raw = len(res or []); own = sum(1 for p in res or [] if p.get("username") == MY_USERNAME)
    st = kv_get("kw_stat", {}) or {}
    if st.get("day") != datetime.datetime.now(ALMATY).date().isoformat():
        st = {"day": datetime.datetime.now(ALMATY).date().isoformat(), "calls": 0, "raw": 0, "own": 0}
    st["calls"] += 1; st["raw"] += raw; st["own"] += own
    kv_set("kw_stat", st)
    if raw > own:
        kv_set("kw_scope", "public"); kv_set("kw_scope_ts", int(time.time()))
    elif st["calls"] >= 3 and st["raw"] == st["own"]:
        kv_set("kw_scope", "own"); kv_set("kw_scope_ts", int(time.time()))
        if _once("kwscope:" + st["day"], 20 * 3600):
            log_event("warn", "study", f"keyword_search бөгде посттарды бермейді (бүгін {st['calls']} іздеу: {st['raw']} нәтиже, {st['own']} өзіміздікі). "
                      "Meta app-та threads_keyword_search рұқсатына Advanced Access керек (App Review). Әзірге оқу өз посттарымыз бен "
                      "комменттерден жасалады.")
    return raw - own

def _denied(e):
    t = str(e).lower()
    return any(x in t for x in ("403", "permission", "#10)", "#200", "not authorized", "does not have", "unsupported", "(#100)"))

def competitor_study(session, k=2):
    """profile_lookup / profile_posts for our similar accounts (retries every 12h or automatically when token changes)."""
    tok_fp = hashlib.md5(token().encode("utf-8")).hexdigest()[:12]
    if (kv_get("profile_api") == "denied" and kv_get("profile_api_tok") == tok_fp
            and time.time() - (kv_get("profile_api_ts", 0) or 0) < 12 * 3600):
        return 0
    comps = db_rows("SELECT username, COALESCE(note,'') FROM competitors ORDER BY RANDOM() LIMIT ?", (k,))
    new = 0
    for u, old_note in comps:
        try:
            res = g("profile_posts", username=u, fields=_FIELDS_BASIC).get("data", [])
            new += save_market(res[:25], "@" + u, "profile", session)
            try:
                info = g("profile_lookup", username=u, fields="username,name,biography,followers_count")
                bio = str(info.get("biography") or "").replace("\n", " ")[:120]
                fc = info.get("followers_count")
                note = f"{fc} жазылушы · {bio}".strip(" ·") if fc is not None else (bio or old_note)
                if note:
                    db_exec("UPDATE competitors SET note=? WHERE username=?", (note[:200], u))
            except Exception:
                pass
            kv_set("profile_api", "ok"); kv_set("profile_api_tok", tok_fp)
        except Exception as e:
            if _denied(e):
                kv_set("profile_api", "denied"); kv_set("profile_api_ts", int(time.time())); kv_set("profile_api_tok", tok_fp)
                log_event("warn", "study", "profile_posts рұқсаты жоқ (threads_profile_discovery), 12 сағаттан соң қайта тексеріледі: " + str(e)[:160])
                return new
    return new

# ---------------- 8. study hours: 3 sessions a day ----------------

SLOT_NAME = {8: "таңғы", 11: "түс алды", 14: "түскі", 17: "кешке қарай", 21: "кешкі"}

def study_hours():
    return [int(x) for x in os.environ.get("STUDY_HOURS", "11,19").split(",") if x.strip().isdigit()]

def study_slot(now):
    return now.hour if now.hour in study_hours() else None

def study_tick():
    """Called about every minute from the side thread. One session = small searches spread over the hour, then one analysis."""
    if os.environ.get("STUDY", "1") != "1" or not is_biz():
        return None
    now = datetime.datetime.now(ALMATY); ts = int(time.time()); day = now.date().isoformat(); h = study_slot(now)
    for sid, d, sl in db_rows("SELECT id, day, slot FROM study WHERE status='collecting' AND ts>?", (ts - 12 * 3600,)):
        if not (d == day and str(sl) == str(h)):
            return study_analyse(sid)                # hour is over (or restart): analyse what was collected
    if h is None:
        return None
    row = db_rows("SELECT id, status, queries, next_ts FROM study WHERE day=? AND slot=?", (day, str(h)))
    if not row:
        db_exec("INSERT INTO study(ts, day, slot, status, next_ts) VALUES(?,?,?,?,?)", (ts, day, str(h), "collecting", ts + random.randint(30, 240)))
        return {"study": "session opened", "slot": h}
    sid, status, queries, next_ts = row[0]
    if status != "collecting" or ts < (next_ts or 0):
        return None
    per = max(2, kw_caps()["study"] // max(1, len(study_hours())))
    own_only = kv_get("kw_scope") == "own" and time.time() - (kv_get("kw_scope_ts", 0) or 0) < 3 * 86400
    if now.minute >= 48 or queries >= per or (own_only and queries >= 1):
        return study_analyse(sid)                    # own-only search: 1 probe per session is enough, the rest of the budget is kept
    session = f"{day} {h}"
    got, stop = 0, False
    if queries == 0:
        got += competitor_study(session)
    kws = STUDY_KEYWORDS; i = int(kv_get("study_kw_i", 0) or 0); kv_set("study_kw_i", i + 1)
    search_off = not keyword_search_available()
    if search_off and _once("kw_off_study:" + day, 20 * 3600):
        # K3: no keyword search — study works off competitor profiles
        # (competitor_study above, profile_posts) and our own posts only.
        log_event("warn", "study", "keyword_search өшірулі (тек өз посттар / рұқсат жоқ): іздеу жасалмайды, тек бәсекелес профильдері — scout/app-review-keyword-search.md")
    try:
        r = None if search_off else market_search(kws[i % len(kws)], "RECENT" if i % 3 == 2 else "TOP", session)
        if r is None:
            stop = True
            if not search_off and _once("kwbudget:" + day, 20 * 3600):
                log_event("info", "study", "іздеу лимиті бүгінге бітті, зерттеу жиналғанмен талданады")
        else:
            got += r
    except Exception as e:
        stop = True
        if _once("kwerr:" + day, 20 * 3600):
            log_event("warn", "study", "keyword_search қатесі: " + str(e)[:200])
    left = max(1, per - queries - 1); remain = max(60, (48 - now.minute) * 60)
    db_exec("UPDATE study SET queries=?, collected=collected+?, next_ts=? WHERE id=?",
            (per if stop else queries + 1, got, ts + int(remain / left * random.uniform(.7, 1.1)), sid))
    return {"study": "step", "slot": h, "q": queries + 1, "new_posts": got}

def _hour_stats():
    rows = db_rows(f"SELECT ts, {SCORE} FROM posts WHERE ts>? AND stats_ts>0", (int(time.time()) - 30 * 86400,))
    by = {}
    for t, sc in rows:
        hh = datetime.datetime.fromtimestamp(t, ALMATY).hour
        b = f"{hh // 3 * 3:02d}-{hh // 3 * 3 + 3:02d}"
        by.setdefault(b, []).append(sc or 0)
    return ", ".join(f"{b}: {sum(v) / len(v):.1f} ({len(v)})" for b, v in sorted(by.items())) or "(дерек аз)"

def study_analyse(sid):
    row = db_rows("SELECT day, slot, collected, queries FROM study WHERE id=?", (sid,))
    if not row:
        return None
    day, slot, collected, queries = row[0]
    db_exec("UPDATE study SET status='analysing' WHERE id=?", (sid,))
    session = f"{day} {slot}"; name = SLOT_NAME.get(int(slot), f"{slot}:00")
    mk = db_rows("SELECT username, text, likes, replies, reposts, rank, source, query FROM market_posts WHERE session=? "
                 "ORDER BY (likes + 3*replies + 2*reposts) DESC, rank ASC LIMIT 45", (session,))
    if len(mk) < 8:
        mk += db_rows("SELECT username, text, likes, replies, reposts, rank, source, query FROM market_posts WHERE ts>? AND session!=? "
                      "ORDER BY (likes + 3*replies + 2*reposts) DESC, rank ASC LIMIT 20", (int(time.time()) - 7 * 86400, session))
    own_top = top_posts(6)
    own_low = db_rows(f"SELECT text, kind, likes, replies, shares, views FROM posts WHERE stats_ts>0 AND ts>? ORDER BY {SCORE} ASC LIMIT 4",
                      (int(time.time()) - 21 * 86400,))
    voice = db_rows("SELECT username, comment FROM replies WHERE ts>? AND length(comment)>3 ORDER BY ts DESC LIMIT 25", (int(time.time()) - 14 * 86400,))
    fallback = not mk
    if fallback and not collected:
        try:
            last_fb = float(kv_get("last_fallback_study_ts", 0) or 0)
            min_h = float(os.environ.get("STUDY_FALLBACK_MIN_HOURS", "24") or 24)
        except (TypeError, ValueError):
            last_fb, min_h = 0.0, 24.0
        if min_h > 0 and time.time() - last_fb < min_h * 3600:
            db_exec("UPDATE study SET status='done', summary=? WHERE id=?",
                    ("Жаңа нарық посты жоқ (жақында талданды).", sid))
            log_event("info", "study", f"{name} зерттеу өткізілді: жаңа нарық посты жоқ (жақында талданды)")
            return {"study": "skipped_recent_fallback", "slot": slot}
    if fallback or len(mk) < 6:                      # enrich small/empty market sample with our own live posts + seed competitor hooks
        own_all = db_rows(f"SELECT text, kind, likes, replies, reposts, shares, views FROM posts WHERE ts>? AND COALESCE(deleted,0)=0 "
                          f"ORDER BY {SCORE} DESC, views DESC LIMIT 16", (int(time.time()) - 21 * 86400,))
        if fallback and not own_all and not voice:
            db_exec("UPDATE study SET status='done', summary=? WHERE id=?", ("Бұл сессияда дерек жиналмады (іздеу лимиті не рұқсат жоқ).", sid))
            log_event("info", "study", f"{name} зерттеу: дерек жиналмады")
            return {"study": "nothing collected"}
        mk += [(MY_USERNAME, t, lk, rp, rs, 0, f"өзіміздің {k or 'пост'}, {vw or 0} көріліс", "өз пост") for t, k, lk, rp, rs, sh, vw in own_all]
        mk += [("бәсекелес", c, 0, 0, 0, 0, "белгілі топ-пост", "competitor") for c in COMPETITOR_TOP]
    old = [r[0] for r in db_rows("SELECT text FROM knowledge WHERE active=1 AND kind IN ('insight','trend') ORDER BY ts DESC LIMIT 25")]
    seen_tags = {}
    for row in mk:                                   # inline #tags / topics visible in the collected posts
        for tg in re.findall(r"#([\w-]{2,40})", row[1] or ""):
            tg = clean_tag(tg)
            if tg: seen_tags[tg] = seen_tags.get(tg, 0) + 1
    tag_line = ", ".join(f"{k} ({v})" for k, v in sorted(seen_tags.items(), key=lambda x: -x[1])[:15]) or "(посттарда тег көрінбеді)"
    mlines = "\n".join(f"- @{u} [{src}, «{qq}», #{rk}{f', {lk} лайк, {rp} жауап' if lk or rp else ''}] {(t or '')[:300]}".replace("\n", " / ")
                       for u, t, lk, rp, rs, rk, src, qq in mk)
    brand = PROFILE.get("brand", "Studentswork.kz")
    audience = PROFILE.get("audience", "Қазақстан студенттері")
    tag_samples = ", ".join(f"«{t}»" for t in DEFAULT_TAGS[:5])
    prompt = (
        f"Сен {brand} (@{MY_USERNAME}; аудиториясы: {audience}) Threads аккаунтының өсу аналитигісің. Бүгін {day}, {name} зерттеу сессиясы.\n"
        "Төменде Threads іздеуінің ТОП (рекомендацияға түскен) және соңғы посттары: біздің тақырып пен аудиторияға қатысты аккаунттар. "
        "#сан = іздеудегі орны (кіші сан = көбірек тараған).\n\n"
        + ("ЕСКЕРТУ: Threads іздеуі бұл жолы бөгде посттарды бермеді, сондықтан төменде БІЗДІҢ соңғы посттарымыз (көріліс/лайк/жауабымен) "
           "және бәсекелестердің белгілі топ-посттары. Біздің қай пост неге көп көрілгенін салыстыр.\n" if fallback else "")
        + f"НАРЫҚ ПОСТТАРЫ:\n{mlines}\n\n"
        + ("АУДИТОРИЯ ДАУЫСЫ (бізге жазылған соңғы комменттер, не сұрайды, қалай сөйлейді):\n"
           + "\n".join(f"- @{u}: {(c or '')[:160]}".replace("\n", " / ") for u, c in voice) + "\n\n" if voice else "")
        + "БІЗДІҢ ЕҢ ЖАҚСЫ ПОСТТАР:\n" + ("\n".join(f"- [{k} | {lk} лайк, {rp} жауап, {sh} жіберу] {t[:200]}".replace("\n", " / ") for t, k, lk, rp, rs, sh, vw in own_top) or "(жоқ)")
        + "\n\nБІЗДІҢ ӘЛСІЗ ПОСТТАР:\n" + ("\n".join(f"- [{k} | {lk} лайк, {rp} жауап] {t[:160]}".replace("\n", " / ") for t, k, lk, rp, sh, vw in own_low) or "(жоқ)")
        + f"\n\nФОРМАТ БОЙЫНША:\n{_perf_summary()}\nСАҒАТ БОЙЫНША (орташа ұпай, пост саны): {_hour_stats()}\n"
        "\nБҰРЫНҒЫ ИНСАЙТТАР (қайталама, тек жаңасын немесе нақтыланғанын жаз):\n" + ("\n".join("- " + o[:200] for o in old) or "(жоқ)")
        + "\n\nТАПСЫРМА: салыстыр да 3-7 НАҚТЫ, іске асатын инсайт жаз (қандай хук/бірінші жол, формат, тақырып, ұзындық, эмодзи, сұрақ түрі, "
        "уақыт жұмыс істейді; біз нені өзгертуіміз керек). Әр инсайт 1-2 сөйлем, қазақша, мысалмен. Ойдан сан шығарма. kind: insight (тұрақты заңдылық) "
        "немесе trend (қазір қызып тұрған тақырып/формат). Сосын сессияның 2-3 сөйлемдік қорытындысы.\n"
        "ТРЕНД ЖУРНАЛЫ: қосымша 3-7 жазба (trend_log): қазір рекомендацияда жүрген механика не тақырып (POV, «лайк бассаң...», күту/шындық, "
        "тізім, «кім келіседі?», салалық мем не тәжірибе т.б.), мысал (бірінші жолы не сілтеме), неге заходит (өзін таниды, дауласады, сақтайды), "
        f"біз үшін идея: формат (A лайк бас / B мем-жағдай / C лайфхак / D сұрақ) және біздің аудитория ({audience}) өміріне бейімделген карусель тақырыбы. "
        "Саясат, қайғылы оқиға, нақты адамдар жанжалы, дін трендтерін АЛМА. Бөгде постты сөзбе-сөз көшірме.\n"
        f"ТЕГТЕР (рекомендацияға түсу үшін): Threads әр постқа бір topic tag қояды. Жиналған посттарда көрінген тегтер: {tag_line}.\n"
        f"Әр trend_log жазбасына осы трендке ең сай бір тег (tag: 1-3 сөз, кіші әріппен, нүкте мен & жоқ, # белгісіз, мысалы {tag_samples}). "
        f"Сосын tags: қазір біздің аудиторияда ең көп тарайтын 3-8 тег, әрқайсысына неге (1 сөйлем).\n"
        'Тек JSON: {"summary":"...","insights":[{"kind":"insight","text":"..."}],'
        '"trend_log":[{"trend":"...","example":"...","why":"...","format":"B","topic":"...","tag":"..."}],'
        '"tags":[{"tag":"...","why":"..."}]}'
    )
    got = _json_from(claude("Сен Threads өсу аналитигісің. Тек жарамды JSON қайтарасың.", prompt, 2500, timeout=240, fast=True, priority="low") or "") or {}
    if fallback and got:
        kv_set("last_fallback_study_ts", int(time.time()))
    added = []
    for it in (got.get("insights") or [])[:7]:
        k = it.get("kind") if it.get("kind") in ("insight", "trend") else "insight"
        t = str(it.get("text") or "").strip()
        if len(t) > 15 and kb_add(k, t, f"study {day} {name}", 1.5):
            added.append({"kind": k, "text": t})
    for it in (got.get("trend_log") or [])[:7]:
        tr = str(it.get("trend") or "").strip()
        if len(tr) > 3 and not db_rows("SELECT 1 FROM trends WHERE trend=? AND ts>?", (tr[:300], int(time.time()) - 14 * 86400)):
            db_exec("INSERT INTO trends(ts, day, session, trend, example, why, idea_format, idea_topic, tag) VALUES(?,?,?,?,?,?,?,?,?)",
                    (int(time.time()), day, session, tr[:300], str(it.get("example") or "")[:400], str(it.get("why") or "")[:300],
                     str(it.get("format") or "")[:20], str(it.get("topic") or "")[:200], clean_tag(it.get("tag"))))
    new_tags = [clean_tag(x.get("tag") if isinstance(x, dict) else x) for x in (got.get("tags") or [])[:8]]
    new_tags += [k for k, v in sorted(seen_tags.items(), key=lambda x: -x[1]) if v >= 2][:5]
    if any(new_tags):
        try: old_tags = json.loads(kv_get("hot_tags", "[]") or "[]")
        except Exception: old_tags = []
        merged = []
        for tg in [t for t in new_tags if t] + old_tags:
            if tg not in merged: merged.append(tg)
        kv_set("hot_tags", json.dumps(merged[:20], ensure_ascii=False))
    act = db_rows("SELECT id FROM knowledge WHERE active=1 AND kind IN ('insight','trend') ORDER BY weight + ts / 604800.0 DESC")
    for (kid,) in act[int(os.environ.get("INSIGHTS_MAX", "40")):]:
        db_exec("UPDATE knowledge SET active=0 WHERE id=?", (kid,))
    summary = str(got.get("summary") or ("Талдау сәтсіз болды." if not got else ""))[:900]
    db_exec("UPDATE study SET status='done', summary=?, insights=?, collected=? WHERE id=?",
            (summary, json.dumps(added, ensure_ascii=False), max(collected or 0, len(mk)), sid))
    log_event("info", "study", f"{name} зерттеу ({queries} іздеу, {len(mk)} пост): {summary[:300]} | +{len(added)} инсайт, "
              f"+{len(got.get('trend_log') or [])} тренд")
    return {"study": "analysed", "slot": slot, "insights": len(added), "posts": len(mk), "mode": "own+known" if fallback else "market"}

def study_session_now(force=False):
    """CLI/manual: run a short session right now (3 searches + analysis)."""
    now = datetime.datetime.now(ALMATY); day = now.date().isoformat(); slot = f"m{now.hour}"
    db_exec("INSERT INTO study(ts, day, slot, status) VALUES(?,?,?,?)", (int(time.time()), day, slot, "collecting"))
    sid = db_rows("SELECT MAX(id) FROM study")[0][0]
    n = competitor_study(f"{day} {slot}")
    for _ in range(3):
        i = int(kv_get("study_kw_i", 0) or 0); kv_set("study_kw_i", i + 1)
        r = market_search(STUDY_KEYWORDS[i % len(STUDY_KEYWORDS)], "TOP", f"{day} {slot}")
        if r is None:
            break
        n += r
        db_exec("UPDATE study SET queries=queries+1, collected=collected+? WHERE id=?", (r, sid))
    return study_analyse(sid)

# ---------------- hot leads: someone answered our outreach comment ----------------

def check_hot_leads():
    now = int(time.time())
    rows = db_rows("SELECT post_id, username, comment_id, checked, permalink FROM leads WHERE status='commented' AND COALESCE(hot,0)=0 "
                   "AND comment_id!='' AND ts>? ORDER BY checked ASC LIMIT 5", (now - 4 * 86400,))
    for pid, user, cid, chk, link in rows:
        if now - (chk or 0) < 25 * 60:
            continue
        db_exec("UPDATE leads SET checked=? WHERE post_id=?", (now, pid))
        try:
            rep = g(f"{cid}/replies", fields="id,text,username,timestamp").get("data", [])
        except Exception:
            continue
        theirs = [r for r in rep if r.get("username") and r["username"] != MY_USERNAME]
        if theirs:
            t = theirs[0].get("text") or "(медиа)"; who = theirs[0]["username"]
            db_exec("UPDATE leads SET hot=1, hot_text=? WHERE post_id=?", (f"@{who}: {t}"[:500], pid))
            log_event("info", "hot_lead", f"@{who} біздің комментке жауап берді: {t[:200]}")
            tg_alert(f"hot:{pid}", f"🔥 Ыстық лид: @{who} біздің комментке жауап берді:\n«{t[:250]}»\n{link or ''}")

# ---------------- Monday report to Telegram ----------------

def weekly_report_text(now=None):
    now = int(now or time.time()); wk = now - 7 * 86400
    P = db_rows(f"SELECT text, kind, COALESCE(views,0), likes, replies, shares, {SCORE} FROM posts WHERE ts>? AND ts<? AND COALESCE(deleted,0)=0", (wk, now - 6 * 3600))
    hook = lambda t: ((t or "").strip().splitlines() or [""])[0][:80]
    lines = [f"📊 Апта қорытындысы ({len(P)} пост)"]
    if P:
        views = sum(p[2] for p in P)
        lines.append(f"Көрілім: {views:,}".replace(",", " ") + f" · лайк {sum(p[3] or 0 for p in P)} · жауап {sum(p[4] or 0 for p in P)} · бөлісу {sum(p[5] or 0 for p in P)}")
        top = sorted(P, key=lambda p: (p[6] or 0, p[2]), reverse=True)
        lines.append("\n🏆 Үздік 3:")
        lines += [f"{i}. «{hook(p[0])}» ({p[1] or '-'}) · {p[2]} көрілім, ұпай {p[6] or 0}" for i, p in enumerate(top[:3], 1)]
        if len(top) > 4:
            lines.append("\n🥶 Әлсіз 2:")
            lines += [f"• «{hook(p[0])}» ({p[1] or '-'}) · {p[2]} көрілім" for p in top[-2:]]
        kinds = {}
        for p in P:
            kinds.setdefault(p[1] or "-", []).append(p[6] or 0)
        if len(kinds) > 1:
            bk = max(kinds, key=lambda k: sum(kinds[k]) / len(kinds[k]))
            lines.append(f"\nЖақсы формат: {bk}")
    leads = (db_rows("SELECT COUNT(*), SUM(COALESCE(hot,0)) FROM leads WHERE ts>? AND (relevant=1 OR status='commented')", (wk,)) or [(0, 0)])[0]
    clicks = (db_rows("SELECT COUNT(*) FROM clicks WHERE ts>?", (wk,)) or [(0,)])[0][0]
    lines.append(f"\n👥 Лид: {leads[0] or 0} · 🔥 ыстық: {leads[1] or 0} · WhatsApp басу: {clicks or 0}")
    bh = best_hours()
    if bh:
        lines.append("⏰ Жақсы сағаттар: " + ", ".join(f"{h:02d}:00" for h in sorted(bh)) + " (агент посттарды осыған жақындатады)")
    ac = academic_context()
    if ac:
        lines.append("📅 " + ac.split(". Тренд")[0])
    return "\n".join(lines)

def weekly_report_tick():
    d = datetime.datetime.now(ALMATY)
    if d.weekday() != 0 or d.hour < 10 or os.environ.get("WEEKLY_REPORT", "1") != "1":
        return False
    y, w, _ = d.isocalendar()
    return tg_alert(f"weekly:{y}-{w}", weekly_report_text(), ttl=8 * 86400)

# ---------------- side thread: everything slow that must not delay replies ----------------

def health_tick():
    """K1: hourly healthcheck hook for side_tick(). Lazy import: healthcheck.py
    never imports bot (no circular import) and works standalone. The check
    itself records warn/health events and sends (deduped) Telegram alerts;
    this wrapper only returns its short log line. Never raises."""
    try:
        import healthcheck
        return healthcheck.health_tick()
    except Exception as e:
        return json.dumps({"health": "error", "error": f"{type(e).__name__}: {str(e)[:160]}"}, ensure_ascii=False)


APPROVAL_TTL_S = 48 * 3600  # K5: an approval the owner never sees must not hang forever


def prune_stale_approvals(now=None):
    """Auto-reject approvals older than 48h (K5): the owner has no Telegram
    access, so a scout/outreach draft must not sit in 'pending' forever.
    Returns the number pruned. Runs hourly from side_tick()."""
    now = int(now or time.time())
    try:
        rows = db_rows("SELECT id, username FROM approvals WHERE status='pending' AND ts<?", (now - APPROVAL_TTL_S,))
    except Exception:
        return 0
    for aid, _user in rows:
        db_exec("UPDATE approvals SET status='rejected', reason=COALESCE(reason,'') || ' [авто: 48 сағатта бекітілмеді]' WHERE id=?", (aid,))
    if rows:
        log_event("warn", "approval", f"{len(rows)} бекіту 48 сағатта қаралмады — авто-отклонено: " + ", ".join("@" + (u or "?") for _, u in rows[:5]))
    return len(rows)


_SIDE = {"token": 0, "hot": 0, "audit": 0, "weekly": 0, "health": 0, "approvals": 0, "day": ""}

def side_tick():
    """Returns a list of short log lines (no printing here: stdout is redirected by the main loop)."""
    now = time.time(); d = datetime.datetime.now(ALMATY); msgs = []
    for name, fn, every in (("token", token_maint, 3600), ("audit", token_audit, 12 * 3600), ("hot", check_hot_leads, 600), ("weekly", weekly_report_tick, 1800), ("health", health_tick, 3600), ("approvals", prune_stale_approvals, 3600)):
        if now - _SIDE[name] > every:
            _SIDE[name] = now
            try:
                fn()
            except Exception as e:
                log_event("error", "side_" + name, f"{type(e).__name__}: {str(e)[:300]}")
    if not kv_get("kb_seeded") or int(kv_get("kb_seed_ver", 0) or 0) < SEED_VER:
        try:
            _sr = kb_seed()
            msgs.append(json.dumps(_sr, ensure_ascii=False))
            log_event("info", "kb_seed", f"kb_seed v{SEED_VER}: {json.dumps(_sr, ensure_ascii=False)}")
        except Exception as e:
            log_event("error", "kb_seed", str(e)[:300])
    if MY_USERNAME == "studentswork.kz" and not kv_get("v4_bad_post_cleanup_20261203"):
        try:
            delete_post_remote("17941661535125539")
            db_exec("UPDATE posts SET deleted=1 WHERE id=?", ("17941661535125539",))
            log_event("info", "cleanup", "Deleted bad Google Trends post 17941661535125539")
            msgs.append('{"cleanup":"17941661535125539"}')
        except Exception as e:
            log_event("warn", "cleanup", f"Bad post cleanup skipped: {str(e)[:160]}")
        kv_set("v4_bad_post_cleanup_20261203", int(now))
    try:
        r = study_tick()
        if r:
            msgs.append(json.dumps(r, ensure_ascii=False))
    except Exception as e:
        log_event("error", "study", f"{type(e).__name__}: {str(e)[:300]}")
        db_exec("UPDATE study SET status='error' WHERE status IN ('collecting','analysing') AND ts>?", (int(now) - 3 * 3600,))
    if d.hour == 23 and d.minute >= 50 and _SIDE["day"] != d.date().isoformat():
        _SIDE["day"] = d.date().isoformat()
        used = dict(db_rows("SELECT who, n FROM kw_budget WHERE day=?", (d.date().isoformat(),)))
        log_event("info", "kw_budget", f"бүгінгі іздеу: зерттеу {used.get('study', 0)}, outreach {used.get('outreach', 0)} (лимит {kw_caps()})")
        db_exec("DELETE FROM alerts WHERE ts<?", (int(now) - 30 * 86400,))
    if now - float(kv_get("shared_sync_ts", 0) or 0) > 6 * 3600:
        kv_set("shared_sync_ts", int(now))
        try:
            evolve.sync_own_winners(BASE, MY_USERNAME, db_rows, SCORE)
        except Exception:
            pass
    try:
        ev = evolve.weekly_evolve(BASE, MY_USERNAME, PROFILE, db_rows, kv_get, kv_set, kb_add, claude, tg_alert, SCORE, now_dt=d, force=False)
        if ev and ev.get("evolved"):
            msgs.append(json.dumps(ev, ensure_ascii=False))
    except Exception as e:
        log_event("error", "evolve", f"{type(e).__name__}: {str(e)[:260]}")
    if is_biz() and d.hour >= 7:
        try:
            _kb_txt = knowledge_block("диплом ҚМЖ презентация эссе мақала", 6, kinds=("faq", "fact", "case", "insight"))
            mu = muse.run_daily(MY_USERNAME, db_rows, kv_get, kv_set,
                                lambda sy, us, mt: claude(sy, us, mt, priority="high"),
                                tg_alert=tg_alert, knowledge_text=_kb_txt)
            if mu and not mu.get("skipped"):
                msgs.append(json.dumps({"muse": mu.get("summary")}, ensure_ascii=False))
                try:
                    admin_gatekeeper.record_live_activity(kv_set, "muse", MY_USERNAME, mu.get("summary", "")[:90], "whiteboard")
                except Exception:
                    pass
        except Exception as e:
            log_event("error", "muse", f"{type(e).__name__}: {str(e)[:260]}")
    return msgs

# ---------------- 7. branded image cards ----------------

IMG_DIR = os.path.join(BASE, "img")
FONT_URLS = {"Onest.ttf": "https://github.com/google/fonts/raw/main/ofl/onest/Onest%5Bwght%5D.ttf",
             "Lora.ttf": "https://github.com/google/fonts/raw/main/ofl/lora/Lora%5Bwght%5D.ttf"}

# Photo policy lives in photo_manager.py (team role, see scout/TEAM.md).
# bot.py keeps thin wrappers with the same names/signatures.
_photo_mgr = photo_manager.PhotoManager(
    profile=PROFILE, img_dir=IMG_DIR, kv_get=kv_get, kv_set=kv_set,
    is_biz=is_biz, public_base=public_base, last_meta=LAST_META,
    handle=MY_USERNAME or "studentswork.kz",
)


def photo_posted_today(now=None) -> bool:
    """Strictly at most 1 photo/visual post per account per day."""
    return _photo_mgr.photo_posted_today(now)


def want_image(kind=""):
    """Owner rule: at most 1 photo per day! Only the dedicated 'photo' slot (or manual owner /post) gets an image."""
    return _photo_mgr.want_image(kind)


def _photo_recent_avoid(theme: str) -> list:
    """Filenames of the last 3 photos used for this theme (kv, newest first)."""
    return _photo_mgr.recent_avoid(theme)


def _photo_note_used(theme: str) -> None:
    """Record the photo render_card just picked, for rotation (kv, max 3)."""
    return _photo_mgr.note_used(theme)


def make_card(text, out_dir=None, kind="", topic="", avoid=None):
    """Render an agency-grade 1080x1350 editorial photo card via photo_studio.
    `avoid` (photo filenames used recently) rotates the small photo library;
    when omitted, it is read from kv for photo-rec accounts."""
    return _photo_mgr.make_card(text, out_dir=out_dir, kind=kind, topic=topic, avoid=avoid)

def publish_image(text, image_url, tag="", role=None):
    """Photo post: alias of publish(kind=image)."""
    return publish(text, image_url=image_url, tag=tag, role=role)

def _send_image(clean_text, image_url, tag=""):
    """Threads IMAGE flow: create container (with topic_tag) -> wait FINISHED -> publish. Called only by publish()."""
    t = token()
    r = create_container({"media_type": "IMAGE", "image_url": image_url, "text": clean_text, "access_token": t}, clean_tag(tag))
    if not r.ok:
        raise RuntimeError(f"image container {r.status_code}: {r.text[:200]}")
    cid = r.json()["id"]
    for _ in range(20):
        time.sleep(3)
        st = g(cid, fields="status,error_message")
        if st.get("status") == "FINISHED":
            break
        if st.get("status") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"image container {st.get('status')}: {st.get('error_message', '')}")
    else:
        raise RuntimeError("image container not ready in 60 s")
    return _publish_container(cid, clean_text, single_attempt=content_editor.enabled(ACCOUNT))

# ---------------- 9. designed carousels: 1 a day (business day = 5 posts) from the trend log ----------------
# Slides are rendered by carousel.py (approved studentswork style), saved as DATA/img/<id>.png and served
# publicly by admin.py at public_base()/img/<id>.png, exactly like the single image cards.

CAR_KIND = "карусель"
SEASON_PAINS = PROFILE.get("season_pains") or {
    1: "қысқы сессия, пересдача, каникул", 2: "жаңа семестр, курстық жұмыс тақырыбын таңдау, расписание",
    3: "практика, антиплагиат, ғылыми жетекшімен жұмыс", 4: "дипломның соңғы тараулары, антиплагиат, алдын ала қорғау",
    5: "диплом қорғау, мемлекеттік емтихан, сессия", 6: "диплом қорғау, жазғы сессия, летка",
    7: "грант, түсу, магистратураға дайындық", 8: "оқуға дайындық, жатақхана, грант нәтижесі",
    9: "оқу басы, кесте, курстық жұмыс/диплом тақырыбын таңдау", 10: "СӨЖ, рубежка, курстық жұмыс басы",
    11: "курстық жұмыс, СӨЖ, рубежка, сессияға дайындық", 12: "қысқы сессия, курстық жұмыс тапсыру, дедлайндар",
}

def trend_log(days=14, unused_only=False):
    q = "SELECT id, day, trend, example, why, idea_format, idea_topic, used_post, COALESCE(tag,'') FROM trends WHERE ts>?"
    if unused_only:
        q += " AND COALESCE(used_post,'')=''"
    return db_rows(q + " ORDER BY ts DESC LIMIT 25", (int(time.time()) - days * 86400,))

def cmd_trends():
    rows = trend_log()
    print("\n".join(f"{d} | {t} | {ex[:80]} | {w[:80]} | {f} {tp}" + (f" | #{tg}" if tg else "") + (f" | used {u}" if u else "")
                    for _, d, t, ex, w, f, tp, u, tg in rows)
          or "(тренд журналы бос: зерттеу сессиялары әлі жазба жасаған жоқ)")

def _week_start_ts(now):
    d = now.replace(hour=0, minute=0, second=0, microsecond=0) - datetime.timedelta(days=now.weekday())
    return int(d.timestamp())

def carousels_this_week(now=None):
    now = now or datetime.datetime.now(ALMATY)
    return (db_rows("SELECT COUNT(*) FROM posts WHERE kind=? AND ts>=?", (CAR_KIND, _week_start_ts(now))) or [(0,)])[0][0]

def carousel_enabled():
    default = "1" if content_editor.enabled(ACCOUNT) else "0"
    return os.environ.get("CAROUSEL", default) == "1" and is_biz() and bool(public_base())

def carousel_slot(now, acct=None, slot_ts=None):
    """Today's free organic publish time anywhere inside 10:00-22:40 Almaty/Astana (kept in kv so restarts don't move it).
    Photo-rec accounts (pedagog_mektebi, esse.slaid.kz): the carousel rides the
    09:00-12:00 morning recommendation window instead, so the day's visual
    post gets the morning feed.

    slot_ts (a plan time from assign_roles) is the single source of truth
    when given: the plan and the execution clock must agree (21.11: the
    plan said esse 19:55 / pedagog 20:17 while the kv slot ran 10:24 /
    11:27). The kv random slot is only a fallback for callers without a
    plan (dry runs, tests, legacy paths).
    """
    if slot_ts is not None:
        return int(slot_ts)
    acct = acct or MY_USERNAME
    key = "car_slot_" + now.date().isoformat()
    t = kv_get(key)
    if not t:
        if acct in es.PHOTO_REC_ACCOUNTS:
            base = now.replace(hour=9, minute=0, second=0, microsecond=0)
            t = int(base.timestamp()) + random.randint(0, 3 * 3600)
        else:
            base = now.replace(hour=10, minute=0, second=0, microsecond=0)
            t = int(base.timestamp()) + random.randint(0, int(12.66 * 3600))
        kv_set(key, t)
    return int(t)

def carousel_due(now=None, slot_ts=None):
    """One carousel a day (CAROUSEL_DAYS default = every day, CAROUSEL_PER_WEEK default 7), at free random carousel_slot() time."""
    if not carousel_enabled() or (content_editor.enabled(ACCOUNT) and (slot_ts is None or _post_approval_enabled() or photo_posted_today(now))):
        return False
    now = now or datetime.datetime.now(ALMATY)
    days = [int(x) for x in os.environ.get("CAROUSEL_DAYS", "0,1,2,3,4,5,6").split(",") if x.strip().isdigit()]
    per_week = int(os.environ.get("CAROUSEL_PER_WEEK", "7"))
    done = carousels_this_week(now)
    if done >= per_week:
        return False
    today = now.date().isoformat()
    if kv_get("car_done_" + today) or int(kv_get("car_try_" + today, 0) or 0) >= 2:
        return False
    if now.weekday() not in days and not (now.weekday() == 6 and per_week < 7):   # Sunday catches up only in a reduced week
        return False
    t = carousel_slot(now, slot_ts=slot_ts)
    cap_end = now.replace(hour=23, minute=0, second=0, microsecond=0).timestamp()  # business guard: never publish after 23:00 Almaty
    return t <= now.timestamp() < min(t + 2 * 3600, cap_end)

def carousel_missed(now=None, slot_ts=None):
    """Slot ts of a carousel whose window passed without ANY attempt, else None.

    The window is slot+2h (capped at 23:00). 'Never attempted' means
    car_try_ is 0 for the day — a failed attempt already logs its own
    error event, so only a completely silent miss is reported here (the
    server records it as a failed slot instead of losing it quietly).
    """
    if not carousel_enabled() or (content_editor.enabled(ACCOUNT) and (slot_ts is None or _post_approval_enabled())):
        return None
    now = now or datetime.datetime.now(ALMATY)
    today = now.date().isoformat()
    if kv_get("car_done_" + today):
        return None
    if int(kv_get("car_try_" + today, 0) or 0) > 0:
        return None
    t = carousel_slot(now, slot_ts=slot_ts)
    cap_end = now.replace(hour=23, minute=0, second=0, microsecond=0).timestamp()
    if now.timestamp() >= min(t + 2 * 3600, cap_end):
        return t
    return None

def carousel_day(now):
    days = [int(x) for x in os.environ.get("CAROUSEL_DAYS", "0,1,2,3,4,5,6").split(",") if x.strip().isdigit()]
    return now.weekday() in days

def hour_weights(days=45, min_posts=8):
    """Per-hour weight 0.35..1.0 from our own posts' reach + engagement (Almaty time). Empty dict when there is too little data."""
    rows = db_rows(f"SELECT ts, COALESCE(views,0), {SCORE} FROM posts WHERE ts>? AND ts<? AND COALESCE(deleted,0)=0 AND COALESCE(views,0)>0",
                   (int(time.time()) - days * 86400, int(time.time()) - 12 * 3600))
    if len(rows) < min_posts:
        return {}
    by = {}
    for ts, views, sc in rows:
        h = datetime.datetime.fromtimestamp(ts, ALMATY).hour
        by.setdefault(h, []).append(views + 8 * (sc or 0))
    avg = {h: sum(v) / len(v) for h, v in by.items()}
    lo, hi = min(avg.values()), max(avg.values())
    if hi <= lo:
        return {}
    allv = sum(avg.values()) / len(avg)
    w = {h: 0.35 + 0.65 * (v - lo) / (hi - lo) for h, v in avg.items()}
    for h in range(24):  # hours never tried keep a mid weight so the agent still explores them
        w.setdefault(h, 0.35 + 0.65 * (allv - lo) / (hi - lo))
    return w

def best_hours(n=3):
    w = hour_weights()
    return sorted((h for h in w if 8 <= h <= 23), key=lambda h: -w[h])[:n] if w else []

def biz_day_plan(now):
    """Deterministic, sibling-safe editorial schedule (carousel + service + optional promo + rubric + trend)."""
    hw = hour_weights() if os.environ.get("SMART_TIMES", "1") == "1" else {}
    configured = accounts.configured_accounts()
    if MY_USERNAME in getattr(accounts, "PROFILES", {}):
        if MY_USERNAME not in configured:
            configured = sorted(set(configured) | {MY_USERNAME})
        times = es.all_times(now.date(), configured, accounts.PROFILES).get(MY_USERNAME) or es.plan_times(MY_USERNAME, now.date(), PROFILE)
    else:
        times = es.plan_times(MY_USERNAME, now.date(), PROFILE)
    car_on = carousel_enabled() and carousel_day(now)
    visual = "photo"
    if content_editor.enabled(ACCOUNT):
        car_on = car_on and not _post_approval_enabled()
        visual = content_editor.visual_day(ACCOUNT, now.date(), car_on, portfolio_studio.has_approved_reviews(ACCOUNT))
        car_on = visual == "carousel"
    rub = rubric_for(now.date())
    last_promo_ts = float(kv_get("last_promo_ts", 0) or 0)
    slots, plan_roles, car_t = es.assign_roles(
        MY_USERNAME,
        now.date(),
        times,
        carousel=car_on,
        rubric=bool(rub),
        weights=hw,
        last_promo_ts=last_promo_ts,
        now_ts=now.timestamp(),
    )
    if visual in ("review", "meme") and public_base():
        plan_roles = {slot: visual if role == "photo" else role for slot, role in plan_roles.items()}
    return {"date": now.date().isoformat(), "slots": slots, "roles": plan_roles, "carousel": car_t, "done": [], "ver": es.VERSION}

CAROUSEL_RULES = (
    "КАРУСЕЛЬ ЕРЕЖЕЛЕРІ (бұзсаң жарияланбайды):\n"
    "- 5-7 слайд. Мұқабада (1-слайд) нақты 35мм редакциялық фото, ішкі слайдтар таза журналдық карточка (ЕШҚАНДАЙ ИИ-стикер, мультяшный сурет жоқ).\n"
    "- АЗ МӘТІН (МІНДЕТТІ): слайд 3 секундта оқылсын. Бір слайдта барлық мәтін (title + body/bullets/compare/stat/quote/proof) 28 сөзден аспасын. Түсіндірме, кіріспе, су жазба.\n"
    "- ҚАРАПАЙЫМ ЕМЕС (МІНДЕТТІ): әр слайд оқырман бұрын білмеген бір нақты инсайт берсін (нақты сан, нақты мысал, комиссия байқайтын нақты қате, «қалай» қадамы). "
    "«Жоспар құр», «ерте баста», «1 слайд = 1 ой» сияқты бәрі білетін кеңес пен бәрі білетін сервис (Canva, Google Scholar, Grammarly, iLovePDF, Zotero, Unsplash, Kahoot т.б.) ЖАРАМАЙДЫ, ескі не жабылған сервис атама.\n"
    "- АНТИПЛАГИАТ ПЕН ЖИ АНЫҚТЫҒЫ: егер пайыз (%) жазсаң, нақты «түпнұсқалық %» па, әлде «ЖИ үлесі %» па — атымен жаз.\n"
    "- 1-слайд kind=cover: kicker (2-4 сөз, шағын белгі), title (3-7 сөз, 1-2 кілт сөзді [тік жақшаға] ал), subtitle (4-8 сөз), caption.\n"
    "- 2..n-1 слайдтар kind=text: 3-5 құнды слайд, бір слайд = бір нақты ой. Әр слайдта num (\"01\"..\"05\"), kicker (2-4 сөз), title (3-7 сөз, [жақшада] кілт сөз) болсын.\n"
    "- КРЕАТИВ ТҮРЛІЛІК (МІНДЕТТІ): барлық слайдты жалаң body мәтінімен жасама! Әр карусельде КЕМІ 2 ТҮРЛІ визуалды блок араластыр:\n"
    "  1) compare: {{\"bad_label\": \"Қате\", \"bad\": \"...\", \"good_label\": \"Дұрыс\", \"good\": \"...\"}} — қате мен дұрыс тәсілді салыстыру (әсіресе 02/03 слайдқа күшті)\n"
    "  2) bullets: [\"...\", \"...\", \"...\"] — 3 қысқа пункт (әрқайсысы 6 сөзге дейін, кілт сөз [жақшада])\n"
    "  3) body + stat: body (15 сөзге дейін) + {{\"value\": \"15-20 сөз\" немесе \"3 сағат\", \"label\": \"нақты түсіндірме\"}}\n"
    "  4) quote: {{\"text\": \"қысқа дәйексөз/ереже\", \"author\": \"автор/тәжірибе\"}} (немесе body)\n"
    "  5) proof: {{\"metric\": \"48% → 86% түпнұсқалық\", \"before_label\": \"Бұрын\", \"before\": \"...\", \"after_label\": \"Кейін\", \"after\": \"...\"}} — нақты «бұрын → кейін» кейс/аудит блогы\n"
    "- Соңғы слайд kind=cta: kicker, title (3-7 сөз, [жақша]), body (14 сөзге дейін: карусель тақырыбына сай біздің НАҚТЫ қызметімізді атап, жұмсақ шақыр, қысымсыз), caption: \"{cta_caption}\".\n"
    "- СОҢЫНДА НҮКТЕ ЖОҚ: post_text, topic, title, subtitle, kicker, body, bullets, compare, stat.label, quote, caption ішіндегі ЕШБІР өрістің соңына нүкте (.) ҚОЙМА (? ! ... не жай сөзбен аяқта).\n"
    "- Дизайн бағыты ({design_hint}): мәтін реңкі мен ырғағы осы аккаунттың редакциялық эстетикасына сай болсын, бір-бірін қайталама.\n"
    "- topic (жоғарғы оң жақ белгі): 2-3 сөз, кіші әріппен, «тақырып · лайфхак» сияқты.\n"
    "- Қазақ тілі тірі, табиғи, орысшадан калька жоқ, капс жоқ, баға/акция ойдан жоқ (теңге бағаларын карусельге жазба).\n"
    "- post_text (пост мәтіні): 1-2 жол, 280 таңбадан аз, эмодзи 2-ден көп емес. Бөгде аккаунттар мен сілтемелерді қоспа.\n"
    "- Формат A («лайк бас / комментке + жаз») болса, уәде етілген нәрсені promise өрісіне ТОЛЫҚ жаз (нақты сайттар/қадамдар, 450 таңбадан аз, соңында нүктесіз). Басқа форматта promise бос.\n"
    "- tag: Threads topic tag, ДӘЛ БІР, 1-3 сөз, кіші әріппен, # белгісіз, нүкте мен & жоқ. Тренд/база не мына тізімнен: {tags}. Пост мәтініне хэштег жазба, тег бөлек өріске."
)

def _car_design_hint():
    th = str(PROFILE.get("carousel_theme", "studentswork")).lower()
    if "esse" in th:
        return "Swiss Teal Studio — ашық алебастр/теңіз-жасыл палитра, нақты цифр мен таза салыстыру кестелері"
    if "pedagog" in th:
        return "Terracotta Atelier — жылы қағаз бен терракота/шалфей палитрасы, PlayfairDisplay серіф тақырыбы, байыпты әдістеме"
    return "Emerald Editorial — ақшыл піл сүйегі мен терең зүбәржат палитрасы, батыл газет-журнал контрасты, анық бұрын-кейін блоктары"

def _car_example():
    ex = PROFILE.get("carousel_example") or {
        "format": "C", "trend_id": 0, "tag": "диплом", "topic": "диплом · лайфхак",
        "post_text": "Дипломды мамырға тіремей, ертерек тыныш бітірудің 5 нақты қадамы 📌",
        "promise": "",
        "slides": [
            {"kind": "cover", "kicker": "сессия · диплом", "title": "Дипломды [оңай] бастау", "subtitle": "Уақыт пен нервті үнемдейтін 5 қарапайым амал", "caption": "сақтап ал"},
            {"kind": "text", "num": "01", "kicker": "қадам 01", "title": "Алдымен [жоспар] бекіт", "compare": {"bad_label": "Бұлай жасама", "bad": "Бірден кіріспе жазуға отырып, тақырыптан адасу", "good_label": "Былай дұрыс", "good": "Екі тараудың жоспарын жазып, жетекшіге көрсету"}, "caption": "жоспарсыз диплом жоқ"},
            {"kind": "cta", "kicker": "үлгермесең", "title": "Бізге [жаза сал]", "body": "Уақыт тым аз болса, WhatsApp-қа жаз — не керек және қашан керек, бір хабарламада айтсаң жеткілікті", "caption": "WhatsApp профильде"},
        ],
    }
    return json.dumps(ex, ensure_ascii=False)

def _strip_spec_dots(spec):
    for k in ("post_text", "promise", "topic"):
        if isinstance(spec.get(k), str):
            spec[k] = strip_trailing_dot(spec[k])
    for sl in spec.get("slides") or []:
        for k in ("title", "subtitle", "kicker", "body", "caption", "script", "faded", "bold"):
            if isinstance(sl.get(k), str):
                s = strip_trailing_dot(sl[k])
                if k == "caption":
                    s = s.strip().strip("[]")
                sl[k] = s
        if isinstance(sl.get("bullets"), list):
            sl["bullets"] = [strip_trailing_dot(b) for b in sl["bullets"] if str(b).strip()]
        if isinstance(sl.get("compare"), dict):
            sl["compare"] = {k: strip_trailing_dot(v) for k, v in sl["compare"].items()}
        if isinstance(sl.get("stat"), dict):
            sl["stat"] = {k: strip_trailing_dot(v) for k, v in sl["stat"].items()}
        if isinstance(sl.get("quote"), dict):
            sl["quote"] = {k: strip_trailing_dot(v) for k, v in sl["quote"].items()}
        elif isinstance(sl.get("quote"), str):
            sl["quote"] = strip_trailing_dot(sl["quote"])
        if isinstance(sl.get("proof"), dict):
            sl["proof"] = {k: strip_trailing_dot(v) for k, v in sl["proof"].items()}
    return spec

def _car_all_text(spec):
    every = [spec.get("post_text", ""), spec.get("promise", ""), spec.get("topic", "")]
    for sl in spec.get("slides", []):
        for k in ("title", "subtitle", "kicker", "script", "faded", "bold", "body", "caption"):
            if sl.get(k):
                every.append(str(sl[k]))
        if isinstance(sl.get("bullets"), list):
            every.extend(str(b) for b in sl["bullets"])
        if isinstance(sl.get("compare"), dict):
            every.extend(str(v) for v in sl["compare"].values())
        if isinstance(sl.get("stat"), dict):
            every.extend(str(v) for v in sl["stat"].values())
        if isinstance(sl.get("quote"), dict):
            every.extend(str(v) for v in sl["quote"].values())
        elif isinstance(sl.get("quote"), str):
            every.append(sl["quote"])
        if isinstance(sl.get("proof"), dict):
            every.extend(str(v) for v in sl["proof"].values())
    return re.sub(r"[\[\]]", "", "\n".join(every))

CAR_MAX_WORDS = int(os.environ.get("CAROUSEL_MAX_WORDS", "28"))
SERVICE_WORDS_RX = (r"диплом|курст|курсов|презентац|слайд|эссе|реферат|мақала|статья|ҚМЖ|КСП|СӨЖ|СРС|ашық сабақ|открыт\w* урок|баяндама|доклад|"
                    r"жоба|проект|аттестац|портфолио|бағдарлама|программ|біз|\bмы\b|WhatsApp")

def _car_slide_words(sl):
    """Words the reader actually has to read on one slide (labels, kicker, num and caption are not counted)."""
    parts = [sl.get("title"), sl.get("subtitle"), sl.get("body")]
    parts += [str(b) for b in (sl.get("bullets") or [])] if isinstance(sl.get("bullets"), list) else []
    cmp = sl.get("compare")
    if isinstance(cmp, dict):
        parts += [cmp.get("bad"), cmp.get("good")]
    st = sl.get("stat")
    if isinstance(st, dict):
        parts += [st.get("value"), st.get("label")]
    qt = sl.get("quote")
    parts += [qt.get("text")] if isinstance(qt, dict) else [qt]
    pf = sl.get("proof")
    if isinstance(pf, dict):
        parts += [pf.get("before"), pf.get("after")]
    return len(re.sub(r"[\[\]]", "", " ".join(str(p) for p in parts if p)).split())

def _car_text_problems(spec):
    import carousel as car
    probs = car.lint_spec(spec)
    full_txt = _car_all_text(spec)
    hits = banned_hits(full_txt)
    if hits:
        probs.append("тыйым сөздер: " + ", ".join(hits))
    probs.extend(qg.hard_problems(full_txt, "post", MY_USERNAME, getattr(accounts, "PROFILES", {}), limit=9999))
    probs.extend(qg.coherence_problems(full_txt))
    txt_no_promo = re.sub(r"84\s*000\s*(?:тг|теңге|тенге|₸)", "", full_txt, flags=re.I) if campaigns.active_campaigns(MY_USERNAME) else full_txt
    if re.search(r"\d\s*(тг|теңге|тенге|₸)", txt_no_promo, re.I):
        probs.append("каруселде баға болмауы керек")
    pt = spec.get("post_text", "")
    _pt_lim = 380 if MY_USERNAME in ("pedagog_mektebi", "esse.slaid.kz") else 280
    if not pt or len(pt) > _pt_lim:
        probs.append(f"post_text 1-{_pt_lim} таңба болуы керек")
    else:
        probs.extend(qg.hard_problems(pt, "post", MY_USERNAME, getattr(accounts, "PROFILES", {})))
    if len(EMOJI_RX.findall(pt)) > 2:
        probs.append("post_text-та 2-ден көп эмодзи")
    probs.extend(owner_rule_problems(full_txt))
    for i, sl in enumerate(spec.get("slides", []), 1):
        n = _car_slide_words(sl)
        if n > CAR_MAX_WORDS:
            probs.append(f"слайд {i}: мәтін тым көп ({n} сөз, ең көбі {CAR_MAX_WORDS}), қысқарт")
    cta = (spec.get("slides") or [{}])[-1]
    if cta.get("kind") == "cta" and not re.search(SERVICE_WORDS_RX, " ".join(str(cta.get(k) or "") for k in ("title", "body", "kicker")), re.I):
        probs.append("соңғы слайдта біздің нақты қызметімізді (диплом, курстық жұмыс, презентация т.б.) ата")
    val_slides = spec.get("slides", [])[1:-1]
    if len(val_slides) >= 3 and not any(sl.get("compare") or sl.get("bullets") or sl.get("stat") or sl.get("quote") or sl.get("proof") for sl in val_slides):
        probs.append("слайдтар тым біркелкі: кемі 1 compare/proof және 1 bullets/stat қосып әртараптандыр")
    return probs

def _car_preview_blocks(paths):
    from PIL import Image
    import io as _io
    out = []
    for p in paths:
        im = Image.open(p).convert("RGB"); im.thumbnail((768, 960))
        b = _io.BytesIO(); im.save(b, "JPEG", quality=75)
        out.append(_img_block(b.getvalue(), "image/jpeg"))
    return out

def carousel_vision_check(paths):
    """Claude looks at every rendered slide (the 'посмотри каждый слайд' step of the checklist)."""
    if os.environ.get("CAROUSEL_VISION", "1") != "1":
        return []
    content = _car_preview_blocks(paths) + [{"type": "text", "text":
        "Бұл Threads карусельінің слайдтары (ретімен). Студия арт-директоры көзімен тексер: мәтін шетке шығып не кесіліп тұр ма, мәтіндер қабаттасып қалған жоқ па, "
        "контраст/оқылуы таза ма, жетіспейтін символ (төртбұрыш/▯) бар ма, қазақ әріптері (ә ғ қ ң ө ұ ү һ і) дұрыс көрінеді ме, "
        "слайд бос па, мәтін ИИ-стиль не калька ма, слайдта мәтін тым көп пе (оқуға 3 секундтан көп кететін мәтін қабырғасы = қате). Ұсақ талғамға қатысты нәрсені қате деп санама; "
        "минималистік бос жиектер / ауа — дизайн бөлігі, егер композиция тепе-тең әрі мәтін таза оқылса, оны қате деп санама.\n"
        'Жауапты { белгісінен бастап қайтар: {"ok": true, "problems": []} немесе {"ok": false, "problems": ["слайд N: ..."]}'}]
    for attempt in range(2):
        system = ("Сен қатал арт-директор әрі қазақ тілі редакторысың. Ешқандай кіріспе, түсініктеме не markdown-сыз ТЕК бір жарамды JSON нысан қайтар."
                  if attempt == 0 else
                  "Тек JSON қайтар, басқа ештеңе жазба: кіріспе, түсініктеме, қорытынды жоқ. Бір ғана JSON нысан.")
        raw = claude(system, content, 900, timeout=180, fast=(attempt == 0), priority="high") or ""
        got = _json_from(raw)
        if got is None:
            log_event("warn", "carousel", f"vision тексерісі JSON емес (әрекет {attempt + 1}/2): {raw[:120]}")
            continue
        if got.get("ok") is True:
            return []
        return [str(x)[:200] for x in (got.get("problems") or ["көрнекі тексерістен өтпеді"])][:8]
    return [f"{VISION_UNAVAILABLE}: көрнекі тексеріс жауап қайтармады (JSON емес, 2 әрекет)"]

def _car_scrub_leaks(spec):
    """Drop sentences that are editor/meta commentary leaked into slide
    text (21.11 attempt 1: the review note 'мәтінде жоқ' ended up inside
    a slide, and the check then rejected its own note). Same patterns as
    the post quality gate (qg.editor_leak). Returns what was dropped."""
    dropped = []
    for i, sl in enumerate(spec.get("slides", []), 1):
        for key in ("title", "subtitle", "body"):
            val = sl.get(key)
            if not isinstance(val, str) or not val:
                continue
            sents = re.split(r"(?<=[.!?…])\s+", val.strip())
            keep = [s for s in sents if not qg.editor_leak(s)]
            if len(keep) != len(sents):
                sl[key] = " ".join(keep).strip()
                dropped.append(f"слайд {i}/{key}")
        bullets = sl.get("bullets")
        if isinstance(bullets, list):
            kept = [b for b in bullets if not (isinstance(b, str) and qg.editor_leak(b))]
            if len(kept) != len(bullets):
                sl["bullets"] = kept
                dropped.append(f"слайд {i}/bullets")
    if dropped:
        log_event("info", "carousel", f"редактор ескертпесі слайдтан алынды: {', '.join(dropped)}")
    return dropped


def _only_word_count_problems(probs):
    """True when every problem is a per-slide word-count overflow."""
    return bool(probs) and all(
        p.startswith("слайд ") and "мәтін тым көп" in p for p in probs)


def _car_trim_words(spec):
    """Deterministically shorten over-long slides to CAR_MAX_WORDS words.

    Claude repeatedly overshoots the 28-word slide limit (21.11: 33/36/33
    words on attempt 2 after being told the exact counts). Instead of
    burning all 3 attempts on the same failure, drop trailing bullets,
    then trailing body sentences, then trailing body words, then title
    words — the cover hook and the CTA slide keep their meaning.
    Returns 'слайд N: A→B сөз' notes, or [] when nothing was trimmed.
    """
    notes = []
    for i, sl in enumerate(spec.get("slides", []), 1):
        before = _car_slide_words(sl)
        if before <= CAR_MAX_WORDS:
            continue
        n = before
        while n > CAR_MAX_WORDS and isinstance(sl.get("bullets"), list) and sl["bullets"]:
            sl["bullets"].pop()
            n = _car_slide_words(sl)
        body = str(sl.get("body") or "")
        while n > CAR_MAX_WORDS and body:
            sents = re.split(r"(?<=[.!?…])\s+", body.strip())
            if len(sents) <= 1:
                break
            body = " ".join(sents[:-1]).strip()
            sl["body"] = body
            n = _car_slide_words(sl)
        if n > CAR_MAX_WORDS and body:
            other = n - len(body.split())
            keep = CAR_MAX_WORDS - other
            if keep >= 3:
                sl["body"] = " ".join(body.split()[:keep])
                n = _car_slide_words(sl)
        if n > CAR_MAX_WORDS:
            title = str(sl.get("title") or "")
            other = n - len(title.split())
            keep = CAR_MAX_WORDS - other
            if keep >= 2:
                sl["title"] = " ".join(title.split()[:keep])
                n = _car_slide_words(sl)
        notes.append(f"слайд {i}: {before}→{_car_slide_words(sl)} сөз")
    return notes


def make_carousel_biz():
    """Synthesize live DB/recommendations + trend -> Claude writes creative v2 slide spec -> lint -> render -> visual check."""
    import carousel as car
    now = datetime.datetime.now(ALMATY)
    trends = trend_log(14, unused_only=True)[:8]
    remix_hint = ""
    if not trends:
        rm = evolve.pick_evergreen_remix(db_rows, kv_get, kv_set, for_carousel=True)
        if rm:
            remix_hint = (f"\nХИТ ПОСТ РЕМИКСІ (бұрын жақсы көрілген мәтінді 5-7 слайдтық карусельге тереңдет, {rm['views']} көріліс): "
                          f"«{rm['text'][:240]}»\n")
    recent = db_rows("SELECT topic, text FROM posts WHERE kind=? AND COALESCE(deleted,0)=0 AND ts>?", (CAR_KIND, int(time.time()) - 30 * 86400))
    tl = "\n".join(f"[{i}] {d} | {t or ''} | {(ex or '')[:120]} | {(w or '')[:120]} | идея: {f or ''} {tp or ''} | тег: {tg or '-'}".replace("\n", " ")
                   for i, d, t, ex, w, f, tp, u, tg in trends)
    kb_query = PROFILE.get("study_kb_query", "карусель студент диплом сессия")
    recs_ctx = recs_and_db_block(kb_query, 6, 5)
    hook_hint = _pick_winning_hook(kb_query, SEASON_PAINS[now.month], [str(x)[:100] for _, x in recent if x], recs_ctx)
    user = (
        f"Бүгін: {now:%Y-%m-%d}, {WEEKDAY_MOOD[now.weekday()]}. Аптаның {carousels_this_week(now) + 1}-карусельі.\n"
        "Тексерілген рекомендациялар мен жиналған базаға сүйеніп БІР КРЕАТИВТІ КАРУСЕЛЬ жаса (дизайнды рендерер өзі жинайды, сен мазмұн мен слайд түрлерін бересің).\n\n"
        + remix_hint
        + "ТАҢДАЛҒАН МҰҚАБА ХУКЫ БАҒЫТЫ:\n" + hook_hint + "\n\n"
        "ТРЕНД ЖУРНАЛЫ (соңғы 14 күн, әлі қолданылмаған; басымдық бер, trend_id = жақшадағы сан):\n"
        + (tl or "(бос)") + "\n"
        f"Журнал бос болса, төмендегі тексерілген рекомендациялар мен нарық посттарынан ең өзекті тақырыпты не маусымдық ауруды ал (trend_id: 0): {SEASON_PAINS[now.month]}.\n"
        "Соңғы 30 күндегі карусельдер (тақырыбын ҚАЙТАЛАМА):\n" + ("\n".join(f"- {t or ''}: {(x or '')[:100]}" for t, x in recent) or "(жоқ)") + "\n\n"
        "Қай форматтар каруселге жақсы: C (қадамдық кеңес), B (салыстыру / миф-шындық), A (уәде слайдта не жауапта ашылады).\n"
        "Слайдтарда және post_text-та баға, теңге/тг сомасын ЖАЗБА.\n\n"
        + CAROUSEL_RULES.format(
            tags=", ".join(hot_tags(10)),
            cta_caption=PROFILE.get("cta_caption", "studentswork.kz/order"),
            design_hint=_car_design_hint(),
        )
        + OWNER_RULES
        + insights_block(6)
        + knowledge_block(kb_query, 6, kinds=("fact", "example_post", "insight", "trend", "case"))
        + recs_ctx
        + "\n\nҚЫСҚА ҮЛГІ (құрылымы ғана, мәтінін көшірме; нақты карусельде 5-7 слайд):\n" + _car_example()
        + '\n\nТек JSON: {"format":"A|B|C|D","trend_id":0,"tag":"...","topic":"...","post_text":"...","promise":"","slides":[...]}'
    )
    if MY_USERNAME in es.PHOTO_REC_ACCOUNTS:
        # 5k+ viral carousel formula (pedagog_mektebi & esse.slaid.kz):
        # warm relatable 1-sentence pain hook + numbered practical steps +
        # natural service CTA at the END of BOTH post_text AND slide 6.
        _car_cta_line = (
            "Уақытыңыз тығыз болса, ҚМЖ мен ашық сабақты 100% авторлық дайындап береміз — WhatsApp профильде"
            if MY_USERNAME == "pedagog_mektebi" else
            "Уақытың тығыз болса, эссе мен презентацияны 1 минутта бастап алуға болады: https://esseslaid.kz/order"
        )
        user += (
            "\n\n5K+ ВИРАЛ КАРУСЕЛЬ ФОРМУЛАСЫ (pedagog/esse — МІНДЕТТІ):\n"
            "- Мұқабада тақырыпқа сай нақты 35мм фото, 1-слайд — сақтағың келетін өткір хук.\n"
            "- post_text құрылымы (≤ 360 таңба): 1-жолда оқырман «мынау тура мен ғой» дейтін жылы өмірлік хук + "
            "«...көмектесетін 4 тәсіл карусельде» уәдесі, ал ЕҢ СОҢҒЫ ЖОЛДА міндетті түрде қызметімізге табиғи өту жаз: "
            f"«{_car_cta_line}».\n"
            "- Соңғы CTA слайдта 1 нақты қызметті ата + CTA; теңге бағасын жазба."
        )
    feedback = ""
    samples = _market_samples()
    if content_editor.enabled(ACCOUNT):
        user += content_editor.direction(ACCOUNT, "carousel", samples)
    last_probs = ["генератор жауап қайтармады"]
    for attempt in range(3):
        _car_sys = (
            "Сен JSON генераторысың: тек таза, жарамды JSON объектісін қайтар (`{...}`). "
            "Алдына да, соңына да түсініктеме, кіріспе сөз, markdown ``` белгісін ЖАЗБА.\n\n"
            + system_prompt()
        )
        raw = claude(_car_sys, user + feedback, 4500, timeout=240, priority="high") or ""
        spec = _json_from(raw) or {}
        if not spec.get("slides"):
            print(json.dumps({"carousel_nonjson": attempt + 1, "account": MY_USERNAME, "raw_len": len(raw)}, ensure_ascii=False), flush=True)
            last_probs = ["жауап JSON емес (слайдтар жоқ)"]
            feedback = "\n\nАЛДЫҢҒЫ ЖАУАП JSON ЕМЕС ЕДІ. Тек JSON қайтар."; continue
        spec["handle"] = "@" + MY_USERNAME
        spec["theme"] = PROFILE.get("carousel_theme", "studentswork")
        spec["seed"] = f"{now:%Y%m%d%H%M%S}_{attempt}_{random.randint(100, 999)}"
        spec["post_text"], inline = split_tag(str(spec.get("post_text") or ""))
        spec["tag"] = clean_tag(spec.get("tag")) or inline or default_tag("carousel")
        if MY_USERNAME in ("pedagog_mektebi", "esse.slaid.kz") and spec.get("post_text"):
            _pt_low = spec["post_text"].lower()
            _has_cta = (
                ("whatsapp" in _pt_low or "профильде" in _pt_low)
                if MY_USERNAME == "pedagog_mektebi"
                else ("esseslaid.kz" in _pt_low)
            )
            if not _has_cta:
                _add_cta = (
                    "Уақытыңыз тығыз болса, ҚМЖ мен ашық сабақты 100% авторлық дайындап береміз — WhatsApp профильде"
                    if MY_USERNAME == "pedagog_mektebi"
                    else "Уақытың тығыз болса, эссе мен презентацияны 1 минутта бастап алуға болады: https://esseslaid.kz/order"
                )
                _cand_pt = (spec["post_text"].rstrip() + "\n\n" + _add_cta).strip()
                if len(_cand_pt) <= 380:
                    spec["post_text"] = _cand_pt
        _strip_spec_dots(spec)
        _car_scrub_leaks(spec)
        probs = _car_text_problems(spec)
        if _only_word_count_problems(probs):
            # The model was already told the exact counts and still
            # overshot — trim deterministically instead of burning another
            # attempt on the same failure.
            trimmed = _car_trim_words(spec)
            if trimmed:
                log_event("info", "carousel", f"слайд сөз саны қысқартылды: {'; '.join(trimmed)}")
                probs = _car_text_problems(spec)
        if not probs and content_editor.enabled(ACCOUNT):
            probs = content_editor.problems(_car_all_text(spec), samples, "carousel")
        if not probs:
            iid = hashlib.md5((json.dumps(spec, ensure_ascii=False) + str(time.time())).encode()).hexdigest()[:14]
            names = [f"{iid}{i:02d}" for i in range(len(spec["slides"]))]
            try:
                paths = car.render_carousel(spec, IMG_DIR, names)
                probs = list(car.ISSUES)
            except Exception as e:
                paths, probs = [], [f"рендер қатесі: {str(e)[:200]}"]
            if not probs:
                probs = carousel_vision_check(paths)
            if not content_editor.enabled(ACCOUNT) and probs and all(p.startswith(VISION_UNAVAILABLE) for p in probs):
                # Vision answered in prose twice: the deterministic checks
                # above already passed, so publish instead of losing the
                # carousel (see carousel_vision_check). Logged as a warning.
                log_event("warn", "carousel", "vision тексерісі жауап қайтармады (JSON емес, 2 әрекет) — детерминирленген тексеріспен жарияланады")
                probs = []
            if not probs:
                return {"spec": spec, "ids": names, "paths": paths, "attempts": attempt + 1}
            for p in paths:                               # drop rejected renders
                try: os.remove(p)
                except OSError: pass
        print(json.dumps({"carousel_reject": attempt + 1, "account": MY_USERNAME, "probs": probs[:4]}, ensure_ascii=False), flush=True)
        log_event("info", "carousel", f"{attempt + 1}-нұсқа өтпеді: {'; '.join(probs)[:400]}")
        last_probs = list(probs)
        feedback = ("\n\nАЛДЫҢҒЫ НҰСҚА ТЕКСЕРІСТЕН ӨТПЕДІ, мыналарды түзетіп, толық JSON-ды қайта жаз:\n- " + "\n- ".join(probs)
                    + "\nАЛДЫҢҒЫ JSON:\n" + json.dumps(spec, ensure_ascii=False)[:4000])
    raise CarouselFailedError(attempts=3, reason="; ".join(last_probs[:3]))

def _wait_container(cid, what, tries=30):
    for _ in range(tries):
        time.sleep(3)
        st = g(cid, fields="status,error_message")
        if st.get("status") == "FINISHED":
            return
        if st.get("status") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"{what} {st.get('status')}: {st.get('error_message', '')}")
    raise RuntimeError(f"{what} not ready in {tries * 3} s")

def publish_carousel(text, image_urls, tag="", role=None):
    """Carousel post: alias of publish(kind=carousel)."""
    return publish(text, image_urls=image_urls, tag=tag, role=role)

def _send_carousel(clean_text, image_urls, tag=""):
    """Threads CAROUSEL flow: IMAGE item containers (is_carousel_item) -> CAROUSEL container (topic_tag) -> publish.
    Called only by publish()."""
    t = token(); kids = []
    for u in image_urls[:20]:
        r = _retry(lambda u=u: _threads_post(f"{GRAPH}/me/threads", {"media_type": "IMAGE", "image_url": u, "is_carousel_item": "true",
                                                                     "access_token": t}))
        if not r.ok:
            raise RuntimeError(f"carousel item {r.status_code}: {r.text[:200]}")
        kids.append(r.json()["id"])
    for k in kids:
        _wait_container(k, "carousel item")
    r = create_container({"media_type": "CAROUSEL", "children": ",".join(kids), "text": clean_text, "access_token": t}, clean_tag(tag))
    if not r.ok:
        raise RuntimeError(f"carousel container {r.status_code}: {r.text[:200]}")
    cid = r.json()["id"]
    _wait_container(cid, "carousel container")
    return _publish_container(cid, clean_text, single_attempt=content_editor.enabled(ACCOUNT))

def carousel_as_text(spec):
    """Fallback: the same content as a plain text post (Threads limit 500, no trailing dot)."""
    lines = [strip_trailing_dot(spec.get("post_text", ""))]
    for sl in spec.get("slides", [])[1:-1]:
        head = strip_trailing_dot(re.sub(r"[\[\]]", "", str(sl.get("title") or sl.get("bold") or "")))
        b = strip_trailing_dot(re.sub(r"[\[\]]", "", str(sl.get("body", ""))))
        if not b and sl.get("bullets"):
            b = "; ".join(strip_trailing_dot(re.sub(r"[\[\]]", "", str(x))) for x in sl["bullets"][:3])
        elif not b and isinstance(sl.get("compare"), dict):
            c = sl["compare"]
            b = f"{c.get('good', '')}"
        if b:
            lines.append("• " + (head + ": " if head and not head.isdigit() else "") + strip_trailing_dot(b.split(". ")[0]))
    out = ""
    for l in lines:
        if len(out) + len(l) + 1 > 480:
            break
        out += ("\n" if out else "") + l
    return strip_trailing_dot(out)

def _portfolio_recent(key: str, limit: int = 10) -> list[str]:
    raw = kv_get(key) or ""
    return [x.strip() for x in str(raw).split(",") if x.strip()][:limit]


def _note_portfolio_used(used_works: list[str] | None, used_reviews: list[str] | None) -> None:
    if used_works:
        cur = [x for x in _portfolio_recent("portfolio_recent_works", 14) if x not in used_works]
        kv_set("portfolio_recent_works", ",".join(list(used_works) + cur)[:300])
    if used_reviews:
        cur = [x for x in _portfolio_recent("portfolio_recent_reviews", 12) if x not in used_reviews]
        kv_set("portfolio_recent_reviews", ",".join(list(used_reviews) + cur)[:300])


def make_portfolio_carousel_biz():
    """Role-separated pipeline: Visual Agent -> Copywriter Agent -> Editor Agent."""
    v_pkg = visual_agent.prepare_carousel(
        ACCOUNT,
        IMG_DIR,
        recent_works=_portfolio_recent("portfolio_recent_works", 10),
        recent_reviews=_portfolio_recent("portfolio_recent_reviews", 8),
    )
    c_pkg = copy_agent.polish_carousel_caption(
        ACCOUNT,
        v_pkg["spec"].get("post_text", ""),
        topic=v_pkg["spec"].get("topic", ""),
        tag=v_pkg["spec"].get("tag", ""),
    )
    verdict = editor_agent.review(ACCOUNT, c_pkg, visual_pkg=v_pkg)
    v_pkg["spec"]["post_text"] = c_pkg["text"]
    v_pkg["copy_pkg"] = c_pkg
    v_pkg["editor_verdict"] = verdict
    return v_pkg


def cmd_carousel(dry=False, portfolio=None):
    now = datetime.datetime.now(ALMATY); today = now.date().isoformat()
    if not dry:
        lim = publish_limit_reason("carousel")
        if lim == "posts_spacing":
            # Too soon after the last post: try again on a later tick (the
            # carousel window is 2 h); no attempt is spent, nothing generated.
            _throttled_warn("limit", "car_spacing_log", f"blocked: posts_spacing account={ACCOUNT} kind=carousel, қайта тексеріледі", 1800)
            return None
        if lim:
            log_event("warn", "limit", f"blocked: {lim} account={ACCOUNT} kind=carousel")
            kv_set("car_try_" + today, 2)          # no more carousel attempts today
            return None
        kv_set("car_try_" + today, int(kv_get("car_try_" + today, 0) or 0) + 1)
    use_portfolio = False
    if portfolio is True:
        use_portfolio = portfolio_studio.has_portfolio_assets()
    elif (
        portfolio is None
        and portfolio_studio.auto_works_allowed(ACCOUNT)
        and getattr(make_carousel_biz, "__module__", "") == __name__
        and portfolio_studio.has_portfolio_assets()
    ):
        _default_pf_ratio = "0.65" if MY_USERNAME in ("pedagog_mektebi", "esse.slaid.kz") else "0.75"
        try:
            p_ratio = float(os.environ.get("PORTFOLIO_CAROUSEL_RATIO", _default_pf_ratio))
        except ValueError:
            p_ratio = float(_default_pf_ratio)
        use_portfolio = p_ratio > 0 and random.random() < min(max(p_ratio, 0.0), 1.0)
    try:
        got = make_portfolio_carousel_biz() if use_portfolio else make_carousel_biz()
    except Exception as e:
        print(json.dumps({"carousel_error": str(e)[:300], "account": MY_USERNAME}, ensure_ascii=False), flush=True)
        log_event("error" if not dry else "warn", "carousel", f"карусель жасалмады: {str(e)[:300]}")
        if dry:
            raise
        if int(kv_get("car_try_" + today, 0) or 0) >= 2:     # second failure today: at least a normal text post goes out
            try:
                return cmd_post(None, False, role="trend")
            except Exception as e2:
                # Even the text fallback failed (generation empty AND the
                # template could not ship, or publish itself failed): log
                # with the reason and give up for today — the 5 plan posts
                # are unaffected, only the visual slot is lost.
                log_event("error", "carousel", f"trend fallback жарияланбады: {type(e2).__name__}: {str(e2)[:200]}")
                return None
        return None
    spec = got["spec"]; text = strip_trailing_dot(spec.get("post_text", ""))
    if dry:
        print(json.dumps({"dry": True, "paths": got["paths"], "spec": spec}, ensure_ascii=False))
        return got
    urls = [f"{public_base()}/img/{i}.png" for i in got["ids"]]
    kind = "портфолио-карусель" if spec.get("portfolio") else CAR_KIND
    tag = spec.get("tag") or default_tag("carousel")
    try:
        pid = publish_carousel(text, urls, tag)
    except (PublishUncertain, PublishRejected):
        kv_set("car_try_" + today, 2)
        raise
    except (PublishSkipped, PublishLimited) as e:
        # DRY_RUN (or a limit hit mid-flight): no text fallback, no retry today.
        kv_set("car_try_" + today, 2)
        print(json.dumps({"carousel": None, "skipped": str(e)[:200], "account": MY_USERNAME}, ensure_ascii=False))
        return None
    except Exception as e:
        if content_editor.enabled(ACCOUNT):
            raise
        log_event("warn", "carousel", f"карусель жарияланбады, мәтін жіберілді: {str(e)[:300]}")
        text = carousel_as_text(spec)
        if not text or len(text) < 20:
            # Empty spec text must never reach publish(""): no filler template, skip.
            return None
        pid = publish(text, tag=tag); kind = "карусель-мәтін"
    kv_set("car_done_" + today, pid)
    kv_set("photo_done_" + today, pid)
    if spec.get("portfolio"):
        _note_portfolio_used(got.get("used_works"), got.get("used_reviews"))
    _v = got.get("editor_verdict") or editor_agent.review(ACCOUNT, {"text": text}, visual_pkg=got if got.get("paths") else None)
    admin_gatekeeper.record_audit(
        db_exec,
        account=ACCOUNT,
        mode="carousel",
        visual_pkg=got,
        copy_pkg=got.get("copy_pkg") or {"text": text, "revisions": 0},
        editor_verdict=_v,
        decision="PUBLISHED_AUTO",
        post_id=str(pid or ""),
    )
    topic = strip_trailing_dot(spec.get("topic") or re.sub(r"[\[\]]", "", str(spec["slides"][0].get("title") or spec["slides"][0].get("bold") or "")))
    db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, topic, text, image, tag) VALUES(?,?,?,?,?,?,?)",
            (pid, int(time.time()), kind, topic, text, got["ids"][0], tag))
    db_exec("INSERT INTO topics(ts, day, kind, topic, post_id) VALUES(?,?,?,?,?)", (int(time.time()), today, kind, topic, pid))
    tid = spec.get("trend_id")
    if isinstance(tid, int) and tid > 0:
        db_exec("UPDATE trends SET used_post=? WHERE id=?", (pid, tid))
    plan_mark_posted(topic, kind, pid)
    s = load_state(); s["posts"].append(text); s["post_ids"].append(pid)
    promise = guard((spec.get("promise") or "").strip(), "post")
    if promise:
        s.setdefault("promises", []).append({"id": pid, "text": qg.fit_limit(promise, 500), "due": time.time() + random.randint(60 * 60, 100 * 60)})
    save_state(s)
    print(json.dumps({"carousel": pid, "kind": kind, "slides": len(urls), "trend_id": tid, "tag": tag, "tag_mode": LAST_TAG["mode"],
                      "text": text}, ensure_ascii=False))
    return pid


# Exact 3 v1 launch carousels to replace with fresh DB/recs-driven v2 carousels (never touch any older posts!)
OLD_V1_LAUNCH_IDS = {
    "studentswork.kz": ("18110620913364982", "v1_studentswork_diplom"),
    "esse.slaid.kz": ("17954970639083761", "v1_esse_quality"),
    "pedagog_mektebi": ("18450280840135811", "v1_pedagog_lesson"),
}

def delete_post_remote(pid):
    """Delete one of our posts: alias of publish(kind=delete) (DRY_RUN=1 deletes nothing)."""
    return publish("", delete_id=pid)

def _send_delete(pid):
    """DELETE /{id}. Called only by publish()."""
    r = _retry(lambda: _threads_delete(pid))
    if not r.ok:
        raise RuntimeError(f"delete {r.status_code}: {r.text[:240]}")
    return r.json()

def cmd_launch_carousel():
    """One-time safe v2 rollout: delete ONLY the 3 v1 launch posts if permitted, refresh recs if needed, and publish fresh DB/recs-driven v2 carousels."""
    if not carousel_enabled():
        return None
    v2_key = "v2_reposted_20261115"
    if kv_get(v2_key):
        return None
    kb_seed()
    today = datetime.datetime.now(ALMATY).date().isoformat()
    old_pid, old_kv = OLD_V1_LAUNCH_IDS.get(MY_USERNAME, ("", ""))

    # 1. Delete ONLY the exact v1 launch post (never touch any older post)
    if old_pid and not kv_get("v2_deleted_" + old_pid):
        try:
            res = delete_post_remote(old_pid)
            db_exec("UPDATE posts SET deleted=1 WHERE id=?", (old_pid,))
            s = load_state()
            if old_pid in s.get("post_ids", []):
                idx_old = s["post_ids"].index(old_pid)
                s["post_ids"].pop(idx_old)
                if idx_old < len(s.get("posts", [])):
                    s["posts"].pop(idx_old)
                save_state(s)
            print(json.dumps({"launch_delete": old_pid, "ok": True, "res": res}, ensure_ascii=False), flush=True)
            log_event("info", "carousel", f"deleted old v1 launch {old_pid}")
        except Exception as e:
            err = str(e)[:240]
            print(json.dumps({"launch_delete": old_pid, "ok": False, "error": err}, ensure_ascii=False), flush=True)
            log_event("warn", "carousel", f"delete v1 launch {old_pid} skipped/failed: {err}")
            if isinstance(e, PublishSkipped):
                return None   # DRY_RUN: nothing deleted, keep the one-time launch for a real run
        kv_set("v2_deleted_" + old_pid, "done")
    if old_pid and kv_get("car_done_" + today) == old_pid:
        kv_set("car_done_" + today, "")
    if int(kv_get("car_try_" + today, 0) or 0) > 0:
        kv_set("car_try_" + today, "0")

    # 2. Ensure live checked recommendations & trends exist before creating DB/recs-driven carousel
    mk_cnt = (db_rows("SELECT COUNT(*) FROM market_posts WHERE ts>?", (int(time.time()) - 14 * 86400,)) or [(0,)])[0][0]
    tr_cnt = len(trend_log(14, unused_only=True))
    if mk_cnt < 3 or tr_cnt < 1:
        log_event("info", "carousel", f"refreshing market/trends before v2 launch (mk={mk_cnt}, tr={tr_cnt})")
        try:
            study_session_now(force=True)
        except Exception as e:
            log_event("warn", "carousel", f"study_session_now failed before v2 launch: {str(e)[:200]}")

    # 3. Generate and publish a fresh creative v2 carousel from DB & checked recommendations
    pid = cmd_carousel(dry=False)
    if isinstance(pid, str) and pid:
        kv_set(v2_key, pid)
        if old_kv and not kv_get("launch_car_" + old_kv):
            kv_set("launch_car_" + old_kv, pid)
        print(json.dumps({"v2_launch_carousel": pid, "account": MY_USERNAME}, ensure_ascii=False), flush=True)
        return pid
    return None

# ---------------- 5. month plan: mark days as posted ----------------

def plan_mark_posted(topic, kind, pid):
    try:
        p = load_cplan(); day = datetime.datetime.now(ALMATY).date().isoformat()
        for d in p.get("days", []):
            if d.get("date") == day:
                d.setdefault("posted", []).append({"topic": topic, "kind": kind, "id": pid, "ts": int(time.time())})
                save_cplan(p); return
    except Exception as e:
        print(json.dumps({"plan_mark_error": str(e)[:120]}))


def _extract_post_id(ref):
    s = str(ref or "").strip()
    if re.fullmatch(r"\d{10,25}", s):
        return s
    m = re.search(r"(?:post_id=|media\?id=|/)(\d{12,25})(?:[/?&#]|$)", s)
    return m.group(1) if m else ""


def _fetch_threads_url_meta(url):
    """Best-effort read of public OG description & handle from a Threads URL (no auth bypass)."""
    import html as _html
    m_u = re.search(r"threads\.(?:net|com)/@([A-Za-z0-9._]+)", url or "")
    handle = m_u.group(1) if m_u else ""
    try:
        r = requests.get(url, timeout=6, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "kk,ru,en"})
        if not r.ok or "text/html" not in (r.headers.get("content-type") or "").lower():
            return "", handle
        body = r.text[:150000]
        for pat in (
            r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']{8,1500})["\']',
            r'<meta[^>]+content=["\']([^"\']{8,1500})["\'][^>]+property=["\']og:description["\']',
        ):
            m = re.search(pat, body, re.I)
            if m:
                desc = _html.unescape(m.group(1)).strip()
                desc = re.sub(r"^\d+\s+Likes,\s+\d+\s+Replies[^:]*:\s*", "", desc).strip()
                if len(desc) >= 8 and "log in" not in desc.lower():
                    return desc[:1000], handle
    except Exception:
        pass
    return "", handle


def cmd_manual_reply(post_ref="", post_text="", username="", answer_override="", send=False):
    ref = str(post_ref or "").strip()
    pid = _extract_post_id(ref)
    author = re.sub(r"[^A-Za-z0-9._]", "", str(username or "").strip().lstrip("@"))[:40]
    txt = str(post_text or "").strip()
    link = ref if ref.startswith(("http://", "https://")) else ""
    if pid and not txt:
        try:
            meta = g(pid, fields="id,text,username,permalink,timestamp")
            txt = (meta.get("text") or "").strip()
            author = author or (meta.get("username") or "")
            link = meta.get("permalink") or link
        except Exception as e:
            return {"ok": False, "error": _mask(str(e))[:240]}
    elif link and not txt:
        fetched_txt, h = _fetch_threads_url_meta(link)
        txt = fetched_txt or txt
        author = author or h
    elif link and not author:
        m_u = re.search(r"threads\.(?:net|com)/@([A-Za-z0-9._]+)", link)
        author = (m_u.group(1) if m_u else "") or author
    if not txt and not answer_override:
        return {"ok": False, "error": "Пост мәтіні бос: Threads сандық ID не пост мәтінін енгізіңіз"}
    ans = str(answer_override or "").strip()
    if not ans:
        kb = knowledge_block(txt[:300], n=5)
        user_p = (
            f"ҰСЫНЫСТАҒЫ (РЕКОМЕНДАЦИЯДАҒЫ) ПОСТ{' (@' + author + ')' if author else ''}:\n{txt[:700]}\n\n"
            f"{kb}\n"
            "Осы посттың астына табиғи, нақты пайдалы қысқа комментарий жаз (2–4 сөйлем, 180–280 таңба). "
            "Алдымен сұрағына/мәселесіне 1–2 нақты кеңес бер, спам жасама, соңында жылы әрі биязы түрде көмектесе алатыныңды, "
            "қажет болса профильдегі WhatsApp-қа жазуға болатынын айт. Пост қай тілде (қазақша / орысша / аралас) болса, сол тілде жауап бер. "
            "Сілтеме (http/wa.me) және нөмір қоспа, соңына нүкте қойма."
        )
        raw = claude(system_prompt(), user_p, 500, fast=True)
        ans = guard(reviewed(raw, "Threads рекомендациядағы постқа outreach жауап"), "outreach")
        if not ans or ans.strip().upper() == "SKIP":
            return {"ok": False, "error": "Жауап құрастырылмады, қайта көріңіз"}
    else:
        ans = guard(ans, "outreach")
    ans = qg.fit_limit(ans.replace("[OWNER]", "").strip(), 480)
    if send and pid:
        cid = publish(ans, reply_to=pid, role="owner")   # owner's manual reply from admin: no reply limit
        rec = {"id": pid, "text": txt, "username": author or "manual", "permalink": link}
        _lead_save(rec, "manual", 1, "kk", "", ans, cid, "commented")
        _shared_outreach_mark(pid, author or "manual")
        return {"ok": True, "published": True, "comment_id": cid, "post_id": pid,
                "username": author, "permalink": link, "text": txt, "answer": ans}
    return {"ok": True, "published": False, "reason": "" if not send else "no_numeric_id",
            "post_id": pid, "username": author, "permalink": link, "text": txt, "answer": ans}


def cmd_post_media(image_path, caption="", tag="", send=False):
    """Turn a user-uploaded photo/meme into a Threads image post with Vision-crafted caption."""
    if not image_path or not os.path.exists(image_path):
        return {"ok": False, "error": "Сурет файлы табылмады"}
    from PIL import Image
    import io as _io
    with open(image_path, "rb") as _f:
        raw = _f.read()
    blocks = _normalize_img_bytes(raw)[:1]
    os.makedirs(IMG_DIR, exist_ok=True)
    iid = hashlib.md5(raw[:4096] + str(time.time()).encode()).hexdigest()[:14]
    out_png = os.path.join(IMG_DIR, iid + ".png")
    try:
        im = Image.open(_io.BytesIO(raw)).convert("RGB")
        im.thumbnail((1440, 1800))
        im.save(out_png, format="PNG", optimize=True)
    except Exception:
        with open(out_png, "wb") as _f:
            _f.write(raw)

    cap = str(caption or "").strip()
    tg = clean_tag(tag)
    if not cap:
        tags_list = ", ".join(hot_tags(8))
        ask = (
            "Иесі саған осы фото/мемді жіберді — соған дәл келетін ТІРІ Threads пост мәтінін жаз.\n"
            "Талаптар: 1-2 қысқа сөйлем (280 таңбадан аз), табиғи қазақша не орынды орыс сөзі аралас, ең соңында нүкте (.) жоқ, "
            "суреттің өзін роботша сипаттама — мем/эмоция/өмірлік ситуацияны іліп әкетіп аудиторияға сұрақ не тезис таста.\n"
            f"Ең соңғы жолға: TAG: <тег> ({tags_list} ішінен ең сай 1 тег)."
        )
        raw_cap = claude(system_prompt(), [{"type": "text", "text": ask}] + blocks, 500, priority="high") or ""
        body, t2 = split_tag(raw_cap)
        cap = qg.fit_limit(strip_trailing_dot(guard(reviewed(body, "Threads фото/мем посты"), "post") or body), 480)
        tg = tg or t2 or default_tag("trend")
    if not cap:
        return {"ok": False, "error": "Мәтін құрастырылмады"}
    if send:
        if not public_base():
            return {"ok": False, "error": "PUBLIC_URL орнатылмаған"}
        pid = publish_image(cap, f"{public_base()}/img/{iid}.png", tg, role="owner")   # owner's photo: no limits
        db_exec("INSERT OR REPLACE INTO posts(id, ts, kind, topic, text, image, tag) VALUES(?,?,?,?,?,?,?)",
                (pid, int(time.time()), "фото/мем", tg, cap, iid, tg))
        return {"ok": True, "published": True, "post_id": pid, "img_id": iid, "caption": cap, "tag": tg}
    return {"ok": True, "published": False, "img_id": iid, "caption": cap, "tag": tg}

def cmd_owner_draft(ask=""):
    """Owner's /post request from Telegram: the agent writes the post itself (drafts + judge + rules) and makes the card.
    Publishes nothing. Prints {ok, text, kind, tag, img_id, img_url}."""
    OWNER_ASK["v"] = (ask or "").strip()
    LAST_META.update(idea_index=None, idea_day="", kind="", topic="", poll=None, tag="", trend_id=None, role="owner", quote_post_id="",
                     drafts=0, judge="", question_id="", case_id="", sequel_of="", rubric="", promo=None)
    try:
        text = humanize(make_post("owner")).replace("[OWNER]", "").strip()
    except Exception as e:
        return {"ok": False, "error": str(e)[:240]}
    kind = LAST_META.get("kind") or LAST_KIND["v"]
    tag = (LAST_META.get("tag") or default_tag("owner")) if is_biz() else ""
    head = re.split(r"\n\s*---\s*\n", text)[0].strip()
    img_id = ""
    if public_base() and not LAST_META.get("poll"):
        try:
            img_id = make_card(text if ("\n" in text and len(text) <= 520) else head, kind=kind, topic=LAST_META.get("topic") or "") or ""
        except Exception as e:
            log_event("warn", "image", f"owner card: {str(e)[:200]}")
    return {"ok": True, "text": text, "kind": kind, "tag": tag, "drafts": LAST_META.get("drafts") or 0,
            "judge": (LAST_META.get("judge") or "")[:200], "img_id": img_id,
            "img_url": f"{public_base()}/img/{img_id}.png" if img_id else ""}

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        print(__doc__); sys.exit(1)
    if a[0] == "draft": cmd_draft()
    elif a[0] == "post":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        cmd_post(a[a.index("--text") + 1] if "--text" in a else None, delay="--now" not in a,
                 role=(_opt("--role") or None), img_id=_opt("--img"), kind_hint=_opt("--kind"))
    elif a[0] == "owner_draft":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        print(json.dumps(cmd_owner_draft(_opt("--ask")), ensure_ascii=False))
    elif a[0] == "case_add":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        _cid = case_add(_opt("--text"), image=_opt("--image"), source="tg")
        print(json.dumps({"ok": bool(_cid), "case_id": _cid, "queued": db_rows("SELECT COUNT(*) FROM cases WHERE status='new'")[0][0]}))
    elif a[0] == "draft_review":
        args = a[1:a.index("--account")] if "--account" in a else a[1:]
        if len(args) not in (0, 2):
            sys.exit("draft_review [ID published|rejected]")
        print(json.dumps(draft_review(*args), ensure_ascii=False))
    elif a[0] == "publish_draft":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        print(json.dumps(cmd_publish_draft(_opt("--id")), ensure_ascii=False))
    elif a[0] == "regen_draft":
        _opt = lambda k, d="": (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else d)
        print(json.dumps(cmd_regen_draft(_opt("--id"), reason=_opt("--reason", "")), ensure_ascii=False))
    elif a[0] == "add_source":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        _fpath = _opt("--file")
        _raw = open(_fpath, encoding="utf-8", errors="ignore").read() if (_fpath and os.path.exists(_fpath)) else _opt("--text")
        _added = knowledge_hub.ingest_text_source(_raw, MY_USERNAME, kb_add, source_name=_opt("--source") or "tg")
        print(json.dumps({"ok": True, "added": _added, "account": MY_USERNAME}, ensure_ascii=False))
    elif a[0] == "questions":
        _added = harvest_questions()
        print(json.dumps({"added": _added, "unused": [r[0] for r in db_rows(
            "SELECT text FROM questions WHERE COALESCE(used_post,'')='' ORDER BY ts DESC LIMIT 15")]}, ensure_ascii=False))
    elif a[0] == "reply": cmd_reply(dry="--dry" in a)
    elif a[0] == "followups": cmd_followups()
    elif a[0] == "outreach": cmd_outreach()
    elif a[0] == "scout": print(json.dumps(cmd_scout(dry="--dry" in a), ensure_ascii=False))
    elif a[0] == "learn": cmd_learn()
    elif a[0] == "refresh": cmd_refresh()
    elif a[0] == "stats": cmd_stats()
    elif a[0] == "monthplan": print(json.dumps(cmd_monthplan(force="--force" in a), ensure_ascii=False))
    elif a[0] == "today": print(json.dumps(cmd_today(force=True), ensure_ascii=False))
    elif a[0] == "db": cmd_db()
    elif a[0] == "editorial_report": print(json.dumps(editorial_report(datetime.datetime.now(ALMATY)), ensure_ascii=False))
    elif a[0] == "editorial_outcome":
        if len(a) == 6 and a[4] == "--account":
            a = a[:4]
        if len(a) != 4:
            sys.exit("editorial_outcome POST_ID REFERENCE lead|paid")
        with contextlib.closing(db()) as conn:
            editorial_insights.record_outcome(conn, ACCOUNT, *a[1:])
        print(json.dumps({"ok": True}))
    elif a[0] == "study": print(json.dumps(study_session_now(force=True), ensure_ascii=False))
    elif a[0] == "seed": print(json.dumps(kb_seed(force="--force" in a), ensure_ascii=False))
    elif a[0] == "token": print(json.dumps(token_maint(), ensure_ascii=False))
    elif a[0] == "carousel": cmd_carousel(dry="--dry" in a, portfolio=True if "--portfolio" in a else None)
    elif a[0] == "portfolio": cmd_carousel(dry="--dry" in a, portfolio=True)
    elif a[0] == "agents_status": print(json.dumps(admin_gatekeeper.pipeline_summary(db_rows, 24), ensure_ascii=False))
    elif a[0] == "analyze_competitors": print(json.dumps(competitor_analyst.run_analysis(db_rows, kv_set, account=ACCOUNT), ensure_ascii=False))
    elif a[0] == "trends_brief": print(json.dumps(trend_scout.collect_trends(db_rows, ACCOUNT), ensure_ascii=False))
    elif a[0] == "scan_leads":
        print(json.dumps(lead_manager.scan_hot_leads(
            ACCOUNT, db_rows, kv_get_fn=kv_get, kv_set_fn=kv_set,
            notify_fn=lambda key, text: tg_alert(key, text, wait=True),
        ), ensure_ascii=False))
    elif a[0] == "trends": cmd_trends()
    elif a[0] == "evolve":
        print(json.dumps(evolve.weekly_evolve(BASE, MY_USERNAME, PROFILE, db_rows, kv_get, kv_set, kb_add, claude, tg_alert, SCORE, force=True), ensure_ascii=False))
    elif a[0] == "post_media":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        print(json.dumps(cmd_post_media(_opt("--image"), caption=_opt("--caption"), tag=_opt("--tag"), send="--send" in a), ensure_ascii=False))
    elif a[0] == "quote": cmd_post(delay=False, role="quote")
    elif a[0] == "manual_reply":
        _opt = lambda k: (a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else "")
        res = cmd_manual_reply(post_ref=_opt("--ref"), post_text=_opt("--text"),
                               username=_opt("--user"), answer_override=_opt("--answer"), send="--send" in a)
        print(json.dumps(res, ensure_ascii=False))
    elif a[0] == "diag_search":
        kw = a[1] if len(a) > 1 and not a[1].startswith("--") else "эссе"
        if not kw_take("study"):
            print(json.dumps({"ok": False, "error": "study keyword search daily limit reached"}))
        else:
            try:
                res = g("keyword_search", q=kw, search_type="TOP", fields="id,text,username,timestamp,permalink").get("data", [])
                _kw_scope(res, kw)
                print(json.dumps({
                    "ok": True, "kw": kw, "total": len(res),
                    "mine": sum(1 for p in res if p.get("username") == MY_USERNAME),
                    "foreign": sum(1 for p in res if p.get("username") and p.get("username") != MY_USERNAME),
                    "sample": [{"user": p.get("username"), "text": (p.get("text") or "")[:120]} for p in res[:5]],
                }, ensure_ascii=False))
            except Exception as e:
                print(json.dumps({"ok": False, "error": str(e)[:240]}, ensure_ascii=False))
