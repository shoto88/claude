"""Per-second evidence that something clip-worthy happened.

Each signal is a 1 Hz track in [0, 1]. They are cheap, independent and
explainable; the weighted sum is only used to *propose* moments, which are then
re-ranked (optionally by an LLM) with the transcript in hand.
"""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

import numpy as np

from .config import Playbook, Source
from .db import Utterance

NUMBER = re.compile(
    r"\d+(\.\d+)?\s*(点|位|人|問|万|億|円|歳|年|回|%|％|倍|割|時間|分|秒|番|浪|留|完)"
    r"|偏差値\D{0,3}\d+"
)
TOPIC_NUMBER_WINDOW = 8.0
COMMENT_TS = re.compile(r"(?<!\d)(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?!\d)")
SR = 8000


def audio_rms(media: Path, duration: float) -> np.ndarray:
    """Loudness per second in dB, decoded by ffmpeg to mono 8 kHz."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(media), "-vn", "-ac", "1", "-ar", str(SR),
         "-f", "s16le", "-"],
        capture_output=True, check=True,
    )
    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n = max(1, int(math.ceil(duration)))
    pad = n * SR - len(samples)
    if pad > 0:
        samples = np.pad(samples, (0, pad))
    frames = samples[: n * SR].reshape(n, SR)
    rms = np.sqrt((frames**2).mean(axis=1) + 1e-10)
    return 20 * np.log10(rms + 1e-10)


def _norm(track: np.ndarray, q: float = 97) -> np.ndarray:
    top = np.percentile(track, q) if track.size else 0
    if top <= 1e-9:
        top = track.max() if track.size else 0
    if top <= 1e-9:
        return np.zeros_like(track)
    return np.clip(track / top, 0, 1)


def _smooth(track: np.ndarray, back: int, forward: int) -> np.ndarray:
    """Spread each value `back` seconds earlier and `forward` seconds later."""
    n = len(track)
    out = np.zeros(n)
    for offset in range(-back, forward + 1):
        weight = 1 - abs(offset) / (max(back, forward) + 1)
        src = track[max(0, -offset): n - max(0, offset)]
        out[max(0, offset): max(0, offset) + len(src)] += src * weight
    return out


def _impulses(n: int, events: list[tuple[float, float]]) -> np.ndarray:
    track = np.zeros(n)
    for t, weight in events:
        i = int(t)
        if 0 <= i < n:
            track[i] += weight
    return track


def compute_tracks(
    duration: float,
    utterances: list[Utterance],
    info: dict,
    source: Source,
    playbook: Playbook,
    rms_db: np.ndarray | None = None,
    focus_cast: list[str] | None = None,
) -> dict[str, np.ndarray]:
    n = max(1, int(math.ceil(duration)))
    speech = [u for u in utterances if u.kind == "speech"]
    tracks: dict[str, np.ndarray] = {}

    # Laughter/applause caption markers. The joke sits *before* the laugh, so the
    # evidence is spread mostly backwards in time.
    laughs = [(u.start, 1.0 + min(2.0, u.end - u.start) / 2) for u in utterances
              if u.kind == "laughter"]
    laughs += [(u.start, 0.6) for u in utterances if u.kind == "applause"]
    tracks["laughter"] = _norm(_smooth(_impulses(n, laughs), back=10, forward=3))

    if rms_db is not None and len(rms_db) >= n:
        level = rms_db[:n]
        kernel = 61
        padded = np.pad(level, kernel // 2, mode="edge")
        baseline = np.array([np.median(padded[i:i + kernel]) for i in range(n)])
        spread = max(1.5, float(np.std(level - baseline)))
        z = np.clip((level - baseline) / spread - 0.8, 0, 3)
        tracks["audio_peak"] = _norm(_smooth(z, back=6, forward=2))
    else:
        tracks["audio_peak"] = np.zeros(n)

    # "Most replayed" heatmap. The first seconds are always hot; ignore them.
    heat = np.zeros(n)
    for h in info.get("heatmap") or []:
        a, b = int(h["start_time"]), min(n, int(math.ceil(h["end_time"])))
        if b > 30:
            heat[max(a, 30):b] = h["value"]
    if heat.any():
        heat = np.clip(heat - np.median(heat[heat > 0]), 0, None)
    tracks["replay"] = _norm(heat, q=99)

    comments = []
    for c in info.get("comments") or []:
        for m in COMMENT_TS.finditer(c.get("text", "")):
            t = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            if t < duration:
                comments.append((t, 1 + math.log1p(c.get("likes") or 0)))
    tracks["comments"] = _norm(_smooth(_impulses(n, comments), back=2, forward=12))

    terms = [t for t in (source.core_topics + playbook.brand_terms) if t]
    topic_events, number_events, cast_events, topic_number_events = [], [], [], []
    topic_times = [u.start for u in speech if any(t in u.text for t in terms)]
    focus = set(focus_cast or [])
    alias_map = {a: m.name for m in source.cast for a in [m.name, *m.aliases]}
    for u in speech:
        hits = sum(1 for t in terms if t in u.text)
        if hits:
            topic_events.append((u.start, min(3, hits)))
        if NUMBER.search(u.text):
            number_events.append((u.start, 1.0))
            # "882 on the mock exam" beats "3 bowls of ramen": a figure matters when
            # the source's own subject is what is being measured.
            if any(abs(t - u.start) <= TOPIC_NUMBER_WINDOW for t in topic_times):
                topic_number_events.append((u.start, 1.0))
        if focus and any(alias in u.text and alias_map[alias] in focus for alias in alias_map):
            cast_events.append((u.start, 1.0))
    tracks["core_topic"] = _norm(_smooth(_impulses(n, topic_events), back=4, forward=8))
    tracks["number"] = _norm(_smooth(_impulses(n, number_events), back=3, forward=6))
    tracks["topic_number"] = _norm(_smooth(_impulses(n, topic_number_events), back=3, forward=8))
    tracks["cast_focus"] = _norm(_smooth(_impulses(n, cast_events), back=4, forward=8))

    # Banter: many short turns per 10 s means a lively exchange, not a monologue.
    turns = _impulses(n, [(u.start, 1.0) for u in speech if len(u.text) <= 14])
    tracks["banter"] = _norm(_smooth(turns, back=5, forward=5))

    # A digression is penalised while its words keep coming up, plus a short tail.
    off = np.zeros(n)
    for u in speech:
        if any(t in u.text for t in source.off_topics):
            off[int(u.start): min(n, int(u.end) + 8)] = 1
    tracks["off_topic"] = off
    return tracks


def combine(tracks: dict[str, np.ndarray], playbook: Playbook) -> np.ndarray:
    total = np.zeros(len(next(iter(tracks.values()))))
    for name, weight in playbook.signal_weights.items():
        if name in tracks:
            total += weight * tracks[name]
    if "off_topic" in tracks:
        total *= 1 - (1 - playbook.off_topic_penalty) * tracks["off_topic"]
    return total
