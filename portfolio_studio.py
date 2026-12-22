#!/usr/bin/env python3
"""Handmade PC/Desktop Portfolio & Client Reviews Studio (100% pure Pillow).

Automatically builds rotating 6-slide carousels and single showcase photos
from `assets/portfolio/` (pre-packed from Downloads/эссе works + anonymized
WhatsApp reviews) in 3 distinct, non-AI, handmade tactile account styles:

  * esse.slaid.kz    — Warm Sunlit Linen & Travertine Studio (Cormorant Garamond)
  * studentswork.kz  — Cool Sage Academic Archive (Playfair Display, thin frame)
  * pedagog_mektebi  — Warm Terracotta Craft Atelier (Lora serif, warm clay)

Zero Playwright / Chromium / numpy dependencies: runs cleanly inside the
existing Railway python:3.12-slim container with requests + pillow + fonttools.
"""
from __future__ import annotations

import json
import os
import random
import uuid
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT_DIR = Path(__file__).resolve().parent
FONTS_DIR = ROOT_DIR / "fonts"
ASSETS_DIR = Path(os.environ.get("PORTFOLIO_ASSETS_DIR", "") or (ROOT_DIR / "assets" / "portfolio"))

W, H = 1080, 1350
IMAC_SCREEN = (147, 549, 935, 1002)      # 789x454 (1.738)
MACBOOK_SCREEN = (237, 597, 849, 983)   # 613x387 (1.584)

ACCOUNT_STYLES = {
    "esse": {
        "handle": "@esse.slaid.kz",
        "prefix": "esse",
        "title_font": "CormorantGaramond.ttf",
        "ink": (36, 31, 27),
        "handle_ink": (36, 31, 27, 204),
        "card_bg": (252, 249, 244, 255),
        "card_border": None,
        "tape_rgba": (235, 224, 202, 188),
        "archival_frame": None,
        "tilt": True,
        "cta": "Тапсырыс беру: https://esseslaid.kz/order",
        "tag": "презентация",
    },
    "studentswork": {
        "handle": "@studentswork.kz",
        "prefix": "students",
        "title_font": "PlayfairDisplay.ttf",
        "ink": (22, 42, 33),
        "handle_ink": (22, 42, 33, 210),
        "card_bg": (246, 248, 245, 255),
        "card_border": (22, 42, 33, 48),
        "tape_rgba": None,
        "archival_frame": (22, 42, 33, 38),
        "tilt": False,
        "cta": "Тапсырыс WhatsApp арқылы: studentswork.kz/order",
        "tag": "студенттер",
    },
    "pedagog": {
        "handle": "@pedagog_mektebi",
        "prefix": "pedagog",
        "title_font": "Lora.ttf",
        "ink": (59, 30, 23),
        "handle_ink": (59, 30, 23, 210),
        "card_bg": (253, 247, 241, 255),
        "card_border": (140, 72, 48, 42),
        "tape_rgba": (224, 178, 150, 172),
        "archival_frame": None,
        "tilt": True,
        "cta": "Ашық сабақ пен материалдарға тапсырыс — профильдегі WhatsApp сілтемесінде",
        "tag": "мұғалімдер",
    },
}

_CAPTION_HOOKS = {
    "esse": [
        "Әр пән мен тақырыпқа арналған соңғы презентация, эссе және пікірлер",
        "Компьютер экранында таза оқылатын заманауи презентациялар жинағы",
        "Соңғы тапсырыстар мен студенттердің шынайы пікірлері",
        "Әр тақырыпқа бөлек дизайн — презентация, эссе және мақала үлгілері",
    ],
    "studentswork": [
        "Қорғауға дайын студенттік жобалар, сызбалар және пікірлер",
        "Дипломдық, курстық презентациялар мен нақты студент пікірлері",
        "Әр пән мен мамандыққа арнап нөлден жиналған соңғы жұмыстар",
        "Комиссия алдында сенімді қорғауға арналған нақты жұмыстар жинағы",
    ],
    "pedagog": [
        "Ашық сабаққа арналған презентациялар, көрнекіліктер және ұстаздар пікірі",
        "Мұғалімдерге арнап қолмен жасалған сабақ слайдтары мен материалдар",
        "Заманауи сабаққа дайын презентациялар, ойындар мен нақты кері байланыс",
        "Ұстаздардың уақытын үнемдейтін авторлық сабақ жинақтары",
    ],
}


