"""
Pinterest-Grade Handmade Studio Carousel Renderer for Threads (1080x1350 PNG slides).

Design philosophy: real editorial craft with zero AI/cartoon clipart objects or tape stickers.
Strict 1px structural grids, generous 92px margins, 4:1-6:1 scale contrast, archival mono
metadata kickers, matte Pillow film grain, and full Kazakh Cyrillic support:
  - studentswork -> "poster"  (Acid Basalt / Gazette Vermilion / Noir Chrome: Oswald + Playfair + Inter + Mono)
  - esse         -> "deck"    (Swiss Monolith / Obsidian Blueprint: Inter tight display + Mono + 1px modular grid)
  - pedagog      -> "journal" (Atelier Editorial / Gallery Pine / Burgundy Atelier: PlayfairDisplay + Golos + Mono)
  - dousheng     -> "zine"    (Minimalist Archival Field-Note: PlayfairDisplay + Inter + IBMPlexMono)

Usage:
    python carousel.py spec.json out_dir/
or from code:
    from carousel import render_carousel
    paths = render_carousel(spec_dict, "out_dir")
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"

W, H = 1080, 1350
MARGIN = 92

INTER_FONT = FONTS / "Inter.ttf"
PLAYFAIR_FONT = FONTS / "PlayfairDisplay.ttf"
CORMORANT_FONT = FONTS / "CormorantGaramond.ttf"
OSWALD_FONT = FONTS / "Oswald.ttf"
GOLOS_FONT = FONTS / "GolosText.ttf"
MONO_FONT = FONTS / "IBMPlexMono-Medium.ttf"

# Kept as legacy aliases if external callers inspect these names
SANS_FONT = INTER_FONT
GEO_FONT = GOLOS_FONT
SERIF_FONT = PLAYFAIR_FONT
SCRIPT_FONT = PLAYFAIR_FONT

STUDIO_FONT_PATHS = (INTER_FONT, PLAYFAIR_FONT, CORMORANT_FONT, OSWALD_FONT, GOLOS_FONT, MONO_FONT)
OBJECTS = ("coffee", "laptop", "notebook", "glasses", "phone", "papers", "books", "croissant")

ISSUES: list[str] = []


def strip_trailing_dot(text: str) -> str:
    s = str(text or "").rstrip()
    if s.endswith(".") and not s.endswith("..") and not s.lower().endswith("т.б."):
        s = s[:-1].rstrip()
    return s


# ----------------------------------------------------------------- 5 Pinterest Studio Systems
PALETTES: dict[str, dict] = {
    "poster": {
        "variants": [
            {
                "name": "Acid Basalt",
                "dark": True,
                "display_font": "oswald",
                "bg": (13, 13, 15),
                "bg_hi": (26, 27, 32),
                "card": (21, 21, 25),
                "card2": (28, 28, 34),
                "ink": (244, 244, 240),
                "muted": (152, 153, 162),
                "accent": (226, 255, 50),
                "accent_soft": (42, 46, 24),
                "accent_ink": (14, 14, 16),
                "good": (110, 231, 168),
                "bad": (255, 107, 107),
                "border": (46, 47, 54),
                "grid": (26, 26, 32),
                "warm": (226, 255, 50),
                "highlight": (226, 255, 50),
                "grain": 0.032,
            },
            {
                "name": "Gazette Vermilion",
                "dark": False,
                "display_font": "playfair",
                "bg": (243, 239, 230),
                "bg_hi": (250, 247, 240),
                "card": (251, 249, 244),
                "card2": (235, 229, 218),
                "ink": (20, 20, 20),
                "muted": (110, 104, 95),
                "accent": (227, 62, 43),
                "accent_soft": (247, 226, 222),
                "accent_ink": (255, 255, 255),
                "good": (27, 107, 74),
                "bad": (196, 48, 38),
                "border": (214, 206, 194),
                "grid": (228, 221, 210),
                "warm": (227, 62, 43),
                "highlight": (252, 240, 236),
                "grain": 0.026,
            },
            {
                "name": "Noir Chrome",
                "dark": True,
                "display_font": "oswald",
                "bg": (17, 18, 20),
                "bg_hi": (30, 32, 38),
                "card": (25, 27, 31),
                "card2": (33, 36, 42),
                "ink": (245, 245, 242),
                "muted": (154, 156, 165),
                "accent": (255, 90, 54),
                "accent_soft": (54, 30, 26),
                "accent_ink": (255, 255, 255),
                "good": (94, 219, 165),
                "bad": (255, 118, 118),
                "border": (48, 51, 59),
                "grid": (28, 30, 36),
                "warm": (255, 90, 54),
                "highlight": (255, 90, 54),
                "grain": 0.030,
            },
        ],
    },
    "deck": {
        "variants": [
            {
                "name": "Swiss Monolith",
                "dark": False,
                "display_font": "inter",
                "bg": (245, 244, 240),
                "bg_hi": (252, 251, 248),
                "card": (255, 255, 255),
                "card2": (236, 236, 231),
                "ink": (17, 18, 20),
                "muted": (106, 108, 114),
                "accent": (15, 53, 255),
                "accent_soft": (228, 233, 255),
                "accent_ink": (255, 255, 255),
                "good": (20, 112, 72),
                "bad": (196, 46, 46),
                "border": (212, 212, 206),
                "grid": (226, 226, 220),
                "warm": (15, 53, 255),
                "highlight": (237, 240, 255),
                "grain": 0.022,
            },
            {
                "name": "Obsidian Blueprint",
                "dark": True,
                "display_font": "inter",
                "bg": (16, 20, 30),
                "bg_hi": (26, 33, 48),
                "card": (24, 30, 44),
                "card2": (30, 38, 56),
                "ink": (242, 244, 248),
                "muted": (148, 160, 184),
                "accent": (88, 148, 255),
                "accent_soft": (30, 45, 74),
                "accent_ink": (14, 18, 28),
                "good": (86, 214, 158),
                "bad": (255, 112, 112),
                "border": (44, 55, 78),
                "grid": (28, 36, 52),
                "warm": (88, 148, 255),
                "highlight": (88, 148, 255),
                "grain": 0.028,
            },
            {
                "name": "Forest Ink",
                "dark": False,
                "display_font": "inter",
                "bg": (242, 241, 236),
                "bg_hi": (250, 249, 245),
                "card": (255, 255, 253),
                "card2": (233, 233, 227),
                "ink": (20, 24, 22),
                "muted": (103, 112, 107),
                "accent": (29, 94, 67),
                "accent_soft": (222, 236, 229),
                "accent_ink": (255, 255, 255),
                "good": (29, 94, 67),
                "bad": (182, 54, 46),
                "border": (210, 212, 204),
                "grid": (224, 226, 219),
                "warm": (29, 94, 67),
                "highlight": (234, 242, 238),
                "grain": 0.022,
            },
        ],
    },
    "journal": {
        "variants": [
            {
                "name": "Atelier Terracotta",
                "dark": False,
                "display_font": "playfair",
                "bg": (245, 241, 235),
                "bg_hi": (252, 249, 244),
                "card": (252, 250, 246),
                "card2": (237, 231, 222),
                "ink": (30, 27, 24),
                "muted": (118, 108, 96),
                "accent": (158, 71, 42),
                "accent_soft": (244, 228, 221),
                "accent_ink": (255, 255, 255),
                "good": (43, 104, 72),
                "bad": (176, 56, 46),
                "border": (222, 214, 200),
                "grid": (234, 228, 217),
                "warm": (158, 71, 42),
                "highlight": (248, 241, 235),
                "grain": 0.025,
            },
            {
                "name": "Gallery Pine",
                "dark": False,
                "display_font": "playfair",
                "bg": (243, 242, 237),
                "bg_hi": (250, 249, 245),
                "card": (251, 250, 246),
                "card2": (234, 235, 229),
                "ink": (26, 36, 30),
                "muted": (100, 112, 104),
                "accent": (35, 75, 54),
                "accent_soft": (223, 235, 228),
                "accent_ink": (255, 255, 255),
                "good": (35, 75, 54),
                "bad": (172, 54, 48),
                "border": (212, 218, 210),
                "grid": (226, 230, 224),
                "warm": (35, 75, 54),
                "highlight": (236, 242, 238),
                "grain": 0.024,
            },
            {
                "name": "Burgundy Atelier",
                "dark": False,
                "display_font": "cormorant",
                "bg": (246, 242, 238),
                "bg_hi": (253, 250, 247),
                "card": (255, 253, 250),
                "card2": (239, 231, 228),
                "ink": (33, 23, 25),
                "muted": (122, 104, 109),
                "accent": (123, 34, 53),
                "accent_soft": (242, 224, 228),
                "accent_ink": (255, 255, 255),
                "good": (41, 102, 74),
                "bad": (168, 42, 54),
                "border": (225, 213, 216),
                "grid": (236, 228, 230),
                "warm": (123, 34, 53),
                "highlight": (247, 237, 239),
                "grain": 0.025,
            },
        ],
    },
    "zine": {
        "variants": [
            {
                "name": "Archive Warm",
                "dark": False,
                "display_font": "playfair",
                "bg": (244, 240, 232),
                "bg_hi": (252, 249, 243),
                "card": (253, 251, 247),
                "card2": (235, 229, 219),
                "ink": (25, 24, 22),
                "muted": (112, 106, 98),
                "accent": (184, 74, 48),
                "accent_soft": (245, 228, 222),
                "accent_ink": (255, 255, 255),
                "good": (38, 104, 72),
                "bad": (184, 58, 46),
                "border": (216, 209, 198),
                "grid": (228, 222, 212),
                "warm": (184, 74, 48),
                "highlight": (246, 236, 231),
                "grain": 0.026,
            },
            {
                "name": "Archive Charcoal",
                "dark": True,
                "display_font": "playfair",
                "bg": (20, 20, 22),
                "bg_hi": (32, 32, 36),
                "card": (28, 28, 31),
                "card2": (36, 36, 40),
                "ink": (242, 240, 234),
                "muted": (152, 148, 140),
                "accent": (230, 142, 92),
                "accent_soft": (56, 39, 30),
                "accent_ink": (18, 18, 20),
                "good": (110, 214, 160),
                "bad": (240, 114, 114),
                "border": (52, 52, 58),
                "grid": (34, 34, 40),
                "warm": (230, 142, 92),
                "highlight": (230, 142, 92),
                "grain": 0.030,
            },
        ],
    },
}


def resolve_design(theme: str | dict | None, handle: str = "") -> str:
    if isinstance(theme, dict):
        theme = theme.get("name") or theme.get("style") or ""
    th = f"{theme or ''} {handle or ''}".lower()
    if any(k in th for k in ("deck", "esse", "slaid")):
        return "deck"
    if any(k in th for k in ("journal", "pedagog", "mekteb", "editorial")):
        return "journal"
    if any(k in th for k in ("zine", "dousheng", "personal")):
        return "zine"
    return "poster"


def resolve_palette(design: str, palette_name: str | None = None, seed_key: str = "") -> dict:
    group = PALETTES.get(design, PALETTES["poster"])
    variants = group["variants"]
    if palette_name:
        pn = palette_name.lower().strip()
        for v in variants:
            if v["name"].lower() == pn or pn in v["name"].lower():
                return dict(v)
    idx = int(hashlib.md5((seed_key or design).encode()).hexdigest()[:8], 16) % len(variants)
    return dict(variants[idx])


def resolve_theme(theme: str | dict | None, handle: str = "") -> dict:
    if isinstance(theme, dict) and "bg" in theme and "ink" in theme:
        base = resolve_palette(resolve_design(theme, handle), seed_key=handle)
        base.update(theme)
        return base
    return resolve_palette(resolve_design(theme, handle), seed_key=str(theme or handle))


# ----------------------------------------------------------------- Studio Fonts
_font_cache: dict = {}


def _load_ttf(path: Path, size: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    key = (str(path), int(size), int(weight or 0))
    if key not in _font_cache:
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


def inter(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return _load_ttf(INTER_FONT, size, weight)


def playfair(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return _load_ttf(PLAYFAIR_FONT, size, weight)


def cormorant(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return _load_ttf(CORMORANT_FONT, size, weight)


def oswald(size: int, weight: int = 600) -> ImageFont.FreeTypeFont:
    return _load_ttf(OSWALD_FONT, size, weight)


def golos(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return _load_ttf(GOLOS_FONT, size, weight)


def mono(size: int = 20) -> ImageFont.FreeTypeFont:
    return _load_ttf(MONO_FONT, size, None)


def _display_fn(pal: dict, size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    kind = pal.get("display_font", "inter")
    if kind == "oswald":
        return oswald(size, min(700, weight))
    if kind == "playfair":
        return playfair(size, min(900, max(500, weight)))
    if kind == "cormorant":
        return cormorant(size, min(700, max(500, weight)))
    return inter(size, min(900, max(500, weight)))


# Compatibility aliases
def sans(size: int, weight: int = 600) -> ImageFont.FreeTypeFont:
    return inter(size, weight)


def geo(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return golos(size, weight)


def serif(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return playfair(size, weight)


def script(size: int) -> ImageFont.FreeTypeFont:
    return playfair(size, 600)


# ----------------------------------------------------------------- Rich Typography & Wrapping
def _tokenize_rich(text: str) -> list[tuple[str, bool]]:
    tokens: list[tuple[str, bool]] = []
    pos = 0
    for m in re.finditer(r"\[([^\]]+)\]", text or ""):
        before = (text or "")[pos:m.start()]
        for para_i, para in enumerate(before.split("\n")):
            if para_i > 0:
                tokens.append(("\n", False))
            for wd in para.split(" "):
                if wd:
                    tokens.append((wd, False))
        inner = m.group(1)
        for para_i, para in enumerate(inner.split("\n")):
            if para_i > 0:
                tokens.append(("\n", False))
            for wd in para.split(" "):
                if wd:
                    tokens.append((wd, True))
        pos = m.end()
    rest = (text or "")[pos:]
    for para_i, para in enumerate(rest.split("\n")):
        if para_i > 0:
            tokens.append(("\n", False))
        for wd in para.split(" "):
            if wd:
                tokens.append((wd, False))
    return tokens


def wrap_rich(text: str, font, max_w: float) -> list[list[tuple[str, bool]]]:
    tokens = _tokenize_rich(text)
    space_w = font.getlength(" ")
    lines: list[list[tuple[str, bool]]] = [[]]
    cur_w = 0.0
    for wd, acc in tokens:
        if wd == "\n":
            lines.append([])
            cur_w = 0.0
            continue
        ww = font.getlength(wd)
        add_w = ww if not lines[-1] else space_w + ww
        if lines[-1] and cur_w + add_w > max_w:
            lines.append([(wd, acc)])
            cur_w = ww
        else:
            lines[-1].append((wd, acc))
            cur_w += add_w
    while lines and not lines[-1]:
        lines.pop()
    return lines or [[]]


def draw_rich_lines(
    canvas: Image.Image,
    lines: list[list[tuple[str, bool]]],
    x: float,
    y: float,
    max_w: float,
    font,
    bold_font,
    ink: tuple,
    accent: tuple,
    pill_fill: tuple | None,
    pill_ink: tuple,
    line_height: int,
    align: str = "left",
    underline_accent: bool = False,
) -> int:
    d = ImageDraw.Draw(canvas)
    space_w = font.getlength(" ")
    cur_y = int(y)
    for ln in lines:
        if not ln:
            cur_y += line_height
            continue
        widths = [(bold_font if acc else font).getlength(wd) for wd, acc in ln]
        total_w = sum(widths) + space_w * max(0, len(ln) - 1)
        cur_x = x + (max_w - total_w) / 2 if align == "center" else x
        i = 0
        while i < len(ln):
            wd, acc = ln[i]
            if not acc:
                d.text((cur_x, cur_y), wd, font=font, fill=ink, anchor="la")
                cur_x += widths[i] + space_w
                i += 1
                continue
            j = i
            while j + 1 < len(ln) and ln[j + 1][1]:
                j += 1
            span_w = sum(widths[k] for k in range(i, j + 1)) + space_w * (j - i)
            ascent, descent = bold_font.getmetrics()
            px0 = int(cur_x - 6)
            px1 = int(cur_x + span_w + 6)
            py0 = int(cur_y + 1)
            py1 = int(cur_y + ascent + descent - 2)
            if underline_accent:
                d.rectangle([px0 + 4, py1 - 3, px1 - 4, py1 + 1], fill=accent)
            elif pill_fill is not None:
                d.rounded_rectangle([px0, py0, px1, py1], radius=4, fill=pill_fill)
            for k in range(i, j + 1):
                kw, _ = ln[k]
                fill_col = pill_ink if (pill_fill is not None and not underline_accent) else accent
                d.text((cur_x, cur_y), kw, font=bold_font, fill=fill_col, anchor="la")
                cur_x += widths[k] + space_w
            i = j + 1
        cur_y += line_height
    return cur_y


def wrap_plain(text: str, font, max_w: float) -> list[str]:
    clean = re.sub(r"[\[\]]", "", str(text or "")).strip()
    lines: list[str] = []
    for para in clean.split("\n"):
        words, cur = [w for w in para.split(" ") if w], ""
        for wd in words:
            t = (cur + " " + wd).strip()
            if font.getlength(t) <= max_w or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
    return lines


def fit_title(text: str, make_font, max_w: float, start: int, minimum: int, max_lines: int = 3):
    clean = re.sub(r"[\[\]]", "", str(text or "")).strip()
    size = start
    while size >= minimum:
        f = make_font(size)
        lines = wrap_plain(clean, f, max_w)
        widest = max((f.getlength(ln) for ln in lines), default=0)
        if len(lines) <= max_lines and widest <= max_w + 2:
            return size, f, lines
        size -= 4
    f = make_font(minimum)
    return minimum, f, wrap_plain(clean, f, max_w)


# ----------------------------------------------------------------- Matte Studio Paper & Film Grain
def make_textured_bg(base_rgb: tuple, hi_rgb: tuple, seed: int, grain_alpha: float = 0.026) -> Image.Image:
    rnd = random.Random(seed)
    bg = Image.new("RGB", (W, H), base_rgb)
    light = Image.new("L", (W, H), 0)
    ld = ImageDraw.Draw(light)
    cx, cy = W * (0.28 + rnd.random() * 0.44), H * (0.18 + rnd.random() * 0.25)
    ld.ellipse([cx - 880, cy - 880, cx + 880, cy + 880], fill=32)
    light = light.filter(ImageFilter.GaussianBlur(260))
    bg = Image.composite(Image.new("RGB", (W, H), hi_rgb), bg, light)
    noise = Image.effect_noise((W, H), 8).convert("L")
    noise = Image.merge("RGB", [noise, noise, noise])
    return Image.blend(bg, noise, grain_alpha).convert("RGBA")


def draw_registration_marks(canvas: Image.Image, rule_col: tuple, margin: int = MARGIN):
    d = ImageDraw.Draw(canvas)
    for cx, cy, dx, dy in ((margin, margin, 1, 1), (W - margin, margin, -1, 1), (margin, H - margin, 1, -1), (W - margin, H - margin, -1, -1)):
        d.line([(cx, cy), (cx + 22 * dx, cy)], fill=rule_col, width=1)
        d.line([(cx, cy), (cx, cy + 22 * dy)], fill=rule_col, width=1)


def draw_blueprint_grid(canvas: Image.Image, grid_col: tuple, margin: int = MARGIN, marks: bool = True):
    d = ImageDraw.Draw(canvas)
    step = 90
    for x in range(margin, W - margin + 1, step):
        d.line([(x, margin + 56), (x, H - margin - 56)], fill=grid_col, width=1)
    for y in range(margin + 56, H - margin - 55, step):
        d.line([(margin, y), (W - margin, y)], fill=grid_col, width=1)
    if marks:
        draw_registration_marks(canvas, grid_col, margin)


# ----------------------------------------------------------------- Spec normalization & lint
def _norm_slide(sl: dict, idx: int, total: int) -> dict:
    out = dict(sl)
    if not out.get("title"):
        parts = [str(out.get(k, "")).strip() for k in ("script", "faded", "bold") if str(out.get(k, "")).strip()]
        if parts:
            if len(parts) >= 2 and re.fullmatch(r"\d{1,2}", parts[1]):
                out.setdefault("num", parts[1].zfill(2))
                out["title"] = f"{parts[0]} [{parts[2]}]" if len(parts) > 2 else parts[0]
            else:
                out["title"] = " ".join(parts[:-1] + [f"[{parts[-1]}]"]) if len(parts) > 1 else parts[0]
    if not out.get("kicker") and out.get("faded") and not re.fullmatch(r"\d{1,2}", str(out["faded"]).strip()):
        out["kicker"] = str(out["faded"]).strip()
    if not out.get("num") and idx > 0 and idx < total - 1:
        out["num"] = f"{idx:02d}"
    for key in ("title", "subtitle", "kicker", "caption", "body"):
        if isinstance(out.get(key), str):
            out[key] = strip_trailing_dot(out[key])
    if isinstance(out.get("title"), str):
        for ua, rep in (("→", "->"), ("←", "<-"), ("↘", "->"), ("↓", ""), ("↑", "")):
            out["title"] = out["title"].replace(ua, rep)
        out["title"] = re.sub(r"\s{2,}", " ", out["title"]).strip()
    if isinstance(out.get("bullets"), list):
        out["bullets"] = [strip_trailing_dot(b) for b in out["bullets"] if str(b).strip()]
    if isinstance(out.get("compare"), dict):
        out["compare"] = {k: strip_trailing_dot(v) for k, v in out["compare"].items()}
    if isinstance(out.get("stat"), dict):
        st = dict(out["stat"])
        for sk in ("value", "num", "label"):
            if sk in st:
                st[sk] = strip_trailing_dot(st[sk])
        out["stat"] = st
    if isinstance(out.get("quote"), (dict, str)):
        if isinstance(out["quote"], dict):
            out["quote"] = {k: strip_trailing_dot(v) for k, v in out["quote"].items()}
        else:
            out["quote"] = strip_trailing_dot(out["quote"])
    if isinstance(out.get("proof"), dict):
        out["proof"] = {k: strip_trailing_dot(v) for k, v in out["proof"].items()}
    return out


def check_glyphs(text: str):
    from fontTools.ttLib import TTFont
    missing = set()
    oswald_arrows = {"→", "←", "↓", "↑", "↘"}
    for fpath in STUDIO_FONT_PATHS:
        if not fpath.exists():
            continue
        cmap = TTFont(str(fpath)).getBestCmap()
        miss = {c for c in text if not c.isspace() and ord(c) not in cmap}
        if fpath.name == "Oswald.ttf":
            miss -= oswald_arrows
        missing |= miss
    if missing:
        raise ValueError(f"glyphs missing in fonts: {''.join(sorted(missing))}")


def lint_spec(spec: dict) -> list[str]:
    out, slides = [], spec.get("slides") or []
    if not 5 <= len(slides) <= 7:
        out.append(f"need 5-7 slides, got {len(slides)}")
    if slides and slides[0].get("kind") != "cover":
        out.append("first slide must be kind=cover")
    if slides and slides[-1].get("kind") != "cta":
        out.append("last slide must be kind=cta")
    for i, raw in enumerate(slides, 1):
        sl = _norm_slide(raw, i - 1, len(slides))
        title = str(sl.get("title") or "").strip()
        if not title:
            out.append(f"slide {i}: missing title")
        if len(title.split()) > 10:
            out.append(f"slide {i}: title over 10 words")
        body = str(sl.get("body") or "")
        bullets = sl.get("bullets") or []
        cmp = sl.get("compare") or {}
        st = sl.get("stat") or {}
        qt = sl.get("quote") or {}
        pf = sl.get("proof") or {}
        if len(body.split()) > 45:
            out.append(f"slide {i}: body over 45 words")
        if 1 < i < len(slides) and not body and not bullets and not cmp and not st and not qt and not pf:
            out.append(f"slide {i}: value slide without content (body/bullets/compare/stat/quote/proof)")
        txt = " ".join([
            title, body, str(sl.get("caption", "")), " ".join(bullets),
            str(st.get("label", "")) if isinstance(st, dict) else "",
            str(qt.get("text", "")) if isinstance(qt, dict) else str(qt or ""),
            " ".join(str(v) for v in pf.values()) if isinstance(pf, dict) else "",
        ])
        letters = [c for c in txt if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) > 0.45 * len(letters) and len(letters) > 10:
            out.append(f"slide {i}: too many capitals")
    return out


# ----------------------------------------------------------------- Clean Editorial Primitives
def _draw_vector_arrow(d: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple, width: int = 3):
    half = size // 2
    d.line([(cx - half, cy), (cx + half - 2, cy)], fill=color, width=width)
    d.line([(cx + 2, cy - half + 3), (cx + half, cy), (cx + 2, cy + half - 3)], fill=color, width=width)


def _draw_title_highlighted(
    canvas: Image.Image,
    title: str,
    make_font,
    x: float,
    y: float,
    max_w: float,
    start_size: int,
    min_size: int,
    ink: tuple,
    accent: tuple,
    accent_ink: tuple,
    highlight_bg: tuple | None = None,
    align: str = "left",
    max_lines: int = 3,
    line_gap: float = 1.14,
) -> int:
    clean = re.sub(r"[\[\]]", "", str(title or "")).strip()
    size = start_size
    chosen_lines = wrap_rich(title, make_font(start_size), max_w)
    while size >= min_size:
        f = make_font(size)
        plain_lines = wrap_plain(clean, f, max_w)
        rich_lines = wrap_rich(title, f, max_w)
        widest = max((f.getlength(ln) for ln in plain_lines), default=0)
        if len(rich_lines) <= max_lines and len(plain_lines) <= max_lines and widest <= max_w + 4:
            chosen_lines = rich_lines
            break
        size -= 4
    f = make_font(size)
    lh = int(size * line_gap)
    underline = highlight_bg is None
    return draw_rich_lines(
        canvas, chosen_lines, x, y, max_w, f, f,
        ink, accent, highlight_bg, accent_ink, lh, align=align, underline_accent=underline,
    )


# Each account gets its own quiet frame. Before: all three accounts shared the same mono «[ 01 / 05 ] KICKER  @HANDLE»
# header, 1px underline, registration corner marks, a progress rule and «КЕЛЕСІ →» on every slide, which made
# the three feeds look like one template. Threads already shows the swipe affordance, so no «next» label at all.
CHROME = {
    "poster":  {"header": "handle",  "footer": "folio_right",  "marks": False, "rule": False},
    "deck":    {"header": "number",  "footer": "none",         "marks": False, "rule": True},
    "journal": {"header": "none",    "footer": "folio_center", "marks": False, "rule": False},
    "zine":    {"header": "handle",  "footer": "none",         "marks": False, "rule": False},
}


def _chrome(design: str) -> dict:
    return CHROME.get(design, CHROME["poster"])


def _draw_frame_header(d: ImageDraw.ImageDraw, pal: dict, design: str, idx: int, total: int, handle: str):
    ch = _chrome(design)
    if ch["header"] == "handle" and handle:
        d.text((MARGIN, MARGIN + 18), "@" + handle.lstrip("@"), font=golos(24, 500), fill=pal["muted"], anchor="la")
    elif ch["header"] == "number":
        d.text((MARGIN, MARGIN + 18), f"{idx + 1}/{total}", font=inter(22, 600), fill=pal["muted"], anchor="la")
    if ch["rule"]:
        d.line([(MARGIN, MARGIN + 58), (W - MARGIN, MARGIN + 58)], fill=pal["border"], width=1)


def _draw_frame_footer(d: ImageDraw.ImageDraw, pal: dict, design: str, idx: int, total: int, caption: str, handle: str, is_cta: bool):
    ch = _chrome(design)
    cap = strip_trailing_dot(caption or "")
    if len(cap) > 48:
        cap = cap[:47].rstrip() + "…"
    y = H - MARGIN - 32
    if cap:
        d.text((MARGIN, y), cap, font=golos(24, 500), fill=pal["muted"], anchor="lm")
    if is_cta:
        if ch["header"] != "handle" and handle:
            d.text((W - MARGIN, y), "@" + handle.lstrip("@"), font=golos(24, 500), fill=pal["muted"], anchor="rm")
        return
    if ch["footer"] == "folio_right":
        d.text((W - MARGIN, y), f"{idx + 1}/{total}", font=_display_fn(pal, 28, 600), fill=pal["muted"], anchor="rm")
    elif ch["footer"] == "folio_center":
        d.text((W // 2, y), f"— {idx + 1} —", font=_display_fn(pal, 26, 500), fill=pal["muted"], anchor="mm")


def _draw_studio_header(d: ImageDraw.ImageDraw, pal: dict, idx: int, total: int, kicker: str, handle: str, topic: str):
    """Crisp archival top rule with slide fraction, kicker, and handle/topic."""
    left = f"[ {idx + 1:02d} / {total:02d} ]"
    tag = (kicker or topic or "FIELD NOTE").upper()
    if len(tag) > 34:
        tag = tag[:33].rstrip() + "…"
    d.text((MARGIN, MARGIN + 18), left, font=mono(21), fill=pal["accent"], anchor="la")
    lw = mono(21).getlength(left)
    d.text((MARGIN + lw + 22, MARGIN + 18), tag, font=mono(20), fill=pal["muted"], anchor="la")
    h_txt = ("@" + handle.lstrip("@")).upper() if handle else ""
    d.text((W - MARGIN, MARGIN + 18), h_txt, font=mono(20), fill=pal["muted"], anchor="ra")
    d.line([(MARGIN, MARGIN + 58), (W - MARGIN, MARGIN + 58)], fill=pal["border"], width=1)


def _draw_studio_footer(d: ImageDraw.ImageDraw, pal: dict, idx: int, total: int, caption: str, is_cta: bool = False):
    """Restrained 1px bottom folio bar + minimal linear progress rule."""
    foot_y = H - MARGIN - 42
    d.line([(MARGIN, foot_y - 16), (W - MARGIN, foot_y - 16)], fill=pal["border"], width=1)
    cap = strip_trailing_dot(caption or "")
    if len(cap) > 48:
        cap = cap[:47].rstrip() + "…"
    d.text((MARGIN, foot_y + 10), cap, font=golos(24, 500), fill=pal["muted"], anchor="lm")
    bar_w = 140
    bx0 = W - MARGIN - bar_w - (112 if not is_cta else 132)
    by = foot_y + 10
    d.line([(bx0, by), (bx0 + bar_w, by)], fill=pal["border"], width=2)
    fill_w = max(14, int(bar_w * (idx + 1) / max(1, total)))
    d.line([(bx0, by), (bx0 + fill_w, by)], fill=pal["accent"], width=3)
    lbl = "САҚТАП АЛ ↘" if is_cta else "КЕЛЕСІ →"
    d.text((W - MARGIN, by), lbl, font=mono(19), fill=pal["accent"], anchor="rm")


def _draw_compare_block(
    canvas: Image.Image,
    cmp: dict,
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    pal: dict,
    design: str,
) -> int:
    d = ImageDraw.Draw(canvas)
    bad_lbl = strip_trailing_dot(cmp.get("bad_label") or "Бұлай жасама")
    good_lbl = strip_trailing_dot(cmp.get("good_label") or "Былай дұрыс")
    bad_txt = strip_trailing_dot(cmp.get("bad") or "")
    good_txt = strip_trailing_dot(cmp.get("good") or "")

    # Side-by-side Swiss audit ledger for poster & deck when texts fit comfortably
    if design in ("deck", "poster") and len(bad_txt) <= 135 and len(good_txt) <= 135:
        cw = w // 2
        pad = 30
        bf = golos(30, 500)
        bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
        bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        if max(len(bl_bad), len(bl_good)) > 6:
            bf = golos(26, 500)
            bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
            bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        lh = int(bf.size * 1.42)
        hdr_h = 64
        body_h = max(300, max(len(bl_bad), len(bl_good)) * lh + 84)
        tot_h = min(bottom_limit - y, hdr_h + body_h)
        d.rectangle([x, y, x + w, y + tot_h], fill=pal["card"], outline=pal["border"], width=2)
        d.rectangle([x, y, x + cw, y + hdr_h], fill=pal["card2"])
        d.rectangle([x + cw, y, x + w, y + hdr_h], fill=pal["accent_soft"])
        d.line([(x, y + hdr_h), (x + w, y + hdr_h)], fill=pal["border"], width=2)
        d.line([(x + cw, y), (x + cw, y + tot_h)], fill=pal["border"], width=2)
        d.line([(x, y), (x + cw, y)], fill=pal["bad"], width=4)
        d.line([(x + cw, y), (x + w, y)], fill=pal["good"], width=4)
        d.text((x + pad, y + hdr_h // 2), f"—  {bad_lbl.upper()}", font=mono(19), fill=pal["bad"], anchor="lm")
        d.text((x + cw + pad, y + hdr_h // 2), f"+  {good_lbl.upper()}", font=mono(19), fill=pal["good"], anchor="lm")
        draw_rich_lines(
            canvas, bl_bad, x + pad, y + hdr_h + 32, cw - pad * 2, bf, golos(bf.size, 700),
            pal["muted"], pal["bad"], None, pal["ink"], lh, align="left",
        )
        draw_rich_lines(
            canvas, bl_good, x + cw + pad, y + hdr_h + 32, cw - pad * 2, bf, golos(bf.size, 700),
            pal["ink"], pal["good"], None, pal["ink"], lh, align="left",
        )
        return y + tot_h

    # Stacked editorial comparison plates
    cur_y = y
    pad = 32
    for lbl, txt, rule_col, bg_col, txt_col in (
        (bad_lbl, bad_txt, pal["bad"], pal["card2"], pal["muted"]),
        (good_lbl, good_txt, pal["good"], pal["card"], pal["ink"]),
    ):
        if not txt:
            continue
        bf = golos(30, 500)
        lines = wrap_rich(txt, bf, w - pad * 2 - 20)
        if len(lines) > 4:
            bf = golos(26, 500)
            lines = wrap_rich(txt, bf, w - pad * 2 - 20)
        lh = int(bf.size * 1.40)
        bh = 62 + len(lines) * lh + 26
        d.rectangle([x, cur_y, x + w, cur_y + bh], fill=bg_col, outline=pal["border"], width=1)
        d.rectangle([x, cur_y, x + 6, cur_y + bh], fill=rule_col)
        d.text((x + pad, cur_y + 22), lbl.upper(), font=mono(19), fill=rule_col, anchor="la")
        draw_rich_lines(
            canvas, lines, x + pad, cur_y + 58, w - pad * 2 - 20, bf, golos(bf.size, 700),
            txt_col, rule_col, None, pal["ink"], lh, align="left", underline_accent=True,
        )
        cur_y += bh + 22
    if cur_y > bottom_limit:
        ISSUES.append("compare block overflow")
    return cur_y


def _draw_proof_block(
    canvas: Image.Image,
    proof: dict,
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    pal: dict,
    design: str,
) -> int:
    """Render an editorial Before -> After proof breakdown with an optional top metric readout."""
    d = ImageDraw.Draw(canvas)
    before_lbl = strip_trailing_dot(proof.get("before_label") or "Бұрын")
    after_lbl = strip_trailing_dot(proof.get("after_label") or "Кейін")
    before_txt = strip_trailing_dot(proof.get("before") or "")
    after_txt = strip_trailing_dot(proof.get("after") or "")
    metric = strip_trailing_dot(proof.get("metric") or "")

    cur_y = y
    if metric:
        mh = 88
        d.rectangle([x, cur_y, x + w, cur_y + mh], fill=pal["accent_soft"], outline=pal["border"], width=1)
        d.rectangle([x, cur_y, x + 8, cur_y + mh], fill=pal["accent"])
        d.text((x + 28, cur_y + mh // 2), "НАҚТЫ КЕЙС", font=mono(18), fill=pal["accent"], anchor="lm")
        mf_sz = 34
        while mf_sz > 22 and inter(mf_sz, 700).getlength(metric) > w - 250:
            mf_sz -= 2
        d.text((x + w - 28, cur_y + mh // 2), metric, font=inter(mf_sz, 700), fill=pal["ink"], anchor="rm")
        cur_y += mh + 22

    pad = 30
    bf = golos(28, 500)
    b_lines, a_lines = [], []
    for sz in (30, 28, 26, 24):
        bf = golos(sz, 500)
        b_lines = wrap_rich(before_txt, bf, w - pad * 2 - 20) if before_txt else []
        a_lines = wrap_rich(after_txt, bf, w - pad * 2 - 20) if after_txt else []
        lh = int(sz * 1.38)
        est_h = (58 + len(b_lines) * lh + 26 if b_lines else 0) + (58 + len(a_lines) * lh + 26 if a_lines else 0) + 34
        if cur_y + est_h <= bottom_limit or sz == 24:
            break
    lh = int(bf.size * 1.38)

    if b_lines:
        bh = 58 + len(b_lines) * lh + 24
        d.rectangle([x, cur_y, x + w, cur_y + bh], fill=pal["card2"], outline=pal["border"], width=1)
        d.rectangle([x, cur_y, x + 6, cur_y + bh], fill=pal["bad"])
        d.text((x + pad, cur_y + 20), f"—  {before_lbl.upper()}", font=mono(18), fill=pal["bad"], anchor="la")
        draw_rich_lines(
            canvas, b_lines, x + pad, cur_y + 52, w - pad * 2 - 20, bf, golos(bf.size, 700),
            pal["muted"], pal["bad"], None, pal["ink"], lh, align="left",
        )
        cur_y += bh + 14

    if b_lines and a_lines:
        cx_mid = x + w // 2
        d.text((cx_mid, cur_y + 12), "↓   НӘТИЖЕ   ↓", font=mono(17), fill=pal["accent"], anchor="mm")
        cur_y += 36

    if a_lines:
        ah = 58 + len(a_lines) * lh + 26
        d.rectangle([x, cur_y, x + w, cur_y + ah], fill=pal["card"], outline=pal["good"], width=2)
        d.rectangle([x, cur_y, x + 8, cur_y + ah], fill=pal["good"])
        d.text((x + pad, cur_y + 20), f"+  {after_lbl.upper()}", font=mono(18), fill=pal["good"], anchor="la")
        draw_rich_lines(
            canvas, a_lines, x + pad, cur_y + 52, w - pad * 2 - 20, bf, golos(bf.size, 700),
            pal["ink"], pal["good"], None, pal["ink"], lh, align="left", underline_accent=True,
        )
        cur_y += ah

    if cur_y > bottom_limit:
        ISSUES.append("proof block overflow")
    return cur_y


def _draw_bullets_block(
    canvas: Image.Image,
    bullets: list[str],
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    pal: dict,
    style: str = "ledger",
) -> int:
    d = ImageDraw.Draw(canvas)
    items = [strip_trailing_dot(b) for b in bullets[:5] if str(b).strip()]
    if not items:
        return y

    # Strict 2x2 hairline Bento grid for 4 short bullets
    if style == "bento" and len(items) == 4 and max(len(it) for it in items) <= 85:
        gap = 18
        cw = (w - gap) // 2
        bf = golos(28, 500)
        lh = int(28 * 1.38)
        wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        if max(len(wl) for wl in wrapped) > 5:
            bf = golos(25, 500)
            lh = int(25 * 1.38)
            wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        r1h = max(180, max(len(wrapped[0]), len(wrapped[1])) * lh + 104)
        r2h = max(180, max(len(wrapped[2]), len(wrapped[3])) * lh + 104)
        if y + r1h + gap + r2h <= bottom_limit:
            coords = [
                (x, y, cw, r1h),
                (x + cw + gap, y, cw, r1h),
                (x, y + r1h + gap, cw, r2h),
                (x + cw + gap, y + r1h + gap, cw, r2h),
            ]
            for idx_b, ((bx, by, bw, bh), wlines) in enumerate(zip(coords, wrapped)):
                d.rectangle([bx, by, bx + bw, by + bh], fill=pal["card"], outline=pal["border"], width=1)
                d.text((bx + 26, by + 24), f"0{idx_b + 1}", font=mono(21), fill=pal["accent"], anchor="la")
                d.line([(bx + 26, by + 62), (bx + bw - 26, by + 62)], fill=pal["border"], width=1)
                draw_rich_lines(
                    canvas, wlines, bx + 26, by + 80, bw - 52, bf, golos(bf.size, 700),
                    pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
                )
            return y + r1h + gap + r2h

    # Architectural ruled index rows
    avail = bottom_limit - y
    font_size = 32 if len(items) <= 3 else 29
    while font_size >= 24:
        bf = golos(font_size, 500)
        lh = int(font_size * 1.38)
        wrapped = [wrap_rich(it, bf, w - 92) for it in items]
        heights = [max(78, len(wl) * lh + 34) for wl in wrapped]
        if sum(heights) + 12 * max(0, len(items) - 1) <= avail or font_size == 24:
            break
        font_size -= 2

    cur_y = y
    for i, (wl, row_h) in enumerate(zip(wrapped, heights)):
        d.line([(x, cur_y), (x + w, cur_y)], fill=pal["border"], width=1)
        d.text((x, cur_y + 20), f"0{i + 1}", font=mono(22), fill=pal["accent"], anchor="la")
        draw_rich_lines(
            canvas, wl, x + 76, cur_y + 18, w - 84, bf, golos(font_size, 700),
            pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
        )
        cur_y += row_h + 10
    d.line([(x, cur_y), (x + w, cur_y)], fill=pal["border"], width=1)
    if cur_y > bottom_limit:
        ISSUES.append("bullets overflow bottom")
    return cur_y


def _draw_stat_block(canvas: Image.Image, stat: dict, x: int, y: int, w: int, pal: dict) -> int:
    d = ImageDraw.Draw(canvas)
    val = str(stat.get("value") or stat.get("num") or "").strip()
    lbl = strip_trailing_dot(stat.get("label") or "")
    v_size = 112 if len(val) <= 7 else (86 if len(val) <= 11 else 68)
    vf = _display_fn(pal, v_size, 700)
    lf = golos(29, 500)
    llines = wrap_plain(lbl, lf, w - 72)
    lh = int(29 * 1.38)
    ascent, descent = vf.getmetrics()
    vh = ascent + descent
    box_h = 46 + vh + 24 + max(1, len(llines)) * lh + 34
    d.rectangle([x, y, x + w, y + box_h], fill=pal["card"], outline=pal["border"], width=1)
    d.rectangle([x, y, x + w, y + 6], fill=pal["accent"])
    d.text((x + 36, y + 34), val, font=vf, fill=pal["accent"], anchor="la")
    ly = y + 34 + vh + 20
    d.line([(x + 36, ly - 10), (x + w - 36, ly - 10)], fill=pal["border"], width=1)
    for ln in llines:
        d.text((x + 36, ly), ln, font=lf, fill=pal["ink"], anchor="la")
        ly += lh
    return y + box_h


def _draw_quote_block(canvas: Image.Image, quote: dict | str, x: int, y: int, w: int, pal: dict) -> int:
    d = ImageDraw.Draw(canvas)
    qtxt = strip_trailing_dot(quote.get("text", "") if isinstance(quote, dict) else quote)
    qauth = strip_trailing_dot(quote.get("author", "") if isinstance(quote, dict) else "")
    qf = playfair(42, 600)
    qlines = wrap_rich(qtxt, qf, w - 84)
    if len(qlines) > 6:
        qf = playfair(35, 600)
        qlines = wrap_rich(qtxt, qf, w - 84)
    lh = int(qf.size * 1.35)
    body_h = len(qlines) * lh
    box_h = 96 + body_h + (56 if qauth else 28)
    d.rectangle([x, y, x + w, y + box_h], fill=pal["card"], outline=pal["border"], width=1)
    d.rectangle([x, y, x + 6, y + box_h], fill=pal["accent"])
    d.text((x + 36, y + 26), "“", font=playfair(68, 700), fill=pal["accent"], anchor="la")
    q_bot = draw_rich_lines(
        canvas, qlines, x + 44, y + 88, w - 84, qf, playfair(qf.size, 800),
        pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
    )
    if qauth:
        d.text((x + 44, q_bot + 16), f"—  {qauth.upper()}", font=mono(19), fill=pal["muted"], anchor="la")
    return y + box_h


def _draw_body_plate(
    canvas: Image.Image,
    body: str,
    x: int,
    y: int,
    w: int,
    bottom_lim: int,
    pal: dict,
    boxed: bool = True,
) -> int:
    d = ImageDraw.Draw(canvas)
    size = 36
    pad = 40 if boxed else 0
    while size >= 26:
        bf = golos(size, 400)
        blines = wrap_rich(body, bf, w - pad * 2)
        lh = int(size * 1.48)
        card_h = max(210, len(blines) * lh + pad * 2)
        if y + card_h <= bottom_lim - 20 or size == 26:
            break
        size -= 2
    if boxed:
        d.rectangle([x, y, x + w, y + card_h], fill=pal["card"], outline=pal["border"], width=1)
        d.rectangle([x, y, x + 6, y + card_h], fill=pal["accent"])
    draw_rich_lines(
        canvas, blines, x + pad, y + (pad if boxed else 8), w - pad * 2, bf, golos(size, 700),
        pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
    )
    return y + (card_h if boxed else len(blines) * lh + 20)


# ----------------------------------------------------------------- Content Slide Renderer
def _render_content_slide(
    canvas: Image.Image,
    sl: dict,
    idx: int,
    total: int,
    pal: dict,
    design: str,
    rnd: random.Random,
):
    d = ImageDraw.Draw(canvas)
    inner_w = W - 2 * MARGIN
    num = sl.get("num") or f"{idx:02d}"

    wm_w = 0
    if design == "deck":                                    # numbered modules belong to the deck look only
        wm_font = _display_fn(pal, 116, 700)
        wm_w = int(wm_font.getlength(num)) + 36
        d.text((W - MARGIN, MARGIN + 80), num, font=wm_font, fill=pal["border"], anchor="ra")
    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "",
        lambda s: _display_fn(pal, s, 700),
        MARGIN, MARGIN + 124, inner_w - max(150, wm_w),
        74, 42, pal["ink"], pal["accent"], pal["accent_ink"],
        highlight_bg=None, align="left", max_lines=3, line_gap=1.12,
    )
    hair_y = max(t_bot + 26, MARGIN + 216)
    if design == "deck":
        d.line([(MARGIN, hair_y), (W - MARGIN, hair_y)], fill=pal["border"], width=1)
    body_y = hair_y + 30
    bottom_lim = H - MARGIN - 86

    # Measure the body block on a scratch copy, then move it down by part of the free space so a short
    # slide does not leave the lower half empty (the «huge whitespace» seen on live slides).
    n_issues = len(ISSUES)
    probe = canvas.copy()
    probe_bot = _draw_content_body(probe, sl, idx, pal, design, random.Random(0), body_y, inner_w, bottom_lim)
    del ISSUES[n_issues:]
    free = bottom_lim - (probe_bot or bottom_lim)
    shift = int(free * 0.40) if free > 180 else 0
    _draw_content_body(canvas, sl, idx, pal, design, rnd, body_y + shift, inner_w, bottom_lim)


def _draw_content_body(canvas, sl, idx, pal, design, rnd, body_y, inner_w, bottom_lim):
    """Draws the slide's main block at body_y and returns its bottom y."""
    if sl.get("compare"):
        return _draw_compare_block(canvas, sl["compare"], MARGIN, body_y, inner_w, bottom_lim, pal, design)
    elif sl.get("proof"):
        return _draw_proof_block(canvas, sl["proof"], MARGIN, body_y, inner_w, bottom_lim, pal, design)
    elif sl.get("bullets"):
        b_style = "bento" if (design in ("deck", "poster") and len(sl["bullets"]) == 4 and rnd.random() < 0.55) else "ledger"
        return _draw_bullets_block(canvas, sl["bullets"], MARGIN, body_y, inner_w, bottom_lim, pal, style=b_style)
    elif sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], MARGIN, body_y, inner_w, pal)
        if sl.get("stat") and q_bot + 240 < bottom_lim:
            return _draw_stat_block(canvas, sl["stat"], MARGIN, q_bot + 28, inner_w, pal)
        return q_bot
    elif sl.get("stat") and not sl.get("body"):
        return _draw_stat_block(canvas, sl["stat"], MARGIN, body_y, inner_w, pal)
    else:
        body = sl.get("body") or ""
        reserve_stat = 300 if sl.get("stat") else 0
        c_bot = _draw_body_plate(canvas, body, MARGIN, body_y, inner_w, bottom_lim - reserve_stat, pal, boxed=(idx % 2 == 1))
        if sl.get("stat") and c_bot + 240 < bottom_lim:
            return _draw_stat_block(canvas, sl["stat"], MARGIN, c_bot + 28, inner_w, pal)
        return c_bot


