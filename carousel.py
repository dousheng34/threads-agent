"""
Carousel renderer for @studentswork.kz (Threads), 1080x1350 PNG slides.

Style: light-grey paper background, @handle top-left + topic label top-right,
layered title (handwritten script word over a heavy dark-red sans word, with a
faded mid-layer word behind), short centered body, [bracketed] caption at the
bottom, realistic cut-out photo objects with soft shadows bleeding off edges.

Usage:
    python carousel.py spec.json out_dir/
or from code:
    from carousel import render_carousel
    paths = render_carousel(spec_dict, "out_dir")

Spec format (JSON):
{
  "handle": "@studentswork.kz",
  "topic": "диплом · лайфхак",
  "slides": [
    {"kind": "cover",  "script": "дипломды", "faded": "тез", "bold": "жазу",
     "caption": "5 лайфхак, сақтап ал", "objects": ["coffee", "notebook"]},
    {"kind": "text",   "script": "кіріспе", "faded": "02", "bold": "соңында",
     "body": "Кіріспені ең соңында жаз. ...", "caption": "...", "objects": ["papers"]},
    ...
  ]
}
- Any of script/faded/bold/body/caption may be omitted.
- Body text: words inside [square brackets] are kept with brackets (style accent
  like in the reference). "\n" forces a line break.
- objects: names of PNGs in assets/ (coffee, laptop, notebook, books, papers,
  phone, croissant, glasses). Placement is automatic (preset per slide), or pass
  dicts: {"name": "coffee", "x": 540, "y": 1000, "w": 520, "rot": -10}
  (x, y = centre of the object in px; w = width in px; rot = degrees).
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
ASSETS = HERE / "assets"

W, H = 1080, 1350
BG = (231, 231, 230)
INK = (24, 22, 22)
RED = (118, 12, 18)
FADED = (196, 136, 138)  # pinkish, drawn semi-transparent like the reference
MARGIN = 72

THEMES = {
    "studentswork": {"bg": BG, "highlight": (242, 242, 241), "ink": INK, "accent": RED, "faded": FADED},
    "esse": {"bg": (236, 238, 244), "highlight": (246, 248, 252), "ink": (18, 22, 34), "accent": (24, 62, 148), "faded": (146, 168, 214)},
    "pedagog": {"bg": (240, 237, 230), "highlight": (248, 246, 240), "ink": (24, 30, 26), "accent": (20, 92, 68), "faded": (142, 182, 164)},
}


def resolve_theme(theme: str | dict | None = None, handle: str = "") -> dict:
    if isinstance(theme, dict):
        base = dict(THEMES["studentswork"])
        base.update(theme)
        return base
    key = (theme or "").strip().lower()
    if key in THEMES:
        return THEMES[key]
    h = (handle or "").lower()
    if "esse" in h:
        return THEMES["esse"]
    if "pedagog" in h:
        return THEMES["pedagog"]
    return THEMES["studentswork"]

SCRIPT_FONT = FONTS / "BadScript-Regular.ttf"   # handwritten, full Kazakh Cyrillic
SANS_FONT = FONTS / "Montserrat[wght].ttf"      # variable, full Kazakh Cyrillic

KAZ_CHECK = "әғқңөұүһіӘҒҚҢӨҰҮҺІ"
OBJECTS = sorted(p.stem for p in ASSETS.glob("*.png"))   # coffee, laptop, notebook, books, papers, phone, glasses, croissant
ISSUES: list = []          # layout problems found by the last render_carousel() call (empty = clean)


# ----------------------------------------------------------------- fonts
_font_cache: dict = {}


def sans(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    key = ("sans", size, weight)
    if key not in _font_cache:
        f = ImageFont.truetype(str(SANS_FONT), size)
        f.set_variation_by_axes([weight])
        _font_cache[key] = f
    return _font_cache[key]


def script(size: int) -> ImageFont.FreeTypeFont:
    key = ("script", size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(str(SCRIPT_FONT), size)
    return _font_cache[key]


# ----------------------------------------------------------------- helpers
def tracked_width(text: str, font, tracking: float) -> float:
    if not text:
        return 0
    return sum(font.getlength(c) for c in text) + tracking * (len(text) - 1)


def draw_tracked(layer: Image.Image, xy, text, font, fill, tracking: float):
    """Draw text char by char with custom letter spacing (px, may be negative)."""
    d = ImageDraw.Draw(layer)
    x, y = xy
    for c in text:
        d.text((x, y), c, font=font, fill=fill, anchor="ls")
        x += font.getlength(c) + tracking


def fit_size(text, make_font, max_w, start, minimum, tracking_ratio=0.0):
    size = start
    while size > minimum:
        f = make_font(size)
        if tracked_width(text, f, size * tracking_ratio) <= max_w:
            return size
        size -= 4
    return minimum


def make_background(seed: int, theme: dict | None = None) -> Image.Image:
    """Flat textured paper with soft light falloff and fine grain (looks printed, not flat-digital)."""
    pal = theme or THEMES["studentswork"]
    rnd = random.Random(seed)
    bg = Image.new("RGB", (W, H), pal["bg"])
    # soft radial light (top-centre brighter)
    light = Image.new("L", (W, H), 0)
    ld = ImageDraw.Draw(light)
    cx, cy = W * (0.45 + rnd.random() * 0.1), H * 0.3
    ld.ellipse([cx - 900, cy - 900, cx + 900, cy + 900], fill=20)
    light = light.filter(ImageFilter.GaussianBlur(260))
    bg = Image.composite(Image.new("RGB", (W, H), pal["highlight"]), bg, light)
    # grain
    noise = Image.effect_noise((W, H), 9).convert("L")
    noise = Image.merge("RGB", [noise] * 3)
    bg = Image.blend(bg, noise, 0.035)
    return bg


def load_object(name: str) -> Image.Image:
    p = ASSETS / f"{name}.png"
    im = Image.open(p).convert("RGBA")
    bbox = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    return im.crop(bbox) if bbox else im


def _overlaps(a: Image.Image, ox: int, oy: int, rect) -> bool:
    if rect is None:
        return False
    x0, y0, x1, y1 = rect
    sub = a.crop((x0 - ox, y0 - oy, x1 - ox, y1 - oy))  # out-of-range area is 0
    return sub.getextrema()[1] > 20


def paste_object(canvas: Image.Image, name: str, cx: float, cy: float, w: float, rot: float = 0,
                 shadow: float = 1.0, avoid=None):
    """Paste a cut-out with soft shadow. `avoid` = list of rects (caption etc.); the object is
    nudged away from them (sideways towards the nearest edge, or up when centred)."""
    import math
    src = load_object(name)
    for shrink in (1.0, 0.9, 0.8, 0.7, 0.6):
        scale = w * shrink / src.width
        obj = src.resize((max(1, int(src.width * scale)), max(1, int(src.height * scale))), Image.LANCZOS)
        if rot:
            obj = obj.rotate(rot, resample=Image.BICUBIC, expand=True)
        a = obj.getchannel("A")
        ox, oy = int(cx - obj.width / 2), int(cy - obj.height / 2)
        if not avoid:
            break
        best = None
        for r in range(0, 420, 12):
            for k in range(24 if r else 1):
                ang = 2 * math.pi * k / 24
                tx, ty = int(ox + r * math.cos(ang)), int(oy + r * math.sin(ang))
                # keep most of the object on the canvas (it may bleed off edges, not vanish)
                vis = max(0, min(tx + obj.width, W) - max(tx, 0)) * max(0, min(ty + obj.height, H) - max(ty, 0))
                if vis < 0.55 * obj.width * obj.height:
                    continue
                if not any(_overlaps(a, tx, ty, rr) for rr in avoid):
                    best = (tx, ty)
                    break
            if best:
                break
        if best:
            ox, oy = best
            break

    # two-layer shadow: wide soft ambient + tight contact shadow, light comes from top-left
    pad = 160
    def shadow_layer(offset, blur, opacity):
        sh = Image.new("L", (obj.width + pad * 2, obj.height + pad * 2), 0)
        sh.paste(a, (pad, pad))
        sh = sh.filter(ImageFilter.GaussianBlur(blur))
        sh = sh.point(lambda v: int(v * opacity))
        layer = Image.new("RGBA", sh.size, (40, 34, 34, 0))
        layer.putalpha(sh)
        canvas.alpha_composite(layer, (ox - pad + offset[0], oy - pad + offset[1]))
    s = obj.width / 600
    shadow_layer((int(28 * s), int(40 * s)), max(8, int(42 * s)), 0.34 * shadow)
    shadow_layer((int(8 * s), int(12 * s)), max(3, int(10 * s)), 0.30 * shadow)
    canvas.alpha_composite(obj, (ox, oy))


def wrap(text: str, font, max_w: float) -> list[str]:
    # keep [bracketed groups] on one line
    import re
    text = re.sub(r"\[[^\]]+\]", lambda m: m.group(0).replace(" ", "\u00a0"), text)
    lines = []
    for para in text.split("\n"):
        words, cur = [w for w in para.split(" ") if w], ""
        for wd in words:
            t = (cur + " " + wd).strip()
            if font.getlength(t) <= max_w or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = wd
        lines.append(cur)
    # avoid a lonely last word (widow) when possible
    if len(lines) >= 2 and len(lines[-1].split(" ")) == 1 and len(lines[-2].split(" ")) > 2:
        prev = lines[-2].split(" ")
        cand = " ".join([prev[-1], lines[-1]])
        if font.getlength(cand) <= max_w:
            lines[-2] = " ".join(prev[:-1])
            lines[-1] = cand
    return [ln.replace("\u00a0", " ") for ln in lines]


# ----------------------------------------------------------------- layout presets
# Each preset: list of (cx, cy, w, rot) for up to 2 objects. Objects deliberately bleed off edges.
COVER_PRESET = [(450, 990, 450, -8), (975, 1040, 430, 22)]
TEXT_PRESETS = [
    [(880, 1110, 460, -18)],
    [(170, 1120, 440, 16)],
    [(870, 1130, 480, 8)],
    [(190, 1110, 460, -12)],
    [(880, 1110, 520, 18)],
    [(190, 1130, 460, -6)],
]
CTA_PRESET = [(150, 1180, 330, 24), (910, 1200, 430, -14)]


def check_glyphs(text: str):
    from fontTools.ttLib import TTFont
    missing = set()
    for fpath in (SCRIPT_FONT, SANS_FONT):
        cmap = TTFont(str(fpath)).getBestCmap()
        missing |= {c for c in text if not c.isspace() and ord(c) not in cmap}
    if missing:
        raise ValueError(f"glyphs missing in fonts: {''.join(sorted(missing))}")


def s_text_too_long(text: str, max_w: float) -> bool:
    return bool(text) and script(60).getlength(text) > max_w


def lint_spec(spec: dict) -> list:
    """Content rules from the prompt (checked before rendering)."""
    out, slides = [], spec.get("slides") or []
    if not 5 <= len(slides) <= 7:
        out.append(f"need 5-7 slides, got {len(slides)}")
    if slides and slides[0].get("kind") != "cover":
        out.append("first slide must be kind=cover")
    if slides and slides[-1].get("kind") != "cta":
        out.append("last slide must be kind=cta")
    for i, sl in enumerate(slides, 1):
        for k in ("script", "faded", "bold"):
            if len(str(sl.get(k, "")).split()) > 2:
                out.append(f"slide {i}: {k} has more than 2 words")
        if len(str(sl.get("body", "")).split()) > 38:
            out.append(f"slide {i}: body over 35 words")
        if 0 < i < len(slides) - 1 and i > 1 and not sl.get("body"):
            out.append(f"slide {i}: value slide without body")
        for o in sl.get("objects", []):
            n = o if isinstance(o, str) else o.get("name")
            if n not in OBJECTS:
                out.append(f"slide {i}: unknown object {n!r} (use {', '.join(OBJECTS)})")
        txt = " ".join(str(sl.get(k, "")) for k in ("script", "faded", "bold", "body", "caption"))
        letters = [c for c in txt if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) > 0.3 * len(letters) and len(letters) > 8:
            out.append(f"slide {i}: too many capitals")
    return out


# ----------------------------------------------------------------- slide
def render_slide(slide: dict, handle: str, topic: str, index: int, total: int, theme: str | dict | None = None) -> Image.Image:
    pal = resolve_theme(theme, handle)
    ink, accent, faded_col = pal["ink"], pal["accent"], pal["faded"]
    kind = slide.get("kind", "text")
    canvas = make_background(index, pal).convert("RGBA")

    tl = Image.new("RGBA", (W, H), (0, 0, 0, 0))  # all text goes here, composited over objects
    d = ImageDraw.Draw(tl)

    # --- header
    hf = sans(25, 500)
    d.text((MARGIN, 92), handle, font=hf, fill=ink, anchor="ls")
    tf = sans(20, 500)
    d.text((W - MARGIN, 92), topic, font=tf, fill=ink, anchor="rs")

    # --- title block
    s_text, f_text, b_text = slide.get("script", ""), slide.get("faded", ""), slide.get("bold", "")
    is_cover = kind == "cover"
    top = 300 if is_cover else 270
    max_w = W - 2 * MARGIN - 20

    b_size = fit_size(b_text, lambda s: sans(s, 900), max_w, 220 if is_cover else 168, 70, -0.035)
    b_font = sans(b_size, 900)
    b_track = -0.035 * b_size
    if b_text and tracked_width(b_text, b_font, b_track) > max_w:
        ISSUES.append(f"slide {index + 1}: bold word too long: {b_text!r}")
    if s_text_too_long(slide.get("script", ""), max_w - 40):
        ISSUES.append(f"slide {index + 1}: script word too long: {slide.get('script')!r}")
    f_size = fit_size(f_text, lambda s: sans(s, 900), max_w, int(b_size * 0.78), 50, -0.03)
    f_font = sans(f_size, 900)
    s_size = fit_size(s_text, script, max_w - 40, 190 if is_cover else 150, 60)
    s_font = script(s_size)

    # vertical rhythm: script baseline -> faded baseline -> bold baseline (overlapping)
    s_base = top + int(s_size * 0.55)
    f_base = s_base + int(f_size * 0.62) if f_text else s_base
    b_base = (f_base + int(b_size * 0.80)) if f_text else (s_base + int(b_size * 0.92))
    if not s_text:
        f_base = top + f_size
        b_base = f_base + int(b_size * 0.8)

    title = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if f_text:
        fl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        fw = tracked_width(f_text, f_font, -0.03 * f_size)
        draw_tracked(fl, ((W - fw) / 2 + 24, f_base), f_text, f_font, faded_col + (255,), -0.03 * f_size)
        fl.putalpha(fl.getchannel("A").point(lambda v: int(v * 0.62)))
        title.alpha_composite(fl)
    if b_text:
        bw = tracked_width(b_text, b_font, b_track)
        draw_tracked(title, ((W - bw) / 2, b_base), b_text, b_font, accent + (255,), b_track)
    if s_text:
        sl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sl)
        sw = s_font.getlength(s_text)
        sx = (W - sw) / 2 - 30
        sd.text((sx, s_base), s_text, font=s_font, fill=ink + (255,), anchor="ls")
        # slight handwritten tilt around the word centre
        sl = sl.rotate(4, resample=Image.BICUBIC, center=(sx + sw / 2, s_base))
        title.alpha_composite(sl)
    tl.alpha_composite(title)

    title_bottom = b_base + int(b_size * 0.12) if b_text else s_base + 40

    # --- body
    body = slide.get("body", "")
    if body:
        size = 40 if kind != "cta" else 38
        while True:
            bf = sans(size, 500)
            lines = wrap(body, bf, 820)
            if len(lines) <= 7 or size <= 30:
                break
            size -= 2
        lh = int(size * 1.42)
        y = title_bottom + 90
        body_rect = [W, y - size, 0, y]
        for ln in lines:
            d.text((W / 2, y), ln, font=bf, fill=ink, anchor="ms")
            lw = bf.getlength(ln)
            body_rect[0] = min(body_rect[0], int(W / 2 - lw / 2))
            body_rect[2] = max(body_rect[2], int(W / 2 + lw / 2))
            body_rect[3] = y + int(size * 0.3)
            y += lh
        if body_rect[3] > H - 190 or lw > 820 + 4:
            ISSUES.append(f"slide {index + 1}: body text does not fit ({len(lines)} lines at {size}px)")
    else:
        body_rect = None

    # --- caption
    cap = slide.get("caption", "")
    if cap:
        cf = sans(24, 500)
        cap = cap if cap.startswith("[") else f"[{cap}]"
        cy = H - 92
        # light paper plate behind caption only when an object sits under it
        d.text((W / 2, cy), cap, font=cf, fill=ink, anchor="ms")

    # --- objects (drawn first so text sits on top, like the reference)
    objs = slide.get("objects", [])
    cap_text = slide.get("caption", "")
    cap_text = (cap_text if cap_text.startswith("[") else f"[{cap_text}]") if cap_text else ""
    avoid = [(MARGIN, 0, W - MARGIN, title_bottom + 10)]
    if body_rect:
        avoid.append((body_rect[0] - 24, body_rect[1] - 20, body_rect[2] + 24, body_rect[3] + 24))
    if cap_text:
        cw = sans(24, 500).getlength(cap_text)
        avoid.append((int(W / 2 - cw / 2 - 28), H - 92 - 34, int(W / 2 + cw / 2 + 28), H - 92 + 16))
    preset = COVER_PRESET if kind == "cover" else CTA_PRESET if kind == "cta" else TEXT_PRESETS[index % len(TEXT_PRESETS)]
    for i, o in enumerate(objs[:3]):
        if isinstance(o, str):
            cx, cy, w, rot = preset[min(i, len(preset) - 1)]
            paste_object(canvas, o, cx, cy, w, rot, avoid=avoid)
        else:
            paste_object(canvas, o["name"], o.get("x", 540), o.get("y", 1050), o.get("w", 500), o.get("rot", 0),
                         avoid=avoid)

    canvas.alpha_composite(tl)
    return canvas.convert("RGB")


def render_carousel(spec: dict, out_dir: str, names: list | None = None) -> list[str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    handle = spec.get("handle", "@studentswork.kz")
    topic = spec.get("topic", "")
    theme = spec.get("theme")
    slides = spec["slides"]
    all_text = handle + topic + "".join(
        "".join(str(s.get(k, "")) for k in ("script", "faded", "bold", "body", "caption")) for s in slides)
    check_glyphs(all_text)
    ISSUES.clear()
    paths = []
    for i, s in enumerate(slides):
        im = render_slide(s, handle, topic, i, len(slides), theme=theme)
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
