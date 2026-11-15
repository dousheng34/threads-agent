"""
Multi-engine Carousel renderer for Threads accounts (1080x1350 PNG slides).

Each account has its own completely distinct visual design language, typography,
surface treatment, and dynamically varied creative layouts:
  - studentswork -> "poster"  (Dark Bold Campus Poster / Brutalist Graphic: Montserrat 900 + Onest, neon/coral blocks, VS compare)
  - esse         -> "deck"    (Swiss Presentation Deck / Blueprint Grid: Onest geometric, audit tables, bento checklists, KPI bars)
  - pedagog      -> "journal" (Warm Editorial Literary Journal: Lora Serif + Onest, hairline folio frame, syllabus spreads)
  - dousheng     -> "zine"    (Indie Field-Note / Photo-Zine Collage: BadScript + Lora + Onest, taped cards, dot-grid / film frames)

Usage:
    python carousel.py spec.json out_dir/
or from code:
    from carousel import render_carousel
    paths = render_carousel(spec_dict, "out_dir")
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
ASSETS = HERE / "assets"

W, H = 1080, 1350
MARGIN = 68

SCRIPT_FONT = FONTS / "BadScript-Regular.ttf"
SANS_FONT = FONTS / "Montserrat[wght].ttf"
GEO_FONT = FONTS / "Onest.ttf"
SERIF_FONT = FONTS / "Lora.ttf"

OBJECTS = sorted(p.stem for p in ASSETS.glob("*.png"))
ISSUES: list[str] = []

_ABBR_DOT_RX = re.compile(r"(?:\bт\.б|\bт\.с\.с|\bж\.т\.б|\bж\.б|\bст|\bб|\bж)\.$", re.I)


def strip_trailing_dot(text: str) -> str:
    t = str(text or "").rstrip()
    if t.endswith(".") and not t.endswith("..") and not _ABBR_DOT_RX.search(t):
        t = t[:-1].rstrip()
    return t


# ----------------------------------------------------------------- Palettes per design engine
PALETTES = {
    "poster": {
        "obsidian_coral": {
            "bg": (16, 16, 20), "highlight": (28, 28, 35), "card": (25, 25, 31), "card2": (34, 34, 42),
            "border": (54, 54, 66), "ink": (245, 243, 238), "muted": (162, 160, 156),
            "accent": (240, 68, 56), "accent_ink": (255, 255, 255), "accent_soft": (62, 26, 26),
            "bad": (239, 68, 68), "good": (34, 197, 94), "grid": (30, 30, 38), "dark": True,
        },
        "carbon_volt": {
            "bg": (13, 15, 20), "highlight": (24, 28, 38), "card": (22, 25, 34), "card2": (30, 35, 48),
            "border": (48, 54, 72), "ink": (246, 247, 250), "muted": (154, 163, 180),
            "accent": (218, 245, 56), "accent_ink": (14, 16, 21), "accent_soft": (46, 54, 24),
            "bad": (248, 113, 113), "good": (74, 222, 128), "grid": (26, 30, 42), "dark": True,
        },
        "bone_crimson": {
            "bg": (239, 235, 226), "highlight": (248, 245, 238), "card": (255, 255, 255), "card2": (230, 225, 215),
            "border": (22, 22, 24), "ink": (18, 18, 20), "muted": (98, 94, 88),
            "accent": (198, 28, 42), "accent_ink": (255, 255, 255), "accent_soft": (248, 222, 224),
            "bad": (185, 28, 28), "good": (21, 128, 61), "grid": (224, 219, 210), "dark": False,
        },
    },
    "deck": {
        "cobalt_grid": {
            "bg": (245, 247, 252), "highlight": (255, 255, 255), "card": (255, 255, 255), "card2": (237, 241, 252),
            "border": (208, 217, 238), "ink": (15, 23, 46), "muted": (96, 109, 140),
            "accent": (28, 72, 230), "accent_ink": (255, 255, 255), "accent_soft": (224, 234, 255),
            "bad": (220, 38, 38), "good": (16, 150, 96), "grid": (226, 232, 245), "dark": False,
        },
        "navy_pitch": {
            "bg": (11, 22, 44), "highlight": (20, 38, 74), "card": (18, 33, 64), "card2": (24, 44, 82),
            "border": (44, 72, 122), "ink": (244, 248, 255), "muted": (152, 174, 214),
            "accent": (56, 189, 248), "accent_ink": (11, 22, 44), "accent_soft": (24, 62, 102),
            "bad": (248, 113, 113), "good": (52, 211, 153), "grid": (22, 40, 74), "dark": True,
        },
        "slate_indigo": {
            "bg": (237, 240, 246), "highlight": (249, 250, 253), "card": (255, 255, 255), "card2": (243, 244, 252),
            "border": (200, 206, 222), "ink": (17, 24, 39), "muted": (94, 104, 124),
            "accent": (79, 70, 229), "accent_ink": (255, 255, 255), "accent_soft": (232, 230, 255),
            "bad": (220, 38, 38), "good": (13, 148, 136), "grid": (219, 224, 236), "dark": False,
        },
    },
    "journal": {
        "emerald_folio": {
            "bg": (245, 241, 232), "highlight": (252, 249, 242), "card": (253, 250, 244), "card2": (236, 230, 218),
            "cover_bg": (22, 56, 46), "cover_ink": (246, 241, 231), "cover_muted": (188, 204, 195), "cover_accent": (212, 174, 102),
            "border": (214, 205, 188), "ink": (24, 34, 29), "muted": (104, 110, 99),
            "accent": (22, 78, 60), "accent_ink": (253, 250, 244), "accent_soft": (226, 238, 231),
            "warm": (182, 126, 56), "bad": (178, 58, 52), "good": (22, 112, 74), "dark": False,
        },
        "sage_linen": {
            "bg": (243, 238, 228), "highlight": (251, 248, 241), "card": (252, 249, 243), "card2": (234, 228, 216),
            "cover_bg": (243, 238, 228), "cover_ink": (24, 36, 30), "cover_muted": (100, 112, 102), "cover_accent": (180, 90, 56),
            "border": (208, 199, 182), "ink": (24, 36, 30), "muted": (100, 112, 102),
            "accent": (24, 78, 60), "accent_ink": (252, 249, 243), "accent_soft": (225, 237, 230),
            "warm": (180, 90, 56), "bad": (178, 58, 52), "good": (24, 108, 72), "dark": False,
        },
        "burgundy_oat": {
            "bg": (246, 241, 234), "highlight": (254, 251, 246), "card": (255, 253, 249), "card2": (238, 230, 219),
            "cover_bg": (96, 26, 44), "cover_ink": (248, 243, 236), "cover_muted": (218, 190, 196), "cover_accent": (224, 188, 122),
            "border": (218, 206, 192), "ink": (34, 24, 26), "muted": (118, 102, 104),
            "accent": (102, 29, 46), "accent_ink": (255, 253, 249), "accent_soft": (244, 229, 233),
            "warm": (176, 128, 56), "bad": (178, 48, 52), "good": (30, 116, 78), "dark": False,
        },
    },
    "zine": {
        "ink_parchment": {
            "bg": (244, 239, 230), "highlight": (252, 249, 243), "card": (253, 251, 246), "card2": (234, 227, 214),
            "border": (40, 38, 36), "ink": (22, 22, 24), "muted": (102, 98, 92),
            "accent": (214, 78, 38), "accent_ink": (255, 253, 249), "accent_soft": (249, 227, 218),
            "note": (46, 84, 168), "tape": (228, 212, 174),
            "bad": (196, 54, 48), "good": (28, 124, 82), "grid": (208, 201, 189), "dark": False,
        },
        "midnight_film": {
            "bg": (18, 20, 23), "highlight": (30, 34, 40), "card": (28, 31, 37), "card2": (38, 42, 50),
            "border": (68, 74, 86), "ink": (241, 238, 231), "muted": (158, 162, 170),
            "accent": (238, 172, 54), "accent_ink": (18, 20, 23), "accent_soft": (62, 48, 24),
            "note": (132, 198, 255), "tape": (82, 76, 62),
            "bad": (248, 113, 113), "good": (74, 222, 128), "grid": (46, 50, 58), "dark": True,
        },
        "matcha_sketch": {
            "bg": (232, 236, 226), "highlight": (244, 247, 239), "card": (250, 250, 245), "card2": (219, 226, 210),
            "border": (32, 48, 38), "ink": (22, 34, 27), "muted": (92, 108, 96),
            "accent": (36, 92, 214), "accent_ink": (250, 250, 245), "accent_soft": (222, 232, 252),
            "note": (196, 84, 42), "tape": (214, 204, 176),
            "bad": (190, 52, 52), "good": (24, 122, 76), "grid": (194, 204, 184), "dark": False,
        },
    },
}


def resolve_design(theme: str | dict | None = None, handle: str = "") -> str:
    if isinstance(theme, dict) and theme.get("design") in PALETTES:
        return theme["design"]
    t = (str(theme or "") + " " + (handle or "")).lower()
    if "esse" in t or "deck" in t:
        return "deck"
    if "pedagog" in t or "journal" in t:
        return "journal"
    if "dousheng" in t or "genshin" in t or "zine" in t:
        return "zine"
    if "poster" in t or "studentswork" in t:
        return "poster"
    return "poster"


def resolve_palette(design: str, palette_name: str | None = None, seed_key: str = "") -> dict:
    group = PALETTES[design]
    if palette_name and palette_name in group:
        return dict(group[palette_name])
    names = list(group.keys())
    idx = int(hashlib.md5((seed_key or design).encode()).hexdigest()[:8], 16) % len(names)
    return dict(group[names[idx]])


# Backward compat for any caller importing THEMES / resolve_theme
THEMES = {
    "studentswork": PALETTES["poster"]["obsidian_coral"],
    "esse": PALETTES["deck"]["cobalt_grid"],
    "pedagog": PALETTES["journal"]["emerald_folio"],
}


def resolve_theme(theme: str | dict | None = None, handle: str = "") -> dict:
    if isinstance(theme, dict):
        base = dict(THEMES["studentswork"])
        base.update(theme)
        return base
    return resolve_palette(resolve_design(theme, handle), seed_key=str(theme or handle))


# ----------------------------------------------------------------- Fonts
_font_cache: dict = {}


def sans(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    key = ("sans", size, weight)
    if key not in _font_cache:
        f = ImageFont.truetype(str(SANS_FONT), size)
        f.set_variation_by_axes([weight])
        _font_cache[key] = f
    return _font_cache[key]


def geo(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    key = ("geo", size, weight)
    if key not in _font_cache:
        f = ImageFont.truetype(str(GEO_FONT), size)
        f.set_variation_by_axes([weight])
        _font_cache[key] = f
    return _font_cache[key]


def serif(size: int, weight: int = 600) -> ImageFont.FreeTypeFont:
    key = ("serif", size, weight)
    if key not in _font_cache:
        f = ImageFont.truetype(str(SERIF_FONT), size)
        f.set_variation_by_axes([min(700, max(400, weight))])
        _font_cache[key] = f
    return _font_cache[key]


def script(size: int) -> ImageFont.FreeTypeFont:
    key = ("script", size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(str(SCRIPT_FONT), size)
    return _font_cache[key]


# ----------------------------------------------------------------- Typography & Token Wrapping
def _tokenize_rich(text: str) -> list[tuple[str, bool]]:
    """Split text into [(word, is_accent)] from [bracketed spans], stripping brackets for clean typography."""
    tokens: list[tuple[str, bool]] = []
    pos = 0
    for m in re.finditer(r"\[([^\]]+)\]", text or ""):
        before = text[pos:m.start()]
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
    """Draw wrapped rich lines with optional designer pill/underline highlights on [bracketed] spans. Returns bottom y."""
    d = ImageDraw.Draw(canvas)
    space_w = font.getlength(" ")
    cur_y = int(y)
    for ln in lines:
        if not ln:
            cur_y += line_height
            continue
        # Measure segments cleanly
        widths = [(bold_font if acc else font).getlength(wd) for wd, acc in ln]
        total_w = sum(widths) + space_w * max(0, len(ln) - 1)
        if align == "center":
            cur_x = x + (max_w - total_w) / 2
        else:
            cur_x = x

        # Group contiguous accented words on the same line so a single unified highlight pill/underline spans them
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
            px0 = int(cur_x - 7)
            px1 = int(cur_x + span_w + 7)
            py0 = int(cur_y - 2)
            py1 = int(cur_y + ascent + descent - 2)
            if underline_accent:
                d.rounded_rectangle([px0 + 4, py1 - 4, px1 - 4, py1 + 1], radius=2, fill=accent)
            elif pill_fill is not None:
                d.rounded_rectangle([px0, py0, px1, py1], radius=9, fill=pill_fill)
            for k in range(i, j + 1):
                kw, _ = ln[k]
                fill_col = pill_ink if (pill_fill is not None and not underline_accent) else (accent if underline_accent else ink)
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


# ----------------------------------------------------------------- Backgrounds & Objects
def make_textured_bg(base_rgb: tuple, hi_rgb: tuple, seed: int, grain_alpha: float = 0.032) -> Image.Image:
    rnd = random.Random(seed)
    bg = Image.new("RGB", (W, H), base_rgb)
    light = Image.new("L", (W, H), 0)
    ld = ImageDraw.Draw(light)
    cx, cy = W * (0.35 + rnd.random() * 0.3), H * (0.2 + rnd.random() * 0.2)
    ld.ellipse([cx - 850, cy - 850, cx + 850, cy + 850], fill=28)
    light = light.filter(ImageFilter.GaussianBlur(260))
    bg = Image.composite(Image.new("RGB", (W, H), hi_rgb), bg, light)
    noise = Image.effect_noise((W, H), 10).convert("L")
    noise = Image.merge("RGB", [noise] * 3)
    return Image.blend(bg, noise, grain_alpha).convert("RGBA")


def draw_blueprint_grid(canvas: Image.Image, grid_col: tuple, margin: int = 68):
    d = ImageDraw.Draw(canvas)
    step = 72
    for x in range(margin, W - margin + 1, step):
        d.line([(x, margin), (x, H - margin)], fill=grid_col, width=1)
    for y in range(margin, H - margin + 1, step):
        d.line([(margin, y), (W - margin, y)], fill=grid_col, width=1)
    # Architectural corner registration ticks
    for cx, cy in ((margin, margin), (W - margin, margin), (margin, H - margin), (W - margin, H - margin)):
        d.line([(cx - 10, cy), (cx + 10, cy)], fill=grid_col, width=2)
        d.line([(cx, cy - 10), (cx, cy + 10)], fill=grid_col, width=2)


def draw_dot_grid(canvas: Image.Image, dot_col: tuple, margin: int = 56, step: int = 44):
    d = ImageDraw.Draw(canvas)
    for x in range(margin, W - margin + 1, step):
        for y in range(margin, H - margin + 1, step):
            d.ellipse([x - 1, y - 1, x + 1, y + 1], fill=dot_col)


def load_object(name: str) -> Image.Image:
    p = ASSETS / f"{name}.png"
    im = Image.open(p).convert("RGBA")
    bbox = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    return im.crop(bbox) if bbox else im


def paste_object_safe(canvas: Image.Image, name: str, cx: float, cy: float, w: float, rot: float = 0, dark_bg: bool = False):
    if name not in OBJECTS:
        return
    src = load_object(name)
    scale = w / max(1, src.width)
    obj = src.resize((max(1, int(src.width * scale)), max(1, int(src.height * scale))), Image.LANCZOS)
    if rot:
        obj = obj.rotate(rot, resample=Image.BICUBIC, expand=True)
    a = obj.getchannel("A")
    ox, oy = int(cx - obj.width / 2), int(cy - obj.height / 2)
    pad = 120
    sh_rgb = (0, 0, 0) if dark_bg else (34, 28, 28)

    def _sh(off, blur, op):
        sh = Image.new("L", (obj.width + pad * 2, obj.height + pad * 2), 0)
        sh.paste(a, (pad, pad))
        sh = sh.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: int(v * op))
        layer = Image.new("RGBA", sh.size, sh_rgb + (0,))
        layer.putalpha(sh)
        canvas.alpha_composite(layer, (ox - pad + off[0], oy - pad + off[1]))

    s = obj.width / 500
    _sh((int(20 * s), int(30 * s)), max(8, int(34 * s)), 0.38 if dark_bg else 0.28)
    canvas.alpha_composite(obj, (ox, oy))


# ----------------------------------------------------------------- Spec normalization & lint
def _norm_slide(sl: dict, idx: int, total: int) -> dict:
    """Normalize both rich v2 slide fields and legacy (script/faded/bold) fields."""
    out = dict(sl)
    # Map legacy title triplet if title not set
    if not out.get("title"):
        parts = [str(out.get(k, "")).strip() for k in ("script", "faded", "bold") if str(out.get(k, "")).strip()]
        if parts:
            # Avoid duplicating numbers like 01 in title if num is extracted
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
    if isinstance(out.get("bullets"), list):
        out["bullets"] = [strip_trailing_dot(b) for b in out["bullets"] if str(b).strip()]
    if isinstance(out.get("compare"), dict):
        out["compare"] = {k: strip_trailing_dot(v) for k, v in out["compare"].items()}
    if isinstance(out.get("stat"), dict):
        st = dict(out["stat"])
        if "value" in st:
            st["value"] = strip_trailing_dot(st["value"])
        if "label" in st:
            st["label"] = strip_trailing_dot(st["label"])
        out["stat"] = st
    if isinstance(out.get("quote"), (dict, str)):
        if isinstance(out["quote"], dict):
            out["quote"] = {k: strip_trailing_dot(v) for k, v in out["quote"].items()}
        else:
            out["quote"] = strip_trailing_dot(out["quote"])
    return out


def check_glyphs(text: str):
    from fontTools.ttLib import TTFont
    missing = set()
    for fpath in (SANS_FONT, GEO_FONT, SERIF_FONT, SCRIPT_FONT):
        cmap = TTFont(str(fpath)).getBestCmap()
        missing |= {c for c in text if not c.isspace() and ord(c) not in cmap}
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
        if len(body.split()) > 45:
            out.append(f"slide {i}: body over 45 words")
        if 1 < i < len(slides) and not body and not bullets and not cmp and not st and not qt:
            out.append(f"slide {i}: value slide without content (body/bullets/compare/stat/quote)")
        for o in sl.get("objects", []):
            n = o if isinstance(o, str) else o.get("name")
            if n not in OBJECTS:
                out.append(f"slide {i}: unknown object {n!r} (use {', '.join(OBJECTS)})")
        txt = " ".join([
            title, body, str(sl.get("caption", "")), " ".join(bullets),
            str(st.get("label", "")) if isinstance(st, dict) else "",
            str(qt.get("text", "")) if isinstance(qt, dict) else str(qt or ""),
        ])
        letters = [c for c in txt if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) > 0.45 * len(letters) and len(letters) > 10:
            out.append(f"slide {i}: too many capitals")
    return out


# ----------------------------------------------------------------- Shared component blocks
def _draw_pill(d: ImageDraw.ImageDraw, x: int, y: int, text: str, font, bg: tuple, fg: tuple,
               border: tuple | None = None, px: int = 22, py: int = 10, radius: int = 20) -> tuple[int, int]:
    tw = font.getlength(text)
    ascent, descent = font.getmetrics()
    w = int(tw + px * 2)
    h = int(ascent + descent + py * 2)
    d.rounded_rectangle([x, y, x + w, y + h], radius=radius, fill=bg, outline=border, width=2 if border else 0)
    d.text((x + px, y + py), text, font=font, fill=fg, anchor="la")
    return w, h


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
    line_gap: float = 1.15,
) -> int:
    """Draw multi-line title where any [bracketed] word gets a crisp designer highlight bar or accent color."""
    size, tf, lines = fit_title(title, make_font, max_w, start_size, min_size, max_lines=max_lines)
    lh = int(size * line_gap)
    rich_lines = wrap_rich(title, tf, max_w + 4)
    # If rich wrap slightly differs due to brackets, clamp or shrink once
    if len(rich_lines) > max_lines + 1 and size > min_size:
        size = max(min_size, size - 8)
        tf = make_font(size)
        lh = int(size * line_gap)
        rich_lines = wrap_rich(title, tf, max_w + 4)

    d = ImageDraw.Draw(canvas)
    space_w = tf.getlength(" ")
    ascent, descent = tf.getmetrics()
    cur_y = int(y)
    for ln in rich_lines:
        if not ln:
            cur_y += lh
            continue
        widths = [tf.getlength(wd) for wd, _ in ln]
        total_w = sum(widths) + space_w * max(0, len(ln) - 1)
        cur_x = x + (max_w - total_w) / 2 if align == "center" else x
        i = 0
        while i < len(ln):
            wd, acc = ln[i]
            if not acc:
                d.text((cur_x, cur_y), wd, font=tf, fill=ink, anchor="la")
                cur_x += widths[i] + space_w
                i += 1
                continue
            j = i
            while j + 1 < len(ln) and ln[j + 1][1]:
                j += 1
            span_w = sum(widths[k] for k in range(i, j + 1)) + space_w * (j - i)
            if highlight_bg is not None:
                d.rounded_rectangle(
                    [int(cur_x - 10), int(cur_y - 2), int(cur_x + span_w + 10), int(cur_y + ascent + descent + 4)],
                    radius=12, fill=highlight_bg,
                )
            for k in range(i, j + 1):
                kw, _ = ln[k]
                col = accent_ink if highlight_bg is not None else accent
                d.text((cur_x, cur_y), kw, font=tf, fill=col, anchor="la")
                cur_x += widths[k] + space_w
            i = j + 1
        cur_y += lh
    return cur_y


def _draw_vector_check(d: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple, width: int = 3):
    s = size / 2
    d.line([(cx - s * 0.65, cy + s * 0.05), (cx - s * 0.15, cy + s * 0.55), (cx + s * 0.72, cy - s * 0.5)],
           fill=color, width=width, joint="curve")


def _draw_vector_cross(d: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple, width: int = 3):
    s = size * 0.34
    d.line([(cx - s, cy - s), (cx + s, cy + s)], fill=color, width=width)
    d.line([(cx + s, cy - s), (cx - s, cy + s)], fill=color, width=width)


def _draw_vector_arrow(d: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple, width: int = 3):
    s = size * 0.44
    d.line([(cx - s, cy), (cx + s, cy)], fill=color, width=width)
    d.line([(cx + s * 0.28, cy - s * 0.58), (cx + s, cy), (cx + s * 0.28, cy + s * 0.58)],
           fill=color, width=width, joint="curve")


def _draw_tape_strip(d: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, fill: tuple):
    d.rounded_rectangle([x, y, x + w, y + h], radius=4, fill=fill)
    d.line([(x + 8, y + h // 2), (x + w - 8, y + h // 2)], fill=tuple(max(0, c - 18) for c in fill), width=1)


def _draw_stat_block(
    canvas: Image.Image,
    st: dict,
    x: int,
    y: int,
    w: int,
    pal: dict,
    val_font_fn,
    lbl_font_fn,
    radius: int = 16,
    accent_bar: bool = False,
) -> int:
    """Draw a responsive KPI / stat card with zero chance of value-label overlap."""
    d = ImageDraw.Draw(canvas)
    val_txt = strip_trailing_dot(str(st.get("value", "")).strip())
    lbl_txt = strip_trailing_dot(str(st.get("label", "")).strip())
    if not val_txt and not lbl_txt:
        return y
    val_size = 54
    while val_size >= 34 and val_font_fn(val_size, 800).getlength(val_txt) > w * 0.44:
        val_size -= 4
    vf = val_font_fn(val_size, 800)
    val_w = vf.getlength(val_txt)
    lf = lbl_font_fn(26, 500)
    pad_x = 34
    gap = 32
    avail_lbl_w = w - pad_x * 2 - val_w - gap

    if avail_lbl_w >= 260:
        lbl_lines = wrap_plain(lbl_txt, lf, avail_lbl_w)[:3]
        lh = int(26 * 1.32)
        h_box = max(124, len(lbl_lines) * lh + 56)
        d.rounded_rectangle([x, y, x + w, y + h_box], radius=radius, fill=pal["card2"], outline=pal["border"], width=1)
        if accent_bar:
            d.rounded_rectangle([x, y + 16, x + 7, y + h_box - 16], radius=3, fill=pal["accent"])
        d.text((x + pad_x, y + h_box // 2), val_txt, font=vf, fill=pal["accent"], anchor="lm")
        lx = int(x + pad_x + val_w + gap)
        total_lh = len(lbl_lines) * lh
        ly = int(y + (h_box - total_lh) / 2)
        for ln in lbl_lines:
            d.text((lx, ly), ln, font=lf, fill=pal["muted"], anchor="la")
            ly += lh
        return y + h_box
    else:
        lbl_lines = wrap_plain(lbl_txt, lf, w - pad_x * 2)[:3]
        lh = int(26 * 1.32)
        h_box = 40 + val_size + 18 + len(lbl_lines) * lh + 26
        d.rounded_rectangle([x, y, x + w, y + h_box], radius=radius, fill=pal["card2"], outline=pal["border"], width=1)
        if accent_bar:
            d.rounded_rectangle([x, y + 16, x + 7, y + h_box - 16], radius=3, fill=pal["accent"])
        d.text((x + pad_x, y + 26), val_txt, font=vf, fill=pal["accent"], anchor="la")
        ly = y + 34 + val_size + 12
        for ln in lbl_lines:
            d.text((x + pad_x, ly), ln, font=lf, fill=pal["muted"], anchor="la")
            ly += lh
        return y + h_box


def _draw_quote_block(
    canvas: Image.Image,
    qt: dict | str,
    x: int,
    y: int,
    w: int,
    pal: dict,
    text_font_fn,
    meta_font_fn,
) -> int:
    d = ImageDraw.Draw(canvas)
    q_txt = strip_trailing_dot(qt.get("text", "") if isinstance(qt, dict) else str(qt or ""))
    q_auth = strip_trailing_dot(qt.get("author", "") if isinstance(qt, dict) else "")
    if not q_txt:
        return y
    qf = text_font_fn(34, 600)
    qlines = wrap_rich(q_txt, qf, w - 84)
    if len(qlines) > 5:
        qf = text_font_fn(29, 600)
        qlines = wrap_rich(q_txt, qf, w - 84)
    lh = int(qf.size * 1.44)
    box_h = 48 + len(qlines) * lh + (46 if q_auth else 22)
    d.rounded_rectangle([x, y, x + w, y + box_h], radius=18, fill=pal["card2"], outline=pal["border"], width=1)
    d.rounded_rectangle([x + 18, y + 24, x + 26, y + box_h - 24], radius=4, fill=pal.get("warm", pal["accent"]))
    b_y = draw_rich_lines(
        canvas, qlines, x + 50, y + 32, w - 84, qf, text_font_fn(qf.size, 700),
        pal["ink"], pal["accent"], None, pal["ink"], lh, align="left",
    )
    if q_auth:
        d.text((x + 50, b_y + 10), f"— {q_auth}", font=meta_font_fn(23, 500), fill=pal["muted"], anchor="la")
    return y + box_h


def _draw_compare_block(
    canvas: Image.Image,
    cmp: dict,
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    head_font_fn,
    body_font_fn,
    pal: dict,
    radius: int = 20,
    style: str = "stack",
) -> int:
    bad_txt = strip_trailing_dot(cmp.get("bad") or "")
    good_txt = strip_trailing_dot(cmp.get("good") or "")
    bad_lbl = strip_trailing_dot(cmp.get("bad_label") or "Бұлай жасама")
    good_lbl = strip_trailing_dot(cmp.get("good_label") or "Былай дұрыс")
    d = ImageDraw.Draw(canvas)
    bad_tint = (44, 24, 28) if pal["dark"] else (253, 238, 238)
    good_tint = (20, 44, 34) if pal["dark"] else (234, 248, 240)

    if style == "vs_columns":
        gap = 24
        cw = (w - gap) // 2
        pad = 26
        bf = body_font_fn(30, 500)
        bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
        bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        if max(len(bl_bad), len(bl_good)) > 6:
            bf = body_font_fn(26, 500)
            bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
            bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        lh = int(bf.size * 1.42)
        box_h = max(360, min(bottom_limit - y, max(len(bl_bad), len(bl_good)) * lh + 132))
        for ci, (cx0, lbl, blines, tint, col, is_bad) in enumerate((
            (x, bad_lbl, bl_bad, bad_tint, pal["bad"], True),
            (x + cw + gap, good_lbl, bl_good, good_tint, pal["good"], False),
        )):
            d.rounded_rectangle([cx0, y, cx0 + cw, y + box_h], radius=radius, fill=tint, outline=col, width=2)
            d.rounded_rectangle([cx0, y, cx0 + cw, y + 10], radius=5, fill=col)
            ic_x, ic_y = cx0 + pad + 16, y + 48
            d.ellipse([ic_x - 16, ic_y - 16, ic_x + 16, ic_y + 16], fill=col)
            if is_bad:
                _draw_vector_cross(d, ic_x, ic_y, 22, (255, 255, 255), width=3)
            else:
                _draw_vector_check(d, ic_x, ic_y, 20, (255, 255, 255), width=3)
            d.text((ic_x + 28, ic_y), lbl, font=head_font_fn(22, 800), fill=col, anchor="lm")
            draw_rich_lines(
                canvas, blines, cx0 + pad, y + 92, cw - pad * 2, bf, body_font_fn(bf.size, 700),
                pal["ink"], col, None, pal["ink"], lh, align="left",
            )
        # Central overlapping VS badge
        vx, vy = x + cw + gap // 2, y + box_h // 2
        d.ellipse([vx - 30, vy - 30, vx + 30, vy + 30], fill=pal["bg"], outline=pal["accent"], width=3)
        d.text((vx, vy), "VS", font=head_font_fn(20, 900), fill=pal["accent"], anchor="mm")
        return y + box_h

    if style == "audit_table":
        cw = w // 2
        pad = 28
        bf = body_font_fn(29, 500)
        bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
        bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        if max(len(bl_bad), len(bl_good)) > 6:
            bf = body_font_fn(25, 500)
            bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
            bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        lh = int(bf.size * 1.44)
        hdr_h = 68
        body_h = max(280, max(len(bl_bad), len(bl_good)) * lh + 84)
        tot_h = min(bottom_limit - y, hdr_h + body_h)
        d.rounded_rectangle([x, y, x + w, y + tot_h], radius=radius, fill=pal["card2"], outline=pal["border"], width=2)
        d.rounded_rectangle([x, y, x + cw, y + hdr_h], radius=radius, fill=bad_tint)
        d.rounded_rectangle([x + cw, y, x + w, y + hdr_h], radius=radius, fill=good_tint)
        d.line([(x, y + hdr_h), (x + w, y + hdr_h)], fill=pal["border"], width=2)
        d.line([(x + cw, y + 8), (x + cw, y + tot_h - 8)], fill=pal["border"], width=2)
        d.text((x + pad, y + hdr_h // 2), f"—  {bad_lbl.upper()}", font=head_font_fn(20, 700), fill=pal["bad"], anchor="lm")
        d.text((x + cw + pad, y + hdr_h // 2), f"+  {good_lbl.upper()}", font=head_font_fn(20, 700), fill=pal["good"], anchor="lm")
        draw_rich_lines(
            canvas, bl_bad, x + pad, y + hdr_h + 30, cw - pad * 2, bf, body_font_fn(bf.size, 700),
            pal["ink"], pal["bad"], None, pal["ink"], lh, align="left",
        )
        draw_rich_lines(
            canvas, bl_good, x + cw + pad, y + hdr_h + 30, cw - pad * 2, bf, body_font_fn(bf.size, 700),
            pal["ink"], pal["good"], None, pal["ink"], lh, align="left",
        )
        return y + tot_h

    if style == "editorial_folio":
        pad = 30
        cur_y = y
        warm = pal.get("warm", pal["accent"])
        for lbl, txt, rule_col, bg_fill in (
            (bad_lbl, bad_txt, pal["bad"], pal["card2"]),
            (good_lbl, good_txt, pal["good"], pal.get("highlight", pal["card"])),
        ):
            if not txt:
                continue
            bf = body_font_fn(31, 400)
            lines = wrap_rich(txt, bf, w - pad * 2 - 20)
            lh = int(bf.size * 1.44)
            bh = 58 + len(lines) * lh + 26
            d.rounded_rectangle([x, cur_y, x + w, cur_y + bh], radius=14, fill=bg_fill, outline=pal["border"], width=1)
            d.rounded_rectangle([x + 16, cur_y + 20, x + 22, cur_y + bh - 20], radius=3, fill=rule_col)
            d.text((x + pad + 12, cur_y + 24), lbl, font=head_font_fn(24, 700), fill=rule_col, anchor="la")
            draw_rich_lines(
                canvas, lines, x + pad + 12, cur_y + 62, w - pad * 2 - 20, bf, body_font_fn(bf.size, 600),
                pal["ink"], warm, None, pal["ink"], lh, align="left", underline_accent=True,
            )
            cur_y += bh + 22
        return cur_y

    # Default stacked tinted cards ("stack")
    pad = 30
    cur_y = y
    for lbl, txt, tint, dot_col in (
        (bad_lbl, bad_txt, bad_tint, pal["bad"]),
        (good_lbl, good_txt, good_tint, pal["good"]),
    ):
        if not txt:
            continue
        bf = body_font_fn(32, 500)
        lines = wrap_rich(txt, bf, w - pad * 2)
        if len(lines) > 4:
            bf = body_font_fn(28, 500)
            lines = wrap_rich(txt, bf, w - pad * 2)
        lh = int(bf.size * 1.38)
        box_h = 64 + len(lines) * lh + 26
        d.rounded_rectangle([x, cur_y, x + w, cur_y + box_h], radius=radius, fill=tint, outline=dot_col, width=2)
        lf = head_font_fn(24, 700)
        d.ellipse([x + pad, cur_y + 26, x + pad + 14, cur_y + 40], fill=dot_col)
        d.text((x + pad + 26, cur_y + 20), lbl, font=lf, fill=dot_col, anchor="la")
        draw_rich_lines(
            canvas, lines, x + pad, cur_y + 62, w - pad * 2, bf, body_font_fn(bf.size, 700),
            pal["ink"], dot_col, None, pal["ink"], lh, align="left",
        )
        cur_y += box_h + 22
    if cur_y > bottom_limit:
        ISSUES.append("compare block overflow")
    return cur_y


_ROMAN = ("I", "II", "III", "IV", "V", "VI")


def _draw_bullets_block(
    canvas: Image.Image,
    bullets: list[str],
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    body_font_fn,
    pal: dict,
    marker_style: str = "num",
    card_bg: tuple | None = None,
    border: tuple | None = None,
    radius: int = 20,
    style: str = "rows",
    accent_font_fn=None,
) -> int:
    d = ImageDraw.Draw(canvas)
    items = [strip_trailing_dot(b) for b in bullets[:5] if str(b).strip()]
    if not items:
        return y

    # 2x2 Bento Grid option for exactly 4 concise bullets
    if style == "grid2" and len(items) == 4 and max(len(it) for it in items) <= 85:
        gap = 20
        cw = (w - gap) // 2
        bf = body_font_fn(29, 500)
        lh = int(29 * 1.38)
        wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        if max(len(wl) for wl in wrapped) > 5:
            bf = body_font_fn(25, 500)
            lh = int(25 * 1.38)
            wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        row1_h = max(180, max(len(wrapped[0]), len(wrapped[1])) * lh + 100)
        row2_h = max(180, max(len(wrapped[2]), len(wrapped[3])) * lh + 100)
        if y + row1_h + gap + row2_h <= bottom_limit + 10:
            coords = [
                (x, y, row1_h), (x + cw + gap, y, row1_h),
                (x, y + row1_h + gap, row2_h), (x + cw + gap, y + row1_h + gap, row2_h),
            ]
            for idx_b, (wl, (cx0, cy0, ch)) in enumerate(zip(wrapped, coords), 1):
                fill_c = card_bg or pal["card"]
                d.rounded_rectangle([cx0, cy0, cx0 + cw, cy0 + ch], radius=radius, fill=fill_c, outline=border, width=1 if border else 0)
                if marker_style == "check":
                    d.ellipse([cx0 + 24, cy0 + 22, cx0 + 58, cy0 + 56], fill=pal["accent"])
                    _draw_vector_check(d, cx0 + 41, cy0 + 39, 20, pal["accent_ink"], width=3)
                else:
                    nf = (accent_font_fn or body_font_fn)(24, 800)
                    d.text((cx0 + 26, cy0 + 24), f"{idx_b:02d}", font=nf, fill=pal["accent"], anchor="la")
                draw_rich_lines(
                    canvas, wl, cx0 + 26, cy0 + 74, cw - 52, bf, body_font_fn(bf.size, 700),
                    pal["ink"], pal["accent"], pal.get("accent_soft"), pal["ink"], lh, align="left",
                )
            return y + row1_h + gap + row2_h

    # Editorial syllabus hairline list ("syllabus")
    if style == "syllabus":
        size = 33 if len(items) <= 4 else 29
        while size >= 24:
            bf = body_font_fn(size, 400)
            lh = int(size * 1.4)
            wrapped = [wrap_rich(it, bf, w - 92) for it in items]
            total_h = sum(max(62, len(wl) * lh + 26) for wl in wrapped) + max(0, len(items) - 1) * 14
            if y + total_h <= bottom_limit or size == 24:
                break
            size -= 2
        cur_y = y
        rm_fn = accent_font_fn or serif
        for idx_b, wl in enumerate(wrapped):
            row_h = max(62, len(wl) * lh + 24)
            lbl = _ROMAN[idx_b] if idx_b < len(_ROMAN) else str(idx_b + 1)
            d.text((x + 28, cur_y + 18), lbl, font=rm_fn(30, 700), fill=pal.get("warm", pal["accent"]), anchor="ma")
            draw_rich_lines(
                canvas, wl, x + 76, cur_y + 14, w - 84, bf, body_font_fn(size, 700),
                pal["ink"], pal["accent"], pal.get("accent_soft"), pal["ink"], lh, align="left", underline_accent=True,
            )
            cur_y += row_h
            if idx_b < len(wrapped) - 1:
                d.line([(x + 12, cur_y), (x + w - 12, cur_y)], fill=pal["border"], width=1)
                cur_y += 14
        return cur_y

    # Standard sleek card rows
    size = 33 if len(items) <= 3 else 30
    while size >= 24:
        bf = body_font_fn(size, 500)
        lh = int(size * 1.35)
        wrapped = [wrap_rich(it, bf, w - 108) for it in items]
        total_h = sum(max(52, len(wl) * lh + 24) for wl in wrapped) + max(0, len(items) - 1) * 14
        if y + total_h <= bottom_limit or size == 24:
            break
        size -= 2

    cur_y = y
    for idx_b, wl in enumerate(wrapped, 1):
        row_h = max(56, len(wl) * lh + 26)
        if card_bg is not None:
            d.rounded_rectangle([x, cur_y, x + w, cur_y + row_h], radius=radius, fill=card_bg, outline=border, width=1 if border else 0)
        bx, by = x + 22, cur_y + 15
        if marker_style == "num":
            nf = body_font_fn(22, 700)
            d.rounded_rectangle([bx, by, bx + 40, by + 40], radius=10, fill=pal["accent"])
            d.text((bx + 20, by + 20), f"{idx_b}", font=nf, fill=pal["accent_ink"], anchor="mm")
        elif marker_style == "script_num":
            d.text((bx + 20, by + 18), f"#{idx_b}", font=script(28), fill=pal["accent"], anchor="mm")
        elif marker_style == "check":
            d.ellipse([bx + 4, by + 6, bx + 36, by + 38], fill=pal["accent"])
            _draw_vector_check(d, bx + 20, by + 22, 20, pal["accent_ink"], width=3)
        else:  # diamond / editorial
            mx, my = bx + 18, by + 20
            d.polygon([(mx, my - 10), (mx + 10, my), (mx, my + 10), (mx - 10, my)], fill=pal.get("warm", pal["accent"]))
        draw_rich_lines(
            canvas, wl, x + 78, cur_y + 16, w - 100, bf, body_font_fn(size, 700),
            pal["ink"], pal["accent"], pal.get("accent_soft"), pal["ink"], lh, align="left",
        )
        cur_y += row_h + 14
    if cur_y > bottom_limit + 10:
        ISSUES.append("bullets block overflow")
    return cur_y


# ----------------------------------------------------------------- ENGINE 1: POSTER (@studentswork.kz)
def _render_poster(sl: dict, handle: str, topic: str, idx: int, total: int, pal: dict, layout_seed: int = 0) -> Image.Image:
    canvas = make_textured_bg(pal["bg"], pal["highlight"], idx * 31 + 7 + (layout_seed % 97), grain_alpha=0.045)
    d = ImageDraw.Draw(canvas)
    kind = sl.get("kind", "text")
    ink, accent, accent_ink = pal["ink"], pal["accent"], pal["accent_ink"]
    muted = pal["muted"]
    dark = pal["dark"]
    inner_w = W - MARGIN * 2

    def _draw_poster_chrome(light_hdr: bool = False):
        pill_bg = pal["bg"] if light_hdr else pal["card2"]
        cnt_col = accent_ink if light_hdr else accent
        top_col = accent_ink if light_hdr else muted
        _draw_pill(d, MARGIN, 58, handle, geo(24, 700), pill_bg, ink, border=pal["border"] if not light_hdr else None, px=20, py=9, radius=14)
        counter = f"{idx + 1:02d} / {total:02d}"
        d.text((W - MARGIN, 80), counter, font=sans(26, 800), fill=cnt_col, anchor="rm")
        if topic:
            d.text((W - MARGIN - 115, 80), topic, font=geo(22, 500), fill=top_col, anchor="rm")

    if kind == "cover":
        cover_modes = ("diagonal", "split", "stamp")
        mode = sl.get("layout") if sl.get("layout") in cover_modes else cover_modes[layout_seed % len(cover_modes)]
        kicker = (sl.get("kicker") or topic or "студенттерге").upper()
        title = sl.get("title") or "Қысқа кеңес"
        sub = strip_trailing_dot(sl.get("subtitle") or sl.get("body") or "")
        cap = strip_trailing_dot(sl.get("caption") or "сақтап ал")
        objs = sl.get("objects") or ["coffee"]

        if mode == "split":
            band_h = 620
            d.rectangle([0, 0, W, band_h], fill=accent)
            d.line([(0, band_h), (W, band_h)], fill=ink, width=5)
            _draw_poster_chrome(light_hdr=True)
            _draw_pill(d, MARGIN, 165, kicker, sans(21, 800), pal["bg"], ink, px=20, py=8, radius=10)
            _draw_title_highlighted(
                canvas, title, lambda s: sans(s, 900), MARGIN, 245, inner_w,
                96, 56, accent_ink, accent_ink, accent, highlight_bg=pal["bg"], align="left", max_lines=4, line_gap=1.15,
            )
            if sub:
                sf = geo(36, 500)
                slines = wrap_rich(sub, sf, inner_w - 220)
                draw_rich_lines(
                    canvas, slines, MARGIN, band_h + 64, inner_w - 220, sf, geo(36, 700),
                    ink, accent, None, ink, int(36 * 1.42), align="left",
                )
            pw, ph = _draw_pill(d, MARGIN, 1140, cap, sans(28, 800), ink, pal["bg"], px=28, py=14, radius=16)
            _draw_vector_arrow(d, MARGIN + pw + 34, 1140 + ph // 2, 26, accent, width=4)
            if objs:
                o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
                paste_object_safe(canvas, o, W - 190, 995, 390, rot=-12, dark_bg=dark)
            return canvas.convert("RGB")

        _draw_poster_chrome()
        if mode == "stamp":
            d.rounded_rectangle([MARGIN, 155, MARGIN + 16, 1080], radius=8, fill=accent)
            d.text((W - MARGIN, 160), f"{total:02d}", font=sans(210, 900), fill=pal["card2"], anchor="rt")
            _draw_pill(d, MARGIN + 42, 180, kicker, sans(22, 800), pal["card2"], accent, border=accent, px=20, py=9, radius=10)
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: sans(s, 900), MARGIN + 42, 275, inner_w - 42,
                100, 58, ink, accent, accent_ink, highlight_bg=accent, align="left", max_lines=4, line_gap=1.18,
            )
            if sub:
                sf = geo(33, 500)
                slines = wrap_rich(sub, sf, inner_w - 260)
                lh_s = int(33 * 1.4)
                box_h = max(108, len(slines) * lh_s + 54)
                d.rounded_rectangle([MARGIN + 42, t_bot + 36, W - MARGIN - 160, t_bot + 36 + box_h], radius=22, fill=pal["card"], outline=pal["border"], width=2)
                draw_rich_lines(
                    canvas, slines, MARGIN + 72, t_bot + 64, inner_w - 260, sf, geo(33, 700),
                    ink, accent, None, ink, lh_s, align="left",
                )
            pw, ph = _draw_pill(d, MARGIN + 42, 1140, cap, sans(28, 800), accent, accent_ink, px=28, py=14, radius=16)
            _draw_vector_arrow(d, MARGIN + 42 + pw + 34, 1140 + ph // 2, 26, ink, width=4)
            if objs:
                o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
                paste_object_safe(canvas, o, W - 180, 1020, 380, rot=-14, dark_bg=dark)
            return canvas.convert("RGB")

        band_y = 950
        d.polygon([(0, band_y + 70), (W, band_y - 30), (W, H), (0, H)], fill=pal["card2"])
        d.line([(0, band_y + 70), (W, band_y - 30)], fill=accent, width=5)
        _draw_pill(d, MARGIN, 185, kicker, sans(22, 800), accent, accent_ink, px=22, py=10, radius=10)
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: sans(s, 900), MARGIN, 280, inner_w,
            106, 60, ink, accent, accent_ink, highlight_bg=accent, align="left", max_lines=4, line_gap=1.18,
        )
        if sub:
            sf = geo(36, 500)
            slines = wrap_rich(sub, sf, inner_w - 60)
            draw_rich_lines(
                canvas, slines, MARGIN, t_bot + 36, inner_w - 60, sf, geo(36, 700),
                muted, accent, None, ink, int(36 * 1.4), align="left",
            )
        pw, ph = _draw_pill(d, MARGIN, 1140, cap, sans(28, 800), ink, pal["bg"], px=28, py=14, radius=16)
        _draw_vector_arrow(d, MARGIN + pw + 34, 1140 + ph // 2, 26, accent, width=4)
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
            paste_object_safe(canvas, o, W - 210, 1080, 420, rot=-14, dark_bg=dark)
        return canvas.convert("RGB")

    _draw_poster_chrome()

    if kind == "cta":
        _draw_pill(d, MARGIN, 175, (sl.get("kicker") or "көмек керек болса").upper(), sans(22, 800), pal["card2"], accent, border=accent, px=20, py=9, radius=10)
        t_bot = _draw_title_highlighted(
            canvas, sl.get("title") or "Бізге жаза сал", lambda s: sans(s, 900), MARGIN, 265, inner_w,
            92, 56, ink, accent, accent_ink, highlight_bg=accent, align="left", max_lines=3, line_gap=1.16,
        )
        card_y = t_bot + 40
        d.rounded_rectangle([MARGIN, card_y, W - MARGIN, 975], radius=28, fill=pal["card"], outline=pal["border"], width=2)
        d.rounded_rectangle([MARGIN + 36, card_y + 38, MARGIN + 44, card_y + 150], radius=4, fill=accent)
        body = sl.get("body") or "Тапсырыс берсең, мерзімін айтсаң жеткілікті"
        bf = geo(38, 500)
        blines = wrap_rich(body, bf, inner_w - 110)
        draw_rich_lines(
            canvas, blines, MARGIN + 68, card_y + 40, inner_w - 110, bf, geo(38, 700),
            ink, accent, accent, accent_ink, int(38 * 1.44), align="left",
        )
        cap = strip_trailing_dot(sl.get("caption") or "WhatsApp профильде")
        cf = sans(30, 800)
        pw = int(cf.getlength(cap) + 108)
        ph = 76
        d.rounded_rectangle([MARGIN, 1045, MARGIN + pw, 1045 + ph], radius=20, fill=accent)
        d.text((MARGIN + 32, 1045 + ph // 2), cap, font=cf, fill=accent_ink, anchor="lm")
        d.ellipse([MARGIN + pw - 58, 1045 + 16, MARGIN + pw - 16, 1045 + 58], fill=accent_ink)
        _draw_vector_arrow(d, MARGIN + pw - 37, 1045 + 37, 20, accent, width=3)
        objs = sl.get("objects") or []
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "phone")
            paste_object_safe(canvas, o, W - 170, 1140, 300, rot=-10, dark_bg=dark)
        return canvas.convert("RGB")

    # Value slides: oversized watermark index + asymmetric poster block
    num = sl.get("num") or f"{idx:02d}"
    d.text((W - MARGIN, 145), num, font=sans(160, 900), fill=pal["card2"], anchor="rt")
    kicker_txt = (sl.get("kicker") or f"ҚАДАМ {num}").upper()
    _draw_pill(d, MARGIN, 170, kicker_txt, sans(21, 800), accent, accent_ink, px=18, py=8, radius=9)

    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "", lambda s: sans(s, 800), MARGIN, 246, inner_w - 140,
        74, 48, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=3, line_gap=1.15,
    )
    content_y = t_bot + 36
    bottom_lim = 1140

    if sl.get("compare"):
        _draw_compare_block(canvas, sl["compare"], MARGIN, content_y, inner_w, bottom_lim, sans, geo, pal, radius=24, style="vs_columns")
    elif sl.get("bullets"):
        b_style = "grid2" if (len(sl["bullets"]) == 4 and (idx + layout_seed) % 2 == 0) else "rows"
        _draw_bullets_block(
            canvas, sl["bullets"], MARGIN, content_y, inner_w, bottom_lim, geo, pal,
            marker_style="num", card_bg=pal["card"], border=pal["border"], radius=20, style=b_style, accent_font_fn=sans,
        )
    elif sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], MARGIN, content_y, inner_w, pal, geo, geo)
        if sl.get("stat") and q_bot < 950:
            _draw_stat_block(canvas, sl["stat"], MARGIN, q_bot + 26, inner_w, pal, sans, geo, radius=20, accent_bar=True)
    elif sl.get("stat") and not sl.get("body"):
        _draw_stat_block(canvas, sl["stat"], MARGIN, content_y, inner_w, pal, sans, geo, radius=24, accent_bar=True)
    else:
        body = sl.get("body") or ""
        reserve_stat = 190 if sl.get("stat") else 0
        size = 38
        while size >= 28:
            bf = geo(size, 500)
            blines = wrap_rich(body, bf, inner_w - 84)
            lh = int(size * 1.44)
            card_h = max(250, len(blines) * lh + 84)
            if content_y + card_h + reserve_stat <= bottom_lim - 30 or size == 28:
                break
            size -= 2
        d.rounded_rectangle([MARGIN, content_y, W - MARGIN, content_y + card_h], radius=28, fill=pal["card"], outline=pal["border"], width=2)
        d.rounded_rectangle([MARGIN, content_y, W - MARGIN, content_y + 10], radius=5, fill=accent)
        draw_rich_lines(
            canvas, blines, MARGIN + 42, content_y + 44, inner_w - 84, bf, geo(size, 700),
            ink, accent, accent, accent_ink, lh, align="left",
        )
        c_bot = content_y + card_h
        if sl.get("stat") and c_bot + 24 < bottom_lim - 110:
            _draw_stat_block(canvas, sl["stat"], MARGIN, c_bot + 24, inner_w, pal, sans, geo, radius=20, accent_bar=True)
        elif sl.get("objects") and c_bot < 930:
            o = sl["objects"][0] if isinstance(sl["objects"][0], str) else sl["objects"][0].get("name", "notebook")
            paste_object_safe(canvas, o, W - 190 if idx % 2 else 190, 1110, 340, rot=-12 if idx % 2 else 12, dark_bg=dark)

    cap = sl.get("caption")
    if cap:
        d.text((MARGIN, H - 72), f"// {cap}", font=geo(24, 600), fill=muted, anchor="ls")
    return canvas.convert("RGB")


# ----------------------------------------------------------------- ENGINE 2: DECK (@esse.slaid.kz)
def _render_deck(sl: dict, handle: str, topic: str, idx: int, total: int, pal: dict, layout_seed: int = 0) -> Image.Image:
    canvas = make_textured_bg(pal["bg"], pal["highlight"], idx * 41 + 3 + (layout_seed % 89), grain_alpha=0.025)
    draw_blueprint_grid(canvas, pal["grid"], margin=56)
    d = ImageDraw.Draw(canvas)
    kind = sl.get("kind", "text")
    ink, muted, accent, accent_ink = pal["ink"], pal["muted"], pal["accent"], pal["accent_ink"]
    dark = pal["dark"]
    inner_w = W - MARGIN * 2

    seg_gap = 10
    seg_w = (inner_w - seg_gap * (total - 1)) / total
    for s_i in range(total):
        sx0 = int(MARGIN + s_i * (seg_w + seg_gap))
        sx1 = int(sx0 + seg_w)
        col = accent if s_i <= idx else pal["border"]
        d.rounded_rectangle([sx0, 48, sx1, 56], radius=4, fill=col)

    d.text((MARGIN, 98), f"{handle}   |   {topic or 'слайд · эссе'}", font=geo(23, 600), fill=muted, anchor="ls")
    _draw_pill(d, W - MARGIN - 132, 72, f"SLIDE {idx + 1:02d}/{total:02d}", geo(18, 700), pal["accent_soft"], accent, px=16, py=7, radius=8)

    if kind == "cover":
        cover_modes = ("blueprint", "split_kpi", "monolith")
        mode = sl.get("layout") if sl.get("layout") in cover_modes else cover_modes[layout_seed % len(cover_modes)]
        title = sl.get("title") or "Таза слайд"
        sub = strip_trailing_dot(sl.get("subtitle") or "")
        cap = strip_trailing_dot(sl.get("caption") or "қорғау алдында тексер")
        objs = sl.get("objects") or ["laptop"]

        if mode == "split_kpi":
            if sl.get("kicker"):
                _draw_pill(d, MARGIN, 172, sl["kicker"], geo(22, 700), pal["accent_soft"], accent, px=20, py=9, radius=10)
            left_w = 500
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: geo(s, 800), MARGIN, 255, left_w,
                74, 46, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=5, line_gap=1.18,
            )
            if sub:
                sf = geo(30, 400)
                slines = wrap_rich(sub, sf, left_w)
                draw_rich_lines(
                    canvas, slines, MARGIN, t_bot + 28, left_w, sf, geo(30, 700),
                    muted, accent, None, ink, int(30 * 1.42), align="left",
                )
            rx0 = MARGIN + left_w + 28
            rx1 = W - MARGIN
            d.rounded_rectangle([rx0, 230, rx1, 900], radius=24, fill=pal["card"], outline=pal["border"], width=2)
            d.rounded_rectangle([rx0 + 28, 265, rx1 - 28, 345], radius=14, fill=pal["accent_soft"])
            d.text((rx0 + 48, 305), "DECK STRUCTURE", font=geo(20, 700), fill=accent, anchor="lm")
            for ri in range(4):
                ry = 385 + ri * 110
                d.rounded_rectangle([rx0 + 28, ry, rx1 - 28, ry + 84], radius=14, fill=pal["card2"], outline=pal["border"], width=1)
                d.rounded_rectangle([rx0 + 44, ry + 22, rx0 + 84, ry + 62], radius=10, fill=accent if ri == 0 else pal["muted"])
                d.text((rx0 + 64, ry + 42), f"0{ri+1}", font=geo(20, 700), fill=accent_ink, anchor="mm")
                d.rounded_rectangle([rx0 + 102, ry + 24, rx1 - 54, ry + 38], radius=4, fill=pal["border"])
                d.rounded_rectangle([rx0 + 102, ry + 48, rx1 - 94, ry + 60], radius=4, fill=pal["border"])
            if objs:
                o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "laptop")
                paste_object_safe(canvas, o, W - 210, 1080, 380, rot=-10, dark_bg=dark)
            pw, ph = _draw_pill(d, MARGIN, 1165, cap, geo(25, 700), accent, accent_ink, px=26, py=12, radius=14)
            _draw_vector_arrow(d, MARGIN + pw + 32, 1165 + ph // 2, 24, accent, width=3)
            return canvas.convert("RGB")

        if mode == "monolith":
            d.rounded_rectangle([MARGIN, 175, W - MARGIN, 1110], radius=28, fill=pal["card"], outline=pal["border"], width=2)
            if sl.get("kicker"):
                kw = int(geo(22, 700).getlength(sl["kicker"]) + 44)
                _draw_pill(d, (W - kw) // 2, 235, sl["kicker"], geo(22, 700), pal["accent_soft"], accent, px=22, py=9, radius=10)
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: geo(s, 800), MARGIN + 64, 325, inner_w - 128,
                86, 52, ink, accent, accent_ink, highlight_bg=None, align="center", max_lines=4, line_gap=1.18,
            )
            d.line([(W // 2 - 120, t_bot + 30), (W // 2 + 120, t_bot + 30)], fill=accent, width=4)
            if sub:
                sf = geo(34, 400)
                slines = wrap_rich(sub, sf, inner_w - 140)
                draw_rich_lines(
                    canvas, slines, MARGIN + 70, t_bot + 62, inner_w - 140, sf, geo(34, 700),
                    muted, accent, None, ink, int(34 * 1.44), align="center",
                )
            col_w = (inner_w - 160) // 3
            for ci in range(3):
                cx0 = MARGIN + 56 + ci * (col_w + 24)
                d.rounded_rectangle([cx0, 880, cx0 + col_w, 1045], radius=16, fill=pal["card2"], outline=pal["border"], width=1)
                d.rounded_rectangle([cx0 + 20, 904, cx0 + 70, 922], radius=6, fill=accent if ci == 0 else pal["muted"])
                d.rounded_rectangle([cx0 + 20, 952, cx0 + col_w - 28, 968], radius=4, fill=pal["border"])
                d.rounded_rectangle([cx0 + 20, 984, cx0 + col_w - 58, 998], radius=4, fill=pal["border"])
            cw_p = int(geo(25, 700).getlength(cap) + 52)
            _draw_pill(d, (W - cw_p) // 2, 1170, cap, geo(25, 700), accent, accent_ink, px=26, py=12, radius=14)
            return canvas.convert("RGB")

        if sl.get("kicker"):
            _draw_pill(d, MARGIN, 180, sl["kicker"], geo(23, 700), pal["accent_soft"], accent, px=22, py=10, radius=10)
        t_y = 265
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: geo(s, 800), MARGIN + 28, t_y, inner_w - 28,
            90, 54, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=4, line_gap=1.18,
        )
        d.rounded_rectangle([MARGIN, t_y + 6, MARGIN + 10, t_bot - 12], radius=5, fill=accent)
        if sub:
            sf = geo(34, 400)
            slines = wrap_rich(sub, sf, inner_w - 40)
            s_bot = draw_rich_lines(
                canvas, slines, MARGIN + 28, t_bot + 26, inner_w - 40, sf, geo(34, 700),
                muted, accent, None, ink, int(34 * 1.4), align="left",
            )
        else:
            s_bot = t_bot + 20
        card_y = max(s_bot + 44, 760)
        card_w = inner_w - 180
        d.rounded_rectangle([MARGIN, card_y, MARGIN + card_w, card_y + 320], radius=22, fill=pal["card"], outline=pal["border"], width=2)
        d.rounded_rectangle([MARGIN + 28, card_y + 28, MARGIN + 130, card_y + 44], radius=6, fill=accent)
        d.rounded_rectangle([MARGIN + 28, card_y + 72, MARGIN + card_w - 140, card_y + 92], radius=6, fill=pal["border"])
        d.rounded_rectangle([MARGIN + 28, card_y + 108, MARGIN + card_w - 220, card_y + 124], radius=6, fill=pal["card2"])
        col_w = (card_w - 84) // 3
        for ci in range(3):
            cx0 = MARGIN + 28 + ci * (col_w + 14)
            d.rounded_rectangle([cx0, card_y + 158, cx0 + col_w, card_y + 284], radius=14, fill=pal["card2"], outline=pal["border"], width=1)
            d.rounded_rectangle([cx0 + 18, card_y + 180, cx0 + 62, card_y + 202], radius=6, fill=accent if ci == 0 else pal["muted"])
            d.rounded_rectangle([cx0 + 18, card_y + 224, cx0 + col_w - 24, card_y + 236], radius=4, fill=pal["border"])
            d.rounded_rectangle([cx0 + 18, card_y + 248, cx0 + col_w - 48, card_y + 260], radius=4, fill=pal["border"])
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "laptop")
            paste_object_safe(canvas, o, W - 175, 1020, 400, rot=-8, dark_bg=dark)
        pw, ph = _draw_pill(d, MARGIN, 1175, cap, geo(25, 700), accent, accent_ink, px=26, py=12, radius=14)
        _draw_vector_arrow(d, MARGIN + pw + 32, 1175 + ph // 2, 24, accent, width=3)
        return canvas.convert("RGB")

    if kind == "cta":
        d.rounded_rectangle([MARGIN, 180, W - MARGIN, 1050], radius=28, fill=pal["card"], outline=pal["border"], width=2)
        d.rounded_rectangle([MARGIN, 180, MARGIN + 14, 1050], radius=7, fill=accent)
        _draw_pill(d, MARGIN + 54, 238, sl.get("kicker") or "қолмен сапалы дайындау", geo(22, 700), pal["accent_soft"], accent, px=20, py=9, radius=10)
        t_bot = _draw_title_highlighted(
            canvas, sl.get("title") or "Таза жұмыс керек пе", lambda s: geo(s, 800), MARGIN + 54, 325, inner_w - 108,
            78, 48, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=3, line_gap=1.18,
        )
        d.line([(MARGIN + 54, t_bot + 26), (W - MARGIN - 54, t_bot + 26)], fill=pal["border"], width=2)
        body = sl.get("body") or "Тақырыбың мен талапты жіберсең жеткілікті"
        bf = geo(36, 400)
        blines = wrap_rich(body, bf, inner_w - 108)
        draw_rich_lines(
            canvas, blines, MARGIN + 54, t_bot + 58, inner_w - 108, bf, geo(36, 700),
            ink, accent, pal["accent_soft"], ink, int(36 * 1.48), align="left",
        )
        cap = strip_trailing_dot(sl.get("caption") or "WhatsApp профильде")
        _draw_pill(d, MARGIN + 54, 910, f"WhatsApp  •  {cap}", geo(28, 700), accent, accent_ink, px=30, py=16, radius=16)
        objs = sl.get("objects") or []
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "notebook")
            paste_object_safe(canvas, o, W - 180, 1170, 320, rot=12, dark_bg=dark)
        return canvas.convert("RGB")

    num = sl.get("num") or f"{idx:02d}"
    card_top = 165
    d.rounded_rectangle([MARGIN, card_top, W - MARGIN, 1185], radius=24, fill=pal["card"], outline=pal["border"], width=2)
    d.rounded_rectangle([MARGIN + 44, card_top + 42, MARGIN + 104, card_top + 102], radius=14, fill=accent)
    d.text((MARGIN + 74, card_top + 72), num, font=geo(30, 800), fill=accent_ink, anchor="mm")
    kicker = sl.get("kicker") or "негізгі қағида"
    d.text((MARGIN + 124, card_top + 72), kicker, font=geo(26, 600), fill=muted, anchor="lm")

    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "", lambda s: geo(s, 800), MARGIN + 44, card_top + 132, inner_w - 88,
        68, 44, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=3, line_gap=1.18,
    )
    d.line([(MARGIN + 44, t_bot + 22), (W - MARGIN - 44, t_bot + 22)], fill=pal["border"], width=2)

    body_y = t_bot + 52
    card_bottom_lim = 1135
    if sl.get("compare"):
        _draw_compare_block(canvas, sl["compare"], MARGIN + 44, body_y, inner_w - 88, card_bottom_lim, geo, geo, pal, radius=16, style="audit_table")
    elif sl.get("bullets"):
        b_style = "grid2" if (len(sl["bullets"]) == 4 and (idx + layout_seed) % 2 == 1) else "rows"
        _draw_bullets_block(canvas, sl["bullets"], MARGIN + 44, body_y, inner_w - 88, card_bottom_lim, geo, pal,
                            marker_style="check", card_bg=pal["card2"], border=pal["border"], radius=14, style=b_style, accent_font_fn=geo)
    elif sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], MARGIN + 44, body_y, inner_w - 88, pal, geo, geo)
        if sl.get("stat") and q_bot < 950:
            _draw_stat_block(canvas, sl["stat"], MARGIN + 44, q_bot + 24, inner_w - 88, pal, geo, geo, radius=16)
    elif sl.get("stat") and not sl.get("body"):
        _draw_stat_block(canvas, sl["stat"], MARGIN + 44, body_y, inner_w - 88, pal, geo, geo, radius=18, accent_bar=True)
    else:
        body = sl.get("body") or ""
        reserve_stat = 190 if sl.get("stat") else 0
        size = 37
        while size >= 28:
            bf = geo(size, 400)
            blines = wrap_rich(body, bf, inner_w - 88)
            lh = int(size * 1.48)
            if body_y + len(blines) * lh + reserve_stat <= card_bottom_lim - 40 or size == 28:
                break
            size -= 2
        b_bot = draw_rich_lines(
            canvas, blines, MARGIN + 44, body_y, inner_w - 88, bf, geo(size, 700),
            ink, accent, pal["accent_soft"], ink, lh, align="left",
        )
        if sl.get("stat") and b_bot < 960:
            sy = max(b_bot + 34, 920)
            _draw_stat_block(canvas, sl["stat"], MARGIN + 44, sy, inner_w - 88, pal, geo, geo, radius=16)
        elif sl.get("objects") and b_bot < 900:
            o = sl["objects"][0] if isinstance(sl["objects"][0], str) else sl["objects"][0].get("name", "laptop")
            paste_object_safe(canvas, o, W - 220, 1080, 320, rot=-10, dark_bg=dark)

    cap = sl.get("caption")
    if cap:
        d.text((MARGIN, H - 70), f"•  {cap}", font=geo(24, 600), fill=muted, anchor="ls")
    return canvas.convert("RGB")


# ----------------------------------------------------------------- ENGINE 3: JOURNAL (@pedagog_mektebi)
def _render_journal(sl: dict, handle: str, topic: str, idx: int, total: int, pal: dict, layout_seed: int = 0) -> Image.Image:
    kind = sl.get("kind", "text")
    is_cover = kind == "cover"
    bg_col = pal.get("cover_bg", pal["bg"]) if is_cover else pal["bg"]
    ink_col = pal.get("cover_ink", pal["ink"]) if is_cover else pal["ink"]
    muted_col = pal.get("cover_muted", pal["muted"]) if is_cover else pal["muted"]
    accent_col = pal.get("cover_accent", pal["accent"]) if is_cover else pal["accent"]
    warm = pal.get("warm", accent_col)
    is_dark_cover = is_cover and sum(bg_col) < 340

    hi = tuple(min(255, c + 14) for c in bg_col)
    canvas = make_textured_bg(bg_col, hi, idx * 53 + 11 + (layout_seed % 79), grain_alpha=0.032)
    d = ImageDraw.Draw(canvas)

    frame_col = tuple(min(255, c + 36) for c in bg_col) if is_dark_cover else pal["border"]
    d.rounded_rectangle([40, 40, W - 40, H - 40], radius=18, outline=frame_col, width=2)
    d.rounded_rectangle([48, 48, W - 48, H - 48], radius=14, outline=frame_col, width=1)

    d.text((78, 92), handle, font=geo(22, 600), fill=muted_col, anchor="ls")
    d.text((W - 78, 92), topic or "педагог · әдістеме", font=geo(21, 500), fill=muted_col, anchor="rs")
    d.line([(78, 108), (W - 78, 108)], fill=frame_col, width=1)

    folio = f"—  {idx + 1:02d} / {total:02d}  —"
    d.text((W / 2, H - 72), folio, font=serif(22, 600), fill=muted_col, anchor="ms")

    inner_w = W - 180

    if is_cover:
        cover_modes = ("folio", "monograph", "arch")
        mode = sl.get("layout") if sl.get("layout") in cover_modes else cover_modes[layout_seed % len(cover_modes)]
        kicker = sl.get("kicker") or "әдістемелік жазба"
        title = sl.get("title") or "Үздік сабақ құрылымы"
        sub = strip_trailing_dot(sl.get("subtitle") or "")
        objs = sl.get("objects") or ["books", "glasses"]

        if mode == "monograph":
            d.rounded_rectangle([78, 150, 92, H - 150], radius=6, fill=accent_col)
            d.text((126, 205), kicker.upper(), font=geo(22, 600), fill=accent_col, anchor="la")
            d.line([(126, 240), (360, 240)], fill=accent_col, width=2)
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: serif(s, 700), 126, 285, inner_w - 40,
                90, 52, ink_col, accent_col, bg_col, highlight_bg=None, align="left", max_lines=4, line_gap=1.22,
            )
            if sub:
                sf = geo(32, 400)
                slines = wrap_rich(sub, sf, inner_w - 160)
                draw_rich_lines(
                    canvas, slines, 126, t_bot + 44, inner_w - 160, sf, geo(32, 600),
                    muted_col, accent_col, None, ink_col, int(32 * 1.46), align="left",
                )
            o0 = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "books")
            paste_object_safe(canvas, o0, W - 260, 1020, 420, rot=-8, dark_bg=is_dark_cover)
            if sl.get("caption"):
                d.text((126, H - 122), sl["caption"], font=geo(24, 500), fill=ink_col, anchor="ls")
            return canvas.convert("RGB")

        if mode == "arch":
            arch_x0, arch_x1, arch_top, arch_bot = 98, W - 98, 155, 1140
            d.rounded_rectangle([arch_x0, arch_top, arch_x1, arch_bot], radius=240, outline=accent_col, width=2)
            d.text((W / 2, 265), kicker.upper(), font=geo(21, 600), fill=accent_col, anchor="ms")
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: serif(s, 700), 135, 325, W - 270,
                84, 50, ink_col, accent_col, bg_col, highlight_bg=None, align="center", max_lines=4, line_gap=1.22,
            )
            dy = t_bot + 28
            d.polygon([(W / 2, dy - 8), (W / 2 + 8, dy), (W / 2, dy + 8), (W / 2 - 8, dy)], fill=accent_col)
            if sub:
                sf = geo(31, 400)
                slines = wrap_rich(sub, sf, W - 290)
                draw_rich_lines(
                    canvas, slines, 145, dy + 34, W - 290, sf, geo(31, 600),
                    muted_col, accent_col, None, ink_col, int(31 * 1.44), align="center",
                )
            o0 = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "books")
            paste_object_safe(canvas, o0, W / 2, 1015, 350, rot=-4, dark_bg=is_dark_cover)
            if sl.get("caption"):
                d.text((W / 2, H - 122), sl["caption"], font=geo(23, 500), fill=ink_col, anchor="ms")
            return canvas.convert("RGB")

        d.text((W / 2, 235), kicker.upper(), font=geo(22, 600), fill=accent_col, anchor="ms")
        d.line([(W / 2 - 120, 260), (W / 2 + 120, 260)], fill=accent_col, width=2)
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: serif(s, 700), 90, 325, inner_w,
            92, 54, ink_col, accent_col, bg_col, highlight_bg=None, align="center", max_lines=4, line_gap=1.22,
        )
        dy = t_bot + 32
        d.line([(W / 2 - 160, dy), (W / 2 - 18, dy)], fill=accent_col, width=2)
        d.polygon([(W / 2, dy - 7), (W / 2 + 7, dy), (W / 2, dy + 7), (W / 2 - 7, dy)], fill=accent_col)
        d.line([(W / 2 + 18, dy), (W / 2 + 160, dy)], fill=accent_col, width=2)
        if sub:
            sf = geo(33, 400)
            slines = wrap_rich(sub, sf, inner_w - 60)
            draw_rich_lines(
                canvas, slines, 120, dy + 38, inner_w - 60, sf, geo(33, 600),
                muted_col, accent_col, None, ink_col, int(33 * 1.44), align="center",
            )
        if len(objs) >= 1:
            o0 = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "books")
            paste_object_safe(canvas, o0, 320, 1040, 390, rot=-6, dark_bg=is_dark_cover)
        if len(objs) >= 2:
            o1 = objs[1] if isinstance(objs[1], str) else objs[1].get("name", "glasses")
            paste_object_safe(canvas, o1, 790, 1085, 330, rot=12, dark_bg=is_dark_cover)
        if sl.get("caption"):
            d.text((W / 2, H - 122), sl["caption"], font=geo(24, 500), fill=ink_col, anchor="ms")
        return canvas.convert("RGB")

    if kind == "cta":
        d.rounded_rectangle([88, 190, W - 88, 1080], radius=24, fill=pal["card"], outline=pal["border"], width=2)
        d.text((W / 2, 265), (sl.get("kicker") or "әріптестерге арналған көмек").upper(), font=geo(21, 600), fill=warm, anchor="ms")
        t_bot = _draw_title_highlighted(
            canvas, sl.get("title") or "Құжаттарға уақытыңыз жетпесе", lambda s: serif(s, 700), 130, 325, W - 260,
            68, 44, ink_col, accent_col, pal["accent_ink"], highlight_bg=None, align="center", max_lines=3, line_gap=1.22,
        )
        d.line([(W / 2 - 140, t_bot + 22), (W / 2 + 140, t_bot + 22)], fill=warm, width=2)
        body = sl.get("body") or "ҚМЖ мен авторлық бағдарлама бойынша профильдегі WhatsApp-қа жазыңыз"
        bf = geo(35, 400)
        blines = wrap_rich(body, bf, W - 270)
        draw_rich_lines(
            canvas, blines, 135, t_bot + 56, W - 270, bf, geo(35, 600),
            ink_col, accent_col, pal["accent_soft"], ink_col, int(35 * 1.48), align="center",
        )
        cap = strip_trailing_dot(sl.get("caption") or "WhatsApp профильде")
        pw = int(geo(26, 600).getlength(cap) + 64)
        _draw_pill(d, (W - pw) // 2, 920, cap, geo(26, 600), accent_col, pal["accent_ink"], px=32, py=15, radius=24)
        objs = sl.get("objects") or []
        if objs:
            o0 = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "books")
            paste_object_safe(canvas, o0, 190, 1140, 260, rot=8, dark_bg=False)
        return canvas.convert("RGB")

    num = sl.get("num") or f"{idx:02d}"
    card_x0, card_x1 = 84, W - 84
    card_w = card_x1 - card_x0
    card_top = 158
    d.rounded_rectangle([card_x0, card_top, card_x1, 1165], radius=24, fill=pal["card"], outline=pal["border"], width=2)

    cx, cy = card_x0 + 68, card_top + 66
    d.ellipse([cx - 32, cy - 32, cx + 32, cy + 32], fill=accent_col)
    d.text((cx, cy), num, font=serif(28, 700), fill=pal["accent_ink"], anchor="mm")
    kicker = sl.get("kicker") or "әдістемелік тәсіл"
    d.text((cx + 50, cy), kicker, font=geo(24, 600), fill=warm, anchor="lm")

    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "", lambda s: serif(s, 700), card_x0 + 48, card_top + 124, card_w - 96,
        66, 44, ink_col, accent_col, pal["accent_ink"], highlight_bg=None, align="left", max_lines=3, line_gap=1.22,
    )
    d.line([(card_x0 + 48, t_bot + 20), (card_x0 + 210, t_bot + 20)], fill=warm, width=3)

    body_y = t_bot + 52
    card_bottom_lim = 1125
    if sl.get("compare"):
        _draw_compare_block(canvas, sl["compare"], card_x0 + 48, body_y, card_w - 96, card_bottom_lim, serif, geo, pal, radius=16, style="editorial_folio")
    elif sl.get("bullets"):
        _draw_bullets_block(canvas, sl["bullets"], card_x0 + 48, body_y, card_w - 96, card_bottom_lim, geo, pal,
                            marker_style="diamond", card_bg=None, border=pal["border"], radius=16, style="syllabus", accent_font_fn=serif)
    elif sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], card_x0 + 48, body_y, card_w - 96, pal, serif, geo)
        if sl.get("stat") and q_bot < 940:
            _draw_stat_block(canvas, sl["stat"], card_x0 + 48, q_bot + 24, card_w - 96, pal, serif, geo, radius=14)
    elif sl.get("stat") and not sl.get("body"):
        _draw_stat_block(canvas, sl["stat"], card_x0 + 48, body_y, card_w - 96, pal, serif, geo, radius=16, accent_bar=True)
    else:
        body = sl.get("body") or ""
        reserve_stat = 180 if sl.get("stat") else 0
        size = 37
        while size >= 28:
            bf = geo(size, 400)
            blines = wrap_rich(body, bf, card_w - 96)
            lh = int(size * 1.48)
            if body_y + len(blines) * lh + reserve_stat <= 980 or size == 28:
                break
            size -= 2
        b_bot = draw_rich_lines(
            canvas, blines, card_x0 + 48, body_y, card_w - 96, bf, geo(size, 700),
            ink_col, accent_col, pal["accent_soft"], ink_col, lh, align="left", underline_accent=True,
        )
        if sl.get("stat") and b_bot < 950:
            _draw_stat_block(canvas, sl["stat"], card_x0 + 48, max(b_bot + 30, 920), card_w - 96, pal, serif, geo, radius=14)
        elif sl.get("objects") and b_bot < 890:
            o0 = sl["objects"][0] if isinstance(sl["objects"][0], str) else sl["objects"][0].get("name", "notebook")
            paste_object_safe(canvas, o0, W - 220, 1045, 310, rot=-8, dark_bg=False)

    cap = sl.get("caption")
    if cap:
        d.text((card_x0 + 48, H - 122), cap, font=geo(23, 500), fill=warm, anchor="ls")
    return canvas.convert("RGB")


# ----------------------------------------------------------------- ENGINE 4: ZINE (@doushenggenshin)
def _render_zine(sl: dict, handle: str, topic: str, idx: int, total: int, pal: dict, layout_seed: int = 0) -> Image.Image:
    canvas = make_textured_bg(pal["bg"], pal["highlight"], idx * 61 + 19 + (layout_seed % 73), grain_alpha=0.04)
    draw_dot_grid(canvas, pal["grid"], margin=48, step=42)
    d = ImageDraw.Draw(canvas)
    kind = sl.get("kind", "text")
    ink, muted, accent, accent_ink = pal["ink"], pal["muted"], pal["accent"], pal["accent_ink"]
    note_col = pal.get("note", accent)
    tape_col = pal.get("tape", pal["card2"])
    dark = pal["dark"]
    inner_w = W - MARGIN * 2

    d.text((MARGIN, 84), handle, font=script(34), fill=accent, anchor="ls")
    d.text((W - MARGIN, 84), f"#{idx + 1:02d} / {total:02d}", font=geo(22, 700), fill=muted, anchor="rs")
    if topic:
        d.text((W - MARGIN - 110, 84), topic, font=geo(21, 500), fill=muted, anchor="rs")
    d.line([(MARGIN, 104), (W - MARGIN, 104)], fill=pal["border"], width=2)

    if kind == "cover":
        cover_modes = ("polaroid", "film", "notebook")
        mode = sl.get("layout") if sl.get("layout") in cover_modes else cover_modes[layout_seed % len(cover_modes)]
        kicker = sl.get("kicker") or "жеке жазба"
        title = sl.get("title") or "Қысқа ой"
        sub = strip_trailing_dot(sl.get("subtitle") or "")
        cap = strip_trailing_dot(sl.get("caption") or "ары қарай оқы")
        objs = sl.get("objects") or ["coffee"]

        if mode == "film":
            d.rectangle([0, 0, 44, H], fill=ink)
            d.rectangle([W - 44, 0, W, H], fill=ink)
            for sy in range(28, H, 64):
                d.rounded_rectangle([12, sy, 32, sy + 36], radius=5, fill=pal["bg"])
                d.rounded_rectangle([W - 32, sy, W - 12, sy + 36], radius=5, fill=pal["bg"])
            _draw_pill(d, MARGIN + 20, 175, kicker, geo(22, 700), accent, accent_ink, px=22, py=9, radius=8)
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: serif(s, 700), MARGIN + 20, 265, inner_w - 40,
                92, 54, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=4, line_gap=1.18,
            )
            if sub:
                sf = geo(34, 400)
                slines = wrap_rich(sub, sf, inner_w - 160)
                draw_rich_lines(
                    canvas, slines, MARGIN + 20, t_bot + 36, inner_w - 160, sf, geo(34, 700),
                    muted, note_col, None, ink, int(34 * 1.44), align="left",
                )
            if objs:
                o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
                paste_object_safe(canvas, o, W - 220, 1020, 380, rot=-10, dark_bg=dark)
            d.text((MARGIN + 20, H - 84), cap, font=script(36), fill=note_col, anchor="ls")
            return canvas.convert("RGB")

        if mode == "notebook":
            d.line([(122, 130), (122, H - 90)], fill=accent, width=3)
            d.line([(132, 130), (132, H - 90)], fill=pal["border"], width=1)
            for ry in range(210, H - 120, 74):
                d.line([(MARGIN, ry), (W - MARGIN, ry)], fill=pal["grid"], width=1)
            d.text((160, 195), kicker, font=script(38), fill=note_col, anchor="la")
            t_bot = _draw_title_highlighted(
                canvas, title, lambda s: serif(s, 700), 160, 265, W - 230,
                88, 52, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=4, line_gap=1.2,
            )
            if sub:
                d.rounded_rectangle([160, t_bot + 36, W - MARGIN, t_bot + 240], radius=16, fill=pal["card"], outline=pal["border"], width=2)
                _draw_tape_strip(d, 380, t_bot + 22, 160, 28, tape_col)
                sf = geo(32, 400)
                slines = wrap_rich(sub, sf, W - 290)
                draw_rich_lines(
                    canvas, slines, 192, t_bot + 70, W - 290, sf, geo(32, 700),
                    ink, accent, None, ink, int(32 * 1.42), align="left",
                )
            if objs:
                o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "notebook")
                paste_object_safe(canvas, o, W - 220, 1050, 360, rot=-12, dark_bg=dark)
            pw, ph = _draw_pill(d, 160, 1145, cap, geo(25, 700), accent, accent_ink, px=26, py=12, radius=14)
            _draw_vector_arrow(d, 160 + pw + 32, 1145 + ph // 2, 24, ink, width=3)
            return canvas.convert("RGB")

        d.rounded_rectangle([MARGIN, 185, W - MARGIN, 1080], radius=18, fill=pal["card"], outline=pal["border"], width=2)
        _draw_tape_strip(d, MARGIN + 60, 168, 170, 34, tape_col)
        _draw_tape_strip(d, W - MARGIN - 230, 168, 170, 34, tape_col)
        d.text((MARGIN + 46, 250), kicker, font=script(38), fill=note_col, anchor="la")
        t_bot = _draw_title_highlighted(
            canvas, title, lambda s: serif(s, 700), MARGIN + 46, 325, inner_w - 92,
            88, 52, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=4, line_gap=1.2,
        )
        d.line([(MARGIN + 46, t_bot + 24), (W - MARGIN - 46, t_bot + 24)], fill=pal["border"], width=2)
        if sub:
            sf = geo(34, 400)
            slines = wrap_rich(sub, sf, inner_w - 190)
            draw_rich_lines(
                canvas, slines, MARGIN + 46, t_bot + 54, inner_w - 190, sf, geo(34, 700),
                muted, accent, None, ink, int(34 * 1.44), align="left",
            )
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
            paste_object_safe(canvas, o, W - 210, 995, 390, rot=9, dark_bg=dark)
        d.text((MARGIN + 46, H - 96), cap, font=script(36), fill=accent, anchor="ls")
        return canvas.convert("RGB")

    if kind == "cta":
        d.rounded_rectangle([MARGIN, 200, W - MARGIN, 1040], radius=22, fill=pal["card"], outline=pal["border"], width=2)
        _draw_tape_strip(d, W // 2 - 110, 182, 220, 36, tape_col)
        d.text((MARGIN + 48, 260), sl.get("kicker") or "сөз соңы", font=script(36), fill=note_col, anchor="la")
        t_bot = _draw_title_highlighted(
            canvas, sl.get("title") or "Осы жайлы ойың қалай", lambda s: serif(s, 700), MARGIN + 48, 325, inner_w - 96,
            78, 48, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=3, line_gap=1.2,
        )
        body = sl.get("body") or "Пікірде жазып кет, бәрін оқып отырамын"
        bf = geo(36, 400)
        blines = wrap_rich(body, bf, inner_w - 96)
        draw_rich_lines(
            canvas, blines, MARGIN + 48, t_bot + 44, inner_w - 96, bf, geo(36, 700),
            ink, accent, pal["accent_soft"], ink, int(36 * 1.48), align="left",
        )
        cap = strip_trailing_dot(sl.get("caption") or "сақтап ал / бөліс")
        _draw_pill(d, MARGIN + 48, 900, cap, geo(26, 700), accent, accent_ink, px=28, py=14, radius=14)
        objs = sl.get("objects") or []
        if objs:
            o = objs[0] if isinstance(objs[0], str) else objs[0].get("name", "coffee")
            paste_object_safe(canvas, o, W - 180, 1140, 290, rot=-8, dark_bg=dark)
        return canvas.convert("RGB")

    num = sl.get("num") or f"{idx:02d}"
    d.text((MARGIN, 160), f"#{num}", font=script(48), fill=accent, anchor="la")
    kicker = sl.get("kicker") or "қысқа ой"
    _draw_pill(d, MARGIN + 100, 174, kicker, geo(22, 700), pal["accent_soft"], accent, px=18, py=8, radius=10)

    t_bot = _draw_title_highlighted(
        canvas, sl.get("title") or "", lambda s: serif(s, 700), MARGIN, 248, inner_w,
        70, 44, ink, accent, accent_ink, highlight_bg=None, align="left", max_lines=3, line_gap=1.2,
    )
    body_y = t_bot + 36
    bottom_lim = 1140
    if sl.get("compare"):
        _draw_compare_block(canvas, sl["compare"], MARGIN, body_y, inner_w, bottom_lim, geo, geo, pal, radius=16, style="stack")
    elif sl.get("bullets"):
        _draw_bullets_block(canvas, sl["bullets"], MARGIN, body_y, inner_w, bottom_lim, geo, pal,
                            marker_style="script_num", card_bg=pal["card"], border=pal["border"], radius=16, style="rows")
    elif sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], MARGIN, body_y, inner_w, pal, serif, geo)
        if sl.get("stat") and q_bot < 950:
            _draw_stat_block(canvas, sl["stat"], MARGIN, q_bot + 24, inner_w, pal, serif, geo, radius=16)
    elif sl.get("stat") and not sl.get("body"):
        _draw_stat_block(canvas, sl["stat"], MARGIN, body_y, inner_w, pal, serif, geo, radius=18, accent_bar=True)
    else:
        body = sl.get("body") or ""
        reserve_stat = 190 if sl.get("stat") else 0
        size = 36
        while size >= 27:
            bf = geo(size, 400)
            blines = wrap_rich(body, bf, inner_w - 84)
            lh = int(size * 1.48)
            card_h = max(240, len(blines) * lh + 84)
            if body_y + card_h + reserve_stat <= bottom_lim - 30 or size == 27:
                break
            size -= 2
        d.rounded_rectangle([MARGIN, body_y, W - MARGIN, body_y + card_h], radius=18, fill=pal["card"], outline=pal["border"], width=2)
        _draw_tape_strip(d, W - MARGIN - 190, body_y - 16, 140, 30, tape_col)
        draw_rich_lines(
            canvas, blines, MARGIN + 42, body_y + 42, inner_w - 84, bf, geo(size, 700),
            ink, accent, pal["accent_soft"], ink, lh, align="left", underline_accent=True,
        )
        c_bot = body_y + card_h
        if sl.get("stat") and c_bot + 24 < bottom_lim - 110:
            _draw_stat_block(canvas, sl["stat"], MARGIN, c_bot + 24, inner_w, pal, serif, geo, radius=16)
        elif sl.get("objects") and c_bot < 920:
            o = sl["objects"][0] if isinstance(sl["objects"][0], str) else sl["objects"][0].get("name", "coffee")
            paste_object_safe(canvas, o, W - 190 if idx % 2 else 190, 1105, 320, rot=-10, dark_bg=dark)

    cap = sl.get("caption")
    if cap:
        d.text((MARGIN, H - 72), cap, font=script(32), fill=note_col, anchor="ls")
    return canvas.convert("RGB")


# ----------------------------------------------------------------- Public API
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
    if design == "deck":
        return _render_deck(sl, handle, topic, index, total, pal, layout_seed=layout_seed)
    if design == "journal":
        return _render_journal(sl, handle, topic, index, total, pal, layout_seed=layout_seed)
    if design == "zine":
        return _render_zine(sl, handle, topic, index, total, pal, layout_seed=layout_seed)
    return _render_poster(sl, handle, topic, index, total, pal, layout_seed=layout_seed)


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
