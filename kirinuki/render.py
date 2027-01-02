"""ffmpeg rendering: cut, tighten dead air, burn telop, assemble with a cold
open, title card and end card, then package."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from . import fonts, graphics, motion, packaging
from .config import Channel, Playbook, Settings, Source
from .db import DB
from .explain import MIN_SECONDS, problems
from .llm import LLM, proofread_lines
from .policy import Issue, blocking, check_package, check_source, check_video
from .telop import Cue, build_ass, speech_cues

FPS = 30
FRAME = 1 / FPS
AUDIO_RATE = 48000
LANDSCAPE = (1920, 1080)
PORTRAIT = (1080, 1920)
ENCODE = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
    "-r", str(FPS), "-g", str(FPS * 2), "-video_track_timescale", "90000",
    "-c:a", "aac", "-b:a", "160k", "-ar", str(AUDIO_RATE), "-ac", "2",
    "-movflags", "+faststart",
]


class RenderError(RuntimeError):
    pass


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed: {proc.stderr.strip()[-800:]}")
    return proc


def _q(t: float) -> float:
    """Snap to the frame grid so audio and video cuts stay sample-aligned."""
    return round(t * FPS) / FPS


@dataclass
class Piece:
    """One stretch of source footage, possibly with silences removed."""

    media: Path
    start: float
    end: float
    keeps: list[tuple[float, float]] = field(default_factory=list)  # relative to start

    def __post_init__(self) -> None:
        if not self.keeps:
            self.keeps = [(0.0, _q(self.end - self.start))]

    @property
    def duration(self) -> float:
        return sum(b - a for a, b in self.keeps)

    def time_map(self, t_source: float) -> float:
        """Source time → time within this rendered piece."""
        rel = t_source - self.start
        out = 0.0
        for a, b in self.keeps:
            if rel <= a:
                return out
            if rel < b:
                return out + (rel - a)
            out += b - a
        return out


def detect_silences(media: Path, start: float, end: float, noise_db: float = -38,
                    min_silence: float = 1.1) -> list[tuple[float, float]]:
    """Silent stretches, relative to `start`."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
         "-i", str(media), "-vn", "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}",
         "-f", "null", "-"],
        capture_output=True, text=True,
    )
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", proc.stderr)]
    out = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else end - start
        out.append((max(0.0, s), min(end - start, e)))
    return out


def tighten(media: Path, start: float, end: float, pad: float = 0.3) -> Piece:
    """Drop dead air longer than about a second, keeping a breath on each side."""
    total = _q(end - start)
    keeps: list[tuple[float, float]] = []
    cursor = 0.0
    for s, e in detect_silences(media, start, end):
        cut_a, cut_b = _q(s + pad), _q(e - pad)
        if cut_b - cut_a < 0.4:
            continue
        if cut_a - cursor >= 0.2:
            keeps.append((cursor, cut_a))
        cursor = cut_b
    if total - cursor >= 0.2:
        keeps.append((cursor, total))
    return Piece(media, start, end, keeps or [(0.0, total)])


def _select_expr(keeps: list[tuple[float, float]]) -> str:
    # Half a frame earlier, so a frame stamped exactly on a boundary falls on the
    # intended side despite float rounding.
    return "+".join(
        f"gte(t\\,{a - FRAME / 2:.5f})*lt(t\\,{b - FRAME / 2:.5f})" for a, b in keeps
    )


@dataclass
class Insert:
    """An explainer clip shown from `start` to `end` (piece time) while the
    footage plays on in a wipe."""

    clip: Path
    start: float
    end: float


