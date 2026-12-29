"""Patch registry mapping NDS 4-byte game codes to patch implementations."""

from __future__ import annotations

from oneds.patches.base import GamePatch
from oneds.patches.nsmb import NewSuperMarioBrosPatch

ALL_PATCHES: tuple[GamePatch, ...] = (NewSuperMarioBrosPatch(),)


def get_patch_for_game(game_code: str) -> GamePatch | None:
    """Return the patch registered for a 4-byte NDS game code, if any."""
    code = game_code.upper()
    for patch in ALL_PATCHES:
        if code in patch.supported_game_codes:
            return patch
    return None
