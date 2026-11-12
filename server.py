#!/usr/bin/env python3
"""Always-on runner for the Threads agent. No Gumloop needed.

- every 60s: look for new comments and answer them (Claude is called ONLY when there is a new comment)
- 8-10 posts per day at random times (09:30-23:30 Almaty), at least 1h apart
- Sunday 11:00 Almaty: refresh the token + self-review (lessons)

Env: CLAUDE_API_KEY, THREADS_TOKEN (first start only), THREADS_ACCOUNT, DATA_DIR, POLL_SECONDS
"""
import os, sys, time, shutil, datetime, traceback, io, contextlib

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DATA_DIR", "/data")
ACCOUNT = os.environ.get("THREADS_ACCOUNT", "doushenggenshin")
POLL = int(os.environ.get("POLL_SECONDS", "60"))
os.makedirs(DATA, exist_ok=True)
os.environ["DATA_DIR"] = DATA
os.environ["THREADS_ACCOUNT"] = ACCOUNT

# first start: put token and persona into the data volume
tok_path = os.path.join(DATA, f"token_{ACCOUNT}.txt")
if not os.path.exists(tok_path):
    t = os.environ.get("THREADS_TOKEN", "").strip()
    if not t:
        sys.exit("No token file and THREADS_TOKEN is empty")
    open(tok_path, "w").write(t); os.chmod(tok_path, 0o600)
for fn in (f"persona_{ACCOUNT}.md", f"style_{ACCOUNT}.md", f"business_{ACCOUNT}.md"):   # always take the latest persona/style from the repo
    src = os.path.join(HERE, fn)
    if os.path.exists(src):
        shutil.copy(src, os.path.join(DATA, fn))

sys.argv = [sys.argv[0]]  # bot.py reads argv at import time
import bot  # noqa: E402

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
done = set()  # (kind, date, hour) already executed

def log(*a):
    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)

def safe(name, fn, *args, **kw):
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(*args, **kw)
        out = buf.getvalue().strip()
        if out and out != "[]":
            log(name, out[:1500])
    except Exception:
        log(name, "ERROR", traceback.format_exc()[-800:])

def once(kind, now, hour):
    key = (kind, now.date().isoformat(), hour)
    if key in done:
        return False
    done.add(key)
    if len(done) > 200:
        done.clear(); done.add(key)
    return True

import json, random, time

PLAN_FILE = os.path.join(DATA, f"plan_{ACCOUNT}.json")

def make_plan(now):
    """Irregular day: 8-10 posts at random times 09:30-23:30, at least 1h apart, none at night."""
    pw = os.environ.get("POSTS_WEIGHTS")
    if pw:
        w = [float(x) for x in pw.split(",")]
        n = random.choices(range(len(w)), weights=w)[0]
    else:
        n = random.randint(8, 10)
    gap = float(os.environ.get("MIN_GAP_H", "1.0")) * 3600
    lo = now.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    hi = now.replace(hour=23, minute=30, second=0, microsecond=0).timestamp()
    slots = []
    for _ in range(500):
        if len(slots) >= n: break
        t = random.uniform(max(lo, now.timestamp() - 60), hi)
        if all(abs(t - x) >= gap for x in slots): slots.append(t)
    return {"date": now.date().isoformat(), "slots": sorted(slots), "done": []}

def get_plan(now):
    try:
        plan = json.load(open(PLAN_FILE))
        if plan.get("date") == now.date().isoformat(): return plan
    except Exception:
        pass
    plan = make_plan(now)
    json.dump(plan, open(PLAN_FILE, "w"))
    log("plan", [datetime.datetime.fromtimestamp(t, ALMATY).strftime("%H:%M") for t in plan["slots"]] or "no posts today")
    return plan

def last_post_age():
    try:
        last = bot.g("me/threads", fields="timestamp", limit=1).get("data", [])
        ts = datetime.datetime.strptime(last[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    except Exception:
        return 1e9

log("started", ACCOUNT, "poll", POLL, "s")
while True:
    now = datetime.datetime.now(ALMATY)
    plan = get_plan(now)
    for t in plan["slots"]:
        if t <= now.timestamp() and t not in plan["done"]:
            plan["done"].append(t); json.dump(plan, open(PLAN_FILE, "w"))
            if now.timestamp() - t < 3600 and last_post_age() > 50 * 60:   # restart guard: no double / stale posts
                safe("post", bot.cmd_post, None, False)
            break
    if now.weekday() == 6 and now.hour == 11 and now.minute < 10 and once("weekly", now, 11):
        safe("refresh", bot.cmd_refresh)
        safe("learn", bot.cmd_learn)
    safe("reply", bot.cmd_reply, False)
    safe("followups", bot.cmd_followups)
    safe("outreach", bot.cmd_outreach)
    time.sleep(POLL)
