"""Collect public listing data for competitor clip channels.

Only the channel-tab listing is read (titles, durations, view counts, approximate
dates). That needs no login and works from datacenter IPs, unlike per-video
extraction.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

LISTING_FIELDS = ("id", "title", "duration", "view_count", "timestamp")


def _ytdlp_json(
    url: str, limit: int | None = None, approximate_date: bool = True, lang: str | None = None
) -> dict:
    cmd = [sys.executable, "-m", "yt_dlp", "--flat-playlist", "-J", "--no-warnings"]
    if lang:
        cmd += ["--extractor-args", f"youtube:lang={lang}"]
    if limit:
        cmd += ["--playlist-end", str(limit)]
    if approximate_date:
        cmd += ["--extractor-args", "youtubetab:approximate_date"]
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip()[-500:] or f"yt-dlp failed for {url}")
    return json.loads(proc.stdout)


def channel_url(ref: str) -> str:
    if ref.startswith("http"):
        return ref.rstrip("/")
    if ref.startswith("@"):
        return f"https://www.youtube.com/{ref}"
    return f"https://www.youtube.com/channel/{ref}"


def collect_channel(ref: str, limit: int = 400) -> dict:
    """Return {channel, channel_id, handle, description, videos[], shorts[]}."""
    base = channel_url(ref)
    out: dict = {"ref": ref, "collected_at": int(time.time()), "videos": [], "shorts": []}
    for tab in ("videos", "shorts"):
        try:
            data = _ytdlp_json(f"{base}/{tab}", limit=limit)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            out[f"{tab}_error"] = str(exc)[:300]
            continue
        out.setdefault("channel", data.get("channel"))
        out.setdefault("channel_id", data.get("channel_id"))
        out.setdefault("handle", data.get("uploader_id"))
        out.setdefault("description", data.get("description"))
        out[tab] = [
            {k: e.get(k) for k in LISTING_FIELDS} for e in data.get("entries") or [] if e
        ]
        _restore_original_titles(out[tab], f"{base}/{tab}", limit)
    return out


def _restore_original_titles(entries: list[dict], url: str, limit: int) -> None:
    """The default listing has parseable counts but machine-translated titles for
    some videos; the lang=ja listing has original titles but unparseable counts.
    Fetch both and keep the Japanese title."""
    try:
        ja = _ytdlp_json(url, limit=limit, approximate_date=False, lang="ja")
    except (RuntimeError, subprocess.TimeoutExpired):
        return
    titles = {e["id"]: e.get("title") for e in ja.get("entries") or [] if e and e.get("id")}
    for entry in entries:
        if titles.get(entry["id"]):
            entry["title"] = titles[entry["id"]]


def search_videos(query: str, n: int = 30) -> list[dict]:
    data = _ytdlp_json(f"ytsearch{n}:{query}", approximate_date=False)
    return [
        {
            "id": e.get("id"),
            "title": e.get("title"),
            "channel": e.get("channel"),
            "channel_id": e.get("channel_id"),
            "duration": e.get("duration"),
            "view_count": e.get("view_count"),
        }
        for e in data.get("entries") or []
        if e
    ]


def collect_all(targets: dict, out_dir: Path, limit: int = 400) -> list[Path]:
    """targets: {group: [channel refs]} -> writes one JSON per channel."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for group, refs in targets.items():
        for ref in refs:
            data = collect_channel(ref, limit=limit)
            data["group"] = group
            name = (data.get("handle") or data.get("channel_id") or ref).lstrip("@")
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
            path = out_dir / f"{group}__{safe}.json"
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
            written.append(path)
    return written
