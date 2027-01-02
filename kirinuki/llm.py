"""Optional LLM layer (any OpenAI-compatible chat endpoint).

The factory works without it: selection falls back to signals and packaging to
templates. With it, moments get summaries, theme tags, a quality score and
safety flags; titles follow the playbook; auto-caption errors in telops are
fixed against the source's glossary.
"""

from __future__ import annotations

import json
import re

import httpx

from .config import Channel, Playbook, Settings, Source
from .db import Moment

FLAG_CHOICES = ["private_info", "defamation", "sensitive", "third_party_content",
                "needs_context", "sponsor_read"]
BLOCKING_FLAGS = {"private_info", "defamation", "third_party_content", "sponsor_read"}


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 120):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings: Settings) -> LLM | None:
        if not (settings.llm_api_key and settings.llm_model):
            return None
        return cls(settings.llm_base_url or "https://api.openai.com/v1",
                   settings.llm_api_key, settings.llm_model)

    def chat_json(self, system: str, user: str) -> dict:
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return _loads(content)


def _loads(content: str) -> dict:
    content = content.strip()
    match = re.search(r"\{.*\}", content, re.S)
    return json.loads(match.group(0) if match else content)


def _source_brief(source: Source) -> str:
    cast = "、".join(
        m.name + (f"（{m.note}）" if m.note else "") for m in source.cast
    )
    return (
        f"チャンネル: {source.name}\n出演者: {cast}\n"
        f"視聴者が求める中心的な話題: {'、'.join(source.core_topics)}\n"
        f"伸びにくい話題: {'、'.join(source.off_topics)}"
    )


def enrich_moments(llm: LLM, source: Source, moments: list[Moment], batch: int = 10) -> None:
    """Fill summary / quote / tags / quality / flags in place."""
    system = (
        "あなたはYouTube切り抜きチャンネルの編集長です。文字起こし（自動字幕なので誤字あり）"
        "から、切り抜きとして成立する場面かを判定します。JSONのみを返してください。"
    )
    for i in range(0, len(moments), batch):
        chunk = moments[i:i + batch]
        items = [{"i": j, "text": m.text[:900], "seconds": round(m.duration)}
                 for j, m in enumerate(chunk)]
        user = (
            f"{_source_brief(source)}\n\n各場面について次を返してください。\n"
            "- summary: 何が起きたかを30字以内で（固有名詞は正しい表記に直す）\n"
            "- quote: サムネやタイトルの引きになる一言（12字以内、原文ベース、なければ空文字）\n"
            "- tags: この場面を「〇〇集」に入れるならのテーマを2〜4個（例: 一橋いじり、天才エピソード、"
            "言い過ぎ、名ツッコミ。人物名は含めない）\n"
            "- cast: 主役の出演者名（上の出演者リストの表記で）\n"
            "- quality: 初見の人が単体で見て面白い/すごいと感じる度合い 0〜10\n"
            f"- flags: 該当するものだけ {FLAG_CHOICES}（一般人の個人情報、名誉毀損の恐れ、"
            "センシティブ、第三者の著作物の上映・歌唱、前後の文脈がないと誤解を生む、企業案件の読み上げ）\n\n"
            f'出力形式: {{"moments": [{{"i": 0, "summary": "", "quote": "", "tags": [], '
            f'"cast": [], "quality": 0, "flags": []}}]}}\n\n'
            f"場面: {json.dumps(items, ensure_ascii=False)}"
        )
        try:
            result = llm.chat_json(system, user)
        except (httpx.HTTPError, json.JSONDecodeError, KeyError):
            continue
        for row in result.get("moments", []):
            j = row.get("i")
            if not isinstance(j, int) or not 0 <= j < len(chunk):
                continue
            m = chunk[j]
            m.summary = (row.get("summary") or "")[:60] or m.summary
            quote = (row.get("quote") or "").strip()
            if quote:
                m.quote = quote[:20]
            m.tags = sorted(set(m.tags) | {str(t)[:20] for t in row.get("tags") or []})
            known = {c.name for c in source.cast}
            names = [c for c in row.get("cast") or [] if c in known]
            if names:
                m.cast_names = names
            m.flags = [f for f in row.get("flags") or [] if f in FLAG_CHOICES]
            try:
                m.llm_quality = max(0.0, min(10.0, float(row.get("quality"))))
            except (TypeError, ValueError):
                m.llm_quality = None


def effective_score(m: Moment) -> float:
    """Signal score re-weighted by editorial quality when an LLM has judged it."""
    if set(m.flags) & BLOCKING_FLAGS:
        return 0.0
    score = m.score
    if m.llm_quality is not None:
        score *= 0.4 + m.llm_quality / 10 * 1.2
    if "needs_context" in m.flags:
        score *= 0.6
    return score


