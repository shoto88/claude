from __future__ import annotations

import json
import subprocess
import sys
import types

from conftest import talk

from kirinuki.moments import detect_moments
from kirinuki.transcript import (
    decode_audio,
    from_whisper,
    load_transcript,
    parse_json3,
    parse_simple,
    parse_vtt,
    transcribe_whisper,
)


def test_json3_splits_laughter_markers_from_speech():
    data = {"events": [
        {"tStartMs": 1000, "dDurationMs": 3000, "segs": [
            {"utf8": "偏差値は", "tOffsetMs": 0}, {"utf8": "82.5。", "tOffsetMs": 700}]},
        {"tStartMs": 4200, "dDurationMs": 2000, "segs": [{"utf8": "[笑い]"}]},
        {"tStartMs": 7000, "dDurationMs": 2000, "segs": [{"utf8": "次の話です"}]},
    ]}
    utterances = parse_json3(data)
    assert [(u.kind, u.text) for u in utterances] == [
        ("speech", "偏差値は82.5。"), ("laughter", "[laughter]"), ("speech", "次の話です")]
    assert utterances[0].start == 1.0
    assert utterances[0].end <= utterances[1].start


def test_vtt_and_simple_formats(tmp_path):
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\n<c>模試の</c>結果です\n\n00:00:04.000 --> 00:00:05.000\n[拍手]\n"
    utterances = parse_vtt(vtt)
    assert utterances[0].text == "模試の結果です"
    assert utterances[1].kind == "applause"

    simple = parse_simple([{"start_ms": 0, "end_ms": 5000, "text": "長い一言"},
                           {"start": 3.0, "end": 6.0, "text": "次の一言（笑）"}])
    speech = [u for u in simple if u.kind == "speech"]
    assert speech[0].end == 3.0, "overlapping rolling captions are clamped"
    assert any(u.kind == "laughter" for u in simple)

    path = tmp_path / "x.transcript.json"
    path.write_text(json.dumps({"transcript": [{"start": 0, "end": 1, "text": "はい"}]}))
    assert load_transcript(path)[0].text == "はい"


def test_moment_runs_from_setup_to_the_end_of_the_laugh(source, playbook):
    utterances = talk([
        [("今日は近況を話します。", 4.0), ("はい。", 1.0)],
        [("模試の結果ですが、数学は198点でした。", 5.0), ("ほぼ満点じゃないですか。", 3.0),
         ("2点落として眠れなかった。", 4.0), ("悩みが天才すぎる。", 3.0), "LAUGH"],
        [("では次のお便りです。", 4.0), ("お願いします。", 2.0)],
    ])
    setup = next(u for u in utterances if u.text.startswith("模試の結果"))
    laugh = next(u for u in utterances if u.kind == "laughter")

    moments = detect_moments("v", 60.0, utterances, {}, source, playbook)

    assert len(moments) == 1
    m = moments[0]
    assert abs(m.start - setup.start) < 0.5, "starts on the setup line, not mid-exchange"
    assert laugh.end <= m.end <= laugh.end + 0.5, "keeps the whole reaction, nothing after"
    assert m.quote == "悩みが天才すぎる", "the line before the laugh is the punchline"
    assert "模試" in m.tags


def test_off_topic_digression_is_penalised(source, playbook):
    utterances = talk([
        [("模試の偏差値が82でした。", 4.0), ("体温なら倒れてる。", 3.0), "LAUGH"],
        [("模試のあとカラオケで95点を出しました。", 4.0), ("カラオケで何を歌ったの。", 3.0), "LAUGH"],
    ], start=5.0)
    neutral = source.model_copy(update={"off_topics": []})

    def scores(src):
        moments = detect_moments("v", 50.0, utterances, {}, src, playbook)
        return {("カラオケ" in m.text): m.score for m in moments}

    before, after = scores(neutral), scores(source)
    assert after[True] < before[True] * 0.7, "the karaoke bit loses most of its score"
    assert abs(after[False] - before[False]) < 0.05, "the on-topic bit is untouched"
    assert after[False] > after[True]


def test_replay_heatmap_and_comment_timestamps_raise_a_moment(source, playbook):
    utterances = talk([
        [("一つ目の話です。", 4.0), ("そうですね。", 2.0), ("なるほど。", 2.0)],
        [("二つ目の話です。", 4.0), ("そうですね。", 2.0), ("なるほど。", 2.0)],
    ], start=5.0)
    second = next(u for u in utterances if u.text.startswith("二つ目"))
    base = detect_moments("v", 40.0, utterances, {}, source, playbook)
    info = {"comments": [{"text": f"0:{int(second.start) + 3:02d} ここ好き", "likes": 300}]}
    boosted = detect_moments("v", 40.0, utterances, info, source, playbook)

    def best(ms):
        return max(ms, key=lambda m: m.score)

    assert best(boosted).start <= second.start + 4 <= best(boosted).end
    assert "comment_pick" in best(boosted).tags
    assert "comment_pick" not in {t for m in base for t in m.tags}


def test_a_figure_about_the_sources_subject_outranks_any_other_figure(source, playbook):
    utterances = talk([
        [("昨日ラーメンを3杯食べました。", 4.0), ("食べすぎやろ。", 2.0), "LAUGH"],
        [("共通テスト形式の模試を受けました。", 4.0), ("合計で882点でした。", 3.0), ("え、高すぎる。", 2.0),
         "LAUGH"],
    ], start=5.0)
    moments = detect_moments("v", 50.0, utterances, {}, source, playbook)
    exam = next(m for m in moments if "882点" in m.text)
    ramen = next(m for m in moments if "ラーメン" in m.text)
    assert "topic_number" in exam.tags and "topic_number" not in ramen.tags
    assert exam.score > ramen.score * 1.3
    assert exam.text.startswith("共通テスト形式の模試"), "the setup naming the exam is kept"


def test_whisper_output_without_captions_still_yields_laughter_events(tmp_path, monkeypatch):
    for text in ("あははははは。", "はははは", "あっはっはっは！", "ふふふ", "ｗｗｗ"):
        assert [u.kind for u in from_whisper(text, 1.0, 2.0)] == ["laughter"], text
    for text in ("はい。", "母は歯医者です。", "ははは、それは模試以前の問題やな。", "あー。"):
        assert [u.kind for u in from_whisper(text, 1.0, 2.0)] == ["speech"], text

    media = tmp_path / "tone.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1.5",
                    "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1.5", "-shortest", str(media)],
                   check=True)
    samples = decode_audio(media)
    assert abs(len(samples) - 24000) < 1600 and 0.05 < float(abs(samples).max()) <= 1.0

    # The audio reaches the model as samples decoded by ffmpeg, not as a path for
    # faster-whisper to open through PyAV (that pairing broke on the first real use).
    seen = {}

    class Segment:
        def __init__(self, start, end, text):
            self.start, self.end, self.text = start, end, text

    class FakeModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            seen["audio"], seen["prompt"] = audio, kwargs.get("initial_prompt")
            return iter([Segment(0.0, 0.8, " 200点満点で198点でした。"),
                         Segment(0.8, 1.4, "あははははは。")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=FakeModel))
    utterances = transcribe_whisper(media, initial_prompt="模試")
    assert [(u.kind, u.text) for u in utterances] == [
        ("speech", "200点満点で198点でした。"), ("laughter", "[laughter]")]
    assert len(seen["audio"]) == len(samples) and seen["prompt"] == "模試"
