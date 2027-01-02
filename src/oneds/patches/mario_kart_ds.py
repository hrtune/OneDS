"""Mario Kart DS (AMCE USA Rev 0) OneDS patch.

Converts Mario Kart DS into a top-screen-only version:
- Routes all bottom-screen selecting menus (Main Menu, Single Player, Grand Prix /
  Time Trials / VS / Battle / Missions, Class/Character/Kart/Cup/Course Select,
  Options, Records, Emblem, Wireless/Wi-Fi, Ghost, Nickname, Keyboard, Result)
  onto the TOP screen by dynamically toggling REG_POWCNT1 bit 15 based on the
  active scene ID (`*(s16*)0x021653ba`).
- Keeps Title Screen, 3D Racing, Award Ceremony (Dual-3D), Boot Logo, and Ending
  on the TOP screen (Engine A).
- Forces whichever engine is on the BOTTOM screen to 100% black (`0x8010`) via
  NitroSDK's `GXi_SetMasterBrightness` (`0x02148908`).
- Holding **X** during a race peeks at the bottom-screen course map on the TOP
  screen (and masks **X** out of `PAD_Read` so peeking never accidentally uses
  or drops your item; use **L** for items).
"""

from __future__ import annotations

import struct
from pathlib import Path

import ndspy.rom

from oneds.patches.base import GamePatch
from oneds.patches.nsmb import _ArmBuilder, _find_unique

# Bitmask of MKDS scenes (0..15) whose interactive selecting menu renders on Engine B:
#   1: Menu (Main, Single Player, GP/TT/VS/Battle/Mission, Class/Char/Kart/Cup/Course)
#   3: Emblem
#   6: WLMenu (Wireless Multiplayer)
#   7: Option
#   8: Record
#  10: Result (Post-race Next/Replay/Quit menu)
#  11: Nickname
#  12: WiFiMenu
#  13: Ghost
#  14: Keyboard
# Engine A stays on top for: 0 (Title), 2 (Race), 4 (Award Dual-3D), 9 (Logo), 15 (Ending).
_MENU_SCENE_MASK = (
    (1 << 1)
    | (1 << 3)
    | (1 << 6)
    | (1 << 7)
    | (1 << 8)
    | (1 << 10)
    | (1 << 11)
    | (1 << 12)
    | (1 << 13)
    | (1 << 14)
)  # 0x00007DCA


def _encode_arm_branch(src_addr: int, dst_addr: int, link: bool = False, cond: int = 0xE) -> bytes:
    """Encode a 32-bit ARM B / BL instruction from `src_addr` to `dst_addr`."""
    delta = dst_addr - (src_addr + 8)
    if delta & 3:
        raise ValueError(f"Unaligned ARM branch target: {dst_addr:#x}")
    imm24 = (delta >> 2) & 0xFFFFFF
    opcode = 0x0B000000 if link else 0x0A000000
    return struct.pack("<I", (cond << 28) | opcode | imm24)