def resolve_account_key(account_or_theme: str) -> str:
    s = str(account_or_theme or "").strip().lower().lstrip("@")
    if "pedagog" in s:
        return "pedagog"
    if "esse" in s:
        return "esse"
    return "studentswork"


def load_manifest() -> dict:
    mpath = ASSETS_DIR / "manifest.json"
    if not mpath.exists():
        return {"works": [], "reviews": []}
    try:
        return json.loads(mpath.read_text(encoding="utf-8"))
    except Exception:
        return {"works": [], "reviews": []}


_BUSINESS_KEYS = {"studentswork.kz": "studentswork", "esse.slaid.kz": "esse", "pedagog_mektebi": "pedagog"}


def auto_works_allowed(account):
    handle = account.lower().lstrip("@")
    return handle not in _BUSINESS_KEYS or os.getenv("AUTO_PORTFOLIO_WORKS", "0") == "1"


def _approved_reviews(account):
    key = _BUSINESS_KEYS.get(account.lower().lstrip("@"))
    if not key or os.getenv("SERVICE_PORTFOLIO_PHOTO", "1") != "1":
        return []
    # Explicit allowlist: eligibility in the manifest alone isn't consent.
    allowed = {v.strip() for v in os.getenv("APPROVED_REVIEWS_" + key.upper(), "").split(",") if v.strip()}
    selected = {}
    for row in load_manifest().get("reviews", []):
        if row.get("id") not in allowed or key not in (row.get("accounts") or []):
            continue
        path = (ASSETS_DIR / row["file"]).resolve()
        if path.parent == (ASSETS_DIR / "reviews").resolve() and path.is_file():
            selected[path] = row
    return list(selected.values())


def has_approved_reviews(account):
    return bool(_approved_reviews(account))


def render_approved_reviews(account, out_dir, recent):
    rows = _approved_reviews(account)
    if not rows:
        return None, []
    rng = random.Random()
    chosen = _pick_rotated(rows, recent, min(4, len(rows)), rng)
    key = _BUSINESS_KEYS[account.lower().lstrip("@")]
    image = render_reviews_4(key, rng.choice(["paper", "plaster"]), [ASSETS_DIR / row["file"] for row in chosen])
    image_id = uuid.uuid4().hex
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    image.save(Path(out_dir) / (image_id + ".png"), "PNG", optimize=True)
    return image_id, [row["id"] for row in chosen]


def has_portfolio_assets() -> bool:
    m = load_manifest()
    return bool(m.get("works")) and (ASSETS_DIR / "plates" / "esse_imac.jpg").exists()


def _font(filename: str, size: int) -> ImageFont.FreeTypeFont:
    p = FONTS_DIR / filename
    if not p.exists():
        p = FONTS_DIR / "Inter.ttf"
    try:
        return ImageFont.truetype(str(p), size)
    except Exception:
        return ImageFont.load_default()


def _draw_centered_text(
    canvas: Image.Image,
    text: str,
    y: int,
    font: ImageFont.FreeTypeFont,
    fill: tuple,
    letter_spacing: float = 0.0,
    shadow_rgba: tuple | None = None,
) -> None:
    dr = ImageDraw.Draw(canvas)
    if letter_spacing <= 0.1:
        bbox = dr.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        x = (W - tw) // 2
        if shadow_rgba:
            dr.text((x, y + 2), text, font=font, fill=shadow_rgba)
        dr.text((x, y), text, font=font, fill=fill)
        return
    widths = [dr.textlength(ch, font=font) for ch in text]
    total_w = sum(widths) + letter_spacing * max(0, len(text) - 1)
    x = (W - total_w) / 2.0
    for ch, cw in zip(text, widths):
        if shadow_rgba:
            dr.text((x, y + 2), ch, font=font, fill=shadow_rgba)
        dr.text((x, y), ch, font=font, fill=fill)
        x += cw + letter_spacing


