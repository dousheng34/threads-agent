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
VERSION = 4

WINDOWS = {
    "studentswork.kz": {
        "weekday": [("09:50", "11:30"), ("12:45", "14:40"), ("15:50", "18:00"), ("19:00", "21:10"), ("21:30", "23:00")],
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
    return [(_hm(a), _hm(b)) for a, b in wins]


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
        keep = sorted(r.sample(range(len(wins)), n))
        wins = [wins[i] for i in keep]
    rng = rng_for(acct, day)
    gap, coll = min_gap_min(), collide_min()
    avoid_m = [(t - _ts(day, 0)) // 60 for t in avoid]
    chosen: list[int] = []
    for a, b in wins:
        best, best_score = a, None
        for _ in range(90):
            m = rng.randint(a, b)
            ok_gap = all(abs(m - c) >= gap for c in chosen)
            ok_coll = all(abs(m - x) >= coll for x in avoid_m)
            if ok_gap and ok_coll:
                best = m
                break
            score = min([abs(m - c) / gap for c in chosen] + [abs(m - x) / max(coll, 1) for x in avoid_m] + [9])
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
    """
    rng = rng_for(acct, day, "roles")
    w = weights or {}
    times = sorted(times)
    car_t = None
    if carousel and len(times) >= 3:
        cands = [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        car_t = max(cands, key=lambda t: (w.get(_hour(t), 0.5), rng.random()))
    text = [t for t in times if t != car_t]
    roles = {str(t): "trend" for t in text}

    # 1) If carousel is off, assign exactly 1 slot as "photo" (midday/evening peak)
    if car_t is None and text:
        ph_cands = [t for t in text if 11 <= _hour(t) <= 20] or text
        best_ph = max(ph_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 14)))
        roles[str(best_ph)] = "photo"

    # 2) Primary "service" slot
    srv_cands = [t for t in text if roles[str(t)] == "trend" and _hour(t) >= 12] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if srv_cands:
        srv1 = rng.choice(srv_cands)
        roles[str(srv1)] = "service"

    # 3) Second service/giveaway slot: "promo" if active campaign due, else a 2nd "service" slot
    promo_due = campaigns.should_publish_promo_slot(acct, day, last_promo_ts=last_promo_ts, now_ts=now_ts)
    sec_cands = [t for t in text if roles[str(t)] == "trend" and 12 <= _hour(t) <= 22] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if sec_cands:
        best_sec = max(sec_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 19)))
        roles[str(best_sec)] = "promo" if promo_due else "service"

    # 4) Dedicated "useful" slot (AI tools & practical tips for students/teachers)
    use_cands = [t for t in text if roles[str(t)] == "trend" and 10 <= _hour(t) <= 21] or [
        t for t in text if roles[str(t)] == "trend"
    ]
    if use_cands:
        best_use = max(use_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 16)))
        roles[str(best_use)] = "useful"

    # 5) Optional weekday "rubric" takes the remaining "trend" slot (or falls back to "useful" if <5 slots)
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
    due = [t for t in plan.get("slots", []) if t <= now_ts and t not in done]
    if not due:
        return None
    for t in due:
        done.append(t)
    fire = max(due)
    for t in due:
        if t != fire or now_ts - t > max_late_s:
            skipped.append(t)
    if fire in skipped:
        return None
    if last_post_ts and now_ts - last_post_ts < spacing_s:
        skipped.append(fire)
        return None
    return fire
