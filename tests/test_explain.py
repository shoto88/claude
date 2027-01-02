from __future__ import annotations

import shutil
import subprocess

import pytest
from conftest import ROOT, seed_archive, talk
from PIL import Image
from typer.testing import CliRunner

from kirinuki import explain, fonts, motion, planner
from kirinuki.cli import app
from kirinuki.config import Style
from kirinuki.db import Utterance

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def test_a_score_becomes_an_explainer_that_ends_before_the_laugh(source, playbook):
    utterances = talk([
        [("今日は先週受けた模試の結果を発表します。", 4.0)],
        [("まず数学。200点満点で、198点でした。", 4.6), ("え、ほぼ満点じゃないですか。", 2.0),
         ("2点落としたのが悔しくて眠れなかった。", 3.5), ("天才の悩みすぎるでしょ。", 2.0), "LAUGH"],
    ], start=10.0)
    fact, answer = utterances[1], utterances[2]
    laugh = next(u for u in utterances if u.kind == "laughter")
    found = explain.find(utterances, 9.5, laugh.end + 0.5, source, playbook)

    assert len(found) == 1
    ex = found[0]
    assert (ex["kind"], ex["value"], ex["max"], ex["label"]) == ("score", 198, 200, "数学")
    assert ex["t"] == pytest.approx(fact.start, abs=0.01), "appears with the line that states it"
    end = ex["t"] + ex["seconds"]
    assert answer.end <= end <= laugh.start - 0.3, "back to full frame for the punchline"
    spoken_at = ex["t"] + ex["reveal"]
    assert fact.start + (fact.end - fact.start) / 2 < spoken_at <= fact.end, \
        "the figure lands when it is said, not before"
    assert not explain.problems(ex, " ".join(u.text for u in utterances))


def test_figures_are_read_from_caption_text_and_nothing_else_is_charted(source, playbook):
    def only(lines: list[tuple[str, float]]) -> list[dict]:
        utterances = talk([[*lines, ("そうなんですか。", 3.0), ("はい。", 3.0)]], start=5.0)
        return explain.find(utterances, 4.0, utterances[-1].end + 1, source, playbook)

    split = only([("東大プレの物理は1240人中", 3.0), ("4位でした。", 1.5)])
    assert [(e["kind"], e["rank"], e["of"], e["label"]) for e in split] == [("rank", 4, 1240, "物理")]
    wide = only([("偏差値は ８２．５ でした。", 3.0)])
    assert [(e["kind"], e["value"]) for e in wide] == [("deviation", 82.5)]
    comma = only([("3,000人中12位やった。", 3.0)])
    assert [(e["rank"], e["of"]) for e in comma] == [(12, 3000)]

    assert only([("ラーメンを3杯食べて200円払った。", 3.0)]) == []
    assert only([("数学は100点やった。", 3.0)]) == [], "a score without its maximum is not charted"
    assert only([("200点満点で250点でした。", 3.0)]) == [], "impossible figures are left alone"


def test_term_cards_show_once_and_yield_to_figures(source, playbook):
    source = source.model_copy(update={"explain_terms": {"二次試験": "大学ごとに行う個別の試験。"}})
    seen: set[str] = set()
    first = talk([[("次は二次試験の話をします。", 4.0), ("楽しみです。", 3.0), ("はい。", 4.0)]], start=5.0)
    found = explain.find(first, 4.0, first[-1].end + 1, source, playbook, seen)
    assert [(e["kind"], e["term"], e["text"]) for e in found] == \
        [("term", "二次試験", "大学ごとに行う個別の試験。")]
    again = explain.find(first, 4.0, first[-1].end + 1, source, playbook, seen)
    assert again == [], "a term is explained once per video"

    both = talk([[("二次試験は440点満点で、390点でした。", 5.0), ("高い。", 3.0), ("はい。", 4.0)]],
                start=5.0)
    found = explain.find(both, 4.0, both[-1].end + 1, source, playbook, set())
    assert [e["kind"] for e in found] == ["score"]


def test_explainers_leave_room_for_the_talk(source, playbook):
    close = talk([[("数学は200点満点で、198点でした。", 4.0), ("すごい。", 2.5),
                   ("英語は200点満点で、150点でした。", 4.0), ("それも高い。", 2.5),
                   ("まあまあです。", 6.0), ("なるほど。", 6.0)]], start=5.0)
    found = explain.find(close, 4.0, close[-1].end + 1, source, playbook)
    assert [e["value"] for e in found] == [198], "the second figure is too close to the first"

    short = talk([[("偏差値は、82.5。", 2.2), ("体温やったら倒れてますよ。", 3.6), "LAUGH"]], start=5.0)
    end = short[-1].end + 0.3
    found = explain.find(short, 4.6, end, source, playbook)
    assert len(found) == 1
    assert found[0]["seconds"] <= (end - 4.6) * playbook.explainer_max_share + 0.01
    assert found[0]["seconds"] >= found[0]["reveal"] + 2.0, "still long enough to read"