def _wipe_graph(inserts: list[Insert], size: tuple[int, int], sub: str) -> str:
    """[src] → [v]: each explainer clip replaces the frame for its stretch, and
    the footage is scaled and moved on top of it into the wipe window. At the
    first and last instant the footage still covers everything, so the graphic
    is uncovered as the footage shrinks and covered again as it grows back."""
    w, h = size
    px, py, pw, ph = motion.layout(size)["wipe"]
    d = motion.TRANSITION
    ramps = "+".join(
        f"clip(min((t-{i.start:.3f})/{d}\\,({i.end:.3f}-t)/{d})\\,0\\,1)" for i in inserts)
    # Smoothstep of how far the footage is into the wipe: 0 full frame, 1 in the window.
    k = f"(st(0\\,{ramps})*ld(0)*(3-2*ld(0)))"
    graph = "[src]split[base][pipsrc];"
    last = "base"
    for n, ins in enumerate(inserts):
        graph += (
            f"[{n + 1}:v]setpts=PTS-STARTPTS+{ins.start:.3f}/TB[ex{n}];"
            f"[{last}][ex{n}]overlay=eof_action=pass:"
            f"enable='between(t\\,{ins.start:.3f}\\,{ins.end:.3f})'[b{n}];"
        )
        last = f"b{n}"
    graph += (
        f"[pipsrc]scale=w='trunc(({w}-{w - pw}*{k})/2)*2':h='trunc(({h}-{h - ph}*{k})/2)*2'"
        ":eval=frame[pip];"
        f"[{last}][pip]overlay=x='{px}*{k}':y='{py}*{k}':eval=frame,setsar=1{sub}[v];"
    )
    return graph


def _escape_filter_path(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def encode_piece(piece: Piece, ass_text: str | None, out: Path, fonts_dir: Path,
                 vertical: bool = False, inserts: list[Insert] | None = None) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    w, h = PORTRAIT if vertical else LANDSCAPE
    full = len(piece.keeps) == 1 and piece.keeps[0][0] == 0
    v = [f"fps={FPS}"]
    a = [f"aresample={AUDIO_RATE}", f"asetnsamples=n={AUDIO_RATE // FPS}:p=1"]
    if not full:
        expr = _select_expr(piece.keeps)
        v += [f"select='{expr}'", f"setpts=N/{FPS}/TB"]
        a += [f"aselect='{expr}'", "asetpts=N/SR/TB"]
    a += ["loudnorm=I=-14:TP=-1.5:LRA=11", f"aresample={AUDIO_RATE}"]

    sub = ""
    if ass_text:
        ass_path = out.with_suffix(".ass")
        ass_path.write_text(ass_text)
        sub = (f",subtitles=f='{_escape_filter_path(ass_path)}'"
               f":fontsdir='{_escape_filter_path(fonts_dir)}'")
    if vertical:
        graph = (
            f"[0:v]{','.join(v)},split[bgsrc][fgsrc];"
            f"[bgsrc]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
            "gblur=sigma=28,eq=brightness=-0.22[bg];"
            f"[fgsrc]scale={w}:-2[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1{sub}[v];"
        )
    else:
        fitted = (f"[0:v]{','.join(v)},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        graph = (f"{fitted}[src];" + _wipe_graph(inserts, (w, h), sub) if inserts
                 else f"{fitted}{sub}[v];")
    graph += f"[0:a]{','.join(a)}[a]"
    src_len = piece.keeps[-1][1]
    extra = [arg for ins in (inserts or []) if not vertical for arg in ("-i", str(ins.clip))]
    _run([
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{piece.start:.3f}", "-t", f"{src_len + FRAME:.3f}", "-i", str(piece.media),
        *extra, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-t", f"{piece.duration:.3f}", *ENCODE, str(out),
    ])
    return out


def encode_card(image: Path, seconds: float, out: Path) -> Path:
    _run([
        "ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS),
        "-t", f"{seconds:.3f}", "-i", str(image),
        "-f", "lavfi", "-t", f"{seconds:.3f}", "-i",
        f"anullsrc=r={AUDIO_RATE}:cl=stereo",
        "-vf", "format=yuv420p,setsar=1", "-shortest", *ENCODE, str(out),
    ])
    return out


def concat(parts: list[Path], out: Path) -> Path:
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
          "-c", "copy", "-movflags", "+faststart", str(out)])
    return out


def probe(path: Path) -> dict:
    proc = _run(["ffprobe", "-v", "error", "-show_entries",
                 "stream=codec_type,duration,width,height:format=duration",
                 "-of", "json", str(path)])
    return json.loads(proc.stdout)


