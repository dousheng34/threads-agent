#!/usr/bin/env python3
"""Always-on runner for the Threads agent. No Gumloop needed.

- every 60s: look for new comments and answer them (Claude is called ONLY when there is a new comment)
- 13:00 and 21:00 Almaty time: publish a post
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
for fn in (f"persona_{ACCOUNT}.md", f"style_{ACCOUNT}.md"):   # always take the latest persona/style from the repo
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

log("started", ACCOUNT, "poll", POLL, "s")
while True:
    now = datetime.datetime.now(ALMATY)
    if now.minute < 10 and now.hour in (13, 21) and once("post", now, now.hour):
        safe("post", bot.cmd_post, None, True)   # keeps the 3h guard and random 0-10 min delay
    if now.weekday() == 6 and now.hour == 11 and now.minute < 10 and once("weekly", now, 11):
        safe("refresh", bot.cmd_refresh)
        safe("learn", bot.cmd_learn)
    safe("reply", bot.cmd_reply, False)
    time.sleep(POLL)
