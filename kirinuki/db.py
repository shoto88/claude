"""SQLite state. One file holds the source archive index (videos, utterances,
moments) and everything we have produced, so reruns are idempotent and a moment
is never published twice across our channels."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_videos (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    channel_ref TEXT,
    title TEXT,
    duration REAL,
    published_ts REAL,
    view_count INTEGER,
    status TEXT NOT NULL DEFAULT 'discovered',
    media_path TEXT,
    info_json TEXT,
    error TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS utterances (
    video_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    text TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'speech',
    PRIMARY KEY (video_id, idx)
);
CREATE TABLE IF NOT EXISTS moments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    peak REAL NOT NULL,
    score REAL NOT NULL,
    signals TEXT NOT NULL,
    text TEXT NOT NULL,
    quote TEXT,
    summary TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    cast_names TEXT NOT NULL DEFAULT '[]',
    flags TEXT NOT NULL DEFAULT '[]',
    llm_quality REAL
);
CREATE INDEX IF NOT EXISTS moments_video ON moments(video_id);
CREATE TABLE IF NOT EXISTS productions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    theme_id TEXT,
    part INTEGER,
    title TEXT,
    status TEXT NOT NULL DEFAULT 'planned',
    plan TEXT NOT NULL,
    video_path TEXT,
    thumb_path TEXT,
    meta_path TEXT,
    youtube_id TEXT,
    publish_at REAL,
    created_at REAL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS moment_uses (
    moment_id INTEGER NOT NULL,
    production_id INTEGER NOT NULL,
    channel_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (moment_id, production_id)
);
CREATE TABLE IF NOT EXISTS metrics (
    youtube_id TEXT NOT NULL,
    day TEXT NOT NULL,
    views INTEGER,
    likes INTEGER,
    comments INTEGER,
    PRIMARY KEY (youtube_id, day)
);
CREATE TABLE IF NOT EXISTS quota (
    day TEXT NOT NULL,
    project TEXT NOT NULL,
    units INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, project)
);
"""


@dataclass
class Utterance:
    start: float
    end: float
    text: str
    kind: str = "speech"  # speech | laughter | applause | music


