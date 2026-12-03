"""Trend Scout Specialist Agent (Strictly Niche-Filtered KZ Edu/AI + Threads Radar).

Sole responsibility: monitor verified KZ education/AI news RSS and public KZ
student/teacher Threads accounts, purge legacy non-niche garbage (`google_trends_kz`,
`tengrinews_kz`, politics, sports, weather), and surface strictly relevant topics
& angles for Copywriter and Visual agents.
"""
from __future__ import annotations

import datetime
import html as _html
import re
import time
from collections import Counter

from agents import competitor_analyst
import requests

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

_NICHE_KEYWORDS = {
    "esse": ("презентация", "слайд", "эссе", "антиплагиат", "диплом", "мақала", "жоба", "реферат"),
    "studentswork": ("диплом", "курстық", "сессия", "антиплагиат", "летник", "емтихан", "студент", "стипендия"),
    "pedagog": ("ашық сабақ", "қмж", "мұғалім", "педагог", "оқушы", "сабақ", "жи", "аттестация"),
}

_KZ_PUBLIC_HANDLES = ("erlan_sadykovv", "students.hub.kz", "student.sapa", "yelnaz_academ", "finally_diplom")

_UNSAFE_TREND_RX = re.compile(
    r"сбил|погиб|убийств|дтп|авари|суицид|слив|несовершеннолет|арест|полици|прокурат|суд|пожар|трагед|"
    r"қайтыс|\bқаза\s+(?:бол|тап|ет)|зорл|қылмыс|іздеуде|өлі\b|өлім\b|насиль|изнасил|террор|нарко|взрыв",
    re.I,
)
_BORING_LOCAL_RX = re.compile(
    r"разгрузится|ремонт дорог|перекроют|курс доллар|прогноз погод|штормов|осадки|гололед|"
    r"саина|аль-фараби|тариф.*жкх|отключен.*вод",
    re.I,
)
_POLITICS_SPORTS_WEATHER_RX = re.compile(
    r"google\s*trends|tengrinews|эль-?ниньо|ла-?нинья|сборная|аргентин|футбол|чемпионат|"
    r"лига\s+чемпион|матч|гол\b|тренер|олимпиад\w*\s+игр|әкім|нәлібаев|президент|депутат|"
    r"сенат|мажилис|правительств\w*\s+отстав|курс\s+тенге|криптовалют|биткоин|погод\w*|циклон|ураган|землетряс",
    re.I,
)
_NICHE_REQUIRED_RX = re.compile(
    r"оқу|білім|мектеп|универ|колледж|студент|мұғалім|педагог|ұстаз|оқушы|магистр|доктор\w*|"
    r"диплом|курстық|курсов\w*|эссе|реферат|мақала|статья|слайд|презентац|антиплагиат|қмж|қсп|ксп|"
    r"бжб|тжб|сор\b|соч\b|мжмбс|аттестац|ұбт|ент|грант|стипенди|сессия|емтихан|экзамен|"
    r"жетекші|комиссия|қорғау|кафедра|факультет|әдіскер|"
    r"зерде|дарын|ғылым|наук\w*|зерттеу|исследован|нейросет|жасанды\s+интеллект|\bжи\b|\bии\b|"
    r"\bai\b|chatgpt|claude|gemini|perplexity|notebooklm|elicit|consensus|scispace|google\s+ai",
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


def is_niche_relevant(text: str) -> bool:
    """Strict gate: must be safe, free of politics/sports/weather/GoogleTrends leaks, and genuinely academic/edu/AI."""
    t = str(text or "").strip()
    if not _is_safe_trend(t):
        return False
    if _POLITICS_SPORTS_WEATHER_RX.search(t):
        return False
    return bool(_NICHE_REQUIRED_RX.search(t))


def _rss_titles(url: str, limit: int = 8, timeout: int = 10) -> list[str]:
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        if not r.ok or not r.text:
            return []
        raw = re.findall(r"<item>.*?<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", r.text, re.S)
        out = []
        for item in raw:
            clean = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", item))).strip()
            # Strip trailing " - Source Name" suffix from Google News RSS headlines
            clean = re.sub(r"\s+[-—]\s+[^-—]{2,40}$", "", clean).strip()
            if clean and is_niche_relevant(clean) and clean not in out:
                out.append(clean[:140])
                if len(out) >= limit:
                    break
        return out
    except Exception:
        return []


def fetch_live_kz_trends(timeout: int = 10, handle_index: int = 0) -> list[dict]:
    """Fetch strictly niche-filtered KZ Education/AI news & student/teacher Threads posts."""
    out: list[dict] = []
    seen: set[str] = set()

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

    for offset in range(2):
        handle = _KZ_PUBLIC_HANDLES[(handle_index + offset) % len(_KZ_PUBLIC_HANDLES)]
        for p in competitor_analyst.fetch_public_threads_posts(handle, timeout=timeout)[:4]:
            txt = str(p.get("text") or "").strip()
            if not txt or not is_niche_relevant(txt):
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


def purge_garbage_trends(db_rows_fn, db_exec_fn) -> int:
    """Delete/mark old non-niche trends (Google Trends KZ, Tengrinews, sports, politics, weather) from SQLite."""
    if db_rows_fn is None or db_exec_fn is None:
        return 0
    purged = 0
    try:
        rows = db_rows_fn(
            "SELECT id, session, trend, example, idea_topic FROM trends WHERE COALESCE(used_post,'')=''"
        ) or []
        bad_ids = []
        for tid, sess, tr, ex, itopic in rows:
            sess_l = str(sess or "").lower()
            blob = f"{tr or ''} {ex or ''} {itopic or ''}"
            if sess_l in ("google_trends_kz", "tengrinews_kz") or not is_niche_relevant(blob):
                bad_ids.append(int(tid))
        for tid in bad_ids:
            db_exec_fn("DELETE FROM trends WHERE id=?", (tid,))
            purged += 1
    except Exception:
        pass
    return purged


def sync_live_kz_trends(
    db_rows_fn,
    db_exec_fn=None,
    kv_get_fn=None,
    kv_set_fn=None,
    account: str = "",
    min_interval_s: int = 3600,
) -> dict:
    """Purge legacy garbage trends, sync strictly niche-relevant KZ edu/AI trends, and return collect_trends()."""
    purged = purge_garbage_trends(db_rows_fn, db_exec_fn) if db_exec_fn is not None else 0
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
            if not is_niche_relevant(f"{it['trend']} {it['example']}"):
                continue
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
                        "Нақты білім/ЖИ жаңалығы — оқу не мектеп тәжірибесімен табиғи байланыс",
                        "пайдалы тізім",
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
    rep["purged"] = purged
    return rep


def collect_trends(db_rows_fn, account: str = "", days: int = 14) -> dict:
    """Gather only strictly niche-relevant unused trends & keyword pulse from SQLite."""
    since = int(time.time()) - days * 86400
    trends_list: list[dict] = []
    kw_counts: Counter = Counter()
    kws = _NICHE_KEYWORDS[_acc_key(account)]

    if db_rows_fn is not None:
        try:
            t_rows = db_rows_fn(
                "SELECT id, COALESCE(NULLIF(idea_topic,''), trend), example, why, tag FROM trends "
                "WHERE COALESCE(used_post,'')='' AND COALESCE(session,'') NOT IN ('google_trends_kz','tengrinews_kz') "
                "AND ts>? ORDER BY ts DESC LIMIT 12",
                (since,),
            ) or []
            for tid, topic, ex, why, tag in t_rows:
                t_str = str(topic or "")[:90]
                if not is_niche_relevant(f"{t_str} {ex or ''}"):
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
        else (f"Өзекті тақырып: {hot_keywords[0]['keyword']}" if hot_keywords else "Білім қоры + нарық талдауы")
    )
    return {
        "agent": "trend_scout",
        "ts": int(time.time()),
        "unused_trends": len(trends_list),
        "trends": trends_list[:6],
        "hot_keywords": hot_keywords,
        "top_angle": top_angle,
    }