# ----------------------------------------------------------------- Cover & CTA Engines
def _render_cover(
    canvas: Image.Image,
    sl: dict,
    topic: str,
    total: int,
    pal: dict,
    design: str,
    rnd: random.Random,
):
    d = ImageDraw.Draw(canvas)
    inner_w = W - 2 * MARGIN
    title = sl.get("title") or ""
    sub = sl.get("subtitle") or ""
    mode = rnd.choice(("architectural", "split_plate", "broadside"))

    if mode == "split_plate":
        # Top editorial plate + generous bottom subhead panel
        plate_bot = 850
        d.rectangle([MARGIN, MARGIN + 88, W - MARGIN, plate_bot], fill=pal["card"], outline=pal["border"], width=1)
        d.rectangle([MARGIN, MARGIN + 88, W - MARGIN, MARGIN + 96], fill=pal["accent"])
        issue_tag = (sl.get("kicker") or topic or "").upper()
        d.text((MARGIN + 44, MARGIN + 136), issue_tag, font=mono(21), fill=pal["accent"], anchor="la")
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: _display_fn(pal, s, 800),
            MARGIN + 44, MARGIN + 206, inner_w - 88,
            98, 52, pal["ink"], pal["accent"], pal["accent_ink"],
            highlight_bg=pal["accent"] if design == "poster" and pal["dark"] else None,
            align="left", max_lines=4, line_gap=1.10,
        )
        d.line([(MARGIN + 44, min(t_bot + 30, plate_bot - 90)), (W - MARGIN - 44, min(t_bot + 30, plate_bot - 90))], fill=pal["border"], width=1)
        if sub:
            sf = golos(32, 400)
            slines = wrap_rich(sub, sf, inner_w)
            draw_rich_lines(
                canvas, slines, MARGIN, plate_bot + 44, inner_w, sf, golos(32, 700),
                pal["ink"], pal["accent"], None, pal["ink"], int(32 * 1.44), align="left",
            )
    elif mode == "broadside":
        # Oversized poster headline framed cleanly with vertical accent beam
        d.text((MARGIN, MARGIN + 126), (sl.get("kicker") or topic or "").upper(), font=mono(22), fill=pal["accent"], anchor="la")
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: _display_fn(pal, s, 800),
            MARGIN, MARGIN + 188, inner_w,
            106, 54, pal["ink"], pal["accent"], pal["accent_ink"],
            highlight_bg=pal["accent"] if pal["dark"] else None,
            align="left", max_lines=4, line_gap=1.08,
        )
        d.rectangle([MARGIN, t_bot + 34, MARGIN + 132, t_bot + 42], fill=pal["accent"])
        if sub:
            d.rectangle([MARGIN, t_bot + 86, W - MARGIN, min(t_bot + 310, H - MARGIN - 110)], fill=pal["card"], outline=pal["border"], width=1)
            sf = golos(32, 400)
            slines = wrap_rich(sub, sf, inner_w - 72)
            draw_rich_lines(
                canvas, slines, MARGIN + 36, t_bot + 122, inner_w - 72, sf, golos(32, 700),
                pal["ink"], pal["accent"], None, pal["ink"], int(32 * 1.42), align="left",
            )
    else:
        # Architectural Swiss hierarchy with left vertical bar and bottom index
        d.rectangle([MARGIN, MARGIN + 130, MARGIN + 8, 860], fill=pal["accent"])
        d.text((MARGIN + 42, MARGIN + 136), (sl.get("kicker") or topic or "").upper(), font=mono(21), fill=pal["muted"], anchor="la")
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: _display_fn(pal, s, 800),
            MARGIN + 42, MARGIN + 196, inner_w - 42,
            102, 52, pal["ink"], pal["accent"], pal["accent_ink"],
            highlight_bg=None, align="left", max_lines=4, line_gap=1.10,
        )
        if sub:
            sf = golos(32, 400)
            slines = wrap_rich(sub, sf, inner_w - 42)
            draw_rich_lines(
                canvas, slines, MARGIN + 42, t_bot + 44, inner_w - 42, sf, golos(32, 700),
                pal["muted"], pal["accent"], None, pal["ink"], int(32 * 1.44), align="left",
            )


