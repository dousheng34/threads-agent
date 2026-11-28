"""Muse — meta-agent that studies the account's own Threads posts and tunes the writer.

What it does (once a day per account, one Claude call, deterministic fallback):
  1. Reads the last 7 days of OWN posts + their stats from the local DB.
  2. Finds what makes them feel robotic: template shapes, repeated openings,
     informal "сен" on the teacher account, CTA overload, truncated endings.
  3. Saves compact rules + a ban-list into kv (`muse_lessons`, `muse_ban`).
  4. `muse_block()` is injected into every writing prompt, and `gate()` is a
     pre-publish check that rejects drafts that match a known robotic shape.

Pure python + injected callables, so it is unit-testable without Claude/network.
"""
from __future__ import annotations

import json
import random
import re
import time

# 48 verified 2026 AI & academic tools (strictly rotated with 15-post cooldown; NO Gamma/Canva/Kahoot/Wordwall).
AI_TOOLS_TEACHER: list[tuple[str, str]] = [
    ("Diffit", "мәтінді сынып деңгейіне сай бейімдеп, сұрақ құрастырады"),
    ("MagicSchool AI", "сабақ жоспары, саралау тапсырмасы мен рубрика жинайды"),
    ("Brisk Teaching", "Google Docs ішінде оқушы жұмысына жылдам кері байланыс береді"),
    ("Curipod", "интерактив слайд пен сабақ ортасындағы сауалнама жасайды"),
    ("Twee", "мәтін не YouTube видеодан дайын жаттығу мен сұрақ шығарады"),
    ("Eduaide.ai", "exit ticket, графикалық органайзер мен топтық тапсырма береді"),
    ("SchoolAI", "оқушыларға қауіпсіз жеке ЖИ-кеңістік ашып береді"),
    ("Khanmigo", "күрделі тақырыпты оқушы деңгейімен түсіндіретін сабақ көмекшісі"),
    ("QuestionWell", "кез келген мәтіннен оқу мақсатына сай тест сұрақтарын жасайды"),
    ("Conker.ai", "сынып деңгейіне сай дайын квизді Google Forms-қа бірден шығарады"),
    ("ClassPoint", "PowerPoint ішінде сабақ үстінде интерактив викторина қосады"),
    ("Almanack", "жұмыс парағы мен сабақ сценарийін бір терезеде жинайды"),
    ("PhET Colorado", "физика, химия, биологиядан тегін виртуал тәжірибелер"),
    ("GeoGebra", "математика мен геометрияны экранда тірі көрсетеді"),
    ("Graspable Math", "алгебралық теңдеулерді экранда қолмен қозғалтып шешуге көмектеседі"),
    ("Suno", "қиын ереже не тарихи датаны есте қалатын әнге айналдырады"),
    ("ElevenLabs", "мәтінді таза дикциямен аудиоға айналдырып тыңдатуға болады"),
    ("Ideogram", "ішіндегі мәтіні бұзылмайтын көрнекілік пен плакат жасайды"),
    ("Whimsical AI", "сабақ құрылымын бір батырмамен интеллект-картаға айналдырады"),
    ("Excalidraw", "тақтада қолмен сызғандай түсінікті схемалар жасайды"),
    ("Plickers", "оқушыда телефон болмаса да карточкамен жылдам тест алады"),
    ("Flippity", "Google кестеден дайын ойын, рулетка мен викторина жасайды"),
    ("Tldraw", "сабақта бірден сызып көрсететін жеңіл онлайн тақта"),
    ("Quizgecko", "оқулық бетінен не PDF-тен автоматты тест пен флешкарта жасайды"),
]

