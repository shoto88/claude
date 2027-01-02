"""Channel factory: turn one source into many clip channels that are different
on purpose.

Every proposed channel has its own angle (what it selects), its own look (font,
colours, thumbnail layout) and its own slot in the week. Combined with the
planner's rule that a moment appears in at most one long video across all of our
channels, the channels complement each other instead of being clones — which is
what viewers subscribe for and what YouTube's reused/mass-produced review asks.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .config import Channel, Schedule, Source, Style, Theme, YouTubeTarget

# (font, telop colour, accent, emphasis, thumbnail layout)
LOOKS: list[tuple[str, str, str, str, str]] = [
    ("ZenKakuGothicNew-Black", "#FFFFFF", "#FFE600", "#FF3B30", "bottom_band"),
    ("DelaGothicOne-Regular", "#FFFFFF", "#00E5FF", "#FF2D95", "top_label_bottom_punch"),
    ("MPLUSRounded1c-ExtraBold", "#FFFFFF", "#7CFF6B", "#FF8A00", "side_stack"),
    ("RocknRollOne-Regular", "#FFF6D6", "#FF5A36", "#2D6BFF", "top_label_bottom_punch"),
    ("MochiyPopOne-Regular", "#FFFFFF", "#FF7BD5", "#6A4CFF", "bottom_band"),
    ("YuseiMagic-Regular", "#FFFFFF", "#FFD23F", "#00A878", "side_stack"),
    ("PottaOne-Regular", "#FFFFFF", "#FFFFFF", "#E60033", "top_label_bottom_punch"),
    ("ReggaeOne-Regular", "#FFF1C1", "#FFB400", "#B5179E", "bottom_band"),
]
PUBLISH_HOURS = [19, 21, 18, 20, 12, 22, 17, 7]

DISCLAIMER = (
    "{source}の非公式ファン切り抜きチャンネルです。\n"
    "出典はすべての動画の概要欄に記載しています。\n"
    "{monetization}\n"
    "権利者の方からのご連絡には速やかに対応します。"
)


@dataclass
class Angle:
    """One way of cutting a source's archive into a channel."""

    key: str
    build: Callable[[Source], dict]
    repeat_for_cast: bool = False


def _theme_shu(source: Source) -> dict:
    topics = source.core_topics[:6]
    return {
        "slug": "shu",
        "name": f"{source.name}の〇〇集【切り抜き】",
        "concept": f"{source.name}の全アーカイブから、同じテーマの場面だけを集めた「〇〇集」シリーズ",
        "formats": ["themed_compilation", "short"],
        "themes": [
            Theme(id=f"topic-{i}", title_core=f"{t}の話が強すぎる集", keywords=[t])
            for i, t in enumerate(topics)
        ],
        "long": (12.0, 20.0),
        "note": "テーマごとに、別々の回の場面を集めています。",
    }


def _cast_focus(source: Source, name: str, slug: str) -> dict:
    return {
        "slug": f"cast-{slug}",
        "name": f"{name}だけ見たい【{source.name}切り抜き】",
        "concept": f"{name}が主役。点数や順位など具体的な数字が出る場面を軸に、人物の物語として見せる",
        "formats": ["themed_compilation", "single_story", "short"],
        "focus_cast": [name],
        "title_style": "narrative",
        "thumb_layout": "top_label_bottom_punch",
        "themes": [
            Theme(id="genius", title_core=f"{name}の天才集", any_cast=[name],
                  keywords=["topic_number"]),
            Theme(id="best", title_core=f"{name}の名場面集", any_cast=[name]),
            Theme(id="laugh", title_core=f"{name}で笑った場面集", any_cast=[name],
                  require_laughter=True),
        ],
        "long": (18.0, 28.0),
        "note": f"{name}の発言・エピソードを中心にまとめています。",
    }


def _most_replayed(source: Source) -> dict:
    return {
        "slug": "replay",
        "name": f"{source.name}のいちばん見られた瞬間【切り抜き】",
        "concept": "リプレイ回数とコメントのタイムスタンプが示す、視聴者が何度も見返した場面だけ",
        "formats": ["themed_compilation", "short"],
        "themes": [
            Theme(id="replay-top", title_core="リプレイ回数が最も多いシーン集",
                  keywords=["replay"]),
            Theme(id="comment-top", title_core="コメント欄で一番引用された場面集",
                  keywords=["comment_pick"]),
        ],
        "auto_themes": False,
        "long": (12.0, 20.0),
        "note": "「最もリプレイされた箇所」とコメントのタイムスタンプを元に選んでいます。",
    }