class FakeLLM:
    def __init__(self, explainers: list[dict]) -> None:
        self.explainers = explainers

    def chat_json(self, system: str, user: str) -> dict:
        return {"explainers": self.explainers}


def test_plans_get_explainers_and_an_llm_cannot_add_numbers_nobody_said(db, channel, source,
                                                                         playbook):
    seed_archive(db)
    sources = {"show": source}
    plan = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    assert explain.attach(db, plan, channel, sources, playbook) == 0, "off unless the channel asks"
    assert all("explainers" not in seg for seg in plan["segments"])

    on = channel.model_copy(update={"explainers": True})
    assert explain.attach(db, plan, on, sources, playbook) == len(plan["segments"])
    for seg in plan["segments"]:
        (ex,) = seg["explainers"]
        said = " ".join(u.text for u in db.utterances(seg["video_id"], seg["start"], seg["end"]))
        assert ex["kind"] == "deviation" and f"偏差値は{ex['value']}" in said
        assert seg["start"] < ex["t"] and ex["t"] + ex["seconds"] < seg["end"]

    invented = {"kind": "compare", "line": 0, "title": "偏差値", "unit": "",
                "items": [{"label": "今回", "value": 70}, {"label": "前回", "value": 55}]}
    grounded = {"kind": "timeline", "line": 0, "title": "模試の結果",
                "steps": [{"label": "発表", "text": "模試の結果を発表"},
                          {"label": "結果", "text": "高すぎると言われる"}]}
    plan = planner.plan_compilation(db, channel, channel.themes[0], sources, playbook)
    explain.attach(db, plan, on, sources, playbook, llm=FakeLLM([invented, grounded]))
    kinds = [ex["kind"] for seg in plan["segments"] for ex in seg["explainers"]]
    assert "compare" not in kinds, "55 was never said"
    assert kinds == ["timeline"] * len(plan["segments"])
    assert all(ex["by"] == "llm" for seg in plan["segments"] for ex in seg["explainers"])

    short = planner.plan_shorts(db, on, playbook, 1)[0]
    assert explain.attach(db, short, on, sources, playbook) == 0, "shorts keep the frame"


def test_hand_written_explainers_are_checked():
    ok = {"kind": "compare", "t": 10.0, "seconds": 6.0, "title": "得点",
          "items": [{"label": "A", "value": 882}, {"label": "B", "value": 812}]}
    assert explain.problems(ok) == []
    assert explain.problems(ok, "Aが882点でBが812点") == []
    assert "numbers not said" in explain.problems(ok, "Aが882点")[0]
    assert explain.problems({**ok, "items": ok["items"][:1]}) == ["needs 2 to 8 items"]
    assert explain.problems({"kind": "score", "t": 1.0, "seconds": 6.0, "value": 210, "max": 200})
    assert explain.problems({"kind": "hologram", "t": 1.0, "seconds": 6.0})
    assert explain.problems({"kind": "media", "t": 1.0, "seconds": 6.0}) == ["needs path"]
    assert explain.problems({**ok, "seconds": 1.0}) == ["shorter than 3.5s"]


def test_percentages_read_like_a_person_wrote_them():
    assert motion.percent(explain.upper_share(82.5)) == "0.058%"
    assert motion.one_in(explain.upper_share(82.5)) == "約1,700人に1人"
    assert motion.percent(explain.upper_share(70)) == "2.3%"
    assert motion.percent(explain.upper_share(50)) == "50%"
    assert motion.percent(198 / 200) == "99%"
    assert motion.percent(4 / 1240) == "0.32%"
    assert motion.fmt(82.5) == "82.5" and motion.fmt(1240) == "1,240"


SPECS = [
    {"kind": "score", "value": 198, "max": 200, "label": "数学", "reveal": 2.5},
    {"kind": "deviation", "value": 82.5, "reveal": 2.0},
    {"kind": "rank", "rank": 4, "of": 1240, "label": "物理", "reveal": 2.0},
    {"kind": "term", "term": "理三", "text": "東京大学 理科三類。主に医学部医学科へ進む科類。"},
    {"kind": "compare", "title": "同じ年に受けた3人", "unit": "点",
     "items": [{"label": "A", "value": 812}, {"label": "B", "value": 882, "highlight": True},
               {"label": "C", "value": 795}]},
    {"kind": "timeline", "title": "経緯",
     "steps": [{"label": "1年目", "text": "10点差で不合格"}, {"label": "2年目", "text": "合格"}]},
]


SPECS += [
    {"kind": "rank", "rank": 12, "of": 483_920, "label": "全国模試", "reveal": 2.0, "id": "rank-large"},
    {"kind": "score", "value": 1000, "max": 1000, "label": "共通テスト", "reveal": 2.0,
     "id": "score-full"},
    {"kind": "deviation", "value": 28, "reveal": 2.0, "id": "deviation-low"},
]


