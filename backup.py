"""Memory keeper: every account's data survives restarts and redeploys.

What it keeps (all on DATA_DIR): agent_*.db (posts, leads, replies, knowledge, stats...),
shared_*.db, content plans, lessons, state and token meta files.

How:
  1. Every BACKUP_HOURS (default 6) it makes a consistent copy of every database
     (sqlite backup API, safe while workers write), packs everything into one .tar.xz
     and sends it to the owner's Telegram chat (TG_BOT_TOKEN + TG_CHAT_ID), silently,
     and pins it. The pinned message is always the newest copy.
  2. On start, if the disk is empty (new deploy without a volume, moved server, wiped disk),
     it downloads the pinned copy and puts back every file that is missing.
     Existing files are never overwritten.
  3. It notices when Railway runs without a volume on DATA_DIR and tells the owner once.

Tokens are not included unless BACKUP_TOKENS=1 (they already live in Railway Variables).
"""
import datetime
import fnmatch
import glob
import io
import json
import os
import sqlite3
import tarfile
import tempfile
import threading
import time

DATA = os.environ.get("DATA_DIR", "/data")
PREFIX = "threads-agent-memory"
META = ".memory.json"
TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024   # Bot API getFile limit
TG_UPLOAD_LIMIT = 49 * 1024 * 1024
KEEP = ("agent_*.db", "shared_*.db", "state_*.json", "lessons_*.md", "content_plan_*.json",
        "plan_*.json", "token_meta_*.json")
ALMATY = datetime.timezone(datetime.timedelta(hours=5))


def _data():
    return os.environ.get("DATA_DIR", DATA)


def _log(*a):
    print(datetime.datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S"), "memory", *a, flush=True)


def _patterns():
    p = list(KEEP)
    if os.environ.get("BACKUP_TOKENS", "0") == "1":
        p.append("token_*.txt")
    return p


def _tg():
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat = os.environ.get("TG_CHAT_ID", "").strip()
    return (tok, chat) if tok and chat else (None, None)


def read_meta():
    try:
        with open(os.path.join(_data(), META), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_meta(m):
    path = os.path.join(_data(), META)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False)
    os.replace(tmp, path)


def volume_state():
    """'volume' = Railway volume on DATA_DIR, 'ephemeral' = Railway without volume, 'local' = not on Railway."""
    mount = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    data = os.path.abspath(_data())
    if mount and (data == os.path.abspath(mount) or data.startswith(os.path.abspath(mount).rstrip("/") + "/")):
        return "volume"
    if any(os.environ.get(k) for k in ("RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID", "RAILWAY_SERVICE_ID")):
        return "ephemeral"
    return "local"


def kept_files():
    d = _data()
    out = []
    for pat in _patterns():
        out += [f for f in glob.glob(os.path.join(d, pat)) if os.path.isfile(f)]
    return sorted(set(out))


def build_archive():
    """Return (bytes, list_of_names). Databases are copied with the sqlite backup API (consistent, WAL included)."""
    buf = io.BytesIO()
    names = []
    with tempfile.TemporaryDirectory(prefix="mem_") as tmp, tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for f in kept_files():
            name = os.path.basename(f)
            src = f
            if name.endswith(".db"):
                src = os.path.join(tmp, name)
                s = sqlite3.connect(f, timeout=30)
                d = sqlite3.connect(src)
                try:
                    s.backup(d)
                finally:
                    d.close(); s.close()
            tar.add(src, arcname=name)
            names.append(name)
        info = tarfile.TarInfo("manifest.json")
        man = json.dumps({"ts": int(time.time()), "files": names}, ensure_ascii=False).encode()
        info.size = len(man); info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(man))
    return buf.getvalue(), names


def _safe_member(m):
    n = m.name
    return m.isfile() and "/" not in n and "\\" not in n and not n.startswith(".") and \
        any(fnmatch.fnmatch(n, p) for p in KEEP + ("token_*.txt",))


def restore_archive(blob):
    """Put back every file from the archive that is missing on disk. Returns restored names."""
    d = _data()
    os.makedirs(d, exist_ok=True)
    restored = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
        for m in tar.getmembers():
            if not _safe_member(m):
                continue
            dst = os.path.join(d, m.name)
            if os.path.exists(dst):
                continue
            src = tar.extractfile(m)
            if src is None:
                continue
            tmp = dst + ".restore.tmp"
            with open(tmp, "wb") as f:
                f.write(src.read())
            os.replace(tmp, dst)
            if m.name.startswith("token_"):
                os.chmod(dst, 0o600)
            restored.append(m.name)
    return restored


def _req():
    import requests
    return requests


