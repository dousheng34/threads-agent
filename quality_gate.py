"""Last-line quality gate for everything the agent publishes (posts, replies, bumps, follow-ups, carousels).

Pure functions, zero network, zero LLM calls: the exact same checks run in unit tests and in production.

Two tiers:
  * hard_problems(...) -> fail-closed publish barrier (must NOT be published):
      - empty text or exceeds Threads 500-char limit
      - editor/model meta leakage (Kazakh, Russian, English)
      - mid-word / mid-sentence truncation or unclosed quotes/brackets
      - orphaned stub 2/2 thread continuation (e.g. "Айта кетейін")
      - Instagram-only calls to action on Threads without naming Instagram
      - sibling brand names / domains / foreign promo leaks
      - prices not in the account price list (only when `allowed_prices`
        is passed to hard_problems(); None = check off)
  * soft_problems(...) -> writer retry feedback:
      - speaker switches inside a dialogue ("Мен: ... біз жазып береміз")
      - ambiguous antiplagiarism % without specifying түпнұсқалық vs ұқсастық/ЖИ үлесі
      - broken mixed-grammar clauses (3+ Russian grammar connectors inside a Kazakh sentence)
      - formulaic day+clock openings repeated in recent posts ("Бейсенбі, 22:15...")
      - repeated CTAs / dialogue skeletons / identical closings / 4-gram repetition
      - unintended full-Russian organic posts when allow_ru=False
"""
from __future__ import annotations

import re

THREADS_LIMIT = 500

# ---------------------------------------------------------------- editor / meta leakage
_LEAK_PATTERNS = [
    # Kazakh model/editor talk
    r"мәтін\w*\s+(?:жоқ|жартылай|толық\s+емес|толық\s+берілмеген|қысқартылып|үзіліп|кесіліп)",
    r"тек\s+сипаттама\s+берілген",
    r"(?:берілген|төмендегі|жоғарыдағы|жіберген)\s+мәтін\w*",
    r"(?:өңдеу|тексеру|түзету)\s+керек\s+.*?\s*мәтін\w*\s+(?:жібер|бер)",
    r"қатесіз\s+тексеріп\s+беремін",
    r"мәтінде\s+(?:тыйым|латын)",
    r"өзгеріссіз\s+(?:қалдыр|қайтар)\w*",
    r"^\s*(?:міне,?\s+)?(?:түзетілген|өңделген|соңғы)\s+(?:нұсқа|мәтін)\w*\s*:",
    r"\bКОНТЕКСТ\s*:|\bМӘТІН\s*:|\bТЫЙЫМ САЛЫНҒАН\s*:",
    # Russian model/editor talk
    r"текст\w*\s+(?:обрезан|неполн|не\s+полност|частичн|дан\s+не\s+полност)",
    r"^\s*(?:вот\s+)?(?:исправленн|отредактированн|итогов)\w*\s+(?:вариант|верси|текст)\w*\s*:",
    r"\bкак редактор\b",
    # English model fallbacks
    r"\bhere(?:'s| is) (?:the|a|your) (?:revised|edited|corrected|final)\b",
    r"\b(?:the )?text (?:is|was|seems) (?:cut|truncated|incomplete)\b",
    r"\bas an ai\b|\blanguage model\b",
]
_ASK_FULL_TEXT = [
    r"(?:толық|бүкіл|түпнұсқа)\s+(?:нұсқас\w*|мәтін\w*)\s+(?:жібер|бер|жаз)\w*",
    r"(?:пришли|пришлите|отправь|отправьте)\s+(?:мне\s+)?(?:полн\w+|весь|целиком)\s+(?:текст|верси)\w*",
    r"\bplease (?:send|provide|share) (?:the )?(?:full|complete|whole) (?:text|version)\b",
]
_LEAK_RX = [re.compile(p, re.I | re.M) for p in _LEAK_PATTERNS]
_ASK_RX = [re.compile(p, re.I) for p in _ASK_FULL_TEXT]
_CHANNEL_RX = re.compile(r"whatsapp|ватсап|уатсап|профиль|директ|direct", re.I)


