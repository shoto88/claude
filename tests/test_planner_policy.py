from __future__ import annotations

import time

from conftest import seed_archive

from kirinuki import packaging, planner
from kirinuki.config import Theme
from kirinuki.pipeline import Factory
from kirinuki.policy import blocking, check_package, check_source, check_video


def test_compilation_spreads_over_videos_and_ends_on_the_best_moment(db, channel, source, playbook):
    moments = seed_archive(db, n_videos=4, per_video=3)
    plan = planner.plan_compilation(db, channel, channel.themes[0], {"show": source}, playbook)

    assert plan["kind"] == "themed_compilation"
    per_video: dict[str, int] = {}
    for seg in plan["segments"]:
        per_video[seg["video_id"]] = per_video.get(seg["video_id"], 0) + 1
    assert len(per_video) >= playbook.min_sources_for_compilation
    assert max(per_video.values()) <= planner.MAX_PER_VIDEO
    best = max(moments, key=lambda m: m.score)
    assert plan["segments"][-1]["moment_id"] == best.id
    assert plan["hero_moment_id"] == best.id
    co = plan["cold_open"]
    assert co["video_id"] == best.video_id and best.start <= co["start"] < co["end"] <= best.end
    assert plan["expected_seconds"] <= channel.long_target_minutes[1] * 60


def test_a_moment_is_never_reused_in_long_videos_across_channels(db, channel, source, playbook):
    seed_archive(db, n_videos=4, per_video=3)
    sources = {"show": source}
    other = channel.model_copy(update={"id": "show-other"})
    first = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    db.add_production(channel.id, first["kind"], first, "t", theme_id="moshi", part=1)

    second = planner.plan_compilation(db, other, channel.themes[0], sources, playbook)
    if second:
        assert not set(first["moment_ids"]) & set(second["moment_ids"])

    follow_up = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    if follow_up:
        assert follow_up["part"] == 2
        assert not set(first["moment_ids"]) & set(follow_up["moment_ids"])


def test_theme_needs_enough_matching_moments(db, channel, source, playbook):
    seed_archive(db, n_videos=1, per_video=2)
    theme = Theme(id="rare", title_core="めったにない集", keywords=["存在しない語"])
    assert planner.plan_compilation(db, channel, theme, {"show": source}, playbook) is None


def test_factory_plans_then_rotates_formats(db, settings, channel, source, playbook):
    seed_archive(db, n_videos=4, per_video=3)
    factory = Factory(settings, db, {"show": source}, {channel.id: channel}, playbook, llm=None)
    pids = factory.plan(channel.id, n_long=1, n_shorts=2)
    kinds = [db.production(p)["kind"] for p in pids]
    assert kinds.count("short") == 2 and len(kinds) == 3
    shorts = [db.production(p) for p in pids if db.production(p)["kind"] == "short"]
    assert shorts[0]["plan"]["moment_ids"] != shorts[1]["plan"]["moment_ids"]


def test_unknown_permission_blocks_planning(db, settings, channel, source, playbook):
    seed_archive(db)
    locked = source.model_copy(update={
        "permission": source.permission.model_copy(update={"status": "unknown"})})
    factory = Factory(settings, db, {"show": locked}, {channel.id: channel}, playbook, llm=None)
    try:
        factory.plan(channel.id)
    except PermissionError as exc:
        assert "permission" in str(exc)
    else:
        raise AssertionError("planning must stop without a recorded permission")


def test_monetized_channel_cannot_upload_until_creator_agrees(channel, source):
    assert not blocking(check_source(source, channel, for_upload=True))

    monetized = channel.model_copy(update={
        "youtube": channel.youtube.model_copy(update={"monetized": True})})
    issues = blocking(check_source(source, monetized, for_upload=True))
    assert [i.code for i in issues] == ["monetization_notice"]
    assert "show@example.com" in issues[0].message

    agreed = source.model_copy(update={
        "permission": source.permission.model_copy(update={"allow_monetized_upload": True})})
    assert not blocking(check_source(agreed, monetized, for_upload=True))


def test_official_sounding_channel_name_is_blocked(channel, source):
    fake = channel.model_copy(update={"name": "テスト談話室【公式】切り抜き"})
    assert "impersonation" in [i.code for i in blocking(check_source(source, fake))]


