"""Command line entry point: `kirinuki --help`."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import typer
import yaml
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import factory as channel_factory
from . import fonts, ingest, publish
from .config import Settings, load_sources, save_channel
from .pipeline import Factory
from .policy import blocking, check_source
from .render import RenderError

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Research-driven factory for YouTube clip channels.")
research_app = typer.Typer(no_args_is_help=True, help="Survey clip channels and extract what works.")
channels_app = typer.Typer(no_args_is_help=True, help="Propose and list our channels.")
app.add_typer(research_app, name="research")
app.add_typer(channels_app, name="channels")
console = Console()


def _factory() -> Factory:
    return Factory(Settings.load())


def _channel(f: Factory, channel_id: str):
    if channel_id not in f.channels:
        known = ", ".join(f.channels) or "none yet — run `kirinuki channels propose`"
        console.print(f"[red]Unknown channel '{channel_id}'.[/red] Known: {known}")
        raise typer.Exit(2)
    return f.channels[channel_id]


def _essence_cast_lift(settings: Settings) -> dict[str, dict]:
    path = settings.root / "research" / "essence.json"
    if not path.exists():
        return {}
    cast = json.loads(path.read_text()).get("focus", {}).get("cast", {})
    return {name: stat for name, stat in cast.items() if stat.get("n", 0) >= 5}


# -- research -----------------------------------------------------------------
@research_app.command("collect")
def research_collect(limit: int = typer.Option(400, help="Videos per channel tab.")) -> None:
    """Download public listings for every channel in research/targets.yaml."""
    from .research.collect import collect_all

    settings = Settings.load()
    targets = yaml.safe_load((settings.root / "research" / "targets.yaml").read_text())
    for path in collect_all(targets, settings.root / "research" / "data", limit=limit):
        console.print(f"wrote {path}")


@research_app.command("analyze")
def research_analyze(
    focus_group: str = typer.Option("raiju_clips"),
    source: str = typer.Option("raiju", help="Source whose cast names are measured."),
    fresh: bool = typer.Option(False, help="Measure video age from today (after `research collect`)."),
) -> None:
    """Compute lift by length, format, title feature and cast → research/essence.json."""
    from .research.analyze import analyze

    settings = Settings.load()
    src = load_sources(settings).get(source)
    names: list[str] = []
    for member in src.cast if src else []:
        names += [member.name, *[a for a in member.aliases if len(a) >= 3]]
    out = settings.root / "research" / "essence.json"
    # Re-running on the same survey data keeps its date, so the figures stay comparable.
    previous = json.loads(out.read_text()).get("generated_at") if out.exists() and not fresh else None
    essence = analyze(settings.root / "research" / "data", focus_group=focus_group, cast=names,
                      now=previous, topics=src.core_topics if src else [])
    out.write_text(json.dumps(essence, ensure_ascii=False, indent=1))
    table = Table("length", "n", "median lift", "hit rate", "flop rate", title=focus_group)
    for bucket, stat in essence["focus"]["duration"].items():
        table.add_row(bucket, str(stat["n"]), str(stat["median_lift"]),
                      f"{stat['hit_rate']:.0%}", f"{stat['flop_rate']:.0%}")
    console.print(table)
    console.print(f"wrote {out}")


@research_app.command("watch")
def research_watch(
    channel: str = typer.Argument(..., help="Handle or URL, e.g. @raiju_sokanzu."),
    source: str = typer.Option("raiju", help="Source whose cast and topics classify titles."),
    limit: int = typer.Option(60, help="Newest videos to read."),
) -> None:
    """Re-read one clip channel and show what is gaining views since the last look."""
    from .research.watch import watch

    settings = Settings.load()
    src = load_sources(settings).get(source)
    cast = [n for m in (src.cast if src else []) for n in (m.name, *m.aliases) if len(n) >= 2]
    ref = "@" + channel.rstrip("/").split("@")[-1].split("/")[0] if "@" in channel else channel
    research = settings.root / "research"
    report = watch(ref, research / "watch", research / "data", cast,
                   src.core_topics if src else [], limit=limit)

    since = report["days_since_previous"]
    title = f"{report['channel']} — 直近14日 {report['uploads_last_14_days']} 本"
    if since is not None:
        title += f"、前回から {since} 日"
    table = Table("日数", "分", "再生", "増加/日", "タイトル", title=title)
    for r in report["rows"][:15]:
        gain = "新着" if r["new"] else f"+{r['gain_per_day']:,}" if r["gain_per_day"] is not None else "-"
        table.add_row(str(r["age_days"]), str(r["minutes"]), f"{r['views']:,}", gain, r["title"][:44])
    console.print(table)
    pat = report["patterns"]
    for heading, key in (("タイトルの型", "by_title"), ("書き出し", "by_opening"), ("長さ", "by_length")):
        t = Table(heading, "本数", "再生中央値", "チャンネル中央値比",
                  title=f"{heading}（公開3日以上の {pat['n']} 本、中央値 {pat['median_views']:,}）")
        for row in pat[key]:
            t.add_row(row["label"], str(row["n"]), f"{row['median_views']:,}", f"{row['lift']}x")
        console.print(t)
    console.print(f"wrote {report['path']}")


# -- setup --------------------------------------------------------------------
@app.command("fonts")
def fonts_cmd() -> None:
    """Download every telop/thumbnail font (SIL OFL) into assets/fonts."""
    for path in fonts.ensure_all(Settings.load().fonts_dir):
        console.print(f"ok {path.name}")


@app.command("sources")
def sources_cmd() -> None:
    """Show each source's permission status and what it blocks."""
    f = _factory()
    table = Table("source", "status", "verified", "on monetization", "evidence")
    for source in f.sources.values():
        p = source.permission
        table.add_row(source.name, p.status, p.verified_on or "-",
                      (p.on_monetization or "-")[:40], str(len(p.evidence)))
    console.print(table)


