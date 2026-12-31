"""Burned-in subtitles (telop) as ASS.

Telop is the main value a clip adds over the original: it lets people watch
muted and gives the edit its voice. Numbers and the source's key terms are
coloured, because that is what the strongest clip channels do by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Style
from .db import Utterance

NO_LINE_START = "、。，．！？!?）)」』】ーぁぃぅぇぉっゃゅょァィゥェォッャュョ"
EMPHASIS_NUMBER = re.compile(
    r"\d+(?:\.\d+)?(?:点|位|人|問|万|億|円|歳|年|回|%|％|倍|割|時間|分|秒|番|浪|留|完)?"
)


@dataclass
class Cue:
    start: float
    end: float
    text: str
    style: str = "Telop"


def ass_color(hex_color: str, alpha: int = 0) -> str:
    h = hex_color.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def wrap(text: str, max_chars: int, max_lines: int = 2) -> list[str]:
    """Greedy Japanese line wrap: prefer breaking after punctuation, never start a
    line with a closing mark or small kana."""
    text = text.strip()
    if len(text) <= max_chars:
        return [text]
    lines: list[str] = []
    rest = text
    while rest and len(lines) < max_lines:
        if len(rest) <= max_chars or len(lines) == max_lines - 1:
            lines.append(rest)
            rest = ""
            break
        cut = max_chars
        for i in range(max_chars, max(max_chars // 2, 1), -1):
            if rest[i - 1] in "、。！？!? ":
                cut = i
                break
        while cut < len(rest) and rest[cut] in NO_LINE_START:
            cut += 1
        lines.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [line for line in lines if line]


def _escape(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", " ")


def emphasize(text: str, terms: list[str], accent: str, emphasis: str) -> str:
    """Colour numbers (accent) and key terms (emphasis) with ASS override tags."""
    spans: list[tuple[int, int, str]] = []
    for m in EMPHASIS_NUMBER.finditer(text):
        spans.append((m.start(), m.end(), accent))
    for term in sorted(set(terms), key=len, reverse=True):
        for m in re.finditer(re.escape(term), text):
            spans.append((m.start(), m.end(), emphasis))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    out, pos = [], 0
    for a, b, color in spans:
        if a < pos:
            continue
        out.append(_escape(text[pos:a]))
        out.append(f"{{\\c{ass_color(color)}}}{_escape(text[a:b])}{{\\r}}")
        pos = b
    out.append(_escape(text[pos:]))
    return "".join(out)


def speech_cues(
    utterances: list[Utterance], offset: float, clip_start: float, clip_end: float,
    time_map=None, min_show: float = 0.7, max_show: float = 6.0,
) -> list[Cue]:
    """Map source-time utterances onto the output timeline.

    `time_map(t)` converts a source time to output time (it accounts for removed
    silences); `offset` is where this piece starts in the final video.
    """
    speech = [u for u in utterances if u.kind == "speech" and u.end > clip_start
              and u.start < clip_end and u.text.strip()]
    cues: list[Cue] = []
    for i, u in enumerate(speech):
        nxt = speech[i + 1].start if i + 1 < len(speech) else clip_end
        s = max(u.start, clip_start)
        e = min(max(u.end, s + min_show), nxt, clip_end, s + max_show)
        if time_map:
            s, e = time_map(s), time_map(e)
        else:
            s, e = s - clip_start, e - clip_start
        if e - s < 0.15:
            continue
        cues.append(Cue(offset + s, offset + e, u.text.strip()))
    return cues


def build_ass(
    cues: list[Cue], style: Style, font_family: str, width: int, height: int,
    emphasis_terms: list[str] | None = None, vertical: bool = False,
) -> str:
    scale = height / 1080 if not vertical else width / 1080
    size = int(style.telop_size * scale * (1.25 if vertical else 1.0))
    max_chars = 12 if vertical else 20
    margin_v = int(height * (0.30 if vertical else 0.055))
    primary, outline = ass_color(style.telop_color), ass_color(style.telop_outline)
    accent = ass_color(style.accent_color)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Telop,{font_family},{size},{primary},{primary},{outline},&H96000000,0,0,0,0,100,100,1,0,1,{max(3, int(size * 0.09))},{max(1, int(size * 0.03))},2,40,40,{margin_v},1
Style: Label,{font_family},{int(size * 0.46)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,0,0,0,0,100,100,0,0,3,{int(size * 0.12)},0,7,{int(28 * scale)},40,{int((250 if vertical else 24) * scale)},1
Style: Counter,{font_family},{int(size * 0.5)},{accent},{accent},&H00000000,&H78000000,0,0,0,0,100,100,0,0,3,{int(size * 0.12)},0,9,40,{int(28 * scale)},{int((250 if vertical else 24) * scale)},1
Style: Header,{font_family},{int(size * 1.05)},{accent},{accent},{outline},&H96000000,0,0,0,0,100,100,1,0,1,{max(4, int(size * 0.1))},2,8,50,50,{int(height * 0.115)},1
Style: Teaser,{font_family},{int(size * 0.55)},&H00FFFFFF,&H00FFFFFF,&H00000000,{ass_color(style.emphasis_color, 0x20)},0,0,0,0,100,100,2,0,3,{int(size * 0.14)},0,7,{int(28 * scale)},40,{int((250 if vertical else 24) * scale)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    terms = emphasis_terms or []
    for cue in sorted(cues, key=lambda c: (c.start, c.style)):
        if cue.style == "Telop":
            text = "\\N".join(
                emphasize(line, terms, style.accent_color, style.emphasis_color)
                for line in wrap(cue.text, max_chars)
            )
        elif cue.style == "Header":
            text = "\\N".join(_escape(line) for line in wrap(cue.text, 11, 3))
        else:
            text = _escape(cue.text)
        layer = 1 if cue.style == "Telop" else 0
        lines.append(
            f"Dialogue: {layer},{ass_time(cue.start)},{ass_time(cue.end)},{cue.style},,0,0,0,,{text}"
        )
    return head + "\n".join(lines) + "\n"
