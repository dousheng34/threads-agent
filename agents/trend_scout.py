"""Trend Scout Specialist Agent ($0 live KZ Trends + Threads Radar).

Sole responsibility: monitor Google Trends Kazakhstan RSS, Tengrinews Kazakhstan RSS,
public KZ student/youth Threads accounts, and SQLite `trends` + `market_posts`
to surface fresh, safe, active topics & angles for Copywriter and Visual agents.
"""
from __future__ import annotations

import datetime
import html as _html
import re
import time
from collections import Counter

import requests

from agents import competitor_analyst

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

_NICHE_KEYWORDS = {
    "esse": ("презентация", "слайд", "эссе", "антиплагиат", "диплом", "мақала", "жоба", "реферат"),
    "studentswork": ("диплом", "курстық", "сессия", "антиплагиат", "летник", "емтихан", "студент", "стипендия"),
    "pedagog": ("ашық сабақ", "қмж", "мұғалім", "педагог", "оқушы", "сабақ", "жи", "аттестация"),
}

_KZ_PUBLIC_HANDLES = ("erlan_sadykovv", "students.hub.kz", "student.sapa", "yelnaz_academ", "finally_diplom")

_UNSAFE_TREND_RX = re.compile(
    r"сбил|погиб|убийств|дтп|авари|суицид|слив|несовершеннолет|арест|полици|прокурат|суд|пожар|трагед|"
    r"қайтыс|қаза|зорл|қылмыс|іздеуде|өлі|насиль|изнасил|террор|нарко|взрыв",
    re.I,
)
_BORING_LOCAL_RX = re.compile(
    r"разгрузится|ремонт дорог|перекроют|курс доллар|прогноз погод|штормов|осадки|гололед|"
    r"саина|аль-фараби|тариф.*жкх|отключен.*вод",
    re.I,
)


def _acc_key(account: str) -> str:
    s = str(account or "").lower()
    if "pedagog" in s:
        return "pedagog"
    if "esse" in s:
        return "esse"
    return "studentswork"


def _is_safe_trend(text: str) -> bool:
    t = str(text or "").strip()
    if len(t) < 4:
        return False
    return not bool(_UNSAFE_TREND_RX.search(t) or _BORING_LOCAL_RX.search(t))


def _rss_titles(url: str, limit: int = 8, timeout: int = 10) -> list[str]:
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        if not r.ok or not r.text:
            return []
        raw = re.findall(r"<item>.*?<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", r.text, re.S)
        out = []
        for item in raw:
            clean = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", item))).strip()
            if clean and _is_safe_trend(clean) and clean not in out:
                out.append(clean[:140])
                if len(out) >= limit:
                    break
        return out
    except Exception:
        return []


def fetch_live_kz_trends(timeout: int = 10, handle_index: int = 0) -> list[dict]:
    """Fetch fresh safe Kazakhstan trends ($0 pure Python: Google Trends KZ + Tengrinews + KZ Threads).

    Never raises; returns [] cleanly when offline.
    """
    out: list[dict] = []
    seen: set[str] = set()

    for q in _rss_titles("https://trends.google.com/trending/rss?geo=KZ", limit=5, timeout=timeout):
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append({
                "trend": q[:80],
                "example": f"Google Trends KZ: {q}",
                "idea_topic": f"Қазақстан тренді «{q[:45]}» және оқу/жұмыс өміріне ирониялы көпір",
                "tag": "тренд",
                "source": "google_trends_kz",
            })

    _edu_rss = (
        "https://news.google.com/rss/search?q=%D0%B1%D1%96%D0%BB%D1%96%D0%BC+%D0%BC%D0%B5%D0%BA%D1%82%D0%B5%D0%BF+%D0%BC%D2%B1%D2%93%D0%B0%D0%BB%D1%96%D0%BC+OR+%D1%81%D1%82%D1%83%D0%B4%D0%B5%D0%BD%D1%82+OR+%D0%B6%D0%B0%D1%81%D0%B0%D0%BD%D0%B4%D1%8B+%D0%B8%D0%BD%D1%82%D0%B5%D0%BB%D0%BB%D0%B5%D0%BA%D1%82&hl=kk&gl=KZ&ceid=KZ:kk",
        "https://news.google.com/rss/search?q=%D1%88%D0%BA%D0%BE%D0%BB%D0%B0+%D1%83%D1%87%D0%B8%D1%82%D0%B5%D0%BB%D1%8C+%D1%81%D1%82%D1%83%D0%B4%D0%B5%D0%BD%D1%82+%D0%98%D0%98+%D0%9A%D0%B0%D0%B7%D0%B0%D1%85%D1%81%D1%82%D0%B0%D0%BD&hl=ru&gl=KZ&ceid=KZ:ru",
    )
    for g_url in _edu_rss:
        for head in _rss_titles(g_url, limit=5, timeout=timeout):
            if head.lower() not in seen:
                seen.add(head.lower())
                out.append({
                    "trend": head[:80],
                    "example": head[:240],
                    "idea_topic": f"Білім/ЖИ жаңалығы: {head[:65]}",
                    "tag": "білім",
                    "source": "gnews_kz_edu",
                })

    for head in _rss_titles("https://tengrinews.kz/news.rss", limit=3, timeout=timeout):
        if head.lower() not in seen:
            seen.add(head.lower())
            out.append({
                "trend": head[:80],
                "example": head[:240],
                "idea_topic": f"Күн тақырыбы: {head[:65]}",
                "tag": "қазақстан",
                "source": "tengrinews_kz",
            })

    for offset in range(2):
        handle = _KZ_PUBLIC_HANDLES[(handle_index + offset) % len(_KZ_PUBLIC_HANDLES)]
        for p in competitor_analyst.fetch_public_threads_posts(handle, timeout=timeout)[:4]:
            txt = str(p.get("text") or "").strip()
            if not txt or not _is_safe_trend(txt):
                continue
            first_line = txt.splitlines()[0].strip()
            if first_line.lower() not in seen:
                seen.add(first_line.lower())
                out.append({
                    "trend": first_line[:80],
                    "example": txt[:260],
                    "idea_topic": first_line[:80],
                    "tag": "студенттер",
                    "source": f"threads:@{handle}",
                })
    return out


