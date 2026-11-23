"""Trend Scout Specialist Agent.

Sole responsibility: monitor Threads recommendations, keyword search trends
(`trends` + `market_posts`), and `scout/` briefs to surface the hottest
active topics & angles for Copywriter and Visual agents.
"""
from __future__ import annotations

import time
from collections import Counter

_NICHE_KEYWORDS = {
    "esse": ("презентация", "слайд", "эссе", "антиплагиат", "диплом", "gamma", "жоба", "реферат"),
    "studentswork": ("диплом", "курстық", "сессия", "антиплагиат", "рк", "емтихан", "студент", "стипендия"),
    "pedagog": ("ашық сабақ", "қмж", "мұғалім", "педагог", "оқушы", "сабақ", "жи", "аттестация"),
}


def _acc_key(account: str) -> str:
    s = str(account or "").lower()
    if "pedagog" in s:
        return "pedagog"
    if "esse" in s:
        return "esse"
    return "studentswork"


def collect_trends(db_rows_fn, account: str = "", days: int = 14) -> dict:
    """Gather hottest unused trends & keyword pulse from SQLite."""
    since = int(time.time()) - days * 86400
    trends_list: list[dict] = []
    kw_counts: Counter = Counter()
    kws = _NICHE_KEYWORDS[_acc_key(account)]

    if db_rows_fn is not None:
        try:
            t_rows = db_rows_fn(
                "SELECT id, topic, example, why, tag FROM trends "
                "WHERE COALESCE(used_post,'')='' AND ts>? ORDER BY ts DESC LIMIT 10",
                (since,),
            ) or []
            for tid, topic, ex, why, tag in t_rows:
                trends_list.append({
                    "id": int(tid or 0),
                    "topic": str(topic or "")[:90],
                    "why": str(why or "")[:120],
                    "tag": str(tag or ""),
                })
        except Exception:
            pass

        try:
            m_rows = db_rows_fn(
                "SELECT text FROM market_posts WHERE ts>? ORDER BY ts DESC LIMIT 80",
                (since,),
            ) or []
            for (txt,) in m_rows:
                low = str(txt or "").lower()
                for kw in kws:
                    if kw in low:
                        kw_counts[kw] += 1
        except Exception:
            pass

    hot_keywords = [{"keyword": k, "hits": c} for k, c in kw_counts.most_common(5)]
    top_angle = (
        trends_list[0]["topic"]
        if trends_list
        else (f"Өзекті тақырып: {hot_keywords[0]['keyword']}" if hot_keywords else "Рекомендация мониторингі белсенді")
    )
    return {
        "agent": "trend_scout",
        "ts": int(time.time()),
        "unused_trends": len(trends_list),
        "trends": trends_list[:6],
        "hot_keywords": hot_keywords,
        "top_angle": top_angle,
    }
