"""Explainers: short generated graphics that take over the frame while the
source footage shrinks to a wipe, for the spots where a picture makes the talk
easier to follow (a score against its maximum, where a 偏差値 sits on the curve,
what an exam or school is).

An explainer is a plain dict stored on a plan segment, so it can be reviewed,
removed or written by hand:

    {"kind": "score", "t": 612.4, "seconds": 6.9, "label": "数学",
     "value": 198, "max": 200, "reveal": 2.8, "line": "200点満点で、198点でした。"}

Where the facts come from is deliberately narrow. Numbers are only ever taken
from what was said in the segment. Anything that was *not* said (what 理三 is)
comes from `Source.explain_terms`, a dictionary the operator writes and checks.
The LLM may arrange figures from the transcript into a chart or a timeline, and
whatever it returns is dropped unless every number in it was spoken.
"""

from __future__ import annotations

import json
import math
import re

import httpx

from .config import Channel, Playbook, Source
from .db import DB, Utterance
from .llm import LLM

KINDS = ("score", "deviation", "rank", "term", "compare", "timeline", "media")
REACTIONS = ("laughter", "applause")
PRIORITY = {"score": 0, "rank": 0, "deviation": 1, "compare": 1, "timeline": 1, "media": 1,
            "term": 2}
MIN_SECONDS = 3.5

SUBJECTS = [
    "共通テスト", "共テ", "センター試験", "センター", "東大プレ", "東大模試", "京大模試",
    "駿台全国模試", "全統模試", "二次試験", "模試", "数学", "英語", "国語", "現代文", "古文",
    "物理", "化学", "生物", "地理", "日本史", "世界史", "算数", "理科", "社会", "入試",
]
_NUM = r"\d{1,4}(?:\.\d+)?"
SCORE = re.compile(rf"(\d{{2,4}})点(?:満点)?(?:中|で|の(?:うち)?|なのに|やのに)?[、。]?({_NUM})点")
RANK = re.compile(r"(\d{2,7})人中[、。]?(\d{1,6})位")
DEVIATION = re.compile(r"偏差値(?:は|が|も|で)?[、。]?(\d{2,3}(?:\.\d+)?)")


def normalize(text: str) -> str:
    """Auto-caption text → digits that a regex can read."""
    text = text.translate(str.maketrans("０１２３４５６７８９．，", "0123456789.,"))
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return re.sub(r"(?<=\d)\s+(?=\D)|(?<=\D)\s+(?=\d)", "", text)


def numbers_in(text: str) -> set[float]:
    return {float(x) for x in re.findall(r"\d+(?:\.\d+)?", normalize(text))}


def upper_share(deviation: float) -> float:
    """Share of test-takers at or above a 偏差値, if scores were normally distributed."""
    return 0.5 * math.erfc((deviation - 50) / 10 / math.sqrt(2))


def _subject(texts: list[str]) -> str:
    """The exam or subject being talked about: latest mention wins."""
    for text in reversed(texts):
        found = [(text.rfind(s), -len(s), s) for s in SUBJECTS if s in text]
        if found:
            return max(found)[2]
    return ""


def _match(text: str) -> tuple[dict, int] | None:
    """The first explainable figure in `text` and where its wording ends."""
    hits = []
    if m := SCORE.search(text):
        full, value = float(m.group(1)), float(m.group(2))
        if "満点" in m.group(0) or "点中" in m.group(0):
            if 0 <= value <= full and full >= 10:
                hits.append((m.start(), {"kind": "score", "value": _num(value), "max": _num(full)},
                             m.end()))
    if m := RANK.search(text):
        total, rank = int(m.group(1)), int(m.group(2))
        if 1 <= rank <= total:
            hits.append((m.start(), {"kind": "rank", "rank": rank, "of": total}, m.end()))
    if m := DEVIATION.search(text):
        value = float(m.group(1))
        if 20 <= value <= 100:
            hits.append((m.start(), {"kind": "deviation", "value": _num(value)}, m.end()))
    if not hits:
        return None
    _, spec, end = min(hits, key=lambda h: (PRIORITY[h[1]["kind"]], h[0]))
    return spec, end


def _num(x: float) -> float | int:
    return int(x) if float(x).is_integer() else x


