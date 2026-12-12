"""Render short notes into tag-sized images."""
import os
import unicodedata
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from .tagtypes import TagType, WHITE, BLACK, RED, YELLOW

FONT_CANDIDATES = {
    "regular": ["DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf"],
    "bold": ["DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"],
}
_KEEP_CATEGORIES = ("L", "N", "P", "Zs", "Sm", "Sc", "Sk")
_font_cache: dict = {}


def font(style: str, size: int, override: str | None = None) -> ImageFont.FreeTypeFont:
    key = (style, size, override)
    if key not in _font_cache:
        for path in ([override] if override else []) + FONT_CANDIDATES[style]:
            try:
                _font_cache[key] = ImageFont.truetype(path, size)
                break
            except OSError:
                continue
        else:
            raise OSError("DejaVu fonts not found: install fonts-dejavu-core (Debian/Raspberry Pi OS) "
                          "or ttf-dejavu (Arch), or set font paths in config")
    return _font_cache[key]


def clean_text(s: str, max_len: int | None = None) -> str:
    """Drop characters the font can't draw (emoji, control/format chars) and squash whitespace."""
    s = unicodedata.normalize("NFC", s)
    out = []
    for ch in s:
        if ch in "\n\r\t":
            out.append(" ")
        elif unicodedata.category(ch).startswith(_KEEP_CATEGORIES) and ord(ch) <= 0xFFFF:
            out.append(ch)
    s = " ".join("".join(out).split())
    return s[:max_len] if max_len else s


def _wrap(draw, text: str, fnt, max_w: int) -> list[str]:
    lines, line = [], ""
    for word in text.split(" "):
        # break words that are wider than a whole line
        while draw.textlength(word, font=fnt) > max_w:
            cut = len(word)
            while cut > 1 and draw.textlength(word[:cut] + "-", font=fnt) > max_w:
                cut -= 1
            if line:
                lines.append(line)
                line = ""
            lines.append(word[:cut] + "-")
            word = word[cut:]
        candidate = f"{line} {word}".strip()
        if draw.textlength(candidate, font=fnt) <= max_w:
            line = candidate
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _fit(draw, text, max_w, max_h, max_size, min_size, style="regular"):
    """Largest font size at which the wrapped text fits; at min size the overflow is cut with '...'."""
    for size in range(max_size, min_size - 1, -1):
        fnt = font(style, size)
        lines = _wrap(draw, text, fnt, max_w)
        line_h = int(size * 1.18)
        if len(lines) * line_h <= max_h:
            return fnt, lines, line_h
    fnt = font(style, min_size)
    line_h = int(min_size * 1.18)
    lines = _wrap(draw, text, fnt, max_w)[: max(1, max_h // line_h)]
    lines[-1] = lines[-1].rstrip(".") + "..."
    return fnt, lines, line_h


def _colors(tt: TagType):
    has_red = len(tt.palette) >= 3
    has_yellow = len(tt.palette) >= 4
    return (RED if has_red else BLACK), (YELLOW if has_yellow else None)


def render_note(text: str, name: str | None, when: datetime | None, tt: TagType) -> Image.Image:
    """A note: coloured header with author and time, the text auto-sized below."""
    w, h = tt.width, tt.height
    accent, highlight = _colors(tt)
    img = Image.new("RGB", (w, h), WHITE)
    d = ImageDraw.Draw(img)

    header_h = max(22, h // 5)
    pad = max(6, w // 48)
    d.rectangle([0, 0, w - 1, header_h - 1], fill=accent)
    hf = font("bold", int(header_h * 0.62))
    who = clean_text(name or "", 24) or "someone"
    stamp = when.strftime("%d.%m. %H:%M") if when else ""
    stamp_w = d.textlength(stamp, font=hf)
    label = f"from {who}"
    while label and d.textlength(label, font=hf) > w - 3 * pad - stamp_w:
        label = label[:-2] + "…"
    ty = (header_h - hf.size) // 2 - 1
    d.text((pad, ty), label, fill=WHITE, font=hf)
    d.text((w - pad - stamp_w, ty), stamp, fill=WHITE, font=hf)
    if highlight:
        d.rectangle([0, header_h, w - 1, header_h + 2], fill=highlight)

    body = clean_text(text) or "…"
    top = header_h + 3 + pad // 2
    max_h = h - top - pad // 2
    fnt, lines, line_h = _fit(d, body, w - 2 * pad, max_h, max_size=int(h * 0.27), min_size=max(12, h // 10))
    y = top + (max_h - len(lines) * line_h) // 2
    for line in lines:
        d.text((pad, y), line, fill=BLACK, font=fnt)
        y += line_h
    return img


def render_idle(title: str, subtitle: str, tt: TagType) -> Image.Image:
    """Screen shown when there are no notes, e.g. 'Leave me a note!' + the site address."""
    w, h = tt.width, tt.height
    accent, highlight = _colors(tt)
    img = Image.new("RGB", (w, h), WHITE)
    d = ImageDraw.Draw(img)
    pad = max(6, w // 48)
    if highlight:
        d.rectangle([0, h - h // 8, w - 1, h - 1], fill=highlight)
    fnt, lines, lh = _fit(d, clean_text(title), w - 2 * pad, int(h * 0.5), int(h * 0.3), 14, "bold")
    y = pad
    for line in lines:
        d.text((pad, y), line, fill=accent, font=fnt)
        y += lh
    sf, slines, slh = _fit(d, clean_text(subtitle), w - 2 * pad, h - h // 8 - y - pad, int(h * 0.16), 10)
    y += pad
    for line in slines:
        d.text((pad, y), line, fill=BLACK, font=sf)
        y += slh
    return img


if os.environ.get("OEPL_FONT_REGULAR"):
    FONT_CANDIDATES["regular"].insert(0, os.environ["OEPL_FONT_REGULAR"])
if os.environ.get("OEPL_FONT_BOLD"):
    FONT_CANDIDATES["bold"].insert(0, os.environ["OEPL_FONT_BOLD"])
