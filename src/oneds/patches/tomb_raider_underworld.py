"""OneDS patch module for Tomb Raider: Underworld (YX8E)."""

from __future__ import annotations

from pathlib import Path
import struct

import ndspy.rom

from oneds.patches.base import GamePatch
from oneds.patches.nsmb import _ArmBuilder, _find_unique


def _decode_thumb_bl_target(buf: bytearray, bl_off: int) -> int:
    """Decode the byte-offset target of a 32-bit Thumb BL instruction at bl_off."""
    hi, lo = struct.unpack_from("<HH", buf, bl_off)
    if (hi & 0xF800) != 0xF000 or (lo & 0xF800) != 0xF800:
        raise ValueError(f"Expected Thumb BL at {bl_off:#x}, got {hi:#06x} {lo:#06x}")
    imm22 = ((hi & 0x7FF) << 11) | (lo & 0x7FF)
    if imm22 & (1 << 21):
        imm22 -= 1 << 22
    return bl_off + 4 + (imm22 << 1)


def _encode_thumb_blx_arm(src_addr: int, dst_arm_addr: int) -> bytes:
    """Encode a 32-bit Thumb BLX instruction jumping to a 4-byte-aligned ARM address."""
    if dst_arm_addr & 3:
        raise ValueError(f"Thumb BLX ARM target must be 4-byte aligned: {dst_arm_addr:#x}")
    base = (src_addr + 4) & ~3
    delta = dst_arm_addr - base
    if delta < -(1 << 22) or delta >= (1 << 22):
        raise ValueError(f"Thumb BLX target out of range: {delta:#x}")
    hi = 0xF000 | ((delta >> 12) & 0x7FF)
    lo = 0xE800 | ((delta >> 1) & 0x7FE)
    return struct.pack("<HH", hi, lo)


