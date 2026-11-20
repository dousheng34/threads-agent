"""Last-line quality gate for everything the agent publishes (posts, replies, bumps, follow-ups, carousels).

Pure functions, no network, no Claude: the same checks run in tests and in production.

Two kinds of result:
  * hard_problems(...)  -> the text must NOT be published (fail closed): editor/meta note leaked into the text,
                            the text is cut mid-word / mid-sentence, it is over the Threads limit, it names a
                            sibling account's brand.
  * soft_problems(...)  -> the draft should be rewritten (fed back to the writer like owner_rule_problems):
                            speaker switches inside a dialogue, ambiguous antiplagiarism percent, a Russian
                            clause glued inside a Kazakh sentence, the same CTA / dialogue format / phrase
                            again and again.

Ordinary reader-facing questions («Қанша бет керек?», «Сен қай курста оқисың?») are never a problem.
"""
from __future__ import annotations

import re

THREADS_LIMIT = 500

# ---------------------------------------------------------------- editor / meta leakage
# Phrases an editor or a model says to the person who asked it to edit, never to a reader.
_LEAK_PATTERNS = [
    # kk: the editor talks about the text it was given
    r"мәтін\w*\s+(?:жартылай|толық емес|толық берілмеген|қысқартылып|үзіліп|кесіліп)",
    r"(?:берілген|төмендегі|жоғарыдағы|жіберген)\s+мәтін\w*",
    r"мәтінде\s+(?:тыйым|латын)",
    r"өзгеріссіз\s+(?:қалдыр|қайтар)\w*",
    r"^\s*(?:міне,?\s+)?(?:түзетілген|өңделген|соңғы)\s+(?:нұсқа|мәтін)\w*\s*:",
    r"\bКОНТЕКСТ\s*:|\bМӘТІН\s*:|\bТЫЙЫМ САЛЫНҒАН\s*:",
    # ru
    r"текст\w*\s+(?:обрезан|неполн|не полност|частичн|дан не полност)",
    r"^\s*(?:вот\s+)?(?:исправленн|отредактированн|итогов)\w*\s+(?:вариант|верси|текст)\w*\s*:",
    r"\bкак редактор\b",
    # en (model fallbacks)
    r"\bhere(?:'s| is) (?:the|a|your) (?:revised|edited|corrected|final)\b",
    r"\b(?:the )?text (?:is|was|seems) (?:cut|truncated|incomplete)\b",
    r"\bas an ai\b|\blanguage model\b",
]
# «send me the full version» is an editor asking its requester, unless the reply points the reader to our WhatsApp
_ASK_FULL_TEXT = [
    r"(?:толық|бүкіл|түпнұсқа)\s+(?:нұсқас\w*|мәтін\w*)\s+(?:жібер|бер|жаз)\w*",
    r"(?:пришли|пришлите|отправь|отправьте)\s+(?:мне\s+)?(?:полн\w+|весь|целиком)\s+(?:текст|верси)\w*",
    r"\bplease (?:send|provide|share) (?:the )?(?:full|complete|whole) (?:text|version)\b",
]
_LEAK_RX = [re.compile(p, re.I | re.M) for p in _LEAK_PATTERNS]
_ASK_RX = [re.compile(p, re.I) for p in _ASK_FULL_TEXT]
_CHANNEL_RX = re.compile(r"whatsapp|ватсап|уатсап|профиль|директ|direct", re.I)


def editor_leak(text: str) -> list[str]:
    """Editor/meta talk inside a text meant for readers. Returns the matched fragments ([] = clean)."""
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


