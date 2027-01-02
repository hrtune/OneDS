"""Unit tests for New Super Mario Bros. patches."""

from __future__ import annotations

import struct

import pytest

from oneds.patches.nsmb import (
    patch_mask_x_button,
    patch_menu_window_8_lines,
    patch_omit_boot_copyright,
    patch_omit_title_menu,
    patch_pause_menu_bmg,
    patch_stage_keep_main_on_top,
    patch_stage_swap_ov52,
    patch_stage_swap_ov54,
    patch_world_map_select_screen,
)


def _pack(*words: int) -> bytes:
    return struct.pack(f"<{len(words)}I", *words)


def test_patch_omit_boot_copyright_nops_sub_bg2_enable() -> None:
    fake_ov1 = bytearray(
        b"\x00" * 16
        + _pack(0xE5910000, 0xE3C00C1F, 0xE3800B01, 0xE5810000)
        + b"\x00" * 16
    )

    offsets = patch_omit_boot_copyright(fake_ov1)

    assert offsets["disable_sub_bg2_copyright"] == 16
    assert _pack(0xE5910000, 0xE3C00C1F, 0xE1A00000, 0xE5810000) in fake_ov1


def test_patch_omit_boot_copyright_raises_when_pattern_missing() -> None:
    with pytest.raises(ValueError, match="boot copyright Sub BG2 enable"):
        patch_omit_boot_copyright(bytearray(b"\x00" * 64))


def test_patch_omit_title_menu_rewrites_expected_instructions() -> None:
    # Build a minimal synthetic ov9 layout containing all expected anchors & caves
    buf = bytearray(0x400)
    # 0x020: onCreate REG_DISPCNT_SUB setup
    buf[0x020:0x030] = _pack(0xE59E0000, 0xE3C00C1F, 0xE3800B05, 0xE58E0000)
    # 0x060: State 0 Substate 6 switch + Case 0 transition with BL to 0x000
    buf[0x060:0x070] = _pack(0xE5D11000, 0xE3510003, 0x908FF101, 0xEA00001D)
    buf[0x080:0x098] = _pack(
        0xE3A01001, 0xE5C01064, 0xE3A01000, 0xE5C01065, 0xE5C01068, 0xEBFFFFDC
    )
    # 0x100: State 0 Substate 2 touch skip + 112-byte Cave 1 + button check + 80-byte Cave 2
    buf[0x100:0x110] = _pack(0x1A000000, 0xE3A00000, 0xE3500000, 0x0A00001B)
    buf[0x180:0x194] = _pack(0xE1D000B2, 0xE2100001, 0x0A00000B, 0xE28400FF, 0xE20000FF)
    # 0x300: State 0 Substate 0 init with BL at 0x308 and tail at 0x314
    buf[0x308:0x30C] = _pack(0xEBFFFF40)
    buf[0x314:0x32C] = _pack(
        0xE3A00001, 0xE5C40065, 0xE3A0000C, 0xE5C40077, 0xE3A00000, 0xE5840080
    )

    offsets = patch_omit_title_menu(buf)

    assert offsets["hide_title_menu_sub"] == 0x020
    assert offsets["force_mario_game"] == 0x060
    assert _pack(0xE59E0000, 0xE3C00C1F, 0xE1A00000, 0xE58E0000) == buf[0x020:0x030]
    assert _pack(0xE3A01000, 0xE3510003, 0x908FF101, 0xEA00001D) == buf[0x060:0x070]
    assert _pack(0x1A000000, 0xE3A00000, 0xE3500000, 0xEA00001B) == buf[0x100:0x110]
    assert _pack(0xE1D000B2, 0xE2100009, 0x0A00001F, 0xE28400FF, 0xE20000FF) == buf[0x180:0x194]


def test_patch_omit_title_menu_raises_when_pattern_missing() -> None:
    with pytest.raises(ValueError, match="Could not find expected ARM pattern"):
        patch_omit_title_menu(bytearray(b"\x00" * 64))


