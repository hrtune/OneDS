"""Patch registry mapping NDS 4-byte game codes to patch implementations."""

from __future__ import annotations

from oneds.patches.base import GamePatch
from oneds.patches.kirby_ultra import KirbySuperStarUltraPatch
from oneds.patches.mario_kart_ds import MarioKartDSPatch
from oneds.patches.nsmb import NewSuperMarioBrosPatch
from oneds.patches.tomb_raider_underworld import TombRaiderUnderworldPatch

ALL_PATCHES: tuple[GamePatch, ...] = (
    NewSuperMarioBrosPatch(),
    TombRaiderUnderworldPatch(),
    MarioKartDSPatch(),
    KirbySuperStarUltraPatch(),
)


def get_patch_for_game(game_code: str) -> GamePatch | None:
    """Return the patch registered for a 4-byte NDS game code, if any."""
    code = game_code.upper()
    for patch in ALL_PATCHES:
        if code in patch.supported_game_codes:
            return patch
    return None
