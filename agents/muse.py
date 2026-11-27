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
import re
import time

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


def gate(text: str, account: str = "", extra_ban: list[str] | None = None) -> list[str]:
    """Pre-publish human-ness check. Returns problems (empty list = fine)."""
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