def editor_leak(text: str) -> list[str]:
    """Detect LLM editor/meta commentary leaked into reader-facing copy."""
    t = str(text or "")
    hits = []
    for rx in _LEAK_RX:
        m = rx.search(t)
        if m:
            hits.append(m.group(0).strip()[:60])
    if not _CHANNEL_RX.search(t):
        for rx in _ASK_RX:
            m = rx.search(t)
            if m:
                hits.append(m.group(0).strip()[:60])
    return hits


# ---------------------------------------------------------------- truncation & dangling endings
_KK_RU_LETTER = r"A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі"
_SHORT_OK = {
    "ма", "ме", "ба", "бе", "па", "пе", "ше", "да", "де", "та", "те", "ақ", "ау", "иә", "иа", "ия",
    "әй", "ей", "уф", "ой", "мм", "хм", "ок", "ok", "go", "ну", "же", "уж", "ли", "бы", "то", "он",
    "мы", "вы", "ты", "их", "кз", "kz", "рк", "тг",
    "ал", "ас", "ат", "ай", "аш", "ет", "ес", "ер", "ем", "іс", "іш", "ін", "ол", "от", "оқ", "су",
    "ту", "ұш", "үй", "үш", "ән", "әл", "ми", "ит", "ә", "не",
}
_VOICELESS = set("кқпстшфхцчщ")
_VOICED = set("мнңжзбвгғд")
_SOFT = set("аәеёиоөуұүыіэюялрй")
_Q_PARTICLE = {"па": _VOICELESS, "пе": _VOICELESS, "ба": _VOICED, "бе": _VOICED, "ма": _SOFT, "ме": _SOFT}
_PROPER_END = {
    "алматы", "астана", "шымкент", "қазақстан", "қарағанды", "ақтөбе", "тараз", "павлодар",
    "өскемен", "атырау", "ақтау", "семей", "қостанай", "орал", "түркістан", "қызылорда",
    "казахстан", "алматыда", "астанада", "иә", "жоқ", "бар", "тұр",
}
_DANGLING_PRONOUN_RX = re.compile(r"(?:,|—|-)\s*(біз|мен|сен|сіз|олар|мы|я|ты|вы|они)\s*$", re.I)
# Catch mid-word Cyrillic truncation after hyphen (e.g. "бір-бі"), while allowing inflected Latin/acronyms ("WhatsApp-та", "ҚМЖ-ға")
_FRAGMENT_HYPHEN_RX = re.compile(r"(?<![A-Za-zА-ЯЁӘҒҚҢӨҰҮҺІ])[а-яёәғқңөұүһі]{2,}-[а-яёәғқңөұүһі]{1,2}$")
# Conjunctions / prepositions a finished post never ends on: a text that stops
# on one of them was cut mid-sentence ("...сендерге және"). Words that can
# legitimately close a Kazakh line ("мен" = "I", "үшін" in "сен үшін") are
# deliberately not here.
_DANGLING_WORDS = {
    "және", "бірақ", "немесе", "әрі", "пен", "бен", "яғни", "себебі", "өйткені",
    "сондықтан", "егер", "дегенмен", "алайда", "әйтпесе", "сосын",
    "и", "но", "а", "или", "что", "чтобы", "потому", "поэтому", "если", "когда",
    "для", "в", "во", "на", "с", "со", "к", "ко", "по", "из", "от", "о", "об", "у", "за", "под", "при", "про",
}
_LAST_WORD_RX = re.compile(rf"([{_KK_RU_LETTER}]+)\W*$")
_ENDING_OK_RX = re.compile(r"[.!?…)»\"'”\]]\s*$|[\U0001F300-\U0001FAFF\u2600-\u27BF]\s*$|\d\s*$|[%₸]\s*$")