def find(
    utterances: list[Utterance], seg_start: float, seg_end: float, source: Source,
    playbook: Playbook, seen_terms: set[str] | None = None,
) -> list[dict]:
    """Explainers for one segment, in source time, never overlapping, never
    covering the audience reaction (faces matter most at the punchline)."""
    lo, hi = playbook.explainer_seconds
    seen_terms = seen_terms if seen_terms is not None else set()
    events = sorted((u for u in utterances if seg_start - 0.01 <= u.start < seg_end),
                    key=lambda u: u.start)
    speech = [u for u in events if u.kind == "speech" and u.text.strip()]
    reactions = [u.start for u in events if u.kind in REACTIONS]

    def window(i: int, fact_end_index: int) -> tuple[float, float] | None:
        start = max(speech[i].start, seg_start + 0.5)
        # Hold through the line that answers the fact, then give the frame back.
        j = min(fact_end_index + 1, len(speech) - 1)
        end = min(max(speech[j].end, start + lo), start + hi, seg_end - 0.8)
        later = [r for r in reactions if r > start]
        if later:
            end = min(end, later[0] - 0.3)
        return (round(start, 2), round(end, 2)) if end - start >= MIN_SECONDS else None

    candidates: list[dict] = []
    for i, u in enumerate(speech):
        text = normalize(u.text)
        nxt = normalize(speech[i + 1].text) if i + 1 < len(speech) else ""
        hit = _match(text) or (_match(text + nxt) if nxt else None)
        if hit and not (_match(text) is None and _match(nxt)):
            spec, end_pos = hit
            last = i if end_pos <= len(text) else i + 1
            span = window(i, last)
            if span:
                spoken = speech[last]
                inside = (end_pos - (0 if last == i else len(text))) / max(1, len(normalize(spoken.text)))
                reveal = spoken.start + (spoken.end - spoken.start) * min(1.0, inside) - span[0]
                context = [normalize(x.text) for x in speech[max(0, i - 2):last + 1]]
                context[-1] = context[-1][:end_pos if last == i else end_pos - len(text)]
                candidates.append({
                    **spec, "t": span[0], "seconds": round(span[1] - span[0], 2),
                    "label": _subject(context),
                    "reveal": round(max(0.6, min(reveal, span[1] - span[0] - 1.5)), 2),
                    "line": " ".join(x.text.strip() for x in speech[i:last + 1]),
                })
                continue
        for term, note in source.explain_terms.items():
            if term in u.text and term not in seen_terms:
                span = window(i, i)
                if span:
                    candidates.append({
                        "kind": "term", "term": term, "text": note, "t": span[0],
                        "seconds": round(min(span[1] - span[0], max(lo, 6.0)), 2),
                        "line": u.text.strip(),
                    })
                break

    return _select(candidates, seg_end - seg_start, playbook, seen_terms)


def _select(candidates: list[dict], seg_seconds: float, playbook: Playbook,
            seen_terms: set[str]) -> list[dict]:
    budget = seg_seconds * playbook.explainer_max_share
    chosen: list[dict] = []
    used = 0.0
    for c in sorted(candidates, key=lambda c: (PRIORITY[c["kind"]], c["t"])):
        clear = all(c["t"] >= o["t"] + o["seconds"] + playbook.explainer_min_gap
                    or c["t"] + c["seconds"] + playbook.explainer_min_gap <= o["t"]
                    for o in chosen)
        if not clear:
            continue
        if used + c["seconds"] > budget:
            # In a short segment, a shorter explainer beats none, as long as the
            # figure still has time to land and be read.
            room = round(budget - used, 2)
            if room < max(MIN_SECONDS, float(c.get("reveal") or 0) + 2.0):
                continue
            c = {**c, "seconds": room}
        if c["kind"] == "term":
            if c["term"] in seen_terms:
                continue
            seen_terms.add(c["term"])
        chosen.append(c)
        used += c["seconds"]
    return sorted(chosen, key=lambda c: c["t"])


def problems(spec: dict, spoken: str | None = None) -> list[str]:
    """Why a hand-written or LLM-written explainer cannot be used (empty = fine).
    With `spoken`, every number shown must have been said."""
    kind = spec.get("kind")
    out: list[str] = []
    if kind not in KINDS:
        return [f"unknown kind {kind!r}"]
    if not isinstance(spec.get("t"), int | float) or not isinstance(spec.get("seconds"), int | float):
        return ["needs numeric t and seconds"]
    if spec["seconds"] < MIN_SECONDS:
        out.append(f"shorter than {MIN_SECONDS}s")
    shown: list[float] = []
    try:
        if kind == "score":
            shown = [float(spec["value"]), float(spec["max"])]
            if not 0 <= shown[0] <= shown[1]:
                out.append("value must be between 0 and max")
        elif kind == "deviation":
            shown = [float(spec["value"])]
        elif kind == "rank":
            shown = [float(spec["rank"]), float(spec["of"])]
            if not 1 <= shown[0] <= shown[1]:
                out.append("rank must be between 1 and of")
        elif kind == "term":
            if not spec.get("term") or not spec.get("text"):
                out.append("needs term and text")
        elif kind == "compare":
            items = spec["items"]
            if not 2 <= len(items) <= 8:
                out.append("needs 2 to 8 items")
            shown = [float(i["value"]) for i in items]
            if any(not str(i.get("label") or "").strip() for i in items):
                out.append("every item needs a label")
        elif kind == "timeline":
            steps = spec["steps"]
            if not 2 <= len(steps) <= 5:
                out.append("needs 2 to 5 steps")
            if any(not str(s.get("text") or "").strip() for s in steps):
                out.append("every step needs text")
            shown = sorted(n for s in steps for n in
                           numbers_in(f"{s.get('label') or ''} {s.get('text') or ''}"))
        elif kind == "media" and not spec.get("path"):
            out.append("needs path")
    except (KeyError, TypeError, ValueError) as exc:
        return [f"malformed {kind}: {exc}"]
    if spoken is not None and kind != "media":
        said = numbers_in(spoken)
        missing = [_num(n) for n in shown if n not in said]
        if missing:
            out.append(f"numbers not said in the segment: {missing}")
    return out