# ---------------------------------------------------------------- truncation
_KK_RU_LETTER = r"A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі"
_SHORT_OK = {
    # complete 1-2 letter words that may legitimately end a Kazakh/Russian line
    "ма", "ме", "ба", "бе", "па", "пе", "ше", "да", "де", "та", "те", "ақ", "ау", "иә", "иа", "ия", "әй", "ей", "уф", "ой",
    "мм", "хм", "ок", "ok", "go", "ну", "же", "уж", "ли", "бы", "то", "он", "мы", "вы", "ты", "их", "кз", "kz", "рк", "тг",
    "ал", "ас", "ат", "ай", "аш", "ет", "ес", "ер", "ем", "іс", "іш", "ін", "ол", "от", "оқ", "су", "ту", "ұш", "үй", "үш",
    "ән", "әл", "ми", "ит", "ә",
}
# Kazakh question particles agree with the previous sound; «минут бе» is not «минут пе?», it is a cut «беремін»
_VOICELESS = set("кқпстшфхцчщ")
_VOICED = set("мнңжзбвгғд")
_SOFT = set("аәеёиоөуұүыіэюялрй")
_Q_PARTICLE = {"па": _VOICELESS, "пе": _VOICELESS, "ба": _VOICED, "бе": _VOICED, "ма": _SOFT, "ме": _SOFT}
_PROPER_END = {"алматы", "астана", "шымкент", "қазақстан", "қарағанды", "ақтөбе", "тараз", "павлодар", "өскемен", "атырау",
               "ақтау", "семей", "қостанай", "орал", "түркістан", "кызылорда", "қызылорда", "казахстан", "алматыда", "астанада"}
_DANGLING_PRONOUN_RX = re.compile(r"(?:,|—|-)\s*(біз|мен|сен|сіз|олар|мы|я|ты|вы|они)\s*$", re.I)
_FRAGMENT_HYPHEN_RX = re.compile(rf"[{_KK_RU_LETTER}]{{2,}}-[{_KK_RU_LETTER}]{{1,2}}$")
_LAST_WORD_RX = re.compile(rf"([{_KK_RU_LETTER}]+)\W*$")
_ENDING_OK_RX = re.compile(r"[.!?…)»\"'”»\]]\s*$|[\U0001F300-\U0001FAFF\u2600-\u27BF]\s*$|\d\s*$|[%₸]\s*$")


def looks_truncated(text: str) -> list[str]:
    """Signs that a text was cut by a character limit, not finished by a writer.

    Only the very end is inspected. A missing final dot alone is NOT a problem (the owner's
    style forbids a trailing dot), so the heuristics look for an unfinished word or clause:
      * «бір-бі»          a hyphenated word cut after 1-2 letters
      * «...бір қы»       a 1-2 letter non-word at the end
      * «жаза сал, біз»   a dangling subject pronoun after a comma/dash
      * «ашпа Үлгер»      a new capitalised sentence of a single word glued to the end without punctuation
    """
    t = str(text or "").rstrip()
    if not t:
        return ["бос мәтін"]
    probs = []
    last_line = t.split("\n")[-1].strip()
    if _ENDING_OK_RX.search(last_line) and not _FRAGMENT_HYPHEN_RX.search(last_line):
        return []
    if _FRAGMENT_HYPHEN_RX.search(last_line):
        probs.append("соңғы сөз сызықшадан кейін үзілген")
    m = _LAST_WORD_RX.search(last_line)
    last = m.group(1) if m else ""
    if last and len(last) <= 2 and last.lower() not in _SHORT_OK and not last.isupper():
        probs.append(f"соңғы сөз үзілген («{last}»)")
    elif last.lower() in _Q_PARTICLE and len(last_line.split()) >= 2:
        prev = re.sub(r"[^\w]", "", last_line.split()[-2]).lower()
        if prev and _Q_PARTICLE[last.lower()] and prev[-1] not in _Q_PARTICLE[last.lower()]:
            probs.append(f"соңғы сөз үзілген («{last}» сұраулық шылау емес)")
    if _DANGLING_PRONOUN_RX.search(last_line):
        probs.append("соңғы сөйлем бастауышпен үзілген (баяндауышы жоқ)")
    # «... ашпа Үлгер»: lowercase word, space, one capitalised word, end (no punctuation between them)
    cap = re.search(r"[а-яёәғқңөұүһі]\s+([А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+)$", last_line)
    if cap and len(last_line.split()) >= 3 and cap.group(1).lower() not in _PROPER_END:
        probs.append(f"соңында жаңа сөйлем бір сөзден кейін үзілген («{cap.group(1)}»)")
    return probs


