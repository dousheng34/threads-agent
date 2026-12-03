"""Competitor Analyst & Hook A/B Tester Agent ($0 pure Python analytics + public SSR scraper).

Sole responsibility:
  1. Fetch latest public posts from tracked competitors (`@finally_diplom`, `@yelnaz_academ`,
     `@diplom_master_`, `@mokumin444`) using lightweight public Threads HTML (zero paid API/LLM cost).
  2. Analyze tracked competitor profiles & posts (`competitors` + `market_posts`)
     to extract hook patterns, average length, emoji/list rhythm, and CTA style.
  3. Rank our own account's winning vs weak hooks (A/B hook performance from `posts`).
  4. Persist concise, non-plagiarized style guidelines into `kv` (`competitor_style_brief`)
     so Copywriter Agent learns winning mechanics automatically.
"""
from __future__ import annotations

import json
import re
import time

import requests

DEFAULT_WATCHLIST = ("finally_diplom", "yelnaz_academ", "diplom_master_", "mokumin444", "erlan_sadykovv", "students.hub.kz", "student.sapa")
WATCHLIST_BY_ACCOUNT = {
    "studentswork.kz": ("finally_diplom", "yelnaz_academ", "diplom_master_", "mokumin444", "erlan_sadykovv", "students.hub.kz", "student.sapa"),
    "esse.slaid.kz": ("erlan_sadykovv", "finally_diplom", "yelnaz_academ", "diplom_master_", "students.hub.kz", "student.sapa", "mokumin444"),
    "pedagog_mektebi": (
        "daryn.ustaz", "zamza_metodika1", "smart_qmj", "aidana_zinadin",
        "aigul_kydyraliqyzy", "saparbaevna.kz", "kuralai_bokenovna", "ustaz365.kz",
    ),
}
_STUDENT_ONLY_HANDLES = frozenset({
    "finally_diplom", "yelnaz_academ", "diplom_master_", "mokumin444", "students.hub.kz", "student.sapa",
})
_STUDENT_ONLY_TEXT_RX = re.compile(
    r"\b(?:диплом\w*|курстық|летник|рубежка|сессия|стипендия|общага|перваш)\b",
    re.I,
)
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CTA_WORDS = ("whatsapp", "ватсап", "профиль", "сілтеме", "тапсырыс", "жаз", "direct", "дайрект", "ссылка", "/order")
_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def _extract_hook(text: str) -> str:
    first = (str(text or "").strip().splitlines() or [""])[0].strip()
    return first[:90]


def fetch_public_threads_posts(username: str, timeout: int = 12) -> list[dict]:
    """Fetch public recent posts for a Threads profile via SSR HTML ($0, no API key).

    Never raises: returns [] on network errors, 4xx/5xx, or layout changes.
    """
    handle = str(username or "").strip().lstrip("@")
    if not handle:
        return []
    try:
        r = requests.get(
            f"https://www.threads.com/@{handle}",
            headers={"User-Agent": _UA, "Accept": "text/html"},
            timeout=timeout,
        )
        if not r.ok or not r.text:
            return []
        html = r.text
    except Exception:
        return []

    out: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r'"caption":\{"text":"((?:[^"\\]|\\.)+)"', html):
        try:
            txt = json.loads('"' + m.group(1) + '"').strip()
        except Exception:
            continue
        if len(txt) < 12 or txt in seen:
            continue
        seen.add(txt)
        win = html[max(0, m.start() - 600):min(len(html), m.end() + 1200)]
        lk_m = re.search(r'"like_count":(\d+)', win)
        cd_m = re.search(r'"code":"([A-Za-z0-9_-]{8,20})"', win)
        code = cd_m.group(1) if cd_m else ""
        out.append({
            "id": f"ssr_{handle}_{code or abs(hash(txt)) % 10**10}",
            "username": handle,
            "text": txt[:1200],
            "likes": int(lk_m.group(1)) if lk_m else 0,
            "permalink": f"https://www.threads.com/@{handle}/post/{code}" if code else f"https://www.threads.com/@{handle}",
        })
    return out[:10]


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
    top_hooks = [{"user": u, "hook": h, "score": s} for s, h, u in hooks[:6]]

    scored_posts = sorted(
        [
            (int(p.get("score") or p.get("likes") or 0), str(p.get("username") or ""), str(p.get("text") or "").strip())
            for p in posts if str(p.get("text") or "").strip()
        ],
        key=lambda x: x[0],
        reverse=True,
    )
    top_posts: list[dict] = []
    seen_tp: set[str] = set()
    for sc, u, txt in scored_posts:
        sig = txt[:60].lower()
        if sig in seen_tp:
            continue
        seen_tp.add(sig)
        top_posts.append({"user": u, "text": txt[:240], "score": sc})
        if len(top_posts) >= 6:
            break

    rules = []
    if avg_len < 180:
        rules.append(f"Қысқа әрі нақты стиль басым (орташа {avg_len} таңба)")
    else:
        rules.append(f"Құрылымды, ашып жазатын стиль (орташа {avg_len} таңба)")
    if q_rate >= 0.35:
        rules.append("Сұрақпен аяқтау/бастау пікір жинауды күшейтеді")
    if cta_rate < 0.35:
        rules.append("Бәсекелестер сату сілтемесіз органикалық постты көбірек салады")
    else:
        rules.append("Жұмсақ профиль/сайт CTA қолданылады")
    if emoji_rate >= 0.5:
        rules.append("Эмодзи-акцент бірінші жолда назар аудартады")

    return {
        "count": len(lens),
        "avg_len": avg_len,
        "emoji_rate": emoji_rate,
        "question_rate": q_rate,
        "cta_rate": cta_rate,
        "top_hooks": top_hooks,
        "top_posts": top_posts,
        "rules": rules,
    }