def render_production(
    db: DB, settings: Settings, channel: Channel, sources: dict[str, Source],
    playbook: Playbook, pid: int, llm: LLM | None = None, tighten_silence: bool = True,
) -> dict:
    """Render one planned production and write video, thumbnail and meta.json."""
    prod = db.production(pid)
    plan = prod["plan"]
    vertical = plan["kind"] == "short"
    size = PORTRAIT if vertical else LANDSCAPE
    out_dir = settings.work_dir / "out" / channel.id / f"{pid:05d}"
    tmp = out_dir / "parts"
    tmp.mkdir(parents=True, exist_ok=True)
    style = channel.style
    font_file = fonts.font_path(settings.fonts_dir, style.font)
    family = fonts.family_name(str(font_file))

    issues = []
    for sid in {db.video(s["video_id"])["source_id"] for s in plan["segments"]}:
        issues += check_source(sources[sid], channel)
    for seg in plan["segments"]:
        video = db.video(seg["video_id"])
        issues += check_video(sources[video["source_id"]], video)
    if blocking(issues):
        db.set_production(pid, status="blocked", error="; ".join(map(str, blocking(issues))))
        raise RenderError("; ".join(map(str, blocking(issues))))

    copy = packaging.make_copy(db, plan, channel, sources, playbook, llm)
    terms = sorted({t for sid in channel.source_ids for t in sources[sid].core_topics}
                   | set(playbook.brand_terms))
    glossary = sorted({w for sid in channel.source_ids for w in sources[sid].glossary()})

    def utterances_for(video_id: str, start: float, end: float):
        items = db.utterances(video_id, start, end)
        if llm:
            speech = [u for u in items if u.kind == "speech"]
            fixed = proofread_lines(llm, glossary, [u.text for u in speech])
            for u, text in zip(speech, fixed, strict=True):
                u.text = text
        return items

    parts: list[Path] = []
    timeline: list[dict] = []
    offset = 0.0

    def add(path: Path, duration: float, role: str, label: str = "", chapters=None) -> None:
        nonlocal offset
        parts.append(path)
        timeline.append({"offset": round(offset, 2), "duration": round(duration, 2),
                         "role": role, "label": label, "chapters": chapters})
        offset += duration

    hero_video = db.video(plan["thumb"]["video_id"])
    hero_media = Path(hero_video["media_path"])
    frame = graphics.best_frame(hero_media, plan["thumb"]["t"], tmp / "frames")

    co = plan.get("cold_open")
    if co and not vertical:
        media = Path(db.video(co["video_id"])["media_path"])
        piece = Piece(media, co["start"], co["end"])
        cues = speech_cues(utterances_for(co["video_id"], co["start"], co["end"]),
                           0, co["start"], co["end"], piece.time_map)
        cues.append(Cue(0, piece.duration, "▶ このあとのハイライト", "Teaser"))
        ass = build_ass(cues, style, family, *size, emphasis_terms=terms)
        add(encode_piece(piece, ass, tmp / "00_cold_open.mp4", settings.fonts_dir),
            piece.duration, "cold_open", "ハイライト")
        card_lines = [(packaging.strip_brackets(copy["title"]), "main")]
        if plan["kind"] == "themed_compilation":
            card_lines.append((f"全{len(plan['segments'])}シーン", "sub"))
        card = graphics.make_card(size, card_lines, style, settings.fonts_dir,
                                  tmp / "card_title.png", background=frame)
        add(encode_card(card, 1.8, tmp / "01_title.mp4"), 1.8, "card")

    total_segments = len(plan["segments"])
    explained: list[dict] = []
    for i, seg in enumerate(plan["segments"]):
        video = db.video(seg["video_id"])
        media = Path(video["media_path"])
        piece = (tighten(media, seg["start"], seg["end"]) if tighten_silence
                 else Piece(media, seg["start"], seg["end"]))
        cues = speech_cues(utterances_for(seg["video_id"], seg["start"], seg["end"]),
                           0, seg["start"], seg["end"], piece.time_map)
        if vertical:
            head = copy["hook"] or seg.get("label") or ""
            if head:
                cues.append(Cue(0, piece.duration, head, "Header"))
            cues.append(Cue(0, piece.duration, f"元動画: {(video['title'] or '')[:26]}", "Label"))
        else:
            if style.show_source_label:
                cues.append(Cue(0, piece.duration, f"元動画: {(video['title'] or '')[:34]}",
                                "Label"))
            if plan["kind"] == "themed_compilation":
                cues.append(Cue(0, piece.duration, f"{i + 1} / {total_segments}", "Counter"))
        ass = build_ass(cues, style, family, *size, emphasis_terms=terms, vertical=vertical)
        inserts: list[Insert] = []
        for k, spec in enumerate([] if vertical else seg.get("explainers") or []):
            a = _q(piece.time_map(spec["t"]))
            b = _q(min(piece.time_map(spec["t"] + spec["seconds"]), piece.duration - 0.5))
            clash = problems(spec)
            if clash or b - a < MIN_SECONDS or (inserts and a < inserts[-1].end + 1.0):
                issues.append(Issue("warn", "explainer_skipped",
                                    f"{spec.get('kind')} at {spec.get('t')}: "
                                    f"{'; '.join(clash) or 'too short or overlapping'}"))
                continue
            try:
                clip = motion.render_scene(spec, style, settings.fonts_dir, size, b - a,
                                           tmp / f"{i + 2:02d}_ex{k}.mp4", root=settings.root)
            except (FileNotFoundError, RuntimeError) as exc:
                issues.append(Issue("warn", "explainer_skipped", str(exc)))
                continue
            inserts.append(Insert(clip, a, b))
            explained.append({"kind": spec["kind"], "offset": round(offset + a, 2),
                              "duration": round(b - a, 2)})
        path = encode_piece(piece, ass, tmp / f"{i + 2:02d}_seg.mp4", settings.fonts_dir,
                            vertical=vertical, inserts=inserts)
        chapters = None
        if seg.get("chapters"):
            chapters = [{"t": round(piece.time_map(seg["start"] + c["t"]), 1),
                         "label": c["label"]} for c in seg["chapters"]]
        add(path, piece.duration, "segment", seg.get("label") or "", chapters)

    if not vertical:
        source_names = "・".join(dict.fromkeys(
            sources[db.video(s["video_id"])["source_id"]].name for s in plan["segments"]))
        end = graphics.make_card(
            size,
            [("ご視聴ありがとうございました", "sub"),
             (f"本家「{source_names}」もぜひ", "main"),
             ("元動画のリンクは概要欄にあります", "small")],
            style, settings.fonts_dir, tmp / "card_end.png", background=frame)
        add(encode_card(end, 4.0, tmp / "99_end.mp4"), 4.0, "end")

    video_path = concat(parts, out_dir / "video.mp4")
    thumb_path = graphics.make_thumbnail(frame, copy["thumb_main"], copy["thumb_top"], style,
                                         settings.fonts_dir, out_dir / "thumbnail.jpg")

    transformations = ["telop"]
    if co and not vertical:
        transformations.append("cold_open_teaser")
    if plan["kind"] == "themed_compilation":
        transformations.append("thematic_reordering")
    if vertical:
        transformations.append("vertical_reframe")
    if tighten_silence:
        transformations.append("pacing_edit")
    if explained:
        transformations.append("explainer_graphics")
    if packaging.build_chapters(timeline):
        transformations.append("chapters")

    meta = {
        "production_id": pid,
        "channel_id": channel.id,
        "kind": plan["kind"],
        "title": copy["title"],
        "description": packaging.build_description(db, plan, channel, sources, timeline),
        "tags": packaging.build_tags(db, plan, channel, sources),
        "thumb_text": {"top": copy["thumb_top"], "main": copy["thumb_main"]},
        "segments": [
            {"video_id": s["video_id"], "source_id": db.video(s["video_id"])["source_id"],
             "start": s["start"], "end": s["end"],
             "url": packaging.source_url(s["video_id"], s["start"])}
            for s in plan["segments"]
        ],
        "timeline": timeline,
        "explainers": explained,
        "duration": round(offset, 2),
        "transformations": transformations,
        "video": str(video_path),
        "thumbnail": str(thumb_path),
    }
    package_issues = check_package(sources, channel, meta, playbook)
    meta["issues"] = [str(i) for i in issues + package_issues]
    meta_path = out_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    status = "blocked" if blocking(package_issues) else "rendered"
    db.set_production(
        pid, status=status, title=copy["title"], video_path=str(video_path),
        thumb_path=str(thumb_path), meta_path=str(meta_path),
        error="; ".join(map(str, blocking(package_issues))) or None,
    )
    return meta


def frame_at(video: Path, t: float, out: Path) -> Image.Image | None:
    path = graphics.grab_frame(video, t, out)
    return Image.open(path) if path else None
