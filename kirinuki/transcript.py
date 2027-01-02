"""Transcripts → utterances with timing.

Accepted inputs: YouTube json3 captions (word offsets), WebVTT, a plain
`[{start, end, text}]` JSON list, or faster-whisper when nothing else exists.
Non-speech caption markers such as [笑い] are kept as typed events because
they are the cheapest laughter detector there is.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .db import Utterance

MARKERS = {
    "laughter": re.compile(r"[\[［(（](笑い|笑|笑い声|laughter|laughs?)[\]］)）]", re.I),
    "applause": re.compile(r"[\[［(（](拍手|applause)[\]］)）]", re.I),
    "music": re.compile(r"[\[［(（](音楽|music)[\]］)）]|♪+", re.I),
}
SENTENCE_END = re.compile(r"[。！？!?]$")
MAX_CHARS = 30
GAP_SPLIT = 0.65


def _split_markers(text: str, start: float, end: float) -> list[Utterance]:
    """Pull [笑い]-style markers out of a caption line into their own events."""
    out: list[Utterance] = []
    speech = text
    for kind, pattern in MARKERS.items():
        if pattern.search(speech):
            out.append(Utterance(start, end, f"[{kind}]", kind))
            speech = pattern.sub("", speech)
    speech = speech.strip()
    if speech:
        out.insert(0, Utterance(start, end, speech, "speech"))
    return out


# Whisper has no [笑い] marker: it writes laughter out ("あははははは。").
SPELLED_LAUGHTER = re.compile(r"[あアぁァわワはハふフへヘひヒっッーwｗ、。！!？?\s]+")
LAUGH_SOUND = re.compile(r"[はハふフへヘひヒwｗ]")


def from_whisper(text: str, start: float, end: float) -> list[Utterance]:
    """A line that is nothing but laughter becomes a laughter event, so that
    footage without YouTube captions still has its strongest signal."""
    if SPELLED_LAUGHTER.fullmatch(text) and len(LAUGH_SOUND.findall(text)) >= 3:
        return [Utterance(start, end, "[laughter]", "laughter")]
    return _split_markers(text, start, end)


def parse_json3(data: dict) -> list[Utterance]:
    words: list[tuple[float, str]] = []
    event_ends: list[tuple[float, float]] = []
    for event in data.get("events", []):
        if "segs" not in event:
            continue
        t0 = event.get("tStartMs", 0) / 1000
        event_ends.append((t0, t0 + event.get("dDurationMs", 0) / 1000))
        for seg in event["segs"]:
            text = seg.get("utf8", "")
            if not text.strip():
                continue
            words.append((t0 + seg.get("tOffsetMs", 0) / 1000, text.replace("\n", " ")))
    words.sort(key=lambda w: w[0])
    if not words:
        return []

    def event_end_for(t: float) -> float:
        ends = [e for s, e in event_ends if s <= t + 1e-6]
        return ends[-1] if ends else t + 2.0

    utterances: list[Utterance] = []
    buf: list[tuple[float, str]] = []

    def flush(next_start: float | None) -> None:
        if not buf:
            return
        text = "".join(w for _, w in buf).strip()
        start = buf[0][0]
        last = buf[-1][0]
        natural = last + max(0.35, 0.16 * len(buf[-1][1]))
        end = min(next_start, natural) if next_start is not None else min(
            event_end_for(last), natural + 1.0)
        end = max(end, start + 0.3)
        utterances.extend(_split_markers(text, start, end))
        buf.clear()

    for t, text in words:
        if buf:
            gap = t - buf[-1][0]
            length = sum(len(w) for _, w in buf)
            is_marker = any(p.search(text) for p in MARKERS.values())
            prev_marker = any(p.search(buf[-1][1]) for p in MARKERS.values())
            if (
                gap > GAP_SPLIT + 0.12 * len(buf[-1][1])
                or length + len(text) > MAX_CHARS
                or SENTENCE_END.search(buf[-1][1].strip())
                or is_marker
                or prev_marker
            ):
                flush(t)
        buf.append((t, text))
    flush(None)
    return utterances


_VTT_TIME = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})"
)


def parse_vtt(text: str) -> list[Utterance]:
    utterances: list[Utterance] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _VTT_TIME.search(lines[i])
        if not m:
            i += 1
            continue
        g = m.groups()
        start = int(g[0] or 0) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        end = int(g[4] or 0) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        i += 1
        body = []
        while i < len(lines) and lines[i].strip():
            body.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
            i += 1
        text_line = " ".join(b for b in body if b)
        if text_line and not (utterances and utterances[-1].text == text_line):
            utterances.extend(_split_markers(text_line, start, end))
    return utterances


def parse_simple(items: list[dict]) -> list[Utterance]:
    """[{start, end, text}] in seconds, or {start_ms, end_ms, text}."""
    out: list[Utterance] = []
    for it in items:
        if "start_ms" in it:
            start, end = float(it["start_ms"]) / 1000, float(it["end_ms"]) / 1000
        else:
            start, end = float(it["start"]), float(it["end"])
        kind = it.get("kind")
        if kind and kind != "speech":
            out.append(Utterance(start, end, it.get("text") or f"[{kind}]", kind))
        else:
            out.extend(_split_markers(str(it["text"]), start, end))
    return _fix_overlaps(out)


def _fix_overlaps(utterances: list[Utterance]) -> list[Utterance]:
    """Rolling auto-captions overlap; clamp each speech line to the next one's start."""
    utterances.sort(key=lambda u: (u.start, u.end))
    speech = [u for u in utterances if u.kind == "speech"]
    for a, b in zip(speech, speech[1:], strict=False):
        if a.end > b.start:
            a.end = max(a.start + 0.2, b.start)
    return utterances


def load_transcript(path: Path) -> list[Utterance]:
    text = path.read_text()
    if path.suffix == ".vtt":
        return parse_vtt(text)
    data = json.loads(text)
    if isinstance(data, dict) and "events" in data:
        return parse_json3(data)
    if isinstance(data, dict):
        data = data.get("transcript") or data.get("data", {}).get("transcript") or []
    return parse_simple(data)


def find_caption_file(folder: Path, video_id: str) -> Path | None:
    for pattern in (f"{video_id}*.json3", f"{video_id}*.vtt", f"{video_id}.transcript.json"):
        hits = sorted(folder.glob(pattern), key=lambda p: ("-orig" not in p.name, len(p.name)))
        if hits:
            return hits[0]
    return None


WHISPER_RATE = 16000


def decode_audio(media: Path):
    """Mono 16 kHz float samples, decoded by ffmpeg. faster-whisper would decode
    the file itself through PyAV, and the two have broken each other across
    releases; ffmpeg is already required for everything else."""
    import numpy as np

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(media), "-vn", "-ac", "1",
         "-ar", str(WHISPER_RATE), "-f", "s16le", "-"],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"could not decode audio of {media.name}: "
                           f"{proc.stderr.decode(errors='replace').strip()[-300:]}")
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_whisper(media: Path, model_size: str = "small", language: str = "ja",
                       initial_prompt: str | None = None) -> list[Utterance]:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "No captions found and faster-whisper is not installed. "
            "Install with: pip install 'kirinuki-factory[whisper]'"
        ) from exc
    model = WhisperModel(model_size, compute_type="int8")
    segments, _ = model.transcribe(
        decode_audio(media), language=language, vad_filter=True, word_timestamps=False,
        initial_prompt=initial_prompt,
    )
    out: list[Utterance] = []
    for seg in segments:
        out.extend(from_whisper(seg.text.strip(), seg.start, seg.end))
    return out
