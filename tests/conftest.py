from __future__ import annotations

from pathlib import Path

import pytest

from kirinuki.config import (
    CastMember,
    Channel,
    Permission,
    Playbook,
    Settings,
    Source,
    SourceRules,
    Theme,
)
from kirinuki.db import DB, Moment, Utterance

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        root=ROOT, work_dir=tmp_path / "work", db_path=tmp_path / "work" / "state.sqlite3",
        fonts_dir=ROOT / "assets" / "fonts", configs_dir=ROOT / "configs",
    )


@pytest.fixture
def db(tmp_path: Path) -> DB:
    return DB(tmp_path / "state.sqlite3")


@pytest.fixture
def source() -> Source:
    return Source(
        id="show", name="テスト談話室", channels=["@test-show"],
        cast=[CastMember(name="アオ", slug="ao"), CastMember(name="ミドリ", slug="midori")],
        core_topics=["模試", "偏差値", "合格"], off_topics=["カラオケ"],
        permission=Permission(
            status="open_until_monetization", evidence=["概要欄の記載"],
            contact="show@example.com", on_monetization="収益化の前に連絡する",
            revenue_share_to_source=0.5,
        ),
        rules=SourceRules(
            title_suffix="【テスト切り抜き】", forbid_title_patterns=["公式"],
            exclude_video_title_patterns=["メンバー限定"], min_days_after_publish=1,
        ),
    )


@pytest.fixture
def channel() -> Channel:
    return Channel(
        id="show-shu", name="テスト談話室の〇〇集【切り抜き】", concept="テーマ集",
        source_ids=["show"], formats=["themed_compilation", "single_story", "short"],
        themes=[Theme(id="moshi", title_core="模試の感覚がおかしい集", keywords=["模試"],
                      min_moments=3)],
        auto_themes=False, long_target_minutes=(1.0, 3.0), short_target_seconds=(15.0, 55.0),
    )


@pytest.fixture
def playbook() -> Playbook:
    return Playbook(moment_seconds=(8.0, 40.0), cold_open_seconds=(3.0, 7.0))


def talk(bits: list[list[tuple[str, float] | str]], start: float = 1.0) -> list[Utterance]:
    """Build utterances from bits of (text, seconds) lines; "LAUGH" adds a reaction and
    every bit ends with two seconds of dead air."""
    out: list[Utterance] = []
    t = start
    for bit in bits:
        for item in bit:
            if item == "LAUGH":
                out.append(Utterance(t, t + 2.0, "[laughter]", "laughter"))
                t += 2.0
            else:
                text, seconds = item
                out.append(Utterance(t, t + seconds, text, "speech"))
                t += seconds + 0.25
        t += 2.0
    return out


def seed_archive(db: DB, n_videos: int = 4, per_video: int = 3) -> list[Moment]:
    """Videos with moments and matching utterances, without any media files."""
    moments: list[Moment] = []
    for v in range(n_videos):
        vid = f"vid{v}"
        db.upsert_video({"id": vid, "source_id": "show", "channel_ref": "@test-show",
                         "title": f"【第{v + 1}回】模試の話をした", "duration": 600.0,
                         "published_ts": 1_700_000_000 + v * 86400})
        db.set_video(vid, status="indexed", media_path=f"/nonexistent/{vid}.mp4", info={})
        utterances = []
        for k in range(per_video):
            start = 60.0 + k * 150
            utterances += [
                Utterance(start, start + 6, "模試の結果を発表します。"),
                Utterance(start + 6.3, start + 12, f"偏差値は{70 + k}でした。"),
                Utterance(start + 12.3, start + 16, f"それは高すぎる{v}{k}"),
                Utterance(start + 16.2, start + 18.2, "[laughter]", "laughter"),
            ]
            moment = Moment(
                video_id=vid, start=start, end=start + 18.5, peak=start + 16.2,
                score=1.0 + 0.1 * k + 0.01 * v,
                signals={"laughter": 0.4, "number": 0.3}, text="模試の結果 偏差値",
                quote=f"それは高すぎる{v}{k}", tags=["模試", "laugh", "number"],
            )
            moment.id = db.add_moment(moment)
            moments.append(moment)
        db.replace_utterances(vid, utterances)
    return moments