@pytest.mark.parametrize("spec", SPECS, ids=[s.get("id", s["kind"]) for s in SPECS])
def test_every_scene_animates_settles_and_keeps_the_wipe_window_clear(spec, settings):
    style = Style(font="ZenKakuGothicNew-Black")
    size = (1920, 1080)
    canvas = motion.Canvas(size, str(fonts.font_path(settings.fonts_dir, style.font)), style)
    seconds = 7.0
    early = motion.frame(canvas, spec, motion.TRANSITION + 0.3, seconds)
    late = motion.frame(canvas, spec, seconds - 0.2, seconds)
    assert early.size == size and early.tobytes() != late.tobytes(), "it moves"
    if spec["kind"] != "timeline":
        settled = motion.settle_time(spec, seconds)
        assert settled < seconds - 1.0, "and then holds still long enough to read"
        assert motion.frame(canvas, spec, settled + 0.1, seconds).tobytes() == late.tobytes()

    px, py, pw, ph = motion.layout(size)["wipe"]
    x0, y0, x1, y1 = motion.layout(size)["content"]
    assert x1 < px and y1 < 1080 * 0.78, "graphics stay clear of the wipe and the telop"
    for img in (early, late):
        window = img.crop((px, py, px + pw, py + ph))
        assert window.getextrema() == ((0, 0), (0, 0), (0, 0)), "nothing is drawn under the footage"
        assert img.getpixel((px - 3, py + ph // 2)) == (255, 255, 255), "the window has a frame"
        right_of_content = img.crop((x1 + 2, y0, px - 8, y1))
        assert max(hi for _, hi in right_of_content.getextrema()) < 90, "text fits its column"


@needs_ffmpeg
def test_an_outside_image_can_be_the_explainer(settings, tmp_path):
    picture = tmp_path / "made_elsewhere.png"
    Image.new("RGB", (800, 800), "#cc3355").save(picture)
    spec = {"kind": "media", "path": str(picture), "t": 3.0, "seconds": 4.0, "caption": "灘中の入試"}
    clip = motion.render_scene(spec, Style(), settings.fonts_dir, (1920, 1080), 4.0,
                               tmp_path / "clip.mp4")
    shot = tmp_path / "shot.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "2", "-i", str(clip), "-frames:v", "1",
                    str(shot)], check=True)
    img = Image.open(shot).convert("RGB")
    px, py, pw, ph = motion.layout((1920, 1080))["wipe"]
    r, g, b = img.getpixel((300, 300))
    assert r > 150 and g < 90, "the picture fills the frame"
    assert min(img.getpixel((px - 3, py + ph // 2))) > 220, "with the wipe's frame on top"
    assert max(img.getpixel((px + pw // 2, py + ph // 2))) < 30
    with pytest.raises(FileNotFoundError):
        motion.render_scene({**spec, "path": "nope.png"}, Style(), settings.fonts_dir,
                            (1920, 1080), 4.0, tmp_path / "x.mp4", root=ROOT)


def test_cli_adds_and_removes_a_hand_made_explainer(db, channel, source, playbook, tmp_path,
                                                    monkeypatch):
    seed_archive(db)
    plan = planner.plan_compilation(db, channel, channel.themes[0], {"show": source}, playbook)
    pid = db.add_production(channel.id, plan["kind"], plan, title="t")
    picture = tmp_path / "chart.png"
    Image.new("RGB", (64, 64), "#336699").save(picture)
    monkeypatch.setenv("KIRINUKI_DB", str(tmp_path / "state.sqlite3"))
    monkeypatch.setenv("KIRINUKI_WORK", str(tmp_path / "work"))
    runner = CliRunner()

    added = runner.invoke(app, ["explain", str(pid), "--media", str(picture), "--segment", "2",
                                "--at", "4", "--seconds", "5", "--caption", "灘中の入試"])
    assert added.exit_code == 0, added.output
    seg = db.production(pid)["plan"]["segments"][1]
    (ex,) = seg["explainers"]
    assert (ex["kind"], ex["t"], ex["seconds"]) == ("media", round(seg["start"] + 4, 2), 5.0)

    missing = runner.invoke(app, ["explain", str(pid), "--media", "nope.png", "--at", "4"])
    assert missing.exit_code == 1 and "does not exist" in missing.output

    removed = runner.invoke(app, ["explain", str(pid), "--remove", "1"])
    assert removed.exit_code == 0, removed.output
    assert not db.production(pid)["plan"]["segments"][1]["explainers"]


def test_utterance_text_is_normalised_for_matching():
    assert explain.normalize("１，２４０ 人中 ４ 位") == "1240人中4位"
    assert explain.numbers_in("200点満点で、198点。偏差値82.5") == {200.0, 198.0, 82.5}
    assert Utterance(0, 1, "x").kind == "speech"
