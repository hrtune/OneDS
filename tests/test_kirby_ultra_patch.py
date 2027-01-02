"""Unit tests for Kirby Super Star Ultra OneDS patch."""

from __future__ import annotations

import struct

from oneds.patches import get_patch_for_game
from oneds.patches.kirby_ultra import patch_kirby_ultra_arm9


def test_kirby_ultra_registered_for_ykwe() -> None:
    patch = get_patch_for_game("YKWE")
    assert patch is not None
    assert patch.name == "Kirby Super Star Ultra"
    assert get_patch_for_game("YKWP") is None


def test_patch_kirby_ultra_arm9_installs_vblank_hook_and_masks_l() -> None:
    buf = bytearray(0x600)
    # 0x040: Main loop ldr r6 + g_curScene load
    struct.pack_into("<I", buf, 0x040, 0xE59F6020)  # ldr r6, [pc, #0x20] -> 0x068
    struct.pack_into(
        "<5I",
        buf,
        0x04C,
        0xE59601E4,
        0xE3500000,
        0x0A000000,
        0xE12FFF30,
        0xE59641E0,
    )
    struct.pack_into("<I", buf, 0x068, 0x0205B65C)
    # 0x080: VBlank shadow-register flush tail
    struct.pack_into(
        "<5I",
        buf,
        0x080,
        0xE1D31EB0,
        0xE1C014BC,
        0xE1D31EB2,
        0xE1C016B4,
        0xE8BD8008,
    )
    # 0x0A0: PAD_Read literal pool
    struct.pack_into("<3I", buf, 0x0A0, 0x04000130, 0x027FFFA8, 0x00002FFF)
    # 0x100: Dead MSL decimal-float cave (900 bytes)
    struct.pack_into(
        "<6I",
        buf,
        0x100,
        0xE92D4030,
        0xE24DD04C,
        0xE1A04001,
        0xE3E02034,
        0xE1A05000,
        0xE1540002,
    )

    offsets = patch_kirby_ultra_arm9(buf, ram_base=0x02000000)

    assert offsets["vblank_flush_hook"] == 0x090
    assert offsets["pad_read_l_mask"] == 0x0A8
    assert offsets["vblank_sync_cave"] == 0x100
    # PAD_Read mask has L (0x0200) cleared: 0x2FFF -> 0x2DFF
    assert struct.unpack_from("<I", buf, 0x0A8)[0] == 0x00002DFF
    # VBlank tail pop replaced with unconditional branch to cave (0x100)
    (branch_word,) = struct.unpack_from("<I", buf, 0x090)
    assert (branch_word & 0xFF000000) == 0xEA000000
