"""Top-screen-only patch module for Kirby Super Star Ultra (NDS).

Target game code:
- YKWE: Kirby Super Star Ultra (USA, Rev 0)

Implemented patches:
1. All Selectable Menus on Top Screen:
   - Routes bottom-screen menu overlays (`ov4` Save/Data, `ov6` File Select / Main Menu /
     Sub-Game Select / Options, `ov146`–`ov148` Sound Test / Theater / Sub-menus) to the
     TOP screen (`REG_POWCNT1` bit 15 = 0) while keeping gameplay, movies (`ov149`), title,
     and world maps on Engine A (TOP).
   - Forces whichever engine is on the BOTTOM screen to pure black (`0x8010`) every VBlank
     (60 Hz) while preserving native fade-in/fade-out transitions on the TOP screen.
2. Universal Hold-L Screen Peeking:
   - Holding **L** anywhere in the game temporarily swaps the hidden screen onto the TOP
     screen (e.g., peeking at Kirby/Helper/Boss HP, Copy Ability card, Score, Lives, or
     move list during gameplay, or peeking at top-screen artwork during menus).
   - Masks **L** (`0x0200`) out of ARM9 `PAD_Read` (`0x00002FFF` -> `0x00002DFF`) so
     holding **L** to peek never triggers Guard (**R** handles Guard).
3. Top-Screen Kirby Health Bar (Native Boss-Bar Sprite Pipeline):
   - Hooks `ov24`'s native TOP-screen Boss HP bar drawer epilogue (`0x02098e04`, which runs
     every stage frame whether or not a boss is active).
   - Draws main Kirby / Meta Knight's HP bar on the bottom-left of the TOP screen
     (`x = 46`, `y = 182`, mirroring the native Boss HP bar at `x = 210`, `y = 182`) using
     the game's exact native `hp_to_frame` (`0x02098ae8`), `make_oam_attr` (`0x02010554`),
     `stay_spr` table (`0x0209fddc`), and `OAM_SubmitSprite` (`0x0200feac`) pipeline.
"""

from __future__ import annotations

from pathlib import Path
import struct

import ndspy.code
import ndspy.lz10
import ndspy.rom

from oneds.patches.base import GamePatch
from oneds.patches.nsmb import _ArmBuilder, _decode_arm_bl_target, _find_unique

STAGE_HUD_OVERLAY_ID = 24
ZOBJ_STAY_PATH = "rom/stay00/zobj_stay"

# Pixel-index remap from Boss HP bar (`col_stay` Pal 1 / OAM pal 6) to Kirby pink (`col_stay` Pal 0 / OAM pal 5):
#   0 -> 0 (transparent), d -> 1 (black), 1 -> 2 (white),
#   2 -> 3 (light pink), 3 -> 4 (mid pink), 4/5 -> 5 (deep pink), b -> 6 (dark crimson-pink)
_BOSS_TO_KIRBY_PINK_LUT: tuple[int, ...] = (
    0x0, 0x2, 0x3, 0x4, 0x5, 0x5, 0x6, 0x5,
    0x5, 0x5, 0x5, 0x6, 0x6, 0x1, 0x1, 0x2,
)

# 32x8 pixel art for the "KIRBY" legend (matching "BOSS" at OAM 0x105: pal 6, '1'=white, 'd'=black):
_KIRBY_LABEL_ROWS: tuple[str, ...] = (
    "................................",
    "ddddddddddd.dddddd.dddddd.dddddd",
    "d11d11dd111d11111dd11111dd11d11d",
    "d11d1dddd1dd11dd1dd11dd1dd11d11d",
    "d1111dddd1dd11111dd1111dddd111dd",
    "d11d1dddd1dd11d1ddd11dd1dddd1ddd",
    "d11d11ddd1dd11dd1dd11dd1dddd1ddd",
    "d11d11dd111d11dd1dd11111dddd1ddd",
)


