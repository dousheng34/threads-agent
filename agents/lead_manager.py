"""Lead Manager / Hot Leads CRM Agent.

Sole responsibility: detect buying intent in incoming Threads comments & replies
(`replies` / `leads` tables), classify HOT vs WARM leads, send instant Telegram
alerts for brand-new hot leads (deduplicated via `kv`), and expose live lead
stats for the 3D Studio Office.
"""
from __future__ import annotations

import re
import time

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
    if not s:
        return "COLD"
    if _HOT_RE.search(s):
        return "HOT"
    if _WARM_RE.search(s):
        return "WARM"
    return "COLD"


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

    if db_rows_fn is not None:
        try:
            rows = db_rows_fn(
                "SELECT id, ts, username, comment FROM replies WHERE ts>? ORDER BY ts DESC LIMIT 60",
                (since,),
            ) or []
            for rid, ts, user, comment in rows:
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
                            notify_fn(f"🎯 Ыстық лид [@{account}] @{user}: «{item['text']}»")
                            if kv_set_fn:
                                kv_set_fn(key, "1")
                            alerted_new += 1
                        except Exception:
                            pass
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
        "latest_hot": hot_leads[:5],
    }
