"""Runs the whole factory on synthetic talk episodes: TTS source footage →
transcript → moments → plans → rendered video, thumbnail and metadata."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from kirinuki import demo
from kirinuki.render import probe

pytestmark = pytest.mark.skipif(
    not (demo.available() and shutil.which("ffmpeg")),
    reason="needs ffmpeg and Open JTalk (see README)",
)


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    from kirinuki.config import Settings

    root = Path(__file__).resolve().parents[1]
    work = tmp_path_factory.mktemp("demo")
    settings = Settings(root=root, work_dir=work, db_path=work / "state.sqlite3",
                        fonts_dir=root / "assets" / "fonts", configs_dir=root / "configs")
    return demo.run_demo(settings)


def test_every_on_topic_laugh_becomes_a_moment_and_off_topic_ranks_last(result):
    db = result["factory"].db
    moments = db.moments()
    off_topic = result["factory"].sources["demo"].off_topics
    for video in db.videos("demo"):
        mine = [m for m in moments if m.video_id == video["id"]]
        speech = [u for u in db.utterances(video["id"]) if u.kind == "speech"]
        for laugh in (u for u in db.utterances(video["id"]) if u.kind == "laughter"):
            lead_up = "".join(u.text for u in speech if laugh.start - 12 < u.start < laugh.start)
            if not any(word in lead_up for word in off_topic):
                assert any(m.start < laugh.start and laugh.end <= m.end + 0.5 for m in mine), lead_up
        digressions = [m for m in mine if any(word in m.text for word in off_topic)]
        for m in digressions:
            assert m.score == min(x.score for x in mine)
    for a in moments:
        for b in moments:
            if a.id < b.id and a.video_id == b.video_id:
                assert min(a.end, b.end) - max(a.start, b.start) <= 0.5, "moments never overlap"


def test_one_of_each_format_is_rendered(result):
    metas = result["metas"]
    assert [m["kind"] for m in metas] == ["themed_compilation", "single_story", "short"]
    for meta in metas:
        assert not [i for i in meta["issues"] if i.startswith("[block]")]
        assert meta["title"].endswith("【デモ切り抜き】") or meta["title"].endswith("#shorts")
        for seg in meta["segments"]:
            assert seg["url"] in meta["description"]
        saved = json.loads(Path(meta["video"]).with_name("meta.json").read_text())
        assert saved["title"] == meta["title"]


def test_rendered_files_are_in_sync_and_the_right_shape(result):
    for meta in result["metas"]:
        info = probe(Path(meta["video"]))
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
        audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
        expected = (1080, 1920) if meta["kind"] == "short" else (1920, 1080)
        assert (video["width"], video["height"]) == expected
        assert abs(float(video["duration"]) - meta["duration"]) < 0.1
        assert abs(float(video["duration"]) - float(audio["duration"])) < 0.1
        thumb = Image.open(meta["thumbnail"])
        assert thumb.size == (1280, 720)


def test_compilation_opens_on_the_payoff_and_credits_each_source(result):
    meta = result["metas"][0]
    roles = [t["role"] for t in meta["timeline"]]
    assert roles[:2] == ["cold_open", "card"] and roles[-1] == "end"
    assert roles.count("segment") >= 4
    assert 3 <= meta["timeline"][0]["duration"] <= 8
    assert len({s["video_id"] for s in meta["segments"]}) >= 3
    assert {"telop", "cold_open_teaser", "thematic_reordering"} <= set(meta["transformations"])
    assert "\n0:00 " in meta["description"]


def test_dead_air_is_removed_from_the_story(result):
    meta = result["metas"][1]
    seg = meta["segments"][0]
    body = next(t for t in meta["timeline"] if t["role"] == "segment")
    assert body["duration"] < (seg["end"] - seg["start"]) - 1.0


def test_no_footage_is_shared_between_the_long_videos(result):
    db = result["factory"].db
    long_ids = [set(db.production(p)["plan"]["moment_ids"]) for p in result["productions"][:2]]
    assert not long_ids[0] & long_ids[1]


def test_explainer_takes_the_frame_and_the_footage_plays_on_in_a_wipe(result, tmp_path):
    from kirinuki import motion

    meta, story, short = result["metas"]
    assert meta["explainers"] and "explainer_graphics" in meta["transformations"]
    assert short["explainers"] == [], "shorts keep the whole frame"
    segments = [t for t in meta["timeline"] if t["role"] == "segment"]
    px, py, pw, ph = motion.layout((1920, 1080))["wipe"]

    def shot(t: float) -> Image.Image:
        out = tmp_path / f"{t:.2f}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", meta["video"],
                        "-frames:v", "1", str(out)], check=True)
        return Image.open(out).convert("RGB")

    def mean(img: Image.Image) -> tuple[float, ...]:
        return tuple(ImageStat.Stat(img).mean)

    for ex in meta["explainers"]:
        inside = next(s for s in segments
                      if s["offset"] <= ex["offset"] and
                      ex["offset"] + ex["duration"] <= s["offset"] + s["duration"])
        assert ex["offset"] - inside["offset"] >= 0.4, "the segment opens on the people"
        before = shot(ex["offset"] - 0.3)
        during = shot(ex["offset"] + ex["duration"] / 2)
        after = shot(ex["offset"] + ex["duration"] + 0.3)
        edge = (px - 3, py + ph // 2)
        assert min(during.getpixel(edge)) > 215, "the wipe's white frame is up"
        assert min(before.getpixel(edge)) < 200 and min(after.getpixel(edge)) < 200
        # The wipe shows the same footage, only smaller. The source label and
        # counter are burned over the top strip of both, so compare below it.
        wipe = mean(during.crop((px, py + ph // 5, px + pw, py + ph)))
        full = mean(before.crop((0, 1080 // 5, 1920, 1080 * 3 // 4)))
        assert all(abs(a - b) < 30 for a, b in zip(wipe, full, strict=True)), (wipe, full)
        # Outside the wipe the frame is the drawn scene, not the footage.
        assert max(during.getpixel((px - 40, py + ph + 150))) < 90