def rank_own_hooks(db_rows_fn, days: int = 30) -> list[dict]:
    """A/B hook leaderboard from our own measured posts (views > 0), boosted by confirmed leads."""
    if db_rows_fn is None:
        return []
    since = int(time.time()) - days * 86400
    rows = None
    try:
        rows = db_rows_fn(
            "SELECT p.topic, p.text, COALESCE(p.views,0), COALESCE(p.likes,0), COALESCE(p.replies,0) "
            "FROM posts p LEFT JOIN post_feedback f ON f.post_id=p.id "
            "WHERE COALESCE(p.deleted,0)=0 AND p.ts>? AND COALESCE(p.views,0)>0 "
            "AND COALESCE(f.rating,0)>=0 "
            "ORDER BY (CASE WHEN COALESCE(f.rating,0)>=2 THEN 500 ELSE 0 END "
            "+ COALESCE(p.likes,0)*3 + COALESCE(p.replies,0)*5 + COALESCE(p.views,0)*0.05) DESC LIMIT 5",
            (since,),
        ) or []
    except Exception:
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


def sync_competitors_live(
    db_rows_fn,
    db_exec_fn=None,
    kv_get_fn=None,
    kv_set_fn=None,
    usernames: tuple[str, ...] | list[str] | None = None,
    min_interval_s: int = 1800,
    max_per_tick: int = 2,
    account: str = "",
) -> dict:
    """Seed tracked competitors, scrape up to `max_per_tick` profiles via public SSR HTML, and analyze."""
    now_i = int(time.time())
    acct = str(account or "").strip().lstrip("@").lower()
    wl = usernames or WATCHLIST_BY_ACCOUNT.get(acct, DEFAULT_WATCHLIST)
    targets = [str(u).strip().lstrip("@") for u in wl if str(u).strip()]
    if db_exec_fn is not None:
        if acct == "pedagog_mektebi":
            try:
                placeholders = ",".join("?" * len(_STUDENT_ONLY_HANDLES))
                db_exec_fn(
                    f"DELETE FROM competitors WHERE LOWER(username) IN ({placeholders})",
                    tuple(sorted(_STUDENT_ONLY_HANDLES)),
                )
            except Exception:
                pass
        for u in targets:
            try:
                db_exec_fn(
                    "INSERT OR IGNORE INTO competitors(username, note, added) VALUES(?,?,?)",
                    (u, "бәсекелес мониторингі", now_i),
                )
            except Exception:
                pass

    scraped_new = 0
    scraped_users: list[str] = []
    for u in targets:
        if len(scraped_users) >= max_per_tick:
            break
        last_u = 0
        if kv_get_fn is not None:
            try:
                last_u = int(kv_get_fn(f"comp_ssr_ts_{u}", 0) or 0)
            except Exception:
                last_u = 0
        if last_u and (now_i - last_u) < min_interval_s:
            continue
        posts = fetch_public_threads_posts(u)
        scraped_users.append(u)
        if kv_set_fn is not None:
            try:
                kv_set_fn(f"comp_ssr_ts_{u}", str(now_i))
            except Exception:
                pass
        if db_exec_fn is not None and posts:
            for p in posts:
                try:
                    db_exec_fn(
                        "INSERT OR REPLACE INTO market_posts("
                        "id, ts, posted_ts, username, text, permalink, likes, replies, reposts, quotes, views, query, source, rank, session"
                        ") VALUES(?,?,?,?,?,?,?,0,0,0,0,?,?,1,'ssr')",
                        (p["id"], now_i, now_i, u, p["text"], p["permalink"], p["likes"], u, "public_ssr"),
                    )
                    scraped_new += 1
                except Exception:
                    pass

    rep = run_analysis(db_rows_fn, kv_set_fn=kv_set_fn, account=acct)
    rep["scraped_users"] = scraped_users
    rep["scraped_new"] = scraped_new
    return rep


def run_analysis(db_rows_fn, kv_set_fn=None, account: str = "") -> dict:
    """Analyze tracked competitors + market_posts + own A/B hooks and persist brief."""
    acct = str(account or "").strip().lstrip("@").lower()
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
                u_s = str(u or "").lstrip("@")
                t_s = str(txt or "")
                if acct == "pedagog_mektebi":
                    if u_s.lower() in _STUDENT_ONLY_HANDLES or _STUDENT_ONLY_TEXT_RX.search(t_s):
                        continue
                posts.append({"username": u_s, "text": t_s, "likes": int(lk or 0)})
        except Exception:
            pass

    if acct == "pedagog_mektebi":
        tracked = [u for u in tracked if u.lower() not in _STUDENT_ONLY_HANDLES]
    fallback_wl = WATCHLIST_BY_ACCOUNT.get(acct, DEFAULT_WATCHLIST)
    for w in fallback_wl:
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
            kv_set_fn("competitor_style_brief", json.dumps(report, ensure_ascii=False)[:5500])
            kv_set_fn("competitor_last_ts", str(report["ts"]))
        except Exception:
            pass
    return report
