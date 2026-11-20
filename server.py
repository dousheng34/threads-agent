#!/usr/bin/env python3
"""Always-on multi-account runner & supervisor for threads-agent.

Supervisor mode (default `python server.py`):
  - Starts shared admin UI & image server on port 8080 once.
  - Reads THREADS_ACCOUNTS (comma-separated) or falls back to [THREADS_ACCOUNT].
  - Spawns one isolated worker subprocess (`python server.py --worker --account <acct>`) per configured account
    that has a token in env or on DATA_DIR, while waiting gracefully for accounts whose token is not set yet.

Worker mode (`python server.py --worker --account <acct>`):
  - Every 60s: look for new comments and answer them (Claude is called ONLY when there is a new comment).
  - Business account: 5 posts/day (3 trend + 1 carousel + 1 service), random human times 09:30-23:30 Almaty, >=1.5h apart.
  - Personal account: 8-10 posts/day 09:30-23:30 Almaty, >=1h apart.
  - Sunday 11:00 Almaty: refresh token + self-review (lessons).
  - 30-day content plan + morning daily refine; 3-hourly own-post stats; background market study & niche outreach.
"""
import contextlib
import datetime
import io
import json
import os
import random
import re as _re
import shutil
import subprocess
import sys
import threading
import time
import traceback

import accounts

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DATA_DIR", "/data")
POLL = int(os.environ.get("POLL_SECONDS", "60"))
ALMATY = datetime.timezone(datetime.timedelta(hours=5))
os.makedirs(DATA, exist_ok=True)
os.environ["DATA_DIR"] = DATA


def _mask(x):
    return _re.sub(r'access_token=[^&\s"]+', "access_token=***", str(x))


def _parse_boot_post(spec: str, acct: str) -> tuple[str, str]:
    """Parse BOOT_POST_NOW='<tag>:<acct1>=<role1>,<acct2>=<role2>' (or '<tag>:<role>' / '<tag>') -> (tag, role)."""
    raw = str(spec or "").strip()
    if not raw or raw.lower() in ("0", "false", "off", "none"):
        return "", ""
    if ":" not in raw:
        return raw, "photo"
    tag, rest = raw.split(":", 1)
    tag, rest = tag.strip(), rest.strip()
    if not tag:
        return "", ""
    if "=" not in rest:
        return tag, (rest or "photo")
    mapping = {}
    for item in rest.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            mapping[k.strip().lstrip("@")] = v.strip()
    role = mapping.get(str(acct or "").strip().lstrip("@"), "")
    return (tag, role) if role else ("", "")


def log(*a):
    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), *[_mask(x) for x in a], flush=True)


def sync_account_files(acct: str) -> str:
    """Sync env token (if set) and latest repo .md files for `acct` into DATA. Returns token path or '' if missing."""
    tok_path = os.path.join(DATA, f"token_{acct}.txt")
    env_tok = accounts.resolve_env_token(acct)
    mark_path = os.path.join(DATA, f"token_{acct}.envmark")
    mark = open(mark_path).read().strip() if os.path.exists(mark_path) else ""
    if env_tok and (not os.path.exists(tok_path) or mark != env_tok[-24:]):
        open(tok_path, "w").write(env_tok)
        os.chmod(tok_path, 0o600)
        open(mark_path, "w").write(env_tok[-24:])
    for fn in (f"persona_{acct}.md", f"style_{acct}.md", f"business_{acct}.md", f"vocab_{acct}.md"):
        src = os.path.join(HERE, fn)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(DATA, fn))
    return tok_path if os.path.exists(tok_path) else ""