def sync_live_kz_trends(
    db_rows_fn,
    db_exec_fn=None,
    kv_get_fn=None,
    kv_set_fn=None,
    account: str = "",
    min_interval_s: int = 3600,
) -> dict:
    """Sync live KZ trends into SQLite `trends` (hourly throttled) and return collect_trends()."""
    now_i = int(time.time())
    last_sync = 0
    if kv_get_fn is not None:
        try:
            last_sync = int(kv_get_fn("kz_trends_sync_ts", 0) or 0)
        except Exception:
            last_sync = 0

    added = 0
    if db_exec_fn is not None and (not last_sync or (now_i - last_sync) >= min_interval_s):
        existing: set[str] = set()
        if db_rows_fn is not None:
            try:
                rows = db_rows_fn("SELECT LOWER(trend) FROM trends WHERE ts>?", (now_i - 7 * 86400,)) or []
                existing = {str(r[0] or "") for r in rows}
            except Exception:
                pass

        h_idx = (now_i // max(min_interval_s, 60)) % len(_KZ_PUBLIC_HANDLES)
        items = fetch_live_kz_trends(timeout=10, handle_index=h_idx)
        day_s = datetime.datetime.now(ALMATY).date().isoformat()
        for it in items:
            key = it["trend"].lower()
            if key in existing:
                continue
            existing.add(key)
            try:
                db_exec_fn(
                    "INSERT INTO trends(ts, day, session, trend, example, why, idea_format, idea_topic, used_post, tag) "
                    "VALUES(?,?,?,?,?,?,?,?,'',?)",
                    (
                        now_i,
                        day_s,
                        it["source"][:40],
                        it["trend"][:80],
                        it["example"][:400],
                        "Қазақстандағы бүгінгі тренд — оқу/диплом/мектеп өмірімен ирониямен байланыстыр",
                        "тренд-пост",
                        it["idea_topic"][:90],
                        it["tag"][:30],
                    ),
                )
                added += 1
            except Exception:
                pass
        if kv_set_fn is not None:
            try:
                kv_set_fn("kz_trends_sync_ts", str(now_i))
            except Exception:
                pass

    rep = collect_trends(db_rows_fn, account=account, days=14)
    rep["added"] = added
    return rep


def collect_trends(db_rows_fn, account: str = "", days: int = 14) -> dict:
    """Gather hottest unused trends & keyword pulse from SQLite."""
    since = int(time.time()) - days * 86400
    trends_list: list[dict] = []
    kw_counts: Counter = Counter()
    kws = _NICHE_KEYWORDS[_acc_key(account)]

    if db_rows_fn is not None:
        try:
            t_rows = db_rows_fn(
                "SELECT id, COALESCE(NULLIF(idea_topic,''), trend), example, why, tag FROM trends "
                "WHERE COALESCE(used_post,'')='' AND ts>? ORDER BY ts DESC LIMIT 10",
                (since,),
            ) or []
            for tid, topic, ex, why, tag in t_rows:
                t_str = str(topic or "")[:90]
                if not _is_safe_trend(t_str):
                    continue
                trends_list.append({
                    "id": int(tid or 0),
                    "topic": t_str,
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
