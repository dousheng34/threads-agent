"""Growth levers the owner sets in the admin panel (pure helpers, shared by bot.py and admin.py, no network):

1. Moments calendar: holidays, projects, promos, exam/grant dates. Each moment gets a small campaign:
   teaser + useful post before it, greeting + offer on the day, "the offer ends tomorrow" near the end.
2. Hot trend queue: the owner drops a link or topic, the agent posts on it within 1-2 hours with a soft bridge to the service.
3. Weekly lead goal: leads/week target + trend/useful/sale mix; when leads lag, the agent adds sale and bridge posts.
"""
import datetime
import json
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS moments(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, kind TEXT DEFAULT 'holiday', date TEXT,
    service TEXT DEFAULT '', offer TEXT DEFAULT '', offer_days INTEGER DEFAULT 0, lead_days INTEGER DEFAULT 4,
    note TEXT DEFAULT '', active INTEGER DEFAULT 1, source TEXT DEFAULT 'admin', ts INTEGER);
CREATE TABLE IF NOT EXISTS moment_log(moment_id INTEGER, day TEXT, phase TEXT, post_id TEXT, ts INTEGER, PRIMARY KEY(moment_id, day, phase));
CREATE TABLE IF NOT EXISTS trend_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, due_ts INTEGER, text TEXT, link TEXT DEFAULT '',
    note TEXT DEFAULT '', source TEXT DEFAULT 'admin', status TEXT DEFAULT 'pending', post_id TEXT DEFAULT '', post_text TEXT DEFAULT '',
    tries INTEGER DEFAULT 0, err TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""

MOMENT_KINDS = {"holiday": "Мереке", "study": "Оқу кезеңі", "exam": "ҰБТ / грант", "project": "Жоба", "promo": "Акция"}
PHASES = {"teaser": "Тизер", "useful": "Пайдалы пост", "day": "Құттықтау + оффер", "last": "Акция бітеді"}
PHASE_RANK = {"day": 4, "last": 3, "useful": 2, "teaser": 1}

# Date formats: "MM-DD" every year, "YYYY-MM-DD" once, "MM-sunN" N-th Sunday of month MM every year (Teachers' Day: "10-sun1").
# Exam / grant dates move every year: they are marked "шамамен" so the owner checks them in the admin panel.
SEED_VER = 1
SEED_STUDENT = [
    ("Студенттер күні", "holiday", "11-17", "курстық жұмыс, СӨЖ, презентация", 4, ""),
    ("Семестр соңы, курстық тапсыру", "study", "12-15", "курстық жұмыс, СӨЖ, реферат", 6, ""),
    ("Тәуелсіздік күні", "holiday", "12-16", "", 3, ""),
    ("Жаңа жыл", "holiday", "01-01", "", 4, ""),
    ("8 наурыз", "holiday", "03-08", "", 3, ""),
    ("Наурыз", "holiday", "03-22", "", 3, ""),
    ("Диплом қорғау маусымы", "study", "05-20", "дипломдық жұмыс, қорғау презентациясы", 7, ""),
    ("ҰБТ нәтижесі, грантқа құжат", "exam", "06-25", "эссе, мотивациялық хат", 4, "шамамен, жыл сайын күнін тексер"),
    ("Грант нәтижелері", "exam", "08-12", "1-курсқа дайындық, эссе, презентация", 3, "шамамен, жыл сайын күнін тексер"),
    ("1 қыркүйек, Білім күні", "holiday", "09-01", "курстық тақырыбы, жоспар, эссе", 5, ""),
]
SEED_TEACHER = [
    ("Мұғалімдер күні", "holiday", "10-sun1", "ҚМЖ, ашық сабақ, аттестация портфолиосы", 4, ""),
    ("Тәуелсіздік күні", "holiday", "12-16", "", 3, ""),
    ("Жаңа жыл", "holiday", "01-01", "", 4, ""),
    ("8 наурыз", "holiday", "03-08", "", 3, ""),
    ("Наурыз", "holiday", "03-22", "", 3, ""),
    ("ҰБТ басталады", "exam", "05-10", "ҰБТ-ға дайындық материалы, презентация", 5, "шамамен, жыл сайын күнін тексер"),
    ("Жазғы аттестация кезеңі", "study", "06-01", "аттестация портфолиосы, ҚМЖ", 7, ""),
    ("1 қыркүйек, Білім күні", "holiday", "09-01", "КТЖ, ОМЖ, ҚМЖ", 6, ""),
]


