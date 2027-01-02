"""Typed configuration: sources (who we clip, under what permission) and channels
(what each of our channels makes)."""

from __future__ import annotations

import base64
import binascii
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

ROOT = Path(os.environ.get("KIRINUKI_ROOT", Path.cwd()))

PermissionStatus = Literal[
    # Clipping allowed without notice; contact the creator when monetizing.
    "open_until_monetization",
    # Explicit written approval held for this channel.
    "granted",
    # Public guideline allows clipping if its conditions are met.
    "guideline",
    # Must apply before publishing anything.
    "application_required",
    "unknown",
    "denied",
]

FormatName = Literal["themed_compilation", "single_story", "short"]


class CastMember(BaseModel):
    name: str
    aliases: list[str] = []
    note: str = ""
    slug: str | None = None
    """ASCII id used in generated channel ids."""


class Permission(BaseModel):
    status: PermissionStatus = "unknown"
    evidence: list[str] = []
    verified_on: str | None = None
    contact: str | None = None
    on_monetization: str | None = None
    revenue_share_to_source: float | None = None
    allow_monetized_upload: bool = False
    """Set true only after the creator has agreed to this channel's monetization."""


class SourceRules(BaseModel):
    title_suffix: str = ""
    credit_header: str = "元動画（出典）"
    description_footer: list[str] = []
    forbid_title_patterns: list[str] = []
    exclude_video_title_patterns: list[str] = []
    """Source videos matching these are never clipped (member-only, sponsor tie-ups…)."""
    min_days_after_publish: int = 0
    """Wait before clipping a new upload so the clip does not compete with it."""


class Source(BaseModel):
    id: str
    name: str
    channels: list[str]
    cast: list[CastMember] = []
    core_topics: list[str] = []
    off_topics: list[str] = []
    explain_terms: dict[str, str] = {}
    """Term → one or two sentences shown as an explainer card the first time the
    term comes up. Written and checked by the operator: this is the only place
    facts that were not said in the video enter a clip."""
    permission: Permission = Permission()
    rules: SourceRules = SourceRules()

    def glossary(self) -> list[str]:
        words = [self.name]
        for member in self.cast:
            words.append(member.name)
            words.extend(member.aliases)
        return words


class Theme(BaseModel):
    """A recurring compilation series, e.g. 「かべの一橋いじり集」."""

    id: str
    title_core: str
    keywords: list[str] = []
    any_cast: list[str] = []
    require_laughter: bool = False
    min_moments: int = 6
    description: str = ""


class Style(BaseModel):
    font: str = "NotoSansJP-Black"
    telop_color: str = "#FFFFFF"
    telop_outline: str = "#000000"
    accent_color: str = "#FFE600"
    emphasis_color: str = "#FF3B30"
    thumb_layout: Literal["bottom_band", "top_label_bottom_punch", "side_stack"] = "bottom_band"
    telop_size: int = 76
    show_source_label: bool = True


class Schedule(BaseModel):
    long_per_week: int = 3
    shorts_per_week: int = 5
    publish_hour_jst: int = 19
    publish_days: list[int] = [0, 1, 2, 3, 4, 5, 6]


class YouTubeTarget(BaseModel):
    token_file: str | None = None
    privacy: Literal["private", "unlisted", "public"] = "private"
    """`private`: uploaded private, a human publishes. `public`: scheduled, goes
    public by itself at the planned time."""
    category_id: str = "24"
    made_for_kids: bool = False
    monetized: bool = False


class Channel(BaseModel):
    id: str
    name: str
    concept: str
    source_ids: list[str]
    archetype: str = "themed_compilation"
    formats: list[FormatName] = ["themed_compilation", "short"]
    themes: list[Theme] = []
    auto_themes: bool = True
    focus_cast: list[str] = []
    title_style: Literal["hook_bracket", "narrative"] = "hook_bracket"
    """`hook_bracket`: 【オチ】テーマ名. `narrative`: the concrete fact first, as a
    sentence (「東大プレの物理で1240人中4位。〇〇の天才集」), and a two-beat thumbnail."""
    explainers: bool = False
    """Insert generated explainer graphics (source footage shrinks to a wipe)."""
    long_target_minutes: tuple[float, float] = (12.0, 20.0)
    short_target_seconds: tuple[float, float] = (25.0, 58.0)
    style: Style = Style()
    schedule: Schedule = Schedule()
    youtube: YouTubeTarget = YouTubeTarget()
    about: str = ""
    hashtags: list[str] = []
    viewer_note: str = ""
    """One line of the operator's own framing, shown in descriptions."""


class Playbook(BaseModel):
    """Selection and packaging weights. Defaults come from research/ESSENCE.md."""

    duration_lift: dict[str, float] = Field(
        default_factory=lambda: {
            "<1m": 1.0, "1-3m": 0.85, "3-8m": 0.65, "8-12m": 1.0,
            "12-20m": 1.35, "20-40m": 1.35, "40m+": 1.1,
        }
    )
    format_lift: dict[str, float] = Field(
        default_factory=lambda: {"themed_compilation": 1.08, "single_story": 1.0}
    )
    title_core_chars: tuple[int, int] = (16, 25)
    title_max_chars: int = 60
    cold_open_seconds: tuple[float, float] = (5.0, 12.0)
    moment_seconds: tuple[float, float] = (18.0, 110.0)
    signal_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "laughter": 1.0, "audio_peak": 0.6, "replay": 1.2, "comments": 0.9,
            "core_topic": 0.8, "number": 0.2, "topic_number": 0.9, "banter": 0.3,
            "cast_focus": 0.5,
        }
    )
    off_topic_penalty: float = 0.5
    brand_terms: list[str] = []
    min_sources_for_compilation: int = 3
    explainer_seconds: tuple[float, float] = (4.5, 8.0)
    explainer_min_gap: float = 12.0
    """Seconds of plain footage between two explainers."""
    explainer_max_share: float = 0.5
    """Most of a segment an explainer may cover; the talk stays the main thing."""
    max_reuse_of_moment: int = 1
    """How many of our productions (across all channels) may contain the same moment."""


