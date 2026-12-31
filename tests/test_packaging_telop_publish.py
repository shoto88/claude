from __future__ import annotations

import json
from datetime import datetime

import pytest
from conftest import seed_archive

from kirinuki import factory as channel_factory
from kirinuki import packaging, planner, publish
from kirinuki.config import Style
from kirinuki.db import Utterance
from kirinuki.render import Piece
from kirinuki.research.analyze import classify_format, duration_bucket, title_features
from kirinuki.telop import ass_time, build_ass, emphasize, speech_cues, wrap


def test_hook_is_the_whole_punchline_or_its_longest_fitting_clause():
    assert packaging.clean_hook("出願が早すぎるんですよ。") == "出願が早すぎるんですよ"
    assert packaging.clean_hook("82.5って、体温やったら倒れてますよ") == "体温やったら倒れてますよ"
    assert packaging.clean_hook("これはもう本当にどうしようもなく長い一言なんですけどね") == ""
    assert packaging.clean_hook(None) == ""


def test_chapters_start_at_zero_and_respect_ten_second_minimum():
    timeline = [
        {"offset": 0.0, "duration": 7.0, "role": "cold_open", "label": "ハイライト", "chapters": None},
        {"offset": 7.0, "duration": 2.0, "role": "card", "label": "", "chapters": None},
        {"offset": 9.0, "duration": 30.0, "role": "segment", "label": "一つ目", "chapters": None},
        {"offset": 39.0, "duration": 5.0, "role": "segment", "label": "短すぎ", "chapters": None},
        {"offset": 44.0, "duration": 30.0, "role": "segment", "label": "二つ目", "chapters": None},
        {"offset": 74.0, "duration": 30.0, "role": "segment", "label": "三つ目", "chapters": None},
        {"offset": 104.0, "duration": 4.0, "role": "end", "label": "", "chapters": None},
    ]
    chapters = packaging.build_chapters(timeline)
    assert chapters[0] == (0.0, "一つ目")
    assert [label for _, label in chapters] == ["一つ目", "短すぎ", "三つ目"]
    assert all(b[0] - a[0] >= 10 for a, b in zip(chapters, chapters[1:], strict=False))
    assert packaging.build_chapters(timeline[:3]) == [], "fewer than three chapters are dropped"


def test_telop_wrap_and_emphasis():
    lines = wrap("これは二行に分かれるはずの、とても長い一言なんですよ。", 14)
    assert len(lines) == 2 and all(lines)
    assert lines[1][0] not in "、。", "a line never starts with punctuation"

    text = emphasize("模試で198点を取った", ["模試"], "#FFE600", "#FF3B30")
    assert r"{\c&H00303BFF}模試{\r}" in text
    assert r"{\c&H0000E6FF}198点{\r}" in text
    assert ass_time(75.5) == "0:01:15.50"

    ass = build_ass(speech_cues([Utterance(10, 12, "偏差値は82.5")], 0, 9, 20), Style(),
                    "Zen Kaku Gothic New", 1920, 1080, emphasis_terms=["偏差値"])
    assert "Dialogue: 1,0:00:01.00,0:00:03.00,Telop" in ass
    assert "{" not in emphasize("波括弧{を}無害化", [], "#FFFFFF", "#FFFFFF")


def test_telop_follows_removed_silences():
    piece = Piece("x.mp4", 100.0, 130.0, keeps=[(0.0, 10.0), (15.0, 30.0)])
    assert piece.duration == 25.0
    assert piece.time_map(105.0) == 5.0
    assert piece.time_map(112.0) == 10.0, "a time inside a removed gap maps to the cut point"
    assert piece.time_map(120.0) == 15.0
    cues = speech_cues([Utterance(116.0, 118.0, "無音のあとの一言")], 0, 100.0, 130.0,
                       piece.time_map)
    assert (cues[0].start, cues[0].end) == (11.0, 13.0)


def test_publish_slots_are_future_free_and_spread(channel):
    now = datetime(2027, 1, 1, 10, 0, tzinfo=publish.JST)
    slots = publish.next_slots(channel, [], 4, "long", now)
    assert [s.hour for s in slots] == [channel.schedule.publish_hour_jst] * 4
    assert all(s > now for s in slots) and len({s.date() for s in slots}) == 4
    assert (slots[3] - slots[0]).days <= 8, "three a week means four slots within ~8 days"

    again = publish.next_slots(channel, [slots[0].timestamp()], 1, "long", now)
    assert again[0] == slots[1], "a taken slot is skipped"
    shorts = publish.next_slots(channel, [], 5, "short", now)
    assert not {s.date() for s in shorts} & {s.date() for s in slots[:2]}
    late = publish.next_slots(channel, [], 1, "long", now.replace(hour=18))
    assert late[0].date() > now.date(), "needs two hours of processing headroom"


