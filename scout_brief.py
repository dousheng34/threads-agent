"""Scout-brief loader for threads-agent.

Pure functions, zero network, zero LLM calls: the exact same parsing runs
in unit tests and in production (same pattern as quality_gate.py).

Reads the scout market brief `scout/scout-full-brief-2026-11-20.md` from the
repo root (path relative to this file) and extracts only what the bot may
reuse: content angles per account (section 8) and the competitor watchlist
(section 2). Foreign text, prices and comments are NEVER copied into a
post: angles are prompt context only (idea / mechanic, not ready text),
and the watchlist is handles only.

Return shape of load_scout_brief():
    {
        "studentswork.kz": ["<angle>", ...],   # section 8, per account
        "esse.slaid.kz":   ["<angle>", ...],
        "pedagog_mektebi": ["<angle>", ...],
        "trends":   [...all angles, studentswork -> esse -> pedagog...],
        "watchlist": ["diplom_academ.kz", ...],  # section 2, @handles only
        "brief_date": "2026-11-20",  # YYYY-MM-DD from the filename
                                      # scout-full-brief-YYYY-MM-DD.md, else None
        "age_days": 1,                # today minus brief_date; from the file
                                      # mtime when the filename has no date
    }

Missing / empty / unparsable file -> {} (never raises). A new brief dated
after 2026-11-20 needs either a new default filename or SCOUT_BRIEF_PATH.
"""
from __future__ import annotations

import datetime
import os
import re

ACCOUNTS = ("studentswork.kz", "esse.slaid.kz", "pedagog_mektebi")

DEFAULT_BRIEF_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "scout",
    "scout-full-brief-2026-11-20.md",
)

_NICHE_TO_ACCOUNT = {
    "studentswork": "studentswork.kz",
    "esse": "esse.slaid.kz",
    "pedagog": "pedagog_mektebi",
}
_HANDLE_RX = re.compile(r"@([A-Za-z0-9._]{2,40})")
_ITEM_RX = re.compile(r"^\s*\d+\.\s+(.+?)\s*$")
_HEADING_RX = re.compile(r"^#{1,4}\s+(.+?)\s*$")
_DATE_RX = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _brief_date_and_age(path: str) -> tuple[str | None, int | None]:
    """(brief_date, age_days) for a brief file.

    brief_date: YYYY-MM-DD from the filename (scout-full-brief-YYYY-MM-DD.md),
    else None. age_days: today minus brief_date; when the filename has no
    date, today minus the file mtime date. Never raises.
    """
    today = datetime.date.today()
    m = _DATE_RX.search(os.path.basename(path))
    brief_date: str | None = None
    if m:
        try:
            d = datetime.date.fromisoformat(m.group(1))
        except ValueError:
            d = None
        if d is not None:
            brief_date = d.isoformat()
            return brief_date, (today - d).days
    try:
        mtime_date = datetime.date.fromtimestamp(os.path.getmtime(path))
    except OSError:
        return brief_date, None
    return brief_date, (today - mtime_date).days


def _section(text: str, num: int) -> str:
    """Markdown body of `## <num>. ...` up to the next `## <n>.` heading."""
    m = re.search(rf"^##\s+{num}\.\s.*$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s+\d+\.\s", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def _subsections(section: str) -> dict[str, str]:
    """Split a section by its `###` headings -> {heading: body}."""
    out: dict[str, list[str]] = {}
    cur: str | None = None
    for line in section.splitlines():
        h = _HEADING_RX.match(line)
        if h:
            cur = h.group(1).strip()
            out.setdefault(cur, [])
        elif cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def _account_from_heading(heading: str) -> str | None:
    """'... (studentswork.kz)' / 'studentswork.kz' / niche keyword -> account."""
    low = heading.lower()
    for acct in ACCOUNTS:
        if acct in low:
            return acct
    for key, acct in _NICHE_TO_ACCOUNT.items():
        if key in low:
            return acct
    return None


def load_scout_brief(path: str | None = None) -> dict:
    """Load the scout brief. Missing/empty/unparsable file -> {} (never raises)."""
    if path is None:
        path = os.environ.get("SCOUT_BRIEF_PATH") or DEFAULT_BRIEF_PATH
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        return {}
    if not text.strip():
        return {}
    try:
        angles: dict[str, list[str]] = {}
        # Section 8: numbered angles per account. "Ескерту:" items are
        # warnings, not angles, and are skipped.
        for heading, body in _subsections(_section(text, 8)).items():
            acct = _account_from_heading(heading)
            if acct is None:
                continue
            items = []
            for line in body.splitlines():
                m = _ITEM_RX.match(line)
                if not m:
                    continue
                item = m.group(1).strip()
                if not item or item.lower().startswith("ескерту:"):
                    continue
                if item not in items:
                    items.append(item)
            if items:
                angles[acct] = items
        # Section 2: competitor @handles per niche, order preserved, deduped.
        watchlist: list[str] = []
        for heading, body in _subsections(_section(text, 2)).items():
            if _account_from_heading(heading) is None:
                continue
            for handle in _HANDLE_RX.findall(body):
                if handle not in watchlist:
                    watchlist.append(handle)
    except Exception:
        return {}
    if not angles and not watchlist:
        return {}
    trends = [a for acct in ACCOUNTS for a in angles.get(acct, [])]
    out: dict = dict(angles)
    out["trends"] = trends
    out["watchlist"] = watchlist
    brief_date, age_days = _brief_date_and_age(path)
    out["brief_date"] = brief_date
    out["age_days"] = age_days
    return out
