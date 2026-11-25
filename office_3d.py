#!/usr/bin/env python3
"""Interactive 3D Virtual AI Studio Office (`/office` + `/api/office`).

Inspired by The Delegation's crisp white architectural diorama aesthetic:
pure white clay studio floor with royal-blue perimeter, articulated vinyl
3D agent characters (Visual, Copywriter, Editor, Comment, Chief Admin)
working in real time, connected live to threads-agent's SQLite DBs & plans.
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import time
from pathlib import Path

import portfolio_studio
from agents import competitor_analyst, trend_scout, lead_manager

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
DEFAULT_ACCOUNTS = ("esse.slaid.kz", "studentswork.kz", "pedagog_mektebi")


def _safe_rows(db_path: Path, sql: str, params=()) -> list:
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    except Exception:
        return []


def _kv_map(db_path: Path) -> dict[str, str]:
    rows = _safe_rows(db_path, "SELECT k, v FROM kv")
    return {str(k): str(v) for k, v in rows}


def collect_office_state(data_dir: str | Path, accounts_list: list[str] | None = None) -> dict:
    """Collect read-only live telemetry across all accounts for GET /api/office.

    Never returns tokens, passwords, or private phone numbers.
    """
    base = Path(data_dir)
    accts = [a for a in (accounts_list or list(DEFAULT_ACCOUNTS)) if a]
    now_ts = int(time.time())
    today = datetime.datetime.now(ALMATY).date().isoformat()
    since_24h = now_ts - 86400

    manifest = portfolio_studio.load_manifest()
    works_count = len(manifest.get("works") or [])
    reviews_count = len(manifest.get("reviews") or [])

    posts_today_total = 0
    visuals_today_total = 0
    replies_today_total = 0
    editor_pass_24h = 0
    editor_reject_24h = 0
    cm_cycles_today = 0
    cm_last_ts = 0

    tracked_competitors: set[str] = set(competitor_analyst.DEFAULT_WATCHLIST)
    comp_posts_total = 0
    comp_rules: list[str] = []
    ab_hooks_all: list[dict] = []
    trends_total = 0
    hot_keywords_agg: dict[str, int] = {}
    top_trend_angle = "Рекомендация мониторингі белсенді"
    hot_leads_total = 0
    warm_leads_total = 0
    latest_hot_leads: list[dict] = []

    kanban_planned = []
    kanban_published = []
    live_logs = []
    live_heartbeats = {}
    per_account = {}

    for acc in accts:
        db_p = base / f"agent_{acc}.db"
        kv = _kv_map(db_p)
        db_fn = lambda sql, params=(), _p=db_p: _safe_rows(_p, sql, params)

        ca = competitor_analyst.run_analysis(db_fn, kv_set_fn=None)
        tracked_competitors.update(ca.get("tracked") or [])
        comp_posts_total += int(ca.get("posts_analyzed") or 0)
        for r in (ca.get("style") or {}).get("rules") or []:
            if r not in comp_rules:
                comp_rules.append(r)
        for hk in ca.get("ab_top_hooks") or []:
            ab_hooks_all.append({**hk, "account": acc})

        ts_rep = trend_scout.collect_trends(db_fn, account=acc, days=14)
        trends_total += int(ts_rep.get("unused_trends") or 0)
        if ts_rep.get("trends") and top_trend_angle == "Рекомендация мониторингі белсенді":
            top_trend_angle = ts_rep["top_angle"]
        for kw in ts_rep.get("hot_keywords") or []:
            hot_keywords_agg[kw["keyword"]] = hot_keywords_agg.get(kw["keyword"], 0) + kw["hits"]

        lm = lead_manager.scan_hot_leads(acc, db_fn, hours=24)
        hot_leads_total += int(lm.get("hot_24h") or 0)
        warm_leads_total += int(lm.get("warm_24h") or 0)
        for hl in lm.get("latest_hot") or []:
            latest_hot_leads.append({**hl, "account": acc})

        # Today's plan slots
        plan_p = base / f"plan_{acc}.json"
        plan_slots = []
        plan_done = []
        if plan_p.exists():
            try:
                pl = json.loads(plan_p.read_text(encoding="utf-8"))
                if pl.get("date") == today:
                    plan_slots = pl.get("slots") or []
                    plan_done = pl.get("done") or []
            except Exception:
                pass

        for idx, slot in enumerate(plan_slots):
            done_flag = idx < len(plan_done) or (slot in plan_done)
            if not done_flag:
                try:
                    slot_hm = datetime.datetime.fromtimestamp(int(float(slot)), ALMATY).strftime("%H:%M")
                except Exception:
                    slot_hm = str(slot)
                slot_role = (pl.get("roles") or {}).get(str(slot), "post")
                kanban_planned.append({
                    "account": acc,
                    "slot": slot_hm,
                    "ts": int(float(slot)) if str(slot).replace(".", "", 1).isdigit() else 0,
                    "role": str(slot_role),
                    "title": f"@{acc} · {slot_hm} ({slot_role})",
                    "agent": "copy",
                })

        # Recent posts
        p_rows = _safe_rows(
            db_p,
            "SELECT id, ts, kind, topic, text, image FROM posts WHERE COALESCE(deleted,0)=0 ORDER BY ts DESC LIMIT 8",
        )
        acc_posts_today = 0
        for pid, ts, kind, topic, text, img in p_rows:
            d_str = datetime.datetime.fromtimestamp(int(ts or 0), ALMATY).date().isoformat() if ts else ""
            if d_str == today:
                acc_posts_today += 1
                posts_today_total += 1
                if img:
                    visuals_today_total += 1
            kanban_published.append({
                "id": str(pid or ""),
                "ts": int(ts or 0),
                "account": acc,
                "kind": str(kind or "пост"),
                "topic": str(topic or "")[:70],
                "text": str(text or "")[:130],
                "image": f"/img/{img}.png" if img else "",
            })

        # Pipeline audit rows (4-agent handoffs)
        pipe_rows = _safe_rows(
            db_p,
            "SELECT ts, mode, visual_count, editor_status, editor_score, admin_decision, post_id, reason "
            "FROM agent_pipeline_log WHERE ts>? ORDER BY ts DESC LIMIT 12",
            (since_24h,),
        )
        for ts, mode, vcnt, est, escore, adec, pid, reason in pipe_rows:
            if est == "PASS":
                editor_pass_24h += 1
            elif est == "REJECT":
                editor_reject_24h += 1
            live_logs.append({
                "ts": int(ts or 0),
                "account": acc,
                "agent": "admin" if adec.startswith("PUBLISHED") else "editor",
                "status": "ok" if est == "PASS" else "warn",
                "msg": f"{mode} · Editor {est} ({escore}) -> Admin {adec}" + (f" · {reason[:60]}" if reason else ""),
            })

        # Recent events
        ev_rows = _safe_rows(
            db_p,
            "SELECT ts, level, kind, msg FROM events ORDER BY ts DESC LIMIT 8",
        )
        for ts, lvl, kind, msg in ev_rows:
            k_low = str(kind or "").lower()
            ag = "comment" if "reply" in k_low or "outreach" in k_low else ("visual" if "car" in k_low or "photo" in k_low else "admin")
            live_logs.append({
                "ts": int(ts or 0),
                "account": acc,
                "agent": ag,
                "status": "err" if lvl == "error" else ("warn" if lvl == "warn" else "ok"),
                "msg": f"[{kind}] {str(msg or '')[:110]}",
            })

        # Comment manager heartbeat
        try:
            cm_cycles_today += int(kv.get(f"cm_reply_cycles_{today}", "0") or 0)
            cm_last_ts = max(cm_last_ts, int(kv.get("cm_reply_last_ts", "0") or 0))
        except Exception:
            pass
        rep_cnt = (_safe_rows(db_p, "SELECT COUNT(*) FROM replies WHERE ts>?", (since_24h,)) or [(0,)])[0][0]
        replies_today_total += int(rep_cnt or 0)

        # Read real-time heartbeats written by autonomous 24/7 loops
        for k_name, k_val in kv.items():
            if k_name.startswith("live_ag_"):
                try:
                    hb = json.loads(k_val)
                    if isinstance(hb, str):
                        hb = json.loads(hb)
                    if not isinstance(hb, dict):
                        continue
                    ag_id = str(hb.get("agent") or k_name[8:])
                    prev_hb = live_heartbeats.get(ag_id)
                    if not prev_hb or int(hb.get("ts") or 0) > int(prev_hb.get("ts") or 0):
                        live_heartbeats[ag_id] = hb
                except Exception:
                    pass

        per_account[acc] = {
            "posts_today": acc_posts_today,
            "plan_total": len(plan_slots),
            "visual_done": bool(kv.get(f"photo_done_{today}") or kv.get(f"car_done_{today}")),
        }

    live_logs.sort(key=lambda x: x["ts"], reverse=True)
    kanban_published.sort(key=lambda x: x["ts"], reverse=True)
    kanban_planned.sort(key=lambda x: x.get("ts") or 0)

    cm_alive = cm_last_ts > 0 and (now_ts - cm_last_ts) < 900
    admin_mode_val = os.environ.get("ADMIN_MODE", "auto").strip().upper() or "AUTO"

    def _hb_bubble(ag_id: str, default_text: str) -> str:
        hb = live_heartbeats.get(ag_id)
        if hb and hb.get("action") and (now_ts - int(hb.get("ts") or 0)) < 3600:
            return str(hb["action"])
        return default_text

    agents_state = [
        {
            "id": "visual",
            "name": "Визуал-агент",
            "role": "ДК-карусель & Портфолио",
            "color": "#0D9488",
            "status": "working" if visuals_today_total > 0 else "ready",
            "bubble": _hb_bubble("visual", f"{works_count} жұмыс · {reviews_count} пікір қоры"),
            "metric": f"Бүгін {visuals_today_total} визуал",
            "cost": "$0 (Pillow)",
            "hb_ts": int((live_heartbeats.get("visual") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("visual") or {}).get("target") or "desk",
        },
        {
            "id": "copy",
            "name": "Копирайтер",
            "role": "85/15 Тірі пост & хуктар",
            "color": "#3B82F6",
            "status": "working",
            "bubble": _hb_bubble("copy", f"Келесі: {kanban_planned[0]['slot']} ({kanban_planned[0]['role']})" if kanban_planned else "Бүгінгі мәтіндер дайын"),
            "metric": f"Бүгін {posts_today_total} пост",
            "cost": "Sonnet / Haiku",
            "hb_ts": int((live_heartbeats.get("copy") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("copy") or {}).get("target") or "whiteboard",
        },
        {
            "id": "editor",
            "name": "Редактор",
            "role": "11-бап сапа бақылауы",
            "color": "#F59E0B",
            "status": "working",
            "bubble": _hb_bubble("editor", f"PASS: {editor_pass_24h} · REJECT: {editor_reject_24h}"),
            "metric": "Тірі тіл & анти-ИИ сүзгі",
            "cost": "$0 (Python)",
            "hb_ts": int((live_heartbeats.get("editor") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("editor") or {}).get("target") or "desk",
        },
        {
            "id": "comment",
            "name": "Коммент-агент",
            "role": "Жауаптар & лидтер (60с)",
            "color": "#10B981",
            "status": "working",
            "bubble": _hb_bubble("comment", f"Тірі цикл: {cm_cycles_today} · {replies_today_total} жауап" if cm_alive else f"24 сағ: {replies_today_total} жауап"),
            "metric": "60 сек мониторинг",
            "cost": "Haiku",
            "hb_ts": int((live_heartbeats.get("comment") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("comment") or {}).get("target") or "desk",
        },
        {
            "id": "admin",
            "name": "Бас Админ",
            "role": f"Приёмщик ({admin_mode_val})",
            "color": "#EF4444",
            "status": "working",
            "bubble": _hb_bubble("admin", f"{admin_mode_val} · {posts_today_total} пост жіберілді"),
            "metric": f"{len(accts)} аккаунт бақылауда",
            "cost": "$0 (SQLite)",
            "hb_ts": int((live_heartbeats.get("admin") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("admin") or {}).get("target") or "whiteboard",
        },
        {
            "id": "analyst",
            "name": "Конкурент-Аналитик",
            "role": "Стиль талдау & A/B хуктар",
            "color": "#8B5CF6",
            "status": "working",
            "bubble": _hb_bubble("analyst", f"{len(tracked_competitors)} бәсекелес · {comp_posts_total} пост талданды"),
            "metric": f"A/B топ: {len(ab_hooks_all)} хук",
            "cost": "$0 (Python SSR)",
            "hb_ts": int((live_heartbeats.get("analyst") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("analyst") or {}).get("target") or "copy",
        },
        {
            "id": "scout",
            "name": "Тренд-Скаут",
            "role": "Threads рекомендация радары",
            "color": "#EC4899",
            "status": "working",
            "bubble": _hb_bubble("scout", top_trend_angle[:55]),
            "metric": f"{trends_total} белсенді тренд",
            "cost": "24/7 Радар",
            "hb_ts": int((live_heartbeats.get("scout") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("scout") or {}).get("target") or "copy",
        },
        {
            "id": "leads",
            "name": "Лид-Менеджер",
            "role": "Ыстық клиенттер CRM",
            "color": "#06B6D4",
            "status": "working",
            "bubble": _hb_bubble("leads", f"24 сағ: {hot_leads_total} ыстық · {warm_leads_total} жылы лид"),
            "metric": "Telegram алерт қосулы",
            "cost": "$0 (Python)",
            "hb_ts": int((live_heartbeats.get("leads") or {}).get("ts") or 0),
            "target": (live_heartbeats.get("leads") or {}).get("target") or "desk",
        },
    ]

    ab_hooks_all.sort(key=lambda x: x.get("views", 0), reverse=True)
    latest_hot_leads.sort(key=lambda x: x.get("ts", 0), reverse=True)
    hot_kw_sorted = sorted(hot_keywords_agg.items(), key=lambda x: x[1], reverse=True)[:6]

    return {
        "ok": True,
        "ts": now_ts,
        "today": today,
        "admin_mode": admin_mode_val,
        "accounts": accts,
        "per_account": per_account,
        "portfolio": {"works": works_count, "reviews": reviews_count},
        "agents": agents_state,
        "intel": {
            "competitors": sorted(tracked_competitors),
            "style_rules": comp_rules[:6],
            "ab_hooks": ab_hooks_all[:5],
            "hot_keywords": [{"keyword": k, "hits": c} for k, c in hot_kw_sorted],
            "hot_leads": latest_hot_leads[:6],
        },
        "kanban": {
            "planned": kanban_planned[:12],
            "published": kanban_published[:15],
        },
        "logs": live_logs[:25],
    }


OFFICE_HTML = r"""<!DOCTYPE html>
<html lang="kk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ESSE.SLAID · 3D AI Studio Office</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%; overflow: hidden;
    background: #FFFFFF;
    font-family: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', sans-serif;
    color: #0F172A;
    user-select: none;
  }
  #scene { position: fixed; inset: 0; width: 100%; height: 100%; cursor: grab; }
  #scene:active { cursor: grabbing; }

  /* Minimalist Top Floating HUD (The Delegation aesthetic) */
  .hud-top {
    position: fixed; top: 16px; left: 18px; right: 18px;
    display: flex; align-items: center; justify-content: space-between;
    pointer-events: none; z-index: 30; gap: 12px; flex-wrap: wrap;
  }
  .hud-group { display: flex; align-items: center; gap: 10px; pointer-events: auto; }

  .brand-pill {
    display: flex; align-items: center; gap: 10px;
    background: rgba(255,255,255,0.92);
    backdrop-filter: blur(12px);
    border: 1px solid #E2E8F0;
    border-radius: 14px;
    padding: 6px 14px 6px 6px;
    box-shadow: 0 4px 18px rgba(15,23,42,0.06);
  }
  .blue-badge {
    background: #2563EB; color: #FFFFFF;
    font-weight: 700; font-size: 13px;
    padding: 7px 11px; border-radius: 10px;
    display: flex; align-items: center; gap: 5px;
  }
  .brand-text strong { display: block; font-size: 13px; letter-spacing: -0.01em; color: #0F172A; }
  .brand-text span { display: block; font-size: 10px; letter-spacing: 0.08em; color: #64748B; text-transform: uppercase; }

  .status-pill {
    display: flex; align-items: center; gap: 14px;
    background: rgba(255,255,255,0.92);
    backdrop-filter: blur(12px);
    border: 1px solid #E2E8F0;
    border-radius: 14px;
    padding: 8px 16px;
    box-shadow: 0 4px 18px rgba(15,23,42,0.06);
    font-size: 12px;
  }
  .dot-live {
    width: 8px; height: 8px; border-radius: 50%; background: #10B981;
    box-shadow: 0 0 0 3px rgba(16,185,129,0.22);
    display: inline-block; margin-right: 6px;
    animation: pulse 2s infinite;
  }
  @keyframes pulse {
    0%, 100% { box-shadow: 0 0 0 3px rgba(16,185,129,0.22); }
    50% { box-shadow: 0 0 0 6px rgba(16,185,129,0.06); }
  }
  .st-sep { width: 1px; height: 22px; background: #E2E8F0; }
  .st-meta b { display: block; font-size: 11px; color: #0F172A; }
  .st-meta small { font-size: 10px; color: #64748B; letter-spacing: 0.04em; }

  .btn {
    background: rgba(255,255,255,0.94);
    border: 1px solid #E2E8F0;
    border-radius: 12px;
    padding: 9px 14px;
    font-size: 12px; font-weight: 600; color: #1E293B;
    cursor: pointer; transition: all 0.16s ease;
    box-shadow: 0 3px 12px rgba(15,23,42,0.05);
  }
  .btn:hover { background: #F8FAFC; border-color: #CBD5E1; transform: translateY(-1px); }
  .btn.primary { background: #2563EB; color: #FFFFFF; border-color: #2563EB; }
  .btn.primary:hover { background: #1D4ED8; }

  /* Floating 3D-tracked agent labels */
  #labels-layer { position: fixed; inset: 0; pointer-events: none; z-index: 15; overflow: hidden; }
  .ag-tag {
    position: absolute; transform: translate(-50%, -100%);
    display: flex; flex-direction: column; align-items: center; gap: 4px;
    pointer-events: auto; cursor: pointer;
    transition: opacity 0.15s ease;
  }
  .ag-badge-icon {
    width: 28px; height: 28px; border-radius: 50%;
    background: #1E293B; color: #FFFFFF;
    display: flex; align-items: center; justify-content: center;
    font-size: 13px; box-shadow: 0 4px 12px rgba(15,23,42,0.22);
    border: 2px solid #FFFFFF;
  }
  .ag-name-pill {
    background: rgba(255,255,255,0.94);
    border: 1px solid #E2E8F0;
    border-radius: 999px;
    padding: 3px 9px;
    font-size: 11px; font-weight: 600; color: #0F172A;
    white-space: nowrap;
    box-shadow: 0 3px 10px rgba(15,23,42,0.08);
  }
  .ag-speech {
    background: #0F172A; color: #F8FAFC;
    font-size: 11px; padding: 4px 10px; border-radius: 10px;
    max-width: 195px; text-align: center; line-height: 1.3;
    box-shadow: 0 6px 18px rgba(15,23,42,0.22);
    opacity: 0; transform: translateY(4px); transition: all 0.25s ease;
  }
  .ag-speech.show { opacity: 1; transform: translateY(0); }

  /* Right Collapsible Studio Drawer */
  .drawer {
    position: fixed; top: 74px; right: 18px; bottom: 18px; width: 356px;
    background: rgba(255,255,255,0.95);
    backdrop-filter: blur(16px);
    border: 1px solid #E2E8F0;
    border-radius: 18px;
    box-shadow: 0 18px 48px rgba(15,23,42,0.10);
    z-index: 25; display: flex; flex-direction: column; overflow: hidden;
    transition: transform 0.26s cubic-bezier(.22,1,.36,1), opacity 0.2s;
  }
  .drawer.hidden { transform: translateX(390px); opacity: 0; pointer-events: none; }
  .tabs {
    display: grid; grid-template-columns: repeat(4, 1fr);
    padding: 8px; gap: 4px; border-bottom: 1px solid #F1F5F9;
  }
  .kw-wrap { display: flex; flex-wrap: wrap; gap: 6px; }
  .kw-pill { font-size: 11px; font-weight: 600; color: #6D28D9; background: #F5F3FF; border: 1px solid #DDD6FE; border-radius: 999px; padding: 4px 10px; }
  .tab {
    padding: 8px 6px; border-radius: 10px; border: none; background: transparent;
    font-size: 12px; font-weight: 600; color: #64748B; cursor: pointer;
  }
  .tab.active { background: #EFF6FF; color: #2563EB; }
  .drawer-body { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 10px; }

  .agent-card {
    border: 1px solid #E2E8F0; border-radius: 14px; padding: 11px 12px;
    background: #FFFFFF; cursor: pointer; transition: all 0.15s;
  }
  .agent-card:hover { border-color: #93C5FD; box-shadow: 0 4px 14px rgba(37,99,235,0.08); }
  .ac-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; }
  .ac-title { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 700; }
  .ac-dot { width: 10px; height: 10px; border-radius: 50%; }
  .ac-cost { font-size: 10px; font-weight: 600; color: #475569; background: #F1F5F9; padding: 3px 7px; border-radius: 999px; }
  .ac-role { font-size: 11px; color: #64748B; margin-bottom: 5px; }
  .ac-bubble { font-size: 12px; color: #0F172A; background: #F8FAFC; border-radius: 8px; padding: 6px 9px; }

  .log-row {
    border-left: 3px solid #2563EB; background: #F8FAFC;
    border-radius: 0 10px 10px 0; padding: 8px 10px; font-size: 11.5px; line-height: 1.4;
  }
  .log-row.warn { border-left-color: #F59E0B; }
  .log-row.err { border-left-color: #EF4444; }
  .log-meta { font-size: 10px; color: #64748B; margin-bottom: 3px; display: flex; justify-content: space-between; }

  .kb-sec { font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase; letter-spacing: 0.06em; margin: 4px 0 2px; }
  .kb-item {
    border: 1px solid #E2E8F0; border-radius: 12px; padding: 9px 10px; background: #FFFFFF;
    font-size: 12px; line-height: 1.38;
  }
  .kb-item small { color: #2563EB; font-weight: 600; display: block; margin-bottom: 3px; font-size: 11px; }

  .acct-bar {
    position: fixed; bottom: 18px; left: 18px; z-index: 25;
    display: flex; gap: 6px;
    background: rgba(255,255,255,0.92); backdrop-filter: blur(12px);
    border: 1px solid #E2E8F0; border-radius: 14px; padding: 6px;
    box-shadow: 0 6px 20px rgba(15,23,42,0.06);
  }
  .acct-chip {
    border: none; background: transparent; padding: 6px 11px; border-radius: 9px;
    font-size: 11.5px; font-weight: 600; color: #475569; cursor: pointer;
  }
  .acct-chip.active { background: #0F172A; color: #FFFFFF; }
  @media (max-width: 820px) {
    .drawer { width: calc(100% - 36px); top: auto; height: 48%; }
    .status-pill { display: none; }
  }
</style>
</head>
<body>
<div id="scene"></div>
<div id="labels-layer"></div>

<div class="hud-top">
  <div class="hud-group">
    <div class="brand-pill">
      <div class="blue-badge">👥 8</div>
      <div class="brand-text">
        <strong>esse.slaid studio</strong>
        <span>8-AGENT 3D AGENCY</span>
      </div>
    </div>
  </div>

  <div class="hud-group">
    <div class="status-pill">
      <div><span class="dot-live"></span><strong id="mode-lbl">AUTO APPROVE</strong></div>
      <div class="st-sep"></div>
      <div class="st-meta"><b id="pool-lbl">21 жұмыс · 11 пікір</b><small>3 АККАУНТ · LIVE</small></div>
    </div>
  </div>

  <div class="hud-group">
    <div class="status-pill"><span class="dot-live"></span><strong>24/7 АВТОНОМДЫ РЕЖИМ</strong></div>
    <button class="btn" id="btn-reset">⌖ Камера</button>
    <button class="btn" id="btn-drawer">☰ Панель</button>
  </div>
</div>

<div class="acct-bar" id="acct-bar">
  <button class="acct-chip active" data-acc="all">Барлығы</button>
  <button class="acct-chip" data-acc="esse.slaid.kz">@esse.slaid.kz</button>
  <button class="acct-chip" data-acc="studentswork.kz">@studentswork.kz</button>
  <button class="acct-chip" data-acc="pedagog_mektebi">@pedagog_mektebi</button>
</div>

<div class="drawer" id="drawer">
  <div class="tabs">
    <button class="tab active" data-tab="agents">Агенттер</button>
    <button class="tab" data-tab="intel">Зерттеу</button>
    <button class="tab" data-tab="kanban">Канбан</button>
    <button class="tab" data-tab="logs">Логтар</button>
  </div>
  <div class="drawer-body" id="drawer-body"></div>
</div>

<script type="importmap">
{
  "imports": {
    "three": "https://cdn.jsdelivr.net/npm/three@0.168.0/build/three.module.js",
    "three/addons/": "https://cdn.jsdelivr.net/npm/three@0.168.0/examples/jsm/"
  }
}
</script>
<script type="module">
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

// ---------- 1. Crisp Architectural White Studio Scene (The Delegation style) ----------
const container = document.getElementById('scene');
const scene = new THREE.Scene();
scene.background = new THREE.Color(0xffffff);
scene.fog = new THREE.Fog(0xffffff, 28, 56);

const camera = new THREE.PerspectiveCamera(34, window.innerWidth / window.innerHeight, 0.1, 100);
const DEFAULT_CAM = new THREE.Vector3(11.8, 10.6, 12.8);
const DEFAULT_TGT = new THREE.Vector3(0.4, 0.7, 0.2);
camera.position.copy(DEFAULT_CAM);

const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.06;
container.appendChild(renderer.domElement);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.06;
controls.maxPolarAngle = Math.PI / 2.15;
controls.minDistance = 6;
controls.maxDistance = 26;
controls.target.copy(DEFAULT_TGT);

// Soft bright daylight studio lighting
scene.add(new THREE.HemisphereLight(0xffffff, 0xe2e8f0, 1.35));
const dirLight = new THREE.DirectionalLight(0xffffff, 1.15);
dirLight.position.set(10, 18, 9);
dirLight.castShadow = true;
dirLight.shadow.mapSize.set(2048, 2048);
dirLight.shadow.camera.near = 2;
dirLight.shadow.camera.far = 42;
const d = 12;
dirLight.shadow.camera.left = -d;
dirLight.shadow.camera.right = d;
dirLight.shadow.camera.top = d;
dirLight.shadow.camera.bottom = -d;
dirLight.shadow.bias = -0.0005;
scene.add(dirLight);

const fillLight = new THREE.DirectionalLight(0xdbeafe, 0.42);
fillLight.position.set(-10, 9, -8);
scene.add(fillLight);

// Clay-white architectural materials
const clayMat = new THREE.MeshStandardMaterial({ color: 0xf8fafc, roughness: 0.78, metalness: 0.02 });
const clayWarm = new THREE.MeshStandardMaterial({ color: 0xf1f5f9, roughness: 0.82, metalness: 0.02 });
const lineMat = new THREE.LineBasicMaterial({ color: 0xcbd5e1, transparent: true, opacity: 0.65 });

function addClayBox(w, h, d, x, y, z, parent = scene, mat = clayMat) {
  const geo = new THREE.BoxGeometry(w, h, d);
  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.set(x, y, z);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo), lineMat);
  mesh.add(edges);
  parent.add(mesh);
  return mesh;
}

// ---------- 2. Architectural Blueprint Floor & Royal-Blue Perimeter ----------
const FLOOR_W = 14, FLOOR_D = 12;
const floorCanvas = document.createElement('canvas');
floorCanvas.width = 1024; floorCanvas.height = 1024;
const fctx = floorCanvas.getContext('2d');
fctx.fillStyle = '#ffffff';
fctx.fillRect(0, 0, 1024, 1024);
fctx.strokeStyle = '#e2e8f0';
fctx.lineWidth = 2;
const step = 64;
for (let i = 0; i <= 1024; i += step) {
  fctx.beginPath(); fctx.moveTo(i, 0); fctx.lineTo(i, 1024); fctx.stroke();
  fctx.beginPath(); fctx.moveTo(0, i); fctx.lineTo(1024, i); fctx.stroke();
}
// Architectural '+' crosshairs at intersections
fctx.strokeStyle = '#94a3b8';
fctx.lineWidth = 2;
for (let x = step * 2; x < 1024; x += step * 2) {
  for (let y = step * 2; y < 1024; y += step * 2) {
    fctx.beginPath(); fctx.moveTo(x - 8, y); fctx.lineTo(x + 8, y); fctx.stroke();
    fctx.beginPath(); fctx.moveTo(x, y - 8); fctx.lineTo(x, y + 8); fctx.stroke();
  }
}
const floorTex = new THREE.CanvasTexture(floorCanvas);
floorTex.anisotropy = 8;
const floorMesh = new THREE.Mesh(
  new THREE.PlaneGeometry(FLOOR_W, FLOOR_D),
  new THREE.MeshStandardMaterial({ map: floorTex, roughness: 0.92 })
);
floorMesh.rotation.x = -Math.PI / 2;
floorMesh.receiveShadow = true;
scene.add(floorMesh);

// Signature royal-blue architectural perimeter frame
const borderMat = new THREE.MeshBasicMaterial({ color: 0x2563eb });
const bw = 0.09;
[
  [FLOOR_W + bw, 0.03, bw, 0, 0.015, -FLOOR_D / 2],
  [FLOOR_W + bw, 0.03, bw, 0, 0.015, FLOOR_D / 2],
  [bw, 0.03, FLOOR_D + bw, -FLOOR_W / 2, 0.015, 0],
  [bw, 0.03, FLOOR_D + bw, FLOOR_W / 2, 0.015, 0],
].forEach(([w, h, d, x, y, z]) => {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), borderMat);
  m.position.set(x, y, z);
  scene.add(m);
});

// Low architectural partition walls
addClayBox(3.8, 0.85, 0.28, -4.6, 0.425, -0.6);
addClayBox(3.2, 0.85, 0.28, -4.9, 0.425, 3.6);
addClayBox(3.4, 0.85, 0.28, 0.6, 0.425, -4.4);

// ---------- 3. Office Furniture (Desks, Monitors, Whiteboard, Sofa, Round Table, Plants) ----------
const screenMats = {};

function createWorkstation(id, x, z, rotY, accentHex) {
  const g = new THREE.Group();
  g.position.set(x, 0, z);
  g.rotation.y = rotY;
  // Desk top & legs
  addClayBox(1.85, 0.09, 0.95, 0, 0.78, 0, g);
  addClayBox(0.08, 0.76, 0.08, -0.82, 0.38, -0.38, g);
  addClayBox(0.08, 0.76, 0.08, 0.82, 0.38, -0.38, g);
  addClayBox(0.08, 0.76, 0.08, -0.82, 0.38, 0.38, g);
  addClayBox(0.08, 0.76, 0.08, 0.82, 0.38, 0.38, g);
  // Desktop iMac/Monitor
  addClayBox(0.92, 0.58, 0.06, 0, 1.24, -0.20, g);
  addClayBox(0.16, 0.24, 0.06, 0, 0.92, -0.22, g);
  addClayBox(0.38, 0.03, 0.24, 0, 0.83, -0.20, g);
  // Live glowing screen face
  const sm = new THREE.MeshStandardMaterial({
    color: accentHex, emissive: accentHex, emissiveIntensity: 0.35, roughness: 0.25
  });
  screenMats[id] = sm;
  const scr = new THREE.Mesh(new THREE.PlaneGeometry(0.84, 0.50), sm);
  scr.position.set(0, 1.24, -0.165);
  g.add(scr);
  // Keyboard + small desk lamp
  addClayBox(0.56, 0.03, 0.20, 0, 0.84, 0.16, g, clayWarm);
  addClayBox(0.06, 0.42, 0.06, 0.68, 1.02, -0.26, g, clayWarm);
  addClayBox(0.24, 0.12, 0.14, 0.64, 1.24, -0.24, g);
  // Swivel chair
  addClayBox(0.56, 0.08, 0.52, 0, 0.46, 0.76, g, clayWarm);
  addClayBox(0.54, 0.56, 0.08, 0, 0.76, 1.00, g, clayWarm);
  addClayBox(0.09, 0.42, 0.09, 0, 0.22, 0.76, g);
  scene.add(g);
}

// 7 Specialist Desks + Executive Round Table
createWorkstation('visual',  2.3, -2.6, -Math.PI / 2, 0x0d9488);
createWorkstation('copy',    4.9, -2.6, -Math.PI / 2, 0x3b82f6);
createWorkstation('editor',  2.3,  0.1, -Math.PI / 2, 0xf59e0b);
createWorkstation('comment', 4.9,  0.1, -Math.PI / 2, 0x10b981);
createWorkstation('analyst', 2.3,  2.7, -Math.PI / 2, 0x8b5cf6);
createWorkstation('scout',   4.9,  2.7, -Math.PI / 2, 0xec4899);
createWorkstation('leads',  -4.2,  1.8,  Math.PI / 2, 0x06b6d4);

// Executive Round Table for Chief Admin (back-left)
const tableG = new THREE.Group();
tableG.position.set(-2.6, 0, -3.1);
const topCyl = new THREE.Mesh(new THREE.CylinderGeometry(0.95, 0.95, 0.08, 28), clayMat);
topCyl.position.y = 0.76; topCyl.castShadow = true; topCyl.receiveShadow = true;
tableG.add(topCyl);
const pedCyl = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.28, 0.74, 16), clayWarm);
pedCyl.position.y = 0.37; pedCyl.castShadow = true;
tableG.add(pedCyl);
scene.add(tableG);

// Central Kanban Whiteboard
const wbG = new THREE.Group();
wbG.position.set(1.6, 0, 4.35);
wbG.rotation.y = Math.PI;
addClayBox(3.1, 1.45, 0.08, 0, 1.28, 0, wbG);
addClayBox(0.08, 0.58, 0.45, -1.35, 0.29, 0, wbG, clayWarm);
addClayBox(0.08, 0.58, 0.45,  1.35, 0.29, 0, wbG, clayWarm);
// Colored mini sticky notes on whiteboard
[
  [-1.0, 1.55, 0x0d9488], [-0.55, 1.55, 0x3b82f6], [-1.0, 1.22, 0xf59e0b],
  [0.05, 1.55, 0x10b981], [0.55, 1.55, 0xef4444], [0.05, 1.22, 0x3b82f6],
  [1.05, 1.55, 0x0d9488], [1.05, 1.22, 0x10b981],
].forEach(([sx, sy, col]) => {
  const sn = new THREE.Mesh(new THREE.BoxGeometry(0.32, 0.22, 0.02), new THREE.MeshStandardMaterial({ color: col, roughness: 0.5 }));
  sn.position.set(sx, sy, 0.055);
  wbG.add(sn);
});
scene.add(wbG);

// Lounge Sofa (left) & Potted Clay Plants
const sofaG = new THREE.Group();
sofaG.position.set(-5.0, 0, -1.4);
addClayBox(2.3, 0.38, 0.85, 0, 0.22, 0, sofaG, clayWarm);
addClayBox(2.3, 0.55, 0.22, 0, 0.62, -0.32, sofaG);
addClayBox(0.22, 0.45, 0.85, -1.04, 0.42, 0, sofaG);
addClayBox(0.22, 0.45, 0.85,  1.04, 0.42, 0, sofaG);
scene.add(sofaG);

function addPlant(x, z) {
  const pg = new THREE.Group();
  pg.position.set(x, 0, z);
  const pot = new THREE.Mesh(new THREE.CylinderGeometry(0.26, 0.20, 0.42, 14), clayWarm);
  pot.position.y = 0.21; pot.castShadow = true; pg.add(pot);
  for (let i = 0; i < 6; i++) {
    const leaf = new THREE.Mesh(new THREE.ConeGeometry(0.11, 0.52, 6), clayMat);
    const a = (i / 6) * Math.PI * 2;
    leaf.position.set(Math.cos(a) * 0.14, 0.58 + (i % 2) * 0.08, Math.sin(a) * 0.14);
    leaf.rotation.z = Math.cos(a) * 0.42;
    leaf.rotation.x = Math.sin(a) * 0.42;
    leaf.castShadow = true;
    pg.add(leaf);
  }
  scene.add(pg);
}
addPlant(-5.6, -4.4);
addPlant(-5.8,  2.7);
addPlant( 5.8, -4.4);
addPlant( 5.6,  4.2);

// ---------- 4. Eight Cute Matte-Vinyl 3D Agent Characters ----------
const AGENTS_CFG = [
  { id: 'visual',  name: 'Визуал',     icon: '🎨', color: 0x0d9488, acc: 'cap',        home: [1.55, -2.6], face: Math.PI / 2 },
  { id: 'copy',    name: 'Копирайтер', icon: '✍️', color: 0x3b82f6, acc: 'glasses',    home: [4.15, -2.6], face: Math.PI / 2 },
  { id: 'editor',  name: 'Редактор',   icon: '🔎', color: 0xf59e0b, acc: 'cap',        home: [1.55,  0.1], face: Math.PI / 2 },
  { id: 'comment', name: 'Коммент',    icon: '💬', color: 0x10b981, acc: 'headphones', home: [4.15,  0.1], face: Math.PI / 2 },
  { id: 'analyst', name: 'Аналитик',   icon: '📊', color: 0x8b5cf6, acc: 'glasses',    home: [1.55,  2.7], face: Math.PI / 2 },
  { id: 'scout',   name: 'Скаут',      icon: '🔥', color: 0xec4899, acc: 'cap',        home: [4.15,  2.7], face: Math.PI / 2 },
  { id: 'leads',   name: 'Лид CRM',    icon: '🎯', color: 0x06b6d4, acc: 'headphones', home: [-3.45, 1.8], face: -Math.PI / 2 },
  { id: 'admin',   name: 'Бас Админ',  icon: '🛡️', color: 0xef4444, acc: 'headphones', home: [-2.6, -1.85], face: 0 },
];

const labelsLayer = document.getElementById('labels-layer');
const agents3D = {};

function buildCharacter(cfg) {
  const root = new THREE.Group();
  const mat = new THREE.MeshStandardMaterial({ color: cfg.color, roughness: 0.42, metalness: 0.05 });
  const eyeW = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.2 });
  const pupilM = new THREE.MeshStandardMaterial({ color: 0x0f172a, roughness: 0.1 });

  // Torso (capsule)
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.24, 0.34, 8, 16), mat);
  body.position.y = 0.66; body.castShadow = true;
  root.add(body);

  // Cute oversized vinyl head
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.34, 24, 20), mat);
  head.position.y = 1.26; head.castShadow = true;
  root.add(head);

  // Expressive eyes
  [-0.12, 0.12].forEach(ex => {
    const ew = new THREE.Mesh(new THREE.SphereGeometry(0.075, 14, 14), eyeW);
    ew.position.set(ex, 1.28, 0.29);
    root.add(ew);
    const ep = new THREE.Mesh(new THREE.SphereGeometry(0.038, 12, 12), pupilM);
    ep.position.set(ex, 1.28, 0.35);
    root.add(ep);
  });

  // Role accessory (cap / glasses / headphones)
  if (cfg.acc === 'cap') {
    const brim = new THREE.Mesh(new THREE.CylinderGeometry(0.26, 0.28, 0.04, 16), mat);
    brim.position.set(0, 1.50, 0.14); brim.rotation.x = 0.15;
    root.add(brim);
  } else if (cfg.acc === 'headphones') {
    const band = new THREE.Mesh(new THREE.TorusGeometry(0.36, 0.035, 10, 24, Math.PI), mat);
    band.position.y = 1.28;
    root.add(band);
    [-0.35, 0.35].forEach(hx => {
      const cup = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.09, 0.07, 14), mat);
      cup.rotation.z = Math.PI / 2; cup.position.set(hx, 1.26, 0);
      root.add(cup);
    });
  } else if (cfg.acc === 'glasses') {
    const gMat = new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.3 });
    [-0.12, 0.12].forEach(gx => {
      const rim = new THREE.Mesh(new THREE.TorusGeometry(0.085, 0.014, 8, 20), gMat);
      rim.position.set(gx, 1.28, 0.33);
      root.add(rim);
    });
  }

  // Arms & legs for smooth walking animation
  const armL = new THREE.Mesh(new THREE.CapsuleGeometry(0.075, 0.24, 6, 10), mat);
  armL.position.set(-0.31, 0.70, 0); armL.rotation.z = 0.25; armL.castShadow = true;
  const armR = new THREE.Mesh(new THREE.CapsuleGeometry(0.075, 0.24, 6, 10), mat);
  armR.position.set( 0.31, 0.70, 0); armR.rotation.z = -0.25; armR.castShadow = true;
  const legL = new THREE.Mesh(new THREE.CapsuleGeometry(0.085, 0.22, 6, 10), mat);
  legL.position.set(-0.12, 0.22, 0); legL.castShadow = true;
  const legR = new THREE.Mesh(new THREE.CapsuleGeometry(0.085, 0.22, 6, 10), mat);
  legR.position.set( 0.12, 0.22, 0); legR.castShadow = true;
  root.add(armL, armR, legL, legR);

  root.position.set(cfg.home[0], 0, cfg.home[1]);
  root.rotation.y = cfg.face;
  scene.add(root);

  // Floating HTML label + speech bubble
  const tag = document.createElement('div');
  tag.className = 'ag-tag';
  tag.innerHTML = `<div class="ag-speech"></div><div class="ag-badge-icon">${cfg.icon}</div><div class="ag-name-pill">${cfg.name}</div>`;
  tag.addEventListener('click', () => focusAgent(cfg.id));
  labelsLayer.appendChild(tag);

  agents3D[cfg.id] = {
    cfg, root, head, armL, armR, legL, legR, tag,
    speechEl: tag.querySelector('.ag-speech'),
    targetPos: new THREE.Vector3(cfg.home[0], 0, cfg.home[1]),
    targetYaw: cfg.face,
    walking: false,
    speechTimer: 0,
    phase: Math.random() * Math.PI * 2,
  };
}
AGENTS_CFG.forEach(buildCharacter);

function showSpeech(id, text, ms = 4200) {
  const a = agents3D[id];
  if (!a) return;
  a.speechEl.textContent = text;
  a.speechEl.classList.add('show');
  clearTimeout(a.speechTimer);
  a.speechTimer = setTimeout(() => a.speechEl.classList.remove('show'), ms);
}

function sendAgentTo(id, x, z, yaw) {
  const a = agents3D[id];
  if (!a) return;
  a.targetPos.set(x, 0, z);
  a.targetYaw = yaw;
}

// Smooth camera focus on clicked agent
let camGoalPos = null, camGoalTgt = null;
function focusAgent(id) {
  const a = agents3D[id];
  if (!a) return;
  const p = a.root.position;
  camGoalTgt = new THREE.Vector3(p.x, 1.0, p.z);
  camGoalPos = new THREE.Vector3(p.x + 5.2, 5.4, p.z + 6.0);
  if (liveData) {
    const info = (liveData.agents || []).find(x => x.id === id);
    if (info) showSpeech(id, info.bubble, 4500);
  }
}

document.getElementById('btn-reset').addEventListener('click', () => {
  camGoalPos = DEFAULT_CAM.clone();
  camGoalTgt = DEFAULT_TGT.clone();
});

// True 24/7 autonomous studio choreographer (no manual trigger button needed!)
const WAYPOINTS = {
  whiteboard: [1.4, 3.2, 0],
  copy: [3.2, -2.6, Math.PI / 2],
  editor: [0.8, 0.1, Math.PI / 2],
  admin: [-1.4, -2.0, -Math.PI / 2],
  lounge: [-3.8, -1.2, 0.5],
  center: [-0.2, 0.2, 0],
};
const seenHbTs = {};

function moveAndSpeak(id, wpKey, msg, dwellMs = 3800) {
  const a = agents3D[id];
  if (!a) return;
  if (msg) showSpeech(id, msg, dwellMs + 400);
  const wp = WAYPOINTS[wpKey];
  if (wp) {
    sendAgentTo(id, wp[0] + (Math.random() - 0.5) * 0.5, wp[1] + (Math.random() - 0.5) * 0.5, wp[2]);
    setTimeout(() => sendAgentTo(id, a.cfg.home[0], a.cfg.home[1], a.cfg.face), dwellMs);
  }
}

// Staggered 24/7 live work loop reading actual liveData bubbles/slots
let autoCycleIdx = 0;
const AUTO_ORDER = ['scout', 'analyst', 'visual', 'copy', 'editor', 'admin', 'comment', 'leads'];
const TARGET_BY_ROLE = { scout: 'copy', analyst: 'copy', visual: 'whiteboard', copy: 'editor', editor: 'admin', admin: 'whiteboard', comment: 'center', leads: 'lounge' };

setInterval(() => {
  const id = AUTO_ORDER[autoCycleIdx % AUTO_ORDER.length];
  autoCycleIdx += 1;
  const info = liveData && (liveData.agents || []).find(x => x.id === id);
  const msg = info ? info.bubble : null;
  const wp = (info && WAYPOINTS[info.target]) ? info.target : (TARGET_BY_ROLE[id] || 'whiteboard');
  moveAndSpeak(id, wp, msg, 3600);
}, 3200);

// ---------- 5. Animation Loop ----------
const clock = new THREE.Clock();
const projVec = new THREE.Vector3();

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.05);
  const t = clock.elapsedTime;

  if (camGoalPos && camGoalTgt) {
    camera.position.lerp(camGoalPos, 0.07);
    controls.target.lerp(camGoalTgt, 0.07);
    if (camera.position.distanceTo(camGoalPos) < 0.06) { camGoalPos = null; camGoalTgt = null; }
  }
  controls.update();

  for (const id of Object.keys(agents3D)) {
    const a = agents3D[id];
    const dist = a.root.position.distanceTo(a.targetPos);
    if (dist > 0.05) {
      a.walking = true;
      const stepV = a.targetPos.clone().sub(a.root.position).normalize().multiplyScalar(Math.min(dist, dt * 2.1));
      a.root.position.add(stepV);
      const walkYaw = Math.atan2(stepV.x, stepV.z);
      a.root.rotation.y += (walkYaw - a.root.rotation.y) * 0.14;
      const swing = Math.sin(t * 11 + a.phase);
      a.legL.rotation.x = swing * 0.55;
      a.legR.rotation.x = -swing * 0.55;
      a.armL.rotation.x = -swing * 0.45;
      a.armR.rotation.x = swing * 0.45;
      a.root.position.y = Math.abs(Math.sin(t * 11 + a.phase)) * 0.07;
    } else {
      a.walking = false;
      a.root.position.y = Math.sin(t * 2.6 + a.phase) * 0.025;
      a.root.rotation.y += (a.targetYaw - a.root.rotation.y) * 0.1;
      a.legL.rotation.x *= 0.85;
      a.legR.rotation.x *= 0.85;
      a.armL.rotation.x = -0.35 + Math.sin(t * 7 + a.phase) * 0.12;
      a.armR.rotation.x = -0.35 - Math.sin(t * 7 + a.phase) * 0.12;
    }
    if (screenMats[id]) {
      screenMats[id].emissiveIntensity = 0.28 + Math.sin(t * 3 + a.phase) * 0.12;
    }
    // Project 3D head to 2D screen label
    projVec.set(a.root.position.x, a.root.position.y + 1.88, a.root.position.z);
    projVec.project(camera);
    const visible = projVec.z < 1;
    a.tag.style.opacity = visible ? '1' : '0';
    a.tag.style.left = `${(projVec.x * 0.5 + 0.5) * window.innerWidth}px`;
    a.tag.style.top = `${(-projVec.y * 0.5 + 0.5) * window.innerHeight}px`;
  }

  renderer.render(scene, camera);
}
animate();

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// ---------- 6. Live Telemetry Sync (/api/office) ----------
let liveData = null;
let curTab = 'agents';
let curAcct = 'all';