SUGGEST_SYSTEM = (
    "あなたは切り抜き動画の編集者です。トークの中で、図にすると分かりやすくなる箇所だけを選びます。"
    "使ってよい数字・事実は、渡された発言に出てきたものだけです。発言にない知識は足さないでください。"
    "JSONのみを返してください。"
)


def suggest(llm: LLM, source: Source, speech: list[Utterance], limit: int = 2) -> list[dict]:
    """Ask for charts and timelines built from figures in the transcript."""
    lines = [f"{i}: {u.text.strip()}" for i, u in enumerate(speech)]
    user = (
        f"番組: {source.name}\n発言（番号: 内容）:\n" + "\n".join(lines) + "\n\n"
        f"図解を最大{limit}個。該当がなければ空の配列。種類は2つ:\n"
        '- compare: 複数の人・科目・年の数値を棒で比べる。{"kind":"compare","line":発言番号,'
        '"title":"12字以内","unit":"点","items":[{"label":"8字以内","value":数値,"highlight":true/false}]}\n'
        '- timeline: 人物の経緯を2〜5段で並べる。{"kind":"timeline","line":発言番号,"title":"12字以内",'
        '"steps":[{"label":"時期（6字以内）","text":"出来事（16字以内）"}]}\n'
        "line はその図を出し始める発言の番号。\n"
        '出力形式: {"explainers": []}'
    )
    try:
        out = llm.chat_json(SUGGEST_SYSTEM, user).get("explainers") or []
    except (httpx.HTTPError, json.JSONDecodeError, KeyError, AttributeError):
        return []
    return [x for x in out if isinstance(x, dict)][:limit]


def _place_suggestions(raw: list[dict], speech: list[Utterance], seg_start: float,
                       seg_end: float, reactions: list[float], playbook: Playbook) -> list[dict]:
    lo, hi = playbook.explainer_seconds
    spoken = " ".join(u.text for u in speech)
    placed = []
    for item in raw:
        if item.get("kind") not in ("compare", "timeline"):
            continue
        try:
            u = speech[int(item["line"])]
        except (KeyError, ValueError, TypeError, IndexError):
            continue
        start = max(u.start, seg_start + 0.5)
        end = min(start + hi, seg_end - 0.8)
        later = [r for r in reactions if r > start]
        if later:
            end = min(end, later[0] - 0.3)
        spec = {k: v for k, v in item.items() if k != "line"}
        spec.update(t=round(start, 2), seconds=round(end - start, 2), line=u.text.strip(),
                    by="llm")
        if end - start >= max(MIN_SECONDS, lo) and not problems(spec, spoken):
            placed.append(spec)
    return placed


def attach(db: DB, plan: dict, channel: Channel, sources: dict[str, Source],
           playbook: Playbook, llm: LLM | None = None) -> int:
    """Add explainers to every segment of a long-form plan. Returns how many."""
    if not channel.explainers or plan["kind"] == "short":
        return 0
    seen_terms: set[str] = set()
    count = 0
    for seg in plan["segments"]:
        source = sources[db.video(seg["video_id"])["source_id"]]
        utterances = db.utterances(seg["video_id"], seg["start"], seg["end"])
        found = find(utterances, seg["start"], seg["end"], source, playbook, seen_terms)
        if llm:
            speech = [u for u in utterances if u.kind == "speech" and u.text.strip()]
            reactions = [u.start for u in utterances if u.kind in REACTIONS]
            extra = _place_suggestions(suggest(llm, source, speech), speech, seg["start"],
                                       seg["end"], reactions, playbook)
            found = _select(found + extra, seg["end"] - seg["start"], playbook, set())
        if found:
            seg["explainers"] = found
            count += len(found)
    return count