def _remap_4bpp_unit(unit_bytes: bytes, lut: tuple[int, ...]) -> bytes:
    out = bytearray(len(unit_bytes))
    for i, b in enumerate(unit_bytes):
        lo = lut[b & 0x0F]
        hi = lut[(b >> 4) & 0x0F]
        out[i] = lo | (hi << 4)
    return bytes(out)


def _render_kirby_label_unit() -> bytes:
    """Render the 32x8 'KIRBY' label into an 8-tile (256-byte) 4bpp OAM unit."""
    unit = bytearray(256)
    char_map = {".": 0, "1": 1, "d": 0xD}
    for py, row in enumerate(_KIRBY_LABEL_ROWS):
        for tx in range(4):
            base = tx * 32 + py * 4
            for px in range(4):
                lo = char_map[row[tx * 8 + px * 2]]
                hi = char_map[row[tx * 8 + px * 2 + 1]]
                unit[base + px] = lo | (hi << 4)
    return bytes(unit)


def patch_kirby_zobj_stay(raw: bytes) -> bytes:
    """Append 3 Kirby HP bar 8-tile units (pink fill, pink cap, 'KIRBY' label) to `zobj_stay`.

    Keeps the OAM piece data, frame table (`off_tbl`), and `n_frames` 100% unchanged so
    stage heap usage does not grow (avoids OOM freezes in Revenge of Meta Knight).
    """
    magic, pal_cols, n_tiles, n_frames, chr_comp, b11, off_pal, off_chr, off_tbl = struct.unpack_from(
        "<IHHHBBIII", raw, 0
    )
    if magic != 5 or chr_comp != 1 or n_tiles != 0x520:
        raise ValueError(
            f"Unexpected zobj_stay header: magic={magic}, chr_comp={chr_comp}, n_tiles={n_tiles:#x}"
        )

    chr_data = bytearray(ndspy.lz10.decompress(raw[off_chr:]))
    if len(chr_data) != n_tiles * 32:
        raise ValueError(f"Unexpected zobj_stay CHR size: {len(chr_data)} != {n_tiles * 32}")

    # Append 3 new 8-tile (256-byte) OAM units (0x124 pink fill, 0x125 pink cap, 0x126 KIRBY label):
    orig_fill = bytes(chr_data[(0x0C3 - 0x80) * 256 : (0x0C3 - 0x80 + 1) * 256])
    orig_cap = bytes(chr_data[(0x0C5 - 0x80) * 256 : (0x0C5 - 0x80 + 1) * 256])
    chr_data.extend(_remap_4bpp_unit(orig_fill, _BOSS_TO_KIRBY_PINK_LUT))
    chr_data.extend(_remap_4bpp_unit(orig_cap, _BOSS_TO_KIRBY_PINK_LUT))
    chr_data.extend(_render_kirby_label_unit())

    out = bytearray(raw[:off_chr])
    struct.pack_into("<H", out, 6, n_tiles + 24)
    out.extend(ndspy.lz10.compress(bytes(chr_data)))
    while len(out) & 3:
        out.append(0)
    return bytes(out)

# Selectable-menu scene overlay IDs whose interactive UI lives on Engine B (bottom screen):
#   4   = Save / Data prompt (`save38`)
#   6   = File Select, Main Menu, Game Mode Select, Sub-Game Select, Download Play
#   146 = Theater / Sub-menu
#   147 = Sound Test / Sub-menu
#   148 = Sub-menu
_MENU_OVERLAY_IDS: tuple[int, ...] = (4, 6, 146, 147, 148)


def _encode_arm_branch(src_addr: int, dst_addr: int, *, link: bool = False, cond: int = 0xE) -> bytes:
    delta = dst_addr - (src_addr + 8)
    if delta & 3:
        raise ValueError(f"Unaligned ARM branch delta: {delta:#x}")
    imm24 = (delta >> 2) & 0x00FFFFFF
    opcode = 0x0B000000 if link else 0x0A000000
    return struct.pack("<I", (cond << 28) | opcode | imm24)


