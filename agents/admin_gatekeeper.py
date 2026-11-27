"""Chief Admin / Gatekeeper Agent (`ADMIN_MODE=auto` by default).

Single authority that accepts outputs from Visual Agent + Copywriter Agent,
verifies Editor Agent's `PASS` stamp, checks publishing limits, records a
full per-agent audit trail in SQLite (`agent_pipeline_log`), and executes
the publish gateway.
"""
from __future__ import annotations

import json
import os
import time


def admin_mode() -> str:
    m = os.environ.get("ADMIN_MODE", "auto").strip().lower()
    return m if m in ("auto", "approve") else "auto"


def ensure_audit_table(db_exec_fn) -> None:
    if db_exec_fn is None:
        return
    try:
        db_exec_fn(
            """CREATE TABLE IF NOT EXISTS agent_pipeline_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                account TEXT NOT NULL,
                mode TEXT NOT NULL,
                visual_count INTEGER DEFAULT 0,
                copy_revisions INTEGER DEFAULT 0,
                editor_status TEXT NOT NULL,
                editor_score INTEGER DEFAULT 0,
                editor_issues TEXT DEFAULT '',
                admin_decision TEXT NOT NULL,
                post_id TEXT DEFAULT '',
                reason TEXT DEFAULT ''
            )"""
        )
    except Exception:
        pass


