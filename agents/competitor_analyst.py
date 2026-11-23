"""Competitor Analyst & Hook A/B Tester Agent ($0 pure Python analytics).

Sole responsibility:
  1. Analyze tracked competitor profiles & posts (`competitors` + `market_posts`)
     to extract hook patterns, average length, emoji/list rhythm, and CTA style.
  2. Rank our own account's winning vs weak hooks (A/B hook performance from `posts`).
  3. Persist concise, non-plagiarized style guidelines into `kv` (`competitor_style_brief`)
     so Copywriter Agent learns winning mechanics automatically.
"""
from __future__ import annotations

import datetime
import json
import re
import time

DEFAULT_WATCHLIST = ("mokumin444",)
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CTA_WORDS = ("whatsapp", "ватсап", "профиль", "сілтеме", "тапсырыс", "жаз", "direct", "дайрект", "ссылка")


def _extract_hook(text: str) -> str:
    first = (str(text or "").strip().splitlines() or [""])[0].strip()
    return first[:90]


def analyze_posts_style(posts: list[dict]) -> dict:
    """Compute concrete style metrics from a list of competitor posts."""
    if not posts:
        return {
            "count": 0,
            "avg_len": 0,
            "emoji_rate": 0.0,
            "question_rate": 0.0,
            "cta_rate": 0.0,
            "top_hooks": [],
            "rules": [],
        }
    lens = []
    emoji_hits = 0
    q_hits = 0
    cta_hits = 0
    hooks = []
    for p in posts:
        txt = str(p.get("text") or "").strip()
        if not txt:
            continue
        lens.append(len(txt))
        if _EMOJI_RE.search(txt):
            emoji_hits += 1
        if "?" in txt:
            q_hits += 1
        low = txt.lower()
        if any(w in low for w in _CTA_WORDS):
            cta_hits += 1
        hk = _extract_hook(txt)
        if hk:
            hooks.append((int(p.get("score") or p.get("likes") or 0), hk, str(p.get("username") or "")))

    n = max(len(lens), 1)
    avg_len = int(round(sum(lens) / n))
    emoji_rate = round(emoji_hits / n, 2)
    q_rate = round(q_hits / n, 2)
    cta_rate = round(cta_hits / n, 2)

    hooks.sort(key=lambda x: x[0], reverse=True)
    top_hooks = [{"user": u, "hook": h, "score": s} for s, h, u in hooks[:5]]

    rules = []
    if avg_len < 180:
        rules.append(f"Қысқа әрі нақты стиль басым (орташа {avg_len} таңба)")
    else:
        rules.append(f"Құрылымды, ашып жазатын стиль (орташа {avg_len} таңба)")
    if q_rate >= 0.35:
        rules.append("Сұрақпен аяқтау/бастау пікір жинауды күшейтеді")
    if cta_rate >= 0.4:
        rules.append("Жұмсақ WhatsApp / профиль CTA жиі қолданылады")
    if emoji_rate >= 0.5:
        rules.append("Эмодзи-акцент бірінші жолда назар аудартады")

    return {
        "count": len(lens),
        "avg_len": avg_len,
        "emoji_rate": emoji_rate,
        "question_rate": q_rate,
        "cta_rate": cta_rate,
        "top_hooks": top_hooks,
        "rules": rules,
    }


def rank_own_hooks(db_rows_fn, days: int = 30) -> list[dict]:
    """A/B hook leaderboard from our own measured posts (views > 0)."""
    if db_rows_fn is None:
        return []
    since = int(time.time()) - days * 86400
    try:
        rows = db_rows_fn(
            "SELECT topic, text, COALESCE(views,0), COALESCE(likes,0), COALESCE(replies,0) "
            "FROM posts WHERE COALESCE(deleted,0)=0 AND ts>? AND COALESCE(views,0)>0 "
            "ORDER BY (COALESCE(likes,0)*3 + COALESCE(replies,0)*5 + COALESCE(views,0)*0.05) DESC LIMIT 5",
            (since,),
        ) or []
    except Exception:
        return []
    out = []
    for topic, text, views, likes, replies in rows:
        out.append({
            "hook": _extract_hook(text or topic),
            "views": int(views or 0),
            "likes": int(likes or 0),
            "replies": int(replies or 0),
        })
    return out


def run_analysis(db_rows_fn, kv_set_fn=None) -> dict:
    """Analyze tracked competitors + market_posts + own A/B hooks and persist brief."""
    tracked: list[str] = []
    posts: list[dict] = []

    if db_rows_fn is not None:
        try:
            c_rows = db_rows_fn("SELECT username FROM competitors") or []
            tracked = [str(r[0]).lstrip("@") for r in c_rows if r and r[0]]
        except Exception:
            tracked = []
        try:
            m_rows = db_rows_fn(
                "SELECT username, text, COALESCE(likes,0) FROM market_posts ORDER BY ts DESC LIMIT 60"
            ) or []
            for u, txt, lk in m_rows:
                posts.append({"username": str(u or ""), "text": str(txt or ""), "likes": int(lk or 0)})
        except Exception:
            pass

    for w in DEFAULT_WATCHLIST:
        if w not in tracked:
            tracked.append(w)

    style = analyze_posts_style(posts)
    ab_hooks = rank_own_hooks(db_rows_fn, days=30)
    report = {
        "agent": "competitor_analyst",
        "ts": int(time.time()),
        "tracked": tracked,
        "posts_analyzed": style["count"],
        "style": style,
        "ab_top_hooks": ab_hooks,
    }
    if kv_set_fn is not None:
        try:
            kv_set_fn("competitor_style_brief", json.dumps(report, ensure_ascii=False)[:3500])
            kv_set_fn("competitor_last_ts", str(report["ts"]))
        except Exception:
            pass
    return report
