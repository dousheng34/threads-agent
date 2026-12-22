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
import sqlite3
import subprocess
import sys
import threading
import time
import traceback

import accounts
import ops_api
import requests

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
    line = " ".join([datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S")] + [str(_mask(x)) for x in a])
    print(line, flush=True)
    ops_api.remember_line(line)   # tail for GET /api/logs (supervisor process)


def _atomic_json_dump(path, obj):
    """Write JSON atomically (tmp file + rename) so a crash mid-write never
    leaves a torn file: a torn plan file would be regenerated with done=[]
    and already-published slots would fire again (duplicate posts)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def _post_window_ok(now, biz=True):
    """Business posts never go out 23:00-06:00 Almaty (editorial guard).
    Personal accounts keep their own hours."""
    return (not biz) or (6 <= now.hour < 23)


def _posts_since(bot_mod, ts):
    """Text posts recorded in the DB with ts >= `ts` (carousel posts excluded:
    a concurrent carousel must not look like 'our' post); None when the DB
    cannot be read (the caller must NOT assume 'no post was published')."""
    try:
        rows = bot_mod.db_rows(
            "SELECT COUNT(*) FROM posts WHERE ts>=? AND COALESCE(kind,'') NOT LIKE 'карусель%'", (int(ts),))
        return (rows or [(0,)])[0][0]
    except Exception:
        return None


_RETRYABLE_HTTP = (429, 500, 502, 503, 504)


def _is_retryable_post_error(e):
    """Transient upstream failure (rate limit / 5xx / network) — worth retrying
    the slot. 4xx (incl. 403 permission), PublishBlocked and anything else:
    retrying the same slot cannot help."""
    if e is None:
        return False
    if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
        return True
    resp = getattr(e, "response", None)
    return getattr(resp, "status_code", None) in _RETRYABLE_HTTP


BOOT_CLAIM_TTL_S = 30 * 60
BOOT_STALE_S = 1800       # a 'running' boot flag older than this means the worker died mid-post
BOOT_GAP_S = 12           # minimum seconds between boot-post publishes across accounts
BOOT_RECENT_POST_S = 600  # a post this fresh means a crashed boot attempt did publish


def _safe_call(name, fn, *args, on_error=None, **kw):
    """Run fn with stdout captured. Returns the captured output, or None if fn raised.

    Separate from run_worker.safe() (which returns the exception, so the
    scheduler can re-queue a slot): the boot-post success check needs the
    output text itself ('"published"' in out)."""
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(*args, **kw)
        out = buf.getvalue().strip()
        if out and out != "[]":
            log(name, out[:1500])
        return out
    except Exception:
        tb = traceback.format_exc()[-800:]
        log(name, "ERROR", tb)
        if on_error is not None:
            try:
                on_error(_mask(tb)[-500:])
            except Exception:
                pass
        return None


def _boot_flag_state(flag, now=None, stale_s=BOOT_STALE_S):
    """Boot-post kv flag -> 'unset' | 'done' | 'running' | 'stale'.

    'running' without a timestamp is the pre-fix value: its age is unknown,
    so it must not block the tag forever. Dict form {"state": "running",
    "ts": ...} (written by an earlier boot-audit build) is understood too,
    as is the 'running:<ts>' string form used by boot_post_once."""
    if not flag:
        return "unset"
    if flag == "done" or (isinstance(flag, dict) and flag.get("state") == "done"):
        return "done"
    ts = None
    if isinstance(flag, dict) and flag.get("state") == "running":
        try:
            ts = float(flag.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
    elif isinstance(flag, str) and flag.startswith("running"):
        parts = flag.split(":", 1)
        if len(parts) == 2 and parts[1].isdigit():
            ts = float(parts[1])
        else:
            return "stale"
    else:
        return "unset"
    now_t = now if now is not None else time.time()
    return "running" if now_t - ts < stale_s else "stale"


_BOOT_LOCKS: dict[str, threading.RLock] = {}
_BOOT_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def _boot_lock(data_dir):
    """Exclusive cross-worker lock for the whole boot post.

    flock is released automatically if the holder process dies, so a crash
    can never deadlock the next redeploy. When fcntl is unavailable (e.g.
    Windows), falls back to an in-process RLock per data_dir."""
    key = os.path.abspath(str(data_dir or ""))
    with _BOOT_LOCKS_GUARD:
        tlock = _BOOT_LOCKS.setdefault(key, threading.RLock())
    f = None
    try:
        import fcntl
        f = open(os.path.join(data_dir, "boot_post.lock"), "w")
        fcntl.flock(f, fcntl.LOCK_EX)
    except Exception:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
            f = None
    tlock.acquire()
    try:
        yield
    finally:
        tlock.release()
        if f is not None:
            try:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                f.close()
            except Exception:
                pass


def _boot_gap_wait(data_dir, min_gap_s=BOOT_GAP_S):
    """Wait until at least min_gap_s passed since the last boot-post publish
    (or the last boot post that claimed a slot), then claim this slot.

    Call while holding _boot_lock. Best-effort: any error skips the wait."""
    try:
        path = os.path.join(data_dir, "boot_last_publish.txt")
        last = 0.0
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    last = float(f.read().strip() or 0)
            except ValueError:
                last = 0.0
        wait = last + min_gap_s - time.time()
        if wait > 0:
            time.sleep(wait)
        with open(path, "w") as f:
            f.write(repr(time.time()))
    except Exception:
        pass


def _boot_note_publish(data_dir):
    """Record a boot-post publish time (for _boot_gap_wait). Best-effort."""
    try:
        with open(os.path.join(data_dir, "boot_last_publish.txt"), "w") as f:
            f.write(repr(time.time()))
    except Exception:
        pass


def _boot_post_state(value, now_ts):
    """Claim state for a BOOT_POST_NOW tag: 'done' | 'running' | 'stale' | 'new'.
    'running:<ts>' is fresh for BOOT_CLAIM_TTL_S; a bare legacy 'running'
    (no ts) is stale — the old code left it behind forever after a crash.
    Any other truthy value is treated as 'done' (never re-post)."""
    if not value:
        return "new"
    if value == "done":
        return "done"
    if isinstance(value, str) and value.startswith("running"):
        parts = value.split(":", 1)
        if len(parts) == 2 and parts[1].isdigit():
            return "running" if now_ts - int(parts[1]) < BOOT_CLAIM_TTL_S else "stale"
        return "stale"
    return "done"


def _consume_plan_slot(plan, role, now_ts=None):
    """Mark one not-yet-posted slot as done and return its ts, else None.

    Two forms (merged from the two audits — do not collapse them):
    * now_ts given (production, boot_post_once): prefer a future slot with
      `role`, else the nearest future slot of ANY role. The fallback matters
      on rubric days (Mon/Wed/Fri), when the plan has no 'trend' slot at
      all — without it the boot post becomes a 6th post.
    * now_ts omitted (legacy 2-arg form): first not-done slot with `role`,
      no time filter and NO fallback — None when no slot of that role is
      left (the boot post is then logged as an extra post)."""
    slots = plan.get("slots", []) or []
    done = plan.setdefault("done", [])
    roles = plan.get("roles") or {}
    if now_ts is None:
        match = next((t for t in slots if t not in done and roles.get(str(t)) == role), None)
        if match is None:
            return None
        done.append(match)
        return match
    future = [t for t in slots if t not in done and t >= now_ts]
    if not future:
        return None
    match = next((t for t in future if roles.get(str(t)) == role), None)
    chosen = match if match is not None else future[0]
    done.append(chosen)
    return chosen


def _record_failed_slot(plan, slot_ts, role, err=None, reason=None, kind=None):
    """Append a failed-slot record to the day plan (visible via /api/data
    and healthcheck) — the slot stays consumed (due_slot() marked it done
    before the attempt), but its loss is no longer silent: role, kind and
    the generation-failure reason are kept with the slot timestamp.

    reason/kind may be passed directly (e.g. "late"/"slot_skip" for a
    skipped slot) or derived from an exception object (EmptyPostError
    carries .reason/.kind); an explicit reason/kind wins over the error."""
    failed = plan.setdefault("failed", [])
    if reason is None:
        reason = (getattr(err, "reason", "") or str(err)[:300]) if err is not None else ""
    if kind is None:
        kind = getattr(err, "kind", "") or "" if err is not None else ""
    failed.append({"slot": slot_ts, "role": role or "", "kind": kind or "",
                   "reason": reason or "", "ts": int(time.time())})
    plan["failed"] = failed[-20:]


def check_carousel_missed(bot_mod, plan, now=None, dump_plan=None):
    """Record a silently missed carousel window as a failed slot (once/day).

    The carousel runs on its own clock (bot.carousel_due); if the worker
    was down for the whole 2h window, nothing ever attempted it and no
    error was logged anywhere — the slot vanished silently (21.11: the
    plan's evening carousel times 19:55/20:17 were never even attempted).
    Returns True when a miss was recorded. `dump_plan` persists the plan
    (production passes the PLAN_FILE writer; tests pass a recorder).
    Never raises.
    """
    try:
        car_t = (plan or {}).get("carousel")
        if not car_t:
            return False
        missed = bot_mod.carousel_missed(now, slot_ts=car_t)
        if not missed:
            return False
        day = datetime.datetime.fromtimestamp(missed, ALMATY).date().isoformat()
        flag = f"car_missed_{day}"
        if bot_mod.kv_get(flag):
            return False
        bot_mod.kv_set(flag, int(time.time()))
        bot_mod.log_event("error", "carousel",
                          f"карусель терезесі өтіп кетті, әрекет болмады "
                          f"({datetime.datetime.fromtimestamp(missed, ALMATY).strftime('%H:%M')} жоспарланған)")
        _record_failed_slot(plan, missed, "carousel",
                            reason="carousel_missed", kind="carousel_missed")
        if dump_plan is not None:
            dump_plan(plan)
        return True
    except Exception:
        return False


def boot_post_once(bot_mod, get_plan, plan_path, tag, role, stagger_s=0, now=None,
                   data_dir=None, last_post_age_fn=None):
    """One BOOT_POST_NOW post for this account. Returns a status string:
    'done' (already posted), 'running' (another worker is posting it),
    'night' (outside 06:00-23:00, nothing claimed, a later daytime restart retries),
    'stale' (a stale claim whose last-post check failed — flag left untouched,
    use a new tag or check the API), 'posted' (published; one plan slot
    consumed), 'failed' (claim cleared, nothing consumed — a later restart
    retries). Never raises.

    Success is the DB post count rising; cmd_post's stdout containing
    '"published"' counts too (boot audit F2) — it covers the case where the
    DB read fails but the publish clearly went out. When data_dir is given
    (production), the post runs under the cross-worker _boot_lock with a
    >=12s gap to the previous boot publish (boot audit F5); tests pass
    data_dir=None and skip the lock/gap."""
    now = now or datetime.datetime.now(ALMATY)
    now_ts = int(now.timestamp())
    today = now.date().isoformat()
    key = "boot_post_done_" + tag
    state = _boot_post_state(bot_mod.kv_get(key), now_ts)
    if state == "done":
        return "done"
    if state == "running":
        return "running"
    if not _post_window_ok(now, True):
        return "night"
    if role == "carousel" and bot_mod.kv_get("car_done_" + today):
        bot_mod.kv_set(key, "done")
        return "done"
    if state == "stale" and last_post_age_fn is not None:
        # A previous worker died mid-post: if a post went out recently it
        # did publish — mark done instead of posting twice. If the last-post
        # check itself failed (API down), do not guess: leave the flag.
        try:
            age = last_post_age_fn()
        except Exception:
            age = None
        if age is not None and age < BOOT_RECENT_POST_S:
            bot_mod.kv_set(key, "done")
            log("boot_post", f"tag={tag} stale 'running' but a post went out <10m ago, marking done")
            return "done"
        if age is None or age >= 1e8:
            log("boot_post", f"tag={tag} stale 'running' but last-post check failed, leaving flag (use a new tag to retry)")
            return "stale"
        bot_mod.kv_release(key)
    elif state == "stale":
        bot_mod.kv_release(key)
    if not bot_mod.kv_claim_once(key, f"running:{now_ts}"):
        # Lost the race to a concurrent worker; report what it recorded.
        return _boot_post_state(bot_mod.kv_get(key), now_ts)
    if stagger_s:
        time.sleep(stagger_s)

    def _do_post():
        ctx = getattr(bot_mod, "publish_context", None)
        with (ctx(slot="boot", role=role) if ctx else contextlib.nullcontext()):
            return _do_post_inner()

    def _do_post_inner():
        log("boot_post", f"tag={tag} role={role}")
        if role == "carousel":
            bot_mod.kv_set("car_try_" + today, "0")
            try:
                bot_mod.cmd_carousel(dry=False)
            except Exception:
                log("boot_post", "ERROR", traceback.format_exc()[-400:])
            return bool(bot_mod.kv_get("car_done_" + today))
        mark = int(time.time())
        before = _posts_since(bot_mod, mark)
        out = ""
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                bot_mod.cmd_post(None, False, role)
            out = buf.getvalue()
            err = None
        except Exception as e:
            err = e
            log("boot_post", "ERROR", traceback.format_exc()[-400:])
        after = _posts_since(bot_mod, mark)
        if before is not None and after is not None:
            published = after > before
        else:
            published = err is None  # DB unreadable: a clean cmd_post return means it published
        if not published and out and '"published"' in out:
            published = True  # DB count missed it, but cmd_post reported a publish
        return published

    if data_dir:
        with _boot_lock(data_dir):
            if bot_mod.kv_get(key) not in (None, "", f"running:{now_ts}"):
                log("boot_post", f"tag={tag} set while waiting for lock, skipping")
                return _boot_post_state(bot_mod.kv_get(key), now_ts)
            _boot_gap_wait(data_dir)
            published = _do_post()
    else:
        published = _do_post()
    if published:
        bot_mod.kv_set(key, "done")
        if data_dir:
            _boot_note_publish(data_dir)
        if role != "carousel":
            try:
                plan = get_plan(now)
                used = _consume_plan_slot(plan, role, now_ts)
                if used is not None:
                    _atomic_json_dump(plan_path, plan)
                    hm = datetime.datetime.fromtimestamp(used, ALMATY).strftime("%H:%M")
                    log("boot_post", f"tag={tag} consumed planned '{role}' slot {hm}")
                else:
                    log("boot_post", f"tag={tag} no planned '{role}' slot left today, posted as extra")
            except Exception:
                log("boot_post", "slot-consume ERROR", traceback.format_exc()[-400:])
        return "posted"
    bot_mod.kv_release(key)
    return "failed"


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
    try:
        import comment_manager as cm  # team role (scout/TEAM.md): replies, follow-ups, outreach, scout drafts
    except Exception:
        cm = None
        log("comment_manager unavailable, using bot.cmd_* directly")

    done = set()

    def safe(name, fn, *args, **kw):
        """Run fn, log its output; return the exception it raised, or None.
        Callers that need to know whether a post actually went out use the
        return value (a swallowed exception used to look like success)."""
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                fn(*args, **kw)
            out = buf.getvalue().strip()
            if out and out != "[]":
                log(name, out[:1500])
            return None
        except Exception as e:
            tb = traceback.format_exc()[-800:]
            # DRY_RUN skip / hard-limit block is expected, not a crash: one
            # short line + a warn event (publish() already logged the reason).
            quiet = isinstance(e, (getattr(bot, "PublishSkipped", ()), getattr(bot, "PublishLimited", ())))
            log(name, "SKIPPED" if quiet else "ERROR", f"{type(e).__name__}: {str(e)[:300]}" if quiet else tb)
            try:
                if quiet:
                    bot.log_event("warn", name, f"{type(e).__name__}: {str(e)[:300]}")
                else:
                    bot.log_event("error", name, _mask(tb)[-500:])
            except Exception:
                pass
            return e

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
        _atomic_json_dump(PLAN_FILE, plan)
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
        from agents import admin_gatekeeper, competitor_analyst, trend_scout, lead_manager
        time.sleep(20)
        last_intel_sync = 0
        while True:
            try:
                for line in bot.side_tick() or []:
                    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "side", _mask(line)[:1500], file=sys.__stdout__, flush=True)
                now_ts = int(time.time())
                if now_ts - last_intel_sync >= 1200:
                    last_intel_sync = now_ts
                    if bot.is_biz():
                        sync_rep = competitor_analyst.sync_competitors_live(
                            bot.db_rows, bot.db_exec, bot.kv_get, bot.kv_set, min_interval_s=1800, max_per_tick=2, account=acct
                        )
                        scraped_u = ", ".join("@" + u for u in (sync_rep.get("scraped_users") or []))
                        admin_gatekeeper.record_live_activity(
                            bot.kv_set, "analyst", acct,
                            f"Бәсекелестер талданды ({scraped_u or 'база'}) · {sync_rep.get('posts_analyzed', 0)} пост",
                            "copy",
                        )
                        tr_rep = trend_scout.sync_live_kz_trends(
                            bot.db_rows, bot.db_exec, bot.kv_get, bot.kv_set, account=acct, min_interval_s=3600
                        )
                        admin_gatekeeper.record_live_activity(
                            bot.kv_set, "scout", acct,
                            f"Тренд радары: {tr_rep.get('unused_trends', 0)} идея ({str(tr_rep.get('top_angle') or '')[:36]})",
                            "whiteboard",
                        )
                    lm_rep = lead_manager.scan_hot_leads(
                        acct, bot.db_rows, kv_get_fn=bot.kv_get, kv_set_fn=bot.kv_set,
                        notify_fn=lambda key, text: bot.tg_alert(key, text, wait=True),
                    )
                    admin_gatekeeper.record_live_activity(
                        bot.kv_set, "leads", acct,
                        f"CRM: {lm_rep.get('hot_24h', 0)} ыстық · {lm_rep.get('warm_24h', 0)} жылы лид",
                        "desk",
                    )
                admin_gatekeeper.record_live_activity(
                    bot.kv_set, "comment", acct,
                    f"60с коммент & жауап бақылауы (@{acct})",
                    "desk",
                )
            except Exception:
                print("side ERROR", _mask(traceback.format_exc()[-600:]), file=sys.__stdout__, flush=True)
            time.sleep(60)

    threading.Thread(target=side_loop, daemon=True).start()

    _car = {"t": None}

    def carousel_tick(now, plan=None):
        # The plan's carousel time is the single source of truth (see
        # bot.carousel_slot): without it the execution clock (kv random
        # slot) and the plan display disagree.
        if (_car["t"] and _car["t"].is_alive()) or not bot.carousel_due(
                now, slot_ts=(plan or {}).get("carousel")):
            return

        def run():
            try:
                with bot.publish_context(slot=(plan or {}).get("carousel"), role="carousel"):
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
    # Retired November campaigns must not publish or delete posts at restart.
    from agents import content_editor
    legacy_launch = acct not in content_editor.VOICES
    if legacy_launch:
        safe("launch_carousel", bot.cmd_launch_carousel)
    _boost_map = {
        "esse.slaid.kz": ('📌 Курстық, эссе не слайд қорғауға 3 күн қалса, комиссия мына 5 жерден ұстайды:\n\n1) Gamma/GPT шаблоны — бірдей қаріп пен кіріспені 5 секундта таниды\n2) Түпнұсқалық 80% болса да, ЖИ үлесі жоғары шықса қайтарады\n3) Слайдтағы ұзақ абзац — экранда тек тезис пен сан тұруы керек\n4) Ескі әдебиет — кемі жартысы соңғы 5 жылдық дереккөз болсын\n5) Мақсат пен қорытындының сәйкес келмеуі\n\nGPT/Gamma-сыз қолмен таза жинату үшін жаңа сайтта өтінім қалдыр 👇\nhttps://esseslaid.kz/order', "презентация"),
        "pedagog_mektebi": ('📌 Аттестация мен ашық сабақта комиссия папканы ашқан бойда мына 5 жерге қарайды:\n\n1) ҚМЖ оқу мақсатының коды бағдарламамен сөзбе-сөз сәйкес пе\n2) 3 деңгейлі сараланған тапсырма мен нақты дескриптор бар ма\n3) Авторлық бағдарлама мен мақала көшірме емес, өзіндік жұмыс па\n4) Ғылыми жобада нақты тәжірибе мен салыстырмалы кесте бар ма\n5) Слайд пен таратпа материал бір стильде жинақы ма\n\nДемалысыңызды қағазға жібермей, 100% авторлық дайындату үшін профильдегі WhatsApp-қа жазыңыз', "ашық сабақ"),
    }
    if legacy_launch and acct in _boost_map and not bot.kv_get("boost_20261124_v1"):
        _btxt, _btag = _boost_map[acct]
        def _run_boost():
            _prev_ir = os.environ.get("IMG_RATIO")
            os.environ["IMG_RATIO"] = "0"
            try:
                bot.cmd_post(_btxt + "\nTAG: " + _btag, delay=False, role="owner", kind_hint="пайдалы тізім")
                bot.kv_set("boost_20261124_v1", str(int(time.time())))
            finally:
                if _prev_ir is None:
                    os.environ.pop("IMG_RATIO", None)
                else:
                    os.environ["IMG_RATIO"] = _prev_ir
        safe("boost_20261124", _run_boost)
    _viral_car_map = {
        "pedagog_mektebi": {
            "handle": "@pedagog_mektebi",
            "theme": "pedagog",
            "format": "C",
            "tag": "ашық сабақ",
            "topic": "ашық сабақ · 4 әдіс",
            "post_text": (
                "Ашық сабақ десе, түнге дейін ҚМЖ мен таратпа жинап отыратын кез бәрімізде бар ғой ☺️ "
                "Комиссия бірден байқайтын 4 әдіс карусельде\n\n"
                "Уақытыңыз тығыз болса, ҚМЖ мен ашық сабақты 100% авторлық дайындап береміз — WhatsApp профильде"
            ),
            "promise": "",
            "slides": [
                {"kind": "cover", "kicker": "ашық сабақ · қмж", "title": "Комиссияны [таңғалдыратын] 4 әдіс",
                 "subtitle": "Дайындыққа түн өткізбей, сабақты әсерлі өткізу жолы", "caption": "сақтап қойыңыз"},
                {"kind": "text", "num": "01", "kicker": "мақсат пен саралау", "title": "Бір мақсат — [үш деңгей]",
                 "compare": {"bad_label": "Қате", "bad": "Барлық сыныпқа бірдей сұрақ беру",
                             "good_label": "Дұрыс", "good": "А, В, С деңгейіне нақты дескриптор жазу"},
                 "caption": "Блум таксономиясы бойынша"},
                {"kind": "text", "num": "02", "kicker": "бастапқы 3 минут", "title": "Кіріспені [ойыннан] бастаңыз",
                 "body": "Алғашқы 3 минутта оқушы назарын ұстасаңыз, комиссия белсенділікті бірден байқайды",
                 "stat": {"value": "3 мин", "label": "сыныпты оятуға жеткілікті"},
                 "caption": "жылдам қызығушылық"},
                {"kind": "text", "num": "03", "kicker": "бағалау мен рефлексия", "title": "Нақты [дескриптор] қойыңыз",
                 "bullets": ["«Түсінді» емес, нақты [әрекет] жазыңыз", "Әр тапсырмаға [1–2 балл] шкаласы", "Соңында оқушы [өзін-өзі] бағаласын"],
                 "caption": "комиссия ең бірінші қарайды"},
                {"kind": "text", "num": "04", "kicker": "таратпа мен слайд", "title": "Бір стиль — [бір ырғақ]",
                 "compare": {"bad_label": "Қате", "bad": "Слайдта көп мәтін, таратпада бөлек тақырып",
                             "good_label": "Дұрыс", "good": "1 слайдта 1 ой, парақта сол тапсырма"},
                 "caption": "жинақы көрінеді"},
                {"kind": "cta", "kicker": "уақытыңызды үнемдеңіз", "title": "Ашық сабақты [бірге] дайындайық",
                 "body": "ҚМЖ, сценарий, слайд пен таратпаны 100% авторлық жинап береміз — профильдегі WhatsApp-қа жазыңыз",
                 "caption": "WhatsApp профильде"},
            ],
        },
        "esse.slaid.kz": {
            "handle": "@esse.slaid.kz",
            "theme": "esse",
            "format": "C",
            "tag": "презентация",
            "topic": "қорғау · 4 тәсіл",
            "post_text": (
                "Түнгі 2-де презентация мен эссенің бетіне қарап, қайдан бастарымды білмей отыратын кез бәрімізде бар ғой 😅 "
                "Қорғаудан оңай өтетін 4 тәсіл карусельде\n\n"
                "Уақытың тығыз болса, бастапқы нұсқаны 1 минутта дайындауға болады: https://esseslaid.kz/order"
            ),
            "promise": "",
            "slides": [
                {"kind": "cover", "kicker": "сессия · презентация", "title": "Қорғаудан [оңай] өтетін 4 тәсіл",
                 "subtitle": "Түнімен слайд жинамай, комиссияны сендіру жолы", "caption": "сақтап ал"},
                {"kind": "text", "num": "01", "kicker": "слайд құрылымы", "title": "Экранға [мәтін] үйме",
                 "compare": {"bad_label": "Қате", "bad": "Бір слайдқа бүкіл рефератты көшіріп қою",
                             "good_label": "Дұрыс", "good": "Бір тезис, бір сан және бір визуал блок"},
                 "caption": "комиссия оқымайды, көреді"},
                {"kind": "text", "num": "02", "kicker": "дереккөз бен статистика", "title": "Жалған [ғалымнан] сақ бол",
                 "body": "ChatGPT ойлап тапқан 3 ғалым мен дерексіз санды комиссия 10 секундта ұстайды",
                 "stat": {"value": "1 кесте + 1 диаграмма", "label": "мақала салмағын 2 есе өсіреді"},
                 "caption": "тек нақты дереккөз"},
                {"kind": "text", "num": "03", "kicker": "қорғау алдында", "title": "3 сұраққа [дайын] бар",
                 "bullets": ["Зерттеудің [жаңалығы] неде — 2 сөйлеммен айт", "Кіріспе мен [қорытынды] сәйкестігін тексер", "Сөйлеу уақытын [3 минутқа] сыйдыр"],
                 "caption": "сенімді қорғау кепілі"},
                {"kind": "text", "num": "04", "kicker": "уақытты үнемдеу", "title": "3 сағатты [1 минутқа] қысқарт",
                 "compare": {"bad_label": "Қате", "bad": "Әр слайдтың түсін қолмен 3 сағат теру",
                             "good_label": "Дұрыс", "good": "Бастапқы құрылымды 1 минутта алып, тек өңдеу"},
                 "caption": "ақылды тәсіл"},
                {"kind": "cta", "kicker": "дедлайн жақын ба", "title": "1 минутта [бастап] көр",
                 "body": "Эссе, презентация мен мақаланың бастапқы нұсқасы дайын — сілтеме арқылы өтіп, тапсырыс бер",
                 "caption": "esseslaid.kz/order"},
            ],
        },
    }
    if legacy_launch and acct in _viral_car_map and not bot.kv_get("viral_car_20261126_v1"):
        def _run_viral_car():
            import carousel as _car
            _spec = dict(_viral_car_map[acct])
            _spec["seed"] = f"viral20261126_{acct}"
            _names = [f"vc261126_{acct[:4]}_{i:02d}" for i in range(len(_spec["slides"]))]
            _car.render_carousel(_spec, bot.IMG_DIR, _names)
            _urls = [f"{bot.public_base()}/img/{nm}.png" for nm in _names]
            _pid = bot.publish_carousel(_spec["post_text"], _urls, _spec["tag"], role="owner")
            if _pid:
                bot.kv_set("viral_car_20261126_v1", str(_pid))
                bot.db_exec(
                    "INSERT OR REPLACE INTO posts(id, ts, kind, topic, text, image, tag) VALUES(?,?,?,?,?,?,?)",
                    (_pid, int(time.time()), bot.CAR_KIND, _spec["topic"], _spec["post_text"], _names[0], _spec["tag"]),
                )
                print(json.dumps({"viral_carousel_published": _pid, "account": acct, "slides": len(_names), "tag": _spec["tag"]}, ensure_ascii=False), flush=True)
        safe("viral_car_20261126", _run_viral_car)
    if legacy_launch and bot.is_biz() and not bot.kv_get("cleanup_templates_20261127_v1"):
        def _run_cleanup_templates():
            from agents import muse as _muse
            rows = bot.db_rows(
                "SELECT id, text FROM posts WHERE COALESCE(deleted,0)=0 AND ts>?",
                (int(time.time()) - 10 * 86400,),
            ) or []
            bad = [(pid, txt) for pid, txt in rows if _muse.template_hits(txt or "")]
            deleted_n = 0
            aborted = False
            s_cur = bot.load_state()
            state_dirty = False
            for pid, txt in bad:
                try:
                    bot.delete_post_remote(pid)
                    is_gone = True
                except Exception as e:
                    if hasattr(bot, "_is_threads_rate_limit") and bot._is_threads_rate_limit(e):
                        bot.log_event("warn", "cleanup", f"template cleanup paused (rate limit): {str(e)[:160]}")
                        aborted = True
                        break
                    is_gone = bool(hasattr(bot, "_reply_target_gone") and bot._reply_target_gone(e))
                    if not is_gone:
                        bot.log_event("warn", "cleanup", f"template delete skip {pid}: {str(e)[:160]}")
                if is_gone:
                    bot.db_exec("UPDATE posts SET deleted=1 WHERE id=?", (pid,))
                    if pid in (s_cur.get("post_ids") or []):
                        idx_del = s_cur["post_ids"].index(pid)
                        s_cur["post_ids"].pop(idx_del)
                        if idx_del < len(s_cur.get("posts") or []):
                            s_cur["posts"].pop(idx_del)
                        state_dirty = True
                    elif txt and txt in (s_cur.get("posts") or []):
                        s_cur["posts"] = [x for x in s_cur["posts"] if x != txt]
                        state_dirty = True
                    deleted_n += 1
            if state_dirty:
                bot.save_state(s_cur)
            if not aborted:
                bot.kv_set("cleanup_templates_20261127_v1", str(deleted_n))
            print(json.dumps({"cleanup_templates_deleted": deleted_n, "aborted": aborted, "account": acct}, ensure_ascii=False), flush=True)
        safe("cleanup_templates_20261127", _run_cleanup_templates)
    boot_spec = os.environ.get("BOOT_POST_NOW", "")
    boot_tag, boot_role = _parse_boot_post(boot_spec, acct)
    if boot_spec.strip() and not (boot_tag and boot_role):
        log("boot_post", "ignored", repr(boot_spec), "for", acct)
    if boot_tag and boot_role and bot.is_biz():
        # No per-account stagger map: spacing between accounts comes from the
        # cross-worker _boot_lock + >=12s gap inside boot_post_once (F5).
        status = boot_post_once(bot, get_plan, PLAN_FILE, boot_tag, boot_role,
                                stagger_s=0, data_dir=DATA, last_post_age_fn=last_post_age)
        log("boot_post", f"tag={boot_tag} role={boot_role} status={status}")
    last_stats = 0
    planned_check = ""
    while True:
        now = datetime.datetime.now(ALMATY)
        try:
            plan = get_plan(now)
        except Exception:
            # A corrupt/unreadable plan used to kill the whole worker process
            # (supervisor restart, 20.11 saw 13 restarts). Skip one tick and
            # retry next minute instead of dying.
            log("plan ERROR", traceback.format_exc()[-400:])
            time.sleep(POLL)
            continue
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
            carousel_tick(now, plan)
        except Exception:
            log("carousel_tick ERROR", traceback.format_exc()[-400:])
        # A carousel window that passed with no attempt at all (worker was
        # down the whole window) is recorded as a failed slot, not lost
        # silently. The plan dump happens inside check_carousel_missed.
        try:
            check_carousel_missed(bot, plan, now,
                                  dump_plan=lambda p: _atomic_json_dump(PLAN_FILE, p))
        except Exception:
            log("carousel_missed ERROR", traceback.format_exc()[-400:])
        if time.time() - last_stats > 3 * 3600:
            last_stats = time.time()
            safe("stats", bot.cmd_stats)
        has_due = any(t <= now.timestamp() and t not in (plan.get("done") or []) for t in (plan.get("slots") or []))
        last_post_ts = None
        if has_due:
            age = last_post_age()
            if age < 1e8:
                last_post_ts = now.timestamp() - age
        failed_before = len(plan.get("failed") or [])
        due_t = es.due_slot(plan, now.timestamp(), last_post_ts=last_post_ts)
        # due_slot() consumed the skipped slots silently (B1): make every
        # NEW skip visible as a failed-slot record (kind "slot_skip").
        _failed_slots = {f.get("slot") for f in (plan.get("failed") or [])}
        for sr in plan.get("skip_reasons") or []:
            if sr.get("slot") not in _failed_slots:
                _record_failed_slot(plan, sr.get("slot"),
                                    (plan.get("roles") or {}).get(str(sr.get("slot"))),
                                    reason=sr.get("reason") or "late", kind="slot_skip")
                _failed_slots.add(sr.get("slot"))
        slot_key = None
        if due_t is not None and not _post_window_ok(now, bot.is_biz()):
            # due_slot can fire a slot up to MAX_LATE_MIN late — after 23:00.
            # The slot stays consumed; it is simply never posted at night.
            # Record the loss instead of one bare log line (B1).
            _record_failed_slot(plan, due_t, (plan.get("roles") or {}).get(str(due_t)),
                                reason="night_skip", kind="slot_skip")
            log("post", "slot skipped: outside 06:00-23:00")
            due_t = None
        if due_t is not None:
            # Cross-worker claim: two workers for one account (redeploy
            # overlap) must not post the same slot twice.
            slot_key = f"slot_claim_{acct}_{now.date().isoformat()}_{due_t}"
            if not bot.kv_claim_once(slot_key, int(time.time())):
                log("post", "slot already claimed by another worker, skipping")
                due_t = None
        if due_t is not None or plan.get("skipped") or len(plan.get("failed") or []) > failed_before:
            _atomic_json_dump(PLAN_FILE, plan)
        if due_t is not None:
            mark = int(time.time())
            before = _posts_since(bot, mark)
            _role = (plan.get("roles") or {}).get(str(due_t))
            with bot.publish_context(slot=due_t, role=_role):
                err = safe("post", bot.cmd_post, None, False, _role)
            after = _posts_since(bot, mark)
            if err is not None and _is_retryable_post_error(err) and before is not None and after == before:
                # Transient Threads/Claude failure (429/5xx/network) and nothing
                # was published: give the slot back so the next tick retries it
                # (still bounded by due_slot's max_late window). Anything else
                # (403, gate block) keeps the slot consumed.
                plan["done"] = [t for t in plan.get("done", []) if t != due_t]
                if slot_key:
                    bot.kv_release(slot_key)
                _atomic_json_dump(PLAN_FILE, plan)
                log("post", "transient error, slot re-queued")
            elif err is not None and isinstance(err, bot.EmptyPostError) and after == before:
                # Generation produced nothing after all retries (incl. the
                # different-format fallback). The slot is spent — due_slot()
                # already marked it done — but record it as failed with the
                # reason so the loss is visible in /api/data + healthcheck
                # instead of vanishing into one ERROR line.
                _record_failed_slot(plan, due_t, (plan.get("roles") or {}).get(str(due_t)), err)
                _atomic_json_dump(PLAN_FILE, plan)
                log("post", f"slot failed (empty post): {err.reason[:300]}")
            elif err is not None and not _is_retryable_post_error(err) and after == before:
                # Non-retryable publish failure (gate block, 403, other 4xx,
                # unexpected error) and nothing went out: the slot stays
                # spent, but record why instead of losing it silently (B1).
                if isinstance(err, getattr(bot, "PublishSkipped", ())):
                    reason = "dry_run"
                elif isinstance(err, getattr(bot, "PublishLimited", ())):
                    reason = f"limit:{getattr(err, 'reason', '') or 'limit'}"
                elif isinstance(err, bot.PublishBlocked):
                    reason = "publish_blocked"
                elif getattr(getattr(err, "response", None), "status_code", None) == 403:
                    reason = "http_403"
                else:
                    reason = f"publish_failed:{type(err).__name__}"
                _record_failed_slot(plan, due_t, (plan.get("roles") or {}).get(str(due_t)),
                                    reason=reason, kind="publish_error")
                _atomic_json_dump(PLAN_FILE, plan)
                log("post", f"slot failed ({reason}): {str(err)[:300]}")
        if now.weekday() == 6 and now.hour == 11 and now.minute < 10 and once("weekly", now, 11):
            safe("refresh", bot.cmd_refresh)
            safe("learn", bot.cmd_learn)
        if cm is not None:
            safe("reply", cm.run_reply_cycle, bot, False)
            safe("followups", cm.run_followups, bot)
            safe("outreach", cm.run_outreach, bot)
        else:
            safe("reply", bot.cmd_reply, False)
            safe("followups", bot.cmd_followups)
            safe("outreach", bot.cmd_outreach)
        # Scout drafts in foreign threads (drafts only, 5/day cap inside
        # cmd_scout): at most one attempt per hour, 10:00-22:00 window.
        # Previously this ran only via a Railway cron that was never set up.
        if once("scout", now, now.hour):
            if cm is not None:
                safe("scout", cm.run_scout_drafts, bot)
            else:
                safe("scout", bot.cmd_scout)
        time.sleep(POLL)


def record_worker_exit(data_dir, acct, code, now=None, exits=None, loop_threshold=3):
    """Record a worker-process exit in agent_{acct}.db (events table) so a
    supervisor restart is visible instead of silent: one 'warn' row
    (kind "worker_exit", "worker exited (code=N), restarts last hour: M")
    per exit, plus an 'error' row (kind "worker_restart_loop") once the
    restarts in the last hour reach loop_threshold.

    `exits` is the supervisor's per-account restart history
    ({acct: [unix ts, ...]}, pruned to the last hour); when None a fresh
    dict is used, so a lone call counts 1. `now` is a unix timestamp or a
    datetime (defaults to time.time()). Returns the restart count for the
    last hour (0 when the write itself failed). Never raises."""
    try:
        if now is None:
            now_ts = int(time.time())
        elif isinstance(now, datetime.datetime):
            now_ts = int(now.timestamp())
        else:
            now_ts = int(now)
        if exits is None:
            exits = {}
        hist = [t for t in (exits.get(acct) or []) if now_ts - t < 3600]
        hist.append(now_ts)
        exits[acct] = hist
        count = len(hist)
        os.makedirs(data_dir, exist_ok=True)
        db_path = os.path.join(data_dir, f"agent_{acct}.db")
        con = sqlite3.connect(db_path, timeout=5)
        try:
            con.execute("CREATE TABLE IF NOT EXISTS events(ts INTEGER, level TEXT, kind TEXT, msg TEXT)")
            con.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                        (now_ts, "warn", "worker_exit",
                         f"worker exited (code={code}), restarts last hour: {count}"))
            if count >= loop_threshold:
                con.execute("INSERT INTO events(ts, level, kind, msg) VALUES(?,?,?,?)",
                            (now_ts, "error", "worker_restart_loop",
                             f"worker restart loop: {count} restarts in the last hour (code={code})"))
            con.commit()
        finally:
            con.close()
        return count
    except Exception:
        return 0


def _pipe_output(acct: str, proc: subprocess.Popen):
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = f"[{acct}] {_mask(raw.rstrip())}"
        print(line, flush=True)
        ops_api.remember_line(line)   # tail for GET /api/logs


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
    exits: dict[str, list] = {}  # M6: per-account worker-exit history (last hour)

    while True:
        now = time.time()
        try:
            import coordinator as _coord  # team role (scout/TEAM.md): daily team report, 23:50 Almaty
            _coord.daily_tick(DATA, accts)
        except Exception:
            log("supervisor", "coordinator skipped")
        for idx, acct in enumerate(accts):
            p = procs.get(acct)
            if p is not None and p.poll() is None:
                continue
            if p is not None:
                code = p.returncode
                log("supervisor", f"worker {acct} exited ({code}), restarting in 15s")
                # M6: a restart used to be one bare log line (13 silent
                # restarts on 20.11). Record the exit + hourly restart
                # count in the account DB; >=3/hour also logs a loop error.
                record_worker_exit(DATA, acct, code, now=now, exits=exits)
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
