"""Independent Editor / Quality Auditor Agent.

Sole responsibility: audit copy & visual packages against owner standards
before Chief Admin accepts them for publishing:
  - Pure, natural Kazakh without AI-template clichés
  - Zero trailing dots on hooks/CTAs
  - Zero leaked personal phone numbers (+7 7...)
  - Zero unauthorized tenge prices on esse.slaid.kz / pedagog_mektebi
  - Visual asset integrity (files exist and non-empty when attached)

Runs 100% locally in Python ($0 tokens) by default.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
import portfolio_studio

_AI_CLICHES = (
    "қорытындылай келе",
    "заманауи әлемде",
    "маңызды рөл атқарады",
    "бүгінгі таңда көптеген",
    "осылайша біз",
    "в современном мире",
    "играет важную роль",
)
_PHONE_RE = re.compile(r"(?:\+7|8)[\s\-]?\(?7\d{2}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
_PRICE_RE = re.compile(r"\b\d{3,6}\s*(?:тг|теңге|₸|kzt)\b", re.IGNORECASE)
_NO_PRICE_ACCOUNTS = {"esse", "pedagog"}


def review(account: str, copy_pkg: dict, visual_pkg: dict | None = None) -> dict:
    """Audit CopyPackage (+ optional VisualPackage) and return PASS / REJECT verdict."""
    acc_key = portfolio_studio.resolve_account_key(account)
    text = str((copy_pkg or {}).get("text") or "").strip()
    issues: list[str] = []
    score = 100

    if not text or len(text) < 12:
        issues.append("мәтін тым қысқа немесе бос")
        score -= 60
    if len(text) > 500:
        issues.append(f"Threads лимитінен асты ({len(text)} > 500 таңба)")
        score -= 35
    if text.endswith(".") and not text.endswith("..."):
        issues.append("соңында артық нүкте тұр")
        score -= 15

    low = text.lower()
    for cliche in _AI_CLICHES:
        if cliche in low:
            issues.append(f"ИИ-шаблон тіркес табылды: «{cliche}»")
            score -= 25

    if _PHONE_RE.search(text):
        issues.append("мәтінде телефон нөмірі бар (тек профильдегі сілтеме болуы керек)")
        score -= 40

    if acc_key in _NO_PRICE_ACCOUNTS and _PRICE_RE.search(text):
        issues.append("бұл аккаунтта нақты баға жазуға болмайды (баға тек WhatsApp-та)")
        score -= 35

    if visual_pkg:
        paths = visual_pkg.get("paths") or []
        if not paths:
            issues.append("визуал пакетте сурет жоқ")
            score -= 50
        else:
            missing = [p for p in paths if not Path(p).exists() or Path(p).stat().st_size < 1024]
            if missing:
                issues.append(f"визуал файл табылмады немесе бос: {len(missing)} дана")
                score -= 50

    score = max(0, min(100, score))
    status = "PASS" if not issues and score >= 70 else "REJECT"
    return {
        "agent": "editor_agent",
        "account": acc_key,
        "status": status,
        "score": score,
        "issues": issues,
        "checked_at": int(time.time()),
    }