def ensure(c, teacher=False, now_ts=0, seed=True):
    """Create tables on an open sqlite connection and add the default moments once per account."""
    c.executescript(SCHEMA)
    if not seed:
        return
    row = c.execute("SELECT v FROM kv WHERE k='moments_seed'").fetchone()
    if row and str(row[0]) >= str(SEED_VER):
        return
    with c:
        for title, kind, date, svc, lead, note in (SEED_TEACHER if teacher else SEED_STUDENT):
            if c.execute("SELECT 1 FROM moments WHERE title=?", (title,)).fetchone():
                continue
            c.execute("INSERT INTO moments(title, kind, date, service, offer, offer_days, lead_days, note, active, source, ts) "
                      "VALUES(?,?,?,?,'',0,?,?,1,'default',?)", (title, kind, date, svc, lead, note, int(now_ts)))
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES('moments_seed', ?)", (str(SEED_VER),))


_DATE_RX = re.compile(r"^(?:(\d{4})-)?(\d{2})-(\d{2}|sun[1-5])$")


def valid_date(s):
    m = _DATE_RX.match((s or "").strip())
    if not m:
        return False
    try:
        mo = int(m.group(2))
        if not 1 <= mo <= 12:
            return False
        if not m.group(3).startswith("sun"):
            datetime.date(int(m.group(1) or 2028), mo, int(m.group(3)))
        return True
    except ValueError:
        return False


def _on_year(s, year):
    """The date of moment `s` in `year` (None if `s` is a one-off in another year or invalid)."""
    m = _DATE_RX.match((s or "").strip())
    if not m:
        return None
    y, mo, d = m.group(1), int(m.group(2)), m.group(3)
    if y and int(y) != year:
        return None
    try:
        if d.startswith("sun"):
            n = int(d[3:])
            first = datetime.date(year, mo, 1)
            day = first + datetime.timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))
            return day if day.month == mo else None
        return datetime.date(year, mo, int(d))
    except ValueError:
        return None   # 29 Feb in a short year


