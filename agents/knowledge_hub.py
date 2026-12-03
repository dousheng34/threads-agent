"""NotebookLM-grade grounded Knowledge Hub & Source Router for threads-agent.

Parses markdown notebooks in `knowledge_notebooks/*.md`, enforces strict
account-level scope isolation (preventing cross-account promo/price/slang leaks),
rotates unused grounded sources cleanly without repetition, and supports
ingesting uploaded NotebookLM `.txt`/`.md` exports from Telegram.
"""
from __future__ import annotations

import glob
import json
import os
import random
import re

_HEADER_RX = re.compile(r"^##\s*\[([^\]]+)\]\s*(.+?)\s*$")
_DEFAULT_NOTEBOOKS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "knowledge_notebooks",
)

# Hard account isolation guards (mirrors quality_gate.py boundaries)
_PRICE_AMOUNT_RX = re.compile(r"\d\s*(?:₸|тг|теңге|тенге)\b", re.I)
_SW_ONLY_RX = re.compile(r"84\s*000|стипендия\s+ұтыс|studentswork\.kz", re.I)
_PM_ONLY_RX = re.compile(r"\bepson\b|принтер\w*\s+ұтыс|pedagog_mektebi", re.I)
_ESSE_ONLY_RX = re.compile(r"esseslaid\.kz|esse\.slaid\.kz", re.I)
_GAMMA_POS_RX = re.compile(r"Gamma-?мен\s+(?:жаса|дайында|жина)|Gamma-?ны\s+(?:қолдан|пайдалан)", re.I)
_INFORMAL_SEN_RX = re.compile(r"(?<![а-яәғқңөұүһі])(сен|сенде|сенің|сені|саған)(?![а-яәғқңөұүһі])", re.I)
_STUDENT_SLANG_RX = re.compile(r"\b(?:летник|рубежка|общага|сессия|стипендия|курстық)\b", re.I)


def _norm_acct(account: str) -> str:
    return (account or "").strip().lstrip("@").lower()


def _scope_matches(scope: str, account: str) -> bool:
    s = (scope or "all").strip().lower()
    acct = _norm_acct(account)
    if s in ("all", "*"):
        return True
    if s == "pedagog":
        return acct == "pedagog_mektebi"
    if s == "student":
        return acct in ("esse.slaid.kz", "studentswork.kz")
    return s.lstrip("@") == acct


def _entry_safe_for_account(text: str, account: str) -> bool:
    acct = _norm_acct(account)
    t = text or ""
    if acct != "studentswork.kz":
        if _PRICE_AMOUNT_RX.search(t) or _SW_ONLY_RX.search(t):
            return False
    if acct != "pedagog_mektebi" and _PM_ONLY_RX.search(t):
        return False
    if acct != "esse.slaid.kz" and _ESSE_ONLY_RX.search(t):
        return False
    if acct == "esse.slaid.kz" and _GAMMA_POS_RX.search(t):
        return False
    if acct == "pedagog_mektebi" and (_INFORMAL_SEN_RX.search(t) or _STUDENT_SLANG_RX.search(t)):
        return False
    return True


def _parse_meta(raw: str) -> dict[str, str]:
    meta: dict[str, str] = {"scope": "all", "kind": "fact", "role": "both"}
    for part in raw.split("|"):
        if ":" in part:
            k, v = part.split(":", 1)
            meta[k.strip().lower()] = v.strip().lower()
    return meta