def _story(source: Source) -> dict:
    return {
        "slug": "story",
        "explainers": True,
        "name": f"{source.name}を1本で【切り抜き】",
        "concept": "長い回から、話の流れが分かる山場だけをチャプター付きの1本にまとめる",
        "formats": ["single_story"],
        "themes": [],
        "long": (12.0, 20.0),
        "note": "初めての方でも流れが分かるように、チャプターを付けています。",
    }


def _genius(source: Source) -> dict:
    words = [t for t in ("神童", "天才", "首席", "理三", "数学", "偏差値") if t in source.core_topics]
    words = words or source.core_topics[:4]
    return {
        "slug": "genius",
        "name": f"{source.name}の天才エピソード【切り抜き】",
        "concept": "学歴・受験・天才エピソードに絞った切り抜き",
        "formats": ["themed_compilation", "single_story"],
        "title_style": "narrative",
        "thumb_layout": "top_label_bottom_punch",
        "themes": [
            Theme(id=f"genius-{i}", title_core=f"{w}エピソードが異次元すぎる集", keywords=[w])
            for i, w in enumerate(words)
        ],
        "long": (18.0, 28.0),
        "note": "受験・学歴の話題だけを集めています。",
    }


def _numbers(source: Source) -> dict:
    return {
        "slug": "numbers",
        "name": f"数字で見る{source.name}【切り抜き】",
        "concept": "点数・順位・偏差値など、具体的な数字が出てくる場面だけ",
        "formats": ["themed_compilation", "short"],
        "themes": [Theme(id="numbers", title_core="出てくる数字がおかしい場面集",
                         keywords=["number"])],
        "auto_themes": False,
        "long": (12.0, 20.0),
        "note": "数字が出てくる場面を集めています。",
    }


def _laugh(source: Source) -> dict:
    return {
        "slug": "laugh",
        "name": f"{source.name}の爆笑シーン【切り抜き】",
        "concept": "笑いが起きた瞬間だけを、オチ→フリの順で見せる",
        "formats": ["themed_compilation", "short"],
        "themes": [Theme(id="laugh-top", title_core="全員が崩れ落ちた瞬間集",
                         keywords=["laugh"], require_laughter=True)],
        "auto_themes": False,
        "long": (12.0, 20.0),
        "note": "笑いが起きた場面を集めています。",
    }


def _shorts(source: Source) -> dict:
    return {
        "slug": "shorts",
        "name": f"1分で{source.name}【切り抜き】",
        "concept": "縦型ショート専門。1本1ネタ、最初の2秒でオチの一言を見せる",
        "formats": ["short"],
        "themes": [],
        "long": (12.0, 20.0),
        "shorts_per_week": 14,
        "long_per_week": 0,
        "note": "1本1ネタのショートです。続きは元動画でどうぞ。",
    }


ANGLES: list[Angle] = [
    Angle("theme_shu", _theme_shu),
    Angle("cast_focus", lambda s: {}, repeat_for_cast=True),
    Angle("most_replayed", _most_replayed),
    Angle("story", _story),
    Angle("genius", _genius),
    Angle("shorts", _shorts),
    Angle("numbers", _numbers),
    Angle("laugh", _laugh),
]


def rank_cast(source: Source, cast_lift: dict[str, float | dict] | None = None) -> list[tuple[str, str]]:
    """Cast ordered by how much their name lifts a clip (research), then by config order.

    `cast_lift` maps a name or alias to its median lift, or to the research stat
    `{"n": …, "median_lift": …}`; with several spellings the best-sampled one counts.
    """
    stats = cast_lift or {}

    def score(member) -> float:
        found = [stats[n] for n in [member.name, *member.aliases] if n in stats]
        if not found:
            return 0.0
        best = max(found, key=lambda s: s.get("n", 1) if isinstance(s, dict) else 1)
        return best["median_lift"] if isinstance(best, dict) else float(best)

    # A name that drags clips below the channel median does not get its own channel.
    ranked = sorted(((i, m) for i, m in enumerate(source.cast) if not 0 < score(m) < 0.9),
                    key=lambda p: (-score(p[1]), p[0]))
    return [(m.name, m.slug or f"m{i + 1}") for i, m in ranked]