@channels_app.command("propose")
def channels_propose(
    source: str = typer.Option(..., help="Source id from configs/sources.yaml."),
    n: int = typer.Option(6, help="How many channels to propose."),
    write: bool = typer.Option(False, help="Save them to configs/channels/."),
) -> None:
    """Generate differentiated channel concepts for one source."""
    f = _factory()
    src = f.sources[source]
    proposals = channel_factory.propose_channels(
        src, n, _essence_cast_lift(f.settings), existing=f.channels)
    for channel in proposals:
        console.rule(f"{channel.id}  {channel.name}")
        console.print(channel.concept)
        console.print(f"formats={channel.formats} font={channel.style.font} "
                      f"thumb={channel.style.thumb_layout} "
                      f"publish={channel.schedule.publish_hour_jst}:00 JST")
        for theme in channel.themes:
            console.print(f"  - {theme.title_core}")
        if write:
            console.print(f"saved {save_channel(f.settings, channel)}")
            for i, step in enumerate(channel_factory.setup_checklist(channel, src), 1):
                console.print(f"  {i}. {step}")
    if not write:
        console.print("\nRe-run with --write to save these to configs/channels/.")


@channels_app.command("list")
def channels_list() -> None:
    f = _factory()
    table = Table("id", "name", "sources", "formats", "planned", "rendered", "uploaded")
    for channel in f.channels.values():
        counts = {s: len(f.db.productions(channel.id, status=s))
                  for s in ("planned", "rendered", "uploaded")}
        table.add_row(channel.id, channel.name, ",".join(channel.source_ids),
                      ",".join(channel.formats), *(str(counts[s]) for s in counts))
    console.print(table)