def _render_cta(canvas: Image.Image, sl: dict, pal: dict):
    d = ImageDraw.Draw(canvas)
    inner_w = W - 2 * MARGIN
    d.rectangle([MARGIN, MARGIN + 110, W - MARGIN, H - MARGIN - 110], fill=pal["card"], outline=pal["border"], width=1)
    d.rectangle([MARGIN, MARGIN + 110, W - MARGIN, MARGIN + 118], fill=pal["accent"])
    kicker = (sl.get("kicker") or "").upper()
    d.text((MARGIN + 52, MARGIN + 168), kicker, font=mono(21), fill=pal["accent"], anchor="la")
    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "Қосымша сұрақ болса",
        lambda s: _display_fn(pal, s, 800),
        MARGIN + 52, MARGIN + 236, inner_w - 104,
        82, 46, pal["ink"], pal["accent"], pal["accent_ink"],
        highlight_bg=None, align="left", max_lines=3, line_gap=1.14,
    )
    d.line([(MARGIN + 52, t_bot + 28), (W - MARGIN - 52, t_bot + 28)], fill=pal["border"], width=1)
    body = sl.get("body") or ""
    if body:
        bf = golos(34, 400)
        blines = wrap_rich(body, bf, inner_w - 104)
        b_bot = draw_rich_lines(
            canvas, blines, MARGIN + 52, t_bot + 62, inner_w - 104, bf, golos(34, 700),
            pal["ink"], pal["accent"], None, pal["ink"], int(34 * 1.48), align="left", underline_accent=True,
        )
    else:
        b_bot = t_bot + 62

    cap = strip_trailing_dot(sl.get("caption") or "WhatsApp профильде")
    btn_y = max(b_bot + 54, H - MARGIN - 270)
    btn_h = 84
    d.rectangle([MARGIN + 52, btn_y, W - MARGIN - 52, btn_y + btn_h], fill=pal["accent"])
    d.text((MARGIN + 84, btn_y + btn_h // 2), cap, font=inter(28, 700), fill=pal["accent_ink"], anchor="lm")
    _draw_vector_arrow(d, W - MARGIN - 98, btn_y + btn_h // 2, 24, pal["accent_ink"], width=3)


# ----------------------------------------------------------------- Public Engine Wrappers
def _render_studio_slide(
    sl: dict,
    handle: str,
    topic: str,
    idx: int,
    total: int,
    pal: dict,
    design: str,
    layout_seed: int = 0,
) -> Image.Image:
    rnd = random.Random(layout_seed + idx * 97)
    canvas = make_textured_bg(pal["bg"], pal["bg_hi"], seed=layout_seed + idx * 31, grain_alpha=pal.get("grain", 0.026))
    if design == "deck":
        draw_blueprint_grid(canvas, pal["grid"], MARGIN, marks=_chrome(design)["marks"])
    elif _chrome(design)["marks"]:
        draw_registration_marks(canvas, pal["border"], MARGIN)

    d = ImageDraw.Draw(canvas)
    kind = sl.get("kind", "text")
    _draw_frame_header(d, pal, design, idx, total, handle)

    if kind == "cover":
        _render_cover(canvas, sl, topic, total, pal, design, rnd)
        _draw_frame_footer(d, pal, design, idx, total, sl.get("caption") or "", handle, is_cta=False)
    elif kind == "cta":
        _render_cta(canvas, sl, pal)
        _draw_frame_footer(d, pal, design, idx, total, "", handle, is_cta=True)
    else:
        _render_content_slide(canvas, sl, idx, total, pal, design, rnd)
        _draw_frame_footer(d, pal, design, idx, total, sl.get("caption") or "", handle, is_cta=False)

    return canvas.convert("RGB")


def render_slide(
    slide: dict,
    handle: str,
    topic: str,
    index: int,
    total: int,
    theme: str | dict | None = None,
    palette_name: str | None = None,
    seed_key: str = "",
) -> Image.Image:
    design = resolve_design(theme, handle)
    s_key = seed_key or f"{handle}:{topic}"
    pal = resolve_palette(design, palette_name, seed_key=s_key)
    layout_seed = int(hashlib.md5(s_key.encode()).hexdigest()[:8], 16)
    sl = _norm_slide(slide, index, total)
    return _render_studio_slide(sl, handle, topic, index, total, pal, design, layout_seed=layout_seed)


def render_carousel(spec: dict, out_dir: str, names: list | None = None) -> list[str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    handle = spec.get("handle", "@studentswork.kz")
    topic = strip_trailing_dot(spec.get("topic", ""))
    theme = spec.get("theme")
    palette_name = spec.get("palette")
    seed_key = f"{handle}:{topic}:{spec.get('seed') or ''}"
    slides = spec["slides"]

    def _collect_text(s: dict) -> str:
        parts = [
            s.get("title", ""), s.get("subtitle", ""), s.get("kicker", ""),
            s.get("body", ""), s.get("caption", ""),
            s.get("script", ""), s.get("faded", ""), s.get("bold", ""),
            " ".join(str(b) for b in (s.get("bullets") or [])),
            " ".join(str(v) for v in (s.get("compare") or {}).values()),
        ]
        if isinstance(s.get("stat"), dict):
            parts.extend(str(v) for v in s["stat"].values())
        if isinstance(s.get("quote"), dict):
            parts.extend(str(v) for v in s["quote"].values())
        elif isinstance(s.get("quote"), str):
            parts.append(s["quote"])
        if isinstance(s.get("proof"), dict):
            parts.extend(str(v) for v in s["proof"].values())
        return " ".join(str(p) for p in parts if p)

    all_text = " ".join([handle, topic] + [_collect_text(s) for s in slides])
    check_glyphs(all_text)
    ISSUES.clear()
    paths = []
    for i, s in enumerate(slides):
        im = render_slide(s, handle, topic, i, len(slides), theme=theme, palette_name=palette_name, seed_key=seed_key)
        p = out / (f"{names[i]}.png" if names else f"slide_{i + 1:02d}.png")
        im.save(p, optimize=True)
        paths.append(str(p))
    return paths


if __name__ == "__main__":
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    for p in lint_spec(spec):
        print("LINT", p)
    for p in render_carousel(spec, sys.argv[2]):
        print(p)
    for p in ISSUES:
        print("ISSUE", p)
