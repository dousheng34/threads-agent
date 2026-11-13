#!/usr/bin/env python3
"""Always-on runner for the Threads agent. No Gumloop needed.

- every 60s: look for new comments and answer them (Claude is called ONLY when there is a new comment)
- business account (studentswork.kz): exactly 5 posts a day = 3 trend posts + 1 carousel + 1 creative service post,
  random human-like times 09:30-23:30 Almaty, >=1.5h apart, each with one Threads topic tag
- personal account: 8-10 posts per day at random times (09:30-23:30 Almaty), at least 1h apart
- Sunday 11:00 Almaty: refresh the token + self-review (lessons)
- 30-day content plan (Claude) at start / when it runs out; every morning (07:00+) today's plan is refined
- every 3h: likes/replies/shares of own posts -> SQLite base on the volume (top posts = few-shot for new posts)
- business account: the daily carousel at a random time in 12-14 / 20-23 Almaty from the trend log (bot.cmd_carousel)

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
env_tok = os.environ.get("THREADS_TOKEN", "").strip()
mark_path = os.path.join(DATA, f"token_{ACCOUNT}.envmark")
mark = open(mark_path).read().strip() if os.path.exists(mark_path) else ""
if env_tok and (not os.path.exists(tok_path) or mark != env_tok[-24:]):
    # a new THREADS_TOKEN was set in Railway: it replaces the saved token
    open(tok_path, "w").write(env_tok); os.chmod(tok_path, 0o600)
    open(mark_path, "w").write(env_tok[-24:])
if not os.path.exists(tok_path):
    sys.exit("No token file and THREADS_TOKEN is empty")
for fn in (f"persona_{ACCOUNT}.md", f"style_{ACCOUNT}.md", f"business_{ACCOUNT}.md", f"vocab_{ACCOUNT}.md"):   # always take the latest persona/style from the repo
    src = os.path.join(HERE, fn)
    if os.path.exists(src):
        shutil.copy(src, os.path.join(DATA, fn))

sys.argv = [sys.argv[0]]  # bot.py reads argv at import time
import bot  # noqa: E402
import admin  # noqa: E402
admin.start()

ALMATY = datetime.timezone(datetime.timedelta(hours=5))
done = set()  # (kind, date, hour) already executed

import re as _re

def _mask(x):
    return _re.sub(r'access_token=[^&\s"]+', 'access_token=***', str(x))

def log(*a):
    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), *[_mask(x) for x in a], flush=True)

def safe(name, fn, *args, **kw):
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(*args, **kw)
        out = buf.getvalue().strip()
        if out and out != "[]":
            log(name, out[:1500])
    except Exception:
        tb = traceback.format_exc()[-800:]
        log(name, "ERROR", tb)
        try: bot.log_event("error", name, _mask(tb)[-500:])
        except Exception: pass

def once(kind, now, hour):
    key = (kind, now.date().isoformat(), hour)
    if key in done:
        return False
    done.add(key)
    if len(done) > 200:
        done.clear(); done.add(key)
    return True

import json, random, time, threading

_bg = {"t": None}

def background(name, fn, *args):
    """Long Claude planning runs in a thread so comment replies (2-5 min rule) are never delayed."""
    if _bg["t"] and _bg["t"].is_alive():
        return False
    def run():
        try:
            out = json.dumps(fn(*args), ensure_ascii=False)[:1500]
        except Exception:
            out = "ERROR " + traceback.format_exc()[-800:]
        print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), name, out, file=sys.__stdout__, flush=True)
    _bg["t"] = threading.Thread(target=run, daemon=True); _bg["t"].start()
    return True

PLAN_FILE = os.path.join(DATA, f"plan_{ACCOUNT}.json")

def make_plan(now):
    """Business account: exactly 5 posts a day (3 trend + 1 carousel + 1 service, bot.biz_day_plan).
    Personal account: irregular day, 8-10 posts at random times 09:30-23:30, at least 1h apart, none at night."""
    if bot.is_biz():
        return bot.biz_day_plan(now)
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
        if plan.get("date") == now.date().isoformat() and (plan.get("roles") or not bot.is_biz()): return plan   # old 8-10 plan: rebuild
    except Exception:
        pass
    plan = make_plan(now)
    json.dump(plan, open(PLAN_FILE, "w"))
    hm = lambda t: datetime.datetime.fromtimestamp(t, ALMATY).strftime("%H:%M")
    log("plan", [hm(t) + (" " + plan["roles"].get(str(t), "") if plan.get("roles") else "") for t in plan["slots"]] or "no posts today",
        ("carousel " + hm(plan["carousel"])) if plan.get("carousel") else "")
    return plan

def last_post_age():
    try:
        last = bot.g("me/threads", fields="timestamp", limit=1).get("data", [])
        ts = datetime.datetime.strptime(last[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    except Exception:
        return 1e9

def side_loop():
    """v3: token upkeep, hot-lead checks, knowledge seed, 3 daily study hours. Own thread: replies are never delayed."""
    time.sleep(20)
    while True:
        try:
            for line in bot.side_tick() or []:   # no redirect_stdout here: it is process-wide and the main loop uses it
                print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "side", _mask(line)[:1500], file=sys.__stdout__, flush=True)
        except Exception:
            print("side ERROR", _mask(traceback.format_exc()[-600:]), file=sys.__stdout__, flush=True)
        time.sleep(60)

threading.Thread(target=side_loop, daemon=True).start()

_car = {"t": None}

def carousel_tick(now):
    """Business account: 1 designed carousel a day (12-14 or 20-23 Almaty, part of the 5-post day). Own thread: Claude + render + Threads processing take minutes."""
    if (_car["t"] and _car["t"].is_alive()) or not bot.carousel_due(now):
        return
    def run():
        try:
            out = bot.cmd_carousel()
        except Exception:
            out = "ERROR " + traceback.format_exc()[-800:]
            try: bot.log_event("error", "carousel", _mask(out)[-500:])
            except Exception: pass
        print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "carousel", _mask(out)[:600], file=sys.__stdout__, flush=True)
    _car["t"] = threading.Thread(target=run, daemon=True); _car["t"].start()
REPLAN_FLAG = os.path.join(DATA, f"replan_{ACCOUNT}.flag")

log("started", ACCOUNT, "poll", POLL, "s")
last_stats = 0
planned_check = ""
while True:
    now = datetime.datetime.now(ALMATY)
    plan = get_plan(now)
    if bot.is_biz():
        day = now.date().isoformat()
        cp = bot.load_cplan()
        month_ok = (cp.get("days") or [{}])[-1].get("date", "") >= (now.date() + datetime.timedelta(days=3)).isoformat()
        if os.path.exists(REPLAN_FLAG):                       # admin: "Қайта жоспарлау"
            if background("monthplan(replan)", bot.cmd_monthplan, True):
                try: os.remove(REPLAN_FLAG)
                except OSError: pass
                log("replan requested from admin")
        elif not month_ok and planned_check != day + "m":
            if background("monthplan", bot.cmd_monthplan):
                planned_check = day + "m"
        elif now.hour >= 7 and (cp.get("today") or {}).get("date") != day and planned_check != day + "t":
            if background("today", bot.cmd_today, max(len(plan["slots"]), 6)):
                planned_check = day + "t"
    try:
        carousel_tick(now)
    except Exception:
        log("carousel_tick ERROR", traceback.format_exc()[-400:])
    if time.time() - last_stats > 3 * 3600:
        last_stats = time.time()
        safe("stats", bot.cmd_stats)
    for t in plan["slots"]:
        if t <= now.timestamp() and t not in plan["done"]:
            plan["done"].append(t); json.dump(plan, open(PLAN_FILE, "w"))
            if now.timestamp() - t < 3600 and last_post_age() > 50 * 60:   # restart guard: no double / stale posts
                safe("post", bot.cmd_post, None, False, (plan.get("roles") or {}).get(str(t)))
            break
    if now.weekday() == 6 and now.hour == 11 and now.minute < 10 and once("weekly", now, 11):
        safe("refresh", bot.cmd_refresh)
        safe("learn", bot.cmd_learn)
    safe("reply", bot.cmd_reply, False)
    safe("followups", bot.cmd_followups)
    safe("outreach", bot.cmd_outreach)
    time.sleep(POLL)