# -- archive ------------------------------------------------------------------
@app.command("sync")
def sync(
    source: str,
    fetch: int = typer.Option(3, help="New videos to download and index."),
    only: list[str] = typer.Option(
        None, help="Video id to download instead of the newest (repeatable). Nothing is "
                   "discovered; the id must already be in the listing."),
) -> None:
    """Discover a source's uploads, then download, transcribe and index the newest."""
    f = _factory()
    report = f.sync_source(source, fetch_limit=fetch, only=only or None)
    console.print(f"discovered {len(report.discovered)}, indexed {len(report.indexed)}")
    for error in report.errors:
        console.print(f"[red]{escape(error)}[/red]")


@app.command("import-local")
def import_local(
    source: str, media: Path,
    video_id: str = typer.Option(None, "--id"),
    title: str = typer.Option(None),
    transcript: Path = typer.Option(None, help="json3, vtt or [{start,end,text}] JSON."),
) -> None:
    """Register a local video file as source material and index it."""
    f = _factory()
    vid = ingest.import_local(f.db, f.settings, f.sources[source], media, video_id=video_id,
                              title=title, transcript=transcript)
    f.process_video(vid)
    console.print(f"{vid}: {len(f.db.moments(video_ids=[vid]))} moments")


@app.command("moments")
def moments_cmd(video_id: str = typer.Argument(None), top: int = 20) -> None:
    """List detected moments, best first."""
    f = _factory()
    items = f.db.moments(video_ids=[video_id]) if video_id else f.db.moments()
    table = Table("id", "video", "start", "sec", "score", "tags", "quote")
    for m in sorted(items, key=lambda m: -m.score)[:top]:
        table.add_row(str(m.id), m.video_id, publish_ts(m.start), f"{m.duration:.0f}",
                      f"{m.score:.2f}", ",".join(m.tags[:5]), m.quote or "")
    console.print(table)


