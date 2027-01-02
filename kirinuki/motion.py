"""Explainer scenes, drawn in code and animated frame by frame (Pillow → ffmpeg).

Every scene leaves a framed window empty on the right: the renderer shrinks the
source footage into it, so the talk keeps playing as a wipe while the graphic
has the frame. Telop is burned on top afterwards and keeps its usual place.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import fonts
from .config import Style
from .explain import upper_share
from .telop import wrap

FPS = 30
BG_TOP, BG_BOTTOM = (11, 16, 32), (27, 36, 70)
PANEL, MUTED, WHITE = "#2C375E", "#94A0C4", "#FFFFFF"
FILL_SOFT = "#3D4F94"
TRANSITION = 0.35
"""Seconds the footage takes to shrink into the wipe; graphics start after it."""


def layout(size: tuple[int, int]) -> dict[str, tuple[int, int, int, int]]:
    """`wipe`: x, y, w, h of the footage window. `content`: x0, y0, x1, y1."""
    w, h = size
    pw = int(w * 0.33) // 2 * 2
    ph = int(pw * h / w) // 2 * 2
    px = (w - pw - int(w * 0.035)) // 2 * 2
    py = int(h * 0.105) // 2 * 2
    return {"wipe": (px, py, pw, ph),
            "content": (int(w * 0.05), int(h * 0.11), px - int(w * 0.04), int(h * 0.77))}


def ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def fmt(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def percent(share: float) -> str:
    pct = share * 100
    if pct >= 10:
        return f"{pct:.0f}%"
    if pct >= 1:
        return f"{pct:.1f}%"
    return f"{pct:.2f}%" if pct >= 0.095 else f"{pct:.3f}%".rstrip("0")


def one_in(share: float) -> str:
    """0.00058 → 約1,700人に1人 (two significant figures)."""
    n = 1 / share
    digits = max(0, int(math.floor(math.log10(n))) - 1)
    return f"約{round(n / 10 ** digits) * 10 ** digits:,}人に1人"


class Canvas:
    def __init__(self, size: tuple[int, int], font_file: str, style: Style) -> None:
        self.size, self.font_file, self.style = size, font_file, style
        self.s = size[1] / 1080
        self.box = layout(size)

    def px(self, v: float) -> int:
        return int(round(v * self.s))

    def font(self, size: float):
        return fonts.load(self.font_file, max(8, self.px(size)))

    def text(self, d: ImageDraw.ImageDraw, x: float, y: float, text: str, size: float,
             fill: str = WHITE, anchor: str = "ls") -> float:
        """Draws on a baseline; returns the x where the text ends."""
        font = self.font(size)
        d.text((x, y), text, font=font, fill=fill, anchor=anchor)
        return x + font.getlength(text)

    def run(self, d: ImageDraw.ImageDraw, x: float, y: float,
            parts: list[tuple[str, float, str]]) -> float:
        for text, size, fill in parts:
            x = self.text(d, x, y, text, size, fill)
        return x

    def scale_to(self, parts: list[tuple[str, float, str]], max_width: float) -> float:
        """Factor that makes a run of mixed-size text fit `max_width`."""
        width = sum(self.font(size).getlength(text) for text, size, _ in parts)
        return min(1.0, max_width / width) if width else 1.0

    def fit(self, text: str, size: float, max_width: float) -> float:
        while size > 24 and self.font(size).getlength(text) > max_width:
            size -= 4
        return size


def title_of(spec: dict) -> str:
    kind, label = spec["kind"], spec.get("label") or ""
    if kind == "score":
        return f"{label}の得点" if label else "得点"
    if kind == "deviation":
        return f"{label}の偏差値" if label else "偏差値"
    if kind == "rank":
        return f"{label}の順位" if label else "順位"
    if kind == "term":
        return "用語メモ"
    return str(spec.get("title") or "")


def notes_of(spec: dict) -> list[str]:
    if spec["kind"] == "deviation":
        return ["※発言の数字を図にしています", "※割合は正規分布とした場合の目安"]
    if spec["kind"] in ("term", "media"):
        return [str(spec["note"])] if spec.get("note") else []
    return ["※発言の数字を図にしています"]


def base_image(c: Canvas, spec: dict, transparent: bool = False) -> Image.Image:
    """Everything that does not move: background, header, the wipe's frame."""
    w, h = c.size
    if transparent:
        img = Image.new("RGBA", c.size, (0, 0, 0, 0))
    else:
        ramp = np.linspace(0, 1, h)[:, None, None]
        grad = (np.array(BG_TOP) * (1 - ramp) + np.array(BG_BOTTOM) * ramp).astype(np.uint8)
        # RGB, so that translucent fills drawn below blend instead of replacing.
        img = Image.fromarray(np.broadcast_to(grad, (h, w, 3)).copy(), "RGB")
    d = ImageDraw.Draw(img, "RGBA")
    if not transparent:
        step = c.px(120)
        for x in range(0, w, step):
            d.line((x, 0, x, h), fill=(255, 255, 255, 10))
        for y in range(0, h, step):
            d.line((0, y, w, y), fill=(255, 255, 255, 10))
    x0, y0, x1, _ = c.box["content"]
    title = title_of(spec)
    if title:
        pill = c.font(42)
        pw = pill.getlength("解説") + c.px(40)
        d.rounded_rectangle((x0, y0, x0 + pw, y0 + c.px(68)), c.px(14), fill=c.style.accent_color)
        d.text((x0 + pw / 2, y0 + c.px(34)), "解説", font=pill, fill="#000000", anchor="mm")
        size = c.fit(title, 62, x1 - x0 - pw - c.px(28))
        c.text(d, x0 + pw + c.px(28), y0 + c.px(34), title, size, WHITE, "lm")
    px, py, pw_, ph = c.box["wipe"]
    b = c.px(6)
    d.rectangle((px - b + c.px(10), py - b + c.px(12), px + pw_ + b + c.px(10),
                 py + ph + b + c.px(12)), fill=(0, 0, 0, 110))
    d.rectangle((px - b, py - b, px + pw_ + b, py + ph + b), fill=WHITE)
    d.rectangle((px, py, px + pw_, py + ph), fill="#000000")
    y = py + ph + c.px(50)
    c.text(d, px + pw_ / 2, y, "元映像", 30, MUTED, "ms")
    for note in notes_of(spec):
        y += c.px(40)
        c.text(d, px + pw_ / 2, y, note, 24, MUTED, "ms")
    return img