def fit_limit(text: str, limit: int = THREADS_LIMIT) -> str:
    """Return `text` unchanged when it fits. Otherwise drop whole trailing lines (list items) or whole
    sentences until it fits. Never cuts inside a word. Returns '' when the result would lose most
    of the text (caller must regenerate or skip, not publish a stump)."""
    t = str(text or "").strip()
    if len(t) <= limit:
        return t
    lines = t.split("\n")
    while len(lines) > 1 and len("\n".join(lines).strip()) > limit:
        lines.pop()
    out = "\n".join(lines).strip()
    if len(out) > limit:                                   # one long paragraph: drop whole sentences
        sents = re.split(r"(?<=[.!?…])\s+", out)
        while len(sents) > 1 and len(" ".join(sents)) > limit:
            sents.pop()
        out = " ".join(sents).strip()
    if len(out) > limit or len(out) < max(20, int(len(t) * 0.45)):
        return ""
    return out


# ---------------------------------------------------------------- account separation
def foreign_brand_hits(text: str, own_account: str, profiles: dict) -> list[str]:
    """Names, handles and domains of sibling accounts (from accounts.PROFILES) inside this account's text."""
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
    return sorted(set(hits))


# ---------------------------------------------------------------- coherence (soft)
_FIRST_PLURAL_RX = re.compile(r"\bбіз\b|\w+(?:мыз|міз|быз|біз|пыз|піз)\b", re.I)
_SPEAKER_RX = re.compile(r"^\s*(мен|я)\s*:\s*(.+)$", re.I | re.M)
_ANTIPLAG_RX = re.compile(r"антиплагиат|antiplagiat|плагиат|антиплагиат\w*", re.I)
_PERCENT_RX = re.compile(r"\d{1,3}\s*%")
_METRIC_NAMED_RX = re.compile(r"ұқсас|түпнұсқа|оригинал|уникал|заимствов|сәйкестік|бірегей|совпаден|сходств", re.I)
_RU_GRAMMAR = ("у нас", "у меня", "обычно", "наоборот", "потому что", "чтобы", "если", "когда", "который", "которые",
               "это", "что", "как", "на", "для", "по", "из", "уже не", "всё равно")
_RU_GRAMMAR_RX = re.compile(r"(?<![\w])(" + "|".join(re.escape(w) for w in _RU_GRAMMAR) + r")(?![\w])", re.I)
_KK_WORD_RX = re.compile(r"\b\w*[ӘәҒғҚқҢңӨөҰұҮүҺһІі]\w*\b")


def coherence_problems(text: str, quoted: str = "") -> list[str]:
    """`quoted`: a reader's own question quoted in the post; its wording (and its numbers) are not ours to fix."""
    t = str(text or "")
    probs = []
    for m in _SPEAKER_RX.finditer(t):
        line = m.group(2)
        if _FIRST_PLURAL_RX.search(line):
            probs.append(f"«{m.group(1)}:» деп бір адам сөйлеп тұрып, «біз» дауысына көшті («{line.strip()[:60]}»): "
                         "диалогта сөйлеуші бір болсын, бренд дауысын бөлек жолға шығар не мүлде алып таста")
            break
    quoted_pct = {re.sub(r"\s", "", x) for x in _PERCENT_RX.findall(str(quoted or ""))}
    own_pct = [x for x in _PERCENT_RX.findall(t) if re.sub(r"\s", "", x) not in quoted_pct]
    if _ANTIPLAG_RX.search(t) and own_pct and not _METRIC_NAMED_RX.search(t):
        probs.append("антиплагиат пайызы түсініксіз: бұл ұқсастық үлесі ме, түпнұсқалық көрсеткіші ме? Көрсеткішті атымен жаз")
    for sent in re.split(r"(?<=[.!?…])\s+|\n", t):
        ru = _RU_GRAMMAR_RX.findall(sent)
        kk = _KK_WORD_RX.findall(sent)
        if len(ru) >= 3 and len(kk) >= 2:
            probs.append(f"бір сөйлемде қазақша мен орысша грамматика араласып, мағынасы бұлыңғыр («{sent.strip()[:70]}»): "
                         "сөйлемді бір тілде құр, орыс сөзі тек жеке сөз ретінде қалсын")
            break
    return probs


