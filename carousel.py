"""Photo-Editorial Brand-Aligned Carousel Renderer for Threads (1080x1350 PNG slides).

Design philosophy:
- Real 35mm documentary photography on Cover & blurred brand-tinted backdrop on CTA,
  combined with tactile magazine paper slides in the middle — ZERO AI cartoons or neon chrome.
- Brand-distinct aesthetics (no cloned templates across accounts):
    * studentswork / poster -> Crisp Ivory & Brand Deep Emerald (PlayfairDisplay + GolosText)
    * pedagog / journal     -> Warm Paper, Terracotta & Sage (PlayfairDisplay + GolosText)
    * esse / deck / zine    -> Alabaster & Architectural Teal (Inter + GolosText)
- Pure Kazakh UI labels, generous margins, rounded editorial cards, quiet folio numbers.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import photo_studio as ps

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"

W, H = 1080, 1350
MARGIN = 88

INTER_FONT = FONTS / "Inter.ttf"
PLAYFAIR_FONT = FONTS / "PlayfairDisplay.ttf"
CORMORANT_FONT = FONTS / "CormorantGaramond.ttf"
OSWALD_FONT = FONTS / "Oswald.ttf"
GOLOS_FONT = FONTS / "GolosText.ttf"
MONTSERRAT_FONT = FONTS / "Montserrat[wght].ttf"
MONO_FONT = FONTS / "IBMPlexMono-Medium.ttf"

SANS_FONT = INTER_FONT
GEO_FONT = GOLOS_FONT
SERIF_FONT = PLAYFAIR_FONT
SCRIPT_FONT = PLAYFAIR_FONT

STUDIO_FONT_PATHS = (INTER_FONT, PLAYFAIR_FONT, CORMORANT_FONT, GOLOS_FONT, MONTSERRAT_FONT)
ISSUES: list[str] = []


def strip_trailing_dot(text: str) -> str:
    s = str(text or "").rstrip()
    if s.endswith(".") and not s.endswith("..") and not s.lower().endswith("т.б."):
        s = s[:-1].rstrip()
    return s


# Compatibility palette registry mapped cleanly to photo_studio brand themes
PALETTES: dict[str, dict] = {
    "poster": {"variants": [{**ps.BRAND_THEMES["studentswork"], "dark": False}]},
    "journal": {"variants": [{**ps.BRAND_THEMES["pedagog"], "dark": False}]},
    "deck": {"variants": [{**ps.BRAND_THEMES["esse"], "dark": False}]},
    "zine": {"variants": [{**ps.BRAND_THEMES["esse"], "dark": False}]},
}


def resolve_design(theme: str | dict | None, handle: str = "") -> str:
    if isinstance(theme, dict):
        t = str(theme.get("name") or "").lower()
    else:
        t = str(theme or handle or "").lower()
    if "pedagog" in t or "journal" in t:
        return "journal"
    if "esse" in t or "deck" in t or "zine" in t:
        return "deck"
    return "poster"


def resolve_palette(design: str, palette_name: str | None = None, seed_key: str = "") -> dict:
    if design == "journal":
        pal = ps.get_theme("pedagog")
    elif design == "deck":
        pal = ps.get_theme("esse")
    else:
        pal = ps.get_theme("studentswork")
    pal["dark"] = False
    return pal


# ----------------------------------------------------------------- Fonts
def inter(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return ps.f_inter(size, weight)


def playfair(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return ps.f_playfair(size, weight)


def cormorant(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return ps.load_font(CORMORANT_FONT, size, weight)


def golos(size: int, weight: int = 500) -> ImageFont.FreeTypeFont:
    return ps.f_golos(size, weight)


def montserrat(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    return ps.f_montserrat(size, weight)


def mono(size: int = 20) -> ImageFont.FreeTypeFont:
    return ps.load_font(MONO_FONT, size, None)


def _display_fn(pal: dict, size: int, weight: int = 700, text: str = "") -> ImageFont.FreeTypeFont:
    return ps.f_display(pal, size, weight, text=text)


# ----------------------------------------------------------------- Rich Typography & Wrapping
def _split_accent_token(wd: str) -> tuple[str, str, str]:
    if not re.search(r"[\w%]", wd):
        return "", wd, ""
    m = re.match(r"^([«(\"]*)(.+?)([,.;:!?»)\-]*)$", wd)
    if not m or not re.search(r"[\w%]", m.group(2)):
        return "", wd, ""
    return m.group(1), m.group(2), m.group(3)


def _tok_width(wd: str, acc: bool, font, bold_font) -> float:
    if not acc:
        return font.getlength(wd)
    lead, core, trail = _split_accent_token(wd)
    return (
        (font.getlength(lead) if lead else 0.0)
        + bold_font.getlength(core)
        + (font.getlength(trail) if trail else 0.0)
    )


def _tokenize_rich(text: str) -> list[tuple[str, bool]]:
    tokens: list[tuple[str, bool]] = []
    pos = 0

    def _emit_plain(chunk: str, attach_prev: bool):
        if attach_prev and tokens and tokens[-1][0] != "\n":
            m_p = re.match(r"^([,.;:!?»)\-]+)", chunk)
            if m_p:
                tokens[-1] = (tokens[-1][0] + m_p.group(1), tokens[-1][1])
                chunk = chunk[len(m_p.group(1)):]
        for para_i, para in enumerate(chunk.split("\n")):
            if para_i > 0:
                tokens.append(("\n", False))
            for wd in para.split(" "):
                if wd:
                    tokens.append((wd, False))

    for m in re.finditer(r"\[([^\]]+)\]", text or ""):
        before = (text or "")[pos:m.start()]
        lead_open = ""
        m_op = re.search(r"(?:^|\s)([«(\"]+)$", before)
        if m_op:
            lead_open = m_op.group(1)
            before = before[:m_op.start(1)]
        _emit_plain(before, attach_prev=(pos > 0))
        inner = m.group(1)
        first_acc = True
        for para_i, para in enumerate(inner.split("\n")):
            if para_i > 0:
                tokens.append(("\n", False))
            for wd in para.split(" "):
                if wd:
                    if first_acc and lead_open:
                        wd = lead_open + wd
                        first_acc = False
                    tokens.append((wd, True))
        if first_acc and lead_open:
            tokens.append((lead_open, False))
        pos = m.end()
    _emit_plain((text or "")[pos:], attach_prev=(pos > 0))
    return tokens


def wrap_rich(text: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[list[tuple[str, bool]]]:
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


def wrap_plain(text: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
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
        widths = [_tok_width(wd, acc, font, bold_font) for wd, acc in ln]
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
            lead_i, _, _ = _split_accent_token(ln[i][0])
            _, _, trail_j = _split_accent_token(ln[j][0])
            lead_i_w = font.getlength(lead_i) if lead_i else 0.0
            trail_j_w = font.getlength(trail_j) if trail_j else 0.0
            run_w = sum(widths[k] for k in range(i, j + 1)) + space_w * (j - i)
            ascent, descent = bold_font.getmetrics()
            px0 = int(cur_x + lead_i_w - 8)
            px1 = int(cur_x + run_w - trail_j_w + 8)
            py0 = int(cur_y + 2)
            py1 = int(cur_y + ascent + descent - 2)
            if underline_accent:
                d.rectangle([px0 + 6, py1 - 2, px1 - 6, py1 + 2], fill=accent)
            elif pill_fill is not None:
                d.rounded_rectangle([px0, py0, px1, py1], radius=8, fill=pill_fill)
            for k in range(i, j + 1):
                lead_k, core_k, trail_k = _split_accent_token(ln[k][0])
                fill_col = pill_ink if (pill_fill is not None and not underline_accent) else accent
                if lead_k:
                    d.text((cur_x, cur_y), lead_k, font=font, fill=ink, anchor="la")
                    cur_x += font.getlength(lead_k)
                d.text((cur_x, cur_y), core_k, font=bold_font, fill=fill_col, anchor="la")
                cur_x += bold_font.getlength(core_k)
                if trail_k:
                    d.text((cur_x, cur_y), trail_k, font=font, fill=ink, anchor="la")
                    cur_x += font.getlength(trail_k)
                cur_x += space_w
            i = j + 1
        cur_y += line_height
    return cur_y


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
    if not out.get("num") and 0 < idx < total - 1:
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
        for sk in ("value", "num", "label"):
            if sk in st:
                st[sk] = strip_trailing_dot(st[sk])
        out["stat"] = st
    if isinstance(out.get("quote"), dict):
        out["quote"] = {k: strip_trailing_dot(v) for k, v in out["quote"].items()}
    elif isinstance(out.get("quote"), str):
        out["quote"] = strip_trailing_dot(out["quote"])
    if isinstance(out.get("proof"), dict):
        out["proof"] = {k: strip_trailing_dot(v) for k, v in out["proof"].items()}
    return out


def check_glyphs(text: str):
    from fontTools.ttLib import TTFont

    missing = set()
    for fpath in (INTER_FONT, GOLOS_FONT, CORMORANT_FONT):
        if not fpath.exists():
            continue
        cmap = TTFont(str(fpath)).getBestCmap()
        miss = {c for c in text if not c.isspace() and ord(c) not in cmap}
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
        # Reader-facing words (title + subtitle + body + bullets + compare +
        # stat + quote + proof) must fit 28 words/slide — same cap as the
        # bot-side CAR_MAX_WORDS check, so a spec cannot pass lint here and
        # fail later in the post pipeline. Kicker/num/caption are not counted.
        readable = [title, str(sl.get("subtitle") or ""), body]
        readable += [str(b) for b in bullets] if isinstance(bullets, list) else []
        if isinstance(cmp, dict):
            readable += [str(cmp.get("bad") or ""), str(cmp.get("good") or "")]
        if isinstance(st, dict):
            readable += [str(st.get("value") or ""), str(st.get("label") or "")]
        if isinstance(qt, dict):
            readable += [str(qt.get("text") or "")]
        elif qt:
            readable += [str(qt)]
        if isinstance(pf, dict):
            # Same definition as bot._car_slide_words: only the before/after
            # texts count, metric/labels are display chrome, brackets ignored.
            readable += [str(pf.get("before") or ""), str(pf.get("after") or "")]
        n_words = len(re.sub(r"[\[\]]", "", " ".join(readable)).split())
        if n_words > 28:
            out.append(f"slide {i}: too many words ({n_words}, max 28)")
        if 1 < i < len(slides) and not body and not bullets and not cmp and not st and not qt and not pf:
            out.append(f"slide {i}: value slide without content (body/bullets/compare/stat/quote/proof)")
        txt = " ".join(
            [
                title,
                body,
                str(sl.get("caption", "")),
                " ".join(bullets),
                str(st.get("label", "")) if isinstance(st, dict) else "",
                str(qt.get("text", "")) if isinstance(qt, dict) else str(qt or ""),
                " ".join(str(v) for v in pf.values()) if isinstance(pf, dict) else "",
            ]
        )
        letters = [c for c in txt if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) > 0.45 * len(letters) and len(letters) > 10:
            out.append(f"slide {i}: too many capitals")
    return out


# ----------------------------------------------------------------- Clean Editorial Helpers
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


def _draw_quiet_header(d: ImageDraw.ImageDraw, pal: dict, handle: str, topic: str, kicker: str):
    h_txt = "@" + str(handle or "").lstrip("@")
    right = strip_trailing_dot(kicker or topic or "")
    if len(right) > 36:
        right = right[:35].rstrip() + "…"
    d.text((MARGIN, MARGIN + 10), h_txt, font=golos(23, 600), fill=pal["ink"], anchor="la")
    if right:
        d.text((W - MARGIN, MARGIN + 10), right, font=golos(22, 500), fill=pal["muted"], anchor="ra")
    d.line([(MARGIN, MARGIN + 52), (W - MARGIN, MARGIN + 52)], fill=pal["border"], width=1)


def _draw_quiet_footer(d: ImageDraw.ImageDraw, pal: dict, idx: int, total: int, caption: str):
    foot_y = H - MARGIN - 28
    d.line([(MARGIN, foot_y - 24), (W - MARGIN, foot_y - 24)], fill=pal["border"], width=1)
    cap = strip_trailing_dot(caption or "")
    if len(cap) > 46:
        cap = cap[:45].rstrip() + "…"
    if cap:
        d.text((MARGIN, foot_y), cap, font=golos(23, 500), fill=pal["muted"], anchor="lm")
    d.text((W - MARGIN, foot_y), f"{idx + 1} / {total}", font=inter(22, 600), fill=pal["accent"], anchor="rm")


# ----------------------------------------------------------------- Rich Content Blocks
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
    bad_lbl = strip_trailing_dot(cmp.get("bad_label") or "Қате")
    good_lbl = strip_trailing_dot(cmp.get("good_label") or "Дұрыс")
    bad_txt = strip_trailing_dot(cmp.get("bad") or "")
    good_txt = strip_trailing_dot(cmp.get("good") or "")

    # Side-by-side rounded comparison cards for Swiss Deck when text fits cleanly
    if design == "deck" and len(bad_txt) <= 135 and len(good_txt) <= 135:
        gap = 20
        cw = (w - gap) // 2
        pad = 32
        bf = golos(32, 500)
        bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
        bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
        lh = int(bf.size * 1.42)
        if max(len(bl_bad), len(bl_good)) > 6 or max(len(bl_bad), len(bl_good)) * lh + 150 > bottom_limit - y:
            bf = golos(26, 500)
            bl_bad = wrap_rich(bad_txt, bf, cw - pad * 2)
            bl_good = wrap_rich(good_txt, bf, cw - pad * 2)
            lh = int(bf.size * 1.42)
        tot_h = min(bottom_limit - y, max(380, max(len(bl_bad), len(bl_good)) * lh + 150))
        d.rounded_rectangle([x, y, x + cw, y + tot_h], radius=18, fill=pal["card2"], outline=pal["border"], width=1)
        d.rounded_rectangle([x + cw + gap, y, x + w, y + tot_h], radius=18, fill=pal["card"], outline=pal["good"], width=2)
        bw_bad = int(inter(19, 700).getlength(bad_lbl)) + 28
        bw_good = int(inter(19, 700).getlength(good_lbl)) + 28
        d.rounded_rectangle([x + pad, y + 28, x + pad + bw_bad, y + 62], radius=10, fill=pal["bad"])
        d.text((x + pad + 14, y + 45), bad_lbl, font=inter(19, 700), fill=(255, 255, 255), anchor="lm")
        d.rounded_rectangle([x + cw + gap + pad, y + 28, x + cw + gap + pad + bw_good, y + 62], radius=10, fill=pal["good"])
        d.text((x + cw + gap + pad + 14, y + 45), good_lbl, font=inter(19, 700), fill=(255, 255, 255), anchor="lm")
        ty_bad = y + 84 + max(10, (tot_h - 108 - len(bl_bad) * lh) // 2)
        ty_good = y + 84 + max(10, (tot_h - 108 - len(bl_good) * lh) // 2)
        draw_rich_lines(
            canvas, bl_bad, x + pad, ty_bad, cw - pad * 2, bf, golos(bf.size, 700),
            pal["muted"], pal["bad"], None, pal["ink"], lh, align="left",
        )
        draw_rich_lines(
            canvas, bl_good, x + cw + gap + pad, ty_good, cw - pad * 2, bf, golos(bf.size, 700),
            pal["ink"], pal["good"], None, pal["ink"], lh, align="left",
        )
        return y + tot_h

    items = [
        (bad_lbl, bad_txt, pal["bad"], pal["card2"], pal["muted"]),
        (good_lbl, good_txt, pal["good"], pal["card"], pal["ink"]),
    ]
    items = [it for it in items if it[1]]
    if not items:
        return y
    pad = 38
    gap = 28
    avail = bottom_limit - y
    for sz in (34, 30, 26):
        bf = golos(sz, 500)
        lh = int(sz * 1.42)
        wrapped = [wrap_rich(it[1], bf, w - pad * 2) for it in items]
        heights = [max(185, 80 + len(lns) * lh + 30) for lns in wrapped]
        if sum(heights) + gap * max(0, len(items) - 1) <= avail or sz == 26:
            break
    cur_y = y
    last_bot = y
    for (lbl, txt, rule_col, bg_col, txt_col), lines, bh in zip(items, wrapped, heights):
        d.rounded_rectangle([x, cur_y, x + w, cur_y + bh], radius=18, fill=bg_col, outline=pal["border"], width=1)
        bw = int(inter(19, 700).getlength(lbl)) + 28
        d.rounded_rectangle([x + pad, cur_y + 24, x + pad + bw, cur_y + 58], radius=10, fill=rule_col)
        d.text((x + pad + 14, cur_y + 41), lbl, font=inter(19, 700), fill=(255, 255, 255), anchor="lm")
        ty = cur_y + 72 + max(10, (bh - 96 - len(lines) * lh) // 2)
        draw_rich_lines(
            canvas, lines, x + pad, ty, w - pad * 2, bf, golos(bf.size, 700),
            txt_col, rule_col, None, pal["ink"], lh, align="left", underline_accent=True,
        )
        last_bot = cur_y + bh
        cur_y = last_bot + gap
    if last_bot > bottom_limit:
        ISSUES.append("compare block overflow")
    return last_bot


def _draw_proof_block(
    canvas: Image.Image,
    proof: dict,
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    pal: dict,
) -> int:
    d = ImageDraw.Draw(canvas)
    before_lbl = strip_trailing_dot(proof.get("before_label") or "Бұрын")
    after_lbl = strip_trailing_dot(proof.get("after_label") or "Кейін")
    before_txt = strip_trailing_dot(proof.get("before") or "")
    after_txt = strip_trailing_dot(proof.get("after") or "")
    metric = strip_trailing_dot(proof.get("metric") or "")

    cur_y = y
    last_bot = y
    gap = 24
    if metric:
        mh = 84
        d.rounded_rectangle([x, cur_y, x + w, cur_y + mh], radius=16, fill=pal["accent_soft"], outline=pal["border"], width=1)
        d.text((x + 28, cur_y + mh // 2), "Нақты нәтиже", font=inter(21, 600), fill=pal["accent"], anchor="lm")
        mf_sz = 32
        while mf_sz > 22 and inter(mf_sz, 700).getlength(metric) > w - 250:
            mf_sz -= 2
        d.text((x + w - 28, cur_y + mh // 2), metric, font=inter(mf_sz, 700), fill=pal["ink"], anchor="rm")
        last_bot = cur_y + mh
        cur_y = last_bot + gap

    pad = 34
    bf = golos(30, 500)
    b_lines, a_lines = [], []
    for sz in (34, 32, 30, 28, 26, 24):
        bf = golos(sz, 500)
        b_lines = wrap_rich(before_txt, bf, w - pad * 2) if before_txt else []
        a_lines = wrap_rich(after_txt, bf, w - pad * 2) if after_txt else []
        lh = int(sz * 1.38)
        est_h = (
            (max(170, 74 + len(b_lines) * lh + 28) if b_lines else 0)
            + (gap if (b_lines and a_lines) else 0)
            + (max(170, 74 + len(a_lines) * lh + 28) if a_lines else 0)
        )
        if cur_y + est_h <= bottom_limit or sz == 24:
            break
    lh = int(bf.size * 1.38)

    if b_lines:
        bh = max(170, 74 + len(b_lines) * lh + 28)
        d.rounded_rectangle([x, cur_y, x + w, cur_y + bh], radius=18, fill=pal["card2"], outline=pal["border"], width=1)
        bw = int(inter(18, 700).getlength(before_lbl)) + 26
        d.rounded_rectangle([x + pad, cur_y + 20, x + pad + bw, cur_y + 52], radius=9, fill=pal["bad"])
        d.text((x + pad + 13, cur_y + 36), before_lbl, font=inter(18, 700), fill=(255, 255, 255), anchor="lm")
        ty = cur_y + 66 + max(8, (bh - 88 - len(b_lines) * lh) // 2)
        draw_rich_lines(
            canvas, b_lines, x + pad, ty, w - pad * 2, bf, golos(bf.size, 700),
            pal["muted"], pal["bad"], None, pal["ink"], lh, align="left",
        )
        last_bot = cur_y + bh
        cur_y = last_bot + gap

    if a_lines:
        ah = max(170, 74 + len(a_lines) * lh + 28)
        d.rounded_rectangle([x, cur_y, x + w, cur_y + ah], radius=18, fill=pal["card"], outline=pal["good"], width=2)
        bw = int(inter(18, 700).getlength(after_lbl)) + 26
        d.rounded_rectangle([x + pad, cur_y + 20, x + pad + bw, cur_y + 52], radius=9, fill=pal["good"])
        d.text((x + pad + 13, cur_y + 36), after_lbl, font=inter(18, 700), fill=(255, 255, 255), anchor="lm")
        ty = cur_y + 66 + max(8, (ah - 88 - len(a_lines) * lh) // 2)
        draw_rich_lines(
            canvas, a_lines, x + pad, ty, w - pad * 2, bf, golos(bf.size, 700),
            pal["ink"], pal["good"], None, pal["ink"], lh, align="left", underline_accent=True,
        )
        last_bot = cur_y + ah

    if last_bot > bottom_limit:
        ISSUES.append("proof block overflow")
    return last_bot


def _draw_bullets_block(
    canvas: Image.Image,
    bullets: list[str],
    x: int,
    y: int,
    w: int,
    bottom_limit: int,
    pal: dict,
    style: str = "cards",
) -> int:
    d = ImageDraw.Draw(canvas)
    items = [strip_trailing_dot(b) for b in bullets[:5] if str(b).strip()]
    if not items:
        return y

    if style == "bento" and len(items) == 4 and max(len(it) for it in items) <= 85:
        gap = 22
        cw = (w - gap) // 2
        bf = golos(30, 500)
        lh = int(30 * 1.38)
        wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        if max(len(wl) for wl in wrapped) > 5:
            bf = golos(26, 500)
            lh = int(26 * 1.38)
            wrapped = [wrap_rich(it, bf, cw - 52) for it in items]
        r1h = max(205, max(len(wrapped[0]), len(wrapped[1])) * lh + 108)
        r2h = max(205, max(len(wrapped[2]), len(wrapped[3])) * lh + 108)
        if y + r1h + gap + r2h <= bottom_limit:
            coords = [
                (x, y, cw, r1h),
                (x + cw + gap, y, cw, r1h),
                (x, y + r1h + gap, cw, r2h),
                (x + cw + gap, y + r1h + gap, cw, r2h),
            ]
            for idx_b, ((bx, by, bw, bh), wlines) in enumerate(zip(coords, wrapped)):
                d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=18, fill=pal["card"], outline=pal["border"], width=1)
                d.rounded_rectangle([bx + 24, by + 22, bx + 72, by + 62], radius=10, fill=pal["accent_soft"])
                d.text((bx + 48, by + 42), f"0{idx_b + 1}", font=inter(21, 700), fill=pal["accent"], anchor="mm")
                ty = by + 74 + max(8, (bh - 92 - len(wlines) * lh) // 2)
                draw_rich_lines(
                    canvas, wlines, bx + 24, ty, bw - 48, bf, golos(bf.size, 700),
                    pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
                )
            return y + r1h + gap + r2h

    avail = bottom_limit - y
    gap = 20
    min_row = 130 if len(items) <= 3 else 96
    font_size = 36 if len(items) <= 3 else 31
    while font_size >= 24:
        bf = golos(font_size, 500)
        lh = int(font_size * 1.38)
        wrapped = [wrap_rich(it, bf, w - 124) for it in items]
        heights = [max(min_row, len(wl) * lh + 48) for wl in wrapped]
        if sum(heights) + gap * max(0, len(items) - 1) <= avail or font_size == 24:
            break
        font_size -= 2

    cur_y = y
    last_bot = y
    for i, (wl, row_h) in enumerate(zip(wrapped, heights)):
        d.rounded_rectangle([x, cur_y, x + w, cur_y + row_h], radius=16, fill=pal["card"], outline=pal["border"], width=1)
        pill_cy = cur_y + row_h // 2
        d.rounded_rectangle([x + 22, pill_cy - 22, x + 70, pill_cy + 22], radius=10, fill=pal["accent_soft"])
        d.text((x + 46, pill_cy), f"0{i + 1}", font=inter(21, 700), fill=pal["accent"], anchor="mm")
        ty = cur_y + max(18, (row_h - len(wl) * lh) // 2)
        draw_rich_lines(
            canvas, wl, x + 90, ty, w - 114, bf, golos(font_size, 700),
            pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
        )
        last_bot = cur_y + row_h
        cur_y = last_bot + gap
    if last_bot > bottom_limit:
        ISSUES.append("bullets overflow bottom")
    return last_bot


def _draw_stat_block(canvas: Image.Image, stat: dict, x: int, y: int, w: int, pal: dict) -> int:
    d = ImageDraw.Draw(canvas)
    val = str(stat.get("value") or stat.get("num") or "").strip()
    lbl = strip_trailing_dot(stat.get("label") or "")
    v_size = 96 if len(val) <= 7 else (76 if len(val) <= 12 else 58)
    vf = inter(v_size, 800)
    lf = golos(28, 500)
    llines = wrap_plain(lbl, lf, w - 72)
    lh = int(28 * 1.38)
    ascent, descent = vf.getmetrics()
    vh = ascent + descent
    box_h = 44 + vh + 24 + max(1, len(llines)) * lh + 34
    d.rounded_rectangle([x, y, x + w, y + box_h], radius=20, fill=pal["card"], outline=pal["border"], width=1)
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
    has_tenge = "₸" in qtxt
    qf = cormorant(40, 600) if has_tenge else playfair(40, 600)
    qlines = wrap_rich(qtxt, qf, w - 84)
    if len(qlines) > 6:
        qf = cormorant(34, 600) if has_tenge else playfair(34, 600)
        qlines = wrap_rich(qtxt, qf, w - 84)
    lh = int(qf.size * 1.35)
    body_h = len(qlines) * lh
    box_h = 96 + body_h + (56 if qauth else 28)
    d.rounded_rectangle([x, y, x + w, y + box_h], radius=20, fill=pal["card"], outline=pal["border"], width=1)
    d.rectangle([x + 36, y + 30, x + 96, y + 36], fill=pal["accent"])
    q_bold = cormorant(qf.size, 700) if has_tenge else playfair(qf.size, 800)
    q_bot = draw_rich_lines(
        canvas, qlines, x + 44, y + 72, w - 88, qf, q_bold,
        pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
    )
    if qauth:
        d.text((x + 44, q_bot + 16), f"— {qauth}", font=golos(22, 500), fill=pal["muted"], anchor="la")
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
    size = 40
    pad = 48 if boxed else 0
    while size >= 26:
        bf = golos(size, 400)
        blines = wrap_rich(body, bf, w - pad * 2)
        lh = int(size * 1.48)
        card_h = max(260, len(blines) * lh + pad * 2)
        if y + card_h <= bottom_lim - 20 or size == 26:
            break
        size -= 2
    if boxed:
        d.rounded_rectangle([x, y, x + w, y + card_h], radius=20, fill=pal["card"], outline=pal["border"], width=1)
        ty = y + max(pad, (card_h - len(blines) * lh) // 2)
    else:
        ty = y + 8
    draw_rich_lines(
        canvas, blines, x + pad, ty, w - pad * 2, bf, golos(size, 700),
        pal["ink"], pal["accent"], None, pal["ink"], lh, align="left", underline_accent=True,
    )
    return y + (card_h if boxed else len(blines) * lh + 20)


# ----------------------------------------------------------------- Content Slide Renderer
def _draw_content_body(
    canvas: Image.Image,
    sl: dict,
    idx: int,
    pal: dict,
    design: str,
    b_style: str,
    top_y: int,
    bottom_lim: int,
) -> int:
    d = ImageDraw.Draw(canvas)
    inner_w = W - 2 * MARGIN
    num = sl.get("num") or f"{idx:02d}"

    # Soft editorial slide number pill
    d.rounded_rectangle([MARGIN, top_y, MARGIN + 68, top_y + 42], radius=12, fill=pal["accent_soft"])
    d.text((MARGIN + 34, top_y + 21), num, font=inter(22, 700), fill=pal["accent"], anchor="mm")

    t_bot = _draw_title_highlighted(
        canvas,
        sl.get("title") or "",
        lambda s: _display_fn(pal, s, 700, text=sl.get("title") or ""),
        MARGIN,
        top_y + 66,
        inner_w,
        66,
        38,
        pal["ink"],
        pal["accent"],
        pal["accent_ink"],
        highlight_bg=None,
        align="left",
        max_lines=3,
        line_gap=1.13,
    )
    body_y = max(t_bot + 30, top_y + 158)

    if sl.get("compare"):
        return _draw_compare_block(canvas, sl["compare"], MARGIN, body_y, inner_w, bottom_lim, pal, design)
    if sl.get("proof"):
        return _draw_proof_block(canvas, sl["proof"], MARGIN, body_y, inner_w, bottom_lim, pal)
    if sl.get("bullets"):
        return _draw_bullets_block(canvas, sl["bullets"], MARGIN, body_y, inner_w, bottom_lim, pal, style=b_style)
    if sl.get("quote"):
        q_bot = _draw_quote_block(canvas, sl["quote"], MARGIN, body_y, inner_w, pal)
        if sl.get("stat") and q_bot + 230 < bottom_lim:
            return _draw_stat_block(canvas, sl["stat"], MARGIN, q_bot + 24, inner_w, pal)
        return q_bot
    if sl.get("stat") and not sl.get("body"):
        return _draw_stat_block(canvas, sl["stat"], MARGIN, body_y, inner_w, pal)
    body = sl.get("body") or ""
    reserve_stat = 290 if sl.get("stat") else 0
    c_bot = _draw_body_plate(canvas, body, MARGIN, body_y, inner_w, bottom_lim - reserve_stat, pal, boxed=True)
    if sl.get("stat") and c_bot + 230 < bottom_lim:
        return _draw_stat_block(canvas, sl["stat"], MARGIN, c_bot + 24, inner_w, pal)
    return c_bot


def _render_content_slide(
    canvas: Image.Image,
    sl: dict,
    idx: int,
    pal: dict,
    design: str,
    rnd: random.Random,
):
    b_style = "bento" if (design == "deck" and len(sl.get("bullets") or []) == 4 and rnd.random() < 0.6) else "cards"
    top_y = MARGIN + 82
    zone_top = MARGIN + 78
    zone_bot = H - MARGIN - 64
    zone_h = zone_bot - zone_top

    # Pass 1: measure total vertical footprint on an off-screen scratch canvas
    issues_before = len(ISSUES)
    measure_canvas = Image.new("RGB", (W, H), pal["bg"])
    end_y = _draw_content_body(measure_canvas, sl, idx, pal, design, b_style, top_y, zone_bot)
    del ISSUES[issues_before:]

    content_h = max(0, end_y - top_y)
    shift = 0
    if end_y < zone_bot and content_h < zone_h:
        shift = min(zone_bot - end_y, max(0, int((zone_h - content_h) * 0.44)))

    # Pass 2: render directly onto canvas with balanced vertical centering
    _draw_content_body(canvas, sl, idx, pal, design, b_style, top_y + shift, zone_bot)


# ----------------------------------------------------------------- Cover & CTA Engines (Real Photo Editorial)
def _render_cover(
    canvas: Image.Image,
    sl: dict,
    handle: str,
    topic: str,
    total: int,
    pal: dict,
    photo_path: Path | None,
) -> Image.Image:
    inner_w = W - 2 * MARGIN
    title = sl.get("title") or ""
    sub = sl.get("subtitle") or ""
    kicker = strip_trailing_dot(sl.get("kicker") or topic or pal["eyebrow"])
    h_txt = "@" + str(handle or "").lstrip("@")

    if photo_path and photo_path.exists():
        raw = Image.open(photo_path).convert("RGB")
        photo = ImageOps.fit(raw, (W, H), method=Image.Resampling.LANCZOS)
        canvas = ps.apply_scrim(
            photo,
            rgb=pal["scrim_rgb"],
            top_alpha=120,
            mid_alpha=95,
            bot_alpha=250,
            mid_y=0.30,
        )
        d = ImageDraw.Draw(canvas)
        white = (252, 250, 246)
        soft_white = (224, 228, 224)

        kf = inter(21, 700)
        kw = int(kf.getlength(kicker)) + 44
        d.rounded_rectangle([MARGIN, MARGIN, MARGIN + kw, MARGIN + 50], radius=25, fill=pal["accent"])
        d.text((MARGIN + 22, MARGIN + 25), kicker, font=kf, fill=pal["accent_ink"], anchor="lm")
        d.text((W - MARGIN, MARGIN + 25), h_txt, font=golos(23, 600), fill=white, anchor="rm")

        # Measure bottom-up cleanly so headline & subtitle never clip
        title_size = 86
        while title_size >= 46:
            tf = _display_fn(pal, title_size, 800, text=title)
            plain_l = wrap_plain(title, tf, inner_w)
            rich_l = wrap_rich(title, tf, inner_w)
            if len(rich_l) <= 4 and max((tf.getlength(l) for l in plain_l), default=0) <= inner_w + 4:
                break
            title_size -= 4
        tf = _display_fn(pal, title_size, 800, text=title)
        tlh = int(title_size * 1.12)
        rich_title = wrap_rich(title, tf, inner_w)

        sf = golos(30, 500)
        sub_lines = wrap_plain(sub, sf, inner_w)[:2] if sub else []
        sub_h = len(sub_lines) * 42

        y = H - MARGIN - 28
        d.text((MARGIN, y), strip_trailing_dot(sl.get("caption") or "сақтап ал"), font=golos(26, 600), fill=white, anchor="lb")
        d.text((W - MARGIN, y), f"1 / {total}", font=inter(25, 700), fill=pal["dark_accent"], anchor="rb")
        y -= 48
        d.line([(MARGIN, y), (W - MARGIN, y)], fill=pal["dark_muted"], width=1)
        y -= 26
        if sub_lines:
            y -= sub_h
            for i_s, sln in enumerate(sub_lines):
                d.text((MARGIN, y + i_s * 42), sln, font=sf, fill=soft_white, anchor="la")
            y -= 24
        y -= len(rich_title) * tlh
        draw_rich_lines(
            canvas, rich_title, MARGIN, y, inner_w, tf, tf,
            white, pal["dark_accent"], None, white, tlh, align="left", underline_accent=True,
        )
        d.rectangle([MARGIN, y - 24, MARGIN + 78, y - 18], fill=pal["dark_accent"])
        return canvas

    # Typographic editorial cover fallback (when photo=False)
    d = ImageDraw.Draw(canvas)
    _draw_quiet_header(d, pal, handle, topic, kicker)
    d.rounded_rectangle([MARGIN, MARGIN + 120, W - MARGIN, 980], radius=24, fill=pal["card"], outline=pal["border"], width=1)
    d.rectangle([MARGIN + 52, MARGIN + 184, MARGIN + 130, MARGIN + 192], fill=pal["accent"])
    t_bot = _draw_title_highlighted(
        canvas, title, lambda s: _display_fn(pal, s, 800, text=title),
        MARGIN + 52, MARGIN + 230, inner_w - 104,
        88, 46, pal["ink"], pal["accent"], pal["accent_ink"],
        highlight_bg=pal["accent_soft"], align="left", max_lines=4, line_gap=1.12,
    )
    if sub:
        sf = golos(30, 500)
        slines = wrap_rich(sub, sf, inner_w - 104)
        draw_rich_lines(
            canvas, slines, MARGIN + 52, t_bot + 36, inner_w - 104, sf, golos(30, 700),
            pal["muted"], pal["accent"], None, pal["ink"], 42, align="left",
        )
    _draw_quiet_footer(d, pal, 0, total, sl.get("caption") or "сақтап ал")
    return canvas


def _render_cta(
    canvas: Image.Image,
    sl: dict,
    handle: str,
    total: int,
    pal: dict,
    photo_path: Path | None,
) -> Image.Image:
    inner_w = W - 2 * MARGIN
    h_txt = "@" + str(handle or "").lstrip("@")

    if photo_path and photo_path.exists():
        raw = Image.open(photo_path).convert("RGB")
        photo = ImageOps.fit(raw, (W, H), method=Image.Resampling.LANCZOS)
        # Soft atmospheric blur + deep brand dark wash
        small = photo.resize((W // 6, H // 6), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(10))
        blurred = small.resize((W, H), Image.Resampling.BILINEAR)
        dark_wash = Image.new("RGBA", (W, H), (*pal["dark_bg"], 212))
        canvas = Image.alpha_composite(blurred.convert("RGBA"), dark_wash)
    else:
        canvas = Image.new("RGBA", (W, H), (*pal["dark_bg"], 255))

    d = ImageDraw.Draw(canvas)
    white = pal["dark_ink"]
    soft = pal["dark_muted"]

    d.text((MARGIN, MARGIN + 10), h_txt, font=golos(23, 600), fill=soft, anchor="la")
    kicker = strip_trailing_dot(sl.get("kicker") or "Қызмет")
    d.text((W - MARGIN, MARGIN + 10), kicker, font=golos(22, 500), fill=pal["dark_accent"], anchor="ra")
    d.line([(MARGIN, MARGIN + 52), (W - MARGIN, MARGIN + 52)], fill=(255, 255, 255, 50), width=1)

    d.rounded_rectangle([MARGIN, 210, W - MARGIN, 1080], radius=24, fill=(*pal["dark_card"], 235), outline=(255, 255, 255, 45), width=1)
    d.rectangle([MARGIN + 54, 278, MARGIN + 128, 286], fill=pal["dark_accent"])
    cta_title = sl.get("title") or "Қосымша сұрақ болса"
    t_bot = _draw_title_highlighted(
        canvas,
        cta_title,
        lambda s: _display_fn(pal, s, 800, text=cta_title),
        MARGIN + 54,
        322,
        inner_w - 108,
        78,
        42,
        white,
        pal["dark_accent"],
        pal["dark_bg"],
        highlight_bg=None,
        align="left",
        max_lines=3,
        line_gap=1.14,
    )
    body = sl.get("body") or ""
    if body:
        bf = golos(32, 400)
        blines = wrap_rich(body, bf, inner_w - 108)
        b_bot = draw_rich_lines(
            canvas, blines, MARGIN + 54, t_bot + 36, inner_w - 108, bf, golos(32, 700),
            soft, pal["dark_accent"], None, white, int(32 * 1.46), align="left", underline_accent=True,
        )
    else:
        b_bot = t_bot + 36

    cap = strip_trailing_dot(sl.get("caption") or "WhatsApp профильде")
    btn_y = max(b_bot + 54, 920)
    btn_h = 84
    d.rounded_rectangle([MARGIN + 54, btn_y, W - MARGIN - 54, btn_y + btn_h], radius=16, fill=pal["accent"])
    d.text((MARGIN + 88, btn_y + btn_h // 2), cap, font=inter(26, 700), fill=(255, 255, 255), anchor="lm")
    d.text((W - MARGIN - 88, btn_y + btn_h // 2), "→", font=inter(28, 700), fill=(255, 255, 255), anchor="rm")

    foot_y = H - MARGIN - 28
    d.text((MARGIN, foot_y), pal["sub"], font=golos(22, 500), fill=soft, anchor="lm")
    d.text((W - MARGIN, foot_y), f"{total} / {total}", font=inter(22, 600), fill=pal["dark_accent"], anchor="rm")
    return canvas


# ----------------------------------------------------------------- Public Engine Entrypoints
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
    rnd = random.Random(layout_seed + index * 97)
    kind = sl.get("kind", "text")

    use_photo = sl.get("photo", True)
    photo_hint = f"{topic} {sl.get('title', '')} {sl.get('kicker', '')}"
    photo_path = ps.pick_photo(design, hint_text=photo_hint, seed_key=s_key) if use_photo else None

    if kind == "cover":
        base = ps.make_paper_canvas(pal["bg"], pal["bg_hi"], seed=layout_seed)
        return _render_cover(base, sl, handle, topic, total, pal, photo_path).convert("RGB")
    if kind == "cta":
        base = ps.make_paper_canvas(pal["bg"], pal["bg_hi"], seed=layout_seed + 99)
        return _render_cta(base, sl, handle, total, pal, photo_path).convert("RGB")

    canvas = ps.make_paper_canvas(pal["bg"], pal["bg_hi"], seed=layout_seed + index * 31)
    d = ImageDraw.Draw(canvas)
    _draw_quiet_header(d, pal, handle, topic, sl.get("kicker") or "")
    _render_content_slide(canvas, sl, index, pal, design, rnd)
    _draw_quiet_footer(d, pal, index, total, sl.get("caption") or topic)
    return canvas.convert("RGB")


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
        im.save(p, optimize=False)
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
