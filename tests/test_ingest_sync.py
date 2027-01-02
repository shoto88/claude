"""Downloading is the one step that touches someone's YouTube account, so a
refused download must end the sync instead of being repeated down the list."""

from __future__ import annotations

import subprocess

from kirinuki import ingest
from kirinuki.pipeline import MAX_SKIPPED_DOWNLOADS, Factory

REFUSED = (
    "WARNING: [youtube] vid0: Unable to download API page: HTTP Error 403: Forbidden\n"
    "ERROR: [youtube] vid0: Failed to extract any player response; please report this issue\n"
)
PRIVATE = "ERROR: [youtube] vid0: Private video. Sign in if you've been granted access\n"
BOT_CHECK = "ERROR: [youtube] vid0: Sign in to confirm you're not a bot. Use --cookies\n"


def _discovered(db, n: int) -> None:
    for i in range(n):
        db.upsert_video({"id": f"vid{i}", "source_id": "show", "channel_ref": "@test-show",
                         "title": f"第{i}回", "duration": 600.0,
                         "published_ts": 1_700_000_000 - i * 86400})


def _factory(db, settings, source, channel, playbook) -> Factory:
    quiet = source.model_copy(update={"channels": []})  # nothing to discover
    return Factory(settings.model_copy(update={"fetch_pause": 0.0}), db, {"show": quiet},
                   {channel.id: channel}, playbook, llm=None)


def _yt_dlp_says(monkeypatch, stderr: str) -> list[str]:
    calls: list[str] = []

    def run(cmd, **kwargs):
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=stderr)

    monkeypatch.setattr(ingest.subprocess, "run", run)
    return calls


def test_a_refused_download_stops_the_sync(db, settings, source, channel, playbook, monkeypatch):
    _discovered(db, 12)
    calls = _yt_dlp_says(monkeypatch, REFUSED)
    report = _factory(db, settings, source, channel, playbook).sync_source("show", fetch_limit=5)

    assert len(calls) == 1, "one refusal is enough: do not try the next video"
    assert not report.indexed
    assert "403" in report.errors[0], "the warning that explains the failure is kept"
    assert any("Stopped downloading" in e for e in report.errors)
    video = db.video("vid0")
    assert video["status"] == "discovered", "not the video's fault: fetch it once access works"
    assert "Failed to extract any player response" in video["error"]


def test_the_bot_check_is_explained_and_stops_the_sync(db, settings, source, channel, playbook,
                                                       monkeypatch):
    _discovered(db, 4)
    calls = _yt_dlp_says(monkeypatch, BOT_CHECK)
    report = _factory(db, settings, source, channel, playbook).sync_source("show", fetch_limit=3)
    assert len(calls) == 1
    assert "KIRINUKI_COOKIES_TXT" in report.errors[0]


def test_unavailable_videos_are_stepped_over_but_not_forever(db, settings, source, channel,
                                                             playbook, monkeypatch):
    _discovered(db, 12)
    calls = _yt_dlp_says(monkeypatch, PRIVATE)
    _factory(db, settings, source, channel, playbook).sync_source("show", fetch_limit=5)

    assert len(calls) == MAX_SKIPPED_DOWNLOADS
    assert db.video("vid0")["status"] == "fetch_failed", "a private video is not retried"


def test_downloads_are_bounded_when_nothing_can_be_indexed(db, settings, source, channel,
                                                           playbook, monkeypatch):
    _discovered(db, 12)
    factory = _factory(db, settings, source, channel, playbook)
    fetched: list[str] = []

    def fetch(db_, settings_, video_id):
        fetched.append(video_id)
        db_.set_video(video_id, status="fetched", media_path=f"/nonexistent/{video_id}.mp4")

    def transcribe(*args, **kwargs):
        raise RuntimeError("empty transcript")

    monkeypatch.setattr(ingest, "fetch", fetch)
    monkeypatch.setattr(ingest, "transcribe", transcribe)
    report = factory.sync_source("show", fetch_limit=2)
    assert len(fetched) == 2 + MAX_SKIPPED_DOWNLOADS
    assert len(report.errors) == len(fetched) and not report.indexed


