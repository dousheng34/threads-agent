"""Deterministic non-colliding editorial publishing schedule (Asia/Almaty, UTC+5).

Each business account gets POSTS_PER_DAY (default 4) slots tuned to its audience's
active hours, spaced >= MIN_GAP_MIN apart within one account and >= COLLIDE_MIN apart
across sibling accounts owned by the same operator so all 3 feeds never fire at once.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import random

import campaigns

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
VERSION = 6  # bump: forces all plans to reset to the 85% organic / 15% native commercial mix immediately

# --- publishing day (Almaty). Nothing is ever scheduled outside this window. ---
DAY_START_MIN = 6 * 60    # 06:00
DAY_END_MIN = 23 * 60     # 23:00 (inclusive end: a window may end at 23:00, never later)
MIN_WINDOW_MIN = 15
# --- photo-rec accounts: pedagog_mektebi + esse.slaid.kz -------------------
# These two accounts grow through photos: their only daily visual post
# (photo or carousel) rides the 09:00-12:00 Almaty recommendation window
# instead of the midday peak, so it gets the morning feed. studentswork.kz
# is NOT in this set — its photo slot keeps the old 11:00-20:00 peak.
PHOTO_REC_ACCOUNTS: frozenset = frozenset({"esse.slaid.kz", "pedagog_mektebi"})
PHOTO_REC_MORNING_START_MIN = 9 * 60    # 09:00
PHOTO_REC_MORNING_END_MIN = 12 * 60     # 12:00
MORNING_START_MIN = 9 * 60
MORNING_END_MIN = 12 * 60
PRIORITY_WEEKDAYS = (2, 3)
MORNING_BOOST = 1.0
WED_THU_BOOST = 0.5


def _guard_windows(wins: list[tuple[int, int]], day: datetime.date) -> list[tuple[int, int]]:
    """Fail-closed: clip every window to 06:00-23:00 Almaty, drop the rest.
    Guarantees a non-empty list (falls back to the clipped DEFAULT_WINDOWS)."""
    out = []
    for a, b in wins:
        a2, b2 = max(a, DAY_START_MIN), min(b, DAY_END_MIN)
        if b2 - a2 >= MIN_WINDOW_MIN:
            out.append((a2, b2))
    if out:
        return out
    kind = "weekend" if day.weekday() >= 5 else "weekday"
    return [(max(_hm(a), DAY_START_MIN), min(_hm(b), DAY_END_MIN))
            for a, b in DEFAULT_WINDOWS[kind]]


def _window_priority(day: datetime.date, a: int, b: int) -> float:
    """>=1.0; >1.0 only for windows overlapping weekday 09:00-12:00
    (up to 2.0, 2.5 on Wed/Thu). Night/weekend windows stay at 1.0."""
    w = 1.0
    if day.weekday() < 5 and b > a:
        overlap = max(0, min(b, MORNING_END_MIN) - max(a, MORNING_START_MIN))
        if overlap:
            w += MORNING_BOOST * overlap / (b - a)
            if day.weekday() in PRIORITY_WEEKDAYS:
                w += WED_THU_BOOST
    return w


def _apply_priority_weights(weights: dict | None, day: datetime.date) -> dict:
    """Smart-times weights stay primary: multiply them, never replace.
    09:00-12:00 x1.5 on weekdays, x1.25 extra on Wed/Thu; clamped to 1.0.
    With no smart data (weights == {}) the 0.5 default gets the same boost,
    so the morning bias applies before data accumulates."""
    if day.weekday() >= 5:
        return dict(weights or {})
    out = {}
    for h in range(24):
        v = (weights or {}).get(h, 0.5)
        if 9 <= h < 12:
            v *= 1.5
            if day.weekday() in PRIORITY_WEEKDAYS:
                v *= 1.25
        out[h] = min(v, 1.0)
    return out

WINDOWS = {
    "studentswork.kz": {
        "weekday": [("09:00", "11:30"), ("12:45", "14:40"), ("15:50", "18:00"), ("19:00", "21:10"), ("21:30", "23:00")],
        "weekend": [("10:45", "12:30"), ("13:15", "15:15"), ("16:15", "18:15"), ("19:15", "21:15"), ("21:40", "23:00")],
    },
    "esse.slaid.kz": {
        "weekday": [("09:00", "10:50"), ("12:10", "14:10"), ("15:10", "17:20"), ("18:30", "20:30"), ("21:10", "22:45")],
        "weekend": [("10:20", "12:10"), ("13:00", "14:55"), ("15:50", "17:50"), ("18:50", "20:45"), ("21:15", "22:45")],
    },
    "pedagog_mektebi": {
        "weekday": [("07:20", "08:30"), ("12:30", "14:15"), ("15:40", "17:40"), ("19:00", "20:50"), ("21:10", "22:30")],
        "weekend": [("09:15", "11:00"), ("11:50", "13:50"), ("15:10", "17:10"), ("18:45", "20:40"), ("21:05", "22:30")],
    },
}
DEFAULT_WINDOWS = {
    "weekday": [("09:15", "11:00"), ("12:15", "14:15"), ("15:15", "17:15"), ("18:45", "20:45"), ("21:10", "22:45")],
    "weekend": [("10:30", "12:15"), ("13:00", "15:00"), ("15:45", "17:45"), ("18:45", "20:45"), ("21:10", "22:45")],
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def posts_per_day() -> int:
    return max(1, min(_env_int("POSTS_PER_DAY", 5), 7))


def min_gap_min() -> int:
    return max(45, _env_int("MIN_GAP_MIN", 90))


def collide_min() -> int:
    return max(0, _env_int("COLLIDE_MIN", 18))


def max_late_min() -> int:
    return max(5, _env_int("MAX_LATE_MIN", 25))


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def windows_for(acct: str, day: datetime.date, profile: dict | None = None) -> list[tuple[int, int]]:
    src = (profile or {}).get("post_windows") or WINDOWS.get(acct) or DEFAULT_WINDOWS
    kind = "weekend" if day.weekday() >= 5 else "weekday"
    wins = src.get(kind) or src.get("weekday") or DEFAULT_WINDOWS[kind]
    # Single choke point: every caller (plan_times, all_times) and every
    # profile post_windows override goes through this guard.
    return _guard_windows([(_hm(a), _hm(b)) for a, b in wins], day)


def rng_for(acct: str, day: datetime.date, extra: str = "") -> random.Random:
    salt = os.environ.get("SCHEDULE_SEED", "")
    h = hashlib.sha256(f"threads-schedule|v{VERSION}|{acct}|{day.isoformat()}|{salt}|{extra}".encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def _ts(day: datetime.date, minute: int) -> int:
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=ALMATY).timestamp()) + minute * 60


def plan_times(acct: str, day: datetime.date, profile: dict | None = None, avoid=(), n: int | None = None) -> list[int]:
    """Deterministic `n` Almaty publish timestamps for `(acct, day)` avoiding sibling collisions."""
    n = n or posts_per_day()
    wins = windows_for(acct, day, profile)
    while len(wins) < n:
        i = max(range(len(wins)), key=lambda k: wins[k][1] - wins[k][0])
        a, b = wins[i]
        mid = (a + b) // 2
        wins[i:i + 1] = [(a, mid), (mid, b)]
    if len(wins) > n:
        r = rng_for(acct, day, "drop")
        # Weighted keep (deterministic: seeded rng only breaks ties):
        # morning windows survive the cut first.
        order = sorted(range(len(wins)),
                       key=lambda i: (-_window_priority(day, *wins[i]), r.random()))
        keep = sorted(order[:n])
        wins = [wins[i] for i in keep]
    rng = rng_for(acct, day)
    gap, coll = min_gap_min(), collide_min()
    avoid_m = [(t - _ts(day, 0)) // 60 for t in avoid]
    chosen: list[int] = []
    for a, b in wins:
        best, best_score = a, None
        # Priority days: half the draws come from the 09:00-12:00 overlap
        # of this window, so publish minutes drift toward the morning peak.
        m_lo, m_hi = max(a, MORNING_START_MIN), min(b, MORNING_END_MIN)
        morning = day.weekday() < 5 and m_hi > m_lo
        for _ in range(90):
            m = rng.randint(m_lo, m_hi) if (morning and rng.random() < 0.5) else rng.randint(a, b)
            ok_gap = all(abs(m - c) >= gap for c in chosen)
            ok_coll = all(abs(m - x) >= coll for x in avoid_m)
            if ok_gap and ok_coll:
                best = m
                break
            score = min([abs(m - c) / gap for c in chosen] + [abs(m - x) / max(coll, 1) for x in avoid_m] + [9])
            # Tie-break only: gap/collision still dominate (a morning minute
            # with a bad gap scores < 1.0 and loses to any clean minute).
            if morning and MORNING_START_MIN <= m < MORNING_END_MIN:
                score += 0.5 + (0.25 if day.weekday() in PRIORITY_WEEKDAYS else 0)
            if best_score is None or score > best_score:
                best, best_score = m, score
        chosen.append(best)
    return sorted(_ts(day, m) for m in chosen)


def business_accounts(configured, profiles: dict) -> list[str]:
    return sorted(a for a in configured if (profiles.get(a) or {}).get("is_biz"))


def all_times(day: datetime.date, configured, profiles: dict) -> dict[str, list[int]]:
    """Compute collision-free schedule across all sibling business accounts."""
    out, taken = {}, []
    for a in business_accounts(configured, profiles):
        out[a] = plan_times(a, day, profiles.get(a), avoid=taken)
        taken += out[a]
    return out


def _hour(t: int) -> int:
    return datetime.datetime.fromtimestamp(t, ALMATY).hour


def assign_roles(
    acct: str,
    day: datetime.date,
    times: list[int],
    carousel: bool = False,
    rubric: bool = False,
    weights: dict | None = None,
    last_promo_ts: int | float = 0,
    now_ts: int | float | None = None,
) -> tuple[list[int], dict[str, str], int | None]:
    """Assign exact 5-slot daily mix:
    - 1 visual slot: `photo` (or `car_t` when `carousel=True`) — strictly max 1 visual/day
    - 1 `trend` slot (or `rubric` on rubric weekday when `rubric=True`)
    - 1 `useful` slot (AI tools & practical resources for students/teachers)
    - 2 service/giveaway slots: `service` + `promo` (when giveaway active) or 2 `service` slots
    - on Wednesday (`day.weekday() == 2`) one free `trend` slot becomes `poll`
      (max 1 poll/day); the `poll` role is rendered in bot.make_post_biz as
      a "сауалнама" post — this module only assigns the role, never the text.
    """
    rng = rng_for(acct, day, "roles")
    w = _apply_priority_weights(weights, day)  # smart weights x morning boost
    times = sorted(times)
    car_t = None
    if carousel and len(times) >= 3:
        if acct in PHOTO_REC_ACCOUNTS:
            # Photo-rec (PR #20): the day's visual post rides the 09:00-12:00
            # morning recommendation window — the SAME window carousel_slot()
            # uses at execution time. Without this the plan showed an evening
            # carousel time (21.11: esse 19:55, pedagog 20:17) that nothing
            # ever executed (the carousels actually ran 10:24 / 11:27), so
            # the evening 'carousel' looked silently missed.
            cands = [t for t in times if 9 <= _hour(t) < 12] or \
                    [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        else:
            cands = [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        car_t = max(cands, key=lambda t: (w.get(_hour(t), 0.5), rng.random()))
    text = [t for t in times if t != car_t]
    roles = {str(t): "trend" for t in text}

    # 1) If carousel is off, assign exactly 1 slot as "photo" (midday/evening peak)
    # Photo-rec accounts (pedagog_mektebi, esse.slaid.kz): the photo slot goes
    # to the 09:00-12:00 morning recommendation window instead, so the day's
    # only visual post rides the morning feed.
    if car_t is None and text:
        if acct in PHOTO_REC_ACCOUNTS:
            ph_cands = [t for t in text if 9 <= _hour(t) < 12] or [t for t in text if 11 <= _hour(t) <= 20] or text
            best_ph = max(ph_cands, key=lambda t: (_hour(t) >= 9 and _hour(t) < 12, w.get(_hour(t), 0.5), -abs(_hour(t) - 10)))
        else:
            ph_cands = [t for t in text if 11 <= _hour(t) <= 20] or text
            best_ph = max(ph_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 14)))
        roles[str(best_ph)] = "photo"

    # 2) Commercial budget (~15% overall = at most 1 commercial slot on ~3-4 days/week:
    # ~5% promo when active campaign due, ~10% native service on alternating days).
    # Remaining slots stay 85% pure organic (life/humor, trend/meme, academic insight, audience dialogue).
    promo_due = campaigns.should_publish_promo_slot(acct, day, last_promo_ts=last_promo_ts, now_ts=now_ts)
    acct_bias = sum(ord(ch) for ch in str(acct or "")) % 2
    service_day = ((day.toordinal() + acct_bias) % 2 == 0)
    comm_cands = [t for t in text if roles[str(t)] == "trend" and 12 <= _hour(t) <= 22] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if comm_cands and (promo_due or service_day):
        best_comm = max(comm_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 18)))
        roles[str(best_comm)] = "promo" if promo_due else "service"

    # 3) Academic / methodological insight slot (15%: ChatGPT mistakes, verified stats/tables, ҚМЖ Bloom/descriptors — no forced CTA)
    use_cands = [t for t in text if roles[str(t)] == "trend" and 10 <= _hour(t) <= 21] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if use_cands:
        best_use = max(use_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 15)))
        roles[str(best_use)] = "useful"

    # 4) Audience dialogue / relatable question slot (15%: sparks comments & shares, zero ad)
    dlg_cands = [t for t in text if roles[str(t)] == "trend" and _hour(t) >= 13] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if len(dlg_cands) >= 2:
        best_dlg = rng.choice(dlg_cands)
        roles[str(best_dlg)] = "dialogue"

    # 5) Wednesday poll: one free "trend" slot becomes "poll" (max 1/day).
    # Runs BEFORE the rubric step so the poll actually gets a slot on
    # Wednesdays (a rubric day): the rubric below falls back to "useful"
    # when no "trend" slot is left. The "poll" role itself is handled in
    # bot.make_post_biz (вид "сауалнама") — here it is only assigned.
    if day.weekday() == 2:
        p_cands = [t for t in text if roles[str(t)] == "trend"]
        if p_cands:
            best_p = max(p_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 11)))
            roles[str(best_p)] = "poll"

    # 6) Optional weekday "rubric" takes the remaining "trend" slot (or falls back to "useful" if <5 slots)
    if rubric:
        r_cands = [t for t in text if roles[str(t)] == "trend"] or [
            t for t in text if roles[str(t)] == "useful"
        ]
        if r_cands:
            best_r = max(r_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 11)))
            roles[str(best_r)] = "rubric"
    return text, roles, car_t


def due_slot(plan: dict, now_ts: float, last_post_ts: float | None = None, max_late: int | None = None, spacing_min: int | None = None):
    """Return one due slot without catch-up bursts after restarts."""
    max_late_s = (max_late or max_late_min()) * 60
    spacing_s = (spacing_min if spacing_min is not None else min(min_gap_min(), 60)) * 60
    done = plan.setdefault("done", [])
    skipped = plan.setdefault("skipped", [])
    skip_reasons = plan.setdefault("skip_reasons", [])
    due = [t for t in plan.get("slots", []) if t <= now_ts and t not in done]
    if not due:
        return None
    for t in due:
        done.append(t)
    fire = max(due)
    for t in due:
        if t != fire or now_ts - t > max_late_s:
            skipped.append(t)
            # B1: keep the reason with the skipped slot — "late" covers
            # both an over-late slot and one superseded by a newer due slot.
            skip_reasons.append({"slot": t, "reason": "late"})
    if fire in skipped:
        return None
    if last_post_ts and now_ts - last_post_ts < spacing_s:
        skipped.append(fire)
        skip_reasons.append({"slot": fire, "reason": "spacing"})
        return None
    return fire
