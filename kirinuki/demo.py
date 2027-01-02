"""Synthetic source material for `kirinuki demo` and the end-to-end test.

Builds a few short two-person talk episodes with Open JTalk speech, laughter
bursts and matching auto-caption style transcripts, so the whole factory can be
exercised offline without touching anyone's footage.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import fonts
from .config import Channel, Schedule, Settings, Style, Theme

DIC = "/var/lib/mecab/dic/open-jtalk/naist-jdic"
VOICE = "/usr/share/hts-voice/nitech-jp-atr503-m001/nitech_jp_atr503_m001.htsvoice"
RATE = 48000
VOICES = {"A": ["-fm", "-1", "-a", "0.55"], "M": ["-fm", "5", "-a", "0.50", "-r", "1.05"]}
NAMES = {"A": "アオ", "M": "ミドリ"}

# (speaker, line) lists; a trailing "LAUGH" adds a reaction, "PAUSE" dead air.
EPISODES: list[dict] = [
    {
        "id": "demo_ep1",
        "title": "【結果発表】模試の点数がおかしかった",
        "color": "#1f3b73",
        "bits": [
            [("A", "どうも、デモ談話室です。今日は先週受けた模試の結果を発表します。"),
             ("M", "ついにこの日が来ましたね。"), "PAUSE"],
            [("A", "まず数学。200点満点で、198点でした。"),
             ("M", "え、ほぼ満点じゃないですか。"),
             ("A", "いや、2点落としたのが悔しくて、昨日は一睡もできなかった。"),
             ("M", "2点で眠れないのは、天才の悩みすぎるでしょ。"), "LAUGH", "PAUSE"],
            [("M", "ちなみに私は、受験票を家に忘れて、会場に入るまでに30分かかりました。"),
             ("A", "それは模試以前の問題やな。"), "PAUSE"],
            [("M", "それで、偏差値はどうだったんですか。"),
             ("A", "偏差値は、82.5。"),
             ("M", "82.5って、体温やったら倒れてますよ。"), "LAUGH", "PAUSE"],
            [("A", "でも英語は本当にだめで、全国で3位やった。"),
             ("M", "それを、だめとは言わないんですよ。"),
             ("A", "1位じゃないと意味がないって、おばあちゃんが言ってた。"),
             ("M", "おばあちゃん、厳しすぎる。"), "LAUGH", "PAUSE"],
            [("A", "というわけで、次回は二次試験の対策を話します。"),
             ("M", "チャンネル登録、よろしくお願いします。")],
        ],
    },
    {
        "id": "demo_ep2",
        "title": "【質問回答】数学の勉強法が参考にならなかった",
        "color": "#5a2d6b",
        "bits": [
            [("A", "今日は、質問が多かった数学の勉強法について話します。"),
             ("M", "これは受験生みんなが知りたいやつですね。"), "PAUSE"],
            [("M", "まず、1日に何時間くらい数学をやってましたか。"),
             ("A", "時間は計ってない。解けるまでやるだけ。"),
             ("M", "一番参考にならない答えが来ました。"), "LAUGH", "PAUSE"],
            [("A", "小学生のときに、高校の数学を全部終わらせたから。"),
             ("M", "小学生で？"),
             ("A", "暇やったから、夏休みの自由研究で微分積分をやった。"),
             ("M", "自由研究の自由が、自由すぎるんですよ。"), "LAUGH", "PAUSE"],
            [("M", "私の自由研究は、アサガオの観察でした。"),
             ("A", "それも立派な研究やと思う。"), "PAUSE"],
            [("M", "じゃあ、苦手な分野はないんですか。"),
             ("A", "図形だけは苦手で、模試でも1問落とした。"),
             ("M", "1問落としただけで、苦手って言わないでください。"),
             ("A", "合格者平均よりは、40点高かったけど。"),
             ("M", "それは自慢なんですよ。"), "LAUGH", "PAUSE"],
            [("A", "次回は英語の話をします。"), ("M", "お楽しみに。")],
        ],
    },
    {
        "id": "demo_ep3",
        "title": "【合格発表】当日の話をしたら予想外だった",
        "color": "#1d5c4a",
        "bits": [
            [("A", "今日は、合格発表の日の話をします。"),
             ("M", "受験の思い出といえば、やっぱりこれですね。"), "PAUSE"],
            [("A", "合格発表の日、自分の番号を探すのに、5秒かからなかった。"),
             ("M", "早いですね。"),
             ("A", "受験番号が1番やったから。"),
             ("M", "出願が早すぎるんですよ。"), "LAUGH", "PAUSE"],
            [("M", "合格した瞬間、どう思いましたか。"),
             ("A", "正直、受かると思ってたから、特に何も。"),
             ("M", "天才は感動もしないんですか。"),
             ("A", "帰りにカラオケには行った。"),
             ("M", "ちゃんと浮かれてるやないですか。"), "LAUGH", "PAUSE"],
            [("A", "ちなみに入学式では、新入生代表の挨拶を頼まれた。"),
             ("M", "首席で合格したってことですか。"),
             ("A", "でも当日、寝坊して行けなかった。"),
             ("M", "受験より、起きるほうが難しいんかい。"), "LAUGH", "PAUSE"],
            [("A", "みなさんは、ちゃんと起きてください。"), ("M", "それではまた次回。")],
        ],
    },
    {
        "id": "demo_ep4",
        "title": "【逆転】偏差値30から受験を始めた友達の話",
        "color": "#7a4a12",
        "bits": [
            [("A", "今日は、偏差値30から受験を始めた友達の話をします。"),
             ("M", "それは気になりますね。"), "PAUSE"],
            [("A", "その友達、最初の模試で、名前を書き忘れて0点やった。"),
             ("M", "偏差値以前の問題ですね。"),
             ("A", "でも次の模試では、名前だけは完璧に書けた。"),
             ("M", "成長の幅が小さすぎる。"), "LAUGH", "PAUSE"],
            [("A", "半年後には、数学の偏差値が70まで上がった。"),
             ("M", "それはすごい。何をしたんですか。"),
             ("A", "毎日、僕が隣で解説した。"),
             ("M", "結局、天才が隣にいただけの話やないですか。"), "LAUGH", "PAUSE"],
            [("M", "その友達は、最終的に合格したんですか。"),
             ("A", "合格した。しかも僕より点数が高かった。"),
             ("M", "弟子に抜かれてるやないですか。"),
             ("A", "だから今は、僕が教わってる。"),
             ("M", "立場が逆転してる。"), "LAUGH", "PAUSE"],
            [("A", "人に教えると、自分も伸びるという話でした。"), ("M", "いい話風に終わった。")],
        ],
    },
]


def available() -> bool:
    return bool(shutil.which("open_jtalk")) and Path(DIC).exists() and Path(VOICE).exists()


def _tts(text: str, args: list[str], out: Path) -> np.ndarray:
    subprocess.run(
        ["open_jtalk", "-x", DIC, "-m", VOICE, *args, "-ow", str(out)],
        input=text, text=True, check=True, capture_output=True,
    )
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == RATE
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    samples = data.astype(np.float32) / 32768.0
    # Open JTalk pads each line with ~0.3 s of silence; trim it so transcript
    # times match the speech the way real captions do.
    loud = np.flatnonzero(np.abs(samples) > 0.02)
    if len(loud):
        pad = RATE // 25
        samples = samples[max(0, loud[0] - pad):loud[-1] + pad]
    return samples


def _laugh(tmp: Path) -> np.ndarray:
    takes = [
        _tts("あっはっはっはっは", ["-fm", str(fm), "-a", a, "-r", r], tmp / f"laugh{i}.wav")
        for i, (fm, a, r) in enumerate([(7, "0.48", "1.3"), (2, "0.52", "1.2"), (-3, "0.56", "1.25")])
    ]
    n = max(len(t) for t in takes) + RATE // 4
    mix = np.zeros(n, dtype=np.float32)
    for i, take in enumerate(takes):
        shift = i * RATE // 10
        mix[shift:shift + len(take)] += take
    return np.clip(mix * 1.5, -1, 1)


def _frame(title: str, color: str, active: str, font_file: str, out: Path) -> Path:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), color)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        shade = int(60 * y / h)
        draw.line((0, y, w, y), fill=tuple(max(0, c - shade) for c in img.getpixel((0, 0))))
    font = fonts.load(font_file, 44)
    draw.rectangle((0, 0, w, 90), fill="#000000")
    draw.text((30, 20), title, font=font, fill="#FFFFFF")
    for key, cx, face in (("A", 400, "#4aa3ff"), ("M", 880, "#5fd38a")):
        talking = active in (key, "LAUGH")
        r = 150 if talking else 120
        ring = "#FFE600" if talking else "#444444"
        draw.ellipse((cx - r - 12, 380 - r - 12, cx + r + 12, 380 + r + 12), fill=ring)
        draw.ellipse((cx - r, 380 - r, cx + r, 380 + r), fill=face)
        eye = 18
        for ex in (-50, 50):
            if active == "LAUGH":
                draw.arc((cx + ex - 26, 340 - 20, cx + ex + 26, 340 + 30), 180, 360,
                         fill="#101010", width=9)
            else:
                draw.ellipse((cx + ex - eye, 340 - eye, cx + ex + eye, 340 + eye), fill="#101010")
        mouth = 46 if talking else 10
        draw.ellipse((cx - 44, 430 - mouth // 2, cx + 44, 430 + mouth // 2), fill="#7a1f1f")
        label = fonts.load(font_file, 48)
        name = NAMES[key]
        draw.text((cx - label.getlength(name) / 2, 570), name, font=label, fill="#FFFFFF")
    img.save(out)
    return out


def build_episode(ep: dict, out_dir: Path, font_file: str) -> dict:
    """Returns {media, transcript, duration, laughs} for one synthetic episode."""
    out_dir.mkdir(parents=True, exist_ok=True)
    media = out_dir / f"{ep['id']}.mp4"
    transcript_path = out_dir / f"{ep['id']}.transcript.json"
    sidecar = out_dir / f"{ep['id']}.demo.json"
    if media.exists() and transcript_path.exists() and sidecar.exists():
        return {"media": media, "transcript": transcript_path, **json.loads(sidecar.read_text())}
    tmp = out_dir / "tmp"
    tmp.mkdir(exist_ok=True)
    laugh = _laugh(tmp)
    audio = [np.zeros(RATE // 2, dtype=np.float32)]
    t = 0.5
    transcript: list[dict] = []
    shots: list[tuple[str, float]] = [("IDLE", 0.5)]
    laughs: list[float] = []
    n = 0
    for bit in ep["bits"]:
        for item in bit:
            if item == "LAUGH":
                audio.append(laugh)
                d = len(laugh) / RATE
                transcript.append({"start": round(t, 2), "end": round(t + d, 2),
                                   "text": "[笑い]"})
                laughs.append(t)
                shots.append(("LAUGH", d))
                t += d
            elif item == "PAUSE":
                d = 1.9
                audio.append(np.zeros(int(RATE * d), dtype=np.float32))
                shots.append(("IDLE", d))
                t += d
            else:
                speaker, text = item
                wav = _tts(text, VOICES[speaker], tmp / f"line{n}.wav")
                n += 1
                d = len(wav) / RATE
                audio.append(wav * 0.8)
                transcript.append({"start": round(t, 2), "end": round(t + d, 2), "text": text})
                shots.append((speaker, d))
                t += d
                gap = 0.28
                audio.append(np.zeros(int(RATE * gap), dtype=np.float32))
                shots.append(("IDLE", gap))
                t += gap
    samples = np.concatenate(audio)
    wav_path = tmp / "audio.wav"
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())

    frames = {k: _frame(ep["title"], ep["color"], k, font_file, tmp / f"f_{k}.png")
              for k in ("A", "M", "LAUGH", "IDLE")}
    listing = tmp / "shots.txt"
    with listing.open("w") as f:
        for key, d in shots:
            f.write(f"file '{frames[key].resolve()}'\nduration {d:.3f}\n")
        f.write(f"file '{frames['IDLE'].resolve()}'\n")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-i", str(wav_path), "-vf", "fps=30,format=yuv420p", "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-shortest",
         str(media)],
        check=True, capture_output=True,
    )
    transcript_path.write_text(json.dumps(transcript, ensure_ascii=False, indent=1))
    shutil.rmtree(tmp)
    facts = {"duration": len(samples) / RATE, "laughs": laughs}
    sidecar.write_text(json.dumps(facts))
    return {"media": media, "transcript": transcript_path, **facts}


def demo_info(index: int, built: dict) -> dict:
    """Give some episodes a replay heatmap or timestamped comments, like real ones."""
    info: dict = {}
    laughs, duration = built["laughs"], built["duration"]
    if index == 1 and len(laughs) >= 2:
        step = duration / 50
        info["heatmap"] = [
            {"start_time": i * step, "end_time": (i + 1) * step,
             "value": 1.0 if abs(i * step - (laughs[1] - 6)) < 8 else 0.15}
            for i in range(50)
        ]
    if index == 0 and len(laughs) >= 2:
        t = int(laughs[1] - 8)
        info["comments"] = [
            {"text": f"{t // 60}:{t % 60:02d} ここ何回見ても笑う", "likes": 420},
            {"text": "2点で眠れないの好き", "likes": 130},
        ]
    return info


def demo_channel() -> Channel:
    return Channel(
        id="demo-moshi",
        name="デモ談話室のおかしい点数【切り抜き】",
        concept="デモ談話室の、点数や偏差値の感覚がおかしい場面だけを集める",
        source_ids=["demo"],
        formats=["themed_compilation", "single_story", "short"],
        themes=[Theme(id="moshi", title_core="模試と偏差値の感覚がおかしい集",
                      keywords=["模試", "偏差値"], min_moments=4)],
        auto_themes=False,
        explainers=True,
        long_target_minutes=(0.6, 2.6),
        short_target_seconds=(15.0, 55.0),
        style=Style(font="ZenKakuGothicNew-Black", thumb_layout="top_label_bottom_punch"),
        schedule=Schedule(long_per_week=2, shorts_per_week=3),
        hashtags=["#デモ談話室"],
        viewer_note="点数の感覚がずれている場面をまとめました。",
    )


def run_demo(settings: Settings, episodes: int = len(EPISODES)) -> dict:
    """Build synthetic episodes and run the whole factory on them."""
    from . import ingest, planner
    from .config import load_playbook, load_sources
    from .db import DB
    from .pipeline import Factory

    sources = load_sources(settings)
    channel = demo_channel()
    # Demo episodes are ~80 s long, so moments are much shorter than in real talk shows.
    playbook = load_playbook(settings).model_copy(
        update={"moment_seconds": (8.0, 40.0), "cold_open_seconds": (3.0, 7.0)})
    factory = Factory(settings, DB(settings.db_path), sources, {channel.id: channel},
                      playbook, llm=None)
    for i, built in enumerate(build_all(settings)[:episodes]):
        ingest.import_local(
            factory.db, settings, sources["demo"], built["media"], video_id=built["id"],
            title=built["title"], transcript=built["transcript"], info=built["info"],
            published_ts=1_780_000_000 + i * 86400,
        )
        factory.process_video(built["id"])
    # One of each format, so the demo shows everything the factory can make.
    pids = []
    compilation = planner.plan_compilation(factory.db, channel, channel.themes[0], sources,
                                           playbook)
    if compilation:
        pids.append(factory.store(channel, compilation))
    pids += factory.plan(channel.id, n_long=1, n_shorts=1)
    metas = [factory.render(pid) for pid in pids]
    return {"factory": factory, "channel": channel, "productions": pids, "metas": metas}


def build_all(settings: Settings, out_dir: Path | None = None) -> list[dict]:
    out_dir = out_dir or settings.work_dir / "demo_source"
    font_file = str(fonts.font_path(settings.fonts_dir, fonts.DEFAULT_FONT))
    results = []
    for i, ep in enumerate(EPISODES):
        built = build_episode(ep, out_dir, font_file)
        built.update(id=ep["id"], title=ep["title"], info=demo_info(i, built))
        results.append(built)
    return results
