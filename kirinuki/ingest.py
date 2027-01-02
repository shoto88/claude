"""Source archive ingestion: discover uploads, fetch media + captions + metadata."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .config import Settings, Source
from .db import DB
from .research.collect import _ytdlp_json, channel_url
from .transcript import find_caption_file, load_transcript, transcribe_whisper


def discover(db: DB, source: Source, limit: int = 50) -> list[str]:
    """List recent uploads of every channel of the source. Returns new video ids."""
    new: list[str] = []
    for ref in source.channels:
        for tab in ("videos", "streams"):
            try:
                data = _ytdlp_json(f"{channel_url(ref)}/{tab}", limit=limit)
            except (RuntimeError, subprocess.TimeoutExpired):
                continue
            titles = {}
            try:
                ja = _ytdlp_json(f"{channel_url(ref)}/{tab}", limit=limit,
                                 approximate_date=False, lang="ja")
                titles = {e["id"]: e.get("title") for e in ja.get("entries") or [] if e}
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
            for entry in data.get("entries") or []:
                if not entry or not entry.get("id"):
                    continue
                is_new = db.upsert_video({
                    "id": entry["id"],
                    "source_id": source.id,
                    "channel_ref": ref,
                    "title": titles.get(entry["id"]) or entry.get("title"),
                    "duration": entry.get("duration"),
                    "published_ts": entry.get("timestamp"),
                    "view_count": entry.get("view_count"),
                })
                if is_new:
                    new.append(entry["id"])
    return new


# Reasons a download fails that are about that one video. Anything else (a bot
# check, refused cookies, a 403, a rate limit) is about our access, and the next
# video would be refused the same way.
VIDEO_SPECIFIC = re.compile(
    r"Private video|Video unavailable|has been removed|members-only|members only|"
    r"Join this channel|Premieres? in|live event will begin|not available in your country|"
    r"confirm your age|age-restricted",
    re.I,
)
ACCESS_HINTS = (
    (re.compile(r"not a bot", re.I),
     "YouTube blocks anonymous downloads from datacenter IPs. Run on a residential "
     "connection, or set KIRINUKI_COOKIES to a cookies.txt path or KIRINUKI_COOKIES_TXT "
     "to its contents."),
    (re.compile(r"cookies are no longer valid", re.I),
     "The cookies were rotated or have expired. Export them again from a private "
     "window that you close right after, and update the secret."),
)


class FetchError(RuntimeError):
    """A download that did not happen. `video_specific` says whether the reason is
    that one video (private, removed, members only) or our access to YouTube."""

    def __init__(self, message: str, video_specific: bool = False):
        super().__init__(message)
        self.video_specific = video_specific


def explain_failure(output: str) -> tuple[str, bool]:
    """yt-dlp's stderr → (one line worth keeping, whether it is about this video).
    The ERROR line alone often says only that nothing worked ("Failed to extract
    any player response"); the warnings before it say why, so they are kept."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith("ERROR")]
    message = (errors or lines or ["download failed"])[-1][:400]
    warnings = list(dict.fromkeys(
        ln.removeprefix("WARNING:").strip()[:200] for ln in lines if ln.startswith("WARNING")))
    hints = [hint for pattern, hint in ACCESS_HINTS if pattern.search(output)]
    video_specific = bool(VIDEO_SPECIFIC.search(message)) and not hints
    if warnings:
        message += " (warnings: " + " | ".join(warnings[:3]) + ")"
    if hints:
        message += " — " + " ".join(hints)
    return message, video_specific


def media_dir(settings: Settings, video_id: str) -> Path:
    return settings.work_dir / "media" / video_id


