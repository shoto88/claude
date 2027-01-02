"""Japanese display fonts (all SIL OFL, fetched from google/fonts on first use).

Each channel gets its own font so that channels do not look like clones of one
another — that matters to viewers and to YouTube's "mass-produced" review.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import httpx
from PIL import ImageFont

BASE = "https://github.com/google/fonts/raw/main/ofl"
FONTS: dict[str, str] = {
    "ZenKakuGothicNew-Black": f"{BASE}/zenkakugothicnew/ZenKakuGothicNew-Black.ttf",
    "MPLUSRounded1c-ExtraBold": f"{BASE}/mplusrounded1c/MPLUSRounded1c-ExtraBold.ttf",
    "DelaGothicOne-Regular": f"{BASE}/delagothicone/DelaGothicOne-Regular.ttf",
    "MochiyPopOne-Regular": f"{BASE}/mochiypopone/MochiyPopOne-Regular.ttf",
    "PottaOne-Regular": f"{BASE}/pottaone/PottaOne-Regular.ttf",
    "RocknRollOne-Regular": f"{BASE}/rocknrollone/RocknRollOne-Regular.ttf",
    "YuseiMagic-Regular": f"{BASE}/yuseimagic/YuseiMagic-Regular.ttf",
    "ReggaeOne-Regular": f"{BASE}/reggaeone/ReggaeOne-Regular.ttf",
}
DEFAULT_FONT = "ZenKakuGothicNew-Black"
ALIASES = {"NotoSansJP-Black": DEFAULT_FONT}


def font_path(fonts_dir: Path, name: str) -> Path:
    name = ALIASES.get(name, name)
    if name not in FONTS:
        custom = fonts_dir / f"{name}.ttf"
        if custom.exists():
            return custom
        name = DEFAULT_FONT
    path = fonts_dir / f"{name}.ttf"
    if not path.exists():
        fonts_dir.mkdir(parents=True, exist_ok=True)
        resp = httpx.get(FONTS[name], follow_redirects=True, timeout=120)
        resp.raise_for_status()
        path.write_bytes(resp.content)
    return path


def ensure_all(fonts_dir: Path) -> list[Path]:
    return [font_path(fonts_dir, name) for name in FONTS]


@lru_cache(maxsize=64)
def family_name(path: str) -> str:
    """Family name as libass will match it."""
    return ImageFont.truetype(path, 20).getname()[0]


@lru_cache(maxsize=256)
def load(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)
