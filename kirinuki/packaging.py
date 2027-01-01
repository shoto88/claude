"""Titles, thumbnail copy, descriptions with full source credit, chapters, tags."""

from __future__ import annotations

import re

from .config import Channel, Playbook, Source
from .db import DB, Moment
from .llm import LLM, write_title
from .signals import NUMBER

PUNCT = "、。！？!?「」『』 　"


def clean_hook(text: str | None, max_chars: int = 12) -> str:
    """Shorten a punchline to bracket length: the whole line if it fits, otherwise
    its longest clause that does."""
    if not text:
        return ""
    text = re.sub(r"[【】\[\]]", "", text).strip(PUNCT)
    if len(text) <= max_chars:
        return text
    clauses = [c.strip(PUNCT) for c in re.split(r"[、。！？!? ]", text)]
    fitting = [c for c in clauses if 3 <= len(c) <= max_chars]
    return max(fitting, key=len) if fitting else ""


SPOKEN_ENDING = re.compile(r"(でした|だった|やった|です|なんですよ|ですよ|やねん|なんよ)(ね|よ|けど)?$")


def number_fact(db: DB, moments: list[Moment], source: Source, max_chars: int = 28) -> str:
    """The line that states the figure ("東大プレの物理で1240人中4位"), taken from
    the first of `moments` that has one. Lines naming the source's own subject win."""
    for m in moments:
        best, best_rank = "", (-1, 0)
        for u in db.utterances(m.video_id, m.start, m.end):
            if u.kind != "speech" or not NUMBER.search(u.text):
                continue
            text = SPOKEN_ENDING.sub("", u.text.strip(PUNCT))
            if len(text) > max_chars:
                clauses = [c.strip(PUNCT) for c in re.split(r"[、。]", text)]
                fitting = [c for c in clauses if NUMBER.search(c) and len(c) <= max_chars]
                if not fitting:
                    continue
                text = SPOKEN_ENDING.sub("", max(fitting, key=len))
            text = text.replace("、", "")
            rank = (sum(t in text for t in source.core_topics), len(text))
            if len(text) >= 5 and rank > best_rank:
                best, best_rank = text, rank
        if best:
            return best
    return ""


def strip_brackets(title: str) -> str:
    return re.sub(r"【[^】]*】|\[[^\]]*\]", "", title or "").strip()


def make_copy(
    db: DB, plan: dict, channel: Channel, sources: dict[str, Source], playbook: Playbook,
    llm: LLM | None = None,
) -> dict:
    """Returns {title, hook, thumb_top, thumb_main}."""
    moments = {m.id: m for m in db.moments()}
    chosen: list[Moment] = [moments[i] for i in plan["moment_ids"] if i in moments]
    hero = moments.get(plan.get("hero_moment_id")) or (chosen[0] if chosen else None)
    source = sources[db.video(plan["segments"][0]["video_id"])["source_id"]]
    suffix = source.rules.title_suffix
    quote = (plan.get("hook") or "").strip(PUNCT)
    hook = clean_hook(quote)
    punch = quote if 0 < len(quote) <= 18 else hook
    kind = plan["kind"]
    narrative = channel.title_style == "narrative" and kind != "short"
    ranked = ([hero] if hero else []) + sorted(
        (m for m in chosen if m is not hero), key=lambda m: -m.score)
    fact = number_fact(db, ranked, source) if narrative else ""

    if kind == "themed_compilation":
        core = plan["theme_title"]
        if plan.get("part") and plan["part"] > 1:
            core += f" part{plan['part']}"
        thumb_main = punch or strip_brackets(core)[:14]
        thumb_top = core if punch else ""
    else:
        video = db.video(plan["segments"][0]["video_id"])
        core = (hero.summary if hero and hero.summary else strip_brackets(video["title"]))[:34]
        thumb_main = punch or core[:14]
        thumb_top = "・".join(hero.cast_names[:2]) if hero and hero.cast_names else ""

    if narrative and fact:
        # Two beats, like the strongest channels: the fact on top, the reaction below.
        thumb_top = fact

    if llm:
        draft = _compose(narrative, fact, quote, hook, core)
        better = write_title(llm, source, channel, playbook, kind, draft, chosen,
                             plan.get("theme_title"), narrative=narrative)
        if better:
            if kind != "themed_compilation":
                core = better["title_core"]
            if narrative:
                fact = better["hook"].strip(PUNCT)[:34] or fact
            else:
                hook = clean_hook(better["hook"]) or hook
            thumb_main = better["thumb_main"] or thumb_main
            thumb_top = better["thumb_top"] or thumb_top

    title = _compose(narrative, fact, quote, hook, core)
    if kind == "short":
        title = (quote or hook or core)[:40]
    budget = 100 - len(suffix) - (8 if kind == "short" else 0)
    title = title[:budget] + suffix
    if kind == "short":
        title += " #shorts"
    return {"title": title, "hook": hook, "thumb_top": thumb_top[:28], "thumb_main": thumb_main[:18]}


