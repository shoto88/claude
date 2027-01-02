"""Still images: thumbnails, title cards, end cards (Pillow)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from . import fonts
from .config import Style

THUMB_SIZE = (1280, 720)
NUMBER_RUN = re.compile(r"(\d+(?:\.\d+)?)")


def grab_frame(media: Path, t: float, out: Path) -> Path | None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0, t):.2f}", "-i", str(media),
         "-frames:v", "1", "-q:v", "2", str(out)],
        capture_output=True,
    )
    return out if proc.returncode == 0 and out.exists() else None


def sharpness(img: Image.Image) -> float:
    g = np.asarray(img.convert("L").resize((320, 180)), dtype=np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    brightness = g.mean()
    penalty = 0.4 if brightness < 40 or brightness > 225 else 1.0
    return float(lap.var()) * penalty


def best_frame(media: Path, t: float, workdir: Path, spread: float = 2.5, n: int = 7) -> Image.Image:
    """Sample frames around t and keep the sharpest, best-exposed one."""
    workdir.mkdir(parents=True, exist_ok=True)
    best, best_score = None, -1.0
    for i in range(n):
        ts = t - spread + (2 * spread) * i / max(1, n - 1)
        path = grab_frame(media, ts, workdir / f"cand_{i}.jpg")
        if not path:
            continue
        img = Image.open(path).convert("RGB")
        score = sharpness(img)
        if score > best_score:
            best, best_score = img, score
    if best is None:
        best = Image.new("RGB", THUMB_SIZE, "#202020")
    return best


def _cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    w, h = size
    ratio = max(w / img.width, h / img.height)
    resized = img.resize((int(img.width * ratio + 0.5), int(img.height * ratio + 0.5)),
                         Image.LANCZOS)
    left, top = (resized.width - w) // 2, (resized.height - h) // 2
    return resized.crop((left, top, left + w, top + h))


def _fit_font(font_file: str, text: str, max_width: int, max_size: int, min_size: int = 28):
    size = max_size
    while size > min_size:
        font = fonts.load(font_file, size)
        if font.getlength(text) <= max_width:
            return font
        size -= 4
    return fonts.load(font_file, min_size)


def _draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font,
               fill: str, stroke: str, stroke_width: int, number_fill: str | None = None) -> None:
    """Text with a heavy outline; digits optionally in a second colour."""
    x, y = xy
    parts = NUMBER_RUN.split(text) if number_fill else [text]
    for part in parts:
        if not part:
            continue
        color = number_fill if number_fill and NUMBER_RUN.fullmatch(part) else fill
        draw.text((x, y), part, font=font, fill=color, stroke_width=stroke_width,
                  stroke_fill=stroke)
        x += font.getlength(part)


def _split_two(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text]
    mid = len(text) // 2
    for delta in range(0, mid):
        for i in (mid - delta, mid + delta):
            if 0 < i < len(text) and (text[i - 1] in "、。！？!? 」" or text[i] in "「『“"):
                return [text[:i].strip(), text[i:].strip()]
    # No punctuation: break after a particle near the middle, never inside a number.
    for delta in range(0, max(2, mid // 2)):
        for i in (mid - delta, mid + delta):
            if 1 < i < len(text) - 1 and text[i - 1] in "はがをにでともの" \
                    and text[i] not in "はがをにでともの、。」”？！":
                return [text[:i], text[i:]]
    if text[mid - 1].isdigit() and text[mid].isdigit():
        start = mid
        while start > 0 and text[start - 1].isdigit():
            start -= 1
        while start == 0 and mid < len(text) - 1 and text[mid].isdigit():
            mid += 1
        mid = start or mid
    return [text[:mid], text[mid:]]


def make_thumbnail(frame: Image.Image, main_text: str, top_text: str, style: Style,
                   fonts_dir: Path, out: Path) -> Path:
    img = _cover(frame, THUMB_SIZE)
    img = ImageEnhance.Color(img).enhance(1.18)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    w, h = THUMB_SIZE
    draw = ImageDraw.Draw(img, "RGBA")
    font_file = str(fonts.font_path(fonts_dir, style.font))
    main_text, top_text = main_text.strip(), top_text.strip()

    if style.thumb_layout == "side_stack":
        band = int(w * 0.40)
        draw.rectangle((0, 0, band, h), fill=(0, 0, 0, 175))
        lines = _split_two(main_text, 5)[:3]
        y = h * 0.16
        for line in lines:
            font = _fit_font(font_file, line, band - 60, 170)
            _draw_text(draw, (30, y), line, font, style.accent_color, "#000000", 10,
                       number_fill="#FFFFFF")
            y += font.size * 1.12
        if top_text:
            font = _fit_font(font_file, top_text, band - 60, 54)
            _draw_text(draw, (30, h - font.size - 40), top_text, font, "#FFFFFF", "#000000", 6)
    else:
        if top_text and style.thumb_layout == "top_label_bottom_punch":
            top_lines = _split_two(top_text, 12)[:2]
            top_fonts = [_fit_font(font_file, line, w - 120, 92 if len(top_lines) == 2 else 80)
                         for line in top_lines]
            box_w = max(f.getlength(line) for line, f in zip(top_lines, top_fonts, strict=True))
            box_h = sum(f.size * 1.18 for f in top_fonts)
            draw.rectangle((0, 0, box_w + 80, box_h + 36), fill=(0, 0, 0, 200))
            y = 14.0
            for line, font in zip(top_lines, top_fonts, strict=True):
                _draw_text(draw, (40, y), line, font, "#FFFFFF", "#000000", 4,
                           number_fill=style.accent_color)
                y += font.size * 1.18
        elif top_text:
            font = _fit_font(font_file, top_text, w - 120, 64)
            _draw_text(draw, (40, 24), top_text, font, "#FFFFFF", "#000000", 9,
                       number_fill=style.accent_color)
        lines = _split_two(main_text, 9)[:2]
        sizes = [_fit_font(font_file, line, w - 90, 190 if len(lines) == 1 else 150)
                 for line in lines]
        block = sum(f.size * 1.08 for f in sizes)
        # Darken the lower third so the text reads on any frame.
        grad_top = int(h - block - 70)
        for i in range(grad_top, h):
            alpha = int(190 * (i - grad_top) / max(1, h - grad_top))
            draw.line((0, i, w, i), fill=(0, 0, 0, alpha))
        y = h - block - 26
        for line, font in zip(lines, sizes, strict=True):
            tw = font.getlength(line)
            fill = style.accent_color
            stroke = style.emphasis_color if style.thumb_layout == "top_label_bottom_punch" \
                else "#000000"
            _draw_text(draw, ((w - tw) / 2, y), line, font, fill, stroke, 12,
                       number_fill="#FFFFFF" if stroke != "#000000" else None)
            y += font.size * 1.08
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, quality=92)
    return out


def make_card(size: tuple[int, int], lines: list[tuple[str, str]], style: Style,
              fonts_dir: Path, out: Path, background: Image.Image | None = None) -> Path:
    """Title/end card. lines: [(text, role)] with role in {"main", "sub", "small"}."""
    w, h = size
    if background is not None:
        img = _cover(background, size).filter(ImageFilter.GaussianBlur(18))
        img = ImageEnhance.Brightness(img).enhance(0.35)
    else:
        img = Image.new("RGB", size, "#101014")
    draw = ImageDraw.Draw(img)
    font_file = str(fonts.font_path(fonts_dir, style.font))
    scale = min(w, h) / 1080
    role_size = {"main": int(120 * scale), "sub": int(64 * scale), "small": int(40 * scale)}
    laid = []
    for text, role in lines:
        chunks = _split_two(text, 12 if w < h else 18) if role == "main" else [text]
        for chunk in chunks:
            font = _fit_font(font_file, chunk, int(w * 0.88), role_size[role])
            laid.append((chunk, role, font))
    total = sum(f.size * 1.35 for _, _, f in laid)
    y = (h - total) / 2
    for text, role, font in laid:
        tw = font.getlength(text)
        fill = style.accent_color if role == "main" else "#FFFFFF"
        _draw_text(draw, ((w - tw) / 2, y), text, font, fill, "#000000",
                   max(3, int(font.size * 0.08)))
        y += font.size * 1.35
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out