def send_backup(force=False):
    """Make an archive and send it (silent + pinned) to the owner's Telegram. Returns meta dict or None."""
    tok, chat = _tg()
    if not tok:
        return None
    if not kept_files():
        return None
    blob, names = build_archive()
    if len(blob) > TG_UPLOAD_LIMIT:
        _log(f"archive too big for Telegram ({len(blob)} bytes), skipped")
        return None
    rq = _req()
    stamp = datetime.datetime.now(ALMATY).strftime("%Y-%m-%d_%H-%M")
    accts = sorted(n[6:-3] for n in names if n.startswith("agent_") and n.endswith(".db"))
    cap = f"Агент жады · {len(accts)} аккаунт · {stamp.replace('_', ' ')}\nӨшірмеңіз: жаңа серверде дерек осыдан қайтады."
    r = rq.post(f"https://api.telegram.org/bot{tok}/sendDocument",
                data={"chat_id": chat, "caption": cap, "disable_notification": "true"},
                files={"document": (f"{PREFIX}_{stamp}.tar.xz", blob, "application/x-xz")}, timeout=120)
    j = r.json() if r.ok else {}
    msg = j.get("result") or {}
    if not j.get("ok") or not msg.get("document"):
        _log("telegram upload failed", r.status_code)
        return None
    meta = read_meta()
    old = meta.get("pinned_msg")
    rq.post(f"https://api.telegram.org/bot{tok}/pinChatMessage",
            json={"chat_id": chat, "message_id": msg["message_id"], "disable_notification": True}, timeout=20)
    if old and old != msg["message_id"]:
        rq.post(f"https://api.telegram.org/bot{tok}/unpinChatMessage",
                json={"chat_id": chat, "message_id": old}, timeout=20)
    meta.update({"last_backup": int(time.time()), "last_backup_bytes": len(blob), "pinned_msg": msg["message_id"],
                 "file_id": msg["document"]["file_id"], "last_backup_files": len(names), "too_big_to_restore": len(blob) > TG_DOWNLOAD_LIMIT})
    write_meta(meta)
    if len(blob) > TG_DOWNLOAD_LIMIT:
        _log("warning: archive is over 20 MB, auto-restore would need a manual download")
    _log(f"backup sent: {len(names)} files, {len(blob)} bytes")
    return meta


def _find_backup_file_id():
    tok, chat = _tg()
    if not tok:
        return None
    env = os.environ.get("BACKUP_FILE_ID", "").strip()
    if env:
        return env
    rq = _req()
    j = rq.post(f"https://api.telegram.org/bot{tok}/getChat", json={"chat_id": chat}, timeout=20).json()
    pin = ((j or {}).get("result") or {}).get("pinned_message") or {}
    doc = pin.get("document") or {}
    if str(doc.get("file_name", "")).startswith(PREFIX):
        return doc.get("file_id")
    return None


def restore_if_needed():
    """Call once at start, before workers. Restores missing files when the disk has no account databases."""
    d = _data()
    os.makedirs(d, exist_ok=True)
    meta = read_meta()
    meta["boots"] = int(meta.get("boots", 0)) + 1
    meta.setdefault("first_boot", int(time.time()))
    meta["volume"] = volume_state()
    have_db = bool(glob.glob(os.path.join(d, "agent_*.db")))
    restored = []
    if not have_db:
        try:
            fid = _find_backup_file_id()
            if fid:
                tok, _ = _tg()
                rq = _req()
                fj = rq.post(f"https://api.telegram.org/bot{tok}/getFile", json={"file_id": fid}, timeout=30).json()
                path = ((fj or {}).get("result") or {}).get("file_path")
                if path:
                    blob = rq.get(f"https://api.telegram.org/file/bot{tok}/{path}", timeout=120).content
                    restored = restore_archive(blob)
                    if restored:
                        meta["restored_at"] = int(time.time())
                        meta["restored_files"] = len(restored)
                        _log(f"restored {len(restored)} files from the Telegram copy")
        except Exception as e:
            _log("restore failed:", type(e).__name__)
    write_meta(meta)
    if meta["volume"] == "ephemeral" and not meta.get("warned_ephemeral"):
        _notify("⚠️ Railway-де /data үшін Volume қосылмаған: әр deploy-да диск тазарады. "
                "Агент жадын 6 сағат сайын осы чатқа сақтап, жаңа серверде өзі қайтарады, "
                "бірақ ең сенімдісі: Railway → Service → Volumes → Mount path /data.")
        meta["warned_ephemeral"] = True
        write_meta(meta)
    if restored:
        _notify(f"✅ Агент жады қайтарылды: {len(restored)} файл (посттар, лидтер, жауаптар, білім).")
    return restored


def _notify(text):
    tok, chat = _tg()
    if not tok:
        return
    try:
        _req().post(f"https://api.telegram.org/bot{tok}/sendMessage",
                    json={"chat_id": chat, "text": text, "disable_notification": True}, timeout=20)
    except Exception:
        pass


def status():
    """Short, client-safe summary for the Mini App."""
    m = read_meta()
    return {"volume": m.get("volume") or volume_state(), "last_backup": m.get("last_backup"),
            "first_boot": m.get("first_boot"), "restored_at": m.get("restored_at"),
            "offsite": bool(_tg()[0])}


def start_loop():
    """Background thread: first copy 10 min after start, then every BACKUP_HOURS."""
    if os.environ.get("BACKUP", "1") != "1" or not _tg()[0]:
        return None
    every = max(1.0, float(os.environ.get("BACKUP_HOURS", "6"))) * 3600

    def loop():
        time.sleep(float(os.environ.get("BACKUP_FIRST_DELAY", "600")))
        while True:
            try:
                last = int(read_meta().get("last_backup") or 0)
                if time.time() - last >= every - 60:
                    send_backup()
            except Exception as e:
                _log("backup failed:", type(e).__name__)
            time.sleep(600)

    t = threading.Thread(target=loop, daemon=True, name="memory-backup")
    t.start()
    return t
