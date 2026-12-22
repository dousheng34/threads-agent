#!/usr/bin/env python3
"""Photo manager — one of the six team roles (see scout/TEAM.md).

Owns everything visual:

  * the daily photo slot (at most 1 photo/visual post per account per day,
    owner rule) and the morning photo-rec window 09:00-12:00 for
    esse.slaid.kz + pedagog_mektebi (editorial_schedule.PHOTO_REC_ACCOUNTS);
  * rotation of the small curated photo library (4 photos per theme):
    the last 3 used photos are skipped, so the same picture does not
    repeat day after day;
  * branded 1080x1350 editorial cards via photo_studio.render_card;
  * carousels are rendered by carousel.py, but the *visual slot* (photo
    vs carousel, at most 1/day) is this manager's call;
  * the hard rule: REAL photos only, no AI generation, no AI stickers
    (photo_studio uses curated 35mm photos; nothing here generates an
    image).

This module holds the photo policy that used to live inside bot.py.
bot.py keeps thin wrappers with the same names/signatures
(bot.photo_posted_today, bot.want_image, bot.make_card), so existing
callers and tests do not change. The manager never imports bot (no
circular import): runtime context (profile, kv, last_meta) is passed
in at construction.
"""
from __future__ import annotations

import datetime
import os

import editorial_schedule as es
import photo_studio
try:
    import portfolio_studio
except Exception:
    portfolio_studio = None

ALMATY = datetime.timezone(datetime.timedelta(hours=5))

_NO_IMG_KINDS = {"сауалнама", "қысқа вброс"}
_ALWAYS_IMG_KINDS = {"promo", "стипендия", "ұтыс-пост", "meme"}
_VISUAL_BOOST_KINDS = {
    "студенттік әзіл", "мұғалім өмірі", "пайдалы тізім", "SOS-тізім",
    "кеңес қадамдар", "прайс", "кейс", "стипендия", "ұтыс-пост", "бұрын-кейін", "инсайт-разбор",
}

# How many photos each theme has in assets/photos/<theme>/ (the owner adds
# real portfolio photos here; the library is small on purpose).
RECENT_AVOID_N = 3


