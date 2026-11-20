"""Editorial publishing schedule for the business accounts (Asia/Almaty, UTC+5).

What this module really does (no "human" simulation):
- Each business account gets exactly POSTS_PER_DAY (default 5) publish times a day, one inside each of the
  account's audience windows (students / teachers keep different days). The minute inside a window comes from a
  seeded random generator, the seed being account + date (+ optional SCHEDULE_SEED), so the same day always gives
  the same times: a restart or a lost plan file rebuilds the identical schedule instead of a new one.
- Times differ day to day and account to account, but stay inside daytime windows with at least MIN_GAP_MIN
  between two posts of one account and COLLIDE_MIN between posts of different accounts (every worker can
  recompute the other accounts' times, so no coordination service is needed).
- One of the five times can be the carousel, one is reserved for the service (promotional) post; nothing adds a
  sixth: `due_slot` never catches up missed times (a slot more than MAX_LATE_MIN late is skipped, not shifted),
  and the caller also checks a hard daily cap against what was actually published.
"""
import datetime
import hashlib
import os
import random

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
VERSION = 2

# (start, end) in "HH:MM" Almaty. One post per window. Picked for each audience, not for a clock grid.
WINDOWS = {
    # university/college students: late mornings, after classes, evening study, late evening scroll
    "studentswork.kz": {
        "weekday": [("09:40", "11:20"), ("12:30", "14:30"), ("15:30", "17:40"), ("18:40", "20:40"), ("21:10", "22:50")],
        "weekend": [("10:40", "12:20"), ("13:00", "15:00"), ("16:00", "18:00"), ("19:00", "20:50"), ("21:20", "22:50")],
    },
    # school and university students preparing slides / essays
    "esse.slaid.kz": {
        "weekday": [("08:50", "10:40"), ("12:00", "14:00"), ("15:00", "17:20"), ("18:30", "20:30"), ("21:00", "22:30")],
        "weekend": [("10:20", "12:00"), ("12:50", "14:50"), ("15:40", "17:40"), ("18:40", "20:30"), ("21:00", "22:30")],
    },
    # teachers: before lessons, lunch break / between shifts, after school, evening planning
    "pedagog_mektebi": {
        "weekday": [("07:10", "08:20"), ("12:30", "14:10"), ("15:30", "17:30"), ("19:00", "20:40"), ("21:00", "22:20")],
        "weekend": [("09:10", "10:50"), ("11:40", "13:40"), ("15:00", "17:00"), ("18:40", "20:30"), ("21:00", "22:20")],
    },
}
DEFAULT_WINDOWS = {
    "weekday": [("09:00", "10:50"), ("12:00", "14:00"), ("15:00", "17:00"), ("18:30", "20:30"), ("21:00", "22:40")],
    "weekend": [("10:20", "12:00"), ("12:50", "14:50"), ("15:40", "17:40"), ("18:40", "20:30"), ("21:00", "22:40")],
}


def _env_int(name, default):
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def posts_per_day():
    return max(1, min(_env_int("POSTS_PER_DAY", 5), 8))


def min_gap_min():
    return max(45, _env_int("MIN_GAP_MIN", 75))


def collide_min():
    return max(0, _env_int("COLLIDE_MIN", 12))


def max_late_min():
    return max(5, _env_int("MAX_LATE_MIN", 25))


def _hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def windows_for(acct, day, profile=None):
    """Audience windows for this account and day, as (start_minute, end_minute). Profile key `post_windows` overrides."""
    src = (profile or {}).get("post_windows") or WINDOWS.get(acct) or DEFAULT_WINDOWS
    kind = "weekend" if day.weekday() >= 5 else "weekday"
    wins = src.get(kind) or src.get("weekday") or DEFAULT_WINDOWS[kind]
    return [(_hm(a), _hm(b)) for a, b in wins]


def rng_for(acct, day, extra=""):
    salt = os.environ.get("SCHEDULE_SEED", "")
    h = hashlib.sha256(f"threads-schedule|v{VERSION}|{acct}|{day.isoformat()}|{salt}|{extra}".encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def _ts(day, minute):
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=ALMATY).timestamp()) + minute * 60