def _reveal(spec: dict, t: float) -> float:
    """0 → 1, arriving when the figure is spoken."""
    at = max(TRANSITION + 0.9, float(spec.get("reveal") or 0))
    return ease((t - (at - 0.9)) / 0.9)


def draw_score(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float, seconds: float) -> None:
    x0, y0, x1, _ = c.box["content"]
    value, full = float(spec["value"]), float(spec["max"])
    p = _reveal(spec, t)
    base = y0 + c.px(400)
    shown = value * p if p < 1 else value
    # Sized for the widest number the count-up passes through, so it never jumps.
    k = c.scale_to([(fmt(full), 300, ""), (" / ", 120, ""), (fmt(full), 150, ""), ("点", 90, "")],
                   x1 - x0)
    c.run(d, x0, base, [(fmt(round(shown) if p < 1 else shown), 300 * k, c.style.accent_color),
                        (" / ", 120 * k, MUTED), (fmt(full), 150 * k, WHITE), ("点", 90 * k, WHITE)])
    top, height = y0 + c.px(460), c.px(80)
    d.rounded_rectangle((x0, top, x1, top + height), height // 2, fill=PANEL)
    width = (x1 - x0) * (value / full if full else 0) * p
    if width > height:
        d.rounded_rectangle((x0, top, x0 + width, top + height), height // 2,
                            fill=c.style.accent_color)
    c.text(d, x0, top + height + c.px(46), "0", 34, MUTED)
    c.text(d, x1, top + height + c.px(46), f"満点 {fmt(full)}", 34, MUTED, "rs")
    if p >= 1:
        y = top + height + c.px(160)
        parts = [("得点率 ", 52, MUTED), (percent(value / full), 100, WHITE)]
        if full > value:
            parts += [("　満点まで あと ", 48, MUTED),
                      (f"{fmt(full - value)}点", 76, c.style.emphasis_color)]
        k = c.scale_to(parts, x1 - x0)
        c.run(d, x0, y, [(text, size * k, fill) for text, size, fill in parts])


def draw_deviation(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float,
                   seconds: float) -> None:
    x0, y0, x1, _ = c.box["content"]
    value = float(spec["value"])
    lo = min(20.0, math.floor(value / 10) * 10 - 10)
    hi = max(80.0, math.ceil(value / 10) * 10 + 10)
    top, axis = y0 + c.px(200), y0 + c.px(520)

    left, right = x0 + c.px(30), x1 - c.px(50)

    def at(dev: float) -> float:
        return left + (right - left) * (dev - lo) / (hi - lo)

    def height(dev: float) -> float:
        return axis - (axis - top) * math.exp(-((dev - 50) / 10) ** 2 / 2)

    p = _reveal(spec, t)
    marker = 50 + (value - 50) * p
    steps = [lo + (hi - lo) * i / 240 for i in range(241)]
    below = [(at(v), height(v)) for v in steps if v <= marker]
    if len(below) > 1:
        d.polygon([(left, axis), *below, (at(marker), axis)], fill=FILL_SOFT)
    d.line([(at(v), height(v)) for v in steps], fill=WHITE, width=c.px(5), joint="curve")
    d.line((left, axis, right, axis), fill=MUTED, width=c.px(3))
    tick = 10 if hi - lo <= 80 else 20
    for dev in range(int(lo), int(hi) + 1, tick):
        d.line((at(dev), axis, at(dev), axis + c.px(12)), fill=MUTED, width=c.px(3))
        c.text(d, at(dev), axis + c.px(54), "平均 50" if dev == 50 else str(dev), 32, MUTED, "ms")
    mx = at(marker)
    d.line((mx, top - c.px(36), mx, axis), fill=c.style.accent_color, width=c.px(7))
    label = c.font(60)
    text = fmt(round(marker, 1)) if p < 1 else fmt(value)
    tw = label.getlength(text) + c.px(36)
    bx = min(max(mx - tw / 2, x0), x1 - tw)
    d.rounded_rectangle((bx, top - c.px(112), bx + tw, top - c.px(36)), c.px(14),
                        fill=c.style.accent_color)
    d.text((bx + tw / 2, top - c.px(74)), text, font=label, fill="#000000", anchor="mm")
    if p >= 1:
        share = upper_share(value)
        side, share = ("上位", share) if value >= 50 else ("下位", 1 - share)
        y = axis + c.px(180)
        parts = [(f"{side} ", 56, MUTED), (percent(share), 120, c.style.accent_color)]
        if share < 0.2:
            parts.append((f"　{one_in(share)}", 64, WHITE))
        k = c.scale_to(parts, x1 - x0)
        c.run(d, x0, y, [(text, size * k, fill) for text, size, fill in parts])


def draw_rank(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float, seconds: float) -> None:
    x0, y0, x1, _ = c.box["content"]
    rank, total = int(spec["rank"]), int(spec["of"])
    p = _reveal(spec, t)
    base = y0 + c.px(400)
    shown = rank if p >= 1 else max(rank, round(total - (total - rank) * p))
    k = c.scale_to([(f"{total:,}", 300, ""), ("位", 130, ""), (" / ", 110, ""),
                    (f"{total:,}人", 120, "")], x1 - x0)
    c.run(d, x0, base, [(f"{shown:,}", 300 * k, c.style.accent_color), ("位", 130 * k, WHITE),
                        (" / ", 110 * k, MUTED), (f"{total:,}人", 120 * k, WHITE)])
    top, height = y0 + c.px(460), c.px(80)
    d.rounded_rectangle((x0, top, x1, top + height), height // 2, fill=FILL_SOFT)
    r = c.px(26)
    pos = x0 + r + (x1 - x0 - 2 * r) * ((shown - 0.5) / total)
    d.line((pos, top - c.px(18), pos, top + height + c.px(18)), fill=c.style.accent_color,
           width=c.px(8))
    d.ellipse((pos - r, top + height / 2 - r, pos + r, top + height / 2 + r),
              fill=c.style.accent_color, outline="#000000", width=c.px(4))
    c.text(d, x0, top + height + c.px(50), "1位", 32, MUTED)
    c.text(d, x1, top + height + c.px(50), f"{total:,}位", 32, MUTED, "rs")
    if p >= 1:
        y = top + height + c.px(170)
        parts = [("上位 ", 52, MUTED), (percent(rank / total), 110, WHITE), ("　後ろに ", 48, MUTED),
                 (f"{total - rank:,}人", 76, c.style.emphasis_color)]
        k = c.scale_to(parts, x1 - x0)
        c.run(d, x0, y, [(text, size * k, fill) for text, size, fill in parts])


def draw_term(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float, seconds: float) -> None:
    x0, y0, x1, _ = c.box["content"]
    term = str(spec["term"])
    size = c.fit(term, 210, x1 - x0)
    base = y0 + c.px(340)
    end = c.text(d, x0, base, term, size, c.style.accent_color)
    grow = ease((t - TRANSITION) / 0.5)
    d.rectangle((x0, base + c.px(26), x0 + (end - x0) * grow, base + c.px(38)),
                fill=c.style.emphasis_color)
    chars = max(8, int((x1 - x0) / c.px(64)))
    for i, line in enumerate(wrap(str(spec["text"]), chars, 4)):
        p = ease((t - TRANSITION - 0.5 - i * 0.45) / 0.45)
        if p > 0:
            c.text(d, x0 + c.px(40) * (1 - p), base + c.px(150) + i * c.px(92), line, 62,
                   WHITE if p >= 1 else MUTED)


def draw_compare(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float,
                 seconds: float) -> None:
    x0, y0, x1, y1 = c.box["content"]
    items = spec["items"]
    unit = str(spec.get("unit") or "")
    peak = max(float(i["value"]) for i in items) or 1
    row = min(c.px(150), (y1 - y0 - c.px(120)) / len(items))
    size = min(60, row / c.s * 0.46)
    label_w = max(c.font(size).getlength(str(i["label"])) for i in items) + c.px(28)
    value_w = c.font(size + 8).getlength(fmt(peak) + unit) + c.px(24)
    for n, item in enumerate(items):
        p = ease((t - TRANSITION - 0.15 - n * 0.12) / 1.0)
        y = y0 + c.px(120) + n * row
        mid = y + row / 2
        hot = bool(item.get("highlight"))
        c.text(d, x0, mid, str(item["label"]), size, WHITE if hot else MUTED, "lm")
        left, right = x0 + label_w, x1 - value_w
        width = (right - left) * float(item["value"]) / peak * p
        bar = row * 0.56
        d.rounded_rectangle((left, mid - bar / 2, left + max(width, bar / 2), mid + bar / 2),
                            bar / 4, fill=c.style.accent_color if hot else FILL_SOFT)
        shown = float(item["value"]) * p if p < 1 else float(item["value"])
        c.text(d, left + max(width, bar / 2) + c.px(16), mid,
               fmt(round(shown) if p < 1 else shown) + unit, size + 8,
               c.style.accent_color if hot else WHITE, "lm")


def draw_timeline(c: Canvas, d: ImageDraw.ImageDraw, spec: dict, t: float,
                  seconds: float) -> None:
    x0, y0, x1, y1 = c.box["content"]
    steps = spec["steps"]
    row = min(c.px(160), (y1 - y0 - c.px(120)) / len(steps))
    spread = max(0.5, (seconds - TRANSITION - 2.0) / len(steps))
    rail = x0 + c.px(24)
    r = c.px(20)
    shown = [ease((t - TRANSITION - 0.2 - i * spread) / 0.45) for i in range(len(steps))]
    last = max((i for i, p in enumerate(shown) if p > 0), default=0)
    first_y = y0 + c.px(120) + row / 2
    d.line((rail, first_y, rail, first_y + last * row), fill=PANEL, width=c.px(8))
    for i, (step, p) in enumerate(zip(steps, shown, strict=True)):
        if p <= 0:
            continue
        y = first_y + i * row
        newest = i == last
        d.ellipse((rail - r, y - r, rail + r, y + r),
                  fill=c.style.accent_color if newest else MUTED, outline="#000000", width=c.px(3))
        x = rail + c.px(56) + c.px(36) * (1 - p)
        label = str(step.get("label") or "")
        if label:
            x = c.text(d, x, y, label, 46, c.style.accent_color, "lm") + c.px(28)
        text = str(step["text"])
        c.text(d, x, y, text, c.fit(text, 66, x1 - x), WHITE if newest else MUTED, "lm")


DRAW = {"score": draw_score, "deviation": draw_deviation, "rank": draw_rank, "term": draw_term,
        "compare": draw_compare, "timeline": draw_timeline}


def settle_time(spec: dict, seconds: float) -> float:
    """After this the picture no longer changes, so frames can be reused."""
    kind = spec["kind"]
    if kind in ("score", "deviation", "rank"):
        return max(TRANSITION + 0.9, float(spec.get("reveal") or 0)) + 0.05
    if kind == "term":
        return TRANSITION + 0.5 + 4 * 0.45 + 0.5
    if kind == "compare":
        return TRANSITION + 0.15 + len(spec["items"]) * 0.12 + 1.05
    return seconds


def frame(c: Canvas, spec: dict, t: float, seconds: float, base: Image.Image | None = None,
          ) -> Image.Image:
    img = (base or base_image(c, spec)).copy()
    DRAW[spec["kind"]](c, ImageDraw.Draw(img, "RGBA"), spec, t, seconds)
    return img


def _encoder(size: tuple[int, int], out: Path, extra_inputs: list[str] | None = None,
             filters: list[str] | None = None) -> list[str]:
    return [
        "ffmpeg", "-y", "-v", "error", *(extra_inputs or []),
        *(filters or []),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-an", str(out),
    ]


def render_scene(spec: dict, style: Style, fonts_dir: Path, size: tuple[int, int],
                 seconds: float, out: Path, root: Path | None = None) -> Path:
    """Write the explainer as a silent clip of exactly `seconds`."""
    out.parent.mkdir(parents=True, exist_ok=True)
    c = Canvas(size, str(fonts.font_path(fonts_dir, style.font)), style)
    frames = max(1, round(seconds * FPS))
    if spec["kind"] == "media":
        return _render_media(c, spec, frames, out, root)
    base = base_image(c, spec)
    settled = settle_time(spec, seconds)
    cmd = _encoder(size, out, ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
                               "-r", str(FPS), "-i", "-"])
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    data = b""
    try:
        for n in range(frames):
            t = n / FPS
            if not data or t <= settled + 1 / FPS:
                data = frame(c, spec, t, seconds, base).tobytes()
            proc.stdin.write(data)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="replace")
    if proc.wait() != 0:
        raise RuntimeError(f"explainer encode failed: {err.strip()[-400:]}")
    return out


