"""Meaning, Kazakh Naturalness & Anti-Cringe Critic Agent.

Runs AFTER deterministic quality gates and BEFORE publishing:
  1. $0 deterministic cringe/logic/CTA check (`deterministic_cringe_check`)
  2. Fresh LLM-as-Critic call (`evaluate_draft`) scoring 1-10 for meaning,
     natural KZ speech, sentence completeness, and real value/service fit.
     Any score < 8 (default `min_score=8`) is rejected with exact rewrite feedback.
"""
from __future__ import annotations

import json
import re

_FORCED_CRINGE_RX = re.compile(
    r"google\s*trends|tengrinews|эль-?ниньо|ла-?нинья|аргентина\s+құрам|сборная\s+аргентин|"
    r"нұрлыбек\s+нәлібаев|\bәкім\b|\bпрезидент\b|футбол\s+құрам",
    re.I,
)
_JARRING_CTA_RX = re.compile(
    r"(?:күту|ожидание)\s*:.*?(?:шындық|реальность)\s*:.*?(?:whatsapp|esseslaid\.kz|studentswork\.kz|/order)",
    re.I | re.S,
)
_ESSE_CTA_RX = re.compile(r"esseslaid\.kz", re.I)
_SW_CTA_RX = re.compile(r"studentswork\.kz|whatsapp|ватсап|профиль", re.I)
_PM_CTA_RX = re.compile(r"whatsapp|ватсап|профиль", re.I)


def deterministic_cringe_check(
    text: str,
    account: str,
    role: str = "",
    cta_required: bool = False,
) -> list[str]:
    """Zero-cost hard checks for forced cringe metaphors, source leaks, and missing service CTA."""
    t = str(text or "").strip()
    probs: list[str] = []
    m = _FORCED_CRINGE_RX.search(t)
    if m:
        probs.append(
            f"мағынасыз сыртқы тренд/саясат/спорт сөзі кіріп кетті («{m.group(0)}») — "
            "тек студент/мұғалім өмірінен нақты жағдай жаз"
        )
    if _JARRING_CTA_RX.search(t):
        probs.append(
            "«Күту/Шындық» үлгісіне бірден жарнама жапсырылған (роботша ауысу) — "
            "адамша байланыстырып жаз"
        )
    if role in ("service", "promo") or cta_required:
        acct = (account or "").strip().lstrip("@").lower()
        if acct == "esse.slaid.kz" and not _ESSE_CTA_RX.search(t):
            probs.append("қызмет постында `https://esseslaid.kz/order` сілтемесі жоқ")
        elif acct == "pedagog_mektebi" and not _PM_CTA_RX.search(t):
            probs.append("қызмет постында «WhatsApp профильде» шақыруы жоқ")
        elif acct == "studentswork.kz" and not _SW_CTA_RX.search(t):
            probs.append("қызмет постында `studentswork.kz/order` не WhatsApp шақыруы жоқ")
    return probs


def _extract_json(raw: str) -> dict | None:
    if not raw:
        return None
    t = str(raw).strip()
    t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.I)
    t = re.sub(r"\s*```$", "", t)
    cand = t[t.find("{"):t.rfind("}") + 1] if ("{" in t and "}" in t) else t
    try:
        return json.loads(cand)
    except Exception:
        return None


def evaluate_draft(
    text: str,
    account: str,
    role: str = "",
    kind: str = "",
    source_fact: str = "",
    recent_posts: list[str] | None = None,
    claude_fn=None,
    min_score: int = 8,
) -> dict:
    """Audit draft quality: deterministic cringe rules + independent LLM critic (threshold >= `min_score`)."""
    det_issues = deterministic_cringe_check(
        text, account, role=role, cta_required=(role in ("service", "promo"))
    )
    if det_issues:
        return {"ok": False, "score": 2, "issues": det_issues, "skipped": False}

    if claude_fn is None:
        return {"ok": True, "score": None, "issues": [], "skipped": True}

    acct = (account or "").strip().lstrip("@").lower()
    audience = "мектеп/балабақша/колледж мұғалімі (сыйлы «сіз»)" if "pedagog" in acct else "қазақстандық студент"
    role_goal = (
        "қызмет посты — нақты ауырсынуды көрсетіп, біздің шешімді табиғи ұсынып, дұрыс CTA-мен аяқталуы тиіс"
        if role in ("service", "promo")
        else "пайдалы пост — сақтауға/бөлісуге тұратын нақты білім/тәсіл беруі тиіс, жарнама қысымынсыз"
    )
    value_check = "Пайда/сату сапасы: шынымен нақты пайда не табиғи қызмет ұсынысы бар ма?"
    if role == "meme":
        role_goal = "мем — екі жолда таныс жағдай мен күтпеген әзіл, жарнамасыз"
        value_check = "Әзіл түсінікті әрі әдепті ме? Екінші жол біріншісін күтпеген жерден аша ма?"
    recent_s = "\n".join(f"- {str(p or '')[:110]}" for p in (recent_posts or [])[-6:]) or "(жоқ)"
    sys_c = (
        "Сен қатал қазақ тілі редакторы әрі нағыз Threads оқырманысың. "
        "Міндетің — кринж, мағынасыз теңеу, ортасынан үзілген сөйлем, калька аударма және сатып алуға "
        "еш байланыссыз жарнама жапсырылған посттарды ЖІБЕРМЕУ. Тек таза JSON қайтар."
    )
    usr_c = (
        f"Аккаунт: @{acct} ({audience})\n"
        f"Рөлі: {role or '-'} ({role_goal}), форматы: {kind or '-'}\n"
        + (f"Тірек дереккөз: {source_fact[:350]}\n" if source_fact else "")
        + f"Соңғы посттар (қайталанбауы керек):\n{recent_s}\n\n"
        f"ТЕКСЕРІЛЕТІН ПОСТ:\n«{text}»\n\n"
        "Мына 5 критерий бойынша 1-10 бағала:\n"
        "1) Логика мен мағына: екі ой жасанды/күлкілі түрде жапсырылмаған ба (мысалы ауа райы/футбол → сабақ сияқты мағынасыздық = 1-3 ұпай)?\n"
        "2) Тірі қазақша: тірі адам оқыса «Не дейді / бот жазған» дей ме, әлде табиғи сөйлегендей ме?\n"
        "3) Сөйлем толықтығы: ортасынан үзіліп қалмаған ба?\n"
        f"4) {value_check}\n"
        "5) Қайталау жоқ па?\n"
        'Тек JSON: {"score": 1-10, "ok": true/false, "reason": "1 қысқа сөйлем", "fix": "нақты нені түзету керек"}'
    )
    try:
        raw = claude_fn(sys_c, usr_c, 350)
    except Exception:
        return {"ok": True, "score": None, "issues": [], "skipped": True}

    got = _extract_json(raw or "")
    if not isinstance(got, dict) or "score" not in got:
        return {"ok": True, "score": None, "issues": [], "skipped": True}

    try:
        score = int(got.get("score") or 0)
    except (TypeError, ValueError):
        return {"ok": True, "score": None, "issues": [], "skipped": True}

    ok_flag = bool(got.get("ok", score >= min_score)) and score >= min_score
    if ok_flag:
        return {"ok": True, "score": score, "issues": [], "skipped": False}

    reason = str(got.get("reason") or "сыншы талабынан өтпеді").strip()[:160]
    fix = str(got.get("fix") or "мағынасы анық, тірі қазақша етіп қайта жаз").strip()[:160]
    return {
        "ok": False,
        "score": score,
        "issues": [f"Редактор-сыншы ({score}/10): {reason} → {fix}"],
        "skipped": False,
    }