_DANGLING_TAIL_WORDS = {
    "бір", "әр", "әрбір", "барлық", "бүкіл", "ешбір", "және", "немесе", "бірақ", "алайда",
    "себебі", "өйткені", "яғни", "үшін", "туралы", "бойынша", "арқылы", "кезінде", "деген", "дегенмен", "мүлдем",
}
_SOURCE_LEAK_RX = re.compile(
    r"google\s*trends|tengrinews|скаут-?\s*бриф|тренд\s*журналы|білім\s+қорынан|\brss\b",
    re.I,
)


def source_leak(text: str) -> list[str]:
    """Block internal pipeline/feed source names from ever appearing in public copy."""
    m = _SOURCE_LEAK_RX.search(str(text or ""))
    return [f"ішкі дереккөз атауы мәтінге кіріп кетті («{m.group(0).strip()}»)"] if m else []


def _unclosed_delimiters(t: str) -> bool:
    if t.count("«") > t.count("»") or t.count("(") > t.count(")"):
        return True
    return False


def looks_truncated(text: str) -> list[str]:
    """Detect text cut mid-word, mid-sentence, or leaving unclosed quotes/parens."""
    t = str(text or "").rstrip()
    if not t:
        return ["бос мәтін"]
    probs = []
    if _unclosed_delimiters(t):
        probs.append("ашық қалған тырнақша не жақша бар (мәтін кесілген сияқты)")
    last_line = t.split("\n")[-1].strip()
    if _ENDING_OK_RX.search(last_line) and not _FRAGMENT_HYPHEN_RX.search(last_line):
        return probs
    if _FRAGMENT_HYPHEN_RX.search(last_line):
        probs.append("соңғы сөз сызықшадан кейін үзілген")
    m = _LAST_WORD_RX.search(last_line)
    last = m.group(1) if m else ""
    if last and len(last) <= 2 and last.lower() not in _SHORT_OK and not last.isupper():
        probs.append(f"соңғы сөз үзілген («{last}»)")
    elif last and last.lower() in _DANGLING_TAIL_WORDS:
        probs.append(f"соңғы сөйлем аяқталмай үзілген («{last}»)")
    elif last.lower() in _Q_PARTICLE and len(last_line.split()) >= 2:
        prev = re.sub(r"[^\w]", "", last_line.split()[-2]).lower()
        if prev and _Q_PARTICLE[last.lower()] and prev[-1] not in _Q_PARTICLE[last.lower()]:
            probs.append(f"соңғы сөз үзілген («{last}» сұраулық шылау емес)")
    if last and last.lower() in _DANGLING_WORDS and len(last_line.split()) >= 2:
        probs.append(f"мәтін шылаумен/жалғаулықпен үзілген («{last}»)")
    if _DANGLING_PRONOUN_RX.search(last_line):
        probs.append("соңғы сөйлем бастауышпен үзілген (баяндауышы жоқ)")
    cap = re.search(r"(?:[а-яёәғқңөұүһі]|[:.!?,—-])\s+([А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+)$", last_line)
    if cap and len(last_line.split()) >= 3 and cap.group(1).lower() not in _PROPER_END:
        probs.append(f"соңында жаңа сөйлем бір сөзден кейін үзілген («{cap.group(1)}»)")
    return probs


_STUB_TAIL_RX = re.compile(
    r"^(?:айта кетейін|жалғасы|келесі бөлім|тағы бір нәрсе|мынаны қара)[:!.,\s]*$",
    re.I,
)


def stub_thread_part(text: str, is_tail: bool = False) -> list[str]:
    """Reject orphaned filler tails like 'Айта кетейін' in 2/2 threads."""
    if not is_tail:
        return []
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if _STUB_TAIL_RX.match(t) or len(t) < 35 or len(t.split()) < 4:
        return ["2/2 жалғасы тым қысқа не бос үзінді (нақты жалғасы жазылуы тиіс)"]
    return []