def patch_title_to_profiles_on_top(
    arm9_sec0: bytearray, ram_base: int = 0x02000000
) -> dict[str, int]:
    """Show only the Lara Croft + Title logo on the top screen first, then swap
    the Profiles/Main Menu PDA onto the top screen when A or Start is pressed.

    Hooks 3 Thumb call sites in ARM9:
    1. MenuScene.DoStartScene end (`bl profiler_pop`): enter `title_waiting = 1`,
       hide bottom screen (`REG_DISPCNT_SUB`), keep Title Screen on top.
    2. MenuScene.Update (`bl BaseMenuScene::Update`):
       - While `title_waiting == 1`, keep Title on top, keep bottom blank, skip
         Profiles menu input, and wait for a fresh A (bit 0) or Start (bit 3)
         press on `REG_KEYINPUT` (`0x04000130`).
       - On A or Start, set `title_waiting = 0`, blank Main, restore Sub, and
         swap Sub -> Top (`REG_POWCNT1 &= ~0x8000`) so Profiles/Main Menu runs
         on the top screen.
    3. Application::StopMenuScene end (`bl cleanup`): restore `REG_POWCNT1 |= 0x8000`
       and Main `REG_DISPCNT` when leaving MenuScene into gameplay.
    """
    # 1. Locate dead RunSaveTests + TestSave + TestLoad debug block (0x0202e48c..0x0202e6c0, 564B):
    #    Match the unique sequence inside TestSave and walk back to RunSaveTests's `push {r4, lr}` (0xB510)
    #    at `test_save_fn_off - 0x4C`.
    test_save_anchor = _find_unique(
        arm9_sec0,
        struct.pack("<6H", 0x2101, 0xE000, 0x2100, 0x4817, 0xF070, 0xFC6F),
        "TestSave debug function anchor",
    )
    test_save_fn_off = arm9_sec0.rfind(
        struct.pack("<H", 0xB5F0), test_save_anchor - 0x200, test_save_anchor
    )
    if test_save_fn_off == -1:
        raise ValueError("Could not find TestSave function prologue")
    cave_fn_off = arm9_sec0.rfind(
        struct.pack("<H", 0xB510), test_save_fn_off - 0x60, test_save_fn_off
    )
    if cave_fn_off == -1:
        raise ValueError("Could not find RunSaveTests function prologue")
    # Put Thumb `bx lr` (0x4770) + NOP (0x46C0) at entry, align ARM cave to 4 bytes (560B available):
    struct.pack_into("<HH", arm9_sec0, cave_fn_off, 0x4770, 0x46C0)
    cave_off = (cave_fn_off + 4 + 3) & ~3
    cave_ram = ram_base + cave_off

    # 2. Locate MenuScene.DoStartScene end (`add r1, sp, #0x78 ; bl #0x20a3790 ; add sp, #0x98 ; pop {r3-r7, pc}`):
    start_pat_off = _find_unique(
        arm9_sec0,
        struct.pack("<2H", 0xA91E, 0xF064),  # add r1, sp, #0x78 ; bl hi
        "MenuScene.DoStartScene exit call",
    )
    start_bl_off = start_pat_off + 2
    orig_start_target_thumb = (ram_base + _decode_thumb_bl_target(arm9_sec0, start_bl_off)) | 1

    # 3. Locate MenuScene.Update call to BaseMenuScene::Update (`adds r0, r5, #0 ; bl #0x205a170 ; bl #0x20a3710`):
    #    Anchor on `movs r0, #0xd9 ; movs r1, #0 ; lsls r0, r0, #2 ; strb r1, [r5, r0] ; b +4 ; adds r0, r5, #0`
    upd_pat_off = _find_unique(
        arm9_sec0,
        struct.pack("<6H", 0x20D9, 0x2100, 0x0080, 0x5429, 0xE002, 0x1C28),
        "MenuScene.Update BaseMenuScene::Update call",
    )
    upd_bl_off = upd_pat_off + 12
    orig_upd_target_thumb = (ram_base + _decode_thumb_bl_target(arm9_sec0, upd_bl_off)) | 1

    # 4. Locate Application::StopMenuScene end (`bl #0x2023f74 ; bl #0x209d51c ; pop {r3, pc}`):
    stop_pat_off = _find_unique(
        arm9_sec0,
        struct.pack("<6H", 0xF07E, 0xFCEC, 0xF07F, 0xEC12, 0xF7FF, 0xF91A),
        "Application::StopMenuScene exit call",
    )
    stop_bl_off = stop_pat_off + 12
    orig_stop_target_thumb = (ram_base + _decode_thumb_bl_target(arm9_sec0, stop_bl_off)) | 1

    # 5. Locate Chapter Splash / Intro hooks (`data://splash/%s.txr` scene):
    #    - DoStartScene end (`0x02066de0: bl #0x20a3790`)
    #    - Update Start/A press (`0x0206691a: bl #0x20638cc` = FinishSplash)
    #    - Update per-frame (`0x02066946: bl #0x2042f30`)
    splash_start_pat = _find_unique(
        arm9_sec0,
        struct.pack("<6H", 0xF03C, 0xFC99, 0xA914, 0xF03C, 0xFCD6, 0xB049),
        "Chapter Splash DoStartScene exit call",
    )
    splash_start_bl_off = splash_start_pat + 6
    orig_splash_start_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, splash_start_bl_off)
    ) | 1

    splash_press_pat = _find_unique(
        arm9_sec0,
        struct.pack("<7H", 0x31FF, 0x1C10, 0x4208, 0xD002, 0x1C28, 0xF7FC, 0xFFD7),
        "Chapter Splash Start/A FinishSplash call",
    )
    splash_press_bl_off = splash_press_pat + 10
    orig_splash_finish_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, splash_press_bl_off)
    ) | 1

    splash_frame_pat = _find_unique(
        arm9_sec0,
        struct.pack("<7H", 0x2013, 0x0100, 0x1828, 0xA90F, 0xF7DC, 0xFAF3, 0x2049),
        "Chapter Splash Update per-frame call",
    )
    splash_frame_bl_off = splash_frame_pat + 8
    orig_splash_frame_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, splash_frame_bl_off)
    ) | 1

    # 6. Locate BabyLoadingScreen hooks (`StartBabyLoadingScreen` / `StopBabyLoadingScreen`):
    baby_start_pat = _find_unique(
        arm9_sec0,
        struct.pack("<6H", 0xF065, 0xF942, 0xA904, 0xF065, 0xF97F, 0xB006),
        "StartBabyLoadingScreen exit call",
    )
    baby_start_bl_off = baby_start_pat + 6

    baby_stop_pat = _find_unique(
        arm9_sec0,
        struct.pack("<7H", 0xF7E0, 0xF855, 0x2800, 0xD0F8, 0x4802, 0xF7E0, 0xFA66),
        "StopBabyLoadingScreen exit call",
    )
    baby_stop_bl_off = baby_stop_pat + 10
    orig_baby_stop_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, baby_stop_bl_off)
    ) | 1

    # 7. Locate PopupMenu hooks (all tutorial messages, reminders, Continue/Yes/No/OK dialogs):
    #    - PopupMenu::OnExit (`0x02071890: bl #0x20a3710`)
    #    - PopupMenu::Update (`0x020718a8: bl #0x20255e4`)
    popup_exit_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H",
            0xB508, 0x6801, 0x6BC9, 0x4788, 0xF031, 0xFF3E, 0xF032, 0xEE64, 0x4801, 0x2100,
        ),
        "PopupMenu::OnExit hook",
    )
    popup_exit_bl_off = popup_exit_pat + 8
    orig_popup_exit_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, popup_exit_bl_off)
    ) | 1

    popup_upd_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0xB5F8, 0x1C05, 0xF7B3, 0xFE9C, 0x2100, 0xF045, 0xFFF9, 0x6980),
        "PopupMenu::Update hook",
    )
    popup_upd_bl_off = popup_upd_pat + 4
    orig_popup_upd_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, popup_upd_bl_off)
    ) | 1

    # 7b. Locate GXi_SetMasterBrightness(vu16* reg, int brightness) at 0x0201ad7c (Thumb, 32B):
    #     Every VBlank, the engine calls this to write REG_MASTER_BRIGHT (0x0400006C) and
    #     REG_MASTER_BRIGHT_SUB (0x0400106C). Hooking it enforces at the hardware level:
    #       - Whichever engine is on the BOTTOM screen is ALWAYS 100% black (0x8010).
    #       - When Engine B (Profiles / Main Menu / Tutorial / Chapter Intro / Loading) is
    #         on the TOP screen, it is ALWAYS full brightness (0x0000) — no 60Hz flashing
    #         and no tutorial dimming!
    #       - When Engine A (Title / Chapter Image / Gameplay) is on the TOP screen,
    #         normal brightness fades work natively.
    gxi_bright_off = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H",
            0x2900, 0xD102, 0x2100, 0x8001, 0x4770, 0xDD04, 0x2201, 0x0392, 0x4311, 0x8001,
        ),
        "GXi_SetMasterBrightness VBlank brightness writer",
    )

    # 7c. Locate Cave B: dead TestSave/TestLoad debug format strings (292 bytes, 4-byte aligned,
    #     referenced ONLY by TestSave/TestLoad which are already stubbed out in Cave A):
    cave_b_off = _find_unique(
        arm9_sec0,
        b"===== TestSave Profile %d =====\n",
        "TestSave/TestLoad dead format strings cave",
    )
    if cave_b_off & 3:
        raise ValueError(f"Cave B is not 4-byte aligned: {cave_b_off:#x}")
    cave_b_ram = ram_base + cave_b_off

    # 7d. Locate GX_SetMasterBrightness (ARM) and the 4 ScopedPause enter/exit dim sites
    #     (used by the in-game Start Menu, Options/Objectives/Relics submenus, and PopupMenu):
    gx_set_bright_off = _find_unique(
        arm9_sec0,
        struct.pack("<3I", 0xE59F1004, 0xE581000C, 0xE12FFF1E),
        "GX_SetMasterBrightness ARM function",
    )
    gx_set_bright_arm = ram_base + gx_set_bright_off

    pause_ctor_enter_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<9H", 0xF088, 0xE9D2, 0x2800, 0xD125, 0x2007, 0x43C0, 0xF088, 0xE9BC, 0xE020
        ),
        "ScopedPause ctor pause/dim call",
    )
    pause_ctor_enter_blx = pause_ctor_enter_pat + 12

    pause_ctor_exit_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H", 0xF088, 0xE9B4, 0x2107, 0x43C9, 0x4288, 0xD102, 0x2000, 0xF088, 0xE99C, 0xA802
        ),
        "ScopedPause ctor unpause/undim call",
    )
    pause_ctor_exit_blx = pause_ctor_exit_pat + 14

    pause_dtor_enter_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<9H", 0xF088, 0xE968, 0x2800, 0xD125, 0x2007, 0x43C0, 0xF088, 0xE952, 0xE020
        ),
        "ScopedPause dtor stay-paused/dim call",
    )
    pause_dtor_enter_blx = pause_dtor_enter_pat + 12

    pause_dtor_exit_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H", 0xF088, 0xE94A, 0x2107, 0x43C9, 0x4288, 0xD102, 0x2000, 0xF088, 0xE932, 0xA802
        ),
        "ScopedPause dtor unpause/undim call",
    )
    pause_dtor_exit_blx = pause_dtor_exit_pat + 14

    # 7e. Locate Cave C: dead DumpMemory ARM debug function (0x020a3da4..0x020a4018, 624B,
    #     only prints to no-op OS_Printf @ 0x0209eef0). Stub entry with `bx lr` -> 620B ARM cave:
    dump_mem_off = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0xE92D4FF8, 0xE24DD060, 0xE1A04000, 0xE59F0260),
        "DumpMemory dead debug function (Cave C)",
    )
    struct.pack_into("<I", arm9_sec0, dump_mem_off, 0xE12FFF1E)  # bx lr
    cave_c_off = dump_mem_off + 4
    cave_c_ram = ram_base + cave_c_off

    # 7f. Locate PuzzleBase::DoUpdateScene (`add r3, sp, #8 ; blx r4`) and PuzzleBase::Shutdown:
    #     Every touch-screen puzzle (Tangram, Shiva, Xibalba, Serpent, Helheim, Niflheim,
    #     Sun/Moon/Eye Plinths, Bat, Rescue, RescueZip) uses PuzzleBase::DoUpdateScene,
    #     whereas TransitionPuzzle / MoviePuzzle / CreditsPuzzle do NOT.
    puzzle_upd_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0x1C28, 0x6804, 0x1C32, 0x34AC, 0x6824, 0xAB02, 0x47A0, 0x1C28),
        "PuzzleBase::DoUpdateScene OnUpdate call",
    )
    puzzle_upd_hook_off = puzzle_upd_pat + 10

    puzzle_shut_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0xE800, 0x2800, 0xD100, 0x2400, 0x1C20, 0xF7C3, 0xFCC6, 0xB003),
        "PuzzleBase::Shutdown exit call",
    )
    puzzle_shut_bl_off = puzzle_shut_pat + 10
    orig_puzzle_shut_tail_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, puzzle_shut_bl_off)
    ) | 1
    puzzle_shut_fn_off = arm9_sec0.rfind(
        struct.pack("<H", 0xB578), puzzle_shut_pat - 0xA0, puzzle_shut_pat
    )
    if puzzle_shut_fn_off == -1:
        raise ValueError("Could not find PuzzleBase::Shutdown prologue")
    puzzle_shut_fn_thumb = (ram_base + puzzle_shut_fn_off) | 1

    # 7g. Locate shared puzzle victory animation trigger (0x02061f68, called by all 8 touch
    #     puzzles right when solved to play the top-screen 3D victory/door animation) and
    #     Cave D (144B of dead debug printf strings, 4-byte aligned):
    puzzle_anim_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0xB578, 0xB083, 0x490E, 0x1C05, 0xA800, 0xF07F, 0xFDD9, 0xA802),
        "Shared puzzle solved victory animation trigger",
    )
    puzzle_anim_bl_off = puzzle_anim_pat + 10
    orig_puzzle_anim_target_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, puzzle_anim_bl_off)
    ) | 1

    cave_d_off = _find_unique(
        arm9_sec0,
        b"%s:%d %p[%d] %.32s : before it!\n\x00\x00\x00\x00" * 4,
        "Dead debug printf strings cave (Cave D)",
    )
    if cave_d_off & 3:
        raise ValueError(f"Cave D is not 4-byte aligned: {cave_d_off:#x}")
    cave_d_ram = ram_base + cave_d_off

    # 7h. Locate SELECT Item Screen / Pause / Hint (SELECT+A) hooks & Cave E
    #     (444B of dead DumpMemory format strings @ 0x021292dc..0x02129498):
    hint_check_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0x5C28, 0x2800, 0xD114, 0x1C30, 0xF000, 0xFA76, 0x2800, 0xD00F),
        "GameScene::Update SELECT Hint check",
    )
    hint_check_bl_off = hint_check_pat + 8

    game_pause_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0x22B2, 0x0092, 0x58A9, 0x2002, 0x4208, 0xD008, 0x2000, 0x3A78),
        "GameScene::Update pause flags check",
    )
    game_pause_hook_off = game_pause_pat + 4

    weapon_upd_pat = _find_unique(
        arm9_sec0,
        struct.pack("<8H", 0x1C05, 0xF7B5, 0xF985, 0x2100, 0xF047, 0xFAE2, 0x6A80, 0x6807),
        "WeaponMenu::Update GetInputDevice call",
    )
    weapon_upd_bl_off = weapon_upd_pat + 8
    orig_weapon_get_input_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, weapon_upd_bl_off)
    ) | 1

    # 7i. Locate WeaponMenu::Update idle-dimming branch (0x020705d2: bge #0x2070636 -> b #0x2070636):
    #     Originally dims the bottom-screen WeaponMenu via G2S_SetBlendBrightness after idle frames.
    weapon_dim_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<14H",
            0x2029, 0x6DA9, 0x43C0, 0x4281, 0xDD01, 0x1E48, 0x65A8,
            0x2029, 0x6DAC, 0x43C0, 0x4284, 0xDB32, 0x2C00, 0xDA30,
        ),
        "WeaponMenu::Update idle dimming branch",
    )
    weapon_dim_branch_off = weapon_dim_pat + 26

    # 7j. Locate Dual-3D flag (0x0212b00c), GX_SetDispSelect (0x020bb44c, called every VBlank
    #     by the ITCM Dual-3D handler for XibalbaPuzzle), and BatPuzzle vtable (0x0211e4fc):
    is_screen_3d_off = _find_unique(
        arm9_sec0,
        struct.pack("<6I", 0xE92D4010, 0xE59F1030, 0xE1A04000, 0xE5D10000, 0xE3500000, 0x1A000004),
        "IsScreen3D dual_3d_flag reader",
    )
    dual_3d_flag_ram = struct.unpack_from("<I", arm9_sec0, is_screen_3d_off + 0x3C)[0]

    gx_disp_sel_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<I8H",
            dual_3d_flag_ram,
            0x4B03, 0x4904, 0x881A, 0x03C0, 0x4011, 0x4308, 0x8018, 0x4770,
        ),
        "Dual-3D GX_SetDispSelect (0x020bb44c)",
    )
    gx_disp_sel_off = gx_disp_sel_pat + 4

    bat_vtable_pat = _find_unique(
        arm9_sec0,
        struct.pack("<4I", 0x020613E9, 0x02061425, 0x00000000, 0x00000000)
        + struct.pack("<2I", 0x0206E85D, 0x0206E9ED),
        "BatPuzzle vtable",
    )
    bat_vtable_ram = ram_base + bat_vtable_pat + 0x10

    # 7k. Locate SerpentPuzzle initial orb count (`0x0208c8d2: movs r1, #0x64` = 100 orbs)
    #     and reduce to 15 orbs (`movs r1, #15`) so Helheim Serpent is comfortable on D-pad:
    serpent_orbs_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H",
            0x486D, 0x1820, 0xF06A, 0xFDA6, 0x486C, 0x2164, 0x5021, 0x2100, 0x1D00, 0x5021,
        ),
        "SerpentPuzzle initial orb count (100 -> 15)",
    )
    serpent_orbs_mov_off = serpent_orbs_pat + 10

    # 7l. Locate BootLogoWaitFrame VBlankWait (`0x02023186: bl #0x20b98e4`),
    #     BabyLoadingScreenThread post-load 16-frame fade-out (`0x0203e3a0: cmp r0, #0x10`),
    #     and FadeIn / FadeOut 16-frame step instructions (`0x020bc048` / `0x020bc0c0`):
    boot_logo_wait_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<10H",
            0x2102, 0xF000, 0xF808, 0x7C20, 0x2800, 0xD101, 0xF096, 0xFBAD, 0xB003, 0xBD18,
        ),
        "BootLogoWaitFrame VBlankWait call",
    )
    boot_logo_bl_off = boot_logo_wait_pat + 12
    orig_boot_logo_vblank_thumb = (
        ram_base + _decode_thumb_bl_target(arm9_sec0, boot_logo_bl_off)
    ) | 1

    baby_exit_fade_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<9H",
            0xF7E0, 0xFB08, 0x2E00, 0xD1AC, 0x1C20, 0x1C64, 0x2810, 0xDBA8, 0x2201,
        ),
        "BabyLoadingScreenThread post-load fade-out loop",
    )
    baby_exit_cmp_off = baby_exit_fade_pat + 12

    fade_in_pat = _find_unique(
        arm9_sec0,
        struct.pack("<5I", 0xFAFD8E3B, 0xFAFD5B97, 0xE2855001, 0xE3550000, 0xDAFFFFEA),
        "FadeIn brightness step",
    )
    fade_in_step_off = fade_in_pat + 8

    fade_out_pat = _find_unique(
        arm9_sec0,
        struct.pack("<5I", 0xFAFD8E1D, 0xFAFD5B79, 0xE2444001, 0xE1540008, 0xAAFFFFEA),
        "FadeOut brightness step",
    )
    fade_out_step_off = fade_out_pat + 8

    cave_f_off = _find_unique(
        arm9_sec0,
        b"%s:%d %p %.32s : validate failed!\n\x00\x00"
        b"%s:%d %p %.32s : validate failed!\n\x00\x00"
        b"Header Guard Invalid : %08x = %08x\x00\x00"
        b"%s:%d %p %.32s : validate failed!\n\x00\x00"
        b"Memory Usage: %d/%d : %g efficiency\x00",
        "Dead debug validation/memory printf strings cave (Cave F)",
    )
    if cave_f_off & 3:
        raise ValueError(f"Cave F is not 4-byte aligned: {cave_f_off:#x}")
    cave_f_ram = ram_base + cave_f_off

    cave_e_off = _find_unique(
        arm9_sec0,
        b"===================================================\n\x00\x00\x00\x00"
        b"===============   MEMORY DUMP  ====================\n",
        "DumpMemory dead format strings cave (Cave E)",
    )
    if cave_e_off & 3:
        raise ValueError(f"Cave E is not 4-byte aligned: {cave_e_off:#x}")
    cave_e_ram = ram_base + cave_e_off

    # 8. Assemble all ARM handlers in the 560-byte RunSaveTests+TestSave+TestLoad cave:
    asm = _ArmBuilder(cave_ram)

    # --- on_menu_scene_start ---
    asm.label("on_menu_scene_start")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.w(0xE3A00001)  # mov r0, #1
    asm.str_label(0, "title_waiting")
    asm.str_label(0, "in_menu_scene")
    # Seed prev_pressed from REG_KEYINPUT so held buttons don't skip Title:
    asm.bl("read_keys")
    asm.str_label(0, "prev_pressed")
    # Hide Sub screen & ensure Main (Title) is on TOP:
    asm.bl("show_title_on_top")
    asm.label("tail_orig_start")
    asm.ldr_label(12, "lit_orig_start")
    asm.label("call_ip_and_ret")
    asm.w(0xE8BD000F)  # pop {r0, r1, r2, r3}
    asm.w(0xE12FFF3C)  # blx ip
    asm.w(0xE8BD8000)  # pop {pc}

    # --- on_menu_scene_update ---
    asm.label("on_menu_scene_update")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.ldr_label(1, "title_waiting")
    asm.w(0xE3510000)  # cmp r1, #0
    asm.b("profiles_active", cond=0x0)

    # title_waiting == 1: keep Title on top, bottom blank, poll A (0x1) | Start (0x8)
    asm.bl("show_title_on_top")
    asm.bl("read_keys")
    asm.ldr_label(3, "prev_pressed")
    asm.str_label(0, "prev_pressed")
    asm.w(0xE1C00003)  # bic r0, r0, r3 (newly pressed)
    asm.w(0xE3100009)  # tst r0, #9 (A | Start)
    asm.w(0x08BD800F)  # popeq {r0, r1, r2, r3, pc} (stay on Title Screen)

    # A or Start pressed -> switch to Profiles on TOP screen (skip 1 frame of menu update)
    asm.w(0xE3A00000)  # mov r0, #0
    asm.str_label(0, "title_waiting")
    asm.bl("show_profiles_on_top")
    asm.w(0xE8BD800F)  # pop {r0, r1, r2, r3, pc}

    # title_waiting == 0: keep Profiles on top, bottom blank, run BaseMenuScene::Update
    asm.label("profiles_active")
    asm.bl("show_profiles_on_top")
    asm.ldr_label(12, "lit_orig_upd")
    asm.b("call_ip_and_ret")

    # --- on_menu_scene_stop ---
    asm.label("on_menu_scene_stop")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.w(0xE3A00000)  # mov r0, #0
    asm.str_label(0, "title_waiting")
    asm.str_label(0, "in_menu_scene")
    asm.str_label(0, "in_pause_menu")
    asm.bl("restore_main_on_top")
    asm.ldr_label(12, "lit_orig_stop")
    asm.b("call_ip_and_ret")

    # --- Helper: restore_main_on_top (Main on TOP bright, Sub pure black on BOTTOM) ---
    asm.label("restore_main_on_top")
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.w(0xE3A02000)  # mov r2, #0 (normal brightness)
    asm.w(0xE1C026BC)  # strh r2, [r0, #0x6c] (REG_MASTER_BRIGHT = 0)
    asm.b("black_sub_and_main_top")

    # --- Helper: show_title_on_top (Main on TOP, Sub pure black on BOTTOM) ---
    asm.label("show_title_on_top")
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.label("black_sub_and_main_top")
    asm.w(0xE2801A01)  # add r1, r0, #0x1000
    asm.w(0xE3A02902)  # mov r2, #0x8000
    asm.w(0xE3822010)  # orr r2, r2, #0x10 (0x8010 = black)
    asm.w(0xE1C126BC)  # strh r2, [r1, #0x6c] (REG_MASTER_BRIGHT_SUB = black)
    asm.w(0xE3A02902)  # mov r2, #0x8000 (Main -> Top)
    asm.label("powcnt_apply")
    asm.w(0xE2801C03)  # add r1, r0, #0x300
    asm.w(0xE1D130B4)  # ldrh r3, [r1, #4] (REG_POWCNT1)
    asm.w(0xE3C33902)  # bic r3, r3, #0x8000
    asm.w(0xE1833002)  # orr r3, r3, r2
    asm.w(0xE1C130B4)  # strh r3, [r1, #4]
    asm.w(0xE12FFF1E)  # bx lr

    # --- Helper: show_profiles_on_top (Sub on TOP bright, Main pure black on BOTTOM) ---
    asm.label("show_profiles_on_top")
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.w(0xE2801A01)  # add r1, r0, #0x1000
    asm.w(0xE3A02000)  # mov r2, #0 (full brightness)
    asm.w(0xE1C126BC)  # strh r2, [r1, #0x6c] (REG_MASTER_BRIGHT_SUB = 0 -> immediate bright!)
    asm.w(0xE3A02902)  # mov r2, #0x8000
    asm.w(0xE3822010)  # orr r2, r2, #0x10 (0x8010 = black)
    asm.w(0xE1C026BC)  # strh r2, [r0, #0x6c] (REG_MASTER_BRIGHT = black -> immediate black!)
    asm.w(0xE3A02000)  # mov r2, #0 (Sub -> Top)
    asm.b("powcnt_apply")

    # --- Helper: read_keys -> r0 = active-high pressed bits (0..7: A/B/Sel/Start/D-pad) ---
    asm.label("read_keys")
    asm.w(0xE3A01301)  # mov r1, #0x04000000
    asm.w(0xE2812C01)  # add r2, r1, #0x100
    asm.w(0xE1D203B0)  # ldrh r0, [r2, #0x30] (REG_KEYINPUT)
    asm.w(0xE1E00000)  # mvn r0, r0
    asm.w(0xE20000FF)  # and r0, r0, #0xff
    asm.w(0xE12FFF1E)  # bx lr

    # --- Chapter Splash: on_splash_start ---
    #   If splash name at [r4 + 0x1ac] starts with 'b' ("black.txr", e.g. "One week earlier..."):
    #     skip the empty black image stage -> stage 2 (show text on TOP immediately!).
    #   Otherwise (real chapter artwork): stage 1 (Image on TOP, Intro text blacked out).
    asm.label("on_splash_start")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.w(0xE5D411AC)  # ldrb r1, [r4, #0x1ac] (first char of splash name)
    asm.w(0xE3510062)  # cmp r1, #'b' ("black.txr")
    asm.w(0x13A00001)  # movne r0, #1 (real artwork -> stage 1)
    asm.w(0x03A00002)  # moveq r0, #2 ("black" -> stage 2, text on TOP immediately)
    asm.str_label(0, "splash_stage")
    asm.bl("show_title_on_top", cond=0x1)
    asm.bl("show_profiles_on_top", cond=0x0)
    asm.b("tail_orig_start")

    # --- Chapter Splash: on_splash_press ---
    #   stage 1 (Image)  -> stage 2 (Intro on TOP, waiting for button release)
    #   stage 2 (held)   -> ignore until button released in on_splash_frame
    #   stage 3 (Intro)  -> stage 0 (restore Main on TOP & finish into gameplay)
    asm.label("on_splash_press")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.ldr_label(1, "splash_stage")
    asm.w(0xE3510002)  # cmp r1, #2 (still holding button from stage 1 -> ignore!)
    asm.w(0x08BD800F)  # popeq {r0, r1, r2, r3, pc}
    asm.w(0xE3510001)  # cmp r1, #1
    asm.b("splash_finish", cond=0x1)
    asm.w(0xE3A01002)  # mov r1, #2
    asm.str_label(1, "splash_stage")
    asm.bl("show_profiles_on_top")
    asm.w(0xE8BD800F)  # pop {r0, r1, r2, r3, pc}

    asm.label("splash_finish")
    asm.w(0xE3A01000)  # mov r1, #0
    asm.str_label(1, "splash_stage")
    asm.bl("restore_main_on_top")
    asm.ldr_label(12, "lit_splash_finish")
    asm.b("call_ip_and_ret")

    # --- Chapter Splash: on_splash_frame (keep unused screen blacked out + debounce release) ---
    asm.label("on_splash_frame")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.ldr_label(1, "splash_stage")
    asm.w(0xE3510001)  # cmp r1, #1
    asm.bl("show_title_on_top", cond=0x0)
    asm.b("sf_done", cond=0x0)
    asm.w(0xE3510002)  # cmp r1, #2
    asm.b("sf_done", cond=0xB)  # blt sf_done (stage 0)
    # stage 2 or 3: keep Introduction text on TOP screen
    asm.bl("show_profiles_on_top")
    asm.ldr_label(1, "splash_stage")
    asm.w(0xE3510002)  # cmp r1, #2
    asm.b("sf_done", cond=0x1)
    asm.bl("read_keys")
    asm.w(0xE3100009)  # tst r0, #9 (A | Start still held?)
    asm.w(0x03A01003)  # moveq r1, #3 (released -> ready for 2nd press!)
    asm.str_label(1, "splash_stage", cond=0x0)

    asm.label("sf_done")
    asm.ldr_label(12, "lit_splash_frame")
    asm.b("call_ip_and_ret")

    # --- BabyLoadingScreen: on_baby_load_start (swap cyan rune spinner onto TOP screen) ---
    asm.label("on_baby_load_start")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.bl("show_profiles_on_top")
    asm.b("tail_orig_start")

    # --- BabyLoadingScreen: on_baby_load_stop (restore Main onto TOP screen) ---
    asm.label("on_baby_load_stop")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.bl("restore_main_on_top")
    asm.ldr_label(12, "lit_baby_stop")
    asm.b("call_ip_and_ret")

    # --- PopupMenu: on_popup_update (show tutorial/hint/dialog box on TOP screen) ---
    asm.label("on_popup_update")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.bl("show_profiles_on_top")
    asm.ldr_label(12, "lit_popup_upd")
    asm.b("call_ip_and_ret")

    # --- PopupMenu: on_popup_exit (restore gameplay on TOP if not in MenuScene or PauseMenu) ---
    asm.label("on_popup_exit")
    asm.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm.ldr_label(0, "in_menu_scene")
    asm.ldr_label(1, "in_pause_menu")
    asm.w(0xE1900001)  # orrs r0, r0, r1
    asm.bl("restore_main_on_top", cond=0x0)
    asm.ldr_label(12, "lit_popup_exit")
    asm.b("call_ip_and_ret")

    # --- State & literals ---
    asm.label("title_waiting")
    asm.w(0x00000000)
    asm.label("in_menu_scene")
    asm.w(0x00000000)
    asm.label("in_pause_menu")
    asm.w(0x00000000)
    asm.label("prev_pressed")
    asm.w(0x00000000)
    asm.label("splash_stage")
    asm.w(0x00000000)
    asm.label("lit_orig_start")
    asm.w(orig_start_target_thumb)
    asm.label("lit_orig_upd")
    asm.w(orig_upd_target_thumb)
    asm.label("lit_orig_stop")
    asm.w(orig_stop_target_thumb)
    asm.label("lit_splash_finish")
    asm.w(orig_splash_finish_thumb)
    asm.label("lit_splash_frame")
    asm.w(orig_splash_frame_thumb)
    asm.label("lit_baby_stop")
    asm.w(orig_baby_stop_thumb)
    asm.label("lit_popup_upd")
    asm.w(orig_popup_upd_thumb)
    asm.label("lit_popup_exit")
    asm.w(orig_popup_exit_thumb)

    # RunSaveTests + TestSave + TestLoad (0x0202e48c..0x0202e6c0) = 560 bytes available:
    blob = asm.finish(max_bytes=560)
    arm9_sec0[cave_off : cave_off + len(blob)] = blob

    # 8c. Assemble Touch Puzzle Virtual Stylus, OAM Cursor, and Skip Handler in Cave C
    #     (DumpMemory body + literal pool: 0x020a3da8..0x020a4054 = 684 bytes available):
    asm_c = _ArmBuilder(cave_c_ram)

    # --- on_touch_puzzle_update(r0=this, r1=touch, r2=buttons, r4=OnUpdate, sp+8=&mic) ---
    asm_c.label("on_touch_puzzle_update")
    asm_c.w(0xE28D3008)  # add r3, sp, #8 (restore replaced instruction: r3 = &mic_value)
    asm_c.w(0xE92D403F)  # push {r0, r1, r2, r3, r4, r5, lr}
    # Read REG_KEYINPUT (0x04000130) -> r5 = active-high bits 0..9:
    asm_c.w(0xE3A00301)  # mov r0, #0x04000000
    asm_c.w(0xE2800C01)  # add r0, r0, #0x100
    asm_c.w(0xE1D053B0)  # ldrh r5, [r0, #0x30]
    asm_c.w(0xE1E05005)  # mvn r5, r5
    asm_c.w(0xE1A05B05)  # lsl r5, r5, #22
    asm_c.w(0xE1A05B25)  # lsr r5, r5, #22 (r5 &= 0x3FF)

    # First frame of touch puzzle? Initialize cursor at center (128, 96) & seed keys.
    # If in_touch_puzzle == 2, the puzzle is solved and playing its Engine A victory animation!
    asm_c.ldr_label(0, "in_touch_puzzle")
    asm_c.w(0xE3500002)  # cmp r0, #2 (victory animation on Engine A?)
    asm_c.b("tp_call_orig", cond=0x0)
    asm_c.w(0xE3500000)  # cmp r0, #0
    asm_c.b("tp_active", cond=0x1)
    asm_c.w(0xE3A00001)  # mov r0, #1
    asm_c.str_label(0, "in_touch_puzzle")
    asm_c.w(0xE3A00080)  # mov r0, #128
    asm_c.str_label(0, "vstylus_x")
    asm_c.w(0xE3A00060)  # mov r0, #96
    asm_c.str_label(0, "vstylus_y")
    asm_c.w(0xE3A00000)  # mov r0, #0
    asm_c.str_label(0, "vstylus_down")
    asm_c.str_label(5, "prev_puzzle_keys")

    asm_c.label("tp_active")
    # Keep puzzle (Engine B) on TOP, or peek at Engine A while X button is held:
    asm_c.ldr_label(12, "lit_c_screen_sync")
    asm_c.w(0xE12FFF3C)  # blx ip

    # Check SELECT (bit 2 = 0x04) fresh press -> Auto-complete / skip touch puzzle!
    asm_c.ldr_label(0, "prev_puzzle_keys")
    asm_c.str_label(5, "prev_puzzle_keys")
    asm_c.w(0xE1C50000)  # bic r0, r5, r0 (newly pressed)
    asm_c.w(0xE3100004)  # tst r0, #4 (Select)
    asm_c.b("tp_no_skip", cond=0x0)
    asm_c.w(0xE3A00000)  # mov r0, #0
    asm_c.str_label(0, "in_touch_puzzle")
    asm_c.ldr_label(12, "lit_c_restore_main")
    asm_c.w(0xE12FFF3C)  # blx ip
    asm_c.w(0xE8BD003F)  # pop {r0, r1, r2, r3, r4, r5}
    asm_c.w(0xE3A01001)  # mov r1, #1 (result = PuzzleFinished / SOLVED!)
    asm_c.ldr_label(12, "lit_c_puzzle_shutdown")
    asm_c.w(0xE12FFF3C)  # blx ip
    asm_c.w(0xE8BD8000)  # pop {pc}

    asm_c.label("tp_no_skip")
    # A (bit 0 = 0x01) or R shoulder (bit 8 = 0x100) held -> simulate microphone blow (*mic = 0x1000):
    asm_c.w(0xE3150001)  # tst r5, #1 (A button)
    asm_c.w(0x03150C01)  # tsteq r5, #0x100 (or R shoulder)
    asm_c.w(0x159D000C)  # ldrne r0, [sp, #12] (&mic_value)
    asm_c.w(0x13A01A01)  # movne r1, #0x1000
    asm_c.w(0x15801000)  # strne r1, [r0]

    # Move virtual stylus with D-pad (2 px/frame; hold L for 4 px/frame;
    # 3x faster in 30fps BatPuzzle aiming: 6 px/frame normal, 12 px/frame with L):
    asm_c.w(0xE3A03002)  # mov r3, #2
    asm_c.w(0xE3150C02)  # tst r5, #0x200 (L shoulder)
    asm_c.w(0x13A03004)  # movne r3, #4
    asm_c.w(0xE59D0000)  # ldr r0, [sp, #0] (this)
    asm_c.w(0xE5900000)  # ldr r0, [r0] (vtable)
    asm_c.ldr_label(1, "lit_c_bat_vtable")
    asm_c.w(0xE1500001)  # cmp r0, r1 (BatPuzzle?)
    asm_c.w(0x00833083)  # addeq r3, r3, r3, lsl #1 (BatPuzzle: 6 px/frame, 12 with L)
    asm_c.ldr_label(0, "vstylus_x")  # r0 = old_x
    asm_c.ldr_label(1, "vstylus_y")  # r1 = old_y
    asm_c.w(0xE1A02000)  # mov r2, r0 (new_x)
    asm_c.w(0xE3150010)  # tst r5, #0x10 (Right)
    asm_c.w(0x10822003)  # addne r2, r2, r3
    asm_c.w(0xE3150020)  # tst r5, #0x20 (Left)
    asm_c.w(0x10422003)  # subne r2, r2, r3
    asm_c.w(0xE3520004)  # cmp r2, #4
    asm_c.w(0xB3A02004)  # movlt r2, #4
    asm_c.w(0xE35200FB)  # cmp r2, #251
    asm_c.w(0xC3A020FB)  # movgt r2, #251
    asm_c.str_label(2, "vstylus_x")

    asm_c.w(0xE1A04001)  # mov r4, r1 (new_y)
    asm_c.w(0xE3150040)  # tst r5, #0x40 (Up)
    asm_c.w(0x10444003)  # subne r4, r4, r3
    asm_c.w(0xE3150080)  # tst r5, #0x80 (Down)
    asm_c.w(0x10844003)  # addne r4, r4, r3
    asm_c.w(0xE3540004)  # cmp r4, #4
    asm_c.w(0xB3A04004)  # movlt r4, #4
    asm_c.w(0xE35400BB)  # cmp r4, #187
    asm_c.w(0xC3A040BB)  # movgt r4, #187
    asm_c.str_label(4, "vstylus_y")

    # Inject virtual stylus into TouchState* (ip = [sp, #4]):
    asm_c.w(0xE59DC004)  # ldr ip, [sp, #4]
    asm_c.ldr_label(3, "vstylus_down")
    asm_c.w(0xE5CC3008)  # strb r3, [ip, #8] (prev_touching)
    asm_c.w(0xE2053001)  # and r3, r5, #1 (A button = curr_touching)
    asm_c.str_label(3, "vstylus_down")
    asm_c.w(0xE5CC3009)  # strb r3, [ip, #9] (curr_touching)
    asm_c.w(0xE1CC32B8)  # strh r3, [ip, #0x28] (raw touch)
    asm_c.w(0xE1CC22B4)  # strh r2, [ip, #0x24] (raw x)
    asm_c.w(0xE1CC42B6)  # strh r4, [ip, #0x26] (raw y)
    asm_c.w(0xE3A03000)  # mov r3, #0 (TP_VALIDITY_VALID)
    asm_c.w(0xE1CC32BA)  # strh r3, [ip, #0x2a] (TPData.validity = 0 so IsValid() returns 1!)
    # delta = (new - old) << 12:
    asm_c.w(0xE0423000)  # sub r3, r2, r0
    asm_c.w(0xE1A03603)  # lsl r3, r3, #12
    asm_c.w(0xE58C301C)  # str r3, [ip, #0x1c]
    asm_c.w(0xE0443001)  # sub r3, r4, r1
    asm_c.w(0xE1A03603)  # lsl r3, r3, #12
    asm_c.w(0xE58C3020)  # str r3, [ip, #0x20]
    # prev_pos = old << 12:
    asm_c.w(0xE1A00600)  # lsl r0, r0, #12
    asm_c.w(0xE1A01601)  # lsl r1, r1, #12
    asm_c.w(0xE58C000C)  # str r0, [ip, #0x0c]
    asm_c.w(0xE58C1010)  # str r1, [ip, #0x10]
    # curr_pos = new << 12:
    asm_c.w(0xE1A02602)  # lsl r2, r2, #12
    asm_c.w(0xE1A04604)  # lsl r4, r4, #12
    asm_c.w(0xE58C2014)  # str r2, [ip, #0x14]
    asm_c.w(0xE58C4018)  # str r4, [ip, #0x18]

    # Call original this->OnUpdate(r0, r1, r2, r3) via r4 and return:
    asm_c.label("tp_call_orig")
    asm_c.w(0xE8BD003F)  # pop {r0, r1, r2, r3, r4, r5}
    asm_c.w(0xE12FFF34)  # blx r4
    asm_c.w(0xE8BD8000)  # pop {pc}

    # --- draw_vstylus_cursor_body (called from Cave E's draw_vstylus_cursor_dispatch) ---
    # Expects: r0=REG_DISPCNT(_SUB), r4=tile_off (0x3F00 or 0x7F00), r5=vram_tile, r6=pal_slot, r7=oam_base,
    #          {r4, r5, r6, r7, lr} already pushed on stack.
    asm_c.label("draw_vstylus_cursor_body")
    # Read REG_DISPCNT(_SUB) & compute tile_idx for tile_off:
    asm_c.w(0xE5901000)  # ldr r1, [r0]
    asm_c.w(0xE3A02005)  # mov r2, #5 (shift = 5 for 2D or 1D-32B)
    asm_c.w(0xE3110010)  # tst r1, #0x10 (1D OBJ mapping?)
    asm_c.w(0x11A03A21)  # lsrne r3, r1, #20
    asm_c.w(0x12033003)  # andne r3, r3, #3
    asm_c.w(0x10822003)  # addne r2, r2, r3
    asm_c.w(0xE1A04234)  # lsr r4, r4, r2 (r4 = tile_idx)
    # Copy 8 words (32B) of arrow bitmap into OBJ VRAM (r5):
    asm_c.w(0xE1A00005)  # mov r0, r5
    asm_c.ldr_label(1, "lit_c_tile_src")
    asm_c.w(0xE3A02008)  # mov r2, #8
    asm_c.label("copy_tile_loop")
    asm_c.w(0xE4913004)  # ldr r3, [r1], #4
    asm_c.w(0xE4803004)  # str r3, [r0], #4
    asm_c.w(0xE2522001)  # subs r2, r2, #1
    asm_c.b("copy_tile_loop", cond=0x1)
    # Write OBJ Palette 15 colors 14 (black) & 15 (yellow / red when A held) to r6:
    asm_c.ldr_label(2, "vstylus_down")
    asm_c.w(0xE3520000)  # cmp r2, #0
    asm_c.ldr_label(1, "lit_c_pal_yellow")
    asm_c.w(0x13A0181F)  # movne r1, #0x001f0000 (color14=black, color15=bright red)
    asm_c.w(0xE5861000)  # str r1, [r6]
    # Find the first unused OAM slot — 0x01000000 (X=256, Y=0 from 0x020b9922),
    # 0x00000000 (zeroed by 0x020bb88c), or ATTR0_DISABLED ((attr0 & 0x300) == 0x200) —
    # shift ONLY entries before it up by 1 (preserving +6 affine params & exact Z-order),
    # and put our cursor at OAM[0] (r7):
    asm_c.w(0xE1A00007)  # mov r0, r7 (oam_base)
    asm_c.w(0xE1D010B4)  # ldrh r1, [r0, #4] (OAM[0].attr2)
    asm_c.w(0xE3C11B3F)  # bic r1, r1, #0xfc00 (mask to tile_idx)
    asm_c.w(0xE1510004)  # cmp r1, r4 (already our cursor at OAM[0]?)
    asm_c.b("write_cursor_oam", cond=0x0)
    asm_c.w(0xE1A01000)  # mov r1, r0 (&OAM[0])
    asm_c.w(0xE280CFFE)  # add ip, r0, #0x3f8 (&OAM[127])
    asm_c.label("find_free_oam")
    asm_c.w(0xE5912000)  # ldr r2, [r1] (attr0 | (attr1 << 16))
    asm_c.w(0xE3520401)  # cmp r2, #0x01000000 (unused OAM from 0x020b9922: X=256, Y=0!)
    asm_c.b("found_free_oam", cond=0x0)
    asm_c.w(0xE3520000)  # cmp r2, #0 (zeroed unused slot from 0x020bb88c?)
    asm_c.b("found_free_oam", cond=0x0)
    asm_c.w(0xE2023C03)  # and r3, r2, #0x300
    asm_c.w(0xE3530C02)  # cmp r3, #0x200 (ATTR0_DISABLED?)
    asm_c.b("found_free_oam", cond=0x0)
    asm_c.w(0xE2811008)  # add r1, r1, #8
    asm_c.w(0xE151000C)  # cmp r1, ip
    asm_c.b("find_free_oam", cond=0x3)  # blo find_free_oam
    asm_c.label("found_free_oam")
    asm_c.w(0xE1510000)  # cmp r1, r0
    asm_c.b("write_cursor_oam", cond=0x0)  # OAM[0] itself is free -> 0 shifts!
    asm_c.label("shift_oam_loop")
    asm_c.w(0xE2411008)  # sub r1, r1, #8
    asm_c.w(0xE5912000)  # ldr r2, [r1] (attr0 + attr1)
    asm_c.w(0xE1D130B4)  # ldrh r3, [r1, #4] (attr2)
    asm_c.w(0xE5812008)  # str r2, [r1, #8]
    asm_c.w(0xE1C130BC)  # strh r3, [r1, #12] (leaves +6 affine param intact!)
    asm_c.w(0xE1510000)  # cmp r1, r0
    asm_c.b("shift_oam_loop", cond=0x8)  # bhi shift_oam_loop
    asm_c.label("write_cursor_oam")
    asm_c.ldr_label(1, "vstylus_y")  # already clamped to 4..187
    asm_c.ldr_label(2, "vstylus_x")
    asm_c.w(0xE1811802)  # orr r1, r1, r2, lsl #16 (word0 = (x << 16) | y)
    asm_c.w(0xE5801000)  # str r1, [r0] (OAM[0] attr0 + attr1)
    asm_c.w(0xE3844A0F)  # orr r4, r4, #0xf000 (pal 15, priority 0, tile_idx)
    asm_c.w(0xE1C040B4)  # strh r4, [r0, #4] (OAM[0] attr2)
    asm_c.w(0xE8BD80F0)  # pop {r4, r5, r6, r7, pc}

    # --- Cave C State & Literals ---
    asm_c.label("in_touch_puzzle")
    asm_c.w(0x00000000)
    asm_c.label("vstylus_x")
    asm_c.w(0x00000080)
    asm_c.label("vstylus_y")
    asm_c.w(0x00000060)
    asm_c.label("vstylus_down")
    asm_c.w(0x00000000)
    asm_c.label("prev_puzzle_keys")
    asm_c.w(0x00000000)
    asm_c.label("lit_c_screen_sync")
    asm_c.w(0x00000000)  # patched below to puzzle_screen_sync in Cave D
    asm_c.label("lit_c_restore_main")
    asm_c.w(asm._labels["restore_main_on_top"])
    asm_c.label("lit_c_puzzle_shutdown")
    asm_c.w(puzzle_shut_fn_thumb)
    asm_c.label("lit_c_tile_src")
    asm_c.w(cave_b_ram)
    asm_c.label("lit_c_pal_yellow")
    asm_c.w(0x03FF0000)
    asm_c.label("lit_c_bat_vtable")
    asm_c.w(bat_vtable_ram)

    blob_c = asm_c.finish(max_bytes=684)
    arm9_sec0[cave_c_off : cave_c_off + len(blob_c)] = blob_c

    # 8b. Assemble cursor tile + VBlank brightness filter + ScopedPause hooks in Cave B (292 bytes):
    asm_b = _ArmBuilder(cave_b_ram)
    # 8x8 4bpp arrow cursor bitmap (32 bytes at cave_b_ram; hotspot at top-left (0,0)):
    # 0 = transparent, E = black outline (pal 15 idx 14), F = yellow/red fill (pal 15 idx 15)
    asm_b.label("cursor_tile_data")
    asm_b.w(0x0000000E)
    asm_b.w(0x000000EE)
    asm_b.w(0x00000EFE)
    asm_b.w(0x0000EFFE)
    asm_b.w(0x000EFFFE)
    asm_b.w(0x00EEEFFE)
    asm_b.w(0x0000EFEE)
    asm_b.w(0x0000EE0E)

    asm_b.label("gxi_set_master_brightness_filter")
    asm_b.w(0xE3A02301)  # mov r2, #0x04000000
    asm_b.w(0xE2822C03)  # add r2, r2, #0x300
    asm_b.w(0xE1D230B4)  # ldrh r3, [r2, #4] (REG_POWCNT1)
    asm_b.w(0xE1A037A3)  # mov r3, r3, lsr #15 (bit 15: 1=Engine A on Top, 0=Engine B on Top)
    asm_b.w(0xE2033001)  # and r3, r3, #1
    asm_b.w(0xE1A02620)  # mov r2, r0, lsr #12 (bit 12: 0=Engine A, 1=Engine B)
    asm_b.w(0xE2022001)  # and r2, r2, #1
    asm_b.w(0xE0322003)  # eors r2, r2, r3 (0 = BOTTOM screen, 1 = TOP screen)
    asm_b.b("gxi_force_black", cond=0x0)
    # TOP screen: if Engine B is on TOP (r3 == 0), force full brightness (0x0000):
    asm_b.w(0xE3530000)  # cmp r3, #0
    asm_b.w(0x03A01000)  # moveq r1, #0
    asm_b.b("gxi_store", cond=0x0)
    # TOP screen with Engine A (r3 == 1): normal -16..+16 -> hardware master bright
    asm_b.w(0xE3510000)  # cmp r1, #0
    asm_b.b("gxi_store", cond=0x0)
    asm_b.b("gxi_pos", cond=0xC)  # bgt gxi_pos
    asm_b.w(0xE2611000)  # rsb r1, r1, #0
    asm_b.w(0xE3811902)  # orr r1, r1, #0x8000
    asm_b.b("gxi_store")
    asm_b.label("gxi_pos")
    asm_b.w(0xE3811901)  # orr r1, r1, #0x4000
    asm_b.label("gxi_store")
    asm_b.w(0xE1C010B0)  # strh r1, [r0] (TOP screen brightness!)
    asm_b.ldr_label(12, "lit_draw_cursor")
    asm_b.w(0xE12FFF1C)  # bx ip (tail-call draw_vstylus_cursor_dispatch with r0 = TOP engine reg)
    asm_b.label("gxi_force_black")
    asm_b.w(0xE3A01902)  # mov r1, #0x8000
    asm_b.w(0xE3811010)  # orr r1, r1, #0x10 (0x8010 = 100% black)
    asm_b.w(0xE1C010B0)  # strh r1, [r0] (BOTTOM screen -> black, skip cursor!)
    asm_b.w(0xE12FFF1E)  # bx lr

    # --- ScopedPause enter (Start Menu / submenus / PopupMenu): swap Sub -> TOP bright ---
    asm_b.label("on_scoped_pause_enter")
    asm_b.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm_b.ldr_label(12, "lit_gx_set_bright")
    asm_b.w(0xE12FFF3C)  # blx ip (preserve game's -8 shadow brightness state)
    asm_b.ldr_label(0, "lit_in_pause_ptr")
    asm_b.w(0xE3A01001)  # mov r1, #1
    asm_b.w(0xE5801000)  # str r1, [r0]
    asm_b.ldr_label(12, "lit_show_profiles")
    asm_b.w(0xE12FFF3C)  # blx ip (Sub -> TOP at 100% bright, Main -> BOTTOM pure black)
    asm_b.w(0xE8BD800F)  # pop {r0, r1, r2, r3, pc}

    # --- ScopedPause exit (return to gameplay): restore Main -> TOP bright ---
    asm_b.label("on_scoped_pause_exit")
    asm_b.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm_b.ldr_label(12, "lit_gx_set_bright")
    asm_b.w(0xE12FFF3C)  # blx ip (restore game's 0 shadow brightness state)
    asm_b.ldr_label(0, "lit_in_pause_ptr")
    asm_b.w(0xE3A01000)  # mov r1, #0
    asm_b.w(0xE5801000)  # str r1, [r0]
    asm_b.ldr_label(12, "lit_restore_main")
    asm_b.w(0xE12FFF3C)  # blx ip (Main -> TOP bright, Sub -> BOTTOM pure black)
    asm_b.w(0xE8BD800F)  # pop {r0, r1, r2, r3, pc}

    # --- on_puzzle_shutdown (clear in_touch_puzzle and restore Main -> TOP) ---
    asm_b.label("on_puzzle_shutdown")
    asm_b.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm_b.ldr_label(0, "lit_in_touch_ptr")
    asm_b.w(0xE5901000)  # ldr r1, [r0]
    asm_b.w(0xE3510000)  # cmp r1, #0
    asm_b.b("ps_tail", cond=0x0)
    asm_b.w(0xE3A01000)  # mov r1, #0
    asm_b.w(0xE5801000)  # str r1, [r0]
    asm_b.ldr_label(12, "lit_restore_main")
    asm_b.w(0xE12FFF3C)  # blx ip
    asm_b.label("ps_tail")
    asm_b.ldr_label(12, "lit_orig_shut_tail")
    asm_b.w(0xE8BD000F)  # pop {r0, r1, r2, r3}
    asm_b.w(0xE12FFF3C)  # blx ip
    asm_b.w(0xE8BD8000)  # pop {pc}

    asm_b.label("lit_draw_cursor")
    asm_b.w(0x00000000)  # patched below to draw_vstylus_cursor_dispatch in Cave E
    asm_b.label("lit_in_touch_ptr")
    asm_b.w(asm_c._labels["in_touch_puzzle"])
    asm_b.label("lit_orig_shut_tail")
    asm_b.w(orig_puzzle_shut_tail_thumb)
    asm_b.label("lit_gx_set_bright")
    asm_b.w(gx_set_bright_arm)
    asm_b.label("lit_in_pause_ptr")
    asm_b.w(asm._labels["in_pause_menu"])
    asm_b.label("lit_show_profiles")
    asm_b.w(asm._labels["show_profiles_on_top"])
    asm_b.label("lit_restore_main")
    asm_b.w(asm._labels["restore_main_on_top"])

    blob_b = asm_b.finish(max_bytes=292)
    arm9_sec0[cave_b_off : cave_b_off + len(blob_b)] = blob_b

    # 8d. Assemble puzzle solved victory-animation switch in Cave D (144 bytes):
    asm_d = _ArmBuilder(cave_d_ram)
    asm_d.label("on_puzzle_solved_anim")
    asm_d.w(0xE92D400F)  # push {r0, r1, r2, r3, lr}
    asm_d.ldr_label(0, "lit_d_in_touch_ptr")
    asm_d.w(0xE3A01002)  # mov r1, #2 (victory animation playing on Engine A!)
    asm_d.w(0xE5801000)  # str r1, [r0]
    asm_d.ldr_label(12, "lit_d_restore_main")
    asm_d.w(0xE12FFF3C)  # blx ip (swap Engine A victory animation onto TOP screen!)
    asm_d.ldr_label(12, "lit_d_orig_anim")
    asm_d.w(0xE8BD000F)  # pop {r0, r1, r2, r3}
    asm_d.w(0xE12FFF3C)  # blx ip
    asm_d.w(0xE8BD8000)  # pop {pc}

    # --- on_hint_check (replaces 0x02033238: bl #0x2033728): returns 1 on fresh SELECT+A ---
    asm_d.label("on_hint_check")
    asm_d.w(0xE3A00301)  # mov r0, #0x04000000
    asm_d.w(0xE2800C01)  # add r0, r0, #0x100
    asm_d.w(0xE1D013B0)  # ldrh r1, [r0, #0x30] (REG_KEYINPUT, active-low)
    asm_d.w(0xE3110005)  # tst r1, #5 (Z=1 iff BOTH A and SELECT are pressed!)
    asm_d.w(0x03A01001)  # moveq r1, #1
    asm_d.w(0x13A01000)  # movne r1, #0
    asm_d.ldr_label(2, "prev_hint_combo")
    asm_d.str_label(1, "prev_hint_combo")
    asm_d.w(0xE1C10002)  # bic r0, r1, r2 (rising edge of SELECT+A)
    asm_d.w(0xE12FFF1E)  # bx lr

    # --- puzzle_screen_sync: Hold X (ButtonState->0x0c & 0x40) to peek at other screen ---
    asm_d.label("puzzle_screen_sync")
    asm_d.w(0xE59D0008)  # ldr r0, [sp, #8] (ButtonState* from on_touch_puzzle_update frame)
    asm_d.w(0xE590100C)  # ldr r1, [r0, #0x0c] (ButtonState->held)
    asm_d.w(0xE3110040)  # tst r1, #0x40 (X button held?)
    asm_d.ldr_label(0, "lit_d_in_touch_ptr")
    asm_d.w(0x13A01003)  # movne r1, #3 (peeking -> hides OAM cursor)
    asm_d.w(0x03A01001)  # moveq r1, #1 (active puzzle -> shows OAM cursor)
    asm_d.w(0xE5801000)  # str r1, [r0]
    asm_d.ldr_label(12, "lit_d_sync_tail")
    asm_d.w(0xE12FFF1C)  # bx ip (tail-call puzzle_screen_sync_tail in Cave E!)

    asm_d.label("prev_hint_combo")
    asm_d.w(0x00000000)
    asm_d.label("lit_d_in_touch_ptr")
    asm_d.w(asm_c._labels["in_touch_puzzle"])
    asm_d.label("lit_d_restore_main")
    asm_d.w(asm._labels["restore_main_on_top"])
    asm_d.label("lit_d_sync_tail")
    asm_d.w(0x00000000)  # patched below to puzzle_screen_sync_tail in Cave E
    asm_d.label("lit_d_orig_anim")
    asm_d.w(orig_puzzle_anim_target_thumb)

    blob_d = asm_d.finish(max_bytes=144)
    arm9_sec0[cave_d_off : cave_d_off + len(blob_d)] = blob_d

    # Patch Cave C's lit_c_screen_sync literal now that Cave D's puzzle_screen_sync address is known:
    sync_lit_off = cave_c_off + (asm_c._labels["lit_c_screen_sync"] - cave_c_ram)
    struct.pack_into("<I", arm9_sec0, sync_lit_off, asm_d._labels["puzzle_screen_sync"])

    # 8e. Assemble SELECT Item Screen (WeaponMenu on TOP + pause + D-pad/A cursor) in Cave E (444 bytes):
    asm_e = _ArmBuilder(cave_e_ram)

    # --- on_gamescene_pause_check (replaces 0x02033200: ldr r1, [r5, r2] ; movs r0, #2) ---
    asm_e.label("on_gamescene_pause_check")
    asm_e.w(0xE7951002)  # ldr r1, [r5, r2] (gameScene->pause_flags)
    asm_e.w(0xE3A00002)  # mov r0, #2
    asm_e.ldr_label(3, "in_item_screen")
    asm_e.w(0xE3530000)  # cmp r3, #0
    asm_e.w(0x13811002)  # orrne r1, r1, #2 (freeze gameplay while Item Screen is open!)
    asm_e.w(0xE12FFF1E)  # bx lr

    # --- on_weapon_menu_update (replaces 0x020702dc: bl #0x20b78a4; r5 = WeaponMenu*) ---
    asm_e.label("on_weapon_menu_update")
    asm_e.w(0xE92D4050)  # push {r4, r6, lr}
    asm_e.ldr_label(12, "lit_e_get_input")
    asm_e.w(0xE12FFF3C)  # blx ip -> r0 = InputDevice*
    asm_e.w(0xE1A06000)  # mov r6, r0 (save return value)
    asm_e.w(0xE5964028)  # ldr r4, [r6, #0x28]
    asm_e.w(0xE5944000)  # ldr r4, [r4] (r4 = TouchState*)
    # Read REG_KEYINPUT -> r1 = held (bits 0..7), r2 = newly pressed:
    asm_e.w(0xE3A00301)  # mov r0, #0x04000000
    asm_e.w(0xE2800C01)  # add r0, r0, #0x100
    asm_e.w(0xE1D013B0)  # ldrh r1, [r0, #0x30]
    asm_e.w(0xE1E01001)  # mvn r1, r1
    asm_e.w(0xE20110FF)  # and r1, r1, #0xff
    asm_e.ldr_label(2, "prev_item_keys")
    asm_e.str_label(1, "prev_item_keys")
    asm_e.w(0xE1C12002)  # bic r2, r1, r2 (newly pressed)

    asm_e.ldr_label(0, "in_item_screen")
    asm_e.w(0xE3500000)  # cmp r0, #0
    asm_e.b("item_open_loop", cond=0x1)

    # Not in Item Screen: open on fresh SELECT without A held:
    asm_e.w(0xE3120004)  # tst r2, #4 (SELECT newly pressed?)
    asm_e.b("item_ret", cond=0x0)
    asm_e.w(0xE3110001)  # tst r1, #1 (A held -> SELECT+A is Hint, not Item Screen!)
    asm_e.b("item_ret", cond=0x1)
    asm_e.w(0xE3A00001)  # mov r0, #1
    asm_e.str_label(0, "in_item_screen")
    asm_e.ldr_label(3, "lit_e_in_touch_ptr")
    asm_e.w(0xE5830000)  # str r0, [r3] (enable OAM cursor!)
    asm_e.w(0xE3A02000)  # mov r2, #0 (don't trigger A/B/D-pad on the open frame)
    asm_e.b("item_draw_and_tap")

    # Item Screen is OPEN:
    asm_e.label("item_open_loop")
    # If holding SELECT and pressing A -> close Item Screen so GameScene opens Hint!
    asm_e.w(0xE3110004)  # tst r1, #4 (SELECT held?)
    asm_e.w(0x13120001)  # tstne r2, #1 (A newly pressed?)
    asm_e.b("item_close_restore", cond=0x1)
    # If B (0x02), SELECT (0x04), or START (0x08) newly pressed -> close Item Screen:
    asm_e.w(0xE312000E)  # tst r2, #0x0e
    asm_e.b("item_navigate", cond=0x0)
    asm_e.label("item_close_restore")
    asm_e.w(0xE3A00000)  # mov r0, #0
    asm_e.str_label(0, "in_item_screen")
    asm_e.ldr_label(3, "lit_e_in_touch_ptr")
    asm_e.w(0xE5830000)  # str r0, [r3] (hide OAM cursor)
    asm_e.w(0xE3120008)  # tst r2, #8 (START pressed -> let Start Menu stay on top!)
    asm_e.b("item_ret", cond=0x1)
    asm_e.ldr_label(12, "lit_e_restore_main")
    asm_e.w(0xE12FFF3C)  # blx ip
    asm_e.b("item_ret")

    # 2D 3x2 grid navigation across the 6 selectable items:
    #   0: Shotgun (80, 50)   | 1: Rifle      (178, 50)
    #   2: Hammer  (110, 95)  | 3: Uzi        (205, 95)
    #   4: Pistols (78, 150)  | 5: Health Bag (178, 146)
    asm_e.label("item_navigate")
    asm_e.ldr_label(0, "item_idx")
    asm_e.w(0xE3120030)  # tst r2, #0x30 (Left | Right -> toggle column 0 <-> 1!)
    asm_e.w(0x12200001)  # eorne r0, r0, #1
    asm_e.w(0xE3120040)  # tst r2, #0x40 (Up -> previous row, wrap 0->2)
    asm_e.b("item_chk_down", cond=0x0)
    asm_e.w(0xE2400002)  # sub r0, r0, #2
    asm_e.w(0xE3500000)  # cmp r0, #0
    asm_e.w(0xB2800006)  # addlt r0, r0, #6
    asm_e.label("item_chk_down")
    asm_e.w(0xE3120080)  # tst r2, #0x80 (Down -> next row, wrap 2->0)
    asm_e.b("item_save_idx", cond=0x0)
    asm_e.w(0xE2800002)  # add r0, r0, #2
    asm_e.w(0xE3500005)  # cmp r0, #5
    asm_e.w(0xC2400006)  # subgt r0, r0, #6
    asm_e.label("item_save_idx")
    asm_e.str_label(0, "item_idx")

    # Keep WeaponMenu on TOP, snap cursor to selected 3x2 grid item, inject tap on fresh A press:
    asm_e.label("item_draw_and_tap")
    asm_e.w(0xE92D0006)  # push {r1, r2} (preserve held, newly across show_profiles_on_top)
    asm_e.ldr_label(12, "lit_e_show_profiles")
    asm_e.w(0xE12FFF3C)  # blx ip
    asm_e.w(0xE8BD0006)  # pop {r1, r2}
    # Load packed (y << 16) | x from item_grid_coords[item_idx]:
    asm_e.ldr_label(0, "item_idx")
    asm_e.ldr_label(3, "lit_e_grid_coords")
    asm_e.w(0xE7930100)  # ldr r0, [r3, r0, lsl #2] -> r0 = (cy << 16) | cx
    asm_e.w(0xE20030FF)  # and r3, r0, #0xff (cx)
    asm_e.w(0xE1A00820)  # lsr r0, r0, #16   (cy)
    asm_e.ldr_label(12, "lit_e_vstylus_x")
    asm_e.w(0xE58C3000)  # str r3, [ip] (vstylus_x)
    asm_e.w(0xE58C0004)  # str r0, [ip, #4] (vstylus_y)
    asm_e.w(0xE2011001)  # and r1, r1, #1 (A held -> red cursor)
    asm_e.w(0xE58C1008)  # str r1, [ip, #8] (vstylus_down)
    # On fresh A press, inject a virtual tap into TouchState* (r4) at (cx, cy):
    asm_e.w(0xE3120001)  # tst r2, #1 (A newly pressed?)
    asm_e.b("item_ret", cond=0x0)
    asm_e.w(0xE3A01000)  # mov r1, #0
    asm_e.w(0xE5C41008)  # strb r1, [r4, #8] (prev_touching = 0)
    asm_e.w(0xE1C412BA)  # strh r1, [r4, #0x2a] (validity = 0)
    asm_e.w(0xE3A01001)  # mov r1, #1
    asm_e.w(0xE5C41009)  # strb r1, [r4, #9] (curr_touching = 1)
    asm_e.w(0xE1C412B8)  # strh r1, [r4, #0x28] (raw touch = 1)
    asm_e.w(0xE1C432B4)  # strh r3, [r4, #0x24] (raw x)
    asm_e.w(0xE1C402B6)  # strh r0, [r4, #0x26] (raw y)
    asm_e.w(0xE1A03603)  # lsl r3, r3, #12
    asm_e.w(0xE1A00600)  # lsl r0, r0, #12
    asm_e.w(0xE5843014)  # str r3, [r4, #0x14] (fx32 curr_x)
    asm_e.w(0xE5840018)  # str r0, [r4, #0x18] (fx32 curr_y)

    asm_e.label("item_ret")
    asm_e.w(0xE1A00006)  # mov r0, r6 (return InputDevice*)
    asm_e.w(0xE8BD8050)  # pop {r4, r6, pc}

    # --- draw_vstylus_cursor_dispatch (r0 = TOP screen REG_MASTER_BRIGHT[_SUB]) ---
    asm_e.label("draw_vstylus_cursor_dispatch")
    asm_e.ldr_label(2, "lit_e_in_touch_ptr")
    asm_e.w(0xE5922000)  # ldr r2, [r2]
    asm_e.w(0xE3520001)  # cmp r2, #1
    asm_e.w(0x112FFF1E)  # bxne lr
    asm_e.w(0xE92D40F0)  # push {r4, r5, r6, r7, lr}
    asm_e.w(0xE3100A01)  # tst r0, #0x1000 (Engine B = Sub, or Engine A = Main?)
    asm_e.w(0xE3C000FF)  # bic r0, r0, #0xff (0x04000000 Main or 0x04001000 Sub)
    asm_e.b("cur_use_main", cond=0x0)
    # Engine B (Sub) on TOP: skip on Dual-3D even VBlanks (Engine B displays captured Main!)
    asm_e.ldr_label(2, "lit_e_dual3d_flag")
    asm_e.w(0xE5D22000)  # ldrb r2, [r2]
    asm_e.w(0xE3520000)  # cmp r2, #0
    asm_e.w(0x18BD80F0)  # popne {r4, r5, r6, r7, pc}
    asm_e.w(0xE3A04C3F)  # mov r4, #0x3F00
    asm_e.ldr_label(5, "lit_e_sub_vram")
    asm_e.ldr_label(6, "lit_e_sub_pal")
    asm_e.ldr_label(7, "lit_e_sub_oam")
    asm_e.b("cur_go_body")
    asm_e.label("cur_use_main")
    # Engine A (Main) on TOP (XibalbaPuzzle odd VBlanks & BatPuzzle):
    asm_e.w(0xE3A04C7F)  # mov r4, #0x7F00
    asm_e.ldr_label(5, "lit_e_main_vram")
    asm_e.ldr_label(6, "lit_e_main_pal")
    asm_e.ldr_label(7, "lit_e_main_oam")
    asm_e.label("cur_go_body")
    asm_e.ldr_label(12, "lit_e_cursor_body")
    asm_e.w(0xE12FFF1C)  # bx ip (tail-call draw_vstylus_cursor_body in Cave C)

    # --- Cave E State & Literals ---
    asm_e.label("in_item_screen")
    asm_e.w(0x00000000)
    asm_e.label("item_idx")
    asm_e.w(0x00000005)  # default to Health Bag (grid slot 5)
    asm_e.label("prev_item_keys")
    asm_e.w(0x00000000)
    asm_e.label("lit_e_get_input")
    asm_e.w(orig_weapon_get_input_thumb)
    asm_e.label("lit_e_show_profiles")
    asm_e.w(asm._labels["show_profiles_on_top"])
    asm_e.label("lit_e_restore_main")
    asm_e.w(asm._labels["restore_main_on_top"])
    asm_e.label("lit_e_in_touch_ptr")
    asm_e.w(asm_c._labels["in_touch_puzzle"])
    asm_e.label("lit_e_vstylus_x")
    asm_e.w(asm_c._labels["vstylus_x"])
    asm_e.label("lit_e_dual3d_flag")
    asm_e.w(dual_3d_flag_ram)
    asm_e.label("lit_e_cursor_body")
    asm_e.w(asm_c._labels["draw_vstylus_cursor_body"])
    asm_e.label("lit_e_sub_vram")
    asm_e.w(0x06603F00)
    asm_e.label("lit_e_sub_pal")
    asm_e.w(0x050007FC)
    asm_e.label("lit_e_sub_oam")
    asm_e.w(0x07000400)
    asm_e.label("lit_e_main_vram")
    asm_e.w(0x06407F00)
    asm_e.label("lit_e_main_pal")
    asm_e.w(0x050003FC)
    asm_e.label("lit_e_main_oam")
    asm_e.w(0x07000000)
    asm_e.label("lit_e_grid_coords")
    asm_e.w(0x00000000)  # patched below to item_grid_coords RAM address
    asm_e.label("item_grid_coords")
    asm_e.w((50 << 16) | 80)    # 0: Shotgun
    asm_e.w((50 << 16) | 178)   # 1: Rifle
    asm_e.w((95 << 16) | 110)   # 2: Hammer (Mjolnir)
    asm_e.w((95 << 16) | 205)   # 3: Uzi
    asm_e.w((150 << 16) | 78)   # 4: Pistols
    asm_e.w((146 << 16) | 178)  # 5: Health Bag

    # Patch lit_e_grid_coords literal with item_grid_coords RAM address:
    lit_idx = (asm_e._labels["lit_e_grid_coords"] - cave_e_ram) // 4
    asm_e._words[lit_idx] = asm_e._labels["item_grid_coords"]

    # Cave E extends across dead DumpMemory + OOM printf strings (0x021292dc..0x0212952c = 592B):
    blob_e = asm_e.finish(max_bytes=592)
    arm9_sec0[cave_e_off : cave_e_off + len(blob_e)] = blob_e

    # 8f. Assemble Dual-3D XibalbaPuzzle & BatPuzzle screen handlers in Cave F (180 bytes):
    asm_f = _ArmBuilder(cave_f_ram)

    # --- on_dual3d_disp_select (replaces GX_SetDispSelect @ 0x020bb44c) ---
    # Called every VBlank by the ITCM Dual-3D handler (XibalbaPuzzle). When actively solving
    # (in_touch_puzzle == 1), inverts r0 so the 3D Mayan Calendar (bottom screen) is ALWAYS
    # shown on the TOP screen across both even/odd Dual-3D VBlanks!
    asm_f.label("on_dual3d_disp_select")
    asm_f.ldr_label(2, "lit_f_in_touch_ptr")
    asm_f.w(0xE5922000)  # ldr r2, [r2]
    asm_f.w(0xE3520001)  # cmp r2, #1
    asm_f.w(0x02200001)  # eoreq r0, r0, #1
    asm_f.w(0xE3A03301)  # mov r3, #0x04000000
    asm_f.w(0xE2833C03)  # add r3, r3, #0x300
    asm_f.w(0xE1D320B4)  # ldrh r2, [r3, #4] (REG_POWCNT1)
    asm_f.w(0xE3C22902)  # bic r2, r2, #0x8000
    asm_f.w(0xE1822780)  # orr r2, r2, r0, lsl #15
    asm_f.w(0xE1C320B4)  # strh r2, [r3, #4]
    asm_f.w(0xE12FFF1E)  # bx lr

    # --- puzzle_screen_sync_tail (r1 = 3 if X-peek else 1, [sp, #0] = PuzzleBase* this) ---
    asm_f.label("puzzle_screen_sync_tail")
    # In Dual-3D (XibalbaPuzzle), ITCM VBlank + on_dual3d_disp_select owns REG_POWCNT1:
    asm_f.ldr_label(0, "lit_f_dual3d_flag")
    asm_f.w(0xE5D00000)  # ldrb r0, [r0]
    asm_f.w(0xE3500000)  # cmp r0, #0
    asm_f.w(0x112FFF1E)  # bxne lr
    # Non-Dual-3D: Engine B is touch screen for normal puzzles, Engine A for BatPuzzle!
    asm_f.w(0xE3510003)  # cmp r1, #3 (X held?)
    asm_f.w(0x03A02001)  # moveq r2, #1 (want Main on top)
    asm_f.w(0x13A02000)  # movne r2, #0 (want Sub on top)
    asm_f.w(0xE59D0000)  # ldr r0, [sp, #0] (this)
    asm_f.w(0xE5900000)  # ldr r0, [r0] (vtable)
    asm_f.ldr_label(3, "lit_f_bat_vtable")
    asm_f.w(0xE1500003)  # cmp r0, r3 (BatPuzzle?)
    asm_f.w(0x02222001)  # eoreq r2, r2, #1 (BatPuzzle: Main is touch screen!)
    asm_f.w(0xE3520000)  # cmp r2, #0
    asm_f.ldr_label(12, "lit_f_restore_main", cond=0x1)
    asm_f.ldr_label(12, "lit_f_show_profiles", cond=0x0)
    asm_f.w(0xE12FFF1C)  # bx ip

    # --- on_boot_logo_wait (replaces 0x02023186: bl #0x20b98e4; r4 = BootLogoState*) ---
    # Pressing A (bit 0) or START (bit 3) sets state->skip_flag ([r4 + 0x10] = 1) so all
    # remaining company logos skip VBlankWait and jump straight to OS_JoinThread -> Title:
    asm_f.label("on_boot_logo_wait")
    asm_f.w(0xE3A00301)  # mov r0, #0x04000000
    asm_f.w(0xE2800C01)  # add r0, r0, #0x100
    asm_f.w(0xE1D013B0)  # ldrh r1, [r0, #0x30] (REG_KEYINPUT, active-low)
    asm_f.w(0xE1E01001)  # mvn r1, r1
    asm_f.w(0xE3110009)  # tst r1, #9 (A | START pressed?)
    asm_f.w(0x13A02001)  # movne r2, #1
    asm_f.w(0x15C42010)  # strbne r2, [r4, #0x10] (BootLogoState->skip_flag = 1)
    asm_f.w(0x112FFF1E)  # bxne lr (skip VBlankWait!)
    asm_f.ldr_label(12, "lit_f_orig_vblank")
    asm_f.w(0xE12FFF1C)  # bx ip (tail-call VBlankWait)

    asm_f.label("lit_f_in_touch_ptr")
    asm_f.w(asm_c._labels["in_touch_puzzle"])
    asm_f.label("lit_f_dual3d_flag")
    asm_f.w(dual_3d_flag_ram)
    asm_f.label("lit_f_bat_vtable")
    asm_f.w(bat_vtable_ram)
    asm_f.label("lit_f_restore_main")
    asm_f.w(asm._labels["restore_main_on_top"])
    asm_f.label("lit_f_show_profiles")
    asm_f.w(asm._labels["show_profiles_on_top"])
    asm_f.label("lit_f_orig_vblank")
    asm_f.w(orig_boot_logo_vblank_thumb)

    blob_f = asm_f.finish(max_bytes=180)
    arm9_sec0[cave_f_off : cave_f_off + len(blob_f)] = blob_f

    # Patch Cave B's lit_draw_cursor and Cave D's lit_d_sync_tail now that Caves E & F are assembled:
    draw_lit_off = cave_b_off + (asm_b._labels["lit_draw_cursor"] - cave_b_ram)
    struct.pack_into("<I", arm9_sec0, draw_lit_off, asm_e._labels["draw_vstylus_cursor_dispatch"])
    sync_tail_off = cave_d_off + (asm_d._labels["lit_d_sync_tail"] - cave_d_ram)
    struct.pack_into("<I", arm9_sec0, sync_tail_off, asm_f._labels["puzzle_screen_sync_tail"])

    # 9. Install all 22 Thumb/ARM hooks:
    #    Dual-3D GX_SetDispSelect (0x020bb44c, 16B Thumb): `ldr r3, [pc, #0] ; bx r3 ; .word target`
    struct.pack_into(
        "<2HI",
        arm9_sec0,
        gx_disp_sel_off,
        0x4B00,
        0x4718,
        asm_f._labels["on_dual3d_disp_select"],
    )
    #    GXi_SetMasterBrightness (leaf Thumb fn): `push {lr} ; blx filter ; pop {pc}` (8 bytes)
    struct.pack_into("<H", arm9_sec0, gxi_bright_off, 0xB500)
    arm9_sec0[gxi_bright_off + 2 : gxi_bright_off + 6] = _encode_thumb_blx_arm(
        ram_base + gxi_bright_off + 2, asm_b._labels["gxi_set_master_brightness_filter"]
    )
    struct.pack_into("<H", arm9_sec0, gxi_bright_off + 6, 0xBD00)
    #    ScopedPause (Start Menu + submenus):
    arm9_sec0[pause_ctor_enter_blx : pause_ctor_enter_blx + 4] = _encode_thumb_blx_arm(
        ram_base + pause_ctor_enter_blx, asm_b._labels["on_scoped_pause_enter"]
    )
    arm9_sec0[pause_ctor_exit_blx : pause_ctor_exit_blx + 4] = _encode_thumb_blx_arm(
        ram_base + pause_ctor_exit_blx, asm_b._labels["on_scoped_pause_exit"]
    )
    arm9_sec0[pause_dtor_enter_blx : pause_dtor_enter_blx + 4] = _encode_thumb_blx_arm(
        ram_base + pause_dtor_enter_blx, asm_b._labels["on_scoped_pause_enter"]
    )
    arm9_sec0[pause_dtor_exit_blx : pause_dtor_exit_blx + 4] = _encode_thumb_blx_arm(
        ram_base + pause_dtor_exit_blx, asm_b._labels["on_scoped_pause_exit"]
    )
    #    PuzzleBase (all 11 touch puzzles: virtual stylus + OAM cursor + Select skip):
    arm9_sec0[puzzle_upd_hook_off : puzzle_upd_hook_off + 4] = _encode_thumb_blx_arm(
        ram_base + puzzle_upd_hook_off, asm_c._labels["on_touch_puzzle_update"]
    )
    arm9_sec0[puzzle_shut_bl_off : puzzle_shut_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + puzzle_shut_bl_off, asm_b._labels["on_puzzle_shutdown"]
    )
    arm9_sec0[puzzle_anim_bl_off : puzzle_anim_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + puzzle_anim_bl_off, asm_d._labels["on_puzzle_solved_anim"]
    )
    #    SELECT Item Screen (WeaponMenu) + Gameplay Pause + SELECT+A Hint:
    arm9_sec0[hint_check_bl_off : hint_check_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + hint_check_bl_off, asm_d._labels["on_hint_check"]
    )
    arm9_sec0[game_pause_hook_off : game_pause_hook_off + 4] = _encode_thumb_blx_arm(
        ram_base + game_pause_hook_off, asm_e._labels["on_gamescene_pause_check"]
    )
    arm9_sec0[weapon_upd_bl_off : weapon_upd_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + weapon_upd_bl_off, asm_e._labels["on_weapon_menu_update"]
    )
    #    Disable WeaponMenu idle dimming (`bge #0x2070636` -> unconditional `b #0x2070636`):
    struct.pack_into("<H", arm9_sec0, weapon_dim_branch_off, 0xE030)
    #    Reduce SerpentPuzzle orb count from 100 (`movs r1, #0x64`) to 15 (`movs r1, #15`):
    struct.pack_into("<H", arm9_sec0, serpent_orbs_mov_off, 0x210F)
    #    Skip boot company logos on A or START:
    arm9_sec0[boot_logo_bl_off : boot_logo_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + boot_logo_bl_off, asm_f._labels["on_boot_logo_wait"]
    )
    #    Faster loading: remove 16-frame post-load spinner fade-out & speed up FadeIn/FadeOut 4x:
    struct.pack_into("<H", arm9_sec0, baby_exit_cmp_off, 0x2800)  # cmp r0, #0
    struct.pack_into("<I", arm9_sec0, fade_in_step_off, 0xE2855004)  # add r5, r5, #4
    struct.pack_into("<I", arm9_sec0, fade_out_step_off, 0xE2444004)  # sub r4, r4, #4
    arm9_sec0[start_bl_off : start_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + start_bl_off, asm._labels["on_menu_scene_start"]
    )
    arm9_sec0[upd_bl_off : upd_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + upd_bl_off, asm._labels["on_menu_scene_update"]
    )
    arm9_sec0[stop_bl_off : stop_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + stop_bl_off, asm._labels["on_menu_scene_stop"]
    )
    arm9_sec0[splash_start_bl_off : splash_start_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + splash_start_bl_off, asm._labels["on_splash_start"]
    )
    arm9_sec0[splash_press_bl_off : splash_press_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + splash_press_bl_off, asm._labels["on_splash_press"]
    )
    arm9_sec0[splash_frame_bl_off : splash_frame_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + splash_frame_bl_off, asm._labels["on_splash_frame"]
    )
    arm9_sec0[baby_start_bl_off : baby_start_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + baby_start_bl_off, asm._labels["on_baby_load_start"]
    )
    arm9_sec0[baby_stop_bl_off : baby_stop_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + baby_stop_bl_off, asm._labels["on_baby_load_stop"]
    )
    arm9_sec0[popup_upd_bl_off : popup_upd_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + popup_upd_bl_off, asm._labels["on_popup_update"]
    )
    arm9_sec0[popup_exit_bl_off : popup_exit_bl_off + 4] = _encode_thumb_blx_arm(
        ram_base + popup_exit_bl_off, asm._labels["on_popup_exit"]
    )

    return {
        "cave": cave_off,
        "menu_start_hook": start_bl_off,
        "menu_update_hook": upd_bl_off,
        "menu_stop_hook": stop_bl_off,
        "splash_start_hook": splash_start_bl_off,
        "splash_press_hook": splash_press_bl_off,
        "splash_frame_hook": splash_frame_bl_off,
        "baby_load_start_hook": baby_start_bl_off,
        "baby_load_stop_hook": baby_stop_bl_off,
        "popup_update_hook": popup_upd_bl_off,
        "popup_exit_hook": popup_exit_bl_off,
        "gxi_bright_hook": gxi_bright_off,
    }