def patch_mario_kart_arm9(arm9_sec0: bytearray, ram_base: int) -> None:
    """Patch MKDS ARM9 section 0 to display all selecting menus on the top screen
    and blank the bottom screen."""
    # 1. Locate `g_sceneState` (`0x021653b8`, where `[+2]` is s16 current_scene_id)
    #    from the main scene switcher at `0x0205dd54..0x0205dd80`:
    scene_sw_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<8I",
            0xE5828004,  # str r8, [r2, #4]
            0xE1D710F2,  # ldrsh r1, [r7, #2]
            0xE28D0000,  # add r0, sp, #0
            0xE1C710B0,  # strh r1, [r7]
            0xE1D910F0,  # ldrsh r1, [sb]
            0xE1C710B2,  # strh r1, [r7, #2]
            0xE1C7A0B4,  # strh sl, [r7, #4]
            0xE1D920F0,  # ldrsh r2, [sb]
        ),
        "MKDS scene switcher current_scene_id store",
    )
    # Preceding `ldr r7, [pc, #0x170]` is 20 bytes before `scene_sw_pat` (at 0x0205dd54):
    ldr_r7_off = scene_sw_pat - 20
    ldr_r7_word = struct.unpack_from("<I", arm9_sec0, ldr_r7_off)[0]
    if (ldr_r7_word & 0xFFFFF000) != 0xE59F7000:
        raise ValueError(f"Unexpected ldr r7 instruction at {ram_base + ldr_r7_off:#x}")
    lit_off = ldr_r7_off + 8 + (ldr_r7_word & 0xFFF)
    g_scene_state_ram = struct.unpack_from("<I", arm9_sec0, lit_off)[0]
    scene_id_ram = g_scene_state_ram + 2  # s16 current_scene_id

    # 2. Locate `SetupDisplay`'s `REG_POWCNT1 |= 0x8000` (`0x02038098`):
    setup_disp_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<6I",
            0xE59F1068,  # ldr r1, [pc, #0x68] (0x04000304)
            0xE1D100B0,  # ldrh r0, [r1]
            0xE3800902,  # orr r0, r0, #0x8000
            0xE1C100B0,  # strh r0, [r1]
            0xE28DD018,  # add sp, sp, #0x18
            0xE8BD4070,  # pop {r4, r5, r6, lr}
        ),
        "MKDS SetupDisplay REG_POWCNT1 write",
    )

    # 3. Locate NitroSDK `GXi_SetMasterBrightness` (`0x02148908`, 44 bytes):
    gxi_bright_off = _find_unique(
        arm9_sec0,
        struct.pack(
            "<11I",
            0xE3510000,  # cmp r1, #0
            0x03A01000,  # moveq r1, #0
            0x01C010B0,  # strheq r1, [r0]
            0x012FFF1E,  # bxeq lr
            0xE3510000,  # cmp r1, #0
            0xC3811901,  # orrgt r1, r1, #0x4000
            0xC1C010B0,  # strhgt r1, [r0]
            0xD2611000,  # rsble r1, r1, #0
            0xD3811902,  # orrle r1, r1, #0x8000
            0xD1C010B0,  # strhle r1, [r0]
            0xE12FFF1E,  # bx lr
        ),
        "NitroSDK GXi_SetMasterBrightness",
    )
    gxi_bright_ram = ram_base + gxi_bright_off
    gxi_orig_body_ram = gxi_bright_ram + 16  # 0x02148918 (handles -16..+16 cleanly)

    # 4. Locate VBlank brightness update + VBlank callback tail (`0x020377e0..0x0203782c`)
    #    We hook the tail (`0x02037814`, AFTER `blx r1`) so that in Race (Scene 2):
    #      - Dual-3D course intro movie (`*(*race_disp_ctrl_ptr) == 1`) flips REG_POWCNT1 first,
    #        and then we sync TOP/BOTTOM brightness with the FINAL polarity (no 30 Hz flashing
    #        and no phase-inverted black top screen!).
    #      - Normal racing (`*(*race_disp_ctrl_ptr) != 1`) runs Hold-X map peek at 60 Hz.
    vblank_bright_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<8I",
            0xE1D210F8,  # ldrsh r1, [r2, #8]
            0xE1570001,  # cmp r7, r1
            0x0A000001,  # beq #0x20377f4
            0xE59F0054,  # ldr r0, [pc, #0x54] (0x0400006c)
            0xEB044444,  # bl #0x2148908 (GXi_SetMasterBrightness)
            0xE59F003C,  # ldr r0, [pc, #0x3c] (0x02175588)
            0xE1D010F8,  # ldrsh r1, [r0, #8]
            0xE1560001,  # cmp r6, r1
        ),
        "MKDS VBlank per-frame brightness update",
    )
    vblank_tail_off = vblank_bright_pat + 0x34  # 0x02037814 (`cmp r1, #0`)
    if struct.unpack_from("<I", arm9_sec0, vblank_tail_off)[0] != 0xE3510000:
        raise ValueError("Unexpected instruction at VBlank tail hook site")
    main_bright_struct = struct.unpack_from("<I", arm9_sec0, vblank_bright_pat + 0x54)[0]
    sub_bright_struct = struct.unpack_from("<I", arm9_sec0, vblank_bright_pat + 0x58)[0]
    if not (0x02000000 <= main_bright_struct < 0x02400000) or not (
        0x02000000 <= sub_bright_struct < 0x02400000
    ):
        raise ValueError(
            f"Unexpected brightness structs: {main_bright_struct:#x}, {sub_bright_struct:#x}"
        )

    # 5. Locate the 4 PAD_Read key-mask literals (`0x00002fff` -> `0x00002bff` to clear X=0x0400
    #    so holding X to peek at the map never fires/drops items; L still uses items normally):
    pad_mask_1_pat = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0x021755BC, 0x04000130, 0x027FFFA8, 0x00002FFF),
        "PAD_Read #1 (0x02039474) key mask",
    )
    pad_mask_1_off = pad_mask_1_pat + 12

    pad_mask_2_pat = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0x027FFFA8, 0x02175604, 0x04000130, 0x00002FFF),
        "PAD_Read #2 (0x02043a94) key mask",
    )
    pad_mask_2_off = pad_mask_2_pat + 12

    pad_mask_3_pat = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0x00000FF3, 0x00002FFF, 0x027FFFA8, 0x04000130),
        "PAD_Read #3 (0x02043f1c) key mask",
    )
    pad_mask_3_off = pad_mask_3_pat + 4

    pad_mask_4_pat = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0x4718BC08, 0x04000130, 0x027FFFA8, 0x00002FFF),
        "PAD_Read #4 (0x020aa898) key mask",
    )
    pad_mask_4_off = pad_mask_4_pat + 12

    # 5b. Locate the Race course-intro / display-capture controller pointer (`0x0217a9e4`):
    #     When `*(u16*)(*race_disp_ctrl_ptr + 8) & 1` is set, MKDS is running the Dual-3D
    #     course intro movie (which flips REG_POWCNT1 itself), so `sync_powcnt1_by_scene`
    #     must leave REG_POWCNT1 untouched to prevent 30 Hz flashing.
    disp_cap_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<5I",
            0xE1D100B8,  # ldrh r0, [r1, #8]
            0xE3800001,  # orr r0, r0, #1
            0xE1C100B8,  # strh r0, [r1, #8]
            0xE59F3030,  # ldr r3, [pc, #0x30] (0x04000304)
            0xE59F0030,  # ldr r0, [pc, #0x30] (0x80300010)
        ),
        "MKDS Race display-capture enable (course intro movie)",
    )
    # `0x02055f08` (`disp_cap_pat - 16`) is `ldr r0, [pc, #0x44]` -> `0x02055f54` = `0x0217a9e4`
    race_disp_ctrl_ptr = struct.unpack_from("<I", arm9_sec0, disp_cap_pat + 0x3C)[0]
    if not (0x02000000 <= race_disp_ctrl_ptr < 0x02400000):
        raise ValueError(f"Unexpected race_disp_ctrl_ptr: {race_disp_ctrl_ptr:#x}")

    # 6. Locate Cave A (56 bytes: dead NitroSDK assertion format string @ 0x0216ec40)
    #    and Cave B (240 bytes: dead `assert_printf` @ 0x02135144, called only by dead
    #    `__assertion_failed`):
    cave_a_off = _find_unique(
        arm9_sec0,
        b'Assertion (%s) failed in "%s", function "%s", line %d\n\x00\x00\x00\x00',
        "MKDS dead assertion format string cave (Cave A)",
    )
    if cave_a_off & 3:
        raise ValueError(f"Cave A is not 4-byte aligned: {cave_a_off:#x}")
    cave_a_ram = ram_base + cave_a_off

    cave_b_off = _find_unique(
        arm9_sec0,
        struct.pack(
            "<6I",
            0xE92D000F,  # push {r0, r1, r2, r3}
            0xE92D4010,  # push {r4, lr}
            0xE59F00EC,  # ldr r0, [pc, #0xec]
            0xE3E01000,  # mvn r1, #0
            0xEB001DFC,  # bl #0x213c94c
            0xE3500000,  # cmp r0, #0
        ),
        "MKDS dead assert_printf cave (Cave B)",
    )
    cave_b_ram = ram_base + cave_b_off

    # 7. Assemble `sync_powcnt1_by_scene` and `vblank_tail_hook` in Cave B (240 bytes):
    #    `sync_powcnt1_by_scene` preserves r0, r1 (for GXi_SetMasterBrightness); clobbers r2, r3, ip.
    #    Returns r2 = 1 if Dual-3D is active (Scene 4 Award or Scene 2 course intro movie),
    #    or r2 = 0 for normal single-screen scenes.
    asm_b = _ArmBuilder(cave_b_ram)
    asm_b.label("sync_powcnt1_by_scene")
    asm_b.ldr_label(2, "lit_scene_id_ram")
    asm_b.w(0xE1D220F0)  # ldrsh r2, [r2] (s16 current_scene_id)
    asm_b.w(0xE3520004)  # cmp r2, #4 (Scene 4 = Award Dual-3D -> leave REG_POWCNT1 alone!)
    asm_b.w(0x03A02001)  # moveq r2, #1
    asm_b.w(0x012FFF1E)  # bxeq lr
    # Compute r3 = 1 if Engine B should be on TOP, 0 if Engine A should be on TOP:
    asm_b.ldr_label(3, "lit_menu_mask")
    asm_b.w(0xE1A03233)  # mov r3, r3, lsr r2
    asm_b.w(0xE2033001)  # and r3, r3, #1 (1 = selecting menu -> Engine B on TOP)
    # In Race (Scene 2):
    #   - If the Dual-3D course intro movie is active (`*(*race_disp_ctrl_ptr) == 1`),
    #     MKDS flips REG_POWCNT1 in the main loop -> return r2=1 without touching REG_POWCNT1.
    #   - Otherwise (normal racing), Hold X (bit 10 = 0x0400 active-low in HW_BUTTON_XY_BUF)
    #     peeks at the bottom-screen course map on the TOP screen:
    asm_b.w(0xE3520002)  # cmp r2, #2 (Scene 2 = Race?)
    asm_b.b("apply_powcnt1", cond=0x1)  # bne apply_powcnt1
    asm_b.ldr_label(2, "lit_race_disp_ctrl")
    asm_b.w(0xE5922000)  # ldr r2, [r2] (race_disp_ctrl)
    asm_b.w(0xE3520000)  # cmp r2, #0
    asm_b.b("check_hold_x", cond=0x0)  # beq check_hold_x (null -> normal racing)
    asm_b.w(0xE5922000)  # ldr r2, [r2] (mode: 0=normal, 1=Dual-3D intro, 2=blur)
    asm_b.w(0xE3520001)  # cmp r2, #1
    asm_b.w(0x012FFF1E)  # bxeq lr (r2 is already 1 -> Dual-3D intro active!)
    asm_b.label("check_hold_x")
    asm_b.ldr_label(2, "lit_xy_buf")
    asm_b.w(0xE1D220B0)  # ldrh r2, [r2] (HW_BUTTON_XY_BUF, active-low)
    asm_b.w(0xE3120B01)  # tst r2, #0x400 (X button bit 10: Z=1 iff X is held!)
    asm_b.w(0x03A03001)  # moveq r3, #1 (X held -> Map/Engine B on TOP!)
    asm_b.label("apply_powcnt1")
    asm_b.w(0xE3530000)  # cmp r3, #0 (EQ = Engine A on TOP, NE = Engine B on TOP)
    asm_b.w(0xE3A0C301)  # mov ip, #0x04000000
    asm_b.w(0xE28CCC03)  # add ip, ip, #0x300
    asm_b.w(0xE1DC30B4)  # ldrh r3, [ip, #4] (REG_POWCNT1 @ 0x04000304)
    asm_b.w(0xE3C33902)  # bic r3, r3, #0x8000 (Engine B on TOP)
    asm_b.w(0x03833902)  # orreq r3, r3, #0x8000 (Engine A on TOP)
    asm_b.w(0xE1CC30B4)  # strh r3, [ip, #4]
    asm_b.w(0xE3A02000)  # mov r2, #0 (normal single-screen mode)
    asm_b.w(0xE12FFF1E)  # bx lr

    # `vblank_tail_hook`: runs VBlank callback (`r1`), then in normal Race (Scene 2, non-Dual-3D)
    # syncs Hold-X + Main/Sub brightness at 60 Hz. Skips brightness writes during Dual-3D intro
    # movie (`r2 != 0`) so alternating Dual-3D engines are never blanked out of phase.
    asm_b.label("vblank_tail_hook")
    asm_b.w(0xE3510000)  # cmp r1, #0
    asm_b.w(0x13A00002)  # movne r0, #2
    asm_b.w(0x112FFF31)  # blxne r1
    asm_b.ldr_label(2, "lit_scene_id_ram")
    asm_b.w(0xE1D220F0)  # ldrsh r2, [r2] (s16 current_scene_id)
    asm_b.w(0xE3520002)  # cmp r2, #2 (Scene 2 = Race?)
    asm_b.b("vblank_done", cond=0x1)  # bne vblank_done
    asm_b.bl("sync_powcnt1_by_scene")  # r2 = 1 if Dual-3D intro active, else 0
    asm_b.w(0xE3520000)  # cmp r2, #0
    asm_b.b("vblank_done", cond=0x1)  # bne vblank_done (Dual-3D intro -> don't blank!)
    # Sync Main brightness (`0x0400006c`) via GXi_SetMasterBrightness:
    asm_b.ldr_label(2, "lit_main_bright_struct")
    asm_b.w(0xE1D210F8)  # ldrsh r1, [r2, #8]
    asm_b.w(0xE3A00301)  # mov r0, #0x04000000
    asm_b.w(0xE280006C)  # add r0, r0, #0x6c (REG_MASTER_BRIGHT)
    bl_main_addr = cave_b_ram + len(asm_b._words) * 4
    asm_b.w(struct.unpack("<I", _encode_arm_branch(bl_main_addr, gxi_bright_ram, link=True))[0])
    # Sync Sub brightness (`0x0400106c`) via GXi_SetMasterBrightness:
    asm_b.ldr_label(2, "lit_sub_bright_struct")
    asm_b.w(0xE1D210F8)  # ldrsh r1, [r2, #8]
    asm_b.w(0xE3A00301)  # mov r0, #0x04000000
    asm_b.w(0xE2800A01)  # add r0, r0, #0x1000
    asm_b.w(0xE280006C)  # add r0, r0, #0x6c (REG_MASTER_BRIGHT_SUB)
    bl_sub_addr = cave_b_ram + len(asm_b._words) * 4
    asm_b.w(struct.unpack("<I", _encode_arm_branch(bl_sub_addr, gxi_bright_ram, link=True))[0])
    asm_b.label("vblank_done")
    asm_b.w(0xE8BD41F0)  # pop {r4, r5, r6, r7, r8, lr}
    asm_b.w(0xE12FFF1E)  # bx lr

    asm_b.label("lit_scene_id_ram")
    asm_b.w(scene_id_ram)
    asm_b.label("lit_menu_mask")
    asm_b.w(_MENU_SCENE_MASK)
    asm_b.label("lit_race_disp_ctrl")
    asm_b.w(race_disp_ctrl_ptr)
    asm_b.label("lit_xy_buf")
    asm_b.w(0x027FFFA8)
    asm_b.label("lit_main_bright_struct")
    asm_b.w(main_bright_struct)
    asm_b.label("lit_sub_bright_struct")
    asm_b.w(sub_bright_struct)

    vblank_tail_hook_ram = asm_b._labels["vblank_tail_hook"]
    blob_b = asm_b.finish(max_bytes=240)
    arm9_sec0[cave_b_off : cave_b_off + len(blob_b)] = blob_b

    # 8. Assemble `gxi_check_bottom` in Cave A (56 bytes):
    #    If r2 != 0 (Dual-3D active), pass through to original `GXi_SetMasterBrightness` body
    #    so neither alternating engine is blacked out. Otherwise force whichever engine is
    #    currently on the BOTTOM screen to 0x8010 (100% black).
    asm_a = _ArmBuilder(cave_a_ram)
    asm_a.label("gxi_check_bottom")
    asm_a.w(0xE3520000)  # cmp r2, #0 (Dual-3D active?)
    bne_d3d_addr = cave_a_ram + len(asm_a._words) * 4
    asm_a.w(struct.unpack("<I", _encode_arm_branch(bne_d3d_addr, gxi_orig_body_ram, cond=0x1))[0])
    asm_a.w(0xE3A02301)  # mov r2, #0x04000000
    asm_a.w(0xE2822C03)  # add r2, r2, #0x300
    asm_a.w(0xE1D230B4)  # ldrh r3, [r2, #4] (REG_POWCNT1)
    asm_a.w(0xE1A037A3)  # mov r3, r3, lsr #15 (1=Engine A on TOP, 0=Engine B on TOP)
    asm_a.w(0xE1A02620)  # mov r2, r0, lsr #12 (0=Engine A, 1=Engine B)
    asm_a.w(0xE0222003)  # eor r2, r2, r3
    asm_a.w(0xE3120001)  # tst r2, #1 (0=BOTTOM screen, 1=TOP screen)
    # Branch to original GXi_SetMasterBrightness body (`0x02148918`) if TOP screen (NE):
    bne_addr = cave_a_ram + len(asm_a._words) * 4
    asm_a.w(struct.unpack("<I", _encode_arm_branch(bne_addr, gxi_orig_body_ram, cond=0x1))[0])
    # BOTTOM screen -> force 100% pure black (0x8010):
    asm_a.w(0xE3A01902)  # mov r1, #0x8000
    asm_a.w(0xE3811010)  # orr r1, r1, #0x10
    asm_a.w(0xE1C010B0)  # strh r1, [r0]
    asm_a.w(0xE12FFF1E)  # bx lr

    blob_a = asm_a.finish(max_bytes=56)
    arm9_sec0[cave_a_off : cave_a_off + len(blob_a)] = blob_a

    # 7. Install hooks:
    #    - SetupDisplay (`0x02038098`): `bl sync_powcnt1_by_scene ; nop ; nop ; nop`
    arm9_sec0[setup_disp_pat : setup_disp_pat + 4] = _encode_arm_branch(
        ram_base + setup_disp_pat, cave_b_ram, link=True
    )
    struct.pack_into("<3I", arm9_sec0, setup_disp_pat + 4, 0xE1A00000, 0xE1A00000, 0xE1A00000)

    #    - GXi_SetMasterBrightness (`0x02148908`):
    #      `push {lr} ; bl sync_powcnt1_by_scene ; pop {lr} ; b gxi_check_bottom`
    struct.pack_into("<I", arm9_sec0, gxi_bright_off, 0xE92D4000)  # push {lr}
    arm9_sec0[gxi_bright_off + 4 : gxi_bright_off + 8] = _encode_arm_branch(
        gxi_bright_ram + 4, cave_b_ram, link=True
    )
    struct.pack_into("<I", arm9_sec0, gxi_bright_off + 8, 0xE8BD4000)  # pop {lr}
    arm9_sec0[gxi_bright_off + 12 : gxi_bright_off + 16] = _encode_arm_branch(
        gxi_bright_ram + 12, cave_a_ram, link=False
    )

    #    - VBlank callback tail (`0x02037814`): `b vblank_tail_hook` (runs AFTER `blx r1`):
    arm9_sec0[vblank_tail_off : vblank_tail_off + 4] = _encode_arm_branch(
        ram_base + vblank_tail_off, vblank_tail_hook_ram, link=False
    )

    #    - Mask out X (0x0400) from PAD_Read (`0x00002fff` -> `0x00002bff`) so Hold-X map peek
    #      never fires or drops items during a race:
    struct.pack_into("<I", arm9_sec0, pad_mask_1_off, 0x00002BFF)
    struct.pack_into("<I", arm9_sec0, pad_mask_2_off, 0x00002BFF)
    struct.pack_into("<I", arm9_sec0, pad_mask_3_off, 0x00002BFF)
    struct.pack_into("<I", arm9_sec0, pad_mask_4_off, 0x00002BFF)


class MarioKartDSPatch(GamePatch):
    name = "Mario Kart DS"
    supported_game_codes = ("AMCE",)

    def apply(self, input_rom: Path, output_rom: Path) -> None:
        rom = ndspy.rom.NintendoDSRom.fromFile(str(input_rom))
        if rom.version != 0:
            raise ValueError(
                f"Unsupported Mario Kart DS revision {rom.version}; only Rev 0 is supported."
            )

        arm9 = rom.loadArm9()
        sec0 = bytearray(arm9.sections[0].data)
        patch_mario_kart_arm9(sec0, arm9.sections[0].ramAddress)
        arm9.sections[0].data = bytes(sec0)
        rom.arm9 = arm9.save(compress=True)

        output_rom.parent.mkdir(parents=True, exist_ok=True)
        rom.saveToFile(str(output_rom))