def instagram_only_leak(text: str) -> list[str]:
    """Catch Instagram-only mechanics pasted onto Threads without naming Instagram."""
    t = str(text or "")
    if re.search(r"instagram|инстаграм|инста\b", t, re.I):
        return []
    hits = []
    patterns = [
        (r"сторис(?:ке|іңе|те|ке сал|іңе сал)\b", "Threads-та Instagram Stories жоқ («сториске сал» деме)"),
        (r"хайлайтс\w*|актуальн\w*\s+сторис", "Threads-та хайлайтс жоқ"),
        (r"директ(?:ке|те)\s*[«\"']?\+[»\"']?", "Threads-та директке '+' механикасы жүрмейді"),
        (r"(?:студенттер|клиент\w*)\s+нәтижес\w*\s+профильде", "Threads профилінде нәтижелер лентасы жоқ (Instagram-ды ата не алып таста)"),
    ]
    for pat, msg in patterns:
        if re.search(pat, t, re.I):
            hits.append(msg)
    return hits


def fit_limit(text: str, limit: int = THREADS_LIMIT) -> str:
    """Drop whole trailing lines or sentences cleanly; NEVER slice inside a word."""
    t = str(text or "").strip()
    if len(t) <= limit:
        return t
    lines = t.split("\n")
    while len(lines) > 1 and len("\n".join(lines).strip()) > limit:
        lines.pop()
    out = "\n".join(lines).strip()
    if len(out) > limit:
        sents = re.split(r"(?<=[.!?…])\s+", out)
        while len(sents) > 1 and len(" ".join(sents)) > limit:
            sents.pop()
        out = " ".join(sents).strip()
    if len(out) > limit or len(out) < max(20, min(60, int(len(t) * 0.45))):
        return ""
    return out


_CTA_RX = re.compile(r"whatsapp|ватсап|уатсап|профиль\w*|сілтеме|order\b", re.I)


def trim_to_budget(text: str, budget: int) -> str:
    """Shorten a post to `budget` chars, keeping the first line (hook) and
    the last line when it is the CTA.

    Unlike fit_limit(), which drops trailing lines first and eats the CTA
    (the 21.11 PR #21 trap: a too-long draft loses its CTA, then fails the
    owner rule that demands that same CTA), this drops MIDDLE sentences
    first, then middle lines — so a draft that is only too long (21.11
    studentswork 17:52: 303 chars vs the 280 budget) is saved instead of
    burning all 3 owner-reject retries. Returns "" when the text cannot
    fit while keeping hook + CTA.
    """
    t = str(text or "").strip()
    if len(t) <= budget:
        return t
    if budget < 20:
        return ""
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    if not lines:
        return ""
    hook = lines[0]
    rest = lines[1:]
    cta = ""
    if rest and _CTA_RX.search(rest[-1]):
        cta = rest.pop()

    def joined():
        return "\n".join([hook] + rest + ([cta] if cta else [])).strip()

    # Phase 1: drop trailing sentences from the middle lines.
    while rest and len(joined()) > budget:
        dropped = False
        for li in range(len(rest) - 1, -1, -1):
            sents = re.split(r"(?<=[.!?…])\s+", rest[li])
            if len(sents) > 1:
                rest[li] = " ".join(sents[:-1]).strip()
                dropped = True
                break
        if not dropped:
            break
    # Phase 2: drop whole middle lines from the end (NEVER chop words mid-sentence).
    while rest and len(joined()) > budget:
        rest.pop()
    out = joined()
    if len(out) > budget or len(out) < 20:
        return ""
    return out


