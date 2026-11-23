"""Copywriter Specialist Agent.

Sole responsibility: draft and polish Kazakh post copy and carousel captions
for each account's voice, and revise text when `editor_agent` requests fixes.
Never renders images and never publishes directly.
"""
from __future__ import annotations

import re
import portfolio_studio

_TRAILING_DOT_RE = re.compile(r"\.\s*$")


def clean_copy(text: str, max_len: int = 490) -> str:
    """Normalize whitespace, strip trailing dots on lines, and enforce Threads 500-char limit."""
    lines = [str(ln).rstrip() for ln in str(text or "").strip().splitlines()]
    cleaned = []
    for ln in lines:
        if ln and not ln.endswith("...") and not ln.endswith("…"):
            ln = _TRAILING_DOT_RE.sub("", ln)
        cleaned.append(ln)
    out = "\n".join(cleaned).strip()
    if len(out) > max_len:
        out = out[: max_len - 1].rstrip(" .,;:-")
    return _TRAILING_DOT_RE.sub("", out)


def polish_carousel_caption(account: str, base_caption: str, topic: str = "", tag: str = "") -> dict:
    """Package and polish a carousel caption produced for a VisualPackage."""
    acc_key = portfolio_studio.resolve_account_key(account)
    st = portfolio_studio.ACCOUNT_STYLES[acc_key]
    text = clean_copy(base_caption, max_len=490)
    return {
        "agent": "copy_agent",
        "account": acc_key,
        "kind": "портфолио-карусель",
        "topic": clean_copy(topic or "Портфолио", max_len=120),
        "tag": tag or st["tag"],
        "text": text,
        "revisions": 0,
    }


def write_with_review(
    account: str,
    draft_fn,
    editor_review_fn,
    *,
    kind: str = "",
    topic: str = "",
    tag: str = "",
    visual_pkg: dict | None = None,
    max_revisions: int = 2,
) -> tuple[dict, dict]:
    """Run the Copywriter <-> Editor feedback loop (up to max_revisions).

    `draft_fn(feedback: str) -> str` produces or revises copy.
    Returns `(copy_pkg, editor_verdict)`.
    """
    acc_key = portfolio_studio.resolve_account_key(account)
    feedback = ""
    last_pkg: dict = {}
    last_verdict: dict = {"agent": "editor_agent", "status": "REJECT", "score": 0, "issues": ["empty draft"]}

    for rev in range(max_revisions + 1):
        raw_text = draft_fn(feedback) or ""
        text = clean_copy(raw_text, max_len=490)
        last_pkg = {
            "agent": "copy_agent",
            "account": acc_key,
            "kind": kind or "пост",
            "topic": clean_copy(topic, max_len=120),
            "tag": tag,
            "text": text,
            "revisions": rev,
        }
        last_verdict = editor_review_fn(account, last_pkg, visual_pkg=visual_pkg)
        if last_verdict.get("status") == "PASS":
            return last_pkg, last_verdict
        issues = last_verdict.get("issues") or []
        feedback = "; ".join(issues[:4])
    return last_pkg, last_verdict
