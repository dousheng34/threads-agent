"""Instagram-synchronized giveaway & promo campaigns with live countdowns and strict auto-expiry.

Pure date/campaign logic shared by bot.py, accounts.py, photo_studio.py, and unit tests.
"""
from __future__ import annotations

import datetime
import os
import re

ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def _parse_date(val: str, fallback: datetime.date) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(val or "").strip())
    except ValueError:
        return fallback


def _campaign_specs() -> dict[str, list[dict]]:
    end_sw = _parse_date(os.environ.get("PROMO_END_STUDENTSWORK_KZ", "2026-12-01"), datetime.date(2026, 12, 1))
    end_pm = _parse_date(os.environ.get("PROMO_END_PEDAGOG_MEKTEBI", "2026-12-01"), datetime.date(2026, 12, 1))
    return {
        "studentswork.kz": [
            {
                "id": "stipend_84k",
                "title": "84 000 ₸ стипендия ұтысы",
                "hero_stat": "84 000 ₸",
                "hero_sub": "АЙ САЙЫНҒЫ СТИПЕНДИЯ ҰТЫСЫ",
                "prize": "84 000 ₸ (Kaspi Gold-қа)",
                "start_date": datetime.date(2026, 11, 1),
                "end_date": end_sw,
                "photo_hint": "stipend",
                "cta": "studentswork.kz/order",
                "ig_handle": "@studentswork.kz",
                "rules": (
                    "Кез келген оқу жұмысына (презентация, эссе, реферат, курстық жұмыс, диплом т.б.) тапсырыс берген студент автоматты түрде қатысады. "
                    "Менеджер жеке қатысу нөмірін береді. Жеңімпаз мерзім аяқталғанда тікелей эфирде рандомайзер арқылы таңдалады, "
                    "84 000 ₸ тікелей Kaspi Gold-қа аударылады. Толық есеп пен шарттар Instagram @studentswork.kz парақшасында."
                ),
                "angles": [
                    (
                        "skeptic",
                        "Скепсисті ашық жабу («Реально бересіздер ме?»): студенттер ұтыс десе күмәнданатыны заңды. "
                        "Нөмір қалай берілетінін, рандомайзермен тікелей эфир қалай өтетінін қысқа әрі сенімді түсіндір.",
                    ),
                    (
                        "countdown",
                        "Нақты кері санақ: 84 000 ₸ стипендия ұтысына санаулы күн қалды. "
                        "Қысқы сессия алдында жұмысын тапсырып үлгерген студент неге екі есе ұтатынын айт.",
                    ),
                    (
                        "budget",
                        "Студент бюджеті көзқарасымен: 84 000 ₸ — бір айлық жатақхана не кофе мен жолақы емес, кәдімгідей стипендия. "
                        "Тапсырыс берсең, нөмір өзі-ақ түседі.",
                    ),
                    (
                        "transparent",
                        "Ашық процесс: тапсырыс берген сәтте менеджер жеке нөмір жібереді, ал таңдау экран алдында тікелей эфирде өтеді — "
                        "жасырын тізім жоқ екенін көрсет.",
                    ),
                    (
                        "last_days",
                        "Соңғы күндер екпіні: курстық жұмыс не презентация бәрібір жасалуы керек болса, "
                        "мерзім бітпей тұрып 84 000 ₸ тізіміне кіріп қалу мүмкіндігі.",
                    ),
                ],
            }
        ],
        "pedagog_mektebi": [
            {
                "id": "epson_printer",
                "title": "Epson принтер ұтысы",
                "hero_stat": "EPSON ПРИНТЕР",
                "hero_sub": "МҰҒАЛІМДЕРГЕ АРНАЛҒАН ҰТЫС",
                "prize": "Epson түсті принтер",
                "start_date": datetime.date(2026, 11, 1),
                "end_date": end_pm,
                "photo_hint": "printer",
                "cta": "профильдегі WhatsApp сілтемесі",
                "ig_handle": "@pedagog_mektebi",
                "rules": (
                    "Pedagog Mektebi арқылы кез келген материалға (ҚМЖ, ашық сабақ, авторлық бағдарлама, ғылыми жоба, мақала, аттестация портфолиосы) "
                    "тапсырыс берген педагог автоматты түрде Epson принтерін ұту мүмкіндігіне ие болады. "
                    "Қатысу үшін профильдегі WhatsApp сілтемесіне жазып тапсырыс беру жеткілікті; толық шарттар Instagram @pedagog_mektebi парақшасында."
                ),
                "angles": [
                    (
                        "colleague_pain",
                        "Мектептегі таныс жағдай: ашық сабақ не комиссия алдында «кімде принтер бар, 10 бет шығарып бересің бе?» деп әріптеске жалыну. "
                        "Енді өз үстеліңізде Epson тұруы мүмкін екенін жылы байланыстыр.",
                    ),
                    (
                        "print_queue",
                        "Түнгі мектеп уайымы: ҚМЖ, таратпа материал, БЖБ/ТЖБ бәрін таңертең дүкеннен іздеудің орнына үйде басып шығару еркіндігі. "
                        "Кез келген тапсырыс — ұтысқа билет.",
                    ),
                    (
                        "double_benefit",
                        "Екі есе пайда: 2-тоқсан ҚМЖ, ашық сабақ не аттестация портфолиосы уақытында дайын болады + "
                        "дәл сол тапсырыспен Epson принтер ұтысына автоматты кіресіз.",
                    ),
                    (
                        "countdown",
                        "Мерзімді нақты атап өту: Epson принтер ұтысының аяқталуына санаулы күн қалды. "
                        "Сыпайы, қысымсыз ескерту және Instagram @pedagog_mektebi парақшасына сілтеу.",
                    ),
                    (
                        "final_call",
                        "Соңғы күндер: аттестация не желтоқсан есептері басталмай тұрып, "
                        "материалды мамандарға тапсырып, принтер ұтысына қатысып қалу.",
                    ),
                ],
            }
        ],
    }