# ---------------------------------------------------------------- brand & campaign separation
def foreign_brand_hits(text: str, own_account: str, profiles: dict | None = None) -> list[str]:
    """Names, domains, and exclusive promos of sibling accounts inside this account's text."""
    t = str(text or "").lower()
    own = str(own_account or "").lower().lstrip("@")
    hits = []
    for acct, prof in (profiles or {}).items():
        a = str(acct).lower().lstrip("@")
        if not a or a == own:
            continue
        own_brand = str((profiles.get(own_account) or {}).get("brand") or "").lower()
        names = {a, str(prof.get("brand") or "").lower()}
        cap = str(prof.get("cta_caption") or "").lower()
        dom = re.match(r"[a-z0-9.-]+\.[a-z]{2,}", cap)
        if dom:
            names.add(dom.group(0))
        for n in names:
            n = n.strip()
            if len(n) >= 6 and n != own_brand and n != own and re.search(r"(?<![\w.])@?" + re.escape(n) + r"(?![\w])", t):
                hits.append(n)
    # Exclusive giveaway cross-bleed checks
    if own and own != "studentswork.kz":
        if re.search(r"84\s*000|стипендия\s+ұтыс", t, re.I):
            hits.append("84 000 ₸ стипендия акциясы (studentswork.kz)")
    if own and own != "pedagog_mektebi":
        if re.search(r"\bepson\b|(?:принтер)\w*.{0,25}(?:ұтыс|сыйлық)|(?:ұтыс|сыйлық)\w*.{0,25}(?:принтер)", t, re.I):
            hits.append("принтер ұтысы (pedagog_mektebi)")
    return sorted(set(hits))


# ---------------------------------------------------------------- language & soft coherence
_FIRST_PLURAL_RX = re.compile(r"\bбіз\b|\w+(?:мыз|міз|быз|біз|пыз|піз)\b", re.I)
_SPEAKER_RX = re.compile(r"^\s*(мен|я)\s*:\s*(.+)$", re.I | re.M)
_ANTIPLAG_RX = re.compile(r"антиплагиат|antiplagiat|плагиат\w*", re.I)
_PERCENT_RX = re.compile(r"\d{1,3}\s*%")
_METRIC_NAMED_RX = re.compile(
    r"ұқсас|түпнұсқа|оригинал|уникал|заимствов|сәйкестік|бірегей|совпаден|сходств|жи\s*үлесі|ai\s*(?:үлесі|көрсеткіш)",
    re.I,
)
_RU_GRAMMAR = (
    "у нас", "у меня", "обычно", "наоборот", "потому что", "чтобы", "если",
    "когда", "который", "которые", "это", "что", "как", "для", "всё равно",
    "просто", "теперь", "потом", "после", "перед",
)
_RU_GRAMMAR_RX = re.compile(r"(?<![\w])(" + "|".join(re.escape(w) for w in _RU_GRAMMAR) + r")(?![\w])", re.I)
_KK_CHAR_RX = re.compile(r"[ӘәҒғҚқҢңӨөҰұҮүҺһІі]")
_KK_WORD_RX = re.compile(r"\b\w*[ӘәҒғҚқҢңӨөҰұҮүҺһІі]\w*\b")
_CYR_WORD_RX = re.compile(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]{2,}")
_RU_STOP_RX = re.compile(
    r"\b(?:и|в|на|с|не|что|как|для|это|или|но|если|когда|уже|есть|вы|мы|вам|при|просто|ещё|все|без|от|до)\b",
    re.I,
)
_DAY_CLOCK_OPEN_RX = re.compile(
    r"^\s*(?:дүйсенбі|сейсенбі|сәрсенбі|бейсенбі|жұма|сенбі|жексенбі)\b.{0,28}(?:кеші|түні|таңы|\d{1,2}:\d{2})",
    re.I,
)


def looks_russian(text: str) -> bool:
    """True when text is predominantly Russian rather than Kazakh/mixed Kazakh."""
    t = str(text or "")
    words = _CYR_WORD_RX.findall(t)
    if len(words) < 5:
        return False
    kk_chars = len(_KK_CHAR_RX.findall(t))
    ru_stops = len(_RU_STOP_RX.findall(t))
    return kk_chars == 0 and ru_stops >= 3


