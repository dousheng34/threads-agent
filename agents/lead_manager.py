"""Lead Manager / Hot Leads CRM Agent.

Sole responsibility: detect buying intent in incoming Threads comments & replies
(`replies` / `leads` tables), classify HOT vs WARM leads, send instant Telegram
alerts for brand-new hot leads (deduplicated via `kv`), and expose live lead
stats for the 3D Studio Office.
"""
from __future__ import annotations

import re
import time

from comment_manager import care_route

_HOT_PATTERNS = (
    r"бағасы", r"қанша", r"канша", r"тапсырыс", r"заказ", r"сколько\s+стоит",
    r"цена", r"прайс", r"ватсап", r"whatsapp", r"срочно", r"керек\s+еді",
    r"жасап\s+бере", r"істеп\s+бере", r"қалай\s+алуға", r"номер", r"нөмір",
)
_WARM_PATTERNS = (
    r"диплом", r"курстық", r"презентация", r"ашық\s+сабақ", r"қмж", r"эссе", r"антиплагиат",
)
_HOT_RE = re.compile("|".join(_HOT_PATTERNS), re.IGNORECASE)
_WARM_RE = re.compile("|".join(_WARM_PATTERNS), re.IGNORECASE)


def classify_intent(text: str) -> str:
    s = str(text or "").strip()
    if not s or care_route(s):
        return "COLD"
    if _HOT_RE.search(s):
        return "HOT"
    if _WARM_RE.search(s):
        return "WARM"
    return "COLD"


def _recent_replies(db_rows_fn, since):
    """Bound CRM work to five pages, breaking timestamp ties by unique reply ID."""
    cursor = None
    for _ in range(5):
        where, args = "ts>?", (since,)
        if cursor:
            ts, rid = cursor
            where += " AND (ts<? OR (ts=? AND id<?))"
            args += (ts, ts, rid)
        rows = db_rows_fn(
            f"SELECT id, ts, username, comment FROM replies WHERE {where} ORDER BY ts DESC, id DESC LIMIT 60",
            args,
        ) or []
        yield from rows
        if len(rows) < 60:
            return
        cursor = (rows[-1][1], rows[-1][0])


def scan_hot_leads(
    account: str,
    db_rows_fn,
    *,
    kv_get_fn=None,
    kv_set_fn=None,
    notify_fn=None,
    hours: int = 24,
) -> dict:
    """Scan recent incoming comments/leads, alert on new HOT leads, and return summary."""
    since = int(time.time()) - hours * 3600
    hot_leads: list[dict] = []
    warm_count = 0
    alerted_new = 0
    alert_failures = 0

    if db_rows_fn is not None:
        try:
            for rid, ts, user, comment in _recent_replies(db_rows_fn, since):
                intent = classify_intent(comment)
                if intent == "HOT":
                    item = {
                        "id": str(rid or ""),
                        "ts": int(ts or 0),
                        "username": str(user or ""),
                        "text": str(comment or "")[:120],
                        "intent": "HOT",
                    }
                    hot_leads.append(item)
                    key = f"lead_hot_alert_{rid}"
                    already = bool(kv_get_fn(key)) if kv_get_fn else True
                    if not already and notify_fn:
                        try:
                            if not notify_fn(key, f"🎯 Ыстық лид [@{account}] @{user}: «{item['text']}»"):
                                alert_failures += 1
                                continue
                            if kv_set_fn:
                                kv_set_fn(key, "1")
                            alerted_new += 1
                        except Exception:
                            alert_failures += 1
                elif intent == "WARM":
                    warm_count += 1
        except Exception:
            pass

    return {
        "agent": "lead_manager",
        "account": account,
        "ts": int(time.time()),
        "hot_24h": len(hot_leads),
        "warm_24h": warm_count,
        "alerted_new": alerted_new,
        "alert_failures": alert_failures,
        "latest_hot": hot_leads[:5],
    }