def test_member_only_and_fresh_videos_are_not_clipped(source):
    now = time.time()
    assert blocking(check_video(source, {"title": "【メンバー限定】雑談", "published_ts": now - 9e5}))
    assert blocking(check_video(source, {"title": "模試の話", "published_ts": now - 3600}, now))
    assert not blocking(check_video(source, {"title": "模試の話", "published_ts": now - 2 * 86400},
                                    now))


def test_package_must_credit_every_source_and_add_value(db, channel, source, playbook):
    seed_archive(db, n_videos=4, per_video=3)
    sources = {"show": source}
    plan = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    copy = packaging.make_copy(db, plan, channel, sources, playbook)
    timeline = [{"offset": i * 20.0, "duration": 20.0, "role": "segment",
                 "label": seg["label"], "chapters": None}
                for i, seg in enumerate(plan["segments"])]
    description = packaging.build_description(db, plan, channel, sources, timeline)
    meta = {
        "title": copy["title"], "description": description, "kind": plan["kind"],
        "segments": [{"video_id": s["video_id"], "source_id": "show"} for s in plan["segments"]],
        "transformations": ["telop", "thematic_reordering", "cold_open_teaser"],
    }
    assert not blocking(check_package(sources, channel, meta, playbook))
    assert copy["title"].endswith("【テスト切り抜き】")
    for seg in plan["segments"]:
        assert f"watch?v={seg['video_id']}&t={int(seg['start'])}s" in description
    assert "収益化していません" in description
    assert description.count("\n0:00 ") == 1, "chapters start at 0:00"

    stripped = dict(meta, description="出典なし", transformations=["telop"])
    codes = {i.code for i in blocking(check_package(sources, channel, stripped, playbook))}
    assert {"missing_credit", "low_transformation"} <= codes
    untagged = dict(meta, title="模試の感覚がおかしい集")
    assert "title_suffix" in {i.code for i in blocking(check_package(sources, channel, untagged,
                                                                     playbook))}


def test_cookies_can_come_from_a_secret_value(tmp_path, monkeypatch):
    import base64

    from kirinuki.config import Settings

    line = ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tabc"
    monkeypatch.delenv("KIRINUKI_COOKIES", raising=False)
    for value in (line, base64.b64encode(f"# Netscape HTTP Cookie File\n{line}\n".encode()).decode()):
        monkeypatch.setenv("KIRINUKI_COOKIES_TXT", value)
        path = Settings.load(tmp_path).cookies_file
        assert path == tmp_path / "secrets" / "cookies.txt"
        assert path.read_text() == f"# Netscape HTTP Cookie File\n{line}\n"
        assert path.stat().st_mode & 0o777 == 0o600

    # A secret store that keeps tabs but turns newlines into spaces (seen on the
    # first real run): one long line, which yt-dlp would reject.
    rows = [
        line,
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tLOGIN_INFO\tx:y==",
        ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tf6=40000000&tz=Asia.Tokyo",
    ]
    header = ["# Netscape HTTP Cookie File", "# http://curl.haxx.se/rfc/cookie_spec.html",
              "# This is a generated file!  Do not edit.", ""]
    monkeypatch.setenv("KIRINUKI_COOKIES_TXT", " ".join(header + rows))
    path = Settings.load(tmp_path).cookies_file
    assert path.read_text() == "# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n"

    monkeypatch.setenv("KIRINUKI_COOKIES_TXT", "not a cookie file")
    try:
        Settings.load(tmp_path)
    except ValueError as exc:
        assert "KIRINUKI_COOKIES_TXT" in str(exc)
    else:
        raise AssertionError("a malformed secret must not be passed to yt-dlp")

    monkeypatch.delenv("KIRINUKI_COOKIES_TXT")
    assert Settings.load(tmp_path).cookies_file is None


def test_shipped_raiju_rules_hold_back_limited_time_members_and_sponsored_videos():
    from kirinuki.config import Settings, load_sources

    raiju = load_sources(Settings.load())["raiju"]
    for title in ("【期間限定】同時視聴", "【メンバー限定】反省会", "【PR】新作ゲームを遊ぶ"):
        assert blocking(check_video(raiju, {"title": title})), title
    assert not blocking(check_video(raiju, {"title": "【理三○判定】東大模試の結果を開封します。"}))