AI_TOOLS_STUDENT: list[tuple[str, str]] = [
    ("Consensus", "тек рецензияланған ғылыми мақалалардан дәлелді жауап іздейді"),
    ("Elicit", "ондаған мақаланы бір кестеге салыстырып шығарып береді"),
    ("SciSpace", "күрделі ағылшынша PDF-мақаланы қарапайым тілмен түсіндіреді"),
    ("Connected Papers", "бір мақаладан бүкіл байланысты зерттеулер картасын сызады"),
    ("ResearchRabbit", "тақырыбыңа сай жаңа зерттеулерді автоматты жинап отырады"),
    ("Litmaps", "дереккөздердің жылдар бойынша даму картасын көрсетеді"),
    ("Scite.ai", "дәйексөзді қай ғалым қолдағанын, қайсысы сынағанын көрсетеді"),
    ("Paperpal", "академиялық мәтіннің тілі мен құрылымын журнал деңгейінде өңдейді"),
    ("Jenni.ai", "ғылыми бөлім жоспарын құрып, нақты сілтеме ұсынады"),
    ("DeepL Write", "орысша/ағылшынша мәтінді табиғи академиялық стильге келтіреді"),
    ("LanguageTool", "көптілді грамматика мен пунктуация қатесін дәл ұстайды"),
    ("Genspark", "тақырып бойынша әртүрлі көзден жинақталған таза шолу беті"),
    ("Kimi.ai", "200 беттік кітап не PDF-ті бірден оқып, тезисін шығарады"),
    ("Julius AI", "деректер мен кестені жүктесең, статистикалық график пен есебін шығарады"),
    ("Anki", "емтихан билеттерін интервалды қайталау арқылы тез жаттатады"),
    ("Obsidian", "диплом деректері мен конспектілерді өзара байланыстырып сақтайды"),
    ("Flourish", "зерттеу сандарынан баспа сапасындағы интерактив диаграмма жасайды"),
    ("Datawrapper", "кесте мен статистиканы таза, оқылымды графикке айналдырады"),
    ("Semantic Scholar", "әр ғылыми мақалаға 1 сөйлемдік TLDR түйін береді"),
    ("OpenAlex", "ашық ғылыми база: автор, жыл, журнал және DOI іздеу"),
    ("Our World in Data", "диплом мен мақалаға тексерілген әлемдік статистика"),
    ("Whimsical AI", "жоба мен зерттеу құрылымын тез блок-схемаға түсіреді"),
    ("Excalidraw", "қорғау слайдына арналған таза концепт-схема салады"),
    ("Suno", "жаттауға қиын терминдерді қысқа аудио/трекке айналдырады"),
]

_EXTRA_COOLDOWN_TOOLS = ("Perplexity", "NotebookLM", "Napkin AI", "Napkin")
COOLDOWN_TOOL_NAMES: tuple[str, ...] = tuple(dict.fromkeys(
    [nm for nm, _ in AI_TOOLS_TEACHER + AI_TOOLS_STUDENT] + list(_EXTRA_COOLDOWN_TOOLS)
))

CLICHE_CLUSTERS: dict[str, re.Pattern] = {
    "ойдан шығарылған ғалым": re.compile(
        r"(?:жоқ\s+ғалым|ойдан\s+шығар\w*\s+(?:\d+\s*)?ғалым|өмірде\s+болмаған\s+(?:\d+\s*)?ғалым|профессор\s+каримов|3\s+ғалым)",
        re.I,
    ),
    "жалған 85% статистика": re.compile(r"85%\s*(?:студент|адам|қайдан)", re.I),
    "костюм + көзілдірік формуласы": re.compile(
        r"(?:костюм.{0,50}көзілдірік|көзілдірік.{0,50}костюм|костюм\s+киіп\s+кел)",
        re.I | re.S,
    ),
    "40 мин сабаққа 3 сағат": re.compile(
        r"(?:40\s*мин\w*.{0,35}3\s*сағ|3\s*сағ\w*.{0,35}40\s*мин)",
        re.I | re.S,
    ),
    "түс таңдауға 40 минут": re.compile(r"түс\w*\s+таңда\w*.{0,35}40\s*мин", re.I | re.S),
    "1 диаграмма + 2 кесте": re.compile(
        r"(?:1\s*диаграмма.{0,25}2\s*кесте|2\s*кесте.{0,25}1\s*диаграмма)",
        re.I | re.S,
    ),
    "жұмыс істесең летник": re.compile(r"жұмыс\s+істесең.{0,25}летник", re.I),
    "дедлайнға 15 минут": re.compile(r"15\s*мин\w*\s+қалғанда", re.I),
    "6-сынып ҚМЖ балабақша/магистратура": re.compile(r"6-?сынып.{0,45}(?:балабақша|магистратура)", re.I | re.S),
}