def patch_kirby_ultra_arm9(
    arm9_sec0: bytearray,
    ov24_data: bytearray | None = None,
    ram_base: int = 0x02000000,
    ov24_ram_base: int = 0x0207F180,
) -> dict[str, int]:
    """Patch Kirby Super Star Ultra (YKWE, Rev 0) ARM9 (+ optional ov24) for OneDS."""
    offsets: dict[str, int] = {}

    # 1. Locate `g_gameState` (`0x0205b65c`) from Main Loop (`0x020141cc`) to get `&g_curScene`
    #    at `g_gameState + 0x1e0` (`0x0205b83c`):
    main_loop_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<5I",
            0xE59601E4,  # ldr r0, [r6, #0x1e4]
            0xE3500000,  # cmp r0, #0
            0x0A000000,  # beq +8
            0xE12FFF30,  # blx r0
            0xE59641E0,  # ldr r4, [r6, #0x1e0] (g_curScene)
        ),
        "Kirby Ultra Main Loop g_curScene load",
    )
    ldr_r6_off = main_loop_pat - 12
    (ldr_r6_word,) = struct.unpack_from("<I", arm9_sec0, ldr_r6_off)
    if (ldr_r6_word & 0xFFFFF000) != 0xE59F6000:
        raise ValueError(f"Unexpected ldr r6 instruction at {ldr_r6_off:#x}: {ldr_r6_word:#010x}")
    game_state_addr = struct.unpack_from("<I", arm9_sec0, ldr_r6_off + 8 + (ldr_r6_word & 0xFFF))[0]
    cur_scene_ptr_addr = game_state_addr + 0x1E0

    # 2. Locate VBlank shadow-register flush tail (`0x02001b5c: pop {r3, pc}` right after
    #    writing `REG_MASTER_BRIGHT_SUB` at `[r0, #0x64]`):
    vblank_flush_pat = _find_unique(
        arm9_sec0,
        struct.pack(
            "<5I",
            0xE1D31EB0,  # ldrh r1, [r3, #0xe0]
            0xE1C014BC,  # strh r1, [r0, #0x4c]
            0xE1D31EB2,  # ldrh r1, [r3, #0xe2]
            0xE1C016B4,  # strh r1, [r0, #0x64] (REG_MASTER_BRIGHT_SUB)
            0xE8BD8008,  # pop {r3, pc}
        ),
        "Kirby Ultra VBlank shadow-register flush tail",
    )
    vblank_pop_off = vblank_flush_pat + 16
    offsets["vblank_flush_hook"] = vblank_pop_off

    # 3. Mask out L (`0x0200`) in ARM9 `PAD_Read` (`0x00002fff` -> `0x00002dff`) so holding L
    #    to peek never triggers Guard (R still handles Guard):
    pad_pat = _find_unique(
        arm9_sec0,
        struct.pack("<3I", 0x04000130, 0x027FFFA8, 0x00002FFF),
        "Kirby Ultra PAD_Read key mask",
    )
    pad_mask_off = pad_pat + 8
    struct.pack_into("<I", arm9_sec0, pad_mask_off, 0x00002DFF)
    offsets["pad_read_l_mask"] = pad_mask_off

    # 4. Locate dead MSL decimal-float (`__dec2num`) cave (`0x02034874..0x02034bf8`, 900 bytes):
    cave_off = _find_unique(
        arm9_sec0,
        struct.pack(
            "<6I",
            0xE92D4030,  # push {r4, r5, lr}
            0xE24DD04C,  # sub sp, sp, #0x4c
            0xE1A04001,  # mov r4, r1
            0xE3E02034,  # mvn r2, #0x34
            0xE1A05000,  # mov r5, r0
            0xE1540002,  # cmp r4, r2
        ),
        "Kirby Ultra dead MSL decimal-float cave",
    )
    cave_ram = ram_base + cave_off
    offsets["vblank_sync_cave"] = cave_off

    # 5. If ov24 is provided, locate:
    #    - Stage HUD heartbeat (`0x0208f5e4`) -> `is_meta_knight_mode` & Kirby/Alt-P1 entity slots
    #    - Native TOP-screen Boss HP bar drawer (`0x02098db4..0x02098e20`) -> `hp_to_frame`,
    #      `make_oam_attr`, `OAM_SubmitSprite`, `stay_spr` ptr, `boss_hud_state`, and epilogue
    ov24_epilogue_off: int | None = None
    is_meta_knight_ram = 0
    alt_p1_slot_addr = 0
    kirby_slot_addr = 0
    hp_to_frame_ram = 0
    make_oam_attr_ram = 0
    oam_submit_sprite_ram = 0
    boss_hud_state_addr = 0
    stay_spr_ptr_addr = 0

    if ov24_data is not None:
        hb_pat = _find_unique(
            ov24_data,
            struct.pack(
                "<5I",
                0xE92D4070,  # push {r4, r5, r6, lr}
                0xEB000E61,  # bl #0x2092f74 (is_meta_knight_mode)
                0xE3500001,  # cmp r0, #1
                0x059F4094,  # ldreq r4, [pc, #0x94] (0x0209fd14)
                0xE3A06000,  # mov r6, #0
            ),
            "Kirby Ultra ov24 Stage HUD heartbeat",
        )
        is_meta_knight_ram = ov24_ram_base + _decode_arm_bl_target(ov24_data, hb_pat + 4)
        alt_p1_slot_addr = struct.unpack_from("<I", ov24_data, hb_pat + 0xA8)[0]
        kirby_slot_addr = struct.unpack_from("<I", ov24_data, hb_pat + 0xAC)[0]

        boss_epi_pat = _find_unique(
            ov24_data,
            struct.pack(
                "<6I",
                0xE59F0010,  # ldr r0, [pc, #0x10] (0x0209ffdc)
                0xE1D013BC,  # ldrh r1, [r0, #0x3c]
                0xE2811001,  # add r1, r1, #1
                0xE1C013BC,  # strh r1, [r0, #0x3c]
                0xE28DD008,  # add sp, sp, #8
                0xE8BD8038,  # pop {r3, r4, r5, pc}
            ),
            "Kirby Ultra ov24 top-screen Boss HP bar epilogue",
        )
        ov24_epilogue_off = boss_epi_pat
        offsets["ov24_kirby_hp_hook"] = ov24_epilogue_off

        # Decode native helper calls directly from the final boss-bar draw block right above epilogue:
        #   epilogue - 0x44: bl hp_to_frame       (0x02098ae8)
        #   epilogue - 0x34: bl make_oam_attr     (0x02010554)
        #   epilogue - 0x04: bl oam_submit_sprite (0x0200feac)
        hp_to_frame_ram = ov24_ram_base + _decode_arm_bl_target(ov24_data, boss_epi_pat - 0x44)
        make_oam_attr_ram = ov24_ram_base + _decode_arm_bl_target(ov24_data, boss_epi_pat - 0x34)
        oam_submit_sprite_ram = ov24_ram_base + _decode_arm_bl_target(ov24_data, boss_epi_pat - 0x04)
        boss_hud_state_addr = struct.unpack_from("<I", ov24_data, boss_epi_pat + 0x18)[0]
        stay_spr_ptr_addr = struct.unpack_from("<I", ov24_data, boss_epi_pat + 0x1C)[0]

    # 6. Assemble `vblank_oneds_sync` (+ `draw_kirby_top_hp` if ov24 provided) inside ARM9 cave:
    asm = _ArmBuilder(cave_ram)

    # --- A. VBlank OneDS display + Hold-L peek + bottom-screen blank ---
    asm.label("vblank_oneds_sync")
    asm.w(0xE3A03000)  # mov r3, #0 (want_sub_on_top = 0: Engine A on TOP by default)
    asm.ldr_label(0, "lit_cur_scene_ptr")
    asm.w(0xE5900000)  # ldr r0, [r0] (g_curScene)
    asm.w(0xE3500000)  # cmp r0, #0
    asm.b("check_hold_l", cond=0x0)
    asm.w(0xE1D000FC)  # ldrsh r0, [r0, #0xc] (cur_overlay_id)
    for idx, ov_id in enumerate(_MENU_OVERLAY_IDS):
        cond = 0xE if idx == 0 else 0x1
        asm.w((cond << 28) | 0x03500000 | (ov_id & 0xFF))
    asm.w(0x03A03001)  # moveq r3, #1 (selectable menu overlay -> Engine B on TOP!)

    asm.label("check_hold_l")
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.w(0xE2801E13)  # add r1, r0, #0x130 (REG_KEYINPUT)
    asm.w(0xE1D110B0)  # ldrh r1, [r1]
    asm.w(0xE3110C02)  # tst r1, #0x200 (L button: Z=1 iff held!)
    asm.w(0x02233001)  # eoreq r3, r3, #1 (invert screen while L is held!)

    # Set REG_POWCNT1 (`0x04000304`) bit 15: 1 = Engine A on TOP (r3==0), 0 = Engine B on TOP (r3==1)
    asm.w(0xE2801C03)  # add r1, r0, #0x300
    asm.w(0xE1D120B4)  # ldrh r2, [r1, #4] (REG_POWCNT1)
    asm.w(0xE3530000)  # cmp r3, #0
    asm.w(0xE3C22902)  # bic r2, r2, #0x8000 (Engine B on TOP)
    asm.w(0x03822902)  # orreq r2, r2, #0x8000 (Engine A on TOP)
    asm.w(0xE1C120B4)  # strh r2, [r1, #4]

    # Force whichever engine is on the BOTTOM screen to 0x8010 (100% pure black):
    asm.w(0x02800A01)  # addeq r0, r0, #0x1000
    asm.w(0xE3A02902)  # mov r2, #0x8000
    asm.w(0xE3822010)  # orr r2, r2, #0x10 (0x8010 = pure black)
    asm.w(0xE1C026BC)  # strh r2, [r0, #0x6c]
    asm.w(0xE8BD8008)  # pop {r3, pc}

    # --- B. Native TOP-screen Kirby HP bar (`draw_kirby_top_hp`) ---
    # Called via tail-branch from `ov24 @ 0x02098e04` (every stage frame):
    #   r4 = top-screen HUD actor (`[r4, #0x68]`, `[r4, #0x6a]`), sp has 8 bytes reserved.
    if ov24_epilogue_off is not None:
        asm.label("draw_kirby_top_hp")
        asm.bl(is_meta_knight_ram)  # r0 = 1 if Meta Knight / alt P1, else 0
        asm.w(0xE3500001)  # cmp r0, #1
        asm.ldr_label(1, "lit_alt_p1_slot", cond=0x0)
        asm.ldr_label(1, "lit_kirby_slot", cond=0x1)
        asm.w(0xE5911000)  # ldr r1, [r1] (entity ptr)
        asm.w(0xE3510000)  # cmp r1, #0
        asm.b("kirby_hp_epilogue", cond=0x0)
        asm.w(0xE2811C02)  # add r1, r1, #0x200
        asm.w(0xE1D103FC)  # ldrsh r0, [r1, #0x3c] (cur_hp)
        asm.w(0xE1D113FA)  # ldrsh r1, [r1, #0x3a] (max_hp)
        asm.w(0xE3510000)  # cmp r1, #0
        asm.b("kirby_hp_epilogue", cond=0xD)  # ble kirby_hp_epilogue
        asm.ldr_label(2, "lit_stay_spr_ptr")
        asm.w(0xE5922000)  # ldr r2, [r2]
        asm.w(0xE3520000)  # cmp r2, #0
        asm.b("kirby_hp_epilogue", cond=0x0)
        asm.bl(hp_to_frame_ram)  # r0 = native HP bar sprite frame (0x1f3..0x247)
        asm.w(0xE1A05000)  # mov r5, r0
        # Copy the 5..6 OAM pieces into `kirby_oam_buf` and remap to pink fill + left-aligned KIRBY label:
        asm.ldr_label(0, "lit_stay_spr_ptr")
        asm.w(0xE5900000)  # ldr r0, [r0]
        asm.w(0xE5900010)  # ldr r0, [r0, #0x10] (frame table)
        asm.w(0xE3500000)  # cmp r0, #0
        asm.b("kirby_hp_epilogue", cond=0x0)
        asm.w(0xE7900105)  # ldr r0, [r0, r5, lsl #2] (src OAM piece array)
        asm.w(0xE3500000)  # cmp r0, #0
        asm.b("kirby_hp_epilogue", cond=0x0)
        asm.w(0xE92D0040)  # push {r6}
        asm.adr_label(1, "kirby_oam_buf")
        asm.w(0xE3A05006)  # mov r5, #6 (max 6 pieces)
        asm.label("copy_oam_loop")
        asm.w(0xE0D020B2)  # ldrh r2, [r0], #2 (w0)
        asm.w(0xE0D030B2)  # ldrh r3, [r0], #2 (w1)
        asm.w(0xE0D0C0B2)  # ldrh ip, [r0], #2 (w2)
        asm.w(0xE0D0E0B2)  # ldrh lr, [r0], #2 (w3)
        asm.w(0xE24E6A06)  # sub r6, lr, #0x6000
        asm.w(0xE35600C3)  # cmp r6, #0xc3 (fill bar -> 0x5124 pink fill)
        asm.w(0x03A0EC51)  # moveq lr, #0x5100
        asm.w(0x038EE024)  # orreq lr, lr, #0x24
        asm.w(0xE35600C5)  # cmp r6, #0xc5 (left-cap + fill -> 0x5125 pink cap)
        asm.w(0x03A0EC51)  # moveq lr, #0x5100
        asm.w(0x038EE025)  # orreq lr, lr, #0x25
        asm.w(0xE24E6C61)  # sub r6, lr, #0x6100
        asm.w(0xE3560005)  # cmp r6, #5 (0x6105 BOSS label -> 0x6126 KIRBY label, x=-44)
        asm.w(0x03A0EC61)  # moveq lr, #0x6100
        asm.w(0x038EE026)  # orreq lr, lr, #0x26
        asm.w(0x03C33C01)  # biceq r3, r3, #0x100
        asm.w(0x03C330FF)  # biceq r3, r3, #0xff
        asm.w(0x03833C01)  # orreq r3, r3, #0x100
        asm.w(0x038330D4)  # orreq r3, r3, #0xd4 (x_offset = 0x1d4 = -44)
        asm.w(0xE0C120B2)  # strh r2, [r1], #2
        asm.w(0xE0C130B2)  # strh r3, [r1], #2
        asm.w(0xE0C1C0B2)  # strh ip, [r1], #2
        asm.w(0xE0C1E0B2)  # strh lr, [r1], #2
        asm.w(0xE3120A01)  # tst r2, #0x1000 (last piece?)
        asm.b("copy_oam_done", cond=0x1)  # bne copy_oam_done
        asm.w(0xE2555001)  # subs r5, r5, #1
        asm.b("copy_oam_loop", cond=0x1)  # bne copy_oam_loop
        asm.label("copy_oam_done")
        asm.w(0xE8BD0040)  # pop {r6}

        asm.w(0xE1D406B8)  # ldrh r0, [r4, #0x68]
        asm.w(0xE1D416BA)  # ldrh r1, [r4, #0x6a]
        asm.bl(make_oam_attr_ram)  # r0 = OAM tile/palette attribute word
        asm.w(0xE1A02000)  # mov r2, r0
        asm.w(0xE3A010B6)  # mov r1, #0xb6 (y = 182, same as Boss HP bar)
        asm.w(0xE58D1000)  # str r1, [sp]
        asm.w(0xE3A01000)  # mov r1, #0 (screen = 0 = TOP screen)
        asm.w(0xE58D1004)  # str r1, [sp, #4]
        asm.adr_label(1, "kirby_oam_buf")
        asm.w(0xE3A00008)  # mov r0, #8 (priority 8, same as Boss HP bar)
        asm.w(0xE3A0302E)  # mov r3, #0x2e (x = 46, bottom-left mirror of Boss x = 210)
        asm.bl(oam_submit_sprite_ram)

        # Original epilogue of `ov24 @ 0x02098e04..0x02098e18`:
        asm.label("kirby_hp_epilogue")
        asm.ldr_label(0, "lit_boss_hud_state")
        asm.w(0xE1D013BC)  # ldrh r1, [r0, #0x3c]
        asm.w(0xE2811001)  # add r1, r1, #1
        asm.w(0xE1C013BC)  # strh r1, [r0, #0x3c]
        asm.w(0xE28DD008)  # add sp, sp, #8
        asm.w(0xE8BD8038)  # pop {r3, r4, r5, pc}

    # --- Literals ---
    asm.label("lit_cur_scene_ptr")
    asm.w(cur_scene_ptr_addr)
    if ov24_epilogue_off is not None:
        asm.label("lit_kirby_slot")
        asm.w(kirby_slot_addr)
        asm.label("lit_alt_p1_slot")
        asm.w(alt_p1_slot_addr)
        asm.label("lit_stay_spr_ptr")
        asm.w(stay_spr_ptr_addr)
        asm.label("lit_boss_hud_state")
        asm.w(boss_hud_state_addr)
        asm.label("kirby_oam_buf")
        for _ in range(12):  # 48 bytes (6 OAM pieces x 8 bytes)
            asm.w(0x00000000)

    blob = asm.finish(max_bytes=900)
    arm9_sec0[cave_off : cave_off + len(blob)] = blob

    # 7. Install hooks:
    #    - ARM9 VBlank tail (`0x02001b5c` -> `vblank_oneds_sync`):
    arm9_sec0[vblank_pop_off : vblank_pop_off + 4] = _encode_arm_branch(
        ram_base + vblank_pop_off, cave_ram, link=False
    )
    #    - ov24 TOP-screen Boss HP bar epilogue (`0x02098e04` -> `draw_kirby_top_hp`):
    if ov24_data is not None and ov24_epilogue_off is not None:
        draw_ram = asm._labels["draw_kirby_top_hp"]
        ov24_data[ov24_epilogue_off : ov24_epilogue_off + 4] = _encode_arm_branch(
            ov24_ram_base + ov24_epilogue_off, draw_ram, link=False
        )

    return offsets