def test_patch_world_map_select_screen_rewrites_sub_and_installs_hook() -> None:
    ov8 = bytearray(0x700)
    arm9 = bytearray(0x2800)
    # ov8 0x020: WorldMap::onCreate REG_DISPCNT_SUB enable
    ov8[0x020:0x02C] = _pack(0xE3C00C1F, 0xE3800C1F, 0xE5810000)
    # ov8 0x040: WorldMap REG_POWCNT1 bottom-screen swap
    ov8[0x040:0x048] = _pack(0xE3C00902, 0xE1C300B0)
    # ov8 0x080: Start menu open function with SFX call (bl to 0x000)
    ov8[0x090:0x09C] = _pack(0xE3A000EB, 0xE1A01005, 0xEBFFFFD8)
    # ov8 0x100: World Map bottom-screen touch handler + PC-relative literals & BL
    ov8[0x100:0x118] = _pack(
        0xE92D4000, 0xE24DD004, 0xE59F111C, 0xE3E00000, 0xE1D110D0, 0xE1510000
    )
    ov8[0x1D0:0x1D4] = _pack(0xE59F1074)  # ldr r1, [pc, #0x74] -> 0x24c
    ov8[0x1EC:0x1F8] = _pack(0xE59F005C, 0xE3A01000, 0xEB000040)  # ldr r0, [pc,#0x5c] -> 0x250; bl
    ov8[0x22C:0x230] = _pack(0x020F7A0C)  # pending_travel_addr (0x108 + 8 + 0x11c)
    ov8[0x24C:0x254] = _pack(0x0209B240, 0x02100970)
    # ov8 0x400: Stage Select Start button check + BL to Start menu open (0x080)
    ov8[0x400:0x418] = _pack(
        0xE5D00000, 0xE1A00100, 0xE19100B0, 0xE2100008, 0x0A000002, 0xEBFFFF18
    )
    # ov8 0x500: Bouncing ▼ indicator arrow draw
    ov8[0x500:0x51C] = _pack(
        0xE59F03B0, 0xE5992880, 0xE5900020, 0xE2822D07, 0xE1A03001, 0xE0820180, 0xE3A02001
    )
    # ov8 0x580: World travel finish SFX
    ov8[0x580:0x594] = _pack(0xE59F3044, 0xE3A00030, 0xE3A01000, 0xE5832000, 0xEBFCBD28)

    offsets = patch_world_map_select_screen(ov8, arm9)

    assert offsets["hide_world_map_sub"] == 0x020
    assert offsets["keep_world_map_main_on_top"] == 0x040
    assert offsets["disable_world_map_touch"] == 0x100
    assert offsets["world_select_cave"] == 0x2200
    assert ov8[0x020:0x02C] == _pack(0xE3C00C1F, 0xE1A00000, 0xE5810000)
    assert ov8[0x040:0x048] == _pack(0xE3800902, 0xE1C300B0)
    assert ov8[0x100:0x104] == _pack(0xE12FFF1E)  # bx lr
    (hook_word,) = struct.unpack_from("<I", ov8, 0x40C)
    assert (hook_word & 0xFF000000) == 0xEA000000
    (arrow_word,) = struct.unpack_from("<I", ov8, 0x508)
    assert (arrow_word & 0xFF000000) == 0xEB000000
    (travel_word,) = struct.unpack_from("<I", ov8, 0x590)
    assert (travel_word & 0xFF000000) == 0xEB000000


def test_patch_mask_x_button_clears_x_bit_in_pad_read() -> None:
    sec0 = bytearray(b"\x00" * 16 + _pack(0x04000130, 0x027FFFA8, 0x00002FFF) + b"\x00" * 16)
    sec3 = bytearray(b"\x00" * 16 + _pack(0x027FFFA8, 0x04000130, 0x00002FFF) + b"\x00" * 16)
    offsets = patch_mask_x_button(sec0, sec3)
    assert offsets["pad_read_x_mask_sec0"] == 24
    assert offsets["pad_read_x_mask_sec3"] == 24
    assert sec0[16:28] == _pack(0x04000130, 0x027FFFA8, 0x00002BFF)
    assert sec3[16:28] == _pack(0x027FFFA8, 0x04000130, 0x00002BFF)