def _tool_match_key(name: str) -> str:
    low = name.strip().lower()
    if low == "napkin ai":
        return "napkin"
    if low in ("whimsical ai", "conker.ai", "jenni.ai", "scite.ai", "kimi.ai", "eduaide.ai", "phet colorado"):
        return low.split(".")[0].split()[0]
    if low == "magicschool ai":
        return "magicschool"
    return low


def pick_fresh_tools(account: str = "", recent_posts: list[str] | None = None, n: int = 4) -> list[tuple[str, str]]:
    """Return `n` verified 2026 tools NOT used in the last 20 posts."""
    pool = list(AI_TOOLS_TEACHER if "pedagog" in str(account or "").lower() else AI_TOOLS_STUDENT)
    recent_list = [str(p or "").lower() for p in (recent_posts or [])[-20:]]
    recent_blob = "\n".join(recent_list)
    fresh = [item for item in pool if _tool_match_key(item[0]) not in recent_blob]
    random.shuffle(fresh)
    if len(fresh) >= n:
        return fresh[:n]
    # Rank remaining tools by oldest last occurrence
    def _recency(item):
        key = _tool_match_key(item[0])
        for idx in range(len(recent_list) - 1, -1, -1):
            if key in recent_list[idx]:
                return idx
        return -1

    used = [item for item in pool if item not in fresh]
    used.sort(key=_recency)
    return (fresh + used)[:n]

# Shapes of the old deterministic fallback templates and other proven "bot" tells.
TEMPLATE_PATTERNS = [
    r"—\s*сенде қалай\?",
    r"сіздің мектепте қалай өтеді",
    r"жауабын бірге табайық",
    r"дегенде бірден есіңе не түседі",
    r"менікі\s*—\s*соңғы түнгі дедлайн",
    r"күніне бір бөлікті бітір",
    r"десе,\s*жексенбі кешкі дайындық бірден еске түседі",
    r"қай жері қиын екенін жазып кет",
    r"ең көп уақыт алатын тұсын жаза кетіңізші",
]
_OPENING_QUOTED_TEMPLATE = re.compile(r"^«[^»]{2,60}»\s*(—|дегенде|десе)\s")
_INFORMAL_SEN = re.compile(r"(?<![а-яәғқңөұүһі])(сен|сенде|сенің|сені|саған|жазып кет|көр)(?![а-яәғқңөұүһі])", re.I)
_NO_END = re.compile(r"[\wәғқңөұүһі]$", re.I)

KV_LESSONS = "muse_lessons"
KV_BAN = "muse_ban"
KV_TS = "muse_ts"
KV_REPORT = "muse_report"


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", (text or "").lower())


def _opening(text: str, n: int = 5) -> str:
    return " ".join(_words(text)[:n])


def template_hits(text: str) -> list[str]:
    t = (text or "").strip()
    hits = [p for p in TEMPLATE_PATTERNS if re.search(p, t, re.I)]
    if _OPENING_QUOTED_TEMPLATE.search(t):
        hits.append("«тақырып» — … үлгісінде басталу")
    return hits


def gate(text: str, account: str = "", extra_ban: list[str] | None = None, recent_posts: list[str] | None = None) -> list[str]:
    """Pre-publish human-ness, semantic cliché & tool cooldown check."""
    probs = []
    hits = template_hits(text)
    if hits:
        probs.append("шаблон/ботқа ұқсас құрылым: " + "; ".join(h[:40] for h in hits[:2]))
    low = (text or "").lower()
    for b in (extra_ban or [])[:20]:
        b = str(b).strip().lower()
        if len(b) >= 6 and b in low:
            probs.append(f"Muse тыйымы: «{b[:40]}»")
            break
    if account == "pedagog_mektebi" and _INFORMAL_SEN.search(text or ""):
        probs.append("мұғалімге «сен» емес, сыйлы «сіз» қолдан")
    if recent_posts:
        recent_win = "\n".join(str(p or "") for p in recent_posts[-15:])
        for label, rx in CLICHE_CLUSTERS.items():
            if rx.search(text or "") and rx.search(recent_win):
                probs.append(f"«{label}» ойы соңғы посттарда қайталанды — мүлде басқа жаңа жағдай/тақырып жаз")
                break
        recent_tool_blob = "\n".join(str(p or "") for p in recent_posts[-12:]).lower()
        seen_keys: set[str] = set()
        found_tools: list[str] = []
        repeated_tools: list[str] = []
        for nm in COOLDOWN_TOOL_NAMES:
            k = _tool_match_key(nm)
            if k in seen_keys:
                continue
            if re.search(r"(?<![a-z0-9])" + re.escape(k), low):
                seen_keys.add(k)
                found_tools.append(nm)
                if k in recent_tool_blob:
                    repeated_tools.append(nm)
        if len(repeated_tools) >= 2 or (len(found_tools) == 1 and len(repeated_tools) == 1):
            probs.append(
                f"бұл ЖИ құралдары соңғы посттарда болды ({', '.join(repeated_tools[:3])}) — басқа жаңа 2026 құралдарды қолдан"
            )
    return probs