class KirbySuperStarUltraPatch(GamePatch):
    """Single-screen conversion patch for Kirby Super Star Ultra."""

    name = "Kirby Super Star Ultra"
    supported_game_codes = ("YKWE",)
    status = "playable"

    def apply(self, input_rom: Path, output_rom: Path) -> None:
        rom = ndspy.rom.NintendoDSRom.fromFile(str(input_rom))
        if rom.version != 0:
            raise ValueError(
                f"Unsupported Kirby Super Star Ultra revision {rom.version}; only Rev 0 is supported."
            )

        arm9 = rom.loadArm9()
        sec0 = bytearray(arm9.sections[0].data)

        overlays = rom.loadArm9Overlays()
        ov24 = overlays[STAGE_HUD_OVERLAY_ID]
        ov24_buf = bytearray(ov24.data)

        patch_kirby_ultra_arm9(sec0, ov24_buf, arm9.sections[0].ramAddress, ov24.ramAddress)

        arm9.sections[0].data = bytes(sec0)
        rom.arm9 = arm9.save(compress=True)

        ov24.data = bytes(ov24_buf)
        rom.files[ov24.fileID] = ov24.save(compress=ov24.compressed)
        rom.arm9OverlayTable = ndspy.code.saveOverlayTable(overlays)

        zobj_raw = rom.getFileByName(ZOBJ_STAY_PATH)
        rom.setFileByName(ZOBJ_STAY_PATH, patch_kirby_zobj_stay(zobj_raw))

        output_rom.parent.mkdir(parents=True, exist_ok=True)
        rom.saveToFile(str(output_rom))
