"""Tests for Mario Kart DS OneDS patch."""

from __future__ import annotations

from oneds.patches import get_patch_for_game
from oneds.patches.mario_kart_ds import MarioKartDSPatch


def test_mario_kart_ds_registered() -> None:
    patch = get_patch_for_game("AMCE")
    assert isinstance(patch, MarioKartDSPatch)
    assert patch.name == "Mario Kart DS"