def audit_week(db_rows, now_ts: float | None = None, days: int = 7) -> dict:
    """Deterministic weekly audit of the account's own posts."""
    now_ts = now_ts or time.time()
    rows = db_rows(
        "SELECT id, ts, kind, text, views, likes, replies, reposts, shares FROM posts "
        "WHERE COALESCE(deleted,0)=0 AND ts>? ORDER BY ts DESC LIMIT 80",
        (int(now_ts - days * 86400),),
    ) or []
    posts = [dict(id=r[0], ts=r[1], kind=r[2] or "", text=r[3] or "", views=r[4] or 0,
                  likes=r[5] or 0, replies=r[6] or 0, reposts=r[7] or 0, shares=r[8] or 0) for r in rows]
    tmpl = [p for p in posts if template_hits(p["text"])]
    cta_rx = re.compile(r"whatsapp|esseslaid\.kz|studentswork\.kz/order|тапсырыс", re.I)
    cta = [p for p in posts if cta_rx.search(p["text"])]
    seen: dict[str, int] = {}
    for p in posts:
        o = _opening(p["text"])
        if o:
            seen[o] = seen.get(o, 0) + 1
    repeats = [o for o, c in seen.items() if c >= 2]
    truncated = [p for p in posts if len(p["text"]) > 40 and _NO_END.search(p["text"].strip())
                 and not re.search(r"[?!…\)😅🙃📌☺️]$", p["text"].strip())]
    ranked = sorted([p for p in posts if p["views"] > 0],
                    key=lambda p: (p["shares"] * 4 + p["reposts"] * 3 + p["replies"] * 2 + p["likes"]) / max(p["views"], 1),
                    reverse=True)
    by_kind: dict[str, list[int]] = {}
    for p in posts:
        by_kind.setdefault(p["kind"] or "-", []).append(p["views"])
    kind_avg = {k: round(sum(v) / len(v)) for k, v in by_kind.items() if v}
    return {
        "n": len(posts),
        "template_posts": len(tmpl),
        "template_samples": [p["text"][:140] for p in tmpl[:4]],
        "cta_ratio": round(len(cta) / len(posts), 2) if posts else 0.0,
        "repeated_openings": repeats[:6],
        "truncated": len(truncated),
        "best": [dict(kind=p["kind"], views=p["views"], shares=p["shares"], text=p["text"][:200]) for p in ranked[:3]],
        "worst": [dict(kind=p["kind"], views=p["views"], text=p["text"][:160]) for p in ranked[-3:]] if len(ranked) > 3 else [],
        "kind_avg_views": kind_avg,
    }


def _baseline_rules(report: dict, account: str) -> list[str]:
    rules = [
        "Әр пост жаңа, нақты бір жағдайдан басталсын (нақты сан, нақты сахна, нақты қате) — ««Тақырып» — сенде қалай?» үлгісі ТЫЙЫМ.",
        "Білім қорындағы нақты фактіні (ереже, мерзім, кейс, прайс-логика) кемі бір рет қолдан, ойдан жалпы сөз жазба.",
        "Сұрақпен аяқтасаң, сұрақ дәл осы постың ойына қатысты болсын, жалпы «сіздерде қалай?» емес.",
    ]
    if report.get("cta_ratio", 0) > 0.5:
        rules.append("Соңғы аптада посттардың жартысынан көбінде сату CTA-сы болды — органикалық посттарға CTA қоспа.")
    if report.get("repeated_openings"):
        rules.append("Бірдей басталған посттар бар, бірінші 5 сөзді қайталама: " + "; ".join(report["repeated_openings"][:3]))
    if account == "pedagog_mektebi":
        rules.append("Мұғалімге тек сыйлы «сіз», «сен/сенде» жазба.")
    return rules


