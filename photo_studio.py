"""Agency-grade Editorial & Real-Photo Visual Studio (1080x1350 PNG).

Combines curated 35mm documentary photographs (assets/photos/<theme>/*.jpg)
with brand-matched magazine typography, smooth gradient scrims, subtle film grain,
and clean Kazakh UI labels — ZERO AI stickers, ZERO neon-lime/developer chrome.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent
FONTS_DIR = HERE / "fonts"
PHOTOS_DIR = HERE / "assets" / "photos"

W, H = 1080, 1350
MARGIN = 84

INTER_FONT = FONTS_DIR / "Inter.ttf"
PLAYFAIR_FONT = FONTS_DIR / "PlayfairDisplay.ttf"
GOLOS_FONT = FONTS_DIR / "GolosText.ttf"
MONTSERRAT_FONT = FONTS_DIR / "Montserrat[wght].ttf"
CORMORANT_FONT = FONTS_DIR / "CormorantGaramond.ttf"

# ----------------------------------------------------------------- Brand Palettes
BRAND_THEMES: dict[str, dict] = {
    "studentswork": {
        "name": "Emerald Editorial",
        "photo_dir": "studentswork",
        "title_font": "playfair",
        "bg": (247, 246, 242),          # Crisp Ivory
        "bg_hi": (253, 252, 249),
        "card": (255, 255, 255),
        "card2": (237, 242, 238),
        "ink": (21, 25, 23),            # Charcoal
        "muted": (96, 108, 100),
        "accent": (15, 90, 60),         # Brand Deep Emerald
        "accent_soft": (229, 240, 234),
        "accent_ink": (255, 255, 255),
        "good": (15, 118, 74),
        "bad": (190, 56, 48),
        "border": (218, 224, 219),
        "scrim_rgb": (10, 24, 18),
        "dark_bg": (14, 26, 21),
        "dark_card": (22, 38, 31),
        "dark_ink": (246, 245, 240),
        "dark_muted": (175, 190, 181),
        "dark_accent": (134, 224, 174),
        "sub": "Студенттерге көмек · 2016 жылдан бері",
        "eyebrow": "СТУДЕНТ КЕҢЕСІ",
    },
    "pedagog": {
        "name": "Terracotta Atelier",
        "photo_dir": "pedagog",
        "title_font": "playfair",
        "bg": (250, 246, 240),          # Warm Paper
        "bg_hi": (254, 252, 248),
        "card": (255, 253, 249),
        "card2": (243, 235, 226),
        "ink": (31, 26, 23),            # Espresso
        "muted": (118, 104, 94),
        "accent": (212, 90, 34),        # Brand Terracotta
        "accent_soft": (249, 234, 226),
        "accent_ink": (255, 255, 255),
        "good": (43, 91, 75),           # Sage
        "bad": (184, 58, 46),
        "border": (228, 218, 206),
        "scrim_rgb": (26, 18, 14),
        "dark_bg": (34, 25, 21),
        "dark_card": (48, 36, 30),
        "dark_ink": (250, 245, 238),
        "dark_muted": (196, 178, 165),
        "dark_accent": (245, 140, 88),
        "sub": "Педагогтарға арналған авторлық материалдар",
        "eyebrow": "ӘДІСТЕМЕ ЖАЗБАСЫ",
    },
    "esse": {
        "name": "Swiss Teal Studio",
        "photo_dir": "esse",
        "title_font": "inter",
        "bg": (244, 247, 247),          # Alabaster
        "bg_hi": (252, 254, 254),
        "card": (255, 255, 255),
        "card2": (232, 239, 240),
        "ink": (18, 28, 30),            # Deep Slate
        "muted": (92, 110, 114),
        "accent": (12, 107, 110),       # Brand Architectural Teal
        "accent_soft": (224, 240, 240),
        "accent_ink": (255, 255, 255),
        "good": (12, 122, 96),
        "bad": (190, 60, 56),
        "border": (210, 222, 223),
        "scrim_rgb": (10, 22, 24),
        "dark_bg": (13, 30, 33),
        "dark_card": (21, 43, 47),
        "dark_ink": (244, 247, 247),
        "dark_muted": (166, 186, 189),
        "dark_accent": (88, 208, 206),
        "sub": "esseslaid.kz/order · 1 минутта бастапқы нұсқа",
        "eyebrow": "ҚОРҒАУ ЖӘНЕ МӘТІН",
    },
}

# Aliases used across carousel.py & accounts.py
THEME_ALIAS = {
    "poster": "studentswork",
    "studentswork": "studentswork",
    "studentswork.kz": "studentswork",
    "journal": "pedagog",
    "pedagog": "pedagog",
    "pedagog_mektebi": "pedagog",
    "deck": "esse",
    "esse": "esse",
    "esse.slaid.kz": "esse",
    "zine": "esse",
}


def resolve_theme_key(theme: str | None) -> str:
    t = str(theme or "studentswork").strip().lower()
    for k, v in THEME_ALIAS.items():
        if k in t:
            return v
    return "studentswork"


def get_theme(theme: str | None) -> dict:
    return dict(BRAND_THEMES[resolve_theme_key(theme)])


# ----------------------------------------------------------------- Fonts
_font_cache: dict[tuple, ImageFont.FreeTypeFont] = {}


def load_font(path: Path, size: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    key = (str(path), int(size), int(weight or 0))
    if key not in _font_cache:
        if not path.exists():
            for alt in (
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ):
                if os.path.exists(alt):
                    _font_cache[key] = ImageFont.truetype(alt, int(size))
                    return _font_cache[key]
            _font_cache[key] = ImageFont.load_default()
            return _font_cache[key]
        f = ImageFont.truetype(str(path), int(size))
        if weight is not None:
            try:
                axes = f.get_variation_axes() or []
                if len(axes) == 2 and axes[0].get("name", "").lower().startswith("opt"):
                    lo_o, hi_o = axes[0]["minimum"], axes[0]["maximum"]
                    lo_w, hi_w = axes[1]["minimum"], axes[1]["maximum"]
                    f.set_variation_by_axes([min(hi_o, max(lo_o, float(size))), min(hi_w, max(lo_w, float(weight)))])
                elif len(axes) == 1:
                    lo_w, hi_w = axes[0]["minimum"], axes[0]["maximum"]
                    f.set_variation_by_axes([min(hi_w, max(lo_w, float(weight)))])
            except Exception:
                pass
        _font_cache[key] = f
    return _font_cache[key]


def f_inter(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return load_font(INTER_FONT, size, weight)


def f_playfair(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return load_font(PLAYFAIR_FONT, size, weight)


def f_golos(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return load_font(GOLOS_FONT, size, weight)


def f_montserrat(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return load_font(MONTSERRAT_FONT, size, weight)


def f_cormorant(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return load_font(CORMORANT_FONT, size, weight)


def f_display(theme_dict: dict, size: int, weight: int = 700, text: str = "") -> ImageFont.FreeTypeFont:
    if theme_dict.get("title_font") == "playfair":
        # PlayfairDisplay lacks ₸ and uses oldstyle 'ooo' for 000 without libraqm; switch cleanly to Inter for ₸ / multi-zero figures
        if re.search(r"₸|00", str(text)):
            return f_inter(size, min(900, max(500, weight)))
        return f_playfair(size, min(900, max(500, weight)))
    if theme_dict.get("title_font") == "montserrat":
        return f_montserrat(size, min(900, max(500, weight)))
    return f_inter(size, min(900, max(500, weight)))


# ----------------------------------------------------------------- Photo Selection & Scrims
PHOTO_KEYWORDS = {
    "studentswork": [
        ("stipend_coffee.jpg", ("стипендия", "84 000", "84000", "ұтыс", "кофе", "stipend", "kaspi")),
        ("desk_late.jpg", ("түн", "түнгі", "дедлайн", "курстық", "диплом", "антиплагиат", "ертең", "үзіл", "deadline")),
        ("library_sun.jpg", ("кітап", "дерек", "мақала", "әдебиет", "scholar", "зерттеу", "эссе", "реферат", "тізім")),
        ("campus_walk.jpg", ("универ", "сессия", "рубежка", "аудитория", "қорғау", "емтихан", "топ")),
    ],
    "pedagog": [
        ("printer_desk.jpg", ("принтер", "epson", "ұтыс", "сыйлық", "басып", "қағаз", "printer")),
        ("classroom_sun.jpg", ("ашық сабақ", "сынып", "оқушы", "комиссия", "сабақ", "мектеп", "тақта")),
        ("lesson_prep.jpg", ("қмж", "ксп", "бжб", "тжб", "жоспар", "мақсат", "дескриптор", "критерий")),
        ("books_warm.jpg", ("аттестация", "портфолио", "авторлық", "мақала", "жоба", "баяндама", "зерде", "дарын")),
    ],
    "esse": [
        ("keynote_desk.jpg", ("слайд", "презентация", "gamma", "дизайн", "шаблон", "canva", "көрнекі")),
        ("defense_hall.jpg", ("қорғау", "комиссия", "диплом", "предзащита", "защита", "сөйлеу", "аудитория")),
        ("editorial_paper.jpg", ("эссе", "мақала", "антиплагиат", "түпнұсқалық", "мәтін", "реферат", "дерек")),
        ("night_focus.jpg", ("түн", "таңғы", "дедлайн", "курстық", "соңғы", "ертең", "жетекші")),
    ],
}


LAST_PICKED_PHOTO: Path | None = None  # last photo chosen by pick_photo/render_card (for rotation bookkeeping)


def pick_photo(theme: str | None, hint_text: str = "", seed_key: str = "", avoid: tuple | list | set | None = None) -> Path | None:
    """Choose the best matching curated 35mm photograph for a theme + topic.

    `avoid` holds filenames already used recently: a keyword-matched photo
    that is in `avoid` is skipped, and the deterministic fallback hash picks
    among the remaining photos, so the same 4-photo library does not show
    the same picture every other day. If everything is avoided, `avoid`
    is ignored (a photo is better than no photo)."""
    global LAST_PICKED_PHOTO
    tkey = resolve_theme_key(theme)
    folder = PHOTOS_DIR / BRAND_THEMES[tkey]["photo_dir"]
    if not folder.exists():
        LAST_PICKED_PHOTO = None
        return None
    available = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not available:
        LAST_PICKED_PHOTO = None
        return None
    avoid_set = {str(a) for a in (avoid or ())}
    pool = [p for p in available if p.name not in avoid_set] or available
    low = str(hint_text or "").lower()
    for fname, kws in PHOTO_KEYWORDS.get(tkey, []):
        if any(kw in low for kw in kws):
            cand = folder / fname
            if cand.exists() and cand.name not in avoid_set:
                LAST_PICKED_PHOTO = cand
                return cand
    idx = int(hashlib.md5((seed_key or low or tkey).encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    LAST_PICKED_PHOTO = pool[idx]
    return pool[idx]


def apply_scrim(
    im: Image.Image,
    rgb: tuple[int, int, int] = (12, 16, 15),
    top_alpha: int = 90,
    mid_alpha: int = 45,
    bot_alpha: int = 235,
    mid_y: float = 0.42,
) -> Image.Image:
    """Apply a smooth, natural photographic editorial gradient scrim (zero blocky overlays)."""
    w, h = im.size
    grad = Image.new("RGBA", (1, h), (rgb[0], rgb[1], rgb[2], 0))
    px = grad.load()
    mid_px = int(h * mid_y)
    for y in range(h):
        if y <= mid_px:
            t = y / max(1, mid_px)
            a = int(top_alpha + (mid_alpha - top_alpha) * t)
        else:
            t = (y - mid_px) / max(1, h - 1 - mid_px)
            # ease-in-out curve for seamless photo-to-ink transition
            t_ease = t * t * (3 - 2 * t)
            a = int(mid_alpha + (bot_alpha - mid_alpha) * t_ease)
        px[0, y] = (rgb[0], rgb[1], rgb[2], max(0, min(255, a)))
    overlay = grad.resize((w, h), Image.Resampling.BILINEAR)
    base = im.convert("RGBA")
    return Image.alpha_composite(base, overlay)


def make_paper_canvas(
    base_rgb: tuple[int, int, int],
    hi_rgb: tuple[int, int, int],
    seed: int,
    w: int = W,
    h: int = H,
    grain_alpha: float = 0.022,
) -> Image.Image:
    """Fast, tactile editorial paper backdrop with soft ambient light & matte film grain."""
    rnd = random.Random(seed)
    # Render soft spotlight at 1/4 scale then upscale smoothly (fast & ultra-clean)
    sw, sh = max(1, w // 4), max(1, h // 4)
    light = Image.new("L", (sw, sh), 0)
    ld = ImageDraw.Draw(light)
    cx, cy = sw * (0.28 + rnd.random() * 0.44), sh * (0.15 + rnd.random() * 0.25)
    ld.ellipse([cx - 220, cy - 220, cx + 220, cy + 220], fill=40)
    light = light.filter(ImageFilter.GaussianBlur(65)).resize((w, h), Image.Resampling.BILINEAR)
    bg = Image.composite(Image.new("RGB", (w, h), hi_rgb), Image.new("RGB", (w, h), base_rgb), light)
    noise = Image.effect_noise((w // 2, h // 2), 7).resize((w, h), Image.Resampling.BILINEAR).convert("L")
    noise_rgb = Image.merge("RGB", [noise, noise, noise])
    return Image.blend(bg, noise_rgb, grain_alpha).convert("RGBA")


def _clean_txt(s: str) -> str:
    keep = "–—«»“”‘’…№→←↘↓↑₸·"
    out = "".join(ch for ch in str(s or "") if ord(ch) < 0x2000 or ch in keep)
    out = re.sub(r"\s+", " ", out).strip(" :-–")
    if out.endswith(".") and not out.endswith("..") and not out.lower().endswith("т.б."):
        out = out[:-1].rstrip()
    return out


def wrap_lines(text: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
    clean = re.sub(r"[\[\]]", "", str(text or "")).strip()
    lines: list[str] = []
    for para in clean.split("\n"):
        words, cur = [w for w in para.split(" ") if w], ""
        for wd in words:
            cand = (cur + " " + wd).strip()
            if font.getlength(cand) <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
    return lines


def fit_text(
    text: str,
    make_font,
    max_w: float,
    max_h: float,
    start_sz: int = 86,
    min_sz: int = 34,
    line_gap: float = 1.15,
    max_lines: int = 4,
):
    clean = _clean_txt(text)
    sz = start_sz
    while sz >= min_sz:
        f = make_font(sz)
        lines = wrap_lines(clean, f, max_w)
        lh = int(sz * line_gap)
        widest = max((f.getlength(ln) for ln in lines), default=0)
        if len(lines) <= max_lines and len(lines) * lh <= max_h and widest <= max_w + 4:
            return f, lines, lh
        sz -= 4
    f = make_font(min_sz)
    lines = wrap_lines(clean, f, max_w)[:max_lines]
    return f, lines, int(min_sz * line_gap)


# ----------------------------------------------------------------- Single-Image Card Classifier
def _classify_card(text: str, kind: str = "", topic: str = "", promo_meta: dict | None = None):
    if promo_meta:
        lines = [_clean_txt(ln) for ln in str(text or "").splitlines() if _clean_txt(ln)]
        hook = lines[0] if lines else promo_meta.get("hero_sub", "")
        sub = lines[1] if len(lines) > 1 else ""
        return "promo_poster", hook[:110], [], {"sub": sub[:120], **promo_meta}

    raw_lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    bullets = []
    for ln in raw_lines:
        mb = re.match(r"^\s*(?:(\d+)[.)]|[-•✓▸])\s*(.+)", ln)
        if mb:
            c = _clean_txt(mb.group(2))
            if len(c) >= 4:
                bullets.append(c[:92])

    hook = _clean_txt(raw_lines[0]) if raw_lines else ""
    if bullets and re.match(r"^\s*(?:\d+[.)]|[-•✓▸])", raw_lines[0] if raw_lines else ""):
        hook = _clean_txt(topic or "Тексерілген тізім")
    elif len(hook) < 28 and len(raw_lines) > 1 and not bullets:
        hook = _clean_txt(raw_lines[0] + " " + raw_lines[1])

    if len(bullets) >= 2:
        return "photo_split", hook[:110], bullets[:4], {}

    full_low = f"{kind} {topic} {text}".lower()
    is_vs = bool(re.search(r"(?:күту|жоспар|ожидание|бұрын).*(?:шындық|реальность|кейін)", full_low, re.S))
    if is_vs and len(raw_lines) >= 2:
        clean_l = [_clean_txt(re.sub(r"^(?:pov|жиза|күту|шындық|ожидание|реальность)\s*[:—-]*\s*", "", x, flags=re.I)) for x in raw_lines]
        clean_l = [x for x in clean_l if len(x) >= 6]
        if len(clean_l) >= 2:
            return "photo_split", hook[:100], [], {
                "left_lbl": "Күту / Бұрын",
                "left": clean_l[0][:90],
                "right_lbl": "Шындық / Кейін",
                "right": clean_l[1][:90],
            }

    h_val = hashlib.md5((hook + kind).encode("utf-8")).digest()[0]
    if h_val % 4 == 3 and not re.search(r"мем|әзіл|өмірі|pov", full_low):
        return "editorial_card", hook[:135], [], {}
    sub = _clean_txt(raw_lines[1]) if len(raw_lines) > 1 and raw_lines[1] not in hook else ""
    return "photo_poster", hook[:125], [], {"sub": sub[:110]}


# ----------------------------------------------------------------- Render Single Card (1080x1350)
def render_card(
    text: str,
    out_dir: str | Path,
    theme: str = "studentswork",
    handle: str = "@studentswork.kz",
    kind: str = "",
    topic: str = "",
    promo_meta: dict | None = None,
    photo_path: str | Path | None = None,
    avoid: tuple | list | set | None = None,
) -> str | None:
    """Render an authentic 1080x1350 editorial photo card/poster and return image ID.
    `avoid` (photo filenames used recently) is passed to pick_photo so the
    same picture is not reused day after day; the chosen photo is recorded
    in LAST_PICKED_PHOTO."""
    mode, hook, bullets, extra = _classify_card(text, kind=kind, topic=topic, promo_meta=promo_meta)
    if len(hook) < 5 and not promo_meta:
        return None

    pal = get_theme(theme)
    h_clean = "@" + str(handle or "studentswork.kz").lstrip("@")
    seed_s = f"{hook}|{kind}|{topic}|{h_clean}"
    seed = int(hashlib.md5(seed_s.encode("utf-8")).hexdigest()[:8], 16)

    hint = f"{kind} {topic} {hook} {extra.get('photo_hint', '')}"
    chosen_photo = Path(photo_path) if photo_path else pick_photo(theme, hint_text=hint, seed_key=seed_s, avoid=avoid)
    if photo_path and chosen_photo is not None:
        global LAST_PICKED_PHOTO
        LAST_PICKED_PHOTO = chosen_photo
    if chosen_photo and not chosen_photo.exists():
        chosen_photo = None

    if mode in ("promo_poster", "photo_poster") and chosen_photo:
        raw = Image.open(chosen_photo).convert("RGB")
        photo = ImageOps.fit(raw, (W, H), method=Image.Resampling.LANCZOS)
        canvas = apply_scrim(
            photo,
            rgb=pal["scrim_rgb"],
            top_alpha=120,
            mid_alpha=95,
            bot_alpha=245,
            mid_y=0.35,
        )
        d = ImageDraw.Draw(canvas)
        white = (252, 250, 246)
        soft_white = (224, 228, 224)
        hairline = (*pal["dark_muted"],)

        if mode == "promo_poster":
            badge_txt = _clean_txt(extra.get("countdown") or "БЕЛСЕНДІ ҰТЫС")
            bf = f_inter(22, 700)
            bw = int(bf.getlength(badge_txt)) + 48
            d.rounded_rectangle([MARGIN, MARGIN, MARGIN + bw, MARGIN + 54], radius=27, fill=pal["accent"])
            d.text((MARGIN + 24, MARGIN + 27), badge_txt, font=bf, fill=pal["accent_ink"], anchor="lm")
            d.text((W - MARGIN, MARGIN + 27), h_clean, font=f_golos(24, 600), fill=white, anchor="rm")

            hero_stat = _clean_txt(extra.get("hero_stat") or "84 000 ₸")
            hero_sub = _clean_txt(extra.get("hero_sub") or "")
            stat_f, stat_lines, stat_lh = fit_text(
                hero_stat, lambda sz: f_inter(sz, 800), W - 2 * MARGIN, 200, start_sz=104, min_sz=56, max_lines=2
            )
            hook_f, hook_lines, hook_lh = fit_text(
                hook, lambda sz: f_display(pal, sz, 700, text=hook), W - 2 * MARGIN, 190, start_sz=52, min_sz=32, max_lines=3
            )
            sub_txt = _clean_txt(extra.get("sub") or "")
            cta_txt = _clean_txt(extra.get("cta") or "")
            foot_info = f"{cta_txt}  ·  {extra.get('end_str', '')} дейін".strip(" ·")

            # Bottom-up clean layout
            y = H - MARGIN - 28
            d.text((MARGIN, y), foot_info, font=f_golos(24, 500), fill=soft_white, anchor="lb")
            y -= 52
            d.line([(MARGIN, y), (W - MARGIN, y)], fill=hairline, width=1)
            y -= 28
            if sub_txt:
                sf = f_golos(28, 500)
                slines = wrap_lines(sub_txt, sf, W - 2 * MARGIN)[:2]
                y -= len(slines) * 38
                for i_s, sl in enumerate(slines):
                    d.text((MARGIN, y + i_s * 38), sl, font=sf, fill=soft_white, anchor="la")
                y -= 24
            y -= len(hook_lines) * hook_lh
            for i_h, hl in enumerate(hook_lines):
                d.text((MARGIN, y + i_h * hook_lh), hl, font=hook_f, fill=white, anchor="la")
            y -= 22
            y -= len(stat_lines) * stat_lh
            for i_st, stl in enumerate(stat_lines):
                d.text((MARGIN, y + i_st * stat_lh), stl, font=stat_f, fill=pal["dark_accent"], anchor="la")
            if hero_sub:
                y -= 36
                d.text((MARGIN, y), hero_sub, font=f_inter(22, 600), fill=soft_white, anchor="la")
        else:
            eyebrow = _clean_txt(topic or kind or pal["eyebrow"])
            if len(eyebrow) > 36:
                eyebrow = eyebrow[:35].rstrip() + "…"
            ef = f_inter(21, 700)
            ew = int(ef.getlength(eyebrow)) + 44
            d.rounded_rectangle([MARGIN, MARGIN, MARGIN + ew, MARGIN + 50], radius=25, fill=pal["accent"])
            d.text((MARGIN + 22, MARGIN + 25), eyebrow, font=ef, fill=pal["accent_ink"], anchor="lm")
            d.text((W - MARGIN, MARGIN + 25), h_clean, font=f_golos(24, 500), fill=white, anchor="rm")

            hf, hlines, hlh = fit_text(
                hook, lambda sz: f_display(pal, sz, 700, text=hook), W - 2 * MARGIN, 360, start_sz=76, min_sz=40, max_lines=4
            )
            sub_txt = _clean_txt(extra.get("sub") or pal["sub"])
            sf = f_golos(28, 500)
            slines = wrap_lines(sub_txt, sf, W - 2 * MARGIN)[:2]

            y = H - MARGIN - 24
            d.text((MARGIN, y), h_clean, font=f_golos(24, 500), fill=soft_white, anchor="lb")
            y -= 48
            d.line([(MARGIN, y), (W - MARGIN, y)], fill=hairline, width=1)
            y -= 26
            y -= len(slines) * 38
            for i_s, sl in enumerate(slines):
                d.text((MARGIN, y + i_s * 38), sl, font=sf, fill=soft_white, anchor="la")
            y -= 24
            y -= len(hlines) * hlh
            for i_h, hl in enumerate(hlines):
                d.text((MARGIN, y + i_h * hlh), hl, font=hf, fill=white, anchor="la")
            d.rectangle([MARGIN, y - 22, MARGIN + 72, y - 16], fill=pal["dark_accent"])

    elif mode == "photo_split" and chosen_photo:
        canvas = make_paper_canvas(pal["bg"], pal["bg_hi"], seed)
        top_h = 560
        raw = Image.open(chosen_photo).convert("RGB")
        photo = ImageOps.fit(raw, (W, top_h), method=Image.Resampling.LANCZOS)
        photo = apply_scrim(photo, rgb=pal["scrim_rgb"], top_alpha=110, mid_alpha=20, bot_alpha=130, mid_y=0.5)
        canvas.paste(photo, (0, 0))
        d = ImageDraw.Draw(canvas)

        # Top subtle photo header
        tag_lbl = _clean_txt(topic or kind or pal["eyebrow"])[:34]
        ef = f_inter(20, 700)
        ew = int(ef.getlength(tag_lbl)) + 40
        d.rounded_rectangle([MARGIN, 56, MARGIN + ew, 102], radius=23, fill=pal["accent"])
        d.text((MARGIN + 20, 79), tag_lbl, font=ef, fill=pal["accent_ink"], anchor="lm")
        d.text((W - MARGIN, 79), h_clean, font=f_golos(22, 600), fill=(245, 245, 242), anchor="rm")

        # Bottom paper panel
        y = top_h + 44
        hf, hlines, hlh = fit_text(
            hook, lambda sz: f_display(pal, sz, 700, text=hook), W - 2 * MARGIN, 165, start_sz=52, min_sz=30, max_lines=3
        )
        for hl in hlines:
            d.text((MARGIN, y), hl, font=hf, fill=pal["ink"], anchor="la")
            y += hlh
        y += 22

        if bullets:
            avail_h = (H - MARGIN - 48) - y
            row_h = min(132, max(92, avail_h // max(1, len(bullets))))
            for idx_b, bt in enumerate(bullets, 1):
                d.rounded_rectangle(
                    [MARGIN, y, W - MARGIN, y + row_h - 14],
                    radius=16,
                    fill=pal["card"],
                    outline=pal["border"],
                    width=1,
                )
                d.rounded_rectangle([MARGIN + 20, y + 20, MARGIN + 68, y + 60], radius=10, fill=pal["accent_soft"])
                d.text((MARGIN + 44, y + 40), f"{idx_b:02d}", font=f_inter(21, 700), fill=pal["accent"], anchor="mm")
                bf, blines, blh = fit_text(
                    bt, lambda sz: f_golos(sz, 500), W - 2 * MARGIN - 110, row_h - 28, start_sz=30, min_sz=22, max_lines=2
                )
                by = y + max(16, (row_h - 14 - len(blines) * blh) // 2)
                for bl in blines:
                    d.text((MARGIN + 88, by), bl, font=bf, fill=pal["ink"], anchor="la")
                    by += blh
                y += row_h
        else:
            # Comparison split (Күту vs Шындық)
            cw = (W - 2 * MARGIN - 24) // 2
            box_h = max(240, (H - MARGIN - 64) - y)
            for ci, (lbl, txt_b, accent_col, fill_col) in enumerate((
                (extra["left_lbl"], extra["left"], pal["bad"], pal["card2"]),
                (extra["right_lbl"], extra["right"], pal["good"], pal["card"]),
            )):
                bx = MARGIN + ci * (cw + 24)
                d.rounded_rectangle([bx, y, bx + cw, y + box_h], radius=18, fill=fill_col, outline=pal["border"], width=1)
                d.rounded_rectangle([bx + 24, y + 24, bx + 24 + int(f_inter(19, 700).getlength(lbl)) + 28, y + 58], radius=10, fill=accent_col)
                d.text((bx + 38, y + 41), lbl, font=f_inter(19, 700), fill=(255, 255, 255), anchor="lm")
                mf, mlines, mlh = fit_text(
                    txt_b, lambda sz: f_golos(sz, 500), cw - 48, box_h - 96, start_sz=32, min_sz=22, max_lines=5
                )
                my = y + 84
                for ml in mlines:
                    d.text((bx + 24, my), ml, font=mf, fill=pal["ink"], anchor="la")
                    my += mlh

        d.text((MARGIN, H - MARGIN), pal["sub"], font=f_golos(22, 500), fill=pal["muted"], anchor="lb")
        d.text((W - MARGIN, H - MARGIN), h_clean, font=f_golos(22, 600), fill=pal["accent"], anchor="rb")

    else:
        # Clean editorial paper card (or dark editorial fallback if no photo)
        canvas = make_paper_canvas(pal["bg"], pal["bg_hi"], seed)
        d = ImageDraw.Draw(canvas)
        eyebrow = _clean_txt(topic or kind or pal["eyebrow"])[:34]
        d.text((MARGIN, MARGIN + 12), eyebrow, font=f_inter(22, 600), fill=pal["accent"], anchor="la")
        d.text((W - MARGIN, MARGIN + 12), h_clean, font=f_golos(22, 500), fill=pal["muted"], anchor="ra")
        d.line([(MARGIN, MARGIN + 56), (W - MARGIN, MARGIN + 56)], fill=pal["border"], width=1)

        d.rounded_rectangle([MARGIN, 220, W - MARGIN, 1080], radius=24, fill=pal["card"], outline=pal["border"], width=1)
        d.rectangle([MARGIN + 56, 286, MARGIN + 132, 294], fill=pal["accent"])

        hf, hlines, hlh = fit_text(
            hook, lambda sz: f_display(pal, sz, 700, text=hook), W - 2 * MARGIN - 112, 620, start_sz=78, min_sz=38, max_lines=5
        )
        y = max(340, 640 - (len(hlines) * hlh) // 2)
        for hl in hlines:
            d.text((MARGIN + 56, y), hl, font=hf, fill=pal["ink"], anchor="la")
            y += hlh

        d.text((MARGIN + 56, 1012), pal["sub"], font=f_golos(24, 500), fill=pal["muted"], anchor="la")
        d.line([(MARGIN, H - MARGIN - 48), (W - MARGIN, H - MARGIN - 48)], fill=pal["border"], width=1)
        d.text((MARGIN, H - MARGIN - 12), h_clean, font=f_golos(24, 600), fill=pal["ink"], anchor="lb")
        d.text((W - MARGIN, H - MARGIN - 12), "Сақтап ал", font=f_inter(22, 600), fill=pal["accent"], anchor="rb")

    os.makedirs(out_dir, exist_ok=True)
    iid = hashlib.md5((seed_s + str(random.random())).encode("utf-8")).hexdigest()[:14]
    out_path = os.path.join(out_dir, f"{iid}.png")
    canvas.convert("RGB").save(out_path, "PNG", optimize=True)
    return iid