def coherence_problems(text: str, quoted: str = "") -> list[str]:
    """Soft narrative/semantic checks fed back to the writer."""
    t = str(text or "")
    probs = []
    for m in _SPEAKER_RX.finditer(t):
        line = m.group(2)
        if _FIRST_PLURAL_RX.search(line):
            probs.append(
                f"«{m.group(1)}:» деп бір адам сөйлеп тұрып, «біз» дауысына көшті («{line.strip()[:60]}»): "
                "диалогта сөйлеуші бір болсын, бренд дауысын бөлек жолға шығар не алып таста"
            )
            break
    quoted_pct = {re.sub(r"\s", "", x) for x in _PERCENT_RX.findall(str(quoted or ""))}
    own_pct = [x for x in _PERCENT_RX.findall(t) if re.sub(r"\s", "", x) not in quoted_pct]
    if _ANTIPLAG_RX.search(t) and own_pct and not _METRIC_NAMED_RX.search(t):
        probs.append(
            "антиплагиат пайызы түсініксіз: бұл «түпнұсқалық/оригиналдылық» па, «ұқсастық/плагиат» па, әлде «ЖИ үлесі» ме? "
            "Оқырман шатаспауы үшін көрсеткішті атымен жаз"
        )
    for sent in re.split(r"(?<=[.!?…])\s+|\n", t):
        ru = _RU_GRAMMAR_RX.findall(sent)
        kk = _KK_WORD_RX.findall(sent)
        if len(ru) >= 3 and len(kk) >= 2:
            probs.append(
                f"бір сөйлемде қазақша мен орысша грамматика араласып, мағынасы бұлыңғыр («{sent.strip()[:70]}»): "
                "сөйлемді бір тілде құр, орыс сөзі тек жеке термин ретінде қалсын"
            )
            break
    return probs


_CTA_RX = re.compile(
    r"whatsapp|ватсап|уатсап|/order|профильдегі сілтеме|профильде\b|бізге жаз|жаза сал|напиши нам|пишите",
    re.I,
)
_DIALOGUE_RX = re.compile(
    r"^\s*(?:жетекші|куратор|ұстаз|мұғалім|оқытушы|препод|мама|әкем|досым|мен|я)\s*:",
    re.I | re.M,
)


def has_cta(text: str) -> bool:
    return bool(_CTA_RX.search(str(text or "")))


def is_dialogue(text: str) -> bool:
    return len(_DIALOGUE_RX.findall(str(text or ""))) >= 2