def patch_tutorial_text(rom: ndspy.rom.NintendoDSRom) -> int:
    """Update touch/mic tutorial text in loc/en.lang in-place (preserving exact byte offsets)."""
    fid = rom.filenames.idOf("loc/en.lang")
    if fid is None:
        return 0
    replacements = [
        (
            b"Blow into the Nintendo DS microphone to remove the dust.",
            b"Hold the A Button or blow in the mic to remove the dust.",
        ),
        (
            b"Touch the blue circle on the bottom screen to open the item menu, then Touch a tablet "
            b"to insert it into the bottom slot. Slide the stylus on the crank to turn the dial and "
            b"line up each slot.",
            b"Use the blue circle to place tablets and drag the crank to turn the dial. "
            b"Hold X to peek at the upper screen, or press SELECT to skip the puzzle.",
        ),
    ]
    data = bytes(rom.files[fid])
    total = 0
    for old, new in replacements:
        if len(new) > len(old):
            raise ValueError(f"Replacement text longer than original ({len(new)} > {len(old)})")
        padded = new + b"\x00" * (len(old) - len(new))
        count = data.count(old)
        if count == 0:
            raise ValueError(f"Could not find tutorial string in loc/en.lang: {old[:40]!r}")
        data = data.replace(old, padded)
        total += count
    rom.files[fid] = bytearray(data)
    return total


class TombRaiderUnderworldPatch(GamePatch):
    """Single-screen conversion patch for Tomb Raider: Underworld."""

    name = "Tomb Raider: Underworld"
    supported_game_codes = ("YX8E",)
    status = "experimental (title -> profiles on top screen)"

    def apply(self, input_rom: Path, output_rom: Path) -> None:
        rom = ndspy.rom.NintendoDSRom.fromFile(str(input_rom))
        arm9 = rom.loadArm9()
        sec0 = bytearray(arm9.sections[0].data)
        patch_title_to_profiles_on_top(sec0, arm9.sections[0].ramAddress)
        arm9.sections[0].data = sec0
        rom.arm9 = arm9.save(compress=False)
        patch_tutorial_text(rom)

        output_rom.parent.mkdir(parents=True, exist_ok=True)
        rom.saveToFile(str(output_rom))