@dataclass
class Moment:
    video_id: str
    start: float
    end: float
    peak: float
    score: float
    signals: dict[str, float]
    text: str
    quote: str | None = None
    summary: str | None = None
    tags: list[str] = field(default_factory=list)
    cast_names: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    llm_quality: float | None = None
    id: int | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # -- source videos -----------------------------------------------------
    def upsert_video(self, video: dict) -> bool:
        """Insert a discovered video. Returns True when it is new."""
        cur = self.conn.execute("SELECT id FROM source_videos WHERE id=?", (video["id"],))
        exists = cur.fetchone() is not None
        if exists:
            self.conn.execute(
                "UPDATE source_videos SET view_count=COALESCE(?, view_count), "
                "title=COALESCE(?, title), updated_at=? WHERE id=?",
                (video.get("view_count"), video.get("title"), time.time(), video["id"]),
            )
        else:
            self.conn.execute(
                "INSERT INTO source_videos (id, source_id, channel_ref, title, duration, "
                "published_ts, view_count, status, media_path, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    video["id"], video["source_id"], video.get("channel_ref"), video.get("title"),
                    video.get("duration"), video.get("published_ts"), video.get("view_count"),
                    video.get("status", "discovered"), video.get("media_path"), time.time(),
                ),
            )
        self.conn.commit()
        return not exists

    def set_video(self, video_id: str, **fields) -> None:
        if "info" in fields:
            fields["info_json"] = json.dumps(fields.pop("info"), ensure_ascii=False)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE source_videos SET {cols} WHERE id=?", (*fields.values(), video_id))
        self.conn.commit()

    def video(self, video_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM source_videos WHERE id=?", (video_id,)).fetchone()
        return _video(row) if row else None

    def videos(self, source_id: str | None = None, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM source_videos WHERE 1=1", []
        if source_id:
            sql += " AND source_id=?"
            args.append(source_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY COALESCE(published_ts, 0) DESC"
        return [_video(r) for r in self.conn.execute(sql, args)]

    # -- utterances --------------------------------------------------------
    def replace_utterances(self, video_id: str, utterances: Iterable[Utterance]) -> None:
        self.conn.execute("DELETE FROM utterances WHERE video_id=?", (video_id,))
        self.conn.executemany(
            "INSERT INTO utterances (video_id, idx, start, end, text, kind) VALUES (?,?,?,?,?,?)",
            [(video_id, i, u.start, u.end, u.text, u.kind) for i, u in enumerate(utterances)],
        )
        self.conn.commit()

    def utterances(self, video_id: str, start: float = 0, end: float = 1e12) -> list[Utterance]:
        rows = self.conn.execute(
            "SELECT start, end, text, kind FROM utterances "
            "WHERE video_id=? AND end>? AND start<? ORDER BY idx",
            (video_id, start, end),
        )
        return [Utterance(r["start"], r["end"], r["text"], r["kind"]) for r in rows]

    # -- moments -----------------------------------------------------------
    def replace_moments(self, video_id: str, moments: Iterable[Moment]) -> None:
        used = {
            r[0]
            for r in self.conn.execute(
                "SELECT m.id FROM moments m JOIN moment_uses u ON u.moment_id=m.id "
                "WHERE m.video_id=?",
                (video_id,),
            )
        }
        if used:
            # Published moments are history; keep them and only add new ones.
            self.conn.execute(
                f"DELETE FROM moments WHERE video_id=? AND id NOT IN ({','.join('?' * len(used))})",
                (video_id, *used),
            )
        else:
            self.conn.execute("DELETE FROM moments WHERE video_id=?", (video_id,))
        kept = self.moments(video_ids=[video_id])
        for m in moments:
            if any(_overlap(m, k) > 0.5 for k in kept):
                continue
            self.add_moment(m)
        self.conn.commit()

    def add_moment(self, m: Moment) -> int:
        cur = self.conn.execute(
            "INSERT INTO moments (video_id, start, end, peak, score, signals, text, quote, "
            "summary, tags, cast_names, flags, llm_quality) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                m.video_id, m.start, m.end, m.peak, m.score,
                json.dumps(m.signals), m.text, m.quote, m.summary,
                json.dumps(m.tags, ensure_ascii=False),
                json.dumps(m.cast_names, ensure_ascii=False),
                json.dumps(m.flags, ensure_ascii=False), m.llm_quality,
            ),
        )
        m.id = cur.lastrowid
        return m.id

    def update_moment(self, m: Moment) -> None:
        self.conn.execute(
            "UPDATE moments SET quote=?, summary=?, tags=?, cast_names=?, flags=?, llm_quality=?, "
            "score=? WHERE id=?",
            (
                m.quote, m.summary, json.dumps(m.tags, ensure_ascii=False),
                json.dumps(m.cast_names, ensure_ascii=False),
                json.dumps(m.flags, ensure_ascii=False), m.llm_quality, m.score, m.id,
            ),
        )
        self.conn.commit()

    def moments(
        self, video_ids: list[str] | None = None, source_ids: list[str] | None = None
    ) -> list[Moment]:
        sql = "SELECT m.* FROM moments m JOIN source_videos v ON v.id=m.video_id WHERE 1=1"
        args: list = []
        if video_ids is not None:
            sql += f" AND m.video_id IN ({','.join('?' * len(video_ids))})"
            args += video_ids
        if source_ids is not None:
            sql += f" AND v.source_id IN ({','.join('?' * len(source_ids))})"
            args += source_ids
        sql += " ORDER BY m.score DESC"
        return [_moment(r) for r in self.conn.execute(sql, args)]

    def moment_use_counts(self) -> dict[int, int]:
        rows = self.conn.execute("SELECT moment_id, COUNT(*) c FROM moment_uses GROUP BY moment_id")
        return {r["moment_id"]: r["c"] for r in rows}

    def moments_used_by(self, channel_id: str, kind: str | None = None) -> set[int]:
        sql, args = "SELECT moment_id FROM moment_uses WHERE channel_id=?", [channel_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        return {r[0] for r in self.conn.execute(sql, args)}

    # -- productions -------------------------------------------------------
    def add_production(self, channel_id: str, kind: str, plan: dict, title: str,
                       theme_id: str | None = None, part: int | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO productions (channel_id, kind, theme_id, part, title, plan, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (channel_id, kind, theme_id, part, title,
             json.dumps(plan, ensure_ascii=False), time.time()),
        )
        pid = cur.lastrowid
        self.conn.executemany(
            "INSERT OR IGNORE INTO moment_uses (moment_id, production_id, channel_id, kind) "
            "VALUES (?,?,?,?)",
            [(mid, pid, channel_id, kind) for mid in plan.get("moment_ids", [])],
        )
        self.conn.commit()
        return pid

    def set_production(self, pid: int, **fields) -> None:
        if "plan" in fields:
            fields["plan"] = json.dumps(fields["plan"], ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE productions SET {cols} WHERE id=?", (*fields.values(), pid))
        self.conn.commit()

    def drop_production(self, pid: int) -> None:
        self.conn.execute("DELETE FROM moment_uses WHERE production_id=?", (pid,))
        self.conn.execute("DELETE FROM productions WHERE id=?", (pid,))
        self.conn.commit()

    def production(self, pid: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM productions WHERE id=?", (pid,)).fetchone()
        return _production(row) if row else None

    def productions(self, channel_id: str | None = None, status: str | None = None,
                    kind: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM productions WHERE 1=1", []
        for col, val in (("channel_id", channel_id), ("status", status), ("kind", kind)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        sql += " ORDER BY id"
        return [_production(r) for r in self.conn.execute(sql, args)]

    def next_part(self, channel_id: str, theme_id: str) -> int:
        row = self.conn.execute(
            "SELECT MAX(part) FROM productions WHERE channel_id=? AND theme_id=?",
            (channel_id, theme_id),
        ).fetchone()
        return (row[0] or 0) + 1

    # -- quota -------------------------------------------------------------
    def quota_used(self, day: str, project: str) -> int:
        row = self.conn.execute(
            "SELECT units FROM quota WHERE day=? AND project=?", (day, project)
        ).fetchone()
        return row[0] if row else 0

    def add_quota(self, day: str, project: str, units: int) -> None:
        self.conn.execute(
            "INSERT INTO quota (day, project, units) VALUES (?,?,?) "
            "ON CONFLICT(day, project) DO UPDATE SET units=units+excluded.units",
            (day, project, units),
        )
        self.conn.commit()


def _overlap(a: Moment, b: Moment) -> float:
    inter = min(a.end, b.end) - max(a.start, b.start)
    if inter <= 0:
        return 0.0
    return inter / min(a.duration, b.duration)


def _video(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["info"] = json.loads(d.pop("info_json")) if d.get("info_json") else {}
    return d


def _moment(row: sqlite3.Row) -> Moment:
    return Moment(
        id=row["id"], video_id=row["video_id"], start=row["start"], end=row["end"],
        peak=row["peak"], score=row["score"], signals=json.loads(row["signals"]),
        text=row["text"], quote=row["quote"], summary=row["summary"],
        tags=json.loads(row["tags"]), cast_names=json.loads(row["cast_names"]),
        flags=json.loads(row["flags"]), llm_quality=row["llm_quality"],
    )


def _production(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["plan"] = json.loads(d["plan"])
    return d