def run_worker(acct: str):
    os.environ["THREADS_ACCOUNT"] = acct
    if not sync_account_files(acct):
        sys.exit(f"No token file and no env token for {acct}")

    sys.argv = [sys.argv[0]]  # bot.py reads argv at import time; THREADS_ACCOUNT is set above
    import bot  # noqa: E402
    import editorial_schedule as es  # noqa: E402
    try:
        import auto_meme  # noqa: E402  owner rule: the agent itself posts a client-bringing meme every day
        auto_meme.install_bot(bot)
    except Exception:
        log("auto_meme ERROR", traceback.format_exc()[-400:])

    done = set()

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
            try:
                bot.log_event("error", name, _mask(tb)[-500:])
            except Exception:
                pass

    def once(kind, now, hour):
        key = (kind, now.date().isoformat(), hour)
        if key in done:
            return False
        done.add(key)
        if len(done) > 200:
            done.clear()
            done.add(key)
        return True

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
            print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), name, _mask(out), file=sys.__stdout__, flush=True)

        _bg["t"] = threading.Thread(target=run, daemon=True)
        _bg["t"].start()
        return True

    PLAN_FILE = os.path.join(DATA, f"plan_{acct}.json")

    def make_plan(now):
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
            if len(slots) >= n:
                break
            t = random.uniform(max(lo, now.timestamp() - 60), hi)
            if all(abs(t - x) >= gap for x in slots):
                slots.append(t)
        return {"date": now.date().isoformat(), "slots": sorted(slots), "done": []}

    def get_plan(now):
        try:
            plan = json.load(open(PLAN_FILE))
            if plan.get("date") == now.date().isoformat() and plan.get("ver") == es.VERSION and (plan.get("roles") or not bot.is_biz()):
                return plan
        except Exception:
            pass
        plan = make_plan(now)
        plan["ver"] = es.VERSION
        json.dump(plan, open(PLAN_FILE, "w"))
        hm = lambda t: datetime.datetime.fromtimestamp(t, ALMATY).strftime("%H:%M")
        log(
            "plan",
            [hm(t) + (" " + plan["roles"].get(str(t), "") if plan.get("roles") else "") for t in plan["slots"]] or "no posts today",
            ("carousel " + hm(plan["carousel"])) if plan.get("carousel") else "",
        )
        return plan

    def last_post_age():
        try:
            last = bot.g("me/threads", fields="timestamp", limit=1).get("data", [])
            ts = datetime.datetime.strptime(last[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
        except Exception:
            return 1e9

    def side_loop():
        time.sleep(20)
        while True:
            try:
                for line in bot.side_tick() or []:
                    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "side", _mask(line)[:1500], file=sys.__stdout__, flush=True)
            except Exception:
                print("side ERROR", _mask(traceback.format_exc()[-600:]), file=sys.__stdout__, flush=True)
            time.sleep(60)

    threading.Thread(target=side_loop, daemon=True).start()

    _car = {"t": None}

    def carousel_tick(now):
        if (_car["t"] and _car["t"].is_alive()) or not bot.carousel_due(now):
            return

        def run():
            try:
                out = bot.cmd_carousel()
            except Exception:
                out = "ERROR " + traceback.format_exc()[-800:]
                try:
                    bot.log_event("error", "carousel", _mask(out)[-500:])
                except Exception:
                    pass
            print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "carousel", _mask(out)[:600], file=sys.__stdout__, flush=True)

        _car["t"] = threading.Thread(target=run, daemon=True)
        _car["t"].start()

    REPLAN_FLAG = os.path.join(DATA, f"replan_{acct}.flag")
    log("started", acct, "poll", POLL, "s")
    time.sleep(5)  # ensure supervisor HTTP /img server is ready before any immediate media fetch
    safe("launch_carousel", bot.cmd_launch_carousel)
    boot_tag, boot_role = _parse_boot_post(os.environ.get("BOOT_POST_NOW", ""), acct)
    if boot_tag and boot_role and bot.is_biz() and not bot.kv_get("boot_post_done_" + boot_tag):
        stagger = {"studentswork.kz": 0, "pedagog_mektebi": 12, "esse.slaid.kz": 24}.get(acct, 8)
        if stagger:
            time.sleep(stagger)
        if not bot.kv_get("boot_post_done_" + boot_tag):
            bot.kv_set("boot_post_done_" + boot_tag, "running")
            log("boot_post", f"tag={boot_tag} role={boot_role}")
            safe("boot_post", bot.cmd_post, None, False, boot_role)
            bot.kv_set("boot_post_done_" + boot_tag, "done")
            try:
                now_b = datetime.datetime.now(ALMATY)
                plan_b = get_plan(now_b)
                roles_b = plan_b.get("roles") or {}
                done_b = plan_b.setdefault("done", [])
                match_t = next((t for t in plan_b.get("slots", []) if t not in done_b and roles_b.get(str(t)) == boot_role), None)
                if match_t is not None:
                    done_b.append(match_t)
                    json.dump(plan_b, open(PLAN_FILE, "w"))
            except Exception:
                pass
    last_stats = 0
    planned_check = ""
    while True:
        now = datetime.datetime.now(ALMATY)
        plan = get_plan(now)
        if bot.is_biz():
            day = now.date().isoformat()
            cp = bot.load_cplan()
            month_ok = (cp.get("days") or [{}])[-1].get("date", "") >= (now.date() + datetime.timedelta(days=3)).isoformat()
            if os.path.exists(REPLAN_FLAG):
                if background("monthplan(replan)", bot.cmd_monthplan, True):
                    try:
                        os.remove(REPLAN_FLAG)
                    except OSError:
                        pass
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
        has_due = any(t <= now.timestamp() and t not in (plan.get("done") or []) for t in (plan.get("slots") or []))
        last_post_ts = None
        if has_due:
            age = last_post_age()
            if age < 1e8:
                last_post_ts = now.timestamp() - age
        due_t = es.due_slot(plan, now.timestamp(), last_post_ts=last_post_ts)
        if due_t is not None or plan.get("skipped"):
            json.dump(plan, open(PLAN_FILE, "w"))
        if due_t is not None:
            safe("post", bot.cmd_post, None, False, (plan.get("roles") or {}).get(str(due_t)))
        if now.weekday() == 6 and now.hour == 11 and now.minute < 10 and once("weekly", now, 11):
            safe("refresh", bot.cmd_refresh)
            safe("learn", bot.cmd_learn)
        safe("reply", bot.cmd_reply, False)
        safe("followups", bot.cmd_followups)
        safe("outreach", bot.cmd_outreach)
        time.sleep(POLL)


