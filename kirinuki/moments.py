"""Propose clip-worthy moments from the signal tracks and snap them to natural
speech boundaries so a clip starts on a setup and ends after the payoff."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .config import Channel, Playbook, Settings, Source
from .db import DB, Moment, Utterance
from .signals import audio_rms, combine, compute_tracks

SETUP_GAP = 0.7
REACTIONS = ("laughter", "applause")
FILLER = re.compile(r"^(えー?|あー?|まあ?|うん|はい|そう|ね|で|いや|なんか|あの|その)+[、。]?$")


def detect_moments(
    video_id: str,
    duration: float,
    utterances: list[Utterance],
    info: dict,
    source: Source,
    playbook: Playbook,
    rms_db: np.ndarray | None = None,
    focus_cast: list[str] | None = None,
    max_moments: int | None = None,
) -> list[Moment]:
    tracks = compute_tracks(duration, utterances, info, source, playbook, rms_db, focus_cast)
    total = combine(tracks, playbook)
    n = len(total)
    if n < 10 or total.max() <= 0:
        return []
    smooth = np.convolve(total, np.ones(7) / 7, mode="same")
    lo, hi = playbook.moment_seconds
    separation = max(8.0, lo)
    ideal = lo * 1.8
    # Relative to the video's own best stretch, not to a share of its runtime: an
    # episode that is good most of the way through keeps all of its moments.
    threshold = 0.3 * np.percentile(smooth, 99)

    peaks: list[int] = []
    for i in np.argsort(-smooth):
        if smooth[i] < threshold:
            break
        if all(abs(int(i) - p) >= separation for p in peaks):
            peaks.append(int(i))
    limit = max_moments or max(6, int(duration / 60 * 1.5))

    events = sorted((u for u in utterances if u.kind in ("speech", *REACTIONS)),
                    key=lambda u: u.start)
    speech = [u for u in events if u.kind == "speech"]
    accepted: list[Moment] = []
    for peak in peaks[:limit]:
        anchor_start, anchor_end = _anchor(events, peak)
        end = _find_end(events, anchor_end, duration)
        start = _find_start(events, anchor_start, end, lo, hi, ideal)
        bounds = _fit(start, end, anchor_start, accepted, lo)
        if not bounds:
            continue
        moment = _build(video_id, *bounds, peak, anchor_start, smooth, tracks, speech, source)
        if moment:
            accepted.append(moment)
    return sorted(accepted, key=lambda m: m.start)


def _anchor(events: list[Utterance], peak: float) -> tuple[float, float]:
    """The payoff: the audience reaction nearest the peak. A peak can sit on the
    setup (a score being announced) with the reaction up to ~25 s later; with no
    reaction at all, assume the payoff follows the peak directly."""
    reactions = [u for u in events if u.kind in REACTIONS and peak - 4 <= u.start <= peak + 25]
    if reactions:
        # The joke comes before the laugh, so look ahead of the peak first.
        ahead = [u for u in reactions if u.start >= peak - 2]
        r = ahead[0] if ahead else reactions[-1]
        return r.start, r.end
    return float(peak) + 4, float(peak) + 7


def _gap_after(events: list[Utterance], t: float) -> float:
    nxt = next((u.start for u in events if u.start >= t - 0.05), None)
    return 1e9 if nxt is None else nxt - t


def _find_end(events: list[Utterance], anchor_end: float, duration: float) -> float:
    """End at the first pause after the reaction has died down."""
    ends = sorted(u.end for u in events if anchor_end - 0.05 <= u.end <= anchor_end + 25)
    for end in ends:
        if _gap_after(events, end) >= SETUP_GAP:
            return min(duration, end + 0.3)
    return min(duration, (ends[0] if ends else anchor_end) + 0.3)


def _find_start(events: list[Utterance], anchor_start: float, end: float,
                lo: float, hi: float, ideal: float) -> float:
    """Walk back to the pause that opens this exchange (the setup)."""
    best, best_cost = None, 1e9
    fallback, fallback_cost = None, 1e9
    prev_end = 0.0
    for u in events:
        if u.start >= anchor_start - 3:
            break
        length = end - u.start
        if u.kind == "speech" and lo <= length <= hi:
            gap = u.start - prev_end
            cost = abs(length - ideal) / 10 - min(gap, 1.5) * 1.5
            if FILLER.match(u.text.strip()):
                cost += 0.5
            if gap >= SETUP_GAP and cost < best_cost:
                best, best_cost = u.start, cost
            if abs(length - ideal) < fallback_cost:
                fallback, fallback_cost = u.start, abs(length - ideal)
        prev_end = max(prev_end, u.end)
    if best is None:
        best = fallback if fallback is not None else end - ideal
    return max(0.0, best - 0.15)


def _build(video_id: str, start: float, end: float, peak: int, anchor_start: float,
           smooth: np.ndarray, tracks: dict[str, np.ndarray], speech: list[Utterance],
           source: Source) -> Moment | None:
    inside = [u for u in speech if u.end > start and u.start < end]
    if not inside or end - start < 6:
        return None
    a, b = int(start), min(len(smooth), max(int(start) + 1, int(end)))
    signals = {name: round(float(track[a:b].mean()), 3) for name, track in tracks.items()}
    text = " ".join(u.text for u in inside)
    score = float(smooth[a:b].mean() * 0.6 + smooth[peak] * 0.4)
    return Moment(
        video_id=video_id, start=round(start, 2), end=round(end, 2), peak=round(anchor_start, 2),
        score=round(score, 4), signals=signals, text=text,
        quote=_pick_quote(inside, anchor_start),
        tags=_tags(text, signals, source), cast_names=_cast(text, source),
    )


def _fit(start: float, end: float, anchor: float, accepted: list[Moment],
         lo: float) -> tuple[float, float] | None:
    """Keep moments disjoint. Peaks are visited strongest first, so a later moment
    gives way: it is trimmed to the free side of its payoff, or dropped."""
    for other in accepted:
        if min(end, other.end) - max(start, other.start) <= 0.5:
            continue
        # A peak on the edge of a stronger moment is that moment's own spill-over.
        if other.start - 3 < anchor <= other.end:
            return None
        if anchor > other.end:
            start = max(start, other.end)
        else:
            end = min(end, other.start)
    return (start, end) if end - start >= lo * 0.6 and start <= anchor <= end else None


def _pick_quote(inside: list[Utterance], anchor: float) -> str | None:
    """The line right before the reaction is usually the punchline."""
    candidates = [u for u in inside if u.start <= anchor + 0.5 and 4 <= len(u.text) <= 26
                  and not FILLER.match(u.text.strip())]
    if not candidates:
        candidates = [u for u in inside if 4 <= len(u.text) <= 30]
    if not candidates:
        return None
    best = min(candidates, key=lambda u: abs(anchor - u.end) + (0 if len(u.text) <= 18 else 2))
    return best.text.strip("、。 ")


def _tags(text: str, signals: dict[str, float], source: Source) -> list[str]:
    tags = [t for t in source.core_topics if t in text]
    if signals.get("laughter", 0) >= 0.35:
        tags.append("laugh")
    if signals.get("replay", 0) >= 0.3:
        tags.append("replay")
    if signals.get("comments", 0) >= 0.3:
        tags.append("comment_pick")
    if signals.get("number", 0) >= 0.3:
        tags.append("number")
    if signals.get("topic_number", 0) >= 0.3:
        tags.append("topic_number")
    return tags


def _cast(text: str, source: Source) -> list[str]:
    found = []
    for member in source.cast:
        if any(alias in text for alias in [member.name, *member.aliases]):
            found.append(member.name)
    return found


def index_video(
    db: DB, settings: Settings, source: Source, playbook: Playbook, video_id: str,
    channels: list[Channel] | None = None,
) -> int:
    """Compute signals and store moments for one transcribed video."""
    video = db.video(video_id)
    utterances = db.utterances(video_id)
    media = Path(video["media_path"])
    duration = video["duration"] or (utterances[-1].end if utterances else 0)
    rms = audio_rms(media, duration) if media.exists() else None
    focus = sorted({name for c in channels or [] for name in c.focus_cast})
    moments = detect_moments(
        video_id, duration, utterances, video["info"], source, playbook, rms, focus,
    )
    db.replace_moments(video_id, moments)
    db.set_video(video_id, status="indexed")
    return len(moments)
