"""Evolutionary self-learning & cross-account intelligence loops for Threads Agent."""
import datetime
import json
import os
import re
import sqlite3
import statistics
import time

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

_CONV_POSITIVE_RX = re.compile(
    r"(рахмет|спасибо|керек\s*ед|қайда\s*жаз|ватсап|whatsapp|жазд\w*|жібер\w*|"
    r"жарайды|келіс\w*|күшті|түсін\w*|окей|\bok\b|давай|қашан\s*дайын|бағас\w*|қанша)",
    re.I,
)


def _brain_conn(data_dir):
    os.makedirs(data_dir, exist_ok=True)
    c = sqlite3.connect(os.path.join(data_dir, "shared_brain.db"), timeout=15)
    c.execute(
        "CREATE TABLE IF NOT EXISTS shared_wins("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, src_account TEXT, "
        "kind TEXT, format TEXT, hook TEXT, why TEXT, score REAL, "
        "UNIQUE(src_account, hook))"
    )
    c.commit()
    return c


def share_win(data_dir, src_account, kind, fmt, hook, why, score):
    """Store a portable winning format/hook in the shared cross-account brain."""
    clean_hook = re.sub(r"\s+", " ", str(hook or "").strip())[:180]
    if len(clean_hook) < 12 or not src_account:
        return False
    now = int(time.time())
    try:
        with _brain_conn(data_dir) as c:
            c.execute(
                "INSERT OR REPLACE INTO shared_wins(ts, src_account, kind, format, hook, why, score) "
                "VALUES(?,?,?,?,?,?,?)",
                (now, str(src_account), str(kind or "win")[:40], str(fmt or "")[:50], clean_hook, str(why or "")[:240], float(score or 0)),
            )
            c.execute("DELETE FROM shared_wins WHERE id NOT IN (SELECT id FROM shared_wins ORDER BY ts DESC, score DESC LIMIT 120)")
        return True
    except Exception:
        return False


def sync_own_winners(data_dir, my_username, db_rows_fn, score_sql):
    """Promote posts outperforming >=1.6x 14-day median score to the shared cross-account brain."""
    cutoff = int(time.time()) - 14 * 86400
    rows = db_rows_fn(
        f"SELECT id, kind, text, views, likes, replies, ({score_sql}) sc FROM posts "
        "WHERE COALESCE(deleted,0)=0 AND stats_ts>0 AND views>=20 AND ts>? ORDER BY sc DESC LIMIT 20",
        (cutoff,),
    )
    if len(rows) < 4:
        return 0
    med = statistics.median(float(r[6] or 0) for r in rows)
    thresh = max(5.0, med * 1.6)
    added = 0
    for pid, kind, text, views, likes, replies, sc in rows[:5]:
        if float(sc or 0) < thresh:
            continue
        lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
        hook = lines[0][:150] if lines else (text or "")[:150]
        why = f"{int(views or 0)} көрілім · {int(likes or 0)} лайк · {int(replies or 0)} пікір (медианадан {float(sc)/max(1.0, med):.1f}× жоғары)"
        if share_win(data_dir, my_username, "winner", kind or "", hook, why, float(sc or 0)):
            added += 1
    return added


def _strip_brand(text, src_account=""):
    """Account separation: a sibling's handle, domain or name never travels into another account's prompt."""
    t = re.sub(r"@[\w.]+", "", str(text or ""))
    t = re.sub(r"\b[\w-]+\.(?:kz|com|ru|me|org|net)(?:/\S*)?", "", t, flags=re.I)
    if src_account:
        base = str(src_account).split(".")[0]
        if len(base) >= 5:
            t = re.sub(re.escape(base), "", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).strip()


def shared_wins_block(data_dir, exclude_account="", limit=4):
    """Return top recent winning mechanics from sibling accounts so each account adapts what works."""
    cutoff = int(time.time()) - 30 * 86400
    try:
        with _brain_conn(data_dir) as c:
            rows = c.execute(
                "SELECT src_account, format, hook, why FROM shared_wins "
                "WHERE ts>? AND src_account<>? ORDER BY score DESC, ts DESC LIMIT ?",
                (cutoff, str(exclude_account or ""), int(limit)),
            ).fetchall()
    except Exception:
        return ""
    if not rows:
        return ""
    lines = ["БАСҚА АККАУНТТАРДА ЖОҒАРЫ НӘТИЖЕ БЕРГЕН МЕХАНИКАЛАР (тек құрылымын ал: мәтінін, брендін, CTA-сын, "
             "сөйлеушісін (студент/мұғалім) көшірме, өз аудиторияң мен өз дауысыңа бейімде):"]
    for src, fmt, hook, why in rows:
        lines.append(f"- [{fmt or 'пост'}] «{_strip_brand(hook, src)[:110]}» ({why[:100]})")
    return "\n".join(lines) + "\n"


