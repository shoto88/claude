"""Decide what to make: themed compilations across the whole archive, a single
story from one video, and shorts. A plan is plain JSON so it can be reviewed,
edited by hand, and re-rendered."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from .config import Channel, Playbook, Source, Theme
from .db import DB, Moment, Utterance
from .llm import effective_score

MAX_PER_VIDEO = 3


def resolve_themes(channel: Channel, sources: dict[str, Source], moments: list[Moment]) -> list[Theme]:
    """Explicit themes first, then themes inferred from what the archive holds."""
    themes = list(channel.themes)
    if not channel.auto_themes:
        return themes
    have = {t.id for t in themes}

    def add(theme: Theme) -> None:
        if theme.id not in have:
            themes.append(theme)
            have.add(theme.id)

    for name in channel.focus_cast:
        add(Theme(id=f"cast-{_slug(name)}", title_core=f"{name}の名場面集", any_cast=[name]))
    tag_counts = Counter(t for m in moments for t in m.tags)
    generic = {"laugh", "replay", "comment_pick", "number", "topic_number"}
    for tag, count in tag_counts.most_common(12):
        if tag in generic or count < 6:
            continue
        cast = _dominant_cast([m for m in moments if tag in m.tags])
        core = f"{cast}の{tag}集" if cast else f"{tag}集"
        add(Theme(id=f"tag-{_slug(tag)}", title_core=core, keywords=[tag],
                  any_cast=[cast] if cast else []))
    add(Theme(id="replay-top", title_core="リプレイ回数が最も多いシーン集", keywords=["replay"]))
    add(Theme(id="laugh-top", title_core="爆笑が起きた瞬間集", keywords=["laugh"],
              require_laughter=True))
    return themes


def _slug(text: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return ascii_part or "x" + "".join(f"{ord(c):x}" for c in text)[:16]


def _dominant_cast(moments: list[Moment]) -> str | None:
    counts = Counter(c for m in moments for c in m.cast_names)
    if not counts:
        return None
    name, n = counts.most_common(1)[0]
    return name if n >= 0.6 * len(moments) else None


def matches(theme: Theme, m: Moment) -> bool:
    if theme.any_cast and not set(theme.any_cast) & set(m.cast_names):
        return False
    if theme.require_laughter and m.signals.get("laughter", 0) < 0.3:
        return False
    if not theme.keywords:
        return True
    return any(k in m.tags or k in m.text for k in theme.keywords)


def _available(db: DB, channel: Channel, playbook: Playbook, moments: list[Moment],
               kind: str) -> list[Moment]:
    counts = db.moment_use_counts()
    mine = db.moments_used_by(channel.id)
    out = []
    for m in moments:
        if effective_score(m) <= 0 or m.id in mine:
            continue
        # A short may tease a moment that also appears in a long video of ours,
        # but two long videos must never share footage.
        if kind != "short" and counts.get(m.id, 0) >= playbook.max_reuse_of_moment:
            continue
        out.append(m)
    return sorted(out, key=effective_score, reverse=True)


def plan_compilation(
    db: DB, channel: Channel, theme: Theme, sources: dict[str, Source], playbook: Playbook,
) -> dict | None:
    pool = db.moments(source_ids=channel.source_ids)
    candidates = [m for m in _available(db, channel, playbook, pool, "themed_compilation")
                  if matches(theme, m)]
    lo, hi = (x * 60 for x in channel.long_target_minutes)
    chosen: list[Moment] = []
    per_video: dict[str, int] = defaultdict(int)
    total = 0.0
    for m in candidates:
        if per_video[m.video_id] >= MAX_PER_VIDEO:
            continue
        if total + m.duration > hi:
            continue
        chosen.append(m)
        per_video[m.video_id] += 1
        total += m.duration
    if len(chosen) < theme.min_moments or total < lo * 0.5:
        return None

    ranked = sorted(chosen, key=effective_score, reverse=True)
    best = ranked[0]
    opener = ranked[1] if len(ranked) > 1 else None
    middle = [m for m in ranked[2:]]
    middle.sort(key=lambda m: (db.video(m.video_id)["published_ts"] or 0, m.start))
    ordered = ([opener] if opener else []) + middle + [best]

    part = db.next_part(channel.id, theme.id)
    return {
        "kind": "themed_compilation",
        "theme_id": theme.id,
        "theme_title": theme.title_core,
        "part": part,
        "moment_ids": [m.id for m in ordered],
        "segments": [_segment(db, m) for m in ordered],
        "cold_open": cold_open(db, best, playbook),
        "hero_moment_id": best.id,
        "hook": best.quote,
        "thumb": {"video_id": best.video_id, "t": best.peak},
        "expected_seconds": round(total),
    }


def plan_story(
    db: DB, channel: Channel, video_id: str, sources: dict[str, Source], playbook: Playbook,
) -> dict | None:
    """Best contiguous stretch of one video. Never more than 60% of the original."""
    video = db.video(video_id)
    duration = video["duration"] or 0
    pool = [m for m in _available(db, channel, playbook, db.moments(video_ids=[video_id]),
                                  "single_story")]
    lo, hi = (x * 60 for x in channel.long_target_minutes)
    length = min(hi, duration * 0.6)
    if not pool or length < min(lo, 240):
        return None
    pool.sort(key=lambda m: m.start)
    best_window, best_score = None, 0.0
    for i, first in enumerate(pool):
        inside = [m for m in pool[i:] if m.end <= first.start + length]
        score = sum(effective_score(m) for m in inside)
        if score > best_score:
            best_window, best_score = inside, score
    if not best_window or len(best_window) < 2:
        return None
    start = max(0.0, best_window[0].start)
    end = min(duration, best_window[-1].end)
    hero = max(best_window, key=effective_score)
    return {
        "kind": "single_story",
        "theme_id": None,
        "part": None,
        "moment_ids": [m.id for m in best_window],
        "segments": [{
            "video_id": video_id, "start": round(start, 2), "end": round(end, 2),
            "moment_id": hero.id, "label": video["title"],
            "chapters": [
                {"t": round(m.start - start, 1), "label": m.summary or m.quote or "見どころ"}
                for m in best_window
            ],
        }],
        "cold_open": cold_open(db, hero, playbook),
        "hero_moment_id": hero.id,
        "hook": hero.quote,
        "thumb": {"video_id": video_id, "t": hero.peak},
        "expected_seconds": round(end - start),
    }


def plan_shorts(db: DB, channel: Channel, playbook: Playbook, count: int) -> list[dict]:
    pool = db.moments(source_ids=channel.source_ids)
    lo, hi = channel.short_target_seconds
    plans = []
    seen_videos: Counter = Counter()
    for m in _available(db, channel, playbook, pool, "short"):
        if len(plans) >= count:
            break
        if seen_videos[m.video_id] >= 2:
            continue
        start, end = m.start, m.end
        if end - start > hi:
            start = max(m.start, m.peak - (hi - 12))
            end = min(m.end, start + hi)
            start = _snap_start(db.utterances(m.video_id, start - 4, start + 4), start)
        if end - start < lo * 0.6:
            continue
        seen_videos[m.video_id] += 1
        plans.append({
            "kind": "short",
            "theme_id": None,
            "part": None,
            "moment_ids": [m.id],
            "segments": [{"video_id": m.video_id, "start": round(start, 2),
                          "end": round(end, 2), "moment_id": m.id,
                          "label": m.summary or m.quote or ""}],
            "cold_open": None,
            "hero_moment_id": m.id,
            "hook": m.quote,
            "thumb": {"video_id": m.video_id, "t": m.peak},
            "expected_seconds": round(end - start),
        })
    return plans


def _segment(db: DB, m: Moment) -> dict:
    video = db.video(m.video_id)
    return {
        "video_id": m.video_id,
        "start": m.start,
        "end": m.end,
        "moment_id": m.id,
        "label": m.summary or m.quote or (video["title"] or "")[:24],
    }


def _snap_start(utterances: list[Utterance], t: float) -> float:
    starts = [u.start for u in utterances if u.kind == "speech"]
    return min(starts, key=lambda s: abs(s - t)) - 0.1 if starts else t


def cold_open(db: DB, m: Moment, playbook: Playbook) -> dict | None:
    """A few seconds of the payoff, shown before anything else."""
    lo, hi = playbook.cold_open_seconds
    around = db.utterances(m.video_id, m.peak - 14, m.peak + 10)
    speech = [u for u in around if u.kind == "speech"]
    if not speech:
        return None
    laughs = [u for u in around if u.kind == "laughter"]
    anchor = min(laughs, key=lambda u: abs(u.start - m.peak)).start if laughs else m.peak
    before = [u for u in speech if u.start <= anchor]
    if not before:
        return None
    start = before[-1].start
    for u in reversed(before):
        if anchor - u.start > hi - 2.5:
            break
        start = u.start
        if anchor - u.start >= lo - 1.5:
            break
    end = anchor + 2.2
    reaction_ends = [u.end for u in laughs if u.start >= anchor - 0.1]
    if reaction_ends:
        end = max(end, min(reaction_ends))
    end = min(end, start + hi, m.end)
    start = max(start - 0.1, m.start)
    if end - start < 2.5:
        return None
    return {"video_id": m.video_id, "start": round(start, 2), "end": round(end, 2)}