def record_audit(
    db_exec_fn,
    *,
    account: str,
    mode: str,
    visual_pkg: dict | None,
    copy_pkg: dict | None,
    editor_verdict: dict,
    decision: str,
    post_id: str = "",
    reason: str = "",
) -> None:
    if db_exec_fn is None:
        return
    ensure_audit_table(db_exec_fn)
    try:
        db_exec_fn(
            """INSERT INTO agent_pipeline_log(
                ts, account, mode, visual_count, copy_revisions,
                editor_status, editor_score, editor_issues,
                admin_decision, post_id, reason
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                int(time.time()),
                str(account or ""),
                str(mode or "post"),
                len((visual_pkg or {}).get("ids") or []),
                int((copy_pkg or {}).get("revisions") or 0),
                str((editor_verdict or {}).get("status") or "UNKNOWN"),
                int((editor_verdict or {}).get("score") or 0),
                json.dumps((editor_verdict or {}).get("issues") or [], ensure_ascii=False)[:400],
                str(decision),
                str(post_id or ""),
                str(reason or "")[:300],
            ),
        )
    except Exception:
        pass


def review_and_publish(
    *,
    account: str,
    copy_pkg: dict,
    editor_verdict: dict,
    publish_fn,
    visual_pkg: dict | None = None,
    limit_check_fn=None,
    db_exec_fn=None,
    notify_fn=None,
    dry: bool = False,
) -> dict:
    """Chief Admin decision gate (default ADMIN_MODE=auto).

    1. Reject immediately if Editor Agent did not issue `PASS`.
    2. Check publishing limits if `limit_check_fn` is provided.
    3. In `approve` mode, hold (HELD_FOR_APPROVAL) and never call publish_fn.
    4. In `auto` mode, publish via `publish_fn(copy_pkg, visual_pkg)` and log audit row.
    """
    mode = (visual_pkg or {}).get("mode") or "post"

    # Gate 1: Editor Agent must stamp PASS
    if (editor_verdict or {}).get("status") != "PASS":
        reason = "; ".join((editor_verdict or {}).get("issues") or ["editor_rejected"])
        record_audit(
            db_exec_fn,
            account=account,
            mode=mode,
            visual_pkg=visual_pkg,
            copy_pkg=copy_pkg,
            editor_verdict=editor_verdict,
            decision="REJECTED_BY_EDITOR",
            reason=reason,
        )
        if notify_fn:
            try:
                notify_fn(f"🛡️ Admin Gatekeeper [{account}]: Редактор өткізбеді ({reason[:160]})")
            except Exception:
                pass
        return {"ok": False, "decision": "REJECTED_BY_EDITOR", "post_id": None, "reason": reason}

    # Gate 2: Limit check (spacing / daily cap)
    if not dry and limit_check_fn is not None:
        lim = limit_check_fn()
        if lim:
            record_audit(
                db_exec_fn,
                account=account,
                mode=mode,
                visual_pkg=visual_pkg,
                copy_pkg=copy_pkg,
                editor_verdict=editor_verdict,
                decision="BLOCKED_LIMIT",
                reason=str(lim),
            )
            return {"ok": False, "decision": "BLOCKED_LIMIT", "post_id": None, "reason": str(lim)}

    if dry:
        record_audit(
            db_exec_fn,
            account=account,
            mode=mode,
            visual_pkg=visual_pkg,
            copy_pkg=copy_pkg,
            editor_verdict=editor_verdict,
            decision="APPROVED_DRY",
        )
        return {"ok": True, "decision": "APPROVED_DRY", "post_id": None, "reason": ""}

    # Gate 3: manual mode never auto-publishes (it used to only change the log label)
    if admin_mode() == "approve":
        record_audit(
            db_exec_fn,
            account=account,
            mode=mode,
            visual_pkg=visual_pkg,
            copy_pkg=copy_pkg,
            editor_verdict=editor_verdict,
            decision="HELD_FOR_APPROVAL",
            reason="ADMIN_MODE=approve",
        )
        return {"ok": False, "decision": "HELD_FOR_APPROVAL", "post_id": None, "reason": "ADMIN_MODE=approve"}

    # Gate 4: Auto-approve & publish via the sole gateway
    post_id = publish_fn(copy_pkg, visual_pkg)
    record_audit(
        db_exec_fn,
        account=account,
        mode=mode,
        visual_pkg=visual_pkg,
        copy_pkg=copy_pkg,
        editor_verdict=editor_verdict,
        decision="PUBLISHED_AUTO",
        post_id=str(post_id or ""),
    )
    return {
        "ok": bool(post_id),
        "decision": "PUBLISHED_AUTO",
        "post_id": post_id,
        "reason": "",
    }


def pipeline_summary(db_rows_fn, hours: int = 24) -> dict:
    """Return per-agent pipeline counters for the last N hours (for coordinator / admin)."""
    if db_rows_fn is None:
        return {"total": 0, "published": 0, "rejected": 0, "blocked": 0}
    try:
        since = int(time.time()) - hours * 3600
        rows = db_rows_fn(
            "SELECT admin_decision, COUNT(*) FROM agent_pipeline_log WHERE ts>? GROUP BY admin_decision",
            (since,),
        ) or []
        counts = {str(k): int(v) for k, v in rows}
        return {
            "total": sum(counts.values()),
            "published": counts.get("PUBLISHED_AUTO", 0) + counts.get("PUBLISHED_APPROVED", 0),
            "rejected": counts.get("REJECTED_BY_EDITOR", 0),
            "blocked": counts.get("BLOCKED_LIMIT", 0),
            "held": counts.get("HELD_FOR_APPROVAL", 0),
            "breakdown": counts,
        }
    except Exception:
        return {"total": 0, "published": 0, "rejected": 0, "blocked": 0}


def record_live_activity(
    kv_set_fn,
    agent_id: str,
    account: str,
    action: str,
    target: str = "desk",
) -> None:
    """Persist real-time agent heartbeat & room target to kv for the 3D AI Studio Office."""
    if kv_set_fn is None or not agent_id:
        return
    try:
        payload = json.dumps(
            {
                "ts": int(time.time()),
                "agent": str(agent_id),
                "account": str(account or ""),
                "action": str(action or "")[:90],
                "target": str(target or "desk"),
            },
            ensure_ascii=False,
        )
        kv_set_fn(f"live_ag_{agent_id}", payload)
    except Exception:
        pass