def build_lessons(report: dict, account: str, claude_fn, knowledge_text: str = "") -> dict:
    """One Claude call -> {"rules": [...], "ban": [...]}; deterministic fallback on any failure."""
    base = {"rules": _baseline_rules(report, account), "ban": []}
    if not report.get("n"):
        return base
    system = (
        "Сен Muse — Threads аккаунтының мета-редакторысың. Соңғы аптадағы өз посттарын оқып, "
        "жазушы агентке НАҚТЫ түзетулер бересің. Тек JSON қайтар."
    )
    user = (
        f"Аккаунт: @{account}\nАудит: {json.dumps(report, ensure_ascii=False)[:3500]}\n"
        + (f"Білім қорынан үзінді:\n{knowledge_text[:1200]}\n" if knowledge_text else "")
        + 'JSON: {"rules":["5-8 қысқа нақты ереже қазақша: нені тоқтат, нені көбірек жаз"],'
        '"ban":["жазушы енді қайталамауы керек 3-8 нақты сөз тіркесі/құрылым, 6+ таңба"]}\n'
        "Үздік посттардың неге жұмыс істегенін ескер, шаблонды/ботқа ұқсас фразаларды ban тізіміне қос."
    )
    try:
        raw = claude_fn(system, user, 900) or ""
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0)) if m else {}
        rules = [str(x).strip() for x in (data.get("rules") or []) if str(x).strip()][:8]
        ban = [str(x).strip() for x in (data.get("ban") or []) if len(str(x).strip()) >= 6][:8]
        if rules:
            base["rules"] = rules
        if not ban and report.get("repeated_openings"):
            ban = [o for o in report["repeated_openings"] if len(o) >= 6][:4]
        base["ban"] = ban
    except Exception:
        pass
    return base


def muse_block(kv_get) -> str:
    try:
        rules = json.loads(kv_get(KV_LESSONS, "[]") or "[]")
    except Exception:
        rules = []
    if not rules:
        return ""
    return ("\n\nMUSE ТҮЗЕТУЛЕРІ (соңғы аптадағы өз посттарыңды талдаудан, МІНДЕТТІ орында):\n"
            + "\n".join(f"- {r}" for r in rules[:8]) + "\n")


def ban_list(kv_get) -> list[str]:
    try:
        return [str(x) for x in json.loads(kv_get(KV_BAN, "[]") or "[]")]
    except Exception:
        return []


def run_daily(account, db_rows, kv_get, kv_set, claude_fn, tg_alert=None, knowledge_text="",
              min_interval_s: int = 20 * 3600, now_ts: float | None = None) -> dict:
    now_ts = now_ts or time.time()
    try:
        last = float(kv_get(KV_TS, 0) or 0)
    except (TypeError, ValueError):
        last = 0.0
    if now_ts - last < min_interval_s:
        return {"skipped": True}
    report = audit_week(db_rows, now_ts)
    lessons = build_lessons(report, account, claude_fn, knowledge_text)
    kv_set(KV_LESSONS, json.dumps(lessons["rules"], ensure_ascii=False))
    kv_set(KV_BAN, json.dumps(lessons["ban"], ensure_ascii=False))
    kv_set(KV_REPORT, json.dumps(report, ensure_ascii=False)[:6000])
    kv_set(KV_TS, int(now_ts))
    summary = (f"Muse @{account}: {report['n']} пост талданды, шаблон {report['template_posts']}, "
               f"CTA {int(report['cta_ratio'] * 100)}%, {len(lessons['rules'])} ереже, {len(lessons['ban'])} тыйым")
    if tg_alert:
        try:
            tg_alert(f"muse:{account}:{int(now_ts // 86400)}", "🧠 " + summary, ttl=86400)
        except Exception:
            pass
    return {"report": report, "rules": lessons["rules"], "ban": lessons["ban"], "summary": summary}