def write_title(
    llm: LLM, source: Source, channel: Channel, playbook: Playbook, kind: str,
    draft_title: str, moments: list[Moment], theme_title: str | None = None,
    narrative: bool = False,
) -> dict | None:
    """Returns {title_core, hook, thumb_top, thumb_main} or None on failure."""
    lo, hi = playbook.title_core_chars
    system = (
        "あなたは切り抜きチャンネルのタイトル・サムネ文言の担当です。誇張や事実と異なる表現、"
        "出演者の意図を歪める表現は禁止です。JSONのみを返してください。"
    )
    lines = [f"- {m.summary or m.text[:80]}（引き: {m.quote or 'なし'}）" for m in moments[:14]]
    user = (
        f"{_source_brief(source)}\n自チャンネルのコンセプト: {channel.concept}\n"
        f"動画の種類: {kind}" + (f"（シリーズ名: {theme_title}）" if theme_title else "") + "\n"
        f"下書きタイトル: {draft_title}\n含まれる場面:\n" + "\n".join(lines) + "\n\n"
        "ルール（伸びている切り抜きの分析結果）:\n"
        f"1. title_core は{lo}〜{hi}字が目安。疑問形にしない。内容が一目で分かる具体語を使う。\n"
        "2. 数字（点数・順位・人数）や学校名など具体的な固有名詞があれば必ず入れる。\n"
        + ("3. hook はタイトル冒頭に置く1文（28字以内）。「誰が・何の試験で・何点/何位」を"
           "実際に出た数字で書く。【】は使わない。\n" if narrative else
           "3. hook は冒頭の【】に入れる8字以内の引き（実際に出た発言や称号）。\n") +
        "4. thumb_main はサムネ下部の大文字（10字以内、数字優先）。thumb_top は上部の補足（14字以内）。\n"
        "5. シリーズもの（〇〇集）は title_core の末尾を「集」で終える。\n\n"
        '出力形式: {"title_core": "", "hook": "", "thumb_top": "", "thumb_main": ""}'
    )
    try:
        out = llm.chat_json(system, user)
    except (httpx.HTTPError, json.JSONDecodeError, KeyError):
        return None
    if not out.get("title_core"):
        return None
    return {k: str(out.get(k) or "").strip() for k in
            ("title_core", "hook", "thumb_top", "thumb_main")}


def proofread_lines(llm: LLM, glossary: list[str], lines: list[str], batch: int = 60) -> list[str]:
    """Fix auto-caption mistakes without changing meaning or line count."""
    system = (
        "自動字幕の誤変換を直す校正者です。意味や語順は変えず、誤字・固有名詞・句読点だけを直します。"
        "行数は必ず入力と同じにしてください。JSONのみを返してください。"
    )
    fixed: list[str] = []
    for i in range(0, len(lines), batch):
        chunk = lines[i:i + batch]
        user = (
            f"固有名詞リスト: {'、'.join(glossary)}\n"
            f'出力形式: {{"lines": ["..."]}}\n入力: {json.dumps(chunk, ensure_ascii=False)}'
        )
        try:
            out = llm.chat_json(system, user).get("lines")
        except (httpx.HTTPError, json.JSONDecodeError, KeyError):
            out = None
        if not isinstance(out, list) or len(out) != len(chunk):
            out = chunk
        fixed.extend(str(x) for x in out)
    return fixed


def suggest_themes(llm: LLM, source: Source, channel: Channel, tag_counts: dict[str, int],
                   existing: list[str]) -> list[dict]:
    """Propose '〇〇集' series from the tags found across the archive."""
    system = "切り抜きチャンネルの企画担当です。JSONのみを返してください。"
    user = (
        f"{_source_brief(source)}\n自チャンネルのコンセプト: {channel.concept}\n"
        f"既にあるシリーズ: {'、'.join(existing) or 'なし'}\n"
        f"アーカイブ全体の場面タグと件数: {json.dumps(tag_counts, ensure_ascii=False)}\n\n"
        "このチャンネルのコンセプトに合い、6場面以上集まりそうな「〇〇集」シリーズを最大6個提案してください。"
        "title_core は「【人物】＋特徴＋集」のように具体的に。tags は上のタグから選ぶ。\n"
        '出力形式: {"themes": [{"id": "ascii-slug", "title_core": "", "tags": [], "cast": []}]}'
    )
    try:
        return llm.chat_json(system, user).get("themes") or []
    except (httpx.HTTPError, json.JSONDecodeError, KeyError):
        return []