def _ngrams(text: str, n: int = 4) -> set[str]:
    w = re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", str(text or "").lower())
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def repetition_problems(text: str, recent: list[str] | None, cta_allowed: bool = True) -> list[str]:
    """Detect repeated CTAs, repeated 'Day, 22:15' clichés, repeated dialogues, or 4-gram recycling."""
    recent = [str(r or "") for r in (recent or []) if r]
    probs = []
    last4, last5, last6 = recent[-4:], recent[-5:], recent[-6:]
    if _DAY_CLOCK_OPEN_RX.search(text or "") and sum(bool(_DAY_CLOCK_OPEN_RX.search(r)) for r in last6) >= 1:
        probs.append(
            "«Бейсенбі, 22:15... / Сейсенбі түні...» сияқты апта күні + сағат клишесі соңғы посттарда қайталанды: "
            "басқаша, тосын бірінші жолмен баста"
        )
    if has_cta(text) and not cta_allowed and sum(has_cta(r) for r in last4) >= 2:
        probs.append(
            "соңғы посттардың көбі WhatsApp-қа шақырумен бітті: бұл постты CTA-сыз, ойдың өз соңымен не сұрақпен аяқта"
        )
    if is_dialogue(text) and sum(is_dialogue(r) for r in last5) >= 2:
        probs.append(
            "«Жетекші: … / Мен: …» диалогы соңғы посттарда қайталанды: басқа форматпен жаз (нақты мысал, қате → түзету, бақылау)"
        )

    def _last_line(x: str) -> str:
        lines = [ln.strip().lower() for ln in str(x or "").split("\n") if ln.strip()]
        return lines[-1] if lines else ""

    def _strip_cta(x: str) -> str:
        kept_lines = []
        for ln in str(x or "").split("\n"):
            s = ln.strip()
            if not s:
                continue
            if _CTA_RX.search(s):
                sents = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", s) if p.strip() and not _CTA_RX.search(p)]
                if sents:
                    kept_lines.append(" ".join(sents))
                continue
            kept_lines.append(s)
        return "\n".join(kept_lines)

    ll = _last_line(text)
    if ll and len(ll) >= 15 and not (cta_allowed and has_cta(ll)) and sum(_last_line(r) == ll for r in last4) >= 1:
        probs.append("соңғы жол алдыңғы посттағымен сөзбе-сөз бірдей: аяқтауды басқаша құр")
    mine = _ngrams(_strip_cta(text) if cta_allowed else text)
    if mine:
        recent_ngrams = [_ngrams(_strip_cta(r) if cta_allowed else r) for r in recent[-12:]]
        rep = [g for g in mine if sum(g in rg for rg in recent_ngrams) >= 2]
        if rep:
            probs.append(f"бір ой соңғы посттарда бірнеше рет айтылды («{sorted(rep)[0]}…»): қайталама, жаңа мысал көрсет")
    return probs


# ---------------------------------------------------------------- Gamma recommendation guard (esse only)
_GAMMA_RECOMMEND_RX = [
    re.compile(r"Gamma[ -]мен\s+(?:жаса(?!л|ма)|дайында(?!л|ма)|жина(?!л|ма)|жасап көр(?!ме))", re.I),
    re.compile(r"Gamma[ -]ны\s+(?:қолдан(?!ба)|пайдалан(?!ба)|байқап көр(?!ме)|жүктеп ал(?!ма))", re.I),
    re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]\s*Gamma\b", re.I),
    re.compile(r"Gamma[^.\n]{0,40}(?:пайдалы|тегін|ыңғайлы|жақсы құрал)|(?:пайдалы|тегін|ыңғайлы)[^.\n]{0,40}Gamma", re.I),
]
# Negation right next to a Gamma match ("Gamma пайдалы емес", "Gamma-ны қолданба",
# "Gamma-сыз ..."): a negative mention, not a recommendation — must pass.
# Window is 12 chars past the match: "Gamma пайдалы, қиындық жоқ" (a real
# recommendation with "жоқ" further away) still blocks.
_GAMMA_NEG_RX = re.compile(
    r"(\bсыз\b|\bсіз\b|\bемес\b|\bжоқ\b|болмайды|\bнашар\b|қолданба|пайдаланба|жасама|ұсынбай|жарамсыз)",
    re.I,
)


def gamma_recommendation(text: str, own_account: str) -> list[str]:
    """@esse.slaid.kz: recommending Gamma contradicts the handmade positioning.
    Negative mentions ('Gamma-сыз', 'Gamma-мен жасалғанын комиссия таниды')
    must still pass — only recommendations block."""
    if (own_account or "").strip().lstrip("@").lower() != "esse.slaid.kz":
        return []
    t = str(text or "")
    hits = []
    for rx in _GAMMA_RECOMMEND_RX:
        for m in rx.finditer(t):
            # First non-negated match per pattern wins; a negated one is skipped.
            if _GAMMA_NEG_RX.search(t[m.start():m.end() + 12]):
                continue
            hits.append(m.group(0).strip()[:60])
            break
    return ["Gamma-ны ұсынуға болмайды (қолмен жасау позициясы): " + "; ".join(hits[:2])] if hits else []