def parse_notebook_file(path: str) -> list[dict]:
    """Parse one `knowledge_notebooks/*.md` file into structured entry dicts."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    fname = os.path.basename(path)
    entries: list[dict] = []
    cur_meta: dict[str, str] | None = None
    cur_title = ""
    cur_buf: list[str] = []

    def _flush():
        if cur_meta is None:
            return
        body = "\n".join(cur_buf).strip()
        if len(body) < 12:
            return
        full_text = f"{cur_title}: {body}" if cur_title else body
        entries.append({
            "file": fname,
            "scope": cur_meta.get("scope", "all"),
            "kind": cur_meta.get("kind", "fact"),
            "role": cur_meta.get("role", "both"),
            "title": cur_title,
            "body": body,
            "text": full_text[:1450],
        })

    for line in lines:
        m = _HEADER_RX.match(line.strip())
        if m:
            _flush()
            cur_meta = _parse_meta(m.group(1))
            cur_title = m.group(2).strip()
            cur_buf = []
        elif cur_meta is not None:
            cur_buf.append(line)
    _flush()
    return entries


def load_notebook_entries(account: str, base_dir: str | None = None) -> list[dict]:
    """Load all account-compatible, isolation-verified notebook entries."""
    nb_dir = os.path.join(base_dir, "knowledge_notebooks") if base_dir else _DEFAULT_NOTEBOOKS_DIR
    if not os.path.isdir(nb_dir):
        nb_dir = _DEFAULT_NOTEBOOKS_DIR
    out: list[dict] = []
    for path in sorted(glob.glob(os.path.join(nb_dir, "*.md"))):
        for item in parse_notebook_file(path):
            if _scope_matches(item["scope"], account) and _entry_safe_for_account(item["text"], account):
                out.append(item)
    return out


def seed_notebooks_to_db(account: str, kb_add_fn, base_dir: str | None = None) -> int:
    """Seed all matching notebook entries into SQLite `knowledge` via `kb_add_fn`."""
    entries = load_notebook_entries(account, base_dir=base_dir)
    added = 0
    for it in entries:
        kind = it["kind"] if it["kind"] in {"faq", "price", "fact", "example_post", "insight", "case", "trend"} else "fact"
        src = f"notebook:{it['file']}|{it['role']}"[:80]
        weight = 1.25 if kind in ("case", "faq", "price") else (1.2 if kind == "fact" else 1.15)
        try:
            if kb_add_fn(kind, it["text"], source=src, weight=weight):
                added += 1
        except Exception:
            pass
    return added


def pick_grounded_source(
    account: str,
    role: str,
    db_rows_fn,
    kv_get_fn,
    kv_set_fn,
    exclude_recent_n: int = 25,
) -> dict | None:
    """Pick one fresh, non-repeating grounded knowledge entry matching `role`."""
    if db_rows_fn is None:
        return None
    want_service = role in ("service", "promo")
    want_kinds = ("case", "faq", "price", "example_post", "fact") if want_service else ("fact", "insight", "example_post", "faq")
    placeholders = ",".join("?" * len(want_kinds))
    rows = db_rows_fn(
        f"SELECT id, kind, text, source, weight FROM knowledge WHERE active=1 AND kind IN ({placeholders}) ORDER BY weight DESC, id DESC LIMIT 250",
        want_kinds,
    ) or []
    if not rows:
        return None

    used_ids: list[int] = []
    if kv_get_fn is not None:
        try:
            used_ids = [int(x) for x in json.loads(kv_get_fn("kb_used_ids_v4", "[]") or "[]")]
        except Exception:
            used_ids = []
    recent_set = set(used_ids[-exclude_recent_n:])

    cands: list[tuple[float, dict]] = []
    for kid, kind, txt, src, w in rows:
        s_txt = str(txt or "").strip()
        if not s_txt or not _entry_safe_for_account(s_txt, account):
            continue
        src_l = str(src or "").lower()
        score = float(w or 1.0)
        if want_service:
            if "|service" in src_l or kind in ("case", "faq", "price"):
                score += 1.5
            elif "|useful" in src_l:
                score -= 0.4
        else:
            if "|useful" in src_l or kind in ("fact", "insight"):
                score += 1.2
            elif "|service" in src_l or kind in ("case", "price"):
                score -= 0.6
        if int(kid) not in recent_set:
            score += 2.0
        cands.append((score + random.uniform(0.0, 0.35), {
            "id": int(kid),
            "kind": str(kind),
            "text": s_txt,
            "source": str(src or ""),
        }))

    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    chosen = cands[0][1]
    if kv_set_fn is not None:
        try:
            new_used = [x for x in used_ids if x != chosen["id"]] + [chosen["id"]]
            kv_set_fn("kb_used_ids_v4", json.dumps(new_used[-max(exclude_recent_n * 2, 40):]))
        except Exception:
            pass
    return chosen


def ingest_text_source(
    raw_text: str,
    account: str,
    kb_add_fn,
    source_name: str = "tg_upload",
    default_kind: str = "fact",
) -> int:
    """Chunk an uploaded `.txt`/`.md` NotebookLM export or source note into `knowledge` rows."""
    txt = str(raw_text or "").replace("\r\n", "\n").strip()
    if len(txt) < 20:
        return 0
    chunks: list[str] = []
    # 1) Prefer markdown ## sections if present
    if "## " in txt:
        cur_h, cur_b = "", []
        for ln in txt.splitlines():
            s = ln.strip()
            if s.startswith("## "):
                if cur_b or cur_h:
                    combined = f"{cur_h}: {' '.join(cur_b)}".strip(": ")
                    if len(combined) >= 25:
                        chunks.append(combined[:1400])
                cur_h = re.sub(r"^##\s*(\[[^\]]+\]\s*)?", "", s).strip()
                cur_b = []
            elif s.startswith("# "):
                continue
            elif s:
                cur_b.append(s)
        if cur_b or cur_h:
            combined = f"{cur_h}: {' '.join(cur_b)}".strip(": ")
            if len(combined) >= 25:
                chunks.append(combined[:1400])
    else:
        # 2) Paragraph/bullet grouping into 120..900 char blocks
        buf = ""
        for para in re.split(r"\n{2,}", txt):
            p = re.sub(r"\s+", " ", para).strip()
            if len(p) < 15:
                continue
            if len(buf) + len(p) + 1 <= 850:
                buf = (buf + "\n" + p).strip() if buf else p
            else:
                if len(buf) >= 25:
                    chunks.append(buf[:1400])
                buf = p[:1400]
        if len(buf) >= 25:
            chunks.append(buf[:1400])

    if not chunks and len(txt) >= 25:
        chunks = [txt[:1400]]

    added = 0
    kind = default_kind if default_kind in {"faq", "price", "fact", "example_post", "insight", "case", "trend"} else "fact"
    for ch in chunks:
        if _entry_safe_for_account(ch, account):
            try:
                if kb_add_fn(kind, ch, source=f"nb_import:{source_name}"[:80], weight=1.35):
                    added += 1
            except Exception:
                pass
    return added


def format_grounded_card(entry: dict | None, role: str = "") -> str:
    """Format the chosen grounded source into a concise, mandatory writer anchor."""
    if not entry or not entry.get("text"):
        return ""
    mode_lbl = "НАҚТЫ ҚЫЗМЕТ КЕЙСІ/ФАКТІСІ" if role in ("service", "promo") else "НАҚТЫ ТЕКСЕРІЛГЕН ДЕРЕК (SOURCE-GROUNDED)"
    return (
        f"\n{mode_lbl} (ПОСТТЫҢ НЕГІЗІ — ойдан факт, сан не жалған ғалым ҚОСПА, осы нақты ойға сүйеніп тірі қазақша жаз):\n"
        f"[{entry.get('kind', 'fact')}] {entry['text'][:900]}\n"
    )
