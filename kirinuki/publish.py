"""Scheduling, YouTube upload and the monetization watch.

Uploads default to a dry run that writes `upload_manifest.json`, and real
uploads default to `private`, so nothing goes public until a human publishes it
in YouTube Studio at the suggested time. Set `youtube.privacy: public` in a
channel's config once you trust its output: videos are then scheduled and go
public by themselves.

One-time manual steps YouTube gives no API for: creating the channel itself and
granting OAuth consent for it (`kirinuki auth <channel>`).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from .config import Channel, Settings, Source
from .db import DB
from .policy import Issue, blocking, check_source

JST = timezone(timedelta(hours=9))
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
# YouTube Data API v3 costs (units). The default project quota is 10,000/day.
COST_UPLOAD = 1600
COST_THUMBNAIL = 50
DAILY_QUOTA = int(os.environ.get("KIRINUKI_YT_DAILY_QUOTA", "10000"))

# YouTube Partner Program thresholds (full ad revenue tier).
YPP_SUBSCRIBERS = 1000
YPP_WATCH_HOURS_12M = 4000
YPP_SHORTS_VIEWS_90D = 10_000_000
NOTICE_AT = 0.7
SHORT_HOURS = [12, 17, 21, 8]


class PublishError(RuntimeError):
    pass


# -- schedule -----------------------------------------------------------------
def next_slots(channel: Channel, taken: list[float], count: int, kind: str,
               now: datetime | None = None) -> list[datetime]:
    """Next free publish times (JST) for this channel.

    Long videos go out at the channel's hour on evenly spread days; shorts fill
    the remaining days at noon so the two never compete on the same day's feed.
    """
    now = (now or datetime.now(JST)).astimezone(JST)
    per_week = (channel.schedule.shorts_per_week if kind == "short"
                else channel.schedule.long_per_week)
    if per_week <= 0 or count <= 0:
        return []
    days = sorted(channel.schedule.publish_days) or list(range(7))
    picks = min(per_week, len(days))
    shift = 1 if kind == "short" and picks < len(days) else 0
    chosen = {days[(i * len(days) // picks + shift) % len(days)] for i in range(picks)}
    if kind == "short":
        hours = SHORT_HOURS[:max(1, -(-per_week // len(days)))]
    else:
        hours = [channel.schedule.publish_hour_jst]
    taken_set = {round(t) for t in taken}
    out: list[datetime] = []
    day = now.replace(minute=0, second=0, microsecond=0)
    for offset in range(0, 370):
        date = day + timedelta(days=offset)
        if date.weekday() not in chosen:
            continue
        for h in hours:
            slot = date.replace(hour=h)
            # Leave YouTube time to process HD before the video goes public.
            if slot < now + timedelta(hours=2) or round(slot.timestamp()) in taken_set:
                continue
            out.append(slot)
            if len(out) == count:
                return out
    return out


def schedule_pending(db: DB, channel: Channel, now: datetime | None = None) -> list[tuple[int, datetime]]:
    """Give every rendered, unscheduled production of a channel a publish time."""
    assigned: list[tuple[int, datetime]] = []
    for kind_group in ("long", "short"):
        prods = [p for p in db.productions(channel.id, status="rendered")
                 if (p["kind"] == "short") == (kind_group == "short") and not p["publish_at"]]
        taken = [p["publish_at"] for p in db.productions(channel.id)
                 if p["publish_at"] and (p["kind"] == "short") == (kind_group == "short")]
        slots = next_slots(channel, taken, len(prods),
                           "short" if kind_group == "short" else "long", now)
        for prod, slot in zip(prods, slots, strict=False):
            db.set_production(prod["id"], publish_at=slot.timestamp())
            assigned.append((prod["id"], slot))
    return assigned


# -- upload -------------------------------------------------------------------
def build_request(channel: Channel, meta: dict, publish_at: float | None) -> dict:
    """`private`/`unlisted` channels upload as such and wait for a human to publish.
    `public` channels upload private with `publishAt`, which is how YouTube
    schedules: the video turns public by itself at that time."""
    status: dict = {
        "privacyStatus": channel.youtube.privacy,
        "selfDeclaredMadeForKids": channel.youtube.made_for_kids,
        "embeddable": True,
    }
    if publish_at and channel.youtube.privacy == "public":
        status["privacyStatus"] = "private"
        status["publishAt"] = datetime.fromtimestamp(publish_at, UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    return {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"][:5000],
            "tags": meta["tags"],
            "categoryId": channel.youtube.category_id,
            "defaultLanguage": "ja",
            "defaultAudioLanguage": "ja",
        },
        "status": status,
    }


def preflight(db: DB, channel: Channel, sources: dict[str, Source], prod: dict,
              project: str = "default", now: datetime | None = None) -> list[Issue]:
    issues: list[Issue] = []
    if prod["status"] not in ("rendered", "uploaded"):
        issues.append(Issue("block", "not_rendered",
                            f"production {prod['id']} is '{prod['status']}', not rendered."))
    if prod["youtube_id"]:
        issues.append(Issue("block", "already_uploaded",
                            f"production {prod['id']} is already on YouTube ({prod['youtube_id']})."))
    for sid in {seg_source(db, s) for s in prod["plan"]["segments"]}:
        issues += check_source(sources[sid], channel, for_upload=True)
    day = (now or datetime.now(JST)).astimezone(UTC).strftime("%Y-%m-%d")
    if db.quota_used(day, project) + COST_UPLOAD + COST_THUMBNAIL > DAILY_QUOTA:
        issues.append(Issue(
            "block", "quota",
            f"YouTube API quota for {day} would be exceeded "
            f"({db.quota_used(day, project)}/{DAILY_QUOTA} used; an upload costs "
            f"{COST_UPLOAD + COST_THUMBNAIL}). Try again after midnight Pacific time, "
            "request a quota increase, or use a separate Google Cloud project per channel.",
        ))
    return issues


def seg_source(db: DB, segment: dict) -> str:
    return db.video(segment["video_id"])["source_id"]


def upload_production(
    db: DB, settings: Settings, channel: Channel, sources: dict[str, Source], pid: int,
    dry_run: bool = True, project: str = "default",
) -> dict:
    prod = db.production(pid)
    if not prod:
        raise PublishError(f"no production {pid}")
    issues = preflight(db, channel, sources, prod, project)
    if blocking(issues):
        raise PublishError("; ".join(map(str, blocking(issues))))
    meta = json.loads(Path(prod["meta_path"]).read_text())
    body = build_request(channel, meta, prod["publish_at"])
    manifest = {
        "production_id": pid, "channel_id": channel.id, "video": prod["video_path"],
        "thumbnail": prod["thumb_path"], "request": body,
        "publish_at_jst": (datetime.fromtimestamp(prod["publish_at"], JST).isoformat()
                           if prod["publish_at"] else None),
        "dry_run": dry_run,
    }
    manifest_path = Path(prod["meta_path"]).with_name("upload_manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    if dry_run:
        return manifest

    from googleapiclient.http import MediaFileUpload

    youtube = _service(settings, channel, "youtube", "v3")
    media = MediaFileUpload(prod["video_path"], chunksize=8 * 1024 * 1024, resumable=True,
                            mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media,
                                      notifySubscribers=True)
    response = None
    while response is None:
        _, response = request.next_chunk(num_retries=5)
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    db.add_quota(day, project, COST_UPLOAD)
    video_id = response["id"]
    db.set_production(pid, status="uploaded", youtube_id=video_id)
    try:
        youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(prod["thumb_path"], mimetype="image/jpeg"),
        ).execute(num_retries=3)
        db.add_quota(day, project, COST_THUMBNAIL)
    except Exception as exc:  # noqa: BLE001 - the video is up; report and carry on
        manifest["thumbnail_error"] = (
            f"{exc} (custom thumbnails need a phone-verified channel)")
    manifest["youtube_id"] = video_id
    manifest["url"] = f"https://www.youtube.com/watch?v={video_id}"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


# -- auth ---------------------------------------------------------------------
def token_path(settings: Settings, channel: Channel) -> Path:
    rel = channel.youtube.token_file or f"secrets/{channel.id}.token.json"
    path = Path(rel)
    return path if path.is_absolute() else settings.root / path


def client_secret_path(settings: Settings) -> Path:
    return Path(os.environ.get("KIRINUKI_YT_CLIENT_SECRET",
                               settings.root / "secrets" / "client_secret.json"))


def authorize(settings: Settings, channel: Channel, port: int = 8765) -> Path:
    """One-time OAuth consent for one channel. Pick that channel on Google's screen."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    secret = client_secret_path(settings)
    if not secret.exists():
        raise PublishError(
            f"OAuth client file not found at {secret}. Create an OAuth client (Desktop app) "
            "in Google Cloud Console with YouTube Data API v3 enabled and save its JSON there.")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(port=port, open_browser=False, prompt="consent")
    path = token_path(settings, channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json())
    path.chmod(0o600)
    return path