# ---------------------------------------------------------------- price check (B2)
# Sums like "150 000 ₸" / "990 тг" / "84 000 теңге": a plain integer or
# space-separated thousands groups (1-3 digits, then groups of exactly 3).
# (?<![\d]) keeps a preceding year from merging into the sum
# ("2026 150 000 ₸" -> "150 000", not "2026150000").
_PRICE_RX = re.compile(r"(?<![\d])(\d{1,3}(?: \d{3})+|\d+)\s*(?:₸|тг|теңге)(?![\w])", re.I)


def _normalize_amount(raw: str) -> str:
    """"150 000" -> "150000" (thousands separators dropped)."""
    return re.sub(r"\s", "", raw)


def price_problems(text: str, allowed_amounts) -> list[str]:
    """One problem per distinct sum in `text` that is not in `allowed_amounts`.

    `allowed_amounts` is a set of normalized strings, e.g. {"150000", "990",
    "84000"} (entries are normalized too, so {"150 000"} works as well).
    Sums without a ₸/тг/теңге marker are ignored — bare numbers, years and
    counts are not prices.
    """
    allowed = {_normalize_amount(str(a)) for a in (allowed_amounts or set())}
    probs = []
    seen: set[str] = set()
    for m in _PRICE_RX.finditer(str(text or "")):
        norm = _normalize_amount(m.group(1))
        if norm in allowed or norm in seen:
            continue
        seen.add(norm)
        probs.append(f"баға прайста жоқ: {m.group(0).strip()}")
    return probs


# ---------------------------------------------------------------- entry points
def hard_problems(
    text: str,
    what: str = "post",
    own_account: str = "",
    profiles: dict | None = None,
    limit: int = THREADS_LIMIT,
    is_tail: bool = False,
    allowed_prices=None,
) -> list[str]:
    """Fail-closed checks before publishing. Any non-empty list MUST block publishing.

    `allowed_prices`: None (default) = price check off, old behaviour;
    a set of normalized amounts (empty set included) = price check on,
    an empty set blocks ANY sum.
    """
    t = str(text or "").replace("[OWNER]", "").strip()
    probs = []
    if not t:
        return ["бос мәтін"]
    if len(t) > limit:
        probs.append(f"Threads шегінен ұзын ({len(t)} > {limit}): кесіп жібермейміз")
    leak = editor_leak(t)
    if leak:
        probs.append("редактордың/модельдің ескертпесі мәтінге кіріп кеткен: " + "; ".join(f"«{x}»" for x in leak[:2]))
    probs.extend(source_leak(t))
    trunc = looks_truncated(t) if (what != "reply" or len(t) > 40) else []
    probs.extend(trunc)
    if what == "post":
        probs.extend(stub_thread_part(t, is_tail=is_tail))
        probs.extend(instagram_only_leak(t))
    if profiles or own_account:
        fb = foreign_brand_hits(t, own_account, profiles or {})
        if fb:
            probs.append("басқа аккаунттың бренді/акциясы кіріп кетті: " + ", ".join(fb))
    if own_account:
        probs.extend(gamma_recommendation(t, own_account))
    if allowed_prices is not None:
        probs.extend(price_problems(t, allowed_prices))
    return probs


def soft_problems(
    text: str,
    recent: list[str] | None = None,
    own_account: str = "",
    kind: str = "",
    cta_allowed: bool = True,
    quoted: str = "",
    allow_ru: bool = False,
) -> list[str]:
    """Writer-level quality/style issues that trigger a rewrite."""
    probs = []
    probs.extend(coherence_problems(text, quoted=quoted))
    probs.extend(repetition_problems(text, recent, cta_allowed=cta_allowed))
    if not allow_ru and looks_russian(text):
        probs.append("органикалық пост толығымен орысша шығып кетті: қазақша (немесе қазақша + орыс терминдері аралас) етіп жаз")
    return probs