class Settings(BaseModel):
    root: Path = ROOT
    work_dir: Path = ROOT / "work"
    db_path: Path = ROOT / "work" / "state.sqlite3"
    fonts_dir: Path = ROOT / "assets" / "fonts"
    configs_dir: Path = ROOT / "configs"
    cookies_file: Path | None = None
    max_height: int = 1080
    fetch_pause: float = 20.0
    """Seconds between two source downloads in one sync."""
    fetch_timeout: float = 5400.0
    """Longest one download may run before it is stopped."""
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None

    @classmethod
    def load(cls, root: Path | None = None) -> Settings:
        root = Path(root or ROOT)
        env = os.environ
        cookies = env.get("KIRINUKI_COOKIES") or _cookies_from_env(root)
        return cls(
            root=root,
            work_dir=Path(env.get("KIRINUKI_WORK", root / "work")),
            db_path=Path(env.get("KIRINUKI_DB", root / "work" / "state.sqlite3")),
            fonts_dir=root / "assets" / "fonts",
            configs_dir=root / "configs",
            cookies_file=Path(cookies) if cookies else None,
            fetch_pause=float(env.get("KIRINUKI_FETCH_PAUSE", 20.0)),
            fetch_timeout=float(env.get("KIRINUKI_FETCH_TIMEOUT", 5400.0)),
            llm_base_url=env.get("KIRINUKI_LLM_BASE_URL"),
            llm_api_key=env.get("KIRINUKI_LLM_API_KEY"),
            llm_model=env.get("KIRINUKI_LLM_MODEL"),
        )


def _cookies_from_env(root: Path) -> str | None:
    """A secret store holds values, not files: `KIRINUKI_COOKIES_TXT` carries the
    contents of a Netscape cookies.txt, as is or base64-encoded (which survives
    stores that mangle tabs and newlines). It is written to secrets/ for yt-dlp."""
    raw = os.environ.get("KIRINUKI_COOKIES_TXT", "").strip()
    if not raw:
        return None
    if "\t" not in raw:
        try:
            raw = base64.b64decode(raw, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise ValueError(
                "KIRINUKI_COOKIES_TXT is neither a cookies.txt (tab-separated) nor its "
                "base64 encoding.") from exc
    text = _unflatten_cookies(raw.replace("\r\n", "\n").strip())
    if not text.startswith("#"):
        text = "# Netscape HTTP Cookie File\n" + text
    path = root / "secrets" / "cookies.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")
    path.chmod(0o600)
    return str(path)


_COOKIE_ROW = re.compile(
    r"(?:^|(?<=\s))((?:#HttpOnly_)?[^\s#]\S*)\t(TRUE|FALSE)\t([^\t\n]*)\t(TRUE|FALSE)\t"
    r"(-?\d+)\t([^\t\n]*)\t"
)


def _unflatten_cookies(text: str) -> str:
    """Some secret stores keep the tabs but turn every newline into a space, which
    leaves one long line that yt-dlp rejects. A row is seven tab-separated fields
    and a domain has no spaces, so the rows can be told apart again: each value
    runs up to the whitespace in front of the next row's domain."""
    if all(line.count("\t") <= 6 for line in text.split("\n")):
        return text
    rows = list(_COOKIE_ROW.finditer(text))
    if not rows:
        return text
    lines = ["# Netscape HTTP Cookie File"]
    for row, nxt in zip(rows, [*rows[1:], None], strict=True):
        value = text[row.end():nxt.start() if nxt else len(text)].strip()
        lines.append("\t".join([*row.groups(), value]))
    return "\n".join(lines)


def _read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def load_sources(settings: Settings) -> dict[str, Source]:
    path = settings.configs_dir / "sources.yaml"
    raw = _read_yaml(path).get("sources", []) if path.exists() else []
    return {s["id"]: Source.model_validate(s) for s in raw}


def load_channels(settings: Settings) -> dict[str, Channel]:
    out: dict[str, Channel] = {}
    folder = settings.configs_dir / "channels"
    if folder.exists():
        for path in sorted(folder.glob("*.yaml")):
            channel = Channel.model_validate(_read_yaml(path))
            out[channel.id] = channel
    return out


def load_playbook(settings: Settings) -> Playbook:
    path = settings.configs_dir / "playbook.yaml"
    return Playbook.model_validate(_read_yaml(path)) if path.exists() else Playbook()


def save_channel(settings: Settings, channel: Channel) -> Path:
    folder = settings.configs_dir / "channels"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{channel.id}.yaml"
    data = channel.model_dump(mode="json", exclude_defaults=False)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    return path