def _to_date(today: datetime.date | datetime.datetime | str | None) -> datetime.date:
    if isinstance(today, datetime.datetime):
        return today.date()
    if isinstance(today, datetime.date):
        return today
    if isinstance(today, str) and today.strip():
        return datetime.date.fromisoformat(today.strip()[:10])
    return datetime.datetime.now(ALMATY).date()


def countdown_label(days_left: int) -> str:
    if days_left <= 0:
        return "бүгін соңғы күн"
    if days_left == 1:
        return "ертең аяқталады (1 күн қалды)"
    return f"{days_left} күн қалды"


def active_campaigns(acct: str, today: datetime.date | datetime.datetime | str | None = None) -> list[dict]:
    """Return active campaigns for `acct` on `today`. Strictly empty once `today > end_date`."""
    d = _to_date(today)
    out = []
    for spec in _campaign_specs().get(str(acct or "").strip(), []):
        if spec["start_date"] <= d <= spec["end_date"]:
            left = (spec["end_date"] - d).days
            item = dict(spec)
            item["days_left"] = left
            item["countdown"] = countdown_label(left)
            item["end_str"] = spec["end_date"].strftime("%d.%m.%Y")
            out.append(item)
    return out


def should_publish_promo_slot(
    acct: str,
    today: datetime.date | datetime.datetime | str | None = None,
    last_promo_ts: int | float = 0,
    now_ts: int | float | None = None,
) -> bool:
    """Schedule promo posts regularly until end_date: every ~2 days normally, daily in final 5 days."""
    camps = active_campaigns(acct, today)
    if not camps:
        return False
    c = camps[0]
    now_val = float(now_ts if now_ts is not None else datetime.datetime.now(ALMATY).timestamp())
    if not last_promo_ts:
        return True
    elapsed = now_val - float(last_promo_ts)
    min_gap = 18 * 3600 if c["days_left"] <= 5 else 40 * 3600
    return elapsed >= min_gap


def promo_brief(
    acct: str,
    today: datetime.date | datetime.datetime | str | None = None,
    recent_posts: list[str] | None = None,
) -> dict | None:
    """Build structured writer brief + visual card metadata for an active campaign."""
    camps = active_campaigns(acct, today)
    if not camps:
        return None
    c = camps[0]
    recent_blob = "\n".join(str(x or "") for x in (recent_posts or [])[-8:]).lower()
    angles = list(c["angles"])
    # Pick least-recently echoed angle; bias toward countdown/last_days near expiry
    if c["days_left"] <= 2:
        chosen = angles[-1]
    elif c["days_left"] <= 5:
        chosen = angles[3] if "тікелей эфир" not in recent_blob and "билет" not in recent_blob else angles[-1]
    else:
        chosen = angles[0]
        for tag, desc in angles:
            key_words = [w for w in re.findall(r"[а-яәғқңөұүһіa-z]{5,}", desc.lower())[:4]]
            if not any(kw in recent_blob for kw in key_words):
                chosen = (tag, desc)
                break
    angle_tag, angle_desc = chosen
    brief = (
        f"БЕЛСЕНДІ ҰТЫС КАМПАНИЯСЫ ({c['title']} — {c['countdown']}, мерзімі {c['end_str']} дейін):\n"
        f"- Сыйлық: {c['prize']}\n"
        f"- Нақты шарттар (БҰЗБА, ОЙДАН ШАРТ ҚОСПА): {c['rules']}\n"
        f"- Осы посттың ерекше бұрышы ({angle_tag}): {angle_desc}\n"
        f"- Стиль: жарнамалық айқайсыз, тірі жағдай не сенімді факт арқылы жаз; нақты мерзім («{c['countdown']}») міндетті көрінсін; "
        f"соңында жұмсақ CTA ({c['cta']}).\n"
        f"- Ескерту: Instagram парақшасы ({c['ig_handle']}) туралы айтсаң болады, бірақ «сториске сал / директке +» деме."
    )
    return {
        "campaign": c,
        "angle": angle_tag,
        "brief": brief,
        "kind": "ұтыс-пост",
        "topic": f"{c['title']} · {c['countdown']}",
        "promo_meta": {
            "id": c["id"],
            "hero_stat": c["hero_stat"],
            "hero_sub": c["hero_sub"],
            "countdown": c["countdown"].upper(),
            "end_str": c["end_str"],
            "photo_hint": c["photo_hint"],
            "cta": c["cta"],
        },
    }


def service_promo_addon(acct: str, today: datetime.date | datetime.datetime | str | None = None) -> str:
    """Short 1-line active giveaway context for regular service posts while campaign runs."""
    camps = active_campaigns(acct, today)
    if not camps:
        return ""
    c = camps[0]
    return (
        f"ҚОСЫМША БЕЛСЕНДІ АКЦИЯ (қалауыңша соңғы сөйлемге табиғи қос, ойдан шарт ойлап таппа): "
        f"қазір {c['title']} жүріп жатыр ({c['countdown']}, {c['end_str']} дейін) — кез келген тапсырыс автоматты қатысады."
    )