def test_failure_lines_carry_no_more_than_the_reason():
    message, video_specific = ingest.explain_failure(
        "WARNING: [youtube] The provided YouTube account cookies are no longer valid. "
        "They have likely been rotated in the browser as a security measure.\n" + BOT_CHECK)
    assert not video_specific
    assert message.startswith("ERROR: [youtube] vid0: Sign in to confirm")
    assert "Export them again" in message
    assert ingest.explain_failure(PRIVATE)[1]
    age = "ERROR: [youtube] vid0: Sign in to confirm your age. This video may be inappropriate\n"
    assert ingest.explain_failure(age) == (age.strip(), True)
    assert ingest.explain_failure("")[0] == "download failed"


def test_only_downloads_exactly_the_named_videos(db, settings, source, channel, playbook,
                                                 monkeypatch):
    _discovered(db, 12)
    factory = _factory(db, settings, source, channel, playbook)
    # Even a failure that would normally be stepped over does not lead to another video.
    calls = _yt_dlp_says(monkeypatch, PRIVATE)
    report = factory.sync_source("show", only=["vid7"])
    assert calls == ["https://www.youtube.com/watch?v=vid7"]
    assert len(report.errors) == 1

    calls.clear()
    report = factory.sync_source("show", only=["vid3", "nope", "vid3"])
    assert calls == ["https://www.youtube.com/watch?v=vid3"]
    assert any("nope: not in the archive listing" in e for e in report.errors)


def test_only_still_respects_the_source_policy(db, settings, source, channel, playbook,
                                               monkeypatch):
    db.upsert_video({"id": "mem", "source_id": "show", "channel_ref": "@test-show",
                     "title": "【メンバー限定】雑談", "duration": 600.0,
                     "published_ts": 1_700_000_000})
    calls = _yt_dlp_says(monkeypatch, REFUSED)
    report = _factory(db, settings, source, channel, playbook).sync_source("show", only=["mem"])
    assert not calls, "an excluded video is never requested"
    assert "excluded_video" in report.errors[0]


def test_the_download_command_is_paced_and_bounded(db, settings, source, monkeypatch):
    _discovered(db, 1)
    seen: dict = {}

    def run(cmd, **kwargs):
        seen.update(cmd=cmd, kwargs=kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(ingest.subprocess, "run", run)
    try:
        ingest.fetch(db, settings.model_copy(update={"fetch_timeout": 30.0}), "vid0")
    except ingest.FetchError as exc:
        assert not exc.video_specific and "30 s" in str(exc)
    else:
        raise AssertionError("a download that hangs must be stopped and reported")
    cmd = seen["cmd"]
    assert seen["kwargs"]["timeout"] == 30.0
    assert cmd[cmd.index("-t") + 1] == "sleep"
    assert cmd[cmd.index("--retries") + 1] == "3"
    assert cmd[cmd.index("--extractor-retries") + 1] == "1"
    assert "--no-warnings" not in cmd
    assert cmd[-1].endswith("watch?v=vid0") and sum("watch?v=" in c for c in cmd) == 1
    assert db.video("vid0")["status"] == "discovered"


def test_cli_shows_yt_dlp_errors_whole(monkeypatch):
    from typer.testing import CliRunner

    from kirinuki import cli
    from kirinuki.pipeline import RunReport

    class Stub:
        def sync_source(self, *args, **kwargs):
            return RunReport(errors=["vid0: ERROR: [youtube] vid0: Video unavailable"])

    monkeypatch.setattr(cli, "_factory", lambda: Stub())
    out = CliRunner().invoke(cli.app, ["sync", "show", "--only", "vid0"]).output
    assert "[youtube] vid0: Video unavailable" in out, "rich must not eat the bracketed tag"