def publish_ts(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


# -- production ---------------------------------------------------------------
@app.command("plan")
def plan(channel_id: str, long: int = 1, shorts: int = 0) -> None:
    """Plan productions for a channel (stored as editable JSON in the database)."""
    f = _factory()
    _channel(f, channel_id)
    try:
        pids = f.plan(channel_id, n_long=long, n_shorts=shorts)
    except PermissionError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    for pid in pids:
        prod = f.db.production(pid)
        console.print(f"#{pid} {prod['kind']} {prod['title']} "
                      f"(~{prod['plan']['expected_seconds']}s, {len(prod['plan']['segments'])} segments)")
    if not pids:
        console.print("Nothing to plan: not enough unused moments. Run `kirinuki sync` first.")


@app.command("render")
def render(pid: int) -> None:
    """Render one planned production."""
    f = _factory()
    try:
        meta = f.render(pid)
    except RenderError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    _print_meta(meta)


@app.command("explain")
def explain_cmd(
    pid: int,
    media: Path = typer.Option(None, help="Image or clip to show full-frame (made elsewhere)."),
    segment: int = typer.Option(1, help="Which segment of the plan (1 = first)."),
    at: float = typer.Option(None, help="Seconds into that segment where it starts."),
    seconds: float = typer.Option(6.0, help="How long it stays up."),
    caption: str = typer.Option("", help="Caption over the image."),
    remove: int = typer.Option(None, help="Remove explainer number N from the list."),
) -> None:
    """Show the explainer graphics planned for a production; add your own image
    or clip, or remove one. Render again afterwards."""
    from .explain import problems

    f = _factory()
    prod = f.db.production(pid)
    if not prod:
        console.print(f"[red]No production #{pid}.[/red]")
        raise typer.Exit(1)
    plan = prod["plan"]
    rows = [(si, seg, ex) for si, seg in enumerate(plan["segments"])
            for ex in seg.get("explainers") or []]
    if remove is not None:
        if not 1 <= remove <= len(rows):
            console.print(f"[red]No explainer {remove}; there are {len(rows)}.[/red]")
            raise typer.Exit(1)
        _, seg, ex = rows[remove - 1]
        seg["explainers"].remove(ex)
    if media is not None:
        if plan["kind"] == "short" or at is None or not 1 <= segment <= len(plan["segments"]):
            console.print("[red]Give --at (seconds into the segment) and a valid --segment; "
                          "shorts have no explainers.[/red]")
            raise typer.Exit(1)
        seg = plan["segments"][segment - 1]
        spec = {"kind": "media", "path": str(media), "t": round(seg["start"] + at, 2),
                "seconds": seconds, "caption": caption, "by": "hand"}
        wrong = problems(spec) + ([] if media.exists() or (f.settings.root / media).exists()
                                  else [f"{media} does not exist"])
        if wrong:
            console.print(f"[red]{escape('; '.join(wrong))}[/red]")
            raise typer.Exit(1)
        seg["explainers"] = sorted([*(seg.get("explainers") or []), spec], key=lambda e: e["t"])
    if remove is not None or media is not None:
        f.db.set_production(pid, plan=plan, status="planned")
        rows = [(si, seg, ex) for si, seg in enumerate(plan["segments"])
                for ex in seg.get("explainers") or []]
    table = Table("#", "場面", "開始", "秒", "種類", "内容", title=f"#{pid} の解説カット")
    for n, (si, seg, ex) in enumerate(rows, 1):
        detail = {
            "score": lambda e: f"{e.get('label', '')} {e['value']} / {e['max']}点",
            "deviation": lambda e: f"偏差値 {e['value']}",
            "rank": lambda e: f"{e.get('label', '')} {e['of']}人中{e['rank']}位",
            "term": lambda e: f"{e['term']}: {e['text']}",
            "compare": lambda e: f"{e.get('title', '')}（{len(e['items'])}項目）",
            "timeline": lambda e: f"{e.get('title', '')}（{len(e['steps'])}段）",
            "media": lambda e: f"{e['path']} {e.get('caption', '')}",
        }[ex["kind"]](ex)
        table.add_row(str(n), str(si + 1), f"{ex['t'] - seg['start']:.1f}", f"{ex['seconds']:.1f}",
                      ex["kind"], detail.strip()[:60])
    console.print(table)
    if not rows:
        console.print("解説カットはありません。")


def _print_meta(meta: dict) -> None:
    console.print(f"[bold]{meta['title']}[/bold]  {meta['duration']:.0f}s")
    console.print(f"  video     {meta['video']}")
    console.print(f"  thumbnail {meta['thumbnail']}")
    if meta.get("explainers"):
        console.print(f"  explainers {len(meta['explainers'])} "
                      f"({', '.join(e['kind'] for e in meta['explainers'])})")
    for issue in meta["issues"]:
        console.print(f"  [yellow]{escape(issue)}[/yellow]")


@app.command("run")
def run(channel_id: str, long: int = 1, shorts: int = 1,
        no_sync: bool = typer.Option(False, help="Skip discovering/downloading new videos."),
        fetch: int = 3) -> None:
    """Sync → plan → render for one channel. Safe to call from cron."""
    f = _factory()
    _channel(f, channel_id)
    _report(f, channel_id, f.run(channel_id, n_long=long, n_shorts=shorts, sync=not no_sync,
                                 fetch_limit=fetch))


@app.command("run-all")
def run_all(long: int = 1, shorts: int = 1, fetch: int = 3) -> None:
    """Run every configured channel. Sources are synced once, not once per channel."""
    f = _factory()
    for source_id in {sid for c in f.channels.values() for sid in c.source_ids}:
        f.sync_source(source_id, fetch_limit=fetch)
    for channel_id in f.channels:
        _report(f, channel_id, f.run(channel_id, n_long=long, n_shorts=shorts, sync=False))


def _report(f: Factory, channel_id: str, report) -> None:
    console.rule(channel_id)
    console.print(f"indexed {len(report.indexed)} videos, planned {len(report.planned)}, "
                  f"rendered {len(report.rendered)}")
    for pid in report.rendered:
        prod = f.db.production(pid)
        console.print(f"  #{pid} {prod['title']} → {prod['video_path']}")
    for error in report.errors:
        console.print(f"  [red]{escape(error)}[/red]")


# -- publishing ---------------------------------------------------------------
@app.command("auth")
def auth(channel_id: str) -> None:
    """One-time OAuth consent for a channel (choose that channel on Google's screen)."""
    f = _factory()
    try:
        path = publish.authorize(f.settings, _channel(f, channel_id))
    except publish.PublishError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"saved {path}")