def _service(settings: Settings, channel: Channel, name: str, version: str):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    path = token_path(settings, channel)
    if not path.exists():
        raise PublishError(f"{channel.id} is not authorized yet. Run: kirinuki auth {channel.id}")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        path.write_text(creds.to_json())
    return build(name, version, credentials=creds, cache_discovery=False)


# -- monetization watch ---------------------------------------------------------
def monetization_progress(subscribers: int, watch_hours_12m: float | None,
                          shorts_views_90d: int | None) -> dict:
    """How close a channel is to the YouTube Partner Program."""
    subs = min(1.0, subscribers / YPP_SUBSCRIBERS)
    watch = min(1.0, (watch_hours_12m or 0) / YPP_WATCH_HOURS_12M)
    shorts = min(1.0, (shorts_views_90d or 0) / YPP_SHORTS_VIEWS_90D)
    progress = min(subs, max(watch, shorts))
    return {
        "subscribers": subscribers,
        "watch_hours_12m": watch_hours_12m,
        "shorts_views_90d": shorts_views_90d,
        "progress": round(progress, 3),
        "eligible": progress >= 1.0,
    }


def monetization_report(channel: Channel, sources: dict[str, Source], stats: dict) -> dict:
    """Adds what the operator must do about each source before monetizing."""
    report = monetization_progress(stats.get("subscribers", 0), stats.get("watch_hours_12m"),
                                   stats.get("shorts_views_90d"))
    report["channel_id"] = channel.id
    report["monetized"] = channel.youtube.monetized
    actions = []
    if report["progress"] >= NOTICE_AT and not channel.youtube.monetized:
        for sid in channel.source_ids:
            p = sources[sid].permission
            if p.allow_monetized_upload:
                continue
            step = p.on_monetization or "収益化の前に権利者へ連絡し、条件を確認する"
            if p.contact:
                step += f"（連絡先: {p.contact}）"
            if p.revenue_share_to_source:
                step += f" 目安: 収益の{round(p.revenue_share_to_source * 100)}%を{sources[sid].name}側へ"
            actions.append(step)
    report["actions"] = actions
    return report


def fetch_stats(settings: Settings, channel: Channel) -> dict:
    """Subscribers from the Data API, watch time from the Analytics API."""
    youtube = _service(settings, channel, "youtube", "v3")
    item = youtube.channels().list(part="statistics", mine=True).execute()["items"][0]
    stats = {"subscribers": int(item["statistics"].get("subscriberCount", 0)),
             "views": int(item["statistics"].get("viewCount", 0)),
             "videos": int(item["statistics"].get("videoCount", 0))}
    try:
        analytics = _service(settings, channel, "youtubeAnalytics", "v2")
        today = datetime.now(JST).date()

        def total(days: int, metric: str, filters: str | None = None) -> float:
            rows = analytics.reports().query(
                ids="channel==MINE", startDate=str(today - timedelta(days=days)),
                endDate=str(today), metrics=metric, filters=filters,
            ).execute().get("rows") or [[0]]
            return float(rows[0][0])

        stats["watch_hours_12m"] = round(total(365, "estimatedMinutesWatched") / 60, 1)
        stats["shorts_views_90d"] = int(total(90, "views", "creatorContentType==shorts"))
    except Exception as exc:  # noqa: BLE001 - analytics is optional
        stats["analytics_error"] = str(exc)
    return stats