class PhotoManager:
    """Photo policy + reporting for one account.

    profile:   accounts.PROFILES[account] (carousel_theme lives here)
    img_dir:   DATA_DIR/img (rendered cards)
    kv_get/kv_set: bot.kv_* (photo_done_<date>, car_done_<date>,
                 photo_recent_<theme>)
    is_biz:    bot.is_biz (callable, no args)
    public_base: bot.public_base (callable, no args)
    last_meta: bot.LAST_META (dict, read live — role/promo change per post)
    handle:    "@account" for the card footer
    """

    def __init__(self, *, profile, img_dir, kv_get, kv_set, is_biz,
                 public_base, last_meta, handle=""):
        self.profile = profile or {}
        self.img_dir = img_dir
        self.kv_get = kv_get
        self.kv_set = kv_set
        self._is_biz = is_biz
        self._public_base = public_base
        self.last_meta = last_meta
        self.handle = handle

    # -- the daily visual slot ----------------------------------------------
    def photo_posted_today(self, now=None) -> bool:
        """Strictly at most 1 photo/visual post per account per day."""
        d = (now.date() if isinstance(now, datetime.datetime)
             else (now or datetime.datetime.now(ALMATY).date())).isoformat()
        return bool(self.kv_get("photo_done_" + d) or self.kv_get("car_done_" + d))

    def want_image(self, kind="") -> bool:
        """Owner rule: at most 1 photo per day! Only the dedicated 'photo'
        slot (or manual owner /post) gets an image."""
        try:
            ratio = float(os.environ.get("IMG_RATIO", "0.40"))
        except ValueError:
            ratio = 0
        if not (self._is_biz() and ratio > 0 and self._public_base()):
            return False
        if kind in _NO_IMG_KINDS:
            return False
        role = (self.last_meta or {}).get("role") or ""
        if role == "owner":
            return True
        if role == "photo" and not self.photo_posted_today():
            return True
        return False

    # -- rotation of the small photo library ---------------------------------
    def recent_avoid(self, theme: str) -> list:
        """Filenames of the last 3 photos used for this theme (kv, newest
        first). Photo-rec accounts only; other accounts pass []."""
        if self.handle.lstrip("@") not in es.PHOTO_REC_ACCOUNTS:
            return []
        raw = self.kv_get("photo_recent_" + str(theme or "")) or ""
        return [x for x in str(raw).split(",") if x.strip()][:RECENT_AVOID_N]

    def note_used(self, theme: str) -> None:
        """Record the photo render_card just picked, for rotation (kv, max 3)."""
        if self.handle.lstrip("@") not in es.PHOTO_REC_ACCOUNTS:
            return
        picked = getattr(photo_studio, "LAST_PICKED_PHOTO", None)
        if not picked:
            return
        name = str(getattr(picked, "name", picked))
        cur = [x for x in self.recent_avoid(theme) if x != name]
        self.kv_set("photo_recent_" + str(theme or ""), ",".join([name] + cur)[:200])

    # -- rendering -------------------------------------------------------------
    def make_card(self, text, out_dir=None, kind="", topic="", avoid=None):
        """Render an agency-grade 1080x1350 editorial photo card via
        photo_studio (or a handmade PC portfolio/reviews showcase via
        portfolio_studio for portfolio/case/service kinds)."""
        theme = self.profile.get("carousel_theme", "studentswork")
        if (
            portfolio_studio is not None
            and ((self.last_meta or {}).get("role") == "owner" or portfolio_studio.auto_works_allowed(self.handle or theme))
            and os.environ.get("PORTFOLIO_PHOTO_ENABLED", "1").strip() != "0"
            and kind in ("кейс", "портфолио-карусель", "қызмет туралы", "қызмет-креатив")
            and portfolio_studio.has_portfolio_assets()
        ):
            rw = [x.strip() for x in str(self.kv_get("portfolio_recent_works") or "").split(",") if x.strip()]
            rr = [x.strip() for x in str(self.kv_get("portfolio_recent_reviews") or "").split(",") if x.strip()]
            img_id, used_w, used_r = portfolio_studio.render_portfolio_photo(
                self.handle or theme,
                out_dir or self.img_dir,
                recent_works=rw,
                recent_reviews=rr,
            )
            if img_id:
                if used_w:
                    self.kv_set("portfolio_recent_works", ",".join(used_w + [x for x in rw if x not in used_w])[:300])
                if used_r:
                    self.kv_set("portfolio_recent_reviews", ",".join(used_r + [x for x in rr if x not in used_r])[:300])
                return img_id
        if avoid is None:
            avoid = self.recent_avoid(theme)
        img_id = photo_studio.render_card(
            text,
            out_dir=out_dir or self.img_dir,
            theme=theme,
            handle=self.handle or "@studentswork.kz",
            kind=kind,
            topic=topic,
            promo_meta=(self.last_meta or {}).get("promo"),
            avoid=avoid,
        )
        if img_id:
            self.note_used(theme)
        return img_id

    # -- reporting (for the coordinator's team report) ------------------------
    def status(self, now=None) -> dict:
        """Grounded photo state: pool size, recent rotation, today's slot.

        pool_size counts real files in assets/photos/<theme>/ — if the
        owner has not added portfolio photos yet, the pool is the 4
        curated photos and `needs_real_photos` is True.
        """
        theme = self.profile.get("carousel_theme", "studentswork")
        pool = []
        try:
            folder = photo_studio.PHOTOS_DIR / photo_studio.BRAND_THEMES[
                photo_studio.resolve_theme_key(theme)]["photo_dir"]
            if folder.exists():
                pool = sorted(p.name for p in folder.iterdir()
                              if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
        except Exception:
            pool = []
        return {
            "account": self.handle.lstrip("@"),
            "theme": theme,
            "photo_rec": self.handle.lstrip("@") in es.PHOTO_REC_ACCOUNTS,
            "pool_size": len(pool),
            "pool_files": pool,
            "recent_avoid": self.recent_avoid(theme),
            "photo_done_today": self.photo_posted_today(now),
            "needs_real_photos": len(pool) <= 4,
        }

    def report(self, now=None) -> str:
        st = self.status(now)
        lines = [
            f"Фото-менеджер @{st['account']}: тема {st['theme']}, "
            f"пул {st['pool_size']} фото"
            + (" (только стоковые 4 — нужны реальные фото работ)" if st["needs_real_photos"] else ""),
            f"  бүгін визуал: {'шықты' if st['photo_done_today'] else 'әлі жоқ'}; "
            f"соңғы қолданылған: {', '.join(st['recent_avoid']) or '—'}",
        ]
        return "\n".join(lines)