# ---------------------------------------------------------------- repetition (soft)
_CTA_RX = re.compile(r"whatsapp|ватсап|уатсап|/order|профильдегі сілтеме|профильде\b|бізге жаз|жаза сал|напиши нам|пишите", re.I)
_DIALOGUE_RX = re.compile(r"^\s*(?:жетекші|куратор|ұстаз|мұғалім|оқытушы|препод|мама|әкем|досым|мен|я)\s*:", re.I | re.M)


def has_cta(text: str) -> bool:
    return bool(_CTA_RX.search(str(text or "")))


def is_dialogue(text: str) -> bool:
    return len(_DIALOGUE_RX.findall(str(text or ""))) >= 2


def _ngrams(text: str, n: int = 4) -> set:
    w = re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", str(text or "").lower())
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def repetition_problems(text: str, recent: list[str], cta_allowed: bool = True) -> list[str]:
    """Same CTA, same dialogue skeleton or the same 4-word phrase as the account's last posts."""
    recent = [str(r or "") for r in (recent or []) if r]
    probs = []
    last4, last5 = recent[-4:], recent[-5:]
    if has_cta(text) and not cta_allowed and sum(has_cta(r) for r in last4) >= 2:
        probs.append("соңғы посттардың көбі WhatsApp-қа шақырумен бітті: бұл постты CTA-сыз, ойдың өз соңымен (не әзілдің соңғы сөзімен) аяқта")
    if is_dialogue(text) and sum(is_dialogue(r) for r in last5) >= 2:
        probs.append("«Жетекші: … / Мен: …» диалогы соңғы посттарда қайталанды: басқа форматпен жаз (нақты үлгі, қате → түзету, бір бақылау)")
    def _last_line(x):
        lines = [l.strip().lower() for l in str(x or "").split("\n") if l.strip()]
        return lines[-1] if lines else ""
    ll = _last_line(text)
    if ll and len(ll) >= 15 and sum(_last_line(r) == ll for r in last4) >= 1:
        probs.append("соңғы жол алдыңғы посттағымен сөзбе-сөз бірдей: аяқтауды басқаша құр")
    mine = _ngrams(text)
    if mine:
        rep = [g for g in mine if sum(g in _ngrams(r) for r in recent[-12:]) >= 2]
        if rep:
            probs.append(f"бір ой соңғы посттарда бірнеше рет айтылды («{sorted(rep)[0]}…»): қайталама, нақты жаңа мысал көрсет")
    return probs


# ---------------------------------------------------------------- entry points
def hard_problems(text: str, what: str = "post", own_account: str = "", profiles: dict | None = None,
                  limit: int = THREADS_LIMIT) -> list[str]:
    """Problems that block publishing. `what`: post | reply | caption."""
    t = str(text or "").replace("[OWNER]", "").strip()
    probs = []
    if not t:
        return ["бос мәтін"]
    if len(t) > limit:
        probs.append(f"Threads шегінен ұзын ({len(t)} > {limit}): кесіп жібермейміз")
    leak = editor_leak(t)
    if leak:
        probs.append("редактордың/модельдің ескертпесі мәтінге кіріп кеткен: " + "; ".join(f"«{x}»" for x in leak[:2]))
    trunc = looks_truncated(t) if (what != "reply" or len(t) > 40) else []
    probs.extend(trunc)
    if profiles:
        fb = foreign_brand_hits(t, own_account, profiles)
        if fb:
            probs.append("басқа аккаунттың брендi/сілтемесі: " + ", ".join(fb))
    return probs