def _render_media(c: Canvas, spec: dict, frames: int, out: Path, root: Path | None) -> Path:
    """An image or clip made elsewhere (for example by an image model), framed
    like the other scenes: it fills the frame and the footage sits in the wipe."""
    media = Path(str(spec["path"]))
    if not media.is_absolute() and root:
        media = root / media
    if not media.exists():
        raise FileNotFoundError(f"explainer media not found: {media}")
    w, h = c.size
    chrome = out.with_suffix(".chrome.png")
    overlay = base_image(c, spec, transparent=True)
    if spec.get("caption"):
        d = ImageDraw.Draw(overlay, "RGBA")
        x0, _, x1, y1 = c.box["content"]
        size = c.fit(str(spec["caption"]), 52, x1 - x0 - c.px(48))
        width = c.font(size).getlength(str(spec["caption"])) + c.px(48)
        d.rounded_rectangle((x0, y1 - c.px(84), x0 + width, y1), c.px(12), fill=(0, 0, 0, 190))
        c.text(d, x0 + c.px(24), y1 - c.px(42), str(spec["caption"]), size, WHITE, "lm")
    overlay.save(chrome)
    still = media.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
    source = ["-loop", "1", "-framerate", str(FPS)] if still else ["-stream_loop", "-1"]
    cmd = _encoder(
        c.size, out, [*source, "-i", str(media), "-i", str(chrome)],
        ["-filter_complex",
         f"[0:v]fps={FPS},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
         f"setsar=1[m];[m][1:v]overlay=0:0[v]", "-map", "[v]", "-frames:v", str(frames)])
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"explainer encode failed: {proc.stderr.strip()[-400:]}")
    return out