def apply_evolved_weights(base_weights, kv_get_fn):
    """Apply weekly evolved format multipliers bounded cleanly to [0.55, 1.85]."""
    out = dict(base_weights or {})
    try:
        raw = kv_get_fn("evolved_weights", {}) or {}
        if isinstance(raw, str):
            raw = json.loads(raw) if raw.strip() else {}
        if not isinstance(raw, dict):
            return out
        for k, v in list(out.items()):
            mult = float(raw.get(k, 1.0) or 1.0)
            mult = max(0.55, min(1.85, mult))
            out[k] = max(1.0, round(float(v) * mult, 2))
    except Exception:
        return dict(base_weights or {})
    return out


def pick_evergreen_remix(db_rows_fn, kv_get_fn, kv_set_fn, for_carousel=False, now_ts=None):
    """Pick a 14-45 day old top performer (not recently remixed) to re-package in a fresh format."""
    now = int(now_ts or time.time())
    lo, hi = now - 45 * 86400, now - 14 * 86400
    rows = db_rows_fn(
        "SELECT id, COALESCE(kind,''), COALESCE(topic,''), text, views, likes, replies FROM posts "
        "WHERE COALESCE(deleted,0)=0 AND stats_ts>0 AND ts BETWEEN ? AND ? AND length(text)>35 "
        "ORDER BY (views * 0.05 + likes * 2 + replies * 5 + shares * 4) DESC LIMIT 12",
        (lo, hi),
    )
    if not rows:
        return None
    try:
        seen = json.loads(kv_get_fn("remixed_ids", "{}") or "{}")
    except Exception:
        seen = {}
    if not isinstance(seen, dict):
        seen = {}
    seen = {k: v for k, v in seen.items() if now - int(v or 0) < 45 * 86400}
    for pid, kind, topic, text, views, likes, replies in rows:
        spid = str(pid or "")
        if not spid or spid in seen:
            continue
        is_car = (kind == "карусель")
        if for_carousel and is_car:
            continue  # turn winning text/card posts into carousels, not carousel->carousel
        seen[spid] = now
        kv_set_fn("remixed_ids", json.dumps(seen))
        return {
            "id": spid, "kind": kind, "topic": topic,
            "text": text[:600], "views": int(views or 0),
            "likes": int(likes or 0), "replies": int(replies or 0),
        }
    return None


def detect_reply_conversion(convo, rp, my_username, kb_add_fn):
    """Learn from real comment replies: when a user responds positively to our reply, save that winning reply example."""
    txt = str(rp.get("text") or "").strip()
    if len(txt) < 3 or not _CONV_POSITIVE_RX.search(txt):
        return False
    by_id = {c.get("id"): c for c in (convo or []) if c.get("id")}
    parent_id = (rp.get("replied_to") or {}).get("id")
    my_msg = by_id.get(parent_id)
    if not my_msg or my_msg.get("username") != my_username:
        return False
    orig_id = (my_msg.get("replied_to") or {}).get("id")
    orig_msg = by_id.get(orig_id)
    if not orig_msg or orig_msg.get("username") == my_username:
        return False
    orig_t = str(orig_msg.get("text") or "").strip()
    my_t = str(my_msg.get("text") or "").strip()
    if len(orig_t) < 3 or len(my_t) < 6:
        return False
    return bool(kb_add_fn("example_reply", f"коммент: {orig_t[:140]} → жауап: {my_t[:240]}", "converted_dialogue", 1.6))


