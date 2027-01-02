"""End-to-end orchestration. Every step is idempotent and resumable: state lives
in SQLite, so a cron job can simply call `run` for each channel."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import explain, ingest, planner
from .config import (
    Channel,
    Playbook,
    Settings,
    Source,
    load_channels,
    load_playbook,
    load_sources,
)
from .db import DB
from .llm import LLM, effective_score, enrich_moments
from .moments import index_video
from .policy import blocking, check_source, check_video
from .render import RenderError, render_production
from .research.analyze import duration_bucket

MAX_SKIPPED_DOWNLOADS = 3
"""Private or removed videos to step over in one sync before giving up."""


@dataclass
class RunReport:
    discovered: list[str] = field(default_factory=list)
    indexed: list[str] = field(default_factory=list)
    planned: list[int] = field(default_factory=list)
    rendered: list[int] = field(default_factory=list)
    uploaded: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Factory:
    def __init__(self, settings: Settings | None = None, db: DB | None = None,
                 sources: dict[str, Source] | None = None,
                 channels: dict[str, Channel] | None = None,
                 playbook: Playbook | None = None, llm: LLM | None = None):
        self.settings = settings or Settings.load()
        self.db = db or DB(self.settings.db_path)
        self.sources = sources if sources is not None else load_sources(self.settings)
        self.channels = channels if channels is not None else load_channels(self.settings)
        self.playbook = playbook or load_playbook(self.settings)
        self.llm = llm or LLM.from_settings(self.settings)

    # -- archive -----------------------------------------------------------
    def sync_source(self, source_id: str, discover_limit: int = 30, fetch_limit: int = 3,
                    report: RunReport | None = None,
                    only: list[str] | None = None) -> RunReport:
        """Discover new uploads, then fetch → transcribe → index the newest few.

        With `only`, nothing is discovered and exactly those already-listed videos
        are processed, in that order: the operator chooses what to download."""
        report = report or RunReport()
        source = self.sources[source_id]
        if only:
            known = {v["id"]: v for v in self.db.videos(source_id)}
            report.errors += [f"{vid}: not in the archive listing; run `kirinuki sync` first"
                              for vid in only if vid not in known]
            todo = [known[vid] for vid in dict.fromkeys(only) if vid in known]
            fetch_limit = len(todo)
        else:
            if source.channels:
                report.discovered += ingest.discover(self.db, source, limit=discover_limit)
            todo = self.db.videos(source_id)
        todo = [v for v in todo if v["status"] in ("discovered", "fetched", "transcribed")]
        done = downloads = skipped = 0
        for video in todo:
            if done >= fetch_limit or skipped >= MAX_SKIPPED_DOWNLOADS:
                break
            held = blocking(check_video(source, video))
            if held:
                if only:
                    report.errors.append(f"{video['id']}: {held[0]}")
                continue
            if video["status"] == "discovered":
                # Also bounds a run in which every download works but nothing
                # can be indexed: it must not walk through the whole archive.
                if downloads >= fetch_limit + MAX_SKIPPED_DOWNLOADS:
                    break
                if downloads:
                    time.sleep(self.settings.fetch_pause)
                downloads += 1
            try:
                self.process_video(video["id"])
                report.indexed.append(video["id"])
                done += 1
            except ingest.FetchError as exc:
                report.errors.append(f"{video['id']}: {exc}")
                if not exc.video_specific:
                    # Refused access is not about this video. Going down the list
                    # would put one failed request after another on the account.
                    report.errors.append(
                        "Stopped downloading: YouTube refused access. Nothing else was tried.")
                    break
                skipped += 1
            except Exception as exc:  # noqa: BLE001 - one bad video must not stop the run
                report.errors.append(f"{video['id']}: {exc}")
        return report

    def process_video(self, video_id: str) -> None:
        video = self.db.video(video_id)
        source = self.sources[video["source_id"]]
        if video["status"] == "discovered":
            ingest.fetch(self.db, self.settings, video_id)
            video = self.db.video(video_id)
        if video["status"] == "fetched":
            ingest.transcribe(self.db, self.settings, source, video_id)
        users = [c for c in self.channels.values() if source.id in c.source_ids]
        index_video(self.db, self.settings, source, self.playbook, video_id, users)
        if self.llm:
            moments = self.db.moments(video_ids=[video_id])
            enrich_moments(self.llm, source, moments)
            for m in moments:
                self.db.update_moment(m)

    # -- planning ----------------------------------------------------------
    def plan(self, channel_id: str, n_long: int = 1, n_shorts: int = 0) -> list[int]:
        channel = self.channels[channel_id]
        for sid in channel.source_ids:
            problems = blocking(check_source(self.sources[sid], channel))
            if problems:
                raise PermissionError("; ".join(map(str, problems)))
        created: list[int] = []
        for _ in range(n_long):
            best = self._best_long_plan(channel)
            if not best:
                break
            created.append(self.store(channel, best))
        if "short" in channel.formats and n_shorts:
            for plan in planner.plan_shorts(self.db, channel, self.playbook, n_shorts):
                created.append(self.store(channel, plan))
        return created

    def store(self, channel: Channel, plan: dict) -> int:
        explain.attach(self.db, plan, channel, self.sources, self.playbook, self.llm)
        return self.db.add_production(
            channel.id, plan["kind"], plan, title=plan.get("theme_title") or "",
            theme_id=plan.get("theme_id"), part=plan.get("part"),
        )

    def _best_long_plan(self, channel: Channel) -> dict | None:
        candidates: list[dict] = []
        pool = self.db.moments(source_ids=channel.source_ids)
        if "themed_compilation" in channel.formats:
            for theme in planner.resolve_themes(channel, self.sources, pool):
                plan = planner.plan_compilation(self.db, channel, theme, self.sources,
                                                self.playbook)
                if plan:
                    candidates.append(plan)
        if "single_story" in channel.formats:
            storied = {p["plan"]["segments"][0]["video_id"]
                       for p in self.db.productions(channel.id, kind="single_story")}
            for sid in channel.source_ids:
                for video in self.db.videos(sid, status="indexed")[:20]:
                    if video["id"] in storied:
                        continue
                    plan = planner.plan_story(self.db, channel, video["id"], self.sources,
                                              self.playbook)
                    if plan:
                        candidates.append(plan)
        if not candidates:
            return None
        moments = {m.id: m for m in pool}
        recent = [p["kind"] for p in self.db.productions(channel.id) if p["kind"] != "short"][-4:]

        def value(plan: dict) -> float:
            scores = sorted((effective_score(moments[i]) for i in plan["moment_ids"]
                             if i in moments), reverse=True)
            if not scores:
                return 0.0
            # Peaks sell a video; the average keeps people watching.
            quality = 0.7 * sum(scores[:3]) / len(scores[:3]) + 0.3 * sum(scores) / len(scores)
            lift = self.playbook.duration_lift.get(duration_bucket(plan["expected_seconds"]), 1)
            lift *= self.playbook.format_lift.get(plan["kind"], 1)
            # Rotate formats so a channel does not become one long run of the same thing.
            return quality * lift / (1 + 0.3 * recent.count(plan["kind"]))

        return max(candidates, key=value)

    # -- rendering ---------------------------------------------------------
    def render(self, pid: int) -> dict:
        prod = self.db.production(pid)
        channel = self.channels[prod["channel_id"]]
        return render_production(self.db, self.settings, channel, self.sources,
                                 self.playbook, pid, llm=self.llm)

    def run(self, channel_id: str, n_long: int = 1, n_shorts: int = 1,
            sync: bool = True, fetch_limit: int = 3) -> RunReport:
        report = RunReport()
        channel = self.channels[channel_id]
        if sync:
            for sid in channel.source_ids:
                self.sync_source(sid, fetch_limit=fetch_limit, report=report)
        try:
            report.planned = self.plan(channel_id, n_long=n_long, n_shorts=n_shorts)
        except PermissionError as exc:
            report.errors.append(str(exc))
            return report
        pending = [p["id"] for p in self.db.productions(channel_id, status="planned")]
        for pid in pending:
            try:
                self.render(pid)
                report.rendered.append(pid)
            except RenderError as exc:
                report.errors.append(f"production {pid}: {exc}")
        return report