@app.command("upload")
def upload(channel_id: str,
           execute: bool = typer.Option(False, help="Really upload. Default is a dry run.")) -> None:
    """Schedule and upload a channel's rendered productions."""
    f = _factory()
    channel = _channel(f, channel_id)
    for pid, slot in publish.schedule_pending(f.db, channel):
        console.print(f"#{pid} scheduled for {slot:%Y-%m-%d %H:%M} JST")
    for prod in f.db.productions(channel_id, status="rendered"):
        try:
            manifest = publish.upload_production(f.db, f.settings, channel, f.sources,
                                                 prod["id"], dry_run=not execute)
        except publish.PublishError as exc:
            console.print(f"[red]#{prod['id']}: {exc}[/red]")
            continue
        where = manifest.get("url") or "dry run (upload_manifest.json written)"
        console.print(f"#{prod['id']} {manifest['request']['snippet']['title']} → {where}")


@app.command("monetization")
def monetization(
    channel_id: str,
    subscribers: int = typer.Option(None, help="Enter by hand instead of calling the API."),
    watch_hours: float = typer.Option(None),
    shorts_views: int = typer.Option(None),
) -> None:
    """How close a channel is to monetization, and what each source requires first."""
    f = _factory()
    channel = _channel(f, channel_id)
    if subscribers is None:
        try:
            stats = publish.fetch_stats(f.settings, channel)
        except publish.PublishError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")
            raise typer.Exit(1) from exc
    else:
        stats = {"subscribers": subscribers, "watch_hours_12m": watch_hours,
                 "shorts_views_90d": shorts_views}
    report = publish.monetization_report(channel, f.sources, stats)
    console.print(f"{channel.name}: {report['progress']:.0%} of the way to the Partner Program "
                  f"(subscribers {report['subscribers']}, watch hours {report['watch_hours_12m']}, "
                  f"shorts views {report['shorts_views_90d']})")
    for action in report["actions"]:
        console.print(f"[bold yellow]要対応:[/bold yellow] {action}")
    for sid in channel.source_ids:
        for issue in blocking(check_source(f.sources[sid], channel, for_upload=True)):
            console.print(f"[red]{escape(str(issue))}[/red]")


@app.command("status")
def status() -> None:
    """Archive and production counts."""
    f = _factory()
    table = Table("source", "videos", "indexed", "moments", "unused moments")
    used = f.db.moment_use_counts()
    for source in f.sources.values():
        videos = f.db.videos(source.id)
        moments = f.db.moments(source_ids=[source.id])
        table.add_row(source.name, str(len(videos)),
                      str(sum(v["status"] == "indexed" for v in videos)), str(len(moments)),
                      str(sum(1 for m in moments if not used.get(m.id))))
    console.print(table)
    channels_list()


@app.command("demo")
def demo_cmd() -> None:
    """Build synthetic talk episodes and run the whole factory on them, offline."""
    from . import demo

    if not demo.available():
        console.print("The demo needs Open JTalk:\n  sudo apt-get install -y open-jtalk "
                      "open-jtalk-mecab-naist-jdic hts-voice-nitech-jp-atr503-m001")
        raise typer.Exit(1)
    started = datetime.now()
    base = Settings.load()
    # Its own work folder and database, so demo footage never mixes with real sources.
    work = base.work_dir / "demo"
    result = demo.run_demo(base.model_copy(update={"work_dir": work,
                                                   "db_path": work / "state.sqlite3"}))
    for meta in result["metas"]:
        _print_meta(meta)
    console.print(f"done in {(datetime.now() - started).seconds}s")


if __name__ == "__main__":
    app()
