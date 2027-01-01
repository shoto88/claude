"""Turn raw channel listings into an "essence" playbook.

Every video is scored by *lift*: its views divided by the median views of its own
channel. Lift removes channel size, so we can ask which packaging choices (length,
title shape, format, subject) beat a channel's own baseline, and pool the answer
across channels.
"""

from __future__ import annotations

import json
import re
import statistics as st
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

MIN_AGE_DAYS = 10  # newer videos have not collected their views yet
MIN_CHANNEL_VIDEOS = 8

DURATION_BUCKETS = [
    ("<1m", 0, 60),
    ("1-3m", 60, 180),
    ("3-8m", 180, 480),
    ("8-12m", 480, 720),
    ("12-20m", 720, 1200),
    ("20-40m", 1200, 2400),
    ("40m+", 2400, 10**9),
]

# Title features. Each is (name, predicate). Kept as regexes so the same
# definitions are reused when the factory scores its own generated titles.
TITLE_FEATURES: dict[str, str] = {
    "leading_hook_bracket": r"^【[^】]{1,24}】",
    "quote_in_title": r"「[^」]{2,}」|『[^』]{2,}』",
    "concrete_number": r"\d+(\.\d+)?\s*(点|位|人|問|万|億|円|歳|年|回|%|％|差|倍|選|連|時間|分|秒|cm|kg)",
    "compilation_shu": r"集(\s|【|$|part|Part|PART|#|\d)",
    "series_part": r"(?i)part\s*\d+|その\d+|#\d+|第\d+弾",
    "matome_digest": r"まとめ|総集編|ダイジェスト|名シーン\d*選|\d+選",
    "explainer": r"解説|図で|補足|とは[？?]?",
    "story_verb_ending": r"(する|した|なる|なった|しまう|れる|取る|解く|語る|闘う|証明)(\s*【|$)",
    "superlative_genius": r"天才|神童|首席|最強|無双|伝説|えぐ|エグ|やば|ヤバ|強すぎ|すぎる|すぎた",
    "school_brand": r"灘|東大|理三|理Ⅲ|京大|一橋|鉄緑|共テ|模試|偏差値|入試|受験",
    "edgy_word": r"失言|言い過ぎ|暴言|失礼|炎上|ブチギレ|ドン引き|舐め|なめ",
    "www_laugh": r"w{2,}|ｗ{2,}|爆笑|笑える|おもしろ|面白",
    "hand_drawn": r"手描き",
    "question": r"[？?]",
}

FORMATS: list[tuple[str, str]] = [
    ("hand_drawn", r"手描き"),
    ("digest", r"総集編|ダイジェスト|名シーン\d*選|名シーンまとめ|\d{4}年\d{1,2}月|\d{4}年\s"),
    ("themed_compilation", r"集(\s|【|$|part|Part|PART|#|\d)|まとめ|\d+選"),
    ("explainer", r"解説|図で|補足"),
    ("single_story", r".*"),
]


@dataclass
class Row:
    channel: str
    group: str
    video_id: str
    title: str
    duration: float
    views: int
    age_days: float | None
    lift: float


def load_rows(data_dir: Path, now: float | None = None) -> tuple[list[Row], list[dict]]:
    now = now or time.time()
    rows: list[Row] = []
    channels: list[dict] = []
    for path in sorted(data_dir.glob("*.json")):
        data = json.loads(path.read_text())
        vids = [
            v
            for v in data.get("videos", [])
            if v.get("view_count") is not None and v.get("duration") and v.get("title")
        ]
        mature = []
        for v in vids:
            age = (now - v["timestamp"]) / 86400 if v.get("timestamp") else None
            if age is None or age >= MIN_AGE_DAYS:
                mature.append((v, age))
        summary = {
            "channel": data.get("channel"),
            "handle": data.get("handle"),
            "group": data.get("group"),
            "videos": len(vids),
            "shorts": len(data.get("shorts", [])),
            "description": (data.get("description") or "").strip(),
        }
        if len(mature) >= MIN_CHANNEL_VIDEOS:
            median = st.median(v["view_count"] for v, _ in mature) or 1
            ts = [v["timestamp"] for v, _ in mature if v.get("timestamp")]
            span_days = (max(ts) - min(ts)) / 86400 if len(ts) > 1 else 0
            summary.update(
                median_views=int(median),
                p90_views=int(_quantile([v["view_count"] for v, _ in mature], 0.9)),
                median_minutes=round(st.median(v["duration"] for v, _ in mature) / 60, 1),
                videos_per_week=round(len(mature) / span_days * 7, 1) if span_days > 7 else None,
            )
            for v, age in mature:
                rows.append(
                    Row(
                        channel=data.get("channel") or path.stem,
                        group=data.get("group") or "",
                        video_id=v["id"],
                        title=v["title"],
                        duration=v["duration"],
                        views=v["view_count"],
                        age_days=age,
                        lift=v["view_count"] / median,
                    )
                )
        channels.append(summary)
    return rows, channels


