"""Follow one clip channel over time: which of its videos are gaining views right
now, and which kinds of title and length carry it.

The survey baseline in research/data is a single day. A watch snapshot is taken
later and compared against the previous one, so "growing" is measured as views
gained per day rather than guessed from totals.
"""

from __future__ import annotations

import json
import re
import statistics as st
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..signals import NUMBER

LENGTH_BUCKETS = [("〜12分", 0, 12), ("12〜20分", 12, 20), ("20〜28分", 20, 28), ("28分〜", 28, 1e9)]
DIGEST = re.compile(r"\d+選|まとめ|総集編|ダイジェスト|振り返")


def snapshot_name(handle: str, ts: float) -> str:
    day = datetime.fromtimestamp(ts, ZoneInfo("Asia/Tokyo")).strftime("%Y%m%d")
    return f"{handle.lstrip('@')}__{day}.json"


def previous_snapshot(ref: str, watch_dir: Path, data_dir: Path, before: float) -> dict | None:
    """The latest earlier snapshot of this channel, from watch history or the survey."""
    found: list[dict] = []
    for path in [*watch_dir.glob("*.json"), *data_dir.glob("*.json")]:
        data = json.loads(path.read_text())
        same = ref in (data.get("ref"), data.get("handle"), data.get("channel_id"))
        if same and data.get("collected_at", 0) < before - 3600:
            found.append(data)
    return max(found, key=lambda d: d["collected_at"]) if found else None


def growth(prev: dict | None, cur: dict) -> list[dict]:
    """Per video, newest first: views now, and views gained per day since `prev`."""
    before = {v["id"]: v for v in (prev or {}).get("videos", [])}
    days = (cur["collected_at"] - prev["collected_at"]) / 86400 if prev else None
    rows = []
    for v in cur.get("videos", []):
        if v.get("view_count") is None:
            continue
        old = before.get(v["id"])
        gain = v["view_count"] - old["view_count"] if old and old.get("view_count") is not None else None
        age = (cur["collected_at"] - v["timestamp"]) / 86400 if v.get("timestamp") else None
        rows.append({
            "id": v["id"], "title": v["title"], "minutes": round((v.get("duration") or 0) / 60, 1),
            "age_days": round(age, 1) if age is not None else None,
            "views": v["view_count"], "gain": gain,
            "gain_per_day": round(gain / days) if gain is not None and days else None,
            "new": bool(prev) and old is None,
        })
    return rows


def _core(title: str) -> str:
    return re.sub(r"【[^】]*切り抜き[^】]*】", "", title).strip()


def classify_title(title: str, cast: list[str], topics: list[str]) -> str:
    core = _core(title)
    if DIGEST.search(core):
        return "ダイジェスト・まとめ"
    person = any(name in core for name in cast)
    topic = any(t in core for t in topics)
    number = bool(NUMBER.search(core))
    if topic and number:
        return "人物 × 題材 × 数字" if person else "題材 × 数字"
    if topic:
        return "題材あり・数字なし"
    if number:
        return "数字のみ（題材なし）"
    return "その他"


def _table(rows: list[dict], key, median: float) -> list[dict]:
    groups: dict[str, list[int]] = {}
    for r in rows:
        groups.setdefault(key(r), []).append(r["views"])
    out = [{"label": label, "n": len(v), "median_views": int(st.median(v)),
            "lift": round(st.median(v) / median, 2)} for label, v in groups.items()]
    return sorted(out, key=lambda r: -r["lift"])


def patterns(cur: dict, cast: list[str], topics: list[str], min_age_days: float = 3.0) -> dict:
    """Median views by title pattern, title opening and length, relative to the
    channel's own median. Videos younger than `min_age_days` are left out."""
    rows = [r for r in growth(None, cur) if r["age_days"] is None or r["age_days"] >= min_age_days]
    if not rows:
        return {"n": 0, "median_views": 0, "by_title": [], "by_opening": [], "by_length": []}
    median = st.median(r["views"] for r in rows) or 1

    def length(r: dict) -> str:
        return next(name for name, lo, hi in LENGTH_BUCKETS if lo <= r["minutes"] < hi)

    return {
        "n": len(rows), "median_views": int(median),
        "by_title": _table(rows, lambda r: classify_title(r["title"], cast, topics), median),
        "by_opening": _table(
            rows, lambda r: "【】で始まる" if _core(r["title"]).startswith("【") else "文で始まる", median),
        "by_length": _table(rows, length, median),
    }


def watch(ref: str, watch_dir: Path, data_dir: Path, cast: list[str], topics: list[str],
          limit: int = 60, cur: dict | None = None) -> dict:
    from .collect import collect_channel

    cur = cur or collect_channel(ref, limit=limit)
    prev = previous_snapshot(ref, watch_dir, data_dir, cur["collected_at"])
    watch_dir.mkdir(parents=True, exist_ok=True)
    path = watch_dir / snapshot_name(cur.get("handle") or ref, cur["collected_at"])
    path.write_text(json.dumps(cur, ensure_ascii=False, indent=1))
    rows = growth(prev, cur)
    recent = [r for r in rows if r["age_days"] is not None and r["age_days"] <= 14]
    return {
        "path": path, "channel": cur.get("channel"), "rows": rows,
        "days_since_previous": round((cur["collected_at"] - prev["collected_at"]) / 86400, 1)
        if prev else None,
        "uploads_last_14_days": len(recent),
        "patterns": patterns(cur, cast, topics),
        "collected_at": cur["collected_at"],
    }