def plan_times(acct, day, profile=None, avoid=(), n=None):
    """Exactly n publish timestamps for one account and day, deterministic for (acct, day, SCHEDULE_SEED, avoid)."""
    n = n or posts_per_day()
    wins = windows_for(acct, day, profile)
    while len(wins) < n:          # more posts than windows: split the widest window in two
        i = max(range(len(wins)), key=lambda k: wins[k][1] - wins[k][0])
        a, b = wins[i]
        mid = (a + b) // 2
        wins[i:i + 1] = [(a, mid), (mid, b)]
    if len(wins) > n:             # fewer posts: keep an evenly spread subset of windows, chosen by the seed
        r = rng_for(acct, day, "drop")
        keep = sorted(r.sample(range(len(wins)), n))
        wins = [wins[i] for i in keep]
    rng = rng_for(acct, day)
    gap, coll = min_gap_min(), collide_min()
    avoid_m = [(t - _ts(day, 0)) // 60 for t in avoid]
    chosen = []
    for a, b in wins:
        best, best_score = None, None
        for _ in range(80):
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


def business_accounts(configured, profiles):
    return sorted(a for a in configured if (profiles.get(a) or {}).get("is_biz"))


def all_times(day, configured, profiles):
    """Times of every business account for the day. Accounts are planned in name order; each one avoids the earlier
    ones, so every worker process computes the same result without talking to the others."""
    out, taken = {}, []
    for a in business_accounts(configured, profiles):
        out[a] = plan_times(a, day, profiles.get(a), avoid=taken)
        taken += out[a]
    return out


def _hour(t):
    return datetime.datetime.fromtimestamp(t, ALMATY).hour


def assign_roles(acct, day, times, carousel=False, rubric=False, weights=None):
    """Roles for the day's times. Carousel: a 10:00-21:59 time (best reach hour when data exists), never the first post.
    Service (promotional, reserved): exactly one, not the first post and >=2.5h from the carousel. Rest: trend
    (auto_meme may turn one trend into meme, the rubric takes one trend). Returns (text_slots, roles, carousel_ts)."""
    rng = rng_for(acct, day, "roles")
    w = weights or {}
    times = sorted(times)
    car_t = None
    if carousel and len(times) >= 3:
        cands = [t for t in times[1:] if 10 <= _hour(t) <= 21] or times[1:]
        car_t = max(cands, key=lambda t: (w.get(_hour(t), 0.5), rng.random()))
    text = [t for t in times if t != car_t]
    far = [t for t in text[1:] if car_t is None or abs(t - car_t) >= 2.5 * 3600] or text[1:] or text
    service = rng.choice(far) if far else None
    roles = {str(t): ("service" if t == service else "trend") for t in text}
    if rubric:
        cands = [t for t in text if roles[str(t)] == "trend" and 10 <= _hour(t) <= 21] or \
                [t for t in text if roles[str(t)] == "trend"]
        if cands:
            best = max(cands, key=lambda t: (w.get(_hour(t), 0.5), -abs(_hour(t) - 15)))
            roles[str(best)] = "rubric"
    return text, roles, car_t


def due_slot(plan, now_ts, last_post_ts=None, max_late=None, spacing_min=None):
    """Which planned text slot to publish now, if any. Never a catch-up burst:
    - a slot more than max_late minutes in the past is marked skipped (not moved, not replaced);
    - at most one slot per call, the most recent one that is due;
    - nothing if the last real post was less than spacing_min minutes ago (then the slot is skipped).
    Mutates plan["done"]/plan["skipped"]; returns the slot timestamp to publish or None."""
    max_late = (max_late or max_late_min()) * 60
    spacing = (spacing_min if spacing_min is not None else min(min_gap_min(), 60)) * 60
    done = plan.setdefault("done", [])
    skipped = plan.setdefault("skipped", [])
    due = [t for t in plan.get("slots", []) if t <= now_ts and t not in done]
    if not due:
        return None
    for t in due:
        done.append(t)
    fire = max(due)
    for t in due:
        if t != fire or now_ts - t > max_late:
            skipped.append(t)
    if fire in skipped:
        return None
    if last_post_ts and now_ts - last_post_ts < spacing:
        skipped.append(fire)
        return None
    return fire