def _quantile(values: list[float], q: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    return s[min(len(s) - 1, int(len(s) * q))]


def _stat(lifts: list[float]) -> dict:
    if not lifts:
        return {"n": 0}
    return {
        "n": len(lifts),
        "median_lift": round(st.median(lifts), 2),
        "hit_rate": round(sum(1 for x in lifts if x >= 2) / len(lifts), 3),
        "flop_rate": round(sum(1 for x in lifts if x <= 0.5) / len(lifts), 3),
    }


def classify_format(title: str) -> str:
    for name, pattern in FORMATS:
        if re.search(pattern, title):
            return name
    return "single_story"


def title_features(title: str) -> dict[str, bool]:
    return {name: bool(re.search(pat, title)) for name, pat in TITLE_FEATURES.items()}


def duration_bucket(seconds: float) -> str:
    for name, lo, hi in DURATION_BUCKETS:
        if lo <= seconds < hi:
            return name
    return DURATION_BUCKETS[-1][0]


def analyze(
    data_dir: Path,
    focus_group: str = "raiju_clips",
    cast: list[str] | None = None,
    now: float | None = None,
    topics: list[str] | None = None,
) -> dict:
    from .watch import classify_title

    rows, channels = load_rows(data_dir, now=now)
    clip_rows = [r for r in rows if not r.group.startswith("source_")]
    focus = [r for r in clip_rows if r.group == focus_group]
    bench = [r for r in clip_rows if r.group != focus_group]

    def by_duration(rs: list[Row]) -> dict:
        buckets: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            buckets[duration_bucket(r.duration)].append(r.lift)
        return {name: _stat(buckets.get(name, [])) for name, _, _ in DURATION_BUCKETS}

    def by_feature(rs: list[Row]) -> dict:
        out = {}
        for name in TITLE_FEATURES:
            with_f = [r.lift for r in rs if title_features(r.title)[name]]
            without = [r.lift for r in rs if not title_features(r.title)[name]]
            if len(with_f) < 5:
                continue
            s = _stat(with_f)
            s["median_lift_without"] = round(st.median(without), 2) if without else None
            s["advantage"] = (
                round(s["median_lift"] / s["median_lift_without"], 2)
                if s["median_lift_without"]
                else None
            )
            out[name] = s
        return dict(sorted(out.items(), key=lambda kv: -(kv[1]["advantage"] or 0)))

    def by_format(rs: list[Row]) -> dict:
        groups: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            groups[classify_format(r.title)].append(r.lift)
        return {k: _stat(v) for k, v in sorted(groups.items(), key=lambda kv: -st.median(kv[1]))}

    def title_length(rs: list[Row]) -> dict:
        buckets: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            core = re.sub(r"【[^】]*切り抜き[^】]*】", "", r.title)
            n = len(core)
            key = "<=15" if n <= 15 else "16-25" if n <= 25 else "26-40" if n <= 40 else "41+"
            buckets[key].append(r.lift)
        return {k: _stat(buckets.get(k, [])) for k in ("<=15", "16-25", "26-40", "41+")}

    def by_title_pattern(rs: list[Row]) -> dict:
        """Who + what was measured + the figure, against titles missing one of them."""
        groups: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            groups[classify_title(r.title, cast or [], topics or [])].append(r.lift)
        return {k: _stat(v) for k, v in sorted(groups.items(), key=lambda kv: -st.median(kv[1]))}

    cast_stats = {}
    for name in cast or []:
        lifts = [r.lift for r in focus if name in r.title]
        if len(lifts) >= 4:
            cast_stats[name] = _stat(lifts)
    cast_stats = dict(sorted(cast_stats.items(), key=lambda kv: -kv[1]["median_lift"]))

    hooks: dict[str, list[float]] = defaultdict(list)
    for r in focus:
        m = re.match(r"^【([^】]{1,24})】", r.title)
        if m and "切り抜き" not in m.group(1):
            hooks[m.group(1)].append(r.lift)

    def top(rs: list[Row], n: int) -> list[dict]:
        return [
            {
                "channel": r.channel,
                "title": r.title,
                "views": r.views,
                "minutes": round(r.duration / 60, 1),
                "lift": round(r.lift, 1),
                "format": classify_format(r.title),
                "video_id": r.video_id,
            }
            for r in sorted(rs, key=lambda r: -r.views)[:n]
        ]

    def flops(rs: list[Row], n: int) -> list[dict]:
        return [
            {
                "channel": r.channel,
                "title": r.title,
                "views": r.views,
                "minutes": round(r.duration / 60, 1),
                "lift": round(r.lift, 2),
                "format": classify_format(r.title),
            }
            for r in sorted(rs, key=lambda r: r.lift)[:n]
        ]

    return {
        "generated_at": int(now or time.time()),
        "method": {
            "lift": "views / median views of the same channel",
            "hit": "lift >= 2",
            "flop": "lift <= 0.5",
            "min_age_days": MIN_AGE_DAYS,
            "caveat": "Listing data only. Dates are approximate and older videos have had "
            "more time to collect views; treat small-n rows as hints, not facts.",
        },
        "channels": sorted(channels, key=lambda c: -(c.get("median_views") or 0)),
        "focus_group": focus_group,
        "focus": {
            "n_videos": len(focus),
            "duration": by_duration(focus),
            "title_pattern": by_title_pattern(focus),
            "title_features": by_feature(focus),
            "formats": by_format(focus),
            "title_length": title_length(focus),
            "cast": cast_stats,
            "hook_brackets_top": [
                {"hook": k, "lift": round(st.median(v), 1)}
                for k, v in sorted(hooks.items(), key=lambda kv: -st.median(kv[1]))[:25]
            ],
            "top_videos": top(focus, 40),
            "flops": flops(focus, 25),
        },
        "benchmark": {
            "n_videos": len(bench),
            "duration": by_duration(bench),
            "title_features": by_feature(bench),
            "formats": by_format(bench),
            "title_length": title_length(bench),
        },
    }