def weekly_evolve(
    data_dir, account, profile, db_rows_fn, kv_get_fn, kv_set_fn,
    kb_add_fn, claude_fn, tg_alert_fn, score_sql, now_dt=None, force=False
):
    """Weekly Sunday evening self-evaluation: tune format weights from 7d metrics + WA clicks and send Telegram report."""
    now_dt = now_dt or datetime.datetime.now(ALMATY)
    iso_wk = f"{now_dt.isocalendar().year}-W{now_dt.isocalendar().week:02d}"
    if not force:
        if kv_get_fn("last_evolve_week") == iso_wk:
            return {"skipped": "already evolved this week", "week": iso_wk}
        if not (now_dt.weekday() == 6 and now_dt.hour >= 19):
            return {"skipped": "not sunday evening", "week": iso_wk}

    cutoff = int(time.time()) - 7 * 86400
    sync_own_winners(data_dir, account, db_rows_fn, score_sql)
    fmt_rows = db_rows_fn(
        f"SELECT COALESCE(NULLIF(kind,''),'басқа'), COUNT(*), "
        f"ROUND(AVG(views),1), ROUND(AVG(likes),1), ROUND(AVG(replies),1), ROUND(AVG({score_sql}),1) "
        "FROM posts WHERE COALESCE(deleted,0)=0 AND ts>? GROUP BY 1 ORDER BY 6 DESC",
        (cutoff,),
    )
    if not fmt_rows:
        kv_set_fn("last_evolve_week", iso_wk)
        return {"skipped": "no posts last 7d", "week": iso_wk}

    wa_clicks = (db_rows_fn("SELECT COUNT(*) FROM clicks WHERE ts>?", (cutoff,)) or [(0,)])[0][0]
    replies_cnt = (db_rows_fn("SELECT COUNT(*) FROM replies WHERE ts>?", (cutoff,)) or [(0,)])[0][0]
    tot_views = sum(int((r[1] or 0) * float(r[2] or 0)) for r in fmt_rows)
    formats_list = list((profile or {}).get("formats", {}).keys())

    stat_lines = "\n".join(
        f"- {k}: {n} пост | орташа {vw} көрілім, {lk} лайк, {rp} пікір (ұпай {sc})"
        for k, n, vw, lk, rp, sc in fmt_rows
    )
    prompt = (
        f"Сен @{account} Threads аккаунтының апталық өсу директорысың ({iso_wk}).\n"
        f"Соңғы 7 күн нәтижесі: ~{tot_views} көрілім, {replies_cnt} пікірге жауап, {wa_clicks} WhatsApp клик.\n"
        f"Форматтар бойынша:\n{stat_lines}\n"
        f"Қолжетімді форматтар: {', '.join(formats_list)}\n\n"
        "Осы нақты сандарға сүйеніп келесі аптаға стратегия құр:\n"
        "1) weights: әр форматқа 0.65 (азайту) пен 1.65 (көбейту) арасында салмақ қой.\n"
        "2) insights: келесі аптаға 2-3 нақты ереже (қазақша, қысқа).\n"
        "3) tg_report: иесіне Telegram-ға арналған 3-4 жолдық қысқа есеп.\n"
        'Тек JSON: {"weights":{"формат":1.2},"insights":["..."],"tg_report":"..."}'
    )
    raw = claude_fn("Тек жарамды JSON қайтар.", prompt, 900, fast=False, priority="low") or ""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        got = json.loads(m.group(0)) if m else {}
    except Exception:
        got = {}

    weights = {}
    for k, v in (got.get("weights") or {}).items():
        try:
            weights[str(k)] = round(max(0.55, min(1.85, float(v))), 2)
        except Exception:
            pass
    if weights:
        kv_set_fn("evolved_weights", weights)

    added_ins = 0
    for ins in (got.get("insights") or [])[:4]:
        t = str(ins or "").strip()
        if len(t) > 12 and kb_add_fn("insight", t, f"weekly_evolve {iso_wk}", 1.8):
            added_ins += 1

    kv_set_fn("last_evolve_week", iso_wk)
    top_fmt = fmt_rows[0][0]
    report = str(got.get("tg_report") or (
        f"📈 Апталық өсу есебі ({iso_wk} · @{account})\n"
        f"Көрілім ~{tot_views} · Жауап {replies_cnt} · WhatsApp клик {wa_clicks}\n"
        f"Үздік формат: {top_fmt} ({len(weights)} формат салмағы жаңартылды)"
    )).strip()
    tg_alert_fn(f"evolve:{iso_wk}", report, ttl=6 * 86400)
    return {"evolved": True, "week": iso_wk, "weights": weights, "insights": added_ins, "wa_clicks": wa_clicks}