def test_patch_pause_menu_bmg_replaces_quit_with_use_item_and_hud() -> None:
    import ndspy.bmg

    bmg = ndspy.bmg.BMG()
    bmg.encoding = "utf-16"
    for i in range(12):
        bmg.messages.append(
            ndspy.bmg.Message(b"\x00\x00\x00\x00", ["Continue\nReturn to map\nOptions\nQuit"])
        )
    raw = bmg.save()

    patched = ndspy.bmg.BMG(patch_pause_menu_bmg(raw))
    for mid in (10, 11):
        text = "".join(p for p in patched.messages[mid].stringParts if isinstance(p, str))
        assert "Quit" not in text
        assert "Options\nUse Item:             " in text
        assert "Score: 00000000\nMario x 00\nStar Coin: ☆ ☆ ☆" in text


def test_patch_menu_window_8_lines_retiles_canvas_and_caps_cursor_loop() -> None:
    orig_tbl = struct.pack(
        "<" + "HHHHI" * 8,
        0, 0, 0, 0, 0xC0000000,
        8, 0, 64, 0, 0xC0000000,
        16, 0, 128, 0, 0xC0000000,
        24, 0, 192, 0, 0xC0008000,
        0, 8, 224, 0, 0xC0004000,
        8, 8, 256, 0, 0xC0004000,
        16, 8, 288, 0, 0xC0004000,
        24, 8, 320, 0, 0x80000000,
    )
    buf = bytearray(
        orig_tbl
        + _pack(0xE1A03005, 0xE3A01008, 0xE58D4004)
        + _pack(0xE3A0201C, 0xE3A0300C, 0xE58D7004)
        + _pack(0xE1A00005, 0xE3A02008, 0xEB000695)
        + _pack(0xE5D42074, 0xE285C030, 0xE2861010, 0xE08C2002)
        + _pack(0xE3A02013, 0xE0020291, 0xE2421003, 0xE2611049)
        + _pack(0xE3A02013, 0xE0020291, 0xE2421003, 0xE2611060)
        + _pack(0xE5D02074, 0xE3A00013, 0xE0202091, 0xE2800037)
        + _pack(0xE3A00003, 0xE5C50175, 0xE3A0000D, 0xE5C50170)
        + _pack(0xE5D31175, 0xE5923820, 0xE2811010, 0xE0831001)
        + _pack(0xE5960060, 0xE2844001, 0xE1540000, 0x3AFFFFEF)
    )

    patch_menu_window_8_lines(buf)

    assert _pack(0xE3A02014, 0xE3A03010, 0xE58D7004) in buf
    assert _pack(0xE3A0200E, 0xE0020291, 0xE2421000, 0xE2611080) in buf
    assert _pack(0xE5D31175, 0xE5923820, 0xE281100E, 0xE0831001) in buf
    assert _pack(0xE3A00006, 0xE2844001, 0xE1540000, 0x3AFFFFEF) in buf


def test_patch_stage_keep_main_on_top_rewrites_bicne_to_orrne() -> None:
    buf = bytearray(b"\x00" * 16 + _pack(0x11D100B0, 0x13C00902, 0x11C100B0) + b"\x00" * 16)
    offsets = patch_stage_keep_main_on_top(buf)
    assert offsets["stage_keep_main_on_top"] == 16
    assert buf[16:28] == _pack(0x11D100B0, 0x13800902, 0x11C100B0)

    buf52 = bytearray(b"\x00" * 8 + _pack(0xE1D200B0, 0xE3C00902, 0xE1C200B0) + b"\x00" * 8)
    assert patch_stage_swap_ov52(buf52)["stage_swap_ov52"] == 8
    assert buf52[8:20] == _pack(0xE1D200B0, 0xE3800902, 0xE1C200B0)

    buf54 = bytearray(b"\x00" * 8 + _pack(0xE1D310B0, 0xE3C11902, 0xE1C310B0) + b"\x00" * 8)
    assert patch_stage_swap_ov54(buf54)["stage_swap_ov54"] == 8
    assert buf54[8:20] == _pack(0xE1D310B0, 0xE3811902, 0xE1C310B0)