def test_upload_is_a_dry_run_by_default_and_honours_gates(db, settings, channel, source, playbook,
                                                          tmp_path):
    seed_archive(db, n_videos=4, per_video=3)
    sources = {"show": source}
    plan = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    pid = db.add_production(channel.id, plan["kind"], plan, "t")
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps({"title": "題【テスト切り抜き】", "description": "出典",
                                     "tags": ["切り抜き"]}))

    with pytest.raises(publish.PublishError, match="not rendered"):
        publish.upload_production(db, settings, channel, sources, pid)

    db.set_production(pid, status="rendered", meta_path=str(meta_path),
                      video_path="v.mp4", thumb_path="t.jpg",
                      publish_at=datetime(2027, 1, 4, 19, tzinfo=publish.JST).timestamp())
    manifest = publish.upload_production(db, settings, channel, sources, pid)
    assert manifest["dry_run"] is True
    assert manifest["request"]["status"] == {
        "privacyStatus": "private", "selfDeclaredMadeForKids": False, "embeddable": True}
    assert manifest["publish_at_jst"] == "2027-01-04T19:00:00+09:00"
    automatic = channel.model_copy(update={
        "youtube": channel.youtube.model_copy(update={"privacy": "public"})})
    scheduled = publish.upload_production(db, settings, automatic, sources, pid)
    assert scheduled["request"]["status"]["privacyStatus"] == "private"
    assert scheduled["request"]["status"]["publishAt"] == "2027-01-04T10:00:00Z"
    assert db.production(pid)["status"] == "rendered", "a dry run changes nothing"
    assert (tmp_path / "upload_manifest.json").exists()

    monetized = channel.model_copy(update={
        "youtube": channel.youtube.model_copy(update={"monetized": True})})
    with pytest.raises(publish.PublishError, match="monetization_notice"):
        publish.upload_production(db, settings, monetized, sources, pid)

    day = datetime.now(publish.JST).astimezone(publish.timezone.utc).strftime("%Y-%m-%d")
    db.add_quota(day, "default", publish.DAILY_QUOTA - 1000)
    with pytest.raises(publish.PublishError, match="quota"):
        publish.upload_production(db, settings, channel, sources, pid)


def test_monetization_watch_tells_the_operator_to_contact_the_creator(channel, source):
    sources = {"show": source}
    early = publish.monetization_report(channel, sources, {"subscribers": 120,
                                                           "watch_hours_12m": 3000})
    assert early["progress"] == 0.12 and early["actions"] == []

    close = publish.monetization_report(channel, sources, {"subscribers": 800,
                                                           "watch_hours_12m": 3900})
    assert close["progress"] == 0.8 and not close["eligible"]
    assert "収益化の前に連絡する" in close["actions"][0]
    assert "show@example.com" in close["actions"][0] and "50%" in close["actions"][0]

    by_shorts = publish.monetization_progress(1500, 10, 12_000_000)
    assert by_shorts["eligible"]


def test_channel_factory_proposes_distinct_channels(source):
    lift = {"ミドリ": 2.0, "アオ": 0.7}
    channels = channel_factory.propose_channels(source, 8, lift)
    assert len({c.id for c in channels}) == len(channels) >= 7
    assert len({c.name for c in channels}) == len(channels)
    assert len({(c.style.font, c.style.accent_color) for c in channels}) == len(channels)
    assert all("公式" not in c.name and c.youtube.privacy == "private" for c in channels)
    assert all("非公式" in c.about and "収益化していません" in c.about for c in channels)
    cast_channels = [c for c in channels if c.archetype == "cast_focus"]
    assert [c.focus_cast for c in cast_channels] == [["ミドリ"]], "low-lift cast gets no channel"

    more = channel_factory.propose_channels(source, 3, lift, existing={c.id: c for c in channels[:4]})
    assert not {c.id for c in more} & {c.id for c in channels[:4]}
    steps = channel_factory.setup_checklist(channels[0], source)
    assert any("kirinuki auth" in s for s in steps) and "収益化の前に" in steps[-1]


def test_research_classifiers():
    assert classify_format("【灘ゆえに】一橋大学を舐めてる発言集【雷獣切り抜き】") == "themed_compilation"
    assert classify_format("【懐古】2026年12月の名シーンまとめ") == "digest"
    assert classify_format("東大生、水上颯を語る") == "single_story"
    features = title_features("【天才】灘高校の共通テスト得点集 part2")
    assert features["school_brand"] and features["series_part"] and features["compilation_shu"]
    assert not features["question"]
    assert [duration_bucket(s) for s in (45, 300, 900, 3000)] == ["<1m", "3-8m", "12-20m", "40m+"]
