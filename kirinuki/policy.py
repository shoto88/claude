"""Permission and originality gates.

Nothing is rendered or uploaded for a source whose permission does not cover it,
and every package is checked for the credit the source asks for. These are hard
stops, not warnings: a clip channel lives or dies on the creator's goodwill and
on YouTube's reused-content review.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .config import Channel, Playbook, Source

CLIPPABLE = {"open_until_monetization", "granted", "guideline"}


@dataclass
class Issue:
    level: str  # "block" | "warn"
    code: str
    message: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.code}: {self.message}"


def blocking(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.level == "block"]


def check_source(source: Source, channel: Channel, for_upload: bool = False) -> list[Issue]:
    issues: list[Issue] = []
    p = source.permission
    if p.status not in CLIPPABLE:
        issues.append(Issue(
            "block", "permission",
            f"{source.name}: permission status is '{p.status}'. Record the creator's "
            "guideline or approval in configs/sources.yaml before clipping.",
        ))
    if not p.evidence:
        issues.append(Issue("warn", "permission_evidence",
                            f"{source.name}: no evidence recorded for the permission status."))
    if for_upload and channel.youtube.monetized and not p.allow_monetized_upload:
        issues.append(Issue(
            "block", "monetization_notice",
            f"{channel.name} is monetized but {source.name} has not agreed to it yet. "
            f"Required step: {p.on_monetization or 'contact the creator'}"
            + (f" ({p.contact})" if p.contact else "") + ".",
        ))
    if re.search(r"公式|official", channel.name, re.I):
        issues.append(Issue("block", "impersonation",
                            "Channel name must not suggest it is the official channel."))
    return issues


def check_video(source: Source, video: dict, now: float | None = None) -> list[Issue]:
    issues: list[Issue] = []
    title = video.get("title") or ""
    for pattern in source.rules.exclude_video_title_patterns:
        if re.search(pattern, title):
            issues.append(Issue("block", "excluded_video",
                                f"'{title}' matches excluded pattern /{pattern}/."))
    published = video.get("published_ts")
    if published and source.rules.min_days_after_publish:
        age_days = ((now or time.time()) - published) / 86400
        if age_days < source.rules.min_days_after_publish:
            issues.append(Issue(
                "block", "too_fresh",
                f"'{title}' is {age_days:.1f} days old; wait "
                f"{source.rules.min_days_after_publish} days so the clip does not "
                "compete with the original.",
            ))
    return issues


def check_package(
    sources: dict[str, Source], channel: Channel, meta: dict, playbook: Playbook
) -> list[Issue]:
    """meta: {title, description, kind, segments:[{video_id, source_id, url}], ...}"""
    issues: list[Issue] = []
    title, description = meta.get("title", ""), meta.get("description", "")
    used_sources = {seg["source_id"] for seg in meta.get("segments", [])}
    for sid in used_sources:
        source = sources[sid]
        if source.rules.title_suffix and source.rules.title_suffix not in title:
            issues.append(Issue("block", "title_suffix",
                                f"Title must carry {source.rules.title_suffix}."))
        for pattern in source.rules.forbid_title_patterns:
            if re.search(pattern, title):
                issues.append(Issue("block", "forbidden_title",
                                    f"Title matches forbidden pattern /{pattern}/."))
    missing = sorted({
        seg["video_id"] for seg in meta.get("segments", [])
        if seg["video_id"] not in description
    })
    if missing:
        issues.append(Issue("block", "missing_credit",
                            f"Description lacks source links for: {', '.join(missing)}."))
    if len(title) > 100:
        issues.append(Issue("block", "title_length", "YouTube titles are limited to 100 chars."))
    elif len(title) > playbook.title_max_chars:
        issues.append(Issue("warn", "title_long",
                            f"Title is {len(title)} chars; it will be truncated in search."))
    if len(description) > 5000:
        issues.append(Issue("block", "description_length", "Description exceeds 5000 chars."))

    transformed = meta.get("transformations", [])
    if len(transformed) < 2:
        issues.append(Issue(
            "block", "low_transformation",
            "Package adds fewer than two transformations (telop, re-ordering, teaser, "
            "chapters…). YouTube treats bare re-uploads as reused content.",
        ))
    if meta.get("kind") == "themed_compilation":
        n_sources = len({seg["video_id"] for seg in meta.get("segments", [])})
        if n_sources < playbook.min_sources_for_compilation:
            issues.append(Issue(
                "warn", "thin_compilation",
                f"Compilation draws on only {n_sources} source videos.",
            ))
    return issues