def _paste_with_shadow(
    canvas: Image.Image,
    card: Image.Image,
    cx: int,
    cy: int,
    angle: float = 0.0,
    shadow_offset: tuple[int, int] = (0, 14),
    shadow_blur: int = 18,
    shadow_alpha: int = 44,
    tape_rgba: tuple | None = None,
    tape_pos: str = "top_center",
) -> None:
    """Paste a card centered at (cx, cy) with soft realistic drop shadow, tilt, and optional washi tape."""
    pad = shadow_blur * 2 + 24
    cw, ch = card.size

    # Build shadow from alpha channel
    sh = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    sh_alpha = card.getchannel("A").point(lambda v: int(v * shadow_alpha / 255))
    sh_fill = Image.new("RGBA", (cw, ch), (28, 22, 16, 255))
    sh_fill.putalpha(sh_alpha)
    sh.paste(sh_fill, (pad + shadow_offset[0], pad + shadow_offset[1]))
    sh = sh.filter(ImageFilter.GaussianBlur(shadow_blur))

    # Place card onto padded layer so rotation never clips
    layer = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    layer.paste(card, (pad, pad), card)

    if abs(angle) > 0.05:
        sh = sh.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        layer = layer.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)

    lx, ly = cx - sh.width // 2, cy - sh.height // 2
    canvas.alpha_composite(sh, (lx, ly))
    canvas.alpha_composite(layer, (cx - layer.width // 2, cy - layer.height // 2))

    if tape_rgba:
        tw, th = 68, 18
        tape = Image.new("RGBA", (tw + 12, th + 12), (0, 0, 0, 0))
        tdr = ImageDraw.Draw(tape)
        tdr.rectangle([6, 6, 6 + tw, 6 + th], fill=tape_rgba)
        t_ang = -4.0 if tape_pos == "top_center" else (-24.0 if tape_pos == "top_left" else 22.0)
        tape = tape.rotate(t_ang, resample=Image.Resampling.BICUBIC, expand=True)
        if tape_pos == "top_center":
            tx, ty = cx - tape.width // 2, cy - ch // 2 - tape.height // 2 + 4
        elif tape_pos == "top_left":
            tx, ty = cx - cw // 2 - 14, cy - ch // 2 - 12
        else:
            tx, ty = cx + cw // 2 - tape.width + 14, cy - ch // 2 - 12
        canvas.alpha_composite(tape, (tx, ty))


def _make_print_card(
    img_path: Path,
    target_w: int,
    style: dict,
    force_16x9: bool = True,
    max_h: int | None = None,
    border_px: int = 6,
    radius: int = 3,
) -> Image.Image:
    im = Image.open(img_path).convert("RGBA")
    if force_16x9:
        inner_w = target_w - border_px * 2
        inner_h = int(round(inner_w * 9 / 16))
        im = im.resize((inner_w, inner_h), Image.Resampling.LANCZOS)
    else:
        inner_w = target_w - border_px * 2
        inner_h = int(round(im.height * inner_w / max(im.width, 1)))
        if max_h and inner_h > max_h - border_px * 2:
            inner_h = max_h - border_px * 2
            inner_w = int(round(im.width * inner_h / max(im.height, 1)))
        im = im.resize((inner_w, inner_h), Image.Resampling.LANCZOS)

    cw = inner_w + border_px * 2
    ch = inner_h + border_px * 2
    card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    dr = ImageDraw.Draw(card)
    dr.rounded_rectangle(
        [0, 0, cw - 1, ch - 1],
        radius=radius,
        fill=style["card_bg"],
        outline=style["card_border"],
        width=1 if style["card_border"] else 0,
    )
    if radius > 4:
        mask = Image.new("L", (inner_w, inner_h), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, inner_w - 1, inner_h - 1], radius=max(2, radius - 4), fill=255)
        card.paste(im, (border_px, border_px), mask)
    else:
        card.paste(im, (border_px, border_px))
    return card


def _composite_into_device(plate_path: Path, slide_path: Path, box: tuple[int, int, int, int], radius: int = 4) -> Image.Image:
    plate = Image.open(plate_path).convert("RGBA")
    slide = Image.open(slide_path).convert("RGBA")
    x0, y0, x1, y1 = box
    bx0, by0 = max(0, x0 - 2), max(0, y0 - 2)
    bx1, by1 = min(plate.width - 1, x1 + 2), min(plate.height - 1, y1 + 2)
    bw, bh = bx1 - bx0 + 1, by1 - by0 + 1

    scr = Image.new("RGBA", (bw, bh), (17, 18, 21, 255))
    iw, ih = x1 - x0 + 1, y1 - y0 + 1
    sr = slide.width / max(slide.height, 1)
    br = iw / max(ih, 1)
    if br > sr:
        fh = ih
        fw = int(round(fh * sr))
    else:
        fw = iw - (4 if iw < 700 else 0)
        fh = int(round(fw / sr))
        if fh > ih:
            fh = ih
            fw = int(round(fh * sr))
    res = slide.resize((fw, fh), Image.Resampling.LANCZOS)
    scr.paste(res, ((bw - fw) // 2, (bh - fh) // 2))

    # Subtle matte-glass inner shadow (4px) + faint top-left sheen in pure Pillow
    sh_layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    sdr = ImageDraw.Draw(sh_layer)
    for k in range(5):
        sdr.rectangle([k, k, bw - 1 - k, bh - 1 - k], outline=(0, 0, 0, int(55 * (1.0 - k / 5.0))))
    sdr.polygon([(0, 0), (int(bw * 0.55), 0), (0, int(bh * 0.65))], fill=(255, 250, 240, 8))
    scr = Image.alpha_composite(scr, sh_layer)

    mask = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, bw - 1, bh - 1], radius=radius, fill=255)
    plate.paste(scr, (bx0, by0), mask)
    return plate


def _apply_archival_frame(canvas: Image.Image, style: dict) -> None:
    if style.get("archival_frame"):
        dr = ImageDraw.Draw(canvas)
        dr.rectangle([28, 28, W - 29, H - 29], outline=style["archival_frame"], width=1)


def render_device_plus_3(
    acc_key: str,
    device_kind: str,
    title: str,
    hero_slide: Path,
    pin_slides: list[Path],
) -> Image.Image:
    st = ACCOUNT_STYLES[acc_key]
    is_mb = device_kind == "mb"
    plate_path = ASSETS_DIR / "plates" / f"{st['prefix']}_{'mb' if is_mb else 'imac'}.jpg"
    box = MACBOOK_SCREEN if is_mb else IMAC_SCREEN
    canvas = _composite_into_device(plate_path, hero_slide, box, radius=3 if is_mb else 4)
    _apply_archival_frame(canvas, st)

    _draw_centered_text(canvas, title, 56, _font(st["title_font"], 74), st["ink"])

    # 3 crisp 16:9 interior slides pinned across the sunlit wall above the monitor/laptop
    card_w = 304
    gap = 24
    start_x = (W - (3 * card_w + 2 * gap)) // 2 + card_w // 2
    tilts = (-1.5, 0.7, 1.4) if st["tilt"] else (0.0, 0.0, 0.0)
    for i, sp in enumerate(pin_slides[:3]):
        card = _make_print_card(sp, card_w, st, force_16x9=True, border_px=6, radius=3)
        cx = start_x + i * (card_w + gap)
        cy = 276 + (6 if i == 1 else 0)
        _paste_with_shadow(
            canvas, card, cx, cy, angle=tilts[i],
            shadow_offset=(0, 10), shadow_blur=14, shadow_alpha=40,
            tape_rgba=st["tape_rgba"], tape_pos="top_center",
        )

    h_fill = (248, 243, 234, 236) if is_mb else st["handle_ink"]
    h_sh = (24, 15, 8, 120) if is_mb else None
    _draw_centered_text(canvas, st["handle"], H - 56, _font("Inter.ttf", 19), h_fill, letter_spacing=2.6, shadow_rgba=h_sh)
    return canvas.convert("RGB")


def render_flatlay_6(
    acc_key: str,
    surface_kind: str,
    title: str,
    slide_paths: list[Path],
) -> Image.Image:
    st = ACCOUNT_STYLES[acc_key]
    on_paper = surface_kind == "paper"
    plate_path = ASSETS_DIR / "plates" / f"{st['prefix']}_{surface_kind}.jpg"
    canvas = Image.open(plate_path).convert("RGBA")
    _apply_archival_frame(canvas, st)

    top_t = 122 if on_paper else 80
    bot_y = H - 138 if on_paper else H - 62
    _draw_centered_text(canvas, title, top_t, _font(st["title_font"], 76), st["ink"])

    card_w = 382 if on_paper else 442
    gap_x = 22
    gap_y = 22
    card_h = int(round((card_w - 12) * 9 / 16)) + 12
    x_left = (W - (2 * card_w + gap_x)) // 2 + card_w // 2
    y_top = (252 if on_paper else 218) + card_h // 2
    tilts = (-1.0, 0.9, 0.7, -0.9, -0.8, 1.0) if st["tilt"] else (0.0,) * 6

    for idx, sp in enumerate(slide_paths[:6]):
        r, c = divmod(idx, 2)
        card = _make_print_card(sp, card_w, st, force_16x9=True, border_px=6, radius=4 if acc_key == "pedagog" else 2)
        cx = x_left + c * (card_w + gap_x)
        cy = y_top + r * (card_h + gap_y)
        use_tape = st["tape_rgba"] if (idx in (0, 5) and st["tape_rgba"]) else None
        t_pos = "top_left" if idx == 0 else "top_right"
        _paste_with_shadow(
            canvas, card, cx, cy, angle=tilts[idx],
            shadow_offset=(0, 12), shadow_blur=16, shadow_alpha=42,
            tape_rgba=use_tape, tape_pos=t_pos,
        )

    _draw_centered_text(canvas, st["handle"], bot_y, _font("Inter.ttf", 19), st["handle_ink"], letter_spacing=2.6)
    return canvas.convert("RGB")


def render_handouts_3(acc_key: str, surface_kind: str, title: str, handout_paths: list[Path]) -> Image.Image:
    st = ACCOUNT_STYLES[acc_key]
    plate_path = ASSETS_DIR / "plates" / f"{st['prefix']}_{surface_kind}.jpg"
    canvas = Image.open(plate_path).convert("RGBA")
    _draw_centered_text(canvas, title, 122, _font(st["title_font"], 76), st["ink"])

    specs = [
        (handout_paths[0], 412, 340, 354, 388, -1.2, "top_left"),
        (handout_paths[2 % len(handout_paths)], 348, 520, 756, 560, 1.4, "top_right"),
        (handout_paths[1 % len(handout_paths)], 344, 510, 336, 860, 0.9, None),
    ]
    for sp, tw, mh, cx, cy, ang, tpos in specs:
        card = _make_print_card(sp, tw, st, force_16x9=False, max_h=mh, border_px=7, radius=8)
        _paste_with_shadow(
            canvas, card, cx, cy, angle=ang,
            shadow_offset=(0, 12), shadow_blur=16, shadow_alpha=42,
            tape_rgba=st["tape_rgba"] if tpos else None, tape_pos=tpos or "top_center",
        )

    _draw_centered_text(canvas, st["handle"], H - 138, _font("Inter.ttf", 19), st["handle_ink"], letter_spacing=2.6)
    return canvas.convert("RGB")


def render_reviews_4(acc_key: str, surface_kind: str, rev_paths: list[Path]) -> Image.Image:
    st = ACCOUNT_STYLES[acc_key]
    on_paper = surface_kind == "paper"
    plate_path = ASSETS_DIR / "plates" / f"{st['prefix']}_{surface_kind}.jpg"
    canvas = Image.open(plate_path).convert("RGBA")
    _apply_archival_frame(canvas, st)

    top_t = 118 if on_paper else 78
    bot_y = H - 134 if on_paper else H - 58
    _draw_centered_text(canvas, "Пікірлер", top_t, _font(st["title_font"], 76), st["ink"])

    col_w = 382 if on_paper else 446
    gap_x = 22
    gap_y = 20
    x_centers = [
        (W - (2 * col_w + gap_x)) // 2 + col_w // 2,
        (W - (2 * col_w + gap_x)) // 2 + col_w + gap_x + col_w // 2,
    ]
    y_start = 236 if on_paper else 204
    max_col_h = (bot_y - 34) - y_start
    tilts = (-1.0, 1.0, 0.8, -0.9) if st["tilt"] else (0.0,) * 4

    # Place 2 cards in left column (0, 2) and 2 in right column (1, 3)
    for col_idx, pair in enumerate([(0, 2), (1, 3)]):
        cur_y = y_start
        max_each = (max_col_h - gap_y) // 2
        for slot_idx in pair:
            if slot_idx >= len(rev_paths):
                continue
            card = _make_print_card(
                rev_paths[slot_idx], col_w, st,
                force_16x9=False, max_h=max_each, border_px=7, radius=14,
            )
            cy = cur_y + card.height // 2
            _paste_with_shadow(
                canvas, card, x_centers[col_idx], cy, angle=tilts[slot_idx],
                shadow_offset=(0, 12), shadow_blur=16, shadow_alpha=40,
            )
            cur_y += card.height + gap_y

    _draw_centered_text(canvas, st["handle"], bot_y, _font("Inter.ttf", 19), st["handle_ink"], letter_spacing=2.6)
    return canvas.convert("RGB")


def _pick_rotated(items: list[dict], recent_ids: list[str], count: int, rng: random.Random) -> list[dict]:
    recent = set(recent_ids or [])
    fresh = [x for x in items if x["id"] not in recent]
    used = [x for x in items if x["id"] in recent]
    rng.shuffle(fresh)
    rng.shuffle(used)
    pool = fresh + used
    if not pool:
        return []
    out = []
    while len(out) < count:
        out.extend(pool[: count - len(out)])
    return out[:count]


def _build_caption(acc_key: str, picked_works: list[dict], rng: random.Random) -> str:
    st = ACCOUNT_STYLES[acc_key]
    hook = rng.choice(_CAPTION_HOOKS[acc_key])
    bullets = []
    seen = set()
    for w in picked_works:
        t = w.get("title", "").strip()
        if t and t not in seen:
            seen.add(t)
            bullets.append(f"— {t}")
        if len(bullets) >= 4:
            break
    lines = [hook, "", *bullets, "", st["cta"]]
    return "\n".join(lines).rstrip(".")


def build_portfolio_carousel(
    account_or_theme: str,
    out_dir: str | Path,
    *,
    recent_works: list[str] | None = None,
    recent_reviews: list[str] | None = None,
    seed: int | None = None,
) -> dict:
    """Render a fresh 6-slide PC Portfolio + Client Reviews carousel into out_dir.

    Returns dict compatible with bot.cmd_carousel:
      {"ids": [...], "paths": [...], "spec": {...}, "used_works": [...], "used_reviews": [...]}
    """
    acc_key = resolve_account_key(account_or_theme)
    st = ACCOUNT_STYLES[acc_key]
    manifest = load_manifest()
    rng = random.Random(seed) if seed is not None else random.Random()

    all_works = manifest.get("works") or []
    acc_works = [w for w in all_works if acc_key in (w.get("accounts") or [])] or all_works
    slide_works = [w for w in acc_works if w.get("kind", "slides") == "slides"] or acc_works
    handout_works = [w for w in acc_works if w.get("kind") == "handouts"]

    all_revs = manifest.get("reviews") or []
    acc_revs = [r for r in all_revs if acc_key in (r.get("accounts") or [])] or all_revs

    picked_w = _pick_rotated(slide_works, recent_works or [], 6, rng)
    picked_r = _pick_rotated(acc_revs, recent_reviews or [], 8, rng)

    def slide_paths(work: dict) -> list[Path]:
        return [ASSETS_DIR / rel for rel in work.get("slides", []) if (ASSETS_DIR / rel).exists()]

    def rev_paths(revs: list[dict]) -> list[Path]:
        return [ASSETS_DIR / r["file"] for r in revs if (ASSETS_DIR / r["file"]).exists()]

    w0_s = slide_paths(picked_w[0])
    w1_s = slide_paths(picked_w[1])
    w2_s = slide_paths(picked_w[2])
    w3_s = slide_paths(picked_w[3])
    w4_s = slide_paths(picked_w[4])
    w5_s = slide_paths(picked_w[5])

    # Slide 1: Hero Device (iMac for esse/students, MacBook for pedagog) + 3 interior slides
    dev1 = "mb" if acc_key == "pedagog" else "imac"
    dev2 = "imac" if dev1 == "mb" else "mb"
    pins1 = (w0_s[1:4] if len(w0_s) >= 4 else (w0_s[1:] + w1_s))[:3]
    s1 = render_device_plus_3(acc_key, dev1, "Жұмыстар", w0_s[0], pins1)

    # Slide 2: Cotton paper 2x3 packed spread (6 real slides from works 1 & 2)
    flat2_slides = (w1_s[:3] + w2_s[:3] + w1_s[3:] + w2_s[3:])[:6]
    s2 = render_flatlay_6(acc_key, "paper", "Жұмыс", flat2_slides)

    # Slide 3: Second Device + 3 interior slides (Work 3)
    pins3 = (w3_s[1:4] if len(w3_s) >= 4 else (w3_s[1:] + w4_s))[:3]
    s3 = render_device_plus_3(acc_key, dev2, "Жұмыс", w3_s[0], pins3)

    # Slide 4: Plaster 2x3 packed spread (or real classroom handouts for pedagog!)
    if acc_key == "pedagog" and handout_works and rng.random() < 0.55:
        h_paths = slide_paths(handout_works[0])
        s4 = render_handouts_3(acc_key, "paper", "Жұмыс", h_paths)
        used_work_ids = [w["id"] for w in picked_w[:4]] + [handout_works[0]["id"]]
        caption_works = picked_w[:4] + [handout_works[0]]
    else:
        flat4_slides = (w4_s[:3] + w5_s[:3] + w4_s[3:] + w5_s[3:])[:6]
        s4 = render_flatlay_6(acc_key, "plaster", "Жұмыс", flat4_slides)
        used_work_ids = [w["id"] for w in picked_w[:6]]
        caption_works = picked_w[:6]

    # Slides 5 & 6: Real WhatsApp Reviews (4 + 4)
    rp = rev_paths(picked_r)
    s5 = render_reviews_4(acc_key, "paper", rp[:4])
    s6 = render_reviews_4(acc_key, "plaster", rp[4:8] if len(rp) >= 8 else rp[:4])

    out_path_dir = Path(out_dir)
    out_path_dir.mkdir(parents=True, exist_ok=True)
    ids: list[str] = []
    paths: list[str] = []
    for img in (s1, s2, s3, s4, s5, s6):
        img_id = f"pf_{acc_key}_{uuid.uuid4().hex[:10]}"
        fp = out_path_dir / f"{img_id}.png"
        img.save(fp, "PNG", optimize=True)
        ids.append(img_id)
        paths.append(str(fp))

    post_text = _build_caption(acc_key, caption_works, rng)
    topic = f"Портфолио: {caption_works[0]['title']}"
    spec = {
        "topic": topic,
        "post_text": post_text,
        "tag": st["tag"],
        "slides": [{"title": topic}],
        "portfolio": True,
    }
    return {
        "ids": ids,
        "paths": paths,
        "spec": spec,
        "used_works": used_work_ids,
        "used_reviews": [r["id"] for r in picked_r[:8]],
    }


def render_portfolio_photo(
    account_or_theme: str,
    out_dir: str | Path,
    *,
    recent_works: list[str] | None = None,
    recent_reviews: list[str] | None = None,
    mode: str = "auto",
    seed: int | None = None,
) -> tuple[str | None, list[str], list[str]]:
    """Render a single rich 1080x1350 handmade PC showcase photo (works or reviews).

    Returns (img_id, used_work_ids, used_review_ids).
    """
    if not has_portfolio_assets():
        return None, [], []
    acc_key = resolve_account_key(account_or_theme)
    manifest = load_manifest()
    rng = random.Random(seed) if seed is not None else random.Random()

    all_works = manifest.get("works") or []
    acc_works = [w for w in all_works if acc_key in (w.get("accounts") or [])] or all_works
    slide_works = [w for w in acc_works if w.get("kind", "slides") == "slides"] or acc_works
    all_revs = manifest.get("reviews") or []
    acc_revs = [r for r in all_revs if acc_key in (r.get("accounts") or [])] or all_revs

    if mode == "auto":
        mode = rng.choice(["device", "flatlay", "device", "reviews"])

    used_w: list[str] = []
    used_r: list[str] = []
    if mode == "reviews":
        picked_r = _pick_rotated(acc_revs, recent_reviews or [], 4, rng)
        rp = [ASSETS_DIR / r["file"] for r in picked_r if (ASSETS_DIR / r["file"]).exists()]
        img = render_reviews_4(acc_key, rng.choice(["paper", "plaster"]), rp)
        used_r = [r["id"] for r in picked_r]
    elif mode == "flatlay":
        picked_w = _pick_rotated(slide_works, recent_works or [], 2, rng)
        s_a = [ASSETS_DIR / x for x in picked_w[0]["slides"] if (ASSETS_DIR / x).exists()]
        s_b = [ASSETS_DIR / x for x in picked_w[1]["slides"] if (ASSETS_DIR / x).exists()]
        img = render_flatlay_6(acc_key, rng.choice(["paper", "plaster"]), "Жұмыс", (s_a[:3] + s_b[:3] + s_a[3:])[:6])
        used_w = [w["id"] for w in picked_w]
    else:
        picked_w = _pick_rotated(slide_works, recent_works or [], 2, rng)
        s_a = [ASSETS_DIR / x for x in picked_w[0]["slides"] if (ASSETS_DIR / x).exists()]
        s_b = [ASSETS_DIR / x for x in picked_w[1]["slides"] if (ASSETS_DIR / x).exists()]
        pins = (s_a[1:4] if len(s_a) >= 4 else (s_a[1:] + s_b))[:3]
        img = render_device_plus_3(acc_key, rng.choice(["imac", "mb"]), "Жұмыстар", s_a[0], pins)
        used_w = [picked_w[0]["id"]]

    out_path_dir = Path(out_dir)
    out_path_dir.mkdir(parents=True, exist_ok=True)
    img_id = f"pf_{acc_key}_{uuid.uuid4().hex[:10]}"
    img.save(out_path_dir / f"{img_id}.png", "PNG", optimize=True)
    return img_id, used_w, used_r
