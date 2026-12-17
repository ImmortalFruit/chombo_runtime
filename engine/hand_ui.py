"""Display assets and terms shared with the Nuxt build."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Mapping
from engine.conversation_label_assets import score_labels
from engine.display_binary_assets import display_assets


ROOT = Path(__file__).resolve().parents[1]
TILE_ASSET_DIR = ROOT / "skills/render-hand/assets/mahjong-tiles"
POINT_STICK_DIR = ROOT / "assets/point-sticks"
SOUND_ASSET_DIR = ROOT / "assets/sounds"
DISPLAY_TERMS_PATH = ROOT / "locales/ja-JP/yaku.json"


class HandUIError(ValueError):
    def __init__(self, code: str, details: Mapping[str, Any]):
        self.code = code
        self.details = dict(details)
        super().__init__(f"{code}: {self.details}")


def embedded_assets() -> dict[str, str]:
    try:
        return {name: f"data:{media};base64,{base64.b64encode(raw).decode('ascii')}"
                for name, media, raw in display_assets(ROOT)}
    except (OSError, ValueError, TypeError):
        raise HandUIError('MISSING_TILE_ASSETS', {'reason': 'DISPLAY_ASSETS_UNAVAILABLE'}) from None


def display_terms() -> dict[str, str]:
    """Load Japanese labels without putting localized prose in hand logs."""
    return score_labels(ROOT)