const TG_WA = window.Telegram && window.Telegram.WebApp;
if (TG_WA) { try { TG_WA.ready(); TG_WA.expand(); } catch (e) {} }
const drawer = document.getElementById('drawer');
if (window.innerWidth < 820 || location.search.includes('embed=1')) drawer.classList.add('hidden');
const drawerBody = document.getElementById('drawer-body');
document.getElementById('btn-drawer').addEventListener('click', () => drawer.classList.toggle('hidden'));

document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active');
  curTab = b.dataset.tab;
  renderDrawer();
}));

document.querySelectorAll('.acct-chip').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.acct-chip').forEach(x => x.classList.remove('active'));
  b.classList.add('active');
  curAcct = b.dataset.acc;
  renderDrawer();
}));

function fmtTime(ts) {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleTimeString('kk-KZ', { hour: '2-digit', minute: '2-digit' });
}

function esc(s) {
  return String(s || '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

function renderDrawer() {
  if (!liveData) return;
  if (curTab === 'agents') {
    drawerBody.innerHTML = (liveData.agents || []).map(a => `
      <div class="agent-card" data-focus="${esc(a.id)}">
        <div class="ac-head">
          <div class="ac-title"><span class="ac-dot" style="background:${esc(a.color)}"></span>${esc(a.name)}</div>
          <span class="ac-cost">${esc(a.cost)}</span>
        </div>
        <div class="ac-role">${esc(a.role)} · ${esc(a.metric)}</div>
        <div class="ac-bubble">${esc(a.bubble)}</div>
      </div>
    `).join('');
    drawerBody.querySelectorAll('.agent-card').forEach(c => c.addEventListener('click', () => focusAgent(c.dataset.focus)));
  } else if (curTab === 'intel') {
    const it = liveData.intel || {};
    const comps = (it.competitors || []).map(c => `<span class="kw-pill">@${esc(c)}</span>`).join('');
    const kws = (it.hot_keywords || []).map(k => `<span class="kw-pill">${esc(k.keyword)} (${k.hits})</span>`).join('');
    const rules = (it.style_rules || []).map(r => `<div class="kb-item">📊 ${esc(r)}</div>`).join('');
    const hooks = (it.ab_hooks || []).map(h => `<div class="kb-item"><small>@${esc(h.account)} · ${h.views} қаралым · ${h.likes} лайк</small>${esc(h.hook)}</div>`).join('');
    const leads = (it.hot_leads || []).map(l => `<div class="kb-item"><small>🎯 @${esc(l.account)} · @${esc(l.username)}</small>${esc(l.text)}</div>`).join('');
    drawerBody.innerHTML = `
      <div class="kb-sec">Бақылаудағы бәсекелестер</div>
      <div class="kw-wrap">${comps || '<span class="kw-pill">@mokumin444</span>'}</div>
      <div class="kb-sec">Стиль қорытындылары</div>
      ${rules || '<div class="kb-item">Бәсекелестер дерегі жиналуда</div>'}
      <div class="kb-sec">Тренд кілт сөздер</div>
      <div class="kw-wrap">${kws || '<div class="kb-item">Тренд дерегі жиналуда</div>'}</div>
      <div class="kb-sec">A/B үздік хуктар</div>
      ${hooks || '<div class="kb-item">Өлшенген посттар күтілуде</div>'}
      <div class="kb-sec">Ыстық лидтер (24 сағ)</div>
      ${leads || '<div class="kb-item">Жаңа ыстық лидтер күтілуде</div>'}
    `;
  } else if (curTab === 'kanban') {
    const filterAcc = arr => curAcct === 'all' ? arr : arr.filter(x => x.account === curAcct);
    const planned = filterAcc((liveData.kanban && liveData.kanban.planned) || []);
    const pub = filterAcc((liveData.kanban && liveData.kanban.published) || []);
    drawerBody.innerHTML = `
      <div class="kb-sec">Жоспарда (${planned.length})</div>
      ${planned.length ? planned.map(x => `<div class="kb-item"><small>@${esc(x.account)}</small>${esc(x.slot)} слоты</div>`).join('') : '<div class="kb-item">Бүгінгі барлық слот орындалды</div>'}
      <div class="kb-sec" style="margin-top:8px">Жарияланды (${pub.length})</div>
      ${pub.map(p => `<div class="kb-item"><small>@${esc(p.account)} · ${esc(p.kind)} · ${fmtTime(p.ts)}</small>${esc(p.topic || p.text)}</div>`).join('')}
    `;
  } else {
    const logs = (liveData.logs || []).filter(l => curAcct === 'all' || l.account === curAcct);
    drawerBody.innerHTML = logs.length ? logs.map(l => `
      <div class="log-row ${esc(l.status)}">
        <div class="log-meta"><span>@${esc(l.account)} · ${esc(l.agent)}</span><span>${fmtTime(l.ts)}</span></div>
        <div>${esc(l.msg)}</div>
      </div>
    `).join('') : '<div class="kb-item">Жаңа оқиғалар күтілуде</div>';
  }
}

async function fetchOffice() {
  try {
    const r = await fetch('/api/office', { cache: 'no-store' });
    if (!r.ok) return;
    liveData = await r.json();
    document.getElementById('mode-lbl').textContent = (liveData.admin_mode || 'AUTO') + ' APPROVE';
    const pf = liveData.portfolio || {};
    document.getElementById('pool-lbl').textContent = `${pf.works || 21} жұмыс · ${pf.reviews || 11} пікір`;
    // React immediately whenever an agent reports a brand-new live heartbeat timestamp
    (liveData.agents || []).forEach(ag => {
      if (ag.hb_ts && seenHbTs[ag.id] && ag.hb_ts > seenHbTs[ag.id]) {
        moveAndSpeak(ag.id, ag.target || 'whiteboard', ag.bubble, 4000);
      }
      if (ag.hb_ts) seenHbTs[ag.id] = ag.hb_ts;
    });
    renderDrawer();
  } catch (e) {}
}

fetchOffice();
setInterval(fetchOffice, 4000);
</script>
</body>
</html>
"""