def _int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def schedule(m, start):
    """Campaign days for one occurrence that starts on `start`: {phase: date}. offer_days 0 = no offer (greeting only)."""
    lead = _int(m.get("lead_days"), 0, 14, 4)
    od = _int(m.get("offer_days"), 0, 30, 0) if (m.get("offer") or "").strip() else 0
    out = {"day": start}
    if lead >= 1:
        out["useful"] = start - datetime.timedelta(days=max(1, lead // 2))
    if lead >= 2 and lead != max(1, lead // 2):
        out["teaser"] = start - datetime.timedelta(days=lead)
    end = start + datetime.timedelta(days=max(1, od) - 1)
    if od >= 3:
        out["last"] = end - datetime.timedelta(days=1)    # "the offer ends tomorrow"
    elif od == 2:
        out["last"] = end                                  # "today is the last day"
    return out


def occurrence(m, today):
    """The occurrence of moment `m` whose campaign window (teaser .. offer end) covers today or starts next."""
    best = None
    for y in (today.year - 1, today.year, today.year + 1):
        d = _on_year(m.get("date"), y)
        if not d:
            continue
        sch = schedule(m, d)
        od = _int(m.get("offer_days"), 0, 30, 0) if (m.get("offer") or "").strip() else 0
        end = d + datetime.timedelta(days=max(1, od) - 1)
        if end < today:
            continue
        if best is None or d < best["date"]:
            best = {"date": d, "end": end, "phases": sch}
    return best


def campaign_today(moments, today, done=()):
    """Moment posts due today, best first: [{moment, phase, date, end, days_to}]. `done` = {(moment_id, day_iso, phase)} already posted."""
    out = []
    for m in moments:
        if not m.get("active", 1):
            continue
        occ = occurrence(m, today)
        if not occ:
            continue
        for ph, d in occ["phases"].items():
            if d == today and (m.get("id"), today.isoformat(), ph) not in set(done):
                out.append({"moment": m, "phase": ph, "date": occ["date"], "end": occ["end"], "days_to": (occ["date"] - today).days})
    out.sort(key=lambda x: (-PHASE_RANK[x["phase"]], x["days_to"]))
    return out


def upcoming(moments, today, days=30):
    """Active moments with an occurrence inside [today, today+days], sorted by date."""
    out = []
    for m in moments:
        if not m.get("active", 1):
            continue
        occ = occurrence(m, today)
        if occ and occ["phases"] and min(occ["phases"].values()) <= today + datetime.timedelta(days=days):
            out.append({"moment": m, **occ})
    return sorted(out, key=lambda x: x["date"])


def active_offer(moments, today):
    """A moment whose offer runs today (start <= today <= end), or None."""
    for x in upcoming(moments, today, 0):
        m = x["moment"]
        if (m.get("offer") or "").strip() and x["date"] <= today <= x["end"]:
            return x
    return None


def labels_on(moments, day):
    """Names of active moments that fall exactly on `day` (for the month plan and context)."""
    return [m["title"] for m in moments if m.get("active", 1) and _on_year(m.get("date"), day.year) == day]


# ---------------- weekly lead goal ----------------

DEFAULT_GOAL = {"on": False, "weekly_leads": 10, "mix": {"trend": 60, "useful": 20, "sale": 20}, "auto": True}


def load_goal(raw):
    g = json.loads(json.dumps(DEFAULT_GOAL))
    try:
        v = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:
        v = {}
    if isinstance(v, dict):
        g["on"] = bool(v.get("on", g["on"]))
        g["auto"] = bool(v.get("auto", g["auto"]))
        g["weekly_leads"] = _int(v.get("weekly_leads"), 1, 500, g["weekly_leads"])
        for k in ("trend", "useful", "sale"):
            g["mix"][k] = _int((v.get("mix") or {}).get(k), 0, 100, g["mix"][k])
    if sum(g["mix"].values()) <= 0:
        g["mix"] = dict(DEFAULT_GOAL["mix"])
    return g


def goal_state(goal, leads_7d):
    """Where the account is against its weekly goal: (state, ratio). Rolling 7 days, so no Monday reset jump."""
    need = max(1, goal.get("weekly_leads") or 1)
    r = (leads_7d or 0) / need
    st = "behind" if r < 0.5 else "slightly_behind" if r < 0.85 else "ahead" if r >= 1.2 else "on_track"
    return st, round(r, 2)


SHIFT = {"behind": 0.15, "slightly_behind": 0.08, "on_track": 0.0, "ahead": -0.10}


def adapted_mix(goal, leads_7d):
    """Shares (sum 1.0) after the auto shift: lagging -> more sale (taken from trend), ahead -> more trend/reach."""
    tot = float(sum(goal["mix"].values())) or 1.0
    m = {k: v / tot for k, v in goal["mix"].items()}
    st, _ = goal_state(goal, leads_7d)
    if not goal.get("auto", True):
        return m, st
    s = SHIFT[st]
    if s > 0:
        take = min(s, m["trend"] + m["useful"] * 0.5)
        from_trend = min(take, m["trend"])
        m["trend"] -= from_trend; m["useful"] -= (take - from_trend); m["sale"] += take
    elif s < 0:
        give = min(-s, max(0.0, m["sale"] - 0.10))
        m["sale"] -= give; m["trend"] += give
    return {k: round(max(0.0, v), 4) for k, v in m.items()}, st


def day_roles(n, shares):
    """Split n text slots into roles by shares (largest remainder): at least 1 sale, and at least 1 trend when n >= 3."""
    if n <= 0:
        return []
    keys = ("trend", "useful", "sale")
    raw = {k: shares.get(k, 0) * n for k in keys}
    cnt = {k: int(raw[k]) for k in keys}
    for k in sorted(keys, key=lambda k: raw[k] - cnt[k], reverse=True)[:n - sum(cnt.values())]:
        cnt[k] += 1
    if cnt["sale"] == 0:
        big = max(("trend", "useful"), key=lambda k: cnt[k])
        cnt[big] -= 1; cnt["sale"] += 1
    if n >= 3 and cnt["trend"] == 0:
        big = max(("useful", "sale"), key=lambda k: cnt[k])
        cnt[big] -= 1; cnt["trend"] += 1
    role = {"trend": "trend", "useful": "useful", "sale": "service"}
    return [role[k] for k in keys for _ in range(cnt[k])]


def bridge_chance(state):
    """How often an organic post ends with a soft bridge to the service, by goal state."""
    return {"behind": 0.6, "slightly_behind": 0.35}.get(state, 0.0)


# ---------------- hot trend queue ----------------

THREADS_URL_RX = re.compile(r"https?://(?:www\.)?threads\.(?:com|net)/\S+")


def split_trend_input(text):
    """Admin/TG input -> (topic text, link). A bare link keeps the link and an empty topic (the worker reads the post)."""
    t = (text or "").strip()
    m = re.search(r"https?://\S+", t)
    link = m.group(0).rstrip(".,);") if m else ""
    topic = (t[:m.start()] + t[m.end():]).strip() if m else t
    return topic[:1500], link[:300]


# Leads per week = WhatsApp link clicks + people who answered our outreach. Same numbers in the bot and the admin panel.
LEADS_7D_SQL = ("SELECT COUNT(*) n FROM clicks WHERE ts>?", "SELECT COUNT(*) n FROM leads WHERE hot=1 AND ts>?")