def fetch(db: DB, settings: Settings, video_id: str, with_comments: bool = True) -> Path:
    """Download one source video with captions, info json (heatmap) and comments.

    Raises FetchError. A video-specific failure marks the video `fetch_failed` so
    it is not tried again; an access failure leaves it `discovered`, to be
    fetched once access works."""
    folder = media_dir(settings, video_id)
    folder.mkdir(parents=True, exist_ok=True)
    h = settings.max_height
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/b[height<={h}]/b",
        "--merge-output-format", "mp4",
        "--write-info-json", "--write-subs", "--write-auto-subs",
        "--sub-langs", "ja.*,ja", "--sub-format", "json3/vtt",
        "--no-playlist",
        # yt-dlp's own pauses between requests and before each download, and few
        # retries: a refused request is reported, not repeated ten times.
        "-t", "sleep",
        "--retries", "3", "--fragment-retries", "3", "--extractor-retries", "1",
        "--retry-sleep", "10",
        "-o", str(folder / "%(id)s.%(ext)s"),
    ]
    if with_comments:
        cmd += ["--write-comments", "--extractor-args",
                "youtube:max_comments=200,all,0,0;comment_sort=top"]
    if settings.cookies_file:
        cmd += ["--cookies", str(settings.cookies_file)]
    cmd.append(f"https://www.youtube.com/watch?v={video_id}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=settings.fetch_timeout)
    except subprocess.TimeoutExpired as exc:
        message = f"download did not finish within {settings.fetch_timeout:.0f} s"
        db.set_video(video_id, error=message)
        raise FetchError(message) from exc
    media = folder / f"{video_id}.mp4"
    if proc.returncode != 0 or not media.exists():
        message, video_specific = explain_failure(proc.stderr or proc.stdout)
        db.set_video(video_id, status="fetch_failed" if video_specific else "discovered",
                     error=message)
        raise FetchError(message, video_specific)
    info_path = folder / f"{video_id}.info.json"
    info = _slim_info(json.loads(info_path.read_text())) if info_path.exists() else {}
    db.set_video(
        video_id, status="fetched", media_path=str(media), info=info,
        title=info.get("title") or db.video(video_id)["title"],
        duration=info.get("duration") or db.video(video_id)["duration"],
        published_ts=info.get("timestamp") or db.video(video_id)["published_ts"],
        error=None,
    )
    return media


def _slim_info(info: dict) -> dict:
    keep = ("title", "duration", "timestamp", "upload_date", "view_count", "like_count",
            "chapters", "heatmap", "availability", "channel", "channel_id", "description")
    slim = {k: info.get(k) for k in keep if info.get(k) is not None}
    slim["comments"] = [
        {"text": c.get("text", ""), "likes": c.get("like_count") or 0}
        for c in (info.get("comments") or [])[:300]
    ]
    return slim


def import_local(
    db: DB, settings: Settings, source: Source, media: Path, video_id: str | None = None,
    title: str | None = None, transcript: Path | None = None, info: dict | None = None,
    published_ts: float | None = None,
) -> str:
    """Register a local file as a source video (raw footage from the creator, tests)."""
    video_id = video_id or media.stem
    folder = media_dir(settings, video_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{video_id}{media.suffix}"
    if media.resolve() != target.resolve():
        shutil.copy2(media, target)
    if transcript:
        shutil.copy2(transcript, folder / f"{video_id}.transcript.json")
    db.upsert_video({
        "id": video_id, "source_id": source.id, "channel_ref": "local",
        "title": title or video_id, "duration": probe_duration(target),
        "published_ts": published_ts,
    })
    db.set_video(video_id, status="fetched", media_path=str(target), info=info or {},
                 title=title or video_id)
    return video_id


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def transcribe(db: DB, settings: Settings, source: Source, video_id: str,
               whisper_model: str = "small") -> int:
    """Load captions for a fetched video into the utterance index."""
    video = db.video(video_id)
    if not video or not video.get("media_path"):
        raise RuntimeError(f"{video_id} is not fetched")
    folder = Path(video["media_path"]).parent
    caption = find_caption_file(folder, video_id)
    if caption:
        utterances = load_transcript(caption)
    else:
        utterances = transcribe_whisper(
            Path(video["media_path"]), model_size=whisper_model,
            initial_prompt="、".join(source.glossary())[:200] or None,
        )
    if not utterances:
        db.set_video(video_id, status="no_transcript", error="no captions and no speech found")
        raise RuntimeError(f"{video_id}: empty transcript")
    db.replace_utterances(video_id, utterances)
    db.set_video(video_id, status="transcribed")
    return len(utterances)
