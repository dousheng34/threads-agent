"""Deterministic non-colliding editorial publishing schedule (Asia/Almaty, UTC+5).

Each business account gets POSTS_PER_DAY (default 6) slots tuned to its audience's
active hours: strictly 3 Useful/Value posts (including at most 1 visual carousel/photo)
and 3 Native Service/Promo posts, spaced >= MIN_GAP_MIN apart within one account and
>= COLLIDE_MIN apart across sibling accounts so all 3 feeds never fire at once.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import random

import campaigns
from agents import editorial_insights, content_editor

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
VERSION = 7  # bump: v4 3 Useful + 3 Service (6 posts/day) architecture

# --- publishing day (Almaty). Nothing is ever scheduled outside this window. ---
DAY_START_MIN = 6 * 60    # 06:00
DAY_END_MIN = 23 * 60     # 23:00 (inclusive end: a window may end at 23:00, never later)
MIN_WINDOW_MIN = 15
# --- photo-rec accounts: pedagog_mektebi + esse.slaid.kz -------------------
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
    09:00-12:00 x1.5 on weekdays, x1.25 extra on Wed/Thu; clamped to 1.0."""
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
        "weekday": [("09:00", "11:30"), ("12:00", "13:30"), ("14:15", "15:45"), ("16:30", "18:00"), ("18:45", "20:15"), ("21:00", "22:50")],
        "weekend": [("10:45", "12:30"), ("12:45", "14:20"), ("15:00", "16:35"), ("17:15", "18:50"), ("19:30", "21:00"), ("21:30", "22:55")],
    },
    "esse.slaid.kz": {
        "weekday": [("08:45", "10:25"), ("11:00", "12:40"), ("13:20", "15:00"), ("15:40", "17:20"), ("18:05", "19:50"), ("20:30", "22:30")],
        "weekend": [("10:00", "11:40"), ("12:15", "13:55"), ("14:35", "16:15"), ("16:55", "18:35"), ("19:15", "20:50"), ("21:20", "22:45")],
    },
    "pedagog_mektebi": {
        "weekday": [("07:30", "08:55"), ("09:40", "11:20"), ("12:25", "14:05"), ("15:15", "16:55"), ("17:55", "19:40"), ("20:30", "22:15")],
        "weekend": [("09:15", "10:50"), ("11:30", "13:10"), ("13:55", "15:35"), ("16:20", "18:00"), ("18:45", "20:25"), ("21:00", "22:30")],
    },
}
DEFAULT_WINDOWS = {
    "weekday": [("09:00", "10:40"), ("11:20", "13:00"), ("13:45", "15:25"), ("16:15", "17:55"), ("18:40", "20:20"), ("21:00", "22:40")],
    "weekend": [("10:15", "11:55"), ("12:30", "14:10"), ("14:50", "16:30"), ("17:15", "18:55"), ("19:35", "21:10"), ("21:40", "22:50")],
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def posts_per_day() -> int:
    return max(1, min(_env_int("POSTS_PER_DAY", 6), 7))


def min_gap_min() -> int:
    return max(45, _env_int("MIN_GAP_MIN", 75))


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
    if editorial_insights.enabled(acct) or content_editor.enabled(acct):
        cap = _env_int("MAX_POSTS_PER_DAY", 5)
        if cap > 0:
            n = min(n, cap)
    wins = windows_for(acct, day, profile)
    while len(wins) < n:
        i = max(range(len(wins)), key=lambda k: wins[k][1] - wins[k][0])
        a, b = wins[i]
        mid = (a + b) // 2
        wins[i:i + 1] = [(a, mid), (mid, b)]
    if len(wins) > n:
        r = rng_for(acct, day, "drop")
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
    """Assign exact 3 Useful/Value + 3 Service daily mix (6 posts/day total):

    Value / Useful half (3 posts):
      1. 1 visual slot: `car_t` (carousel when `carousel=True`) OR `photo` (`carousel=False`)
      2. `useful` #1 (source-grounded tip, checklist, AI tool, mistake->fix)
      3. `useful` #2 — or `poll` on Wednesday (`day.weekday() == 2`), or `rubric` when `rubric=True`

    Commercial / Service half (3 posts):
      4. `service` #1
      5. `service` #2
      6. `promo` (when active campaign is due) OR `service` #3
    """
    rng = rng_for(acct, day, "roles")
    w = _apply_priority_weights(weights, day)
    times = sorted(times)
    car_t = None
    if carousel and len(times) >= 3:
        if acct in PHOTO_REC_ACCOUNTS:
            cands = [t for t in times if 9 <= _hour(t) < 12] or \
                    [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        else:
            cands = [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        car_t = max(cands, key=lambda t: (w.get(_hour(t), 0.5), rng.random()))

    text = [t for t in times if t != car_t]
    roles = {str(t): "useful" for t in text}

    # 1) When carousel is disabled, reserve 1 visual slot as `photo`.
    if car_t is None and text:
        if acct in PHOTO_REC_ACCOUNTS:
            ph_cands = [t for t in text if 9 <= _hour(t) < 12] or [t for t in text if 11 <= _hour(t) <= 20] or text
            best_ph = max(ph_cands, key=lambda t: (9 <= _hour(t) < 12, w.get(_hour(t), 0.5), -abs(_hour(t) - 10)))
        else:
            ph_cands = [t for t in text if 11 <= _hour(t) <= 20] or text
            best_ph = max(ph_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 14)))
        roles[str(best_ph)] = "photo"

    # 2) Allocate Service half: for 6 total slots -> 3 service slots (or 2 service + 1 promo).
    total_posts = len(times)
    target_service = max(1, total_posts // 2) if total_posts >= 2 else 0
    promo_due = campaigns.should_publish_promo_slot(acct, day, last_promo_ts=last_promo_ts, now_ts=now_ts)

    # Spread service slots across midday/afternoon/evening (>= 11:00 first) so morning 09:00 stays open for useful/poll/rubric
    all_free = [t for t in text if roles[str(t)] == "useful"]
    free_for_service = [t for t in all_free if _hour(t) >= 11]
    if len(free_for_service) < target_service:
        free_for_service = sorted(free_for_service + [t for t in all_free if t not in free_for_service])
    service_picks: list[int] = []
    if free_for_service and target_service:
        if len(free_for_service) >= target_service:
            # Prefer evenly spaced slots across morning / afternoon / evening
            step = len(free_for_service) / target_service
            used_idx = set()
            for k in range(target_service):
                idx = min(len(free_for_service) - 1, int(round((k + 0.5) * step - 0.5)))
                while idx in used_idx and idx + 1 < len(free_for_service):
                    idx += 1
                used_idx.add(idx)
                service_picks.append(free_for_service[idx])
        else:
            service_picks = list(free_for_service)

    for i, t in enumerate(service_picks):
        if i == len(service_picks) - 1 and promo_due:
            roles[str(t)] = "promo"
        else:
            roles[str(t)] = "service"

    # 3) Wednesday poll or weekday rubric converts one free `useful` text slot (preserving all 3 service slots)
    if day.weekday() == 2:
        p_cands = [t for t in text if roles[str(t)] == "useful"]
        if p_cands:
            best_p = max(p_cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 11)))
            roles[str(best_p)] = "poll"

    if rubric:
        r_cands = [t for t in text if roles[str(t)] == "useful"]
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
            skip_reasons.append({"slot": t, "reason": "late"})
    if fire in skipped:
        return None
    if last_post_ts and now_ts - last_post_ts < spacing_s:
        skipped.append(fire)
        skip_reasons.append({"slot": fire, "reason": "spacing"})
        return None
    return fire
