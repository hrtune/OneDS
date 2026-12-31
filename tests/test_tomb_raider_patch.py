"""Unit tests for Tomb Raider: Underworld patches."""

from __future__ import annotations

import struct

from oneds.patches import get_patch_for_game
from oneds.patches.tomb_raider_underworld import (
    _decode_thumb_bl_target,
    _encode_thumb_blx_arm,
)


def test_tomb_raider_patch_registered() -> None:
    patch = get_patch_for_game("YX8E")
    assert patch is not None
    assert patch.name == "Tomb Raider: Underworld"


def test_thumb_blx_encoding_round_trip() -> None:
    from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

    raw = _encode_thumb_blx_arm(0x02076AE8, 0x0202E510)
    ins = next(Cs(CS_ARCH_ARM, CS_MODE_THUMB).disasm(raw, 0x02076AE8))
    assert ins.mnemonic == "blx"
    assert ins.op_str == "#0x202e510"


def test_decode_thumb_bl_target() -> None:
    # At 0x100, BL to 0x120 -> delta = 0x120 - 0x104 = 0x1C -> imm22 = 0x0E
    buf = bytearray(0x200)
    buf[0x100:0x104] = struct.pack("<HH", 0xF000, 0xF80E)
    assert _decode_thumb_bl_target(buf, 0x100) == 0x120