def propose_channels(
    source: Source, n: int, cast_lift: dict[str, float | dict] | None = None,
    existing: dict[str, Channel] | None = None,
) -> list[Channel]:
    """Up to n new channels for one source, skipping angles that already exist."""
    existing = existing or {}
    cast = rank_cast(source, cast_lift)
    specs: list[tuple[str, dict]] = []
    cast_iter = iter(cast)
    # Interleave: general angles first, a cast channel after every other one.
    for i, angle in enumerate(a for a in ANGLES if not a.repeat_for_cast):
        specs.append((angle.key, angle.build(source)))
        if i % 2 == 0:
            member = next(cast_iter, None)
            if member:
                specs.append(("cast_focus", _cast_focus(source, *member)))
    specs += [("cast_focus", _cast_focus(source, *member)) for member in cast_iter]

    out: list[Channel] = []
    used_looks = {(c.style.font, c.style.accent_color) for c in existing.values()}
    look_index = 0
    for archetype, spec in specs:
        if len(out) >= n:
            break
        channel_id = f"{source.id}-{spec['slug']}"
        if channel_id in existing:
            continue
        while look_index < len(LOOKS) and (LOOKS[look_index][0], LOOKS[look_index][2]) in used_looks:
            look_index += 1
        font, telop, accent, emphasis, layout = LOOKS[look_index % len(LOOKS)]
        layout = spec.get("thumb_layout", layout)
        slot = len(existing) + len(out)
        look_index += 1
        share = source.permission.revenue_share_to_source
        monetization = "このチャンネルは収益化していません。"
        if source.permission.on_monetization:
            monetization += "（収益化する際は事前に" + source.name + "へ連絡します）"
        elif share:
            monetization += f"（収益化後は収益の{round(share * 100)}%を{source.name}側へ）"
        out.append(Channel(
            id=channel_id,
            name=spec["name"],
            concept=spec["concept"],
            source_ids=[source.id],
            archetype=archetype,
            formats=spec["formats"],
            themes=spec["themes"],
            auto_themes=spec.get("auto_themes", True),
            focus_cast=spec.get("focus_cast", []),
            title_style=spec.get("title_style", "hook_bracket"),
            # Channels that tell a person's story through figures are the ones
            # where a chart or a term card helps a first-time viewer.
            explainers=spec.get("explainers", spec.get("title_style") == "narrative"),
            long_target_minutes=spec["long"],
            style=Style(font=font, telop_color=telop, accent_color=accent,
                        emphasis_color=emphasis, thumb_layout=layout),
            schedule=Schedule(
                long_per_week=spec.get("long_per_week", 3),
                shorts_per_week=spec.get("shorts_per_week", 5),
                publish_hour_jst=PUBLISH_HOURS[slot % len(PUBLISH_HOURS)],
            ),
            youtube=YouTubeTarget(token_file=f"secrets/{channel_id}.token.json"),
            about=f"{spec['concept']}。\n\n"
                  + DISCLAIMER.format(source=source.name, monetization=monetization),
            hashtags=[f"#{source.name}", f"#{source.name}切り抜き"],
            viewer_note=spec["note"],
        ))
    return out


def setup_checklist(channel: Channel, source: Source) -> list[str]:
    """What a human still has to do once per channel (YouTube offers no API for it)."""
    steps = [
        f"YouTubeでチャンネルを作成し、名前を「{channel.name}」にする（ブランドアカウント推奨）",
        f"チャンネルの「概要」に configs/channels/{channel.id}.yaml の about を貼る",
        "電話番号認証を済ませる（カスタムサムネイルと15分超の動画に必要）",
        f"`kirinuki auth {channel.id}` を実行し、そのチャンネルでOAuth認可する",
        f"`kirinuki run {channel.id}` → 出力を確認 → `kirinuki upload {channel.id}`",
    ]
    if source.permission.on_monetization:
        steps.append(f"収益化の前に: {source.permission.on_monetization}"
                     + (f"（{source.permission.contact}）" if source.permission.contact else ""))
    return steps
