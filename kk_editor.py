"""Optional final Kazakh wording pass by a second model (OpenAI), OFF by default.

Split of work:
  * Claude (bot.py) keeps the facts, the business data, the strategy and the draft.
  * This pass may only change wording, word order and rhythm so the post reads like native spoken Kazakh.
It never decides what to say. Every number, price, link, @handle, Latin brand word and acronym of the
source must survive, no new number may appear, and the result must pass the same publish gate.
Anything else -> the Claude text is used unchanged (fail safe, never "no text" because of this step).

Enable (all three needed, nothing is read from code):
  KK_EDITOR=openai
  OPENAI_API_KEY=<key>              (Railway variable; this module only reads it from the environment)
  OPENAI_KK_MODEL=<model name>      (no default on purpose: choosing a paid model is the owner's decision)
Optional: OPENAI_BASE_URL (default https://api.openai.com/v1), KK_EDITOR_TIMEOUT (default 40 s).
"""
from __future__ import annotations

import os
import re

import requests

import quality_gate as qg

LAST = {"mode": "off", "why": ""}

SYSTEM = (
    "Сен қазақ тілінде туып-өскен, Threads-те жазатын редакторсың. Саған дайын пост беріледі: оның мазмұнын, "
    "фактілерін, сандарын, сілтемесін, брендін, кім сөйлеп тұрғанын (студент, мұғалім не команда «біз») және пішінін "
    "(тізім, диалог, сұрақ, бір жолдық ой) ӨЗГЕРТПЕЙСІҢ. Тек сөз тәртібін, калька мен кітаби тіркестерді, ырғақты түзетесің: "
    "ауызекі, табиғи, қысқа қазақша болсын. Қазақстанда өмірде айтылатын орыс сөзі (дедлайн, реально, слайд, ҚМЖ, КСП) "
    "қалса болады; бірақ бір сөйлемнің грамматикасы екі тілге бөлінбесін. Мәтін орысша болса, орысша қалсын. "
    "Жаңа ой, жаңа сан, жаңа уәде, жаңа CTA, эмодзи, хэштег ҚОСПА. Ұзартпа: мүмкін болса қысқарт. "
    "Соңына нүкте қойма. Тек дайын мәтінді қайтар, ешқандай түсініктеме, тырнақша не «міне» жазба."
)

_NUM_RX = re.compile(r"\d+(?:[.,\s]\d{3})*(?:[.,]\d+)?")
_URL_RX = re.compile(r"(?:https?://)?[\w-]+(?:\.[\w-]+)*\.(?:kz|com|ru|me|org|net)(?:/[\w/.-]*)?", re.I)
_HANDLE_RX = re.compile(r"@[\w.]+")
_LATIN_RX = re.compile(r"\b[A-Za-z][A-Za-z+.-]{1,}\b")
_ACRONYM_RX = re.compile(r"\b[А-ЯЁӘҒҚҢӨҰҮҺІ]{2,6}\b")


def enabled() -> bool:
    return (os.environ.get("KK_EDITOR", "off").strip().lower() == "openai"
            and bool(os.environ.get("OPENAI_API_KEY")) and bool(os.environ.get("OPENAI_KK_MODEL")))


def _norm_num(n: str) -> str:
    return re.sub(r"[\s.,]", "", n)


def entities(text: str) -> dict:
    t = str(text or "")
    urls = {u.lower().rstrip("/.") for u in _URL_RX.findall(t)}
    no_url = _URL_RX.sub(" ", t)
    return {
        "numbers": {_norm_num(n) for n in _NUM_RX.findall(no_url)},
        "urls": urls,
        "handles": {h.lower().rstrip(".") for h in _HANDLE_RX.findall(t)},
        "latin": {w.lower() for w in _LATIN_RX.findall(_HANDLE_RX.sub(" ", no_url))},
        "acronyms": set(_ACRONYM_RX.findall(t)),
    }


def preserved(src: str, out: str) -> list[str]:
    """What the edit lost or invented ([] = facts intact)."""
    a, b = entities(src), entities(out)
    probs = []
    for k in ("numbers", "urls", "handles", "latin", "acronyms"):
        lost = a[k] - b[k]
        if lost:
            probs.append(f"{k} жоғалды: {', '.join(sorted(lost))[:80]}")
    new_nums = b["numbers"] - a["numbers"]
    if new_nums:
        probs.append(f"жаңа сан пайда болды: {', '.join(sorted(new_nums))[:60]}")
    new_urls = b["urls"] - a["urls"]
    if new_urls:
        probs.append(f"жаңа сілтеме: {', '.join(sorted(new_urls))[:60]}")
    return probs


def _call(text: str, kind: str, voice: str) -> str:
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    r = requests.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"},
        json={"model": os.environ["OPENAI_KK_MODEL"],
              "messages": [{"role": "system", "content": SYSTEM},
                           {"role": "user", "content": f"Пост түрі: {kind or 'пост'}. Кім сөйлейді: {voice or 'аккаунт'}.\n\nПОСТ:\n{text}"}]},
        timeout=float(os.environ.get("KK_EDITOR_TIMEOUT", "40")),
    )
    r.raise_for_status()
    return (r.json()["choices"][0]["message"]["content"] or "").strip()


def polish(text: str, kind: str = "", voice: str = "", own_account: str = "", profiles: dict | None = None) -> str:
    """Return the native-Kazakh wording of ONE post part (call it per `---` part), or `text` itself when off or unsafe."""
    LAST.update(mode="off", why="")
    if not text or not enabled():
        return text
    try:
        out = _call(text, kind, voice)
    except Exception as e:                      # network, quota, bad key, unknown model: keep Claude's text
        LAST.update(mode="fallback", why=f"api: {type(e).__name__}")
        return text
    out = out.strip().strip("«»\"").strip()
    why = []
    if not out or out.upper() == "SKIP":
        why.append("бос жауап")
    else:
        why += qg.hard_problems(out, "post", own_account, profiles or {})
        why += preserved(text, out)
        if len(out) > len(text) * 1.2 + 20:
            why.append("ұзарып кетті")
    if why:
        LAST.update(mode="fallback", why="; ".join(why)[:300])
        return text
    LAST.update(mode="openai", why="")
    return out