def _pipe_output(acct: str, proc: subprocess.Popen):
    assert proc.stdout is not None
    for raw in proc.stdout:
        print(f"[{acct}] {_mask(raw.rstrip())}", flush=True)


def run_supervisor():
    import admin  # noqa: E402
    import backup  # noqa: E402

    try:
        import auto_meme  # noqa: E402  owner rule: Telegram /post publishes right away, no confirm button
        auto_meme.install_admin(admin)
    except Exception as e:
        log("supervisor", "auto_meme skipped:", type(e).__name__)
    try:
        backup.restore_if_needed()
    except Exception as e:
        log("supervisor", "memory restore skipped:", type(e).__name__)
    admin.start()
    backup.start_loop()
    accts = accounts.configured_accounts()
    log("supervisor", "accounts:", ", ".join(accts))

    procs: dict[str, subprocess.Popen] = {}
    waiting_logged: set[str] = set()
    next_retry: dict[str, float] = {}

    while True:
        now = time.time()
        for idx, acct in enumerate(accts):
            p = procs.get(acct)
            if p is not None and p.poll() is None:
                continue
            if p is not None:
                code = p.returncode
                log("supervisor", f"worker {acct} exited ({code}), restarting in 15s")
                procs.pop(acct, None)
                next_retry[acct] = now + 15
                continue
            if now < next_retry.get(acct, 0):
                continue
            if not sync_account_files(acct):
                if acct not in waiting_logged:
                    suf = accounts.safe_env_suffix(acct)
                    log("supervisor", f"waiting for token for @{acct} (set THREADS_TOKEN_{suf} in Railway Variables)")
                    waiting_logged.add(acct)
                next_retry[acct] = now + 30
                continue
            waiting_logged.discard(acct)
            if procs:
                time.sleep(4)
            env = dict(os.environ, THREADS_ACCOUNT=acct, PYTHONUNBUFFERED="1")
            child = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--worker", "--account", acct],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            procs[acct] = child
            threading.Thread(target=_pipe_output, args=(acct, child), daemon=True).start()
            log("supervisor", f"launched worker for @{acct} (pid {child.pid})")
        time.sleep(5)


if __name__ == "__main__":
    if "--worker" in sys.argv:
        if "--account" not in sys.argv:
            sys.exit("--worker requires --account <username>")
        run_worker(sys.argv[sys.argv.index("--account") + 1].strip().lstrip("@"))
    else:
        run_supervisor()