def _compose(narrative: bool, fact: str, quote: str, hook: str, core: str) -> str:
    if not narrative:
        return f"【{hook}】{core}" if hook else core
    if fact:
        return f"{fact}。{core}"
    return f"「{quote}」{core}" if 0 < len(quote) <= 24 else core


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def source_url(video_id: str, t: float | None = None) -> str:
    base = f"https://www.youtube.com/watch?v={video_id}"
    return f"{base}&t={int(t)}s" if t else base


def build_chapters(timeline: list[dict]) -> list[tuple[float, str]]:
    """timeline: [{offset, duration, label, role}] → chapters YouTube accepts
    (first at 0:00, at least three, each at least ten seconds)."""
    chapters: list[tuple[float, str]] = []
    for item in timeline:
        # The cold open is shorter than YouTube's 10 s chapter minimum; it becomes
        # part of the first chapter, which is pinned to 0:00 below.
        if item["role"] in ("card", "end", "cold_open"):
            continue
        label = item.get("label") or ""
        for sub in item.get("chapters") or [{"t": 0, "label": label}]:
            t = item["offset"] + sub["t"]
            text = (sub["label"] or label or "見どころ").strip()[:40]
            if chapters and t - chapters[-1][0] < 10:
                continue
            chapters.append((t, text))
    if chapters:
        chapters[0] = (0.0, chapters[0][1])
    return chapters if len(chapters) >= 3 else []


def build_description(
    db: DB, plan: dict, channel: Channel, sources: dict[str, Source], timeline: list[dict],
) -> str:
    segs = plan["segments"]
    source_ids = []
    for seg in segs:
        sid = db.video(seg["video_id"])["source_id"]
        if sid not in source_ids:
            source_ids.append(sid)
    first = sources[source_ids[0]]
    lines: list[str] = []
    if channel.viewer_note:
        lines += [channel.viewer_note, ""]
    lines.append(first.rules.credit_header)
    seen = set()
    for seg in segs:
        key = (seg["video_id"], int(seg["start"]))
        if key in seen:
            continue
        seen.add(key)
        video = db.video(seg["video_id"])
        lines.append(video["title"] or seg["video_id"])
        lines.append(source_url(seg["video_id"], seg["start"]))
    chapters = build_chapters(timeline)
    if chapters:
        lines.append("")
        lines += [f"{fmt_ts(t)} {label}" for t, label in chapters]
    lines.append("")
    for sid in source_ids:
        source = sources[sid]
        lines.append(f"本家: {source.name}")
        for ref in source.channels:
            lines.append(ref if ref.startswith("http") else f"https://www.youtube.com/{ref}")
        lines += source.rules.description_footer
        share = source.permission.revenue_share_to_source
        if not channel.youtube.monetized:
            lines.append("※このチャンネルは収益化していません。")
        elif share:
            lines.append(f"※収益化しています（収益の{round(share * 100)}%は{source.name}側）。")
    lines.append("")
    lines.append("テロップ・構成・編集は当チャンネルによるものです。出演者の発言の意図を変える編集はしていません。")
    tags = list(dict.fromkeys(channel.hashtags + [f"#{sources[s].name}" for s in source_ids]
                              + ["#切り抜き"]))
    lines.append(" ".join(tags[:12]))
    text = "\n".join(lines)
    return text[:4990]


def build_tags(db: DB, plan: dict, channel: Channel, sources: dict[str, Source]) -> list[str]:
    moments = {m.id: m for m in db.moments()}
    tags: list[str] = []
    for seg in plan["segments"]:
        source = sources[db.video(seg["video_id"])["source_id"]]
        tags += [source.name, f"{source.name}切り抜き", "切り抜き"]
    for mid in plan["moment_ids"]:
        if mid in moments:
            tags += moments[mid].cast_names
    out, size = [], 0
    for tag in dict.fromkeys(tags):
        if size + len(tag) + 1 > 450:
            break
        out.append(tag)
        size += len(tag) + 1
    return out
