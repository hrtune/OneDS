"""Top-screen-only patch module for New Super Mario Bros. (NDS).

Target game codes:
- A2DE: New Super Mario Bros. (USA)
- A2DP: New Super Mario Bros. (Europe)
- A2DJ: New Super Mario Bros. (Japan)
- A2DK: New Super Mario Bros. (Korea)

Implemented patches:
1. Omit Boot Copyright Screen Graphics (ARM9 Overlay 1):
   - Hides bottom-screen copyright text on boot while keeping top-screen Nintendo logo.
2. Omit Title Menu & Move File Select to Top Screen (ARM9 Overlay 9):
   - Hides bottom-screen 4-button title menu, accepts Start/A to select "Mario Game",
     and swaps File Select onto the TOP screen with a blank bottom screen.
3. World Map / Stage Select — Select Button Toggles World Screen (ARM9 Overlay 8):
   - Hides bottom-screen World Screen by default and disables bottom-screen touch.
   - Pressing Select pauses Stage Select and swaps the World Screen onto the TOP screen
     (Select or B closes it).
4. In-Stage Gameplay — Bottom Screen Hidden & Info/Use Item in Pause Menu (ARM9 Overlay 0 + BMG):
   - Hides bottom-screen stage HUD.
   - Adds selectable "Use Item: <Item>" and non-selectable Score, Mario count, and
     Star Coins lines inside the in-stage Start Pause Menu box.
   - Selecting "Use Item" closes the Pause Menu and triggers the native reserve item drop.
"""

from __future__ import annotations

from pathlib import Path
import struct

import ndspy.bmg
import ndspy.code
import ndspy.lz10
import ndspy.rom

from oneds.patches.base import GamePatch

BOOT_OVERLAY_ID = 1
STAGE_HUD_OVERLAY_ID = 0
WORLD_MAP_OVERLAY_ID = 8
TITLE_OVERLAY_ID = 9
STAGE_ENGINE_OVERLAY_ID = 10
MENU_WINDOW_OVERLAY_ID = 11
STAGE_SWAP_OVERLAY_52_ID = 52
STAGE_SWAP_OVERLAY_54_ID = 54

# 12-byte fixed-width ASCII item names for getInventoryItem(0) values 0..5
_ITEM_NAMES_12 = (
    b"None        "
    b"Mushroom    "
    b"Fire Flower "
    b"Blue Shell  "
    b"Mini Shroom "
    b"Mega Shroom "
)


def _pack_arm(*words: int) -> bytes:
    """Encode 32-bit little-endian ARM instructions into bytes."""
    return struct.pack(f"<{len(words)}I", *words)


def _decode_arm_bl_target(buf: bytearray, bl_off: int) -> int:
    """Decode the byte offset target of an ARM BL instruction at bl_off."""
    (word,) = struct.unpack_from("<I", buf, bl_off)
    if (word & 0x0F000000) != 0x0B000000:
        raise ValueError(f"Expected ARM BL instruction at {bl_off:#x}, got {word:#010x}")
    imm24 = word & 0x00FFFFFF
    if imm24 & 0x00800000:
        imm24 -= 0x01000000
    return bl_off + 8 + (imm24 << 2)


def _decode_arm_pc_ldr_value(buf: bytearray, ldr_off: int) -> int:
    """Decode the 32-bit literal loaded by `ldr Rd, [pc, #±imm]` at ldr_off."""
    (word,) = struct.unpack_from("<I", buf, ldr_off)
    if (word & 0x0F7F0000) != 0x051F0000:
        raise ValueError(f"Expected PC-relative LDR at {ldr_off:#x}, got {word:#010x}")
    u_bit = (word >> 23) & 1
    imm = word & 0xFFF
    lit_off = ldr_off + 8 + (imm if u_bit else -imm)
    (val,) = struct.unpack_from("<I", buf, lit_off)
    return val


def _encode_arm_branch(cond: int, link: bool, src_off: int, dst_off: int) -> int:
    """Encode an ARM B/BL instruction with condition nibble (e.g. 0xE=AL, 0x0=EQ, 0x1=NE)."""
    delta = dst_off - (src_off + 8)
    if delta & 3:
        raise ValueError(f"Unaligned ARM branch target delta: {delta:#x}")
    opcode = 0x0B000000 if link else 0x0A000000
    return (cond << 28) | opcode | ((delta >> 2) & 0x00FFFFFF)


def _encode_arm_bl(src_off: int, dst_off: int, cond: int = 0xE) -> int:
    """Encode an ARM BL<cond> instruction from src_off to dst_off."""
    return _encode_arm_branch(cond, True, src_off, dst_off)


def _encode_arm_b(src_off: int, dst_off: int, cond: int = 0xE) -> int:
    """Encode an ARM B<cond> instruction from src_off to dst_off."""
    return _encode_arm_branch(cond, False, src_off, dst_off)


def _encode_arm_pc_mem(
    is_load: bool, reg: int, src_off: int, dst_off: int, cond: int = 0xE
) -> int:
    """Encode an ARM LDR/STR<cond> Rd, [pc, #±imm] instruction."""
    delta = dst_off - (src_off + 8)
    if abs(delta) > 0xFFF:
        raise ValueError(f"PC-relative offset out of range: {delta:#x}")
    u_bit = 1 if delta >= 0 else 0
    l_bit = 1 if is_load else 0
    return (cond << 28) | 0x050F0000 | (u_bit << 23) | (l_bit << 20) | (reg << 12) | abs(delta)


def _encode_arm_adr(reg: int, src_off: int, dst_off: int) -> int:
    """Encode `add/sub Rd, pc, #imm` (ADR) for a 4-byte aligned target within ±1020 bytes."""
    delta = dst_off - (src_off + 8)
    if delta & 3 or abs(delta) > 0x3FC:
        raise ValueError(f"ADR offset out of range or unaligned: {delta:#x}")
    op = 0xE28F0000 if delta >= 0 else 0xE24F0000
    # Encode abs(delta) as (imm8 << 2), i.e., rot = 15 (ror 30 == lsl 2)
    return op | (reg << 12) | (0xF << 8) | (abs(delta) >> 2)


class _ArmBuilder:
    """Minimal label-resolving ARM word assembler for writing into code caves."""

    def __init__(self, base_off: int) -> None:
        self.base_off = base_off
        self._words: list[int] = []
        self._labels: dict[str, int] = {}
        self._fixups: list[tuple[int, str, object]] = []

    @property
    def pc(self) -> int:
        return self.base_off + len(self._words) * 4

    def label(self, name: str) -> None:
        self._labels[name] = self.pc

    def w(self, word: int) -> None:
        self._words.append(word)

    def raw_bytes(self, data: bytes) -> None:
        if len(data) % 4 != 0:
            raise ValueError("raw_bytes length must be a multiple of 4")
        for (val,) in struct.iter_unpack("<I", data):
            self._words.append(val)

    def b(self, target: str | int, cond: int = 0xE) -> None:
        idx = len(self._words)
        if isinstance(target, int):
            self._words.append(_encode_arm_b(self.pc, target, cond=cond))
        else:
            self._words.append(0)
            self._fixups.append((idx, "b", (target, cond)))

    def bl(self, target: str | int, cond: int = 0xE) -> None:
        idx = len(self._words)
        if isinstance(target, int):
            self._words.append(_encode_arm_bl(self.pc, target, cond=cond))
        else:
            self._words.append(0)
            self._fixups.append((idx, "bl", (target, cond)))

    def ldr_label(self, reg: int, target: str, cond: int = 0xE) -> None:
        idx = len(self._words)
        self._words.append(0)
        self._fixups.append((idx, "ldr", (reg, target, cond)))

    def str_label(self, reg: int, target: str, cond: int = 0xE) -> None:
        idx = len(self._words)
        self._words.append(0)
        self._fixups.append((idx, "str", (reg, target, cond)))

    def adr_label(self, reg: int, target: str) -> None:
        idx = len(self._words)
        self._words.append(0)
        self._fixups.append((idx, "adr", (reg, target)))

    def finish(self, max_bytes: int) -> bytes:
        for idx, kind, info in self._fixups:
            src_off = self.base_off + idx * 4
            if kind == "b":
                name, cond = info  # type: ignore[misc]
                self._words[idx] = _encode_arm_b(src_off, self._labels[name], cond=cond)
            elif kind == "bl":
                name, cond = info  # type: ignore[misc]
                self._words[idx] = _encode_arm_bl(src_off, self._labels[name], cond=cond)
            elif kind == "ldr":
                reg, name, cond = info  # type: ignore[misc]
                self._words[idx] = _encode_arm_pc_mem(
                    True, reg, src_off, self._labels[name], cond=cond
                )
            elif kind == "str":
                reg, name, cond = info  # type: ignore[misc]
                self._words[idx] = _encode_arm_pc_mem(
                    False, reg, src_off, self._labels[name], cond=cond
                )
            elif kind == "adr":
                reg, name = info  # type: ignore[misc]
                self._words[idx] = _encode_arm_adr(reg, src_off, self._labels[name])
        out = _pack_arm(*self._words)
        if len(out) > max_bytes:
            raise ValueError(f"Code cave overflow: {len(out)} bytes > {max_bytes} bytes")
        return out


def _replace_unique(buf: bytearray, old: bytes, new: bytes, description: str) -> int:
    """Replace a byte pattern that must occur exactly once, returning its offset."""
    if len(old) != len(new):
        raise ValueError(f"Replacement length mismatch for {description}")
    first = buf.find(old)
    if first == -1:
        raise ValueError(f"Could not find expected ARM pattern for: {description}")
    second = buf.find(old, first + 1)
    if second != -1:
        raise ValueError(
            f"Ambiguous ARM pattern for {description}: matched at {first:#x} and {second:#x}"
        )
    buf[first : first + len(new)] = new
    return first


def _find_unique(buf: bytearray, pattern: bytes, description: str) -> int:
    """Find a byte pattern that must occur exactly once, returning its offset."""
    first = buf.find(pattern)
    if first == -1:
        raise ValueError(f"Could not find expected ARM pattern for: {description}")
    second = buf.find(pattern, first + 1)
    if second != -1:
        raise ValueError(
            f"Ambiguous ARM pattern for {description}: matched at {first:#x} and {second:#x}"
        )
    return first


def patch_omit_boot_copyright(ov1_data: bytearray) -> dict[str, int]:
    """Patch ARM9 Overlay 1 to hide the bottom-screen copyright text on boot."""
    offsets: dict[str, int] = {}
    offsets["disable_sub_bg2_copyright"] = _replace_unique(
        ov1_data,
        _pack_arm(0xE5910000, 0xE3C00C1F, 0xE3800B01, 0xE5810000),
        _pack_arm(0xE5910000, 0xE3C00C1F, 0xE1A00000, 0xE5810000),
        "boot copyright Sub BG2 enable",
    )
    return offsets


def patch_omit_title_menu(ov9_data: bytearray) -> dict[str, int]:
    """Patch ARM9 Overlay 9 to omit the title menu and show File Select on the top screen."""
    offsets: dict[str, int] = {}

    offsets["hide_title_menu_sub"] = _replace_unique(
        ov9_data,
        _pack_arm(0xE59E0000, 0xE3C00C1F, 0xE3800B05, 0xE58E0000),
        _pack_arm(0xE59E0000, 0xE3C00C1F, 0xE1A00000, 0xE58E0000),
        "title screen Sub BG2/OBJ enable",
    )

    touch_skip_off = _replace_unique(
        ov9_data,
        _pack_arm(0x1A000000, 0xE3A00000, 0xE3500000, 0x0A00001B),
        _pack_arm(0x1A000000, 0xE3A00000, 0xE3500000, 0xEA00001B),
        "title menu touch input skip",
    )
    offsets["skip_touch_menu"] = touch_skip_off
    cave1_off = touch_skip_off + 16

    button_off = _replace_unique(
        ov9_data,
        _pack_arm(0xE1D000B2, 0xE2100001, 0x0A00000B, 0xE28400FF, 0xE20000FF),
        _pack_arm(0xE1D000B2, 0xE2100009, 0x0A00001F, 0xE28400FF, 0xE20000FF),
        "title menu Start/A confirm and D-pad skip",
    )
    offsets["start_or_a_and_skip_dpad"] = button_off
    cave2_off = button_off + 0x3C

    offsets["force_mario_game"] = _replace_unique(
        ov9_data,
        _pack_arm(0xE5D11000, 0xE3510003, 0x908FF101, 0xEA00001D),
        _pack_arm(0xE3A01000, 0xE3510003, 0x908FF101, 0xEA00001D),
        "title menu force Mario Game selection",
    )

    fs_case_off = _find_unique(
        ov9_data,
        _pack_arm(0xE3A01001, 0xE5C01064, 0xE3A01000, 0xE5C01065, 0xE5C01068),
        "Mario Game -> File Select transition",
    )
    fs_bl_off = fs_case_off + 20
    fs_init_target = _decode_arm_bl_target(ov9_data, fs_bl_off)

    s0_tail_off = _find_unique(
        ov9_data,
        _pack_arm(0xE3A00001, 0xE5C40065, 0xE3A0000C, 0xE5C40077, 0xE3A00000, 0xE5840080),
        "TitleScreen State 0 Substate 0 init",
    )
    title_bl_off = s0_tail_off - 12
    title_init_target = _decode_arm_bl_target(ov9_data, title_bl_off)

    saved_dispcnt_off = cave1_off + 17 * 4
    cave1_words = [
        0xE92D4010,  # push {r4, lr}
        _encode_arm_bl(cave1_off + 4, fs_init_target),
        0xE3A00301,  # mov  r0, #0x04000000
        0xE2801A01,  # add  r1, r0, #0x1000
        0xE5912000,  # ldr  r2, [r1]
        0xE3C22C1F,  # bic  r2, r2, #0x1f00
        0xE3822B05,  # orr  r2, r2, #0x1400
        0xE5812000,  # str  r2, [r1]
        0xE5902000,  # ldr  r2, [r0]
        _encode_arm_pc_mem(False, 2, cave1_off + 9 * 4, saved_dispcnt_off),
        0xE3C22C1F,  # bic  r2, r2, #0x1f00
        0xE5802000,  # str  r2, [r0]
        0xE2801C03,  # add  r1, r0, #0x300
        0xE1D120B4,  # ldrh r2, [r1, #4]
        0xE3C22902,  # bic  r2, r2, #0x8000
        0xE1C120B4,  # strh r2, [r1, #4]
        0xE8BD8010,  # pop  {r4, pc}
        0x00000000,  # saved_dispcnt
    ]
    ov9_data[cave1_off : cave1_off + len(cave1_words) * 4] = _pack_arm(*cave1_words)
    struct.pack_into("<I", ov9_data, fs_bl_off, _encode_arm_bl(fs_bl_off, cave1_off))
    offsets["enter_file_select_on_top"] = cave1_off

    cave2_words = [
        0xE92D4010,  # push {r4, lr}
        _encode_arm_bl(cave2_off + 4, title_init_target),
        0xE3A00301,  # mov  r0, #0x04000000
        0xE2801C03,  # add  r1, r0, #0x300
        0xE1D120B4,  # ldrh r2, [r1, #4]
        0xE3822902,  # orr  r2, r2, #0x8000
        0xE1C120B4,  # strh r2, [r1, #4]
        0xE2801A01,  # add  r1, r0, #0x1000
        0xE5912000,  # ldr  r2, [r1]
        0xE3C22C1F,  # bic  r2, r2, #0x1f00
        0xE5812000,  # str  r2, [r1]
        _encode_arm_pc_mem(True, 2, cave2_off + 11 * 4, saved_dispcnt_off),
        0xE3520000,  # cmp  r2, #0
        0x15802000,  # strne r2, [r0]
        0xE8BD8010,  # pop  {r4, pc}
    ]
    ov9_data[cave2_off : cave2_off + len(cave2_words) * 4] = _pack_arm(*cave2_words)
    struct.pack_into("<I", ov9_data, title_bl_off, _encode_arm_bl(title_bl_off, cave2_off))
    offsets["enter_title_top_only"] = cave2_off

    return offsets


def patch_world_map_select_screen(
    ov8_data: bytearray,
    arm9_sec0: bytearray,
    ov8_ram_base: int = 0x020DE360,
    arm9_ram_base: int = 0x02000000,
    cave_off: int = 0x2200,
) -> dict[str, int]:
    """Patch ARM9 Overlay 8 (+ resident ARM9 cave) for touchless World Select.

    - Hides the bottom-screen World Screen on Stage Select and disables touch.
    - Pressing Select toggles the World Screen onto the top screen with the native
      bouncing ▼ indicator acting as a D-pad cursor over unlocked worlds (W1..W8).
    - D-pad Right/Left/Up/Down navigates unlocked worlds (including W3/W4 & W6/W7).
    - Pressing A travels to the selected world (playing the native world-bounce
      animation and restoring the top screen right as the new world loads), or
      closes the World Screen if already on the current world.
    - Pressing B or Select closes the World Screen and returns to Stage Select.
    """
    offsets: dict[str, int] = {}

    offsets["hide_world_map_sub"] = _replace_unique(
        ov8_data,
        _pack_arm(0xE3C00C1F, 0xE3800C1F, 0xE5810000),
        _pack_arm(0xE3C00C1F, 0xE1A00000, 0xE5810000),
        "world map Sub BG/OBJ enable",
    )

    # Prevent World Map from ever swapping Engine A (Main) to the bottom screen:
    offsets["keep_world_map_main_on_top"] = _replace_unique(
        ov8_data,
        _pack_arm(0xE3C00902, 0xE1C300B0),
        _pack_arm(0xE3800902, 0xE1C300B0),
        "world map REG_POWCNT1 screen swap",
    )

    touch_fn_off = _find_unique(
        ov8_data,
        _pack_arm(0xE92D4000, 0xE24DD004, 0xE59F111C, 0xE3E00000, 0xE1D110D0, 0xE1510000),
        "world map bottom-screen touch handler",
    )
    # Extract runtime addresses from original touch handler before disabling it:
    pending_travel_addr = _decode_arm_pc_ldr_value(ov8_data, touch_fn_off + 0x08)
    save_data_addr = _decode_arm_pc_ldr_value(ov8_data, touch_fn_off + 0xD0)
    travel_anim_obj_addr = _decode_arm_pc_ldr_value(ov8_data, touch_fn_off + 0xEC)
    start_travel_anim_ram = ov8_ram_base + _decode_arm_bl_target(ov8_data, touch_fn_off + 0xF4)

    struct.pack_into("<I", ov8_data, touch_fn_off, 0xE12FFF1E)  # bx lr
    offsets["disable_world_map_touch"] = touch_fn_off

    # Locate Stage Select idle Start button check:
    start_pat_off = _find_unique(
        ov8_data,
        _pack_arm(0xE5D00000, 0xE1A00100, 0xE19100B0, 0xE2100008, 0x0A000002),
        "stage select Start button check",
    )
    hook_off = start_pat_off + 12
    start_open_off = hook_off + 8
    early_return_off = hook_off + 12
    continue_stage_off = hook_off + 20

    start_open_target = _decode_arm_bl_target(ov8_data, start_open_off)
    sfx_pat = _pack_arm(0xE3A000EB, 0xE1A01005)
    sfx_rel = ov8_data.find(sfx_pat, start_open_target, start_open_target + 0x60)
    if sfx_rel == -1:
        raise ValueError("Could not find menu SFX call inside Start menu open function")
    play_sfx_ram = ov8_ram_base + _decode_arm_bl_target(ov8_data, sfx_rel + 8)

    # Locate bouncing ▼ indicator draw (`ldr r0, [r0, #0x20]`):
    arrow_hook_off = _find_unique(
        ov8_data,
        _pack_arm(0xE5900020, 0xE2822D07, 0xE1A03001, 0xE0820180, 0xE3A02001),
        "world map bouncing arrow indicator",
    )

    # Locate end of 30-frame world-bounce travel animation (`bl play_sfx(0x30, 0)`):
    travel_pat_off = _find_unique(
        ov8_data,
        _pack_arm(0xE3A00030, 0xE3A01000, 0xE5832000),
        "world travel finish SFX",
    )
    travel_sfx_off = travel_pat_off + 12

    # Use resident ARM9 linker-padding cave (0x02002200, 560 bytes) so all bottom-screen
    # Stage HUD OAM draw routines in ov9_000 remain intact for Hold-X peeking:
    if arm9_sec0[cave_off : cave_off + 560] != b"\x00" * 560:
        raise ValueError(f"Expected unused zero cave in ARM9 at {cave_off:#x}")
    cave_ram = arm9_ram_base + cave_off

    early_return_ram = ov8_ram_base + early_return_off
    continue_stage_ram = ov8_ram_base + continue_stage_off
    start_open_ram = ov8_ram_base + start_open_off

    asm = _ArmBuilder(cave_ram)

    # 1. Main hook from Stage Select idle loop (r0 = buttons_just_pressed):
    asm.label("world_select_main")
    asm.ldr_label(1, "flag")
    asm.w(0xE3510000)  # cmp r1, #0
    asm.b("check_select", cond=0x0)

    # World Screen is open: ignore input while world travel bounce is in progress
    asm.ldr_label(2, "lit_pending")
    asm.w(0xE1D220D0)  # ldrsb r2, [r2]
    asm.w(0xE3720001)  # cmn r2, #1 (r2 == -1 means idle)
    asm.b(early_return_ram, cond=0x1)

    # Check B (0x2) or Select (0x4) -> close World Screen
    asm.w(0xE3100006)  # tst r0, #6
    asm.w(0x13A000EB)  # movne r0, #0xeb
    asm.b("do_close_sfx", cond=0x1)

    # Check A (0x1) -> confirm / travel to cursor_world
    asm.w(0xE3100001)  # tst r0, #1
    asm.b("do_confirm", cond=0x1)

    # D-pad cursor navigation across unlocked worlds (W1..W8):
    #   Layout: W1(0) - W2(1) - [W3(2)/W4(3)] - W5(4) - [W6(5)/W7(6)] - W8(7)
    asm.ldr_label(1, "cursor_world")
    asm.ldr_label(2, "lit_save")  # 0x0209b240; unlock flags are u16[8] at +0x60 (bit 0x40)
    asm.w(0xE3100010)  # tst r0, #0x10 (Right)
    asm.b("try_right", cond=0x1)
    asm.w(0xE3100020)  # tst r0, #0x20 (Left)
    asm.b("try_left", cond=0x1)
    asm.w(0xE3100040)  # tst r0, #0x40 (Up)
    asm.b("try_up", cond=0x1)
    asm.w(0xE3100080)  # tst r0, #0x80 (Down)
    asm.b(early_return_ram, cond=0x0)

    # Down: W3(2)->W4(3), W6(5)->W7(6)
    asm.w(0xE3510002)  # cmp r1, #2
    asm.w(0x13510005)  # cmpne r1, #5
    asm.b(early_return_ram, cond=0x1)
    asm.w(0xE2811001)  # add r1, r1, #1
    asm.b("check_single")

    # Up: W4(3)->W3(2), W7(6)->W6(5)
    asm.label("try_up")
    asm.w(0xE3510003)  # cmp r1, #3
    asm.w(0x13510006)  # cmpne r1, #6
    asm.b(early_return_ram, cond=0x1)
    asm.w(0xE2411001)  # sub r1, r1, #1
    asm.b("check_single")

    # Right: skip lower branch sibling (W3->W5, W6->W8), scan forward for unlocked world
    asm.label("try_right")
    asm.w(0xE3510002)  # cmp r1, #2
    asm.w(0x13510005)  # cmpne r1, #5
    asm.w(0x02811001)  # addeq r1, r1, #1
    asm.w(0xE3A03001)  # mov r3, #1
    asm.b("scan_loop")

    # Left: skip upper branch sibling (W4->W2, W7->W5), scan backward for unlocked world
    asm.label("try_left")
    asm.w(0xE3510003)  # cmp r1, #3
    asm.w(0x13510006)  # cmpne r1, #6
    asm.w(0x02411001)  # subeq r1, r1, #1
    asm.w(0xE3E03000)  # mvn r3, #0 (-1)

    asm.label("scan_loop")
    asm.w(0xE0811003)  # add r1, r1, r3
    asm.w(0xE3510007)  # cmp r1, #7
    asm.b(early_return_ram, cond=0x8)  # bhi early_return
    asm.w(0xE0820081)  # add r0, r2, r1, lsl #1
    asm.w(0xE1D006B0)  # ldrh r0, [r0, #0x60]
    asm.w(0xE3100040)  # tst r0, #0x40
    asm.b("scan_loop", cond=0x0)
    asm.b("set_cursor")

    asm.label("check_single")
    asm.w(0xE0820081)  # add r0, r2, r1, lsl #1
    asm.w(0xE1D006B0)  # ldrh r0, [r0, #0x60]
    asm.w(0xE3100040)  # tst r0, #0x40
    asm.b(early_return_ram, cond=0x0)

    asm.label("set_cursor")
    asm.str_label(1, "cursor_world")
    asm.w(0xE3A000E5)  # mov r0, #0xe5 (cursor move SFX)
    asm.w(0xE3A01000)  # mov r1, #0
    asm.bl(play_sfx_ram)
    asm.b(early_return_ram)

    # Confirm A button: travel to cursor_world (or close if already on current_world)
    asm.label("do_confirm")
    asm.ldr_label(0, "cursor_world")
    asm.ldr_label(1, "lit_save")
    asm.w(0xE5911020)  # ldr r1, [r1, #0x20] (current_world)
    asm.w(0xE1500001)  # cmp r0, r1
    asm.w(0x03A000E9)  # moveq r0, #0xe9
    asm.b("do_close_sfx", cond=0x0)
    asm.ldr_label(2, "lit_pending")
    asm.w(0xE5C20000)  # strb r0, [r2] (pending_travel_world = cursor_world)
    asm.ldr_label(0, "lit_anim_obj")
    asm.w(0xE3A01000)  # mov r1, #0 (mode 0 = travel to another world)
    asm.bl(start_travel_anim_ram)
    asm.w(0xE3A000E9)  # mov r0, #0xe9 (confirm SFX)
    asm.w(0xE3A01000)  # mov r1, #0
    asm.bl(play_sfx_ram)
    asm.b(early_return_ram)

    asm.label("do_close_sfx")
    asm.w(0xE3A01000)  # mov r1, #0
    asm.bl(play_sfx_ram)
    asm.bl("close_world_screen")
    asm.b(early_return_ram)

    # Shared subroutine: close World Screen & restore Stage Select on TOP screen
    asm.label("close_world_screen")
    asm.w(0xE3A01000)  # mov r1, #0
    asm.str_label(1, "flag")
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.w(0xE2801C03)  # add r1, r0, #0x300
    asm.w(0xE1D120B4)  # ldrh r2, [r1, #4]
    asm.w(0xE3822902)  # orr r2, r2, #0x8000
    asm.w(0xE1C120B4)  # strh r2, [r1, #4]
    asm.w(0xE2801A01)  # add r1, r0, #0x1000
    asm.w(0xE5912000)  # ldr r2, [r1]
    asm.w(0xE3C22C1F)  # bic r2, r2, #0x1f00
    asm.w(0xE5812000)  # str r2, [r1]
    asm.ldr_label(2, "saved_dispcnt")
    asm.w(0xE3520000)  # cmp r2, #0
    asm.w(0x15802000)  # strne r2, [r0]
    asm.w(0xE12FFF1E)  # bx lr

    # World Screen closed: check Select (0x4), else Start (0x8)
    asm.label("check_select")
    asm.w(0xE3100004)  # tst r0, #4
    asm.b("open_world_screen", cond=0x1)
    asm.w(0xE2100008)  # ands r0, r0, #8
    asm.b(continue_stage_ram, cond=0x0)
    asm.b(start_open_ram)

    # Open World Screen on TOP screen (initialize cursor_world = current_world)
    asm.label("open_world_screen")
    asm.ldr_label(1, "lit_save")
    asm.w(0xE5911020)  # ldr r1, [r1, #0x20]
    asm.str_label(1, "cursor_world")
    asm.w(0xE3A01001)  # mov r1, #1
    asm.str_label(1, "flag")
    asm.w(0xE3A000EB)  # mov r0, #0xeb
    asm.w(0xE3A01000)  # mov r1, #0
    asm.bl(play_sfx_ram)
    asm.w(0xE3A00301)  # mov r0, #0x04000000
    asm.w(0xE2801A01)  # add r1, r0, #0x1000
    asm.w(0xE5912000)  # ldr r2, [r1]
    asm.w(0xE3822C1F)  # orr r2, r2, #0x1f00
    asm.w(0xE5812000)  # str r2, [r1]
    asm.w(0xE5902000)  # ldr r2, [r0]
    asm.str_label(2, "saved_dispcnt")
    asm.w(0xE3C22C1F)  # bic r2, r2, #0x1f00
    asm.w(0xE5802000)  # str r2, [r0]
    asm.w(0xE2801C03)  # add r1, r0, #0x300
    asm.w(0xE1D120B4)  # ldrh r2, [r1, #4]
    asm.w(0xE3C22902)  # bic r2, r2, #0x8000
    asm.w(0xE1C120B4)  # strh r2, [r1, #4]
    asm.b(early_return_ram)

    # 2. Hook at 0x020e2d40: draw bouncing ▼ arrow above cursor_world when World Screen is open
    asm.label("draw_cursor_arrow_hook")
    asm.ldr_label(3, "flag")
    asm.w(0xE3530000)  # cmp r3, #0
    asm.w(0x05900020)  # ldreq r0, [r0, #0x20]
    asm.ldr_label(0, "cursor_world", cond=0x1)  # ldrne r0, cursor_world
    asm.w(0xE12FFF1E)  # bx lr

    # 3. Hook at 0x020e3450: restore top screen when 30-frame world travel bounce finishes
    asm.label("travel_finish_hook")
    asm.w(0xE92D4000)  # push {lr}
    asm.ldr_label(0, "flag")
    asm.w(0xE3500000)  # cmp r0, #0
    asm.bl("close_world_screen", cond=0x1)
    asm.w(0xE3A00030)  # mov r0, #0x30
    asm.w(0xE3A01000)  # mov r1, #0
    asm.w(0xE8BD4000)  # pop {lr}
    asm.b(play_sfx_ram)

    # State & literals:
    asm.label("flag")
    asm.w(0x00000000)
    asm.label("saved_dispcnt")
    asm.w(0x00000000)
    asm.label("cursor_world")
    asm.w(0x00000000)
    asm.label("lit_save")
    asm.w(save_data_addr)
    asm.label("lit_pending")
    asm.w(pending_travel_addr)
    asm.label("lit_anim_obj")
    asm.w(travel_anim_obj_addr)

    blob = asm.finish(max_bytes=560)
    arm9_sec0[cave_off : cave_off + len(blob)] = blob

    # Install the 3 hooks in ov9_008:
    struct.pack_into(
        "<I",
        ov8_data,
        hook_off,
        _encode_arm_b(ov8_ram_base + hook_off, asm._labels["world_select_main"]),
    )
    struct.pack_into(
        "<I",
        ov8_data,
        arrow_hook_off,
        _encode_arm_bl(ov8_ram_base + arrow_hook_off, asm._labels["draw_cursor_arrow_hook"]),
    )
    struct.pack_into(
        "<I",
        ov8_data,
        travel_sfx_off,
        _encode_arm_bl(ov8_ram_base + travel_sfx_off, asm._labels["travel_finish_hook"]),
    )
    offsets["world_select_cave"] = cave_off

    return offsets


_WORLD_SELECT_GLYPHS: dict[str, list[str]] = {
    "S": [
        " ##### ",
        "##   ##",
        "##     ",
        " ####  ",
        "   ### ",
        "     ##",
        "##   ##",
        "##   ##",
        " ##### ",
    ],
    "e": [
        "      ",
        "      ",
        "      ",
        " #### ",
        "##  ##",
        "##  ##",
        "######",
        "##    ",
        " #####",
    ],
    "l": [
        "## ",
        "## ",
        "## ",
        "## ",
        "## ",
        "## ",
        "## ",
        "## ",
        "###",
    ],
    "c": [
        "      ",
        "      ",
        "      ",
        " #####",
        "##  ##",
        "##    ",
        "##    ",
        "##  ##",
        " #####",
    ],
    "t": [
        "      ",
        "  ##  ",
        "  ##  ",
        "######",
        "  ##  ",
        "  ##  ",
        "  ##  ",
        "  ##  ",
        "  ##  ",
    ],
}


def patch_world_select_banner(bncd_bytes: bytes, bncl_bytes: bytes) -> tuple[bytes, bytes]:
    """Replace 'Tap a world to travel there.' with 'Select a world to travel there.' in BNCD/BNCL.

    - Re-renders cell 35 (7 x 32x16 4bpp sprites, 224x16px, starting at tile 0x11e)
      keeping ' a world to travel there.' pixel-for-pixel identical and drawing
      'Select' in the matching 2px-stroke yellow + 1px black outline font.
    - Nudges the two flanking yellow up-arrows (BNCL objs 54 & 55) outward by 9px
      so they frame the wider text cleanly without overlap.
    """
    bncd = bytearray(bncd_bytes)
    bncl = bytearray(bncl_bytes)

    magic, _, n_cells, cells_off, sub_off, tiles_off, _ = struct.unpack_from("<4sHHIIII", bncd, 0)
    if magic != b"JNCD" or n_cells <= 35:
        raise ValueError("Unexpected JNCD header in UI_O_1P_course_select_d.nce.bncd")
    _, sub_idx, sub_count = struct.unpack_from("<HHH", bncd, cells_off + 35 * 6)
    if sub_count != 7:
        raise ValueError(f"Expected 7 subcells for world select banner, got {sub_count}")
    tile_base = struct.unpack_from("<H", bncd, sub_off + sub_idx * 12 + 8)[0]

    w, h = 224, 16
    orig = [[0] * w for _ in range(h)]
    for s in range(7):
        tbase = tile_base + s * 8
        for ty in range(2):
            for tx in range(4):
                toff = tiles_off + (tbase + ty * 4 + tx) * 32
                for py in range(8):
                    for px in range(0, 8, 2):
                        b = bncd[toff + py * 4 + px // 2]
                        orig[ty * 8 + py][s * 32 + tx * 8 + px] = b & 0xF
                        orig[ty * 8 + py][s * 32 + tx * 8 + px + 1] = (b >> 4) & 0xF

    word = "Select"
    sel_w = sum(len(_WORLD_SELECT_GLYPHS[ch][0]) for ch in word) + (len(word) - 1)
    rest_start, rest_end = 43, 201  # exact pixel span of " a world to travel there."
    rest_w = rest_end - rest_start + 1
    start_x = (w - (sel_w + rest_w)) // 2

    fill = [[0] * w for _ in range(h)]
    x = start_x
    for ch in word:
        g = _WORLD_SELECT_GLYPHS[ch]
        for ry, row in enumerate(g):
            for rx, px_ch in enumerate(row):
                if px_ch == "#":
                    fill[4 + ry][x + rx] = 2
        x += len(g[0]) + 1

    for y in range(h):
        for sx in range(rest_start, rest_end + 1):
            if orig[y][sx] == 2:
                fill[y][x + (sx - rest_start)] = 2

    out = [row[:] for row in fill]
    for y in range(h):
        for cx in range(w):
            if fill[y][cx] == 0:
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = y + dy, cx + dx
                        if 0 <= ny < h and 0 <= nx < w and fill[ny][nx] == 2:
                            out[y][cx] = 1
                            break
                    if out[y][cx] == 1:
                        break

    for s in range(7):
        tbase = tile_base + s * 8
        for ty in range(2):
            for tx in range(4):
                toff = tiles_off + (tbase + ty * 4 + tx) * 32
                for py in range(8):
                    for px in range(0, 8, 2):
                        lo = out[ty * 8 + py][s * 32 + tx * 8 + px] & 0xF
                        hi = out[ty * 8 + py][s * 32 + tx * 8 + px + 1] & 0xF
                        bncd[toff + py * 4 + px // 2] = lo | (hi << 4)

    # Nudge the two yellow up-arrows (objs 54 & 55) outward by 9px in JNCL:
    jmagic, _, n_objs = struct.unpack_from("<4sHH", bncl, 0)
    if jmagic == b"JNCL" and n_objs > 55:
        x_left = struct.unpack_from("<H", bncl, 8 + 54 * 8)[0]
        x_right = struct.unpack_from("<H", bncl, 8 + 55 * 8)[0]
        struct.pack_into("<H", bncl, 8 + 54 * 8, x_left - 9)
        struct.pack_into("<H", bncl, 8 + 55 * 8, x_right + 9)

    return bytes(bncd), bytes(bncl)


_PRESS_R_GLYPHS: dict[str, list[str]] = {
    "P": [
        "####### ",
        "########",
        "###  ###",
        "###  ###",
        "########",
        "####### ",
        "###     ",
        "###     ",
        "###     ",
        "###     ",
    ],
    "r": [
        "      ",
        "      ",
        "      ",
        "## ###",
        "######",
        "###   ",
        "###   ",
        "###   ",
        "###   ",
        "###   ",
    ],
    "e": [
        "       ",
        "       ",
        "       ",
        " ##### ",
        "#######",
        "### ###",
        "#######",
        "###    ",
        "#######",
        " ##### ",
    ],
    "s": [
        "       ",
        "       ",
        "       ",
        " ######",
        "#######",
        "###    ",
        " ######",
        "    ###",
        "#######",
        "###### ",
    ],
    " ": [
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
        "    ",
    ],
    "R": [
        "####### ",
        "########",
        "###  ###",
        "###  ###",
        "########",
        "####### ",
        "### ### ",
        "###  ###",
        "###  ###",
        "###  ###",
    ],
    "!": [
        "####",
        "####",
        "####",
        "####",
        "####",
        "####",
        "    ",
        "    ",
        "####",
        "####",
    ],
}


def patch_press_r_bubble(ncg_bytes: bytes) -> bytes:
    """Replace 'Touch!' with 'Press R!' in UI_O_1P_game_in_d_ncg.bin (tiles 416..435, 80x16 4bpp).

    Preserves the exact speech-bubble border and pointer opening while rendering 'Press R!'
    in the matching 3-tone vertical gradient (colors 6/5/4) with 1px bottom-right drop shadow (3).
    """
    was_compressed = len(ncg_bytes) > 0 and ncg_bytes[0] == 0x10
    dec = bytearray(ndspy.lz10.decompress(ncg_bytes) if was_compressed else ncg_bytes)
    if len(dec) < (436 * 32):
        raise ValueError(f"Unexpected UI_O_1P_game_in_d_ncg.bin size: {len(dec)}")

    # Unpack the 3 contiguous OAM sprites (32x16 @ 416, 32x16 @ 424, 16x16 @ 432) -> 80x16 canvas
    def _unpack_block(tile_start: int, tw: int, th: int) -> list[list[int]]:
        grid = [[0] * (tw * 8) for _ in range(th * 8)]
        for ty in range(th):
            for tx in range(tw):
                toff = (tile_start + ty * tw + tx) * 32
                for py in range(8):
                    for px in range(0, 8, 2):
                        b = dec[toff + py * 4 + px // 2]
                        grid[ty * 8 + py][tx * 8 + px] = b & 0xF
                        grid[ty * 8 + py][tx * 8 + px + 1] = (b >> 4) & 0xF
        return grid

    g1 = _unpack_block(416, 4, 2)
    g2 = _unpack_block(424, 4, 2)
    g3 = _unpack_block(432, 2, 2)
    canvas = [g1[y] + g2[y] + g3[y] for y in range(16)]

    # Clear interior text area (y=3..13, x=4..75) back to bubble background color 2:
    for y in range(3, 14):
        for x in range(4, 76):
            if canvas[y][x] in (3, 4, 5, 6):
                canvas[y][x] = 2

    # Render 'Press R!' mask centered in x=5..74 (70px wide), y=3..12 (10px tall):
    text = "Press R!"
    gaps = [1 if (text[i] == " " or text[i + 1] == " ") else 2 for i in range(len(text) - 1)]
    total_w = sum(len(_PRESS_R_GLYPHS[ch][0]) for ch in text) + sum(gaps)
    start_x = 5 + (70 - total_w) // 2

    mask = [[False] * 80 for _ in range(16)]
    cx = start_x
    for idx, ch in enumerate(text):
        glyph = _PRESS_R_GLYPHS[ch]
        for ry, row in enumerate(glyph):
            for rx, px_ch in enumerate(row):
                if px_ch == "#":
                    mask[3 + ry][cx + rx] = True
        cx += len(glyph[0]) + (gaps[idx] if idx < len(gaps) else 0)

    # Apply 1px bottom-right drop shadow (color 3) and 3-tone vertical gradient (6 / 5 / 4):
    for y in range(3, 14):
        for x in range(4, 76):
            if mask[y][x]:
                if y <= 7:
                    canvas[y][x] = 6
                elif y <= 10:
                    canvas[y][x] = 5
                else:
                    canvas[y][x] = 4
            elif mask[y - 1][x - 1]:
                canvas[y][x] = 3

    def _pack_block(tile_start: int, tw: int, th: int, x_off: int) -> None:
        for ty in range(th):
            for tx in range(tw):
                toff = (tile_start + ty * tw + tx) * 32
                for py in range(8):
                    for px in range(0, 8, 2):
                        lo = canvas[ty * 8 + py][x_off + tx * 8 + px] & 0xF
                        hi = canvas[ty * 8 + py][x_off + tx * 8 + px + 1] & 0xF
                        dec[toff + py * 4 + px // 2] = lo | (hi << 4)

    _pack_block(416, 4, 2, 0)
    _pack_block(424, 4, 2, 32)
    _pack_block(432, 2, 2, 64)

    return ndspy.lz10.compress(bytes(dec)) if was_compressed else bytes(dec)


def patch_pause_menu_bmg(bmg_bytes: bytes) -> bytes:
    """Remove 'Quit' and append 'Use Item' + Score/Mario/Star Coin info to Pause Menu BMG."""
    bmg = ndspy.bmg.BMG(bmg_bytes)
    for msg_id in (10, 11):
        if msg_id >= len(bmg.messages):
            raise ValueError(f"Expected message {msg_id} in game.bmg")
        parts = list(bmg.messages[msg_id].stringParts)
        # Strip the trailing '\nQuit' (localized) line from the last string part:
        if parts and isinstance(parts[-1], str) and "\n" in parts[-1]:
            parts[-1] = parts[-1][: parts[-1].rfind("\n")]
        parts.append(
            "\nUse Item:             "
            "\nScore: 00000000"
            "\nMario x 00"
            "\nStar Coin: \u2606 \u2606 \u2606"
        )
        bmg.messages[msg_id].stringParts = parts
    return bmg.save()


def patch_menu_window_8_lines(arm9_sec0: bytearray) -> dict[str, int]:
    """Patch ARM9 MenuWindow to support 8 lines (14px/line = 112px) inside a 128px native frame.

    - Re-tiles the MenuWindow text OAM table (0x0202bb8c) from 28x12 tiles (8 sprites,
      336 tiles) to 20x16 tiles (6 sprites, 320 tiles = 160x128px, fits in same VRAM).
    - Updates MenuWindow canvas dimensions (r2=20, r3=16), sprite count (8 -> 6),
      and screen centering (x: +0x30, y: +0x20, height: 0x80).
    - Sets newline step to 14px (0x0e) and line spacing to 0px so 8 lines = 112px,
      leaving 8px of clean black padding above line 0 and below line 7 inside the
      128px ov9_011 white-framed box.
    - Caps the cursor-X bounds loop at 6 entries so lines 6..7 never overflow the
      6-byte cursor X arrays in MenuWindow.
    """
    offsets: dict[str, int] = {}

    # 1. Re-tile 8-sprite 28x12 text OAM table -> 6-sprite 20x16 (160x128px, 320 tiles)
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
    new_tbl = struct.pack(
        "<" + "HHHHI" * 8,
        0, 0, 0, 0, 0xC0000000,      # 64x64 @ (0, 0)
        8, 0, 64, 0, 0xC0000000,     # 64x64 @ (64, 0)
        16, 0, 128, 0, 0xC0008000,   # 32x64 @ (128, 0)
        0, 8, 160, 0, 0xC0000000,    # 64x64 @ (0, 64)
        8, 8, 224, 0, 0xC0000000,    # 64x64 @ (64, 64)
        16, 8, 288, 0, 0xC0008000,   # 32x64 @ (128, 64)
        0, 0, 0, 0, 0,               # unused
        0, 0, 0, 0, 0,               # unused
    )
    offsets["menu_oam_table"] = _replace_unique(
        arm9_sec0, orig_tbl, new_tbl, "MenuWindow text OAM layout table"
    )

    # 2. Update MenuWindow::open sprite count (8 -> 6) and canvas size (28x12 -> 20x16):
    offsets["menu_oam_count_1"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE1A03005, 0xE3A01008, 0xE58D4004),
        _pack_arm(0xE1A03005, 0xE3A01006, 0xE58D4004),
        "MenuWindow OAM build count",
    )
    offsets["menu_canvas_size"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE3A0201C, 0xE3A0300C, 0xE58D7004),
        _pack_arm(0xE3A02014, 0xE3A03010, 0xE58D7004),
        "MenuWindow text canvas dimensions",
    )
    offsets["menu_oam_count_2"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE1A00005, 0xE3A02008, 0xEB000695),
        _pack_arm(0xE1A00005, 0xE3A02006, 0xEB000695),
        "MenuWindow text copy sprite count",
    )

    # 3. Update text draw origin: x = +0x30 (centered 160px), y = +0x20 (centered 128px):
    offsets["menu_text_origin"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE5D42074, 0xE285C030, 0xE2861010, 0xE08C2002),
        _pack_arm(0xE5D42074, 0xE285C020, 0xE2861030, 0xE08C2002),
        "MenuWindow text draw origin",
    )

    # 4. Update MenuWindow::setLineCount (14px/line -> 8 * 14 = 112px -> 8px top/bottom padding in 128px box):
    offsets["menu_line_h_mode1"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE3A02013, 0xE0020291, 0xE2421003, 0xE2611049),
        _pack_arm(0xE3A0200E, 0xE0020291, 0xE2421000, 0xE2611049),
        "MenuWindow mode 1 line height",
    )
    offsets["menu_line_h_mode0"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE3A02013, 0xE0020291, 0xE2421003, 0xE2611060),
        _pack_arm(0xE3A0200E, 0xE0020291, 0xE2421000, 0xE2611080),
        "MenuWindow mode 0 line height",
    )

    # 5. Update cursor Y-stride (14px) and base Y (+0x37 -> +0x27):
    offsets["menu_cursor_stride"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE5D02074, 0xE3A00013, 0xE0202091, 0xE2800037),
        _pack_arm(0xE5D02074, 0xE3A0000E, 0xE0202091, 0xE2800027),
        "MenuWindow cursor Y stride",
    )

    # 6. Font renderer line spacing (3px -> 0px) and newline Y step (16px -> 14px):
    #    EUR (A2DP) uses struct offsets 0x175/0x170/0x820; USA (A2DE) uses 0x151/0x14c/0x5e0.
    for old_sp, new_sp in (
        (
            _pack_arm(0xE3A00003, 0xE5C50175, 0xE3A0000D, 0xE5C50170),
            _pack_arm(0xE3A00000, 0xE5C50175, 0xE3A0000D, 0xE5C50170),
        ),
        (
            _pack_arm(0xE3A00003, 0xE5C50151, 0xE3A0000D, 0xE5C5014C),
            _pack_arm(0xE3A00000, 0xE5C50151, 0xE3A0000D, 0xE5C5014C),
        ),
    ):
        if old_sp in arm9_sec0:
            offsets["menu_font_spacing"] = _replace_unique(
                arm9_sec0, old_sp, new_sp, "MenuWindow font line spacing"
            )
            break
    else:
        raise ValueError("Could not find expected ARM pattern for: MenuWindow font line spacing")

    for old_nl, new_nl in (
        (
            _pack_arm(0xE5D31175, 0xE5923820, 0xE2811010, 0xE0831001),
            _pack_arm(0xE5D31175, 0xE5923820, 0xE281100E, 0xE0831001),
        ),
        (
            _pack_arm(0xE5D31151, 0xE59235E0, 0xE2811010, 0xE0831001),
            _pack_arm(0xE5D31151, 0xE59235E0, 0xE281100E, 0xE0831001),
        ),
    ):
        if old_nl in arm9_sec0:
            offsets["menu_newline_step"] = _replace_unique(
                arm9_sec0, old_nl, new_nl, "MenuWindow font newline Y step"
            )
            break
    else:
        raise ValueError("Could not find expected ARM pattern for: MenuWindow font newline Y step")

    # 7. Cap cursor-X loop at 6 lines so lines 6..7 never overflow [r6+0x64..0x6f]:
    offsets["menu_cursor_x_cap"] = _replace_unique(
        arm9_sec0,
        _pack_arm(0xE5960060, 0xE2844001, 0xE1540000, 0x3AFFFFEF),
        _pack_arm(0xE3A00006, 0xE2844001, 0xE1540000, 0x3AFFFFEF),
        "MenuWindow cursor X loop cap",
    )

    return offsets


def patch_mask_x_button(arm9_sec0: bytearray, arm9_sec3: bytearray) -> dict[str, int]:
    """Mask out X (0x0400) from NSMB's PAD_Read key masks (`0x00002fff` -> `0x00002bff`).

    In NSMB, X is a duplicate of Y (Run / Fireball). Masking X from both ARM9 PAD_Read
    pools (`sections[0]` and `sections[3]`) prevents holding X to peek at the bottom-screen
    Stage HUD from accidentally throwing fireballs or dashing; Y handles Run / Fireball.
    """
    pad0_pat = _find_unique(
        arm9_sec0,
        _pack_arm(0x04000130, 0x027FFFA8, 0x00002FFF),
        "NSMB ARM9 sec0 PAD_Read key mask",
    )
    pad3_pat = _find_unique(
        arm9_sec3,
        _pack_arm(0x027FFFA8, 0x04000130, 0x00002FFF),
        "NSMB ARM9 sec3 PAD_Read key mask",
    )
    mask0_off = pad0_pat + 8
    mask3_off = pad3_pat + 8
    struct.pack_into("<I", arm9_sec0, mask0_off, 0x00002BFF)
    struct.pack_into("<I", arm9_sec3, mask3_off, 0x00002BFF)
    return {"pad_read_x_mask_sec0": mask0_off, "pad_read_x_mask_sec3": mask3_off}


def patch_stage_pause_menu(
    ov0_data: bytearray,
    arm9_sec0: bytearray,
    ov0_ram_base: int = 0x020AAF80,
    arm9_ram_base: int = 0x02000000,
    cave_a_off: int = 0x2440,
    cave_b_off: int = 0x2640,
) -> dict[str, int]:
    """Patch ARM9 Overlay 0 (+ resident ARM9 caves) for Stage HUD Hold-X peek & Pause Menu integration.

    1. Hides bottom-screen stage HUD by default (`REG_DISPCNT_SUB` `0x1f00` / `0x1c00` -> NOP)
       while keeping all bottom-screen Stage HUD OAM draw routines intact.
    2. Adds Hold-X in-stage peeking: holding X swaps the full bottom-screen Stage HUD
       (progress bar, reserve item, score, lives, Star Coins) onto the top screen and blanks
       the bottom screen; releasing X or pausing immediately restores gameplay on top.
    3. Hooks Pause Menu open (`bl PauseMenu_OpenWindow`) to dynamically format
       the live Item name, Score, Mario count, and Star Coins into the in-memory
       `game.bmg` message 10/11 buffer before rendering.
    4. Hooks Pause Menu A-button selection for index 3 (`Use Item`) to close the
       Pause Menu and set `request_use_item = 1` (or play buzz SFX `0xee` if None).
    5. Hooks the reserve-item drop trigger (`bl check_item_tap`) so
       `request_use_item = 1` triggers the exact native reserve item drop on the
       first unpaused frame.
    """
    offsets: dict[str, int] = {}

    # 1. Hide bottom-screen stage HUD in ov9_000:
    offsets["hide_stage_sub_1"] = _replace_unique(
        ov0_data,
        _pack_arm(0xE3C00C1F, 0xE3800C1F, 0xE5810000),
        _pack_arm(0xE3C00C1F, 0xE1A00000, 0xE5810000),
        "stage Sub BG/OBJ enable (0x1f00)",
    )
    offsets["hide_stage_sub_2"] = _replace_unique(
        ov0_data,
        _pack_arm(0xE3C00C1F, 0xE3800B07, 0xE5810000),
        _pack_arm(0xE3C00C1F, 0xE1A00000, 0xE5810000),
        "stage Sub BG/OBJ enable (0x1c00)",
    )

    # 2. Pause Menu cursor max index stays at its native 3:
    #    0=Continue, 1=Return to map, 2=Options, 3=Use Item (Quit removed).

    # 3. Locate Pause Menu open call (`bl PauseMenu_OpenWindow`) in Start press handler:
    #    mov r1, #0 ; strb r1, [r0] ; bl PauseMenu_OpenWindow ; ldr r0, [pc, #0x298] ; mov r1, #0 ; strb r1, [r0]
    pause_open_pat = _find_unique(
        ov0_data,
        _pack_arm(0xE59F0290, 0xE3A01000, 0xE5C01000),
        "pause menu open window call",
    )
    pause_open_bl_off = pause_open_pat + 12
    pause_open_target = _decode_arm_bl_target(ov0_data, pause_open_bl_off)

    # Extract BMG pointer address (0x020dc974) and cleared flag address (0x020dc94c) from PauseMenu_OpenWindow:
    # Look for `ldrb ip, [r2]` (0xe5d2c000), `ldr r3, [pc, #0x74]`, `ldrb r2, [r0]`
    open_win_anchor = _find_unique(
        ov0_data,
        _pack_arm(0xE5D2C000, 0xE59F3074, 0xE5D02000),
        "PauseMenu_OpenWindow cleared/BMG pointers",
    )
    cleared_flag_addr = _decode_arm_pc_ldr_value(ov0_data, open_win_anchor - 4)
    bmg_ptr_addr = _decode_arm_pc_ldr_value(ov0_data, open_win_anchor + 40)

    # 4. Locate Pause Menu A-button `cmp r0, #3 ; bne exit` (`0x020b4404` EUR / `0x020a2238` USA):
    #    cmp r0, #3 ; bne exit ; ldr r1, ... ; mov r3, #3
    #    Since Quit is removed, index 3 is now 'Use Item', so we hook at +8 (when r0 == 3).
    quit_cmp_off = _find_unique(
        ov0_data,
        _pack_arm(0xE3500003, 0x1A0000A3, 0xE59F1328, 0xE3A03003),
        "pause menu Quit/UseItem selection branch",
    )
    use_item_branch_off = quit_cmp_off + 8
    pause_exit_off = (quit_cmp_off + 4) + 8 + (0xA3 << 2)
    # Decode play_sfx from `mov r0, #0xe9 ; mov r1, #0 ; bl play_sfx` just above quit_cmp_off,
    # and extract the region-specific Continue close-menu instructions (`addeq r0, r5, ...` / `strbeq r1, [r0, ...]`)
    # directly from sfx_anchor - 16 and sfx_anchor - 8:
    sfx_anchor = ov0_data.find(_pack_arm(0xE3A000E9, 0xE3A01000), quit_cmp_off - 0x80, quit_cmp_off)
    if sfx_anchor == -1:
        raise ValueError("Could not find play_sfx call in pause menu handler")
    play_sfx_target = _decode_arm_bl_target(ov0_data, sfx_anchor + 8)
    (close_add_eq,) = struct.unpack_from("<I", ov0_data, sfx_anchor - 16)
    (close_strb_eq,) = struct.unpack_from("<I", ov0_data, sfx_anchor - 8)
    close_add_al = (close_add_eq & 0x0FFFFFFF) | 0xE0000000
    close_strb_al = (close_strb_eq & 0x0FFFFFFF) | 0xE0000000

    # 5. Locate reserve item drop entry (`0x020d239c`) and touch-screen gate (`0x020d2310`):
    #    At 0x020d23b0: bl canUseReserveItem ; cmp r0, #0 ; beq +0x14 ; mov r0, r4 ; ldr r1, [r0] ; ldr r1, [r1, #0x100] ; blx r1
    tap_pat_off = _find_unique(
        ov0_data,
        _pack_arm(0xE3500000, 0x0A000005, 0xE1A00004, 0xE5901000, 0xE5911100, 0xE12FFF31),
        "reserve item tap check",
    )
    can_use_item_off = _decode_arm_bl_target(ov0_data, tap_pat_off - 4)
    # Allow reserve item to stay full-color and usable while Hold-X peeks (REG_POWCNT1 bit 15 == 0):
    # Inside canUseReserveItem, NSMB checks `REG_POWCNT1 & 0x8000` and returns 0 (graying out the
    # item icon and blocking drops) whenever screens are swapped. NOP that `beq return_0`:
    powcnt_chk = _pack_arm(0xE1D000B0, 0xE2000902, 0xE1B007C0)
    powcnt_rel = ov0_data.find(powcnt_chk, can_use_item_off, can_use_item_off + 0x60)
    if powcnt_rel == -1:
        raise ValueError("Could not find REG_POWCNT1 check inside canUseReserveItem")
    struct.pack_into("<I", ov0_data, powcnt_rel + 12, 0xE1A00000)  # nop `beq return_0`
    offsets["allow_item_while_peeking"] = powcnt_rel + 12

    # Also force the Sub OBJ item palette loader (`0x020be0bc`) to always load the full-color
    # palette instead of the grayscale palette when REG_POWCNT1 bit 15 == 0 (Hold-X peek):
    pal_chk = _pack_arm(0xE1D000B0, 0xE2000902, 0xE1B007C0, 0x1A00000C)
    pal_off = _find_unique(ov0_data, pal_chk, "StageHUD reserve item grayscale palette check")
    struct.pack_into("<I", ov0_data, pal_off + 12, 0xEA00000C)  # bne -> b (always color!)
    offsets["keep_item_color_while_peeking"] = pal_off + 12
    # Always show the "Press R!" bubble above the reserve item icon whenever a usable item is held
    # (originally gated by a blink timer `beq` and a first-3-uses counter `bgt` in ov9_000):
    bubble_chk = _pack_arm(0xE3500000, 0x0A000023, 0xE59F0200, 0xE7900001, 0xE3500003, 0xCA00001F)
    bubble_off = _find_unique(ov0_data, bubble_chk, "StageHUD Press R! bubble display gate")
    struct.pack_into("<I", ov0_data, bubble_off + 4, 0xE1A00000)   # nop `beq skip`
    struct.pack_into("<I", ov0_data, bubble_off + 20, 0xE1A00000)  # nop `bgt skip`
    offsets["always_show_press_r_bubble"] = bubble_off

    pause_menu_open_addr = _decode_arm_pc_ldr_value(ov0_data, can_use_item_off + 0x5C)
    pause_flag_addr = _decode_arm_pc_ldr_value(ov0_data, can_use_item_off + 0x78)
    drop_entry_off = tap_pat_off - 0x18  # 0x020d239c: mov r0, r6 ; bl getPlayer ; ... ; bl canUseReserveItem

    #    At 0x020d2310: ldr r1, [pc, #0x258] ; mov r2, #0 ; ldrb r0, [r1, r6] ; add r5, r1, r6 ; cmp r0, #0
    touch_gate_anchor = _find_unique(
        ov0_data,
        _pack_arm(0xE3A02000, 0xE7D10006, 0xE0815006, 0xE3500000),
        "reserve item touch-screen gate",
    )
    touch_gate_off = touch_gate_anchor - 4

    # 6. Locate getters (`getPlayerLives`, `getPlayerScore`, `getInventoryItem`, `toBCD`, `getStarCoin`, star_coin_run_mask):
    #    In StageHUD update (0x020d1220..0x020d1254):
    #      bl getPlayerLives ; mov r4, r0 ; mov r0, sl ; mov r1, r4 ; bl toBCD ; add r1, sl, r5, lsl #2 ; str r0, [r1, #0x44]
    #      ...
    #      bl getPlayerScore ; mov r4, r0 ; mov r0, sl ; mov r1, r4 ; bl toBCD ; ...
    lives_store_off = _find_unique(
        ov0_data,
        _pack_arm(0xE08A1105, 0xE5810044),
        "StageHUD getPlayerLives / toBCD",
    )
    lives_anchor = lives_store_off - 16
    get_lives_target = _decode_arm_bl_target(ov0_data, lives_anchor - 4)
    to_bcd_target = _decode_arm_bl_target(ov0_data, lives_anchor + 12)
    get_score_target = _decode_arm_bl_target(ov0_data, lives_anchor + 48)

    #    In reserve item draw (0x020d0784):
    #      mov r0, r7 ; bl getInventoryItem ; movs r1, r0 ; bne +0x20
    inv_anchor = _find_unique(
        ov0_data,
        _pack_arm(0xE1B01000, 0x1A000008, 0xE59F0150, 0xE1D000B0),
        "StageHUD getInventoryItem",
    )
    get_item_target = _decode_arm_bl_target(ov0_data, inv_anchor - 4)

    #    In Star Coin draw (0x020d0950):
    #      ldrb r0, [fp] ; and r0, r0, r7, lsl sb ; ands r0, r0, #0xff ; bne +0xc ; mov r0, sb ; bl getStarCoin
    sc_anchor = _find_unique(
        ov0_data,
        _pack_arm(0xE5DB0000, 0xE0000917, 0xE21000FF, 0x1A000003, 0xE1A00009),
        "StageHUD Star Coin check",
    )
    get_star_coin_target = _decode_arm_bl_target(ov0_data, sc_anchor + 20)
    star_coin_mask_addr = _decode_arm_pc_ldr_value(ov0_data, sc_anchor - 20)

    # 7. Use resident ARM9 linker-padding caves (`0x02002440` 512B + `0x02002640` 512B)
    #    so all original bottom-screen Stage HUD OAM draw routines in ov9_000 stay intact
    #    for Hold-X bottom-screen peeking:
    if arm9_sec0[cave_a_off : cave_a_off + 512] != b"\x00" * 512:
        raise ValueError(f"Expected unused zero cave A in ARM9 at {cave_a_off:#x}")
    if arm9_sec0[cave_b_off : cave_b_off + 512] != b"\x00" * 512:
        raise ValueError(f"Expected unused zero cave B in ARM9 at {cave_b_off:#x}")
    cave_a_ram = arm9_ram_base + cave_a_off
    cave_b_ram = arm9_ram_base + cave_b_off

    # 8a. Assemble Cave A: Hold-X peek + check_request_use_item + handle_use_item + item_names (<= 512B)
    asm_a = _ArmBuilder(cave_a_ram)

    asm_a.label("check_request_use_item")
    asm_a.w(0xE3560000)  # cmp r6, #0 (player 0 only)
    asm_a.b("use_item_ret_early", cond=0x1)

    # --- Hold X to peek at bottom-screen Stage HUD on TOP screen ---
    asm_a.ldr_label(1, "lit_pause_flag")
    asm_a.w(0xE5911000)  # ldr r1, [r1]
    asm_a.w(0xE3110001)  # tst r1, #1 (game paused?)
    asm_a.b("peek_off_check", cond=0x1)
    asm_a.ldr_label(1, "lit_pause_open")
    asm_a.w(0xE5D11000)  # ldrb r1, [r1]
    asm_a.w(0xE3510000)  # cmp r1, #0 (pause menu open?)
    asm_a.b("peek_off_check", cond=0x1)
    # Not paused: check X button (bit 10 = 0x400 active-low in HW_BUTTON_XY_BUF @ 0x027FFFA8)
    asm_a.ldr_label(1, "lit_xy_buf")
    asm_a.w(0xE1D110B0)  # ldrh r1, [r1]
    asm_a.w(0xE3110B01)  # tst r1, #0x400 (Z=1 iff X is held)
    asm_a.b("peek_off_check", cond=0x1)
    # X held -> enter peek mode if not already active:
    asm_a.ldr_label(0, "peek_active")
    asm_a.w(0xE3500000)  # cmp r0, #0
    asm_a.b("check_peek_r", cond=0x1)
    asm_a.w(0xE3A00001)  # mov r0, #1
    asm_a.str_label(0, "peek_active")
    asm_a.w(0xE3A00301)  # mov r0, #0x04000000
    asm_a.w(0xE5902000)  # ldr r2, [r0] (REG_DISPCNT_MAIN)
    asm_a.str_label(2, "saved_stage_dispcnt")
    asm_a.w(0xE3C22C1F)  # bic r2, r2, #0x1f00 (blank Engine A on BOTTOM)
    asm_a.w(0xE5802000)  # str r2, [r0]
    asm_a.w(0xE2801A01)  # add r1, r0, #0x1000
    asm_a.w(0xE5912000)  # ldr r2, [r1] (REG_DISPCNT_SUB)
    asm_a.w(0xE3C22C1F)  # bic r2, r2, #0x1f00 (ensure BG0 stays off — no green stripes!)
    asm_a.w(0xE3822C1E)  # orr r2, r2, #0x1e00 (enable BG1 progress bar + BG2 + BG3 + OBJ!)
    asm_a.w(0xE5812000)  # str r2, [r1]
    asm_a.w(0xE2801C03)  # add r1, r0, #0x300
    asm_a.w(0xE1D120B4)  # ldrh r2, [r1, #4] (REG_POWCNT1)
    asm_a.w(0xE3C22902)  # bic r2, r2, #0x8000 (Engine B on TOP)
    asm_a.w(0xE1C120B4)  # strh r2, [r1, #4]

    # While holding X (peeking), pressing R (`REG_KEYINPUT @ 0x04000130`, active-low bit 8)
    # immediately uses the reserve item:
    asm_a.label("check_peek_r")
    asm_a.w(0xE3A00301)  # mov r0, #0x04000000
    asm_a.w(0xE2800E13)  # add r0, r0, #0x130 (REG_KEYINPUT)
    asm_a.w(0xE1D010B0)  # ldrh r1, [r0]
    asm_a.w(0xE3110C01)  # tst r1, #0x100 (R button: Z=1 iff pressed)
    asm_a.w(0x03A00001)  # moveq r0, #1
    asm_a.str_label(0, "req_use_item", cond=0x0)  # streq r0, req_use_item
    asm_a.b("check_use_item_req")

    asm_a.label("peek_off_check")
    asm_a.ldr_label(0, "peek_active")
    asm_a.w(0xE3500000)  # cmp r0, #0
    asm_a.b("check_use_item_req", cond=0x0)
    asm_a.w(0xE3A00000)  # mov r0, #0
    asm_a.str_label(0, "peek_active")
    asm_a.w(0xE3A00301)  # mov r0, #0x04000000
    asm_a.w(0xE2801C03)  # add r1, r0, #0x300
    asm_a.w(0xE1D120B4)  # ldrh r2, [r1, #4] (REG_POWCNT1)
    asm_a.w(0xE3822902)  # orr r2, r2, #0x8000 (Engine A back on TOP)
    asm_a.w(0xE1C120B4)  # strh r2, [r1, #4]
    asm_a.w(0xE2801A01)  # add r1, r0, #0x1000
    asm_a.w(0xE5912000)  # ldr r2, [r1] (REG_DISPCNT_SUB)
    asm_a.w(0xE3C22C1F)  # bic r2, r2, #0x1f00 (blank Engine B on BOTTOM)
    asm_a.w(0xE5812000)  # str r2, [r1]
    asm_a.w(0xE5902000)  # ldr r2, [r0] (REG_DISPCNT_MAIN)
    asm_a.w(0xE3120C1F)  # tst r2, #0x1f00 (only restore if still blanked by us)
    asm_a.ldr_label(2, "saved_stage_dispcnt", cond=0x0)
    asm_a.w(0x05802000)  # streq r2, [r0]

    asm_a.label("check_use_item_req")
    asm_a.ldr_label(0, "req_use_item")
    asm_a.w(0xE3500000)  # cmp r0, #0
    asm_a.b("use_item_ret_early", cond=0x0)
    asm_a.ldr_label(1, "lit_pause_flag")
    asm_a.w(0xE5911000)  # ldr r1, [r1]
    asm_a.w(0xE3110001)  # tst r1, #1 (wait until game is unpaused)
    asm_a.b("use_item_ret_early", cond=0x1)
    asm_a.ldr_label(5, "lit_pause_open")
    asm_a.w(0xE5D51000)  # ldrb r1, [r5] (wait until pause menu finishes closing)
    asm_a.w(0xE3510000)  # cmp r1, #0
    asm_a.b("use_item_ret_early", cond=0x1)
    asm_a.w(0xE3A01000)  # mov r1, #0
    asm_a.str_label(1, "req_use_item")
    asm_a.b(ov0_ram_base + drop_entry_off)  # jump to native drop entry (r5 points to 0 byte)

    asm_a.label("use_item_ret_early")
    asm_a.w(0xE28DD014)  # add sp, sp, #0x14
    asm_a.w(0xE8BD80F0)  # pop {r4, r5, r6, r7, pc}

    asm_a.label("handle_use_item")
    asm_a.w(0xE3A00000)  # mov r0, #0
    asm_a.bl(ov0_ram_base + get_item_target)
    asm_a.w(0xE3500000)  # cmp r0, #0
    asm_a.b("no_item_buzz", cond=0x0)
    asm_a.w(0xE3A01001)  # mov r1, #1
    asm_a.str_label(1, "req_use_item")
    asm_a.w(close_add_al)   # add r0, r5, #<region_hi> (extracted from Continue)
    asm_a.w(close_strb_al)  # strb r1, [r0, #<region_lo>] (close Pause Menu!)
    asm_a.b(ov0_ram_base + pause_exit_off)

    asm_a.label("no_item_buzz")
    asm_a.w(0xE3A000EE)  # mov r0, #0xee (error buzz SFX)
    asm_a.w(0xE3A01000)  # mov r1, #0
    asm_a.bl(ov0_ram_base + play_sfx_target)
    asm_a.b(ov0_ram_base + pause_exit_off)

    asm_a.label("req_use_item")
    asm_a.w(0x00000000)
    asm_a.label("peek_active")
    asm_a.w(0x00000000)
    asm_a.label("saved_stage_dispcnt")
    asm_a.w(0x00000000)
    asm_a.label("lit_pause_flag")
    asm_a.w(pause_flag_addr)
    asm_a.label("lit_pause_open")
    asm_a.w(pause_menu_open_addr)
    asm_a.label("lit_xy_buf")
    asm_a.w(0x027FFFA8)
    asm_a.label("item_names")
    asm_a.raw_bytes(_ITEM_NAMES_12)

    blob_a = asm_a.finish(max_bytes=512)
    arm9_sec0[cave_a_off : cave_a_off + len(blob_a)] = blob_a
    item_names_ram_addr = asm_a._labels["item_names"]

    # 8b. Assemble Cave B: format_pause_menu_bmg (~400 bytes <= 512)
    asm_b = _ArmBuilder(cave_b_ram)

    asm_b.label("format_pause_menu_bmg")
    asm_b.w(0xE92D41F0)  # push {r4, r5, r6, r7, r8, lr}
    asm_b.ldr_label(0, "lit_bmg_ptr")
    asm_b.w(0xE5900000)  # ldr r0, [r0] (bmg_ptr)
    asm_b.w(0xE3500000)  # cmp r0, #0
    asm_b.b("fmt_done", cond=0x0)
    asm_b.ldr_label(1, "lit_cleared_flag")
    asm_b.w(0xE5D11000)  # ldrb r1, [r1]
    asm_b.w(0xE3510000)  # cmp r1, #0
    asm_b.w(0x03A0200A)  # moveq r2, #10
    asm_b.w(0x13A0200B)  # movne r2, #11
    asm_b.w(0xE5903024)  # ldr r3, [r0, #0x24] (inf1_size)
    asm_b.w(0xE0803003)  # add r3, r0, r3
    asm_b.w(0xE2833028)  # add r3, r3, #0x28 (dat1_data)
    asm_b.w(0xE2801030)  # add r1, r0, #0x30 (inf1_entries)
    asm_b.w(0xE7912102)  # ldr r2, [r1, r2, lsl #2] (msg_off)
    asm_b.w(0xE0834002)  # add r4, r3, r2 (r4 = utf16 msg ptr)

    # Scan for "Us" (0x0055, 0x0073) in UTF-16LE, skipping 0x001A BMG escapes:
    asm_b.label("scan_use")
    asm_b.w(0xE1D400B0)  # ldrh r0, [r4]
    asm_b.w(0xE3500000)  # cmp r0, #0
    asm_b.b("fmt_done", cond=0x0)
    asm_b.w(0xE350001A)  # cmp r0, #0x1a (BMG escape)
    asm_b.w(0x05D41002)  # ldrbeq r1, [r4, #2] (escape byte length)
    asm_b.w(0x00844001)  # addeq r4, r4, r1
    asm_b.b("scan_use", cond=0x0)
    asm_b.w(0xE3500055)  # cmp r0, #'U'
    asm_b.b("scan_use_next", cond=0x1)
    asm_b.w(0xE1D410B2)  # ldrh r1, [r4, #2]
    asm_b.w(0xE3510073)  # cmp r1, #'s'
    asm_b.b("found_use", cond=0x0)
    asm_b.label("scan_use_next")
    asm_b.w(0xE2844002)  # add r4, r4, #2
    asm_b.b("scan_use")

    # Write 12-char item name at r4 + 20 (past "Use Item: "):
    asm_b.label("found_use")
    asm_b.w(0xE2844014)  # add r4, r4, #20
    asm_b.w(0xE3A00000)  # mov r0, #0
    asm_b.bl(ov0_ram_base + get_item_target)
    asm_b.w(0xE3500006)  # cmp r0, #6 (valid range 0..5)
    asm_b.w(0x23A00000)  # movhs r0, #0
    asm_b.w(0xE3A0100C)  # mov r1, #12
    asm_b.w(0xE0020190)  # mul r2, r0, r1
    asm_b.ldr_label(3, "lit_item_names")
    asm_b.w(0xE0833002)  # add r3, r3, r2
    asm_b.w(0xE3A0200C)  # mov r2, #12
    asm_b.label("copy_item_loop")
    asm_b.w(0xE4D30001)  # ldrb r0, [r3], #1
    asm_b.w(0xE0C400B2)  # strh r0, [r4], #2
    asm_b.w(0xE2522001)  # subs r2, r2, #1
    asm_b.b("copy_item_loop", cond=0x1)

    # Scan forward for "Sc" (0x0053, 0x0063) -> "Score:", skipping 0x001A BMG escapes:
    asm_b.label("scan_score")
    asm_b.w(0xE1D400B0)  # ldrh r0, [r4]
    asm_b.w(0xE3500000)  # cmp r0, #0
    asm_b.b("fmt_done", cond=0x0)
    asm_b.w(0xE350001A)  # cmp r0, #0x1a (BMG escape)
    asm_b.w(0x05D41002)  # ldrbeq r1, [r4, #2]
    asm_b.w(0x00844001)  # addeq r4, r4, r1
    asm_b.b("scan_score", cond=0x0)
    asm_b.w(0xE3500053)  # cmp r0, #'S'
    asm_b.b("scan_score_next", cond=0x1)
    asm_b.w(0xE1D410B2)  # ldrh r1, [r4, #2]
    asm_b.w(0xE3510063)  # cmp r1, #'c'
    asm_b.b("found_score", cond=0x0)
    asm_b.label("scan_score_next")
    asm_b.w(0xE2844002)  # add r4, r4, #2
    asm_b.b("scan_score")

    # Write 8 Score digits at r4 + 14 (past "Score: "):
    asm_b.label("found_score")
    asm_b.w(0xE284400E)  # add r4, r4, #14
    asm_b.w(0xE3A00000)  # mov r0, #0
    asm_b.bl(ov0_ram_base + get_score_target)
    asm_b.w(0xE1A01000)  # mov r1, r0
    asm_b.bl(ov0_ram_base + to_bcd_target)
    asm_b.w(0xE1A05000)  # mov r5, r0
    asm_b.w(0xE3A0601C)  # mov r6, #28
    asm_b.label("score_digit_loop")
    asm_b.w(0xE1A00635)  # lsr r0, r5, r6
    asm_b.w(0xE200000F)  # and r0, r0, #0xf
    asm_b.w(0xE2800030)  # add r0, r0, #'0'
    asm_b.w(0xE0C400B2)  # strh r0, [r4], #2
    asm_b.w(0xE2566004)  # subs r6, r6, #4
    asm_b.b("score_digit_loop", cond=0x5)  # bpl

    # Advance past "\nMario x " (+18 bytes) and write 2 Lives digits (space instead of leading 0):
    asm_b.w(0xE2844012)  # add r4, r4, #18
    asm_b.w(0xE3A00000)  # mov r0, #0
    asm_b.bl(ov0_ram_base + get_lives_target)
    asm_b.w(0xE1A01000)  # mov r1, r0
    asm_b.bl(ov0_ram_base + to_bcd_target)
    asm_b.w(0xE1A01220)  # lsr r1, r0, #4
    asm_b.w(0xE211100F)  # ands r1, r1, #0xf
    asm_b.w(0x03A01020)  # moveq r1, #' ' (space instead of leading zero)
    asm_b.w(0x12811030)  # addne r1, r1, #'0'
    asm_b.w(0xE0C410B2)  # strh r1, [r4], #2
    asm_b.w(0xE200000F)  # and r0, r0, #0xf
    asm_b.w(0xE2800030)  # add r0, r0, #'0'
    asm_b.w(0xE0C400B2)  # strh r0, [r4], #2

    # Advance past "\nStar Coin: " (+24 bytes) and write 1st/2nd/3rd Star Coins as ★ (0x2605) / ☆ (0x2606):
    asm_b.w(0xE2844018)  # add r4, r4, #24
    asm_b.w(0xE3A05C26)  # mov r5, #0x2600
    asm_b.w(0xE3855006)  # orr r5, r5, #6 (r5 = 0x2606 '☆')
    asm_b.w(0xE3A06000)  # mov r6, #0
    asm_b.ldr_label(7, "lit_star_coin_mask")
    asm_b.w(0xE5D77000)  # ldrb r7, [r7]
    asm_b.label("sc_loop")
    asm_b.w(0xE3A00001)  # mov r0, #1
    asm_b.w(0xE1170610)  # tst r7, r0, lsl r6
    asm_b.b("sc_got", cond=0x1)
    asm_b.w(0xE1A00006)  # mov r0, r6
    asm_b.bl(ov0_ram_base + get_star_coin_target)
    asm_b.w(0xE3500000)  # cmp r0, #0
    asm_b.w(0x01A00005)  # moveq r0, r5 ('☆' uncollected)
    asm_b.b("sc_store", cond=0x0)
    asm_b.label("sc_got")
    asm_b.w(0xE2450001)  # sub r0, r5, #1 (0x2605 '★' collected)
    asm_b.label("sc_store")
    asm_b.w(0xE0C400B4)  # strh r0, [r4], #4 (write star and skip separating space)
    asm_b.w(0xE2866001)  # add r6, r6, #1
    asm_b.w(0xE3560003)  # cmp r6, #3
    asm_b.b("sc_loop", cond=0xB)

    asm_b.label("fmt_done")
    asm_b.w(0xE8BD41F0)  # pop {r4, r5, r6, r7, r8, lr}
    asm_b.b(ov0_ram_base + pause_open_target)

    asm_b.label("lit_bmg_ptr")
    asm_b.w(bmg_ptr_addr)
    asm_b.label("lit_cleared_flag")
    asm_b.w(cleared_flag_addr)
    asm_b.label("lit_star_coin_mask")
    asm_b.w(star_coin_mask_addr)
    asm_b.label("lit_item_names")
    asm_b.w(item_names_ram_addr)

    blob_b = asm_b.finish(max_bytes=512)
    arm9_sec0[cave_b_off : cave_b_off + len(blob_b)] = blob_b

    # Install the 3 hook branches in ov0:
    struct.pack_into(
        "<I",
        ov0_data,
        touch_gate_off,
        _encode_arm_b(ov0_ram_base + touch_gate_off, asm_a._labels["check_request_use_item"]),
    )
    struct.pack_into(
        "<I",
        ov0_data,
        use_item_branch_off,
        _encode_arm_b(ov0_ram_base + use_item_branch_off, asm_a._labels["handle_use_item"]),
    )
    struct.pack_into(
        "<I",
        ov0_data,
        pause_open_bl_off,
        _encode_arm_bl(ov0_ram_base + pause_open_bl_off, asm_b._labels["format_pause_menu_bmg"]),
    )

    offsets["stage_pause_cave_a"] = cave_a_off
    offsets["stage_pause_cave_b"] = cave_b_off
    return offsets


def patch_stage_keep_main_on_top(ov10_data: bytearray) -> dict[str, int]:
    """Prevent in-stage view/sub-area transitions (pipes, bonus rooms, towers, Toad Houses)
    from swapping Engine A (Main gameplay) to the bottom screen via REG_POWCNT1 bit 15.

    In ov9_010 (0x02127d3c), when a view's swap-screen flag (bit 0 of view+0xf) is set,
    NSMB executes `bicne r0, r0, #0x8000 ; strhne r0, [r1]` on REG_POWCNT1 (0x04000304).
    Changing `bicne` -> `orrne` keeps Engine A on the top screen in every stage view.
    """
    off = _replace_unique(
        ov10_data,
        _pack_arm(0x11D100B0, 0x13C00902, 0x11C100B0),
        _pack_arm(0x11D100B0, 0x13800902, 0x11C100B0),
        "stage view REG_POWCNT1 bottom-screen swap",
    )
    return {"stage_keep_main_on_top": off}


def patch_stage_swap_ov52(ov52_data: bytearray) -> dict[str, int]:
    """Prevent ov9_052 (stage pipe/sub-area camera) from swapping Engine A to the bottom screen."""
    off = _replace_unique(
        ov52_data,
        _pack_arm(0xE1D200B0, 0xE3C00902, 0xE1C200B0),
        _pack_arm(0xE1D200B0, 0xE3800902, 0xE1C200B0),
        "ov9_052 REG_POWCNT1 bottom-screen swap",
    )
    return {"stage_swap_ov52": off}


def patch_stage_swap_ov54(ov54_data: bytearray) -> dict[str, int]:
    """Prevent ov9_054 (stage pipe/sub-area camera) from swapping Engine A to the bottom screen."""
    off = _replace_unique(
        ov54_data,
        _pack_arm(0xE1D310B0, 0xE3C11902, 0xE1C310B0),
        _pack_arm(0xE1D310B0, 0xE3811902, 0xE1C310B0),
        "ov9_054 REG_POWCNT1 bottom-screen swap",
    )
    return {"stage_swap_ov54": off}


def patch_menu_window_frame_ov11(ov11_data: bytearray) -> dict[str, int]:
    """Expand the 28-sprite MenuWindow white-framed black box in Overlay 11 from 112px to 128px.

    Originally the 4 rows of 32x32 sprites are at y = -56, -32, 0, +24 (112px tall,
    with 8px overlap on top and bottom rows). Moving the top row to y = -64 (0x00c0)
    and bottom row to y = +32 (0x0020) gives a seamless 128px (4 x 32px) frame at
    native 1:1 scale with zero gaps or scaling artifacts.
    """
    # Anchor on the first 3 sprites of the MenuWindow OAM list (0x0213e1ec):
    #   [0] a0=0x0000 a1=0x9050 a2=0x0001
    #   [1] a0=0x00e0 a1=0x9050 a2=0x0001
    #   [2] a0=0x0018 a1=0xb050 a2=0x0005
    anchor = struct.pack(
        "<" + "HHHH" * 3,
        0x0000, 0x9050, 0x0001, 0x0000,
        0x00E0, 0x9050, 0x0001, 0x0000,
        0x0018, 0xB050, 0x0005, 0x0000,
    )
    start = _find_unique(ov11_data, anchor, "MenuWindow frame OAM list in ov9_011")

    top_updated = 0
    bot_updated = 0
    for i in range(28):
        off = start + i * 8
        (a0,) = struct.unpack_from("<H", ov11_data, off)
        if a0 == 0x00C8:  # y = -56 -> y = -64
            struct.pack_into("<H", ov11_data, off, 0x00C0)
            top_updated += 1
        elif a0 == 0x0018:  # y = +24 -> y = +32
            struct.pack_into("<H", ov11_data, off, 0x0020)
            bot_updated += 1

    if top_updated != 7 or bot_updated != 7:
        raise ValueError(
            f"Unexpected MenuWindow frame sprite counts: top={top_updated}, bottom={bot_updated}"
        )
    return {"menu_frame_oam_list": start}


def _apply_overlay_patch(
    rom: ndspy.rom.NintendoDSRom,
    overlays: dict[int, ndspy.code.Overlay],
    overlay_id: int,
    patch_fn,
) -> dict[str, int]:
    if overlay_id not in overlays:
        raise ValueError(f"Expected ARM9 overlay {overlay_id} in ROM.")
    ov = overlays[overlay_id]
    was_compressed = ov.compressed
    patched_data = bytearray(ov.data)
    offsets = patch_fn(patched_data)
    ov.data = patched_data
    rom.files[ov.fileID] = ov.save(compress=was_compressed)
    return offsets


def _patch_all_game_bmgs(rom: ndspy.rom.NintendoDSRom) -> list[str]:
    """Patch all script/game.bmg* files present in the ROM."""
    patched_files: list[str] = []
    script_folder = rom.filenames.subfolder("script")
    if script_folder is None:
        raise ValueError("Expected 'script/' folder in ROM.")
    for fname in script_folder.files:
        if fname.startswith("game.bmg"):
            full_path = f"script/{fname}"
            fid = rom.filenames.idOf(full_path)
            rom.files[fid] = patch_pause_menu_bmg(rom.files[fid])
            patched_files.append(full_path)
    if not patched_files:
        raise ValueError("No script/game.bmg* files found in ROM.")
    return patched_files


class NewSuperMarioBrosPatch(GamePatch):
    """Single-screen conversion patch for New Super Mario Bros."""

    name = "New Super Mario Bros."
    supported_game_codes = ("A2DE", "A2DP")
    status = "playable (single-player Mario Game)"

    def apply(self, input_rom: Path, output_rom: Path) -> None:
        rom = ndspy.rom.NintendoDSRom.fromFile(str(input_rom))
        overlays = rom.loadArm9Overlays()

        arm9 = rom.loadArm9()
        arm9_sec0 = bytearray(arm9.sections[0].data)
        arm9_sec3 = bytearray(arm9.sections[3].data)
        arm9_ram_base = arm9.sections[0].ramAddress

        ov0 = overlays[STAGE_HUD_OVERLAY_ID]
        ov8 = overlays[WORLD_MAP_OVERLAY_ID]
        ov0_buf = bytearray(ov0.data)
        ov8_buf = bytearray(ov8.data)

        patch_stage_pause_menu(ov0_buf, arm9_sec0, ov0.ramAddress, arm9_ram_base)
        patch_world_map_select_screen(ov8_buf, arm9_sec0, ov8.ramAddress, arm9_ram_base)
        patch_menu_window_8_lines(arm9_sec0)
        patch_mask_x_button(arm9_sec0, arm9_sec3)

        arm9.sections[0].data = arm9_sec0
        arm9.sections[3].data = arm9_sec3
        rom.arm9 = arm9.save(compress=True)

        ov0.data = ov0_buf
        rom.files[ov0.fileID] = ov0.save(compress=ov0.compressed)
        ov8.data = ov8_buf
        rom.files[ov8.fileID] = ov8.save(compress=ov8.compressed)

        _apply_overlay_patch(rom, overlays, BOOT_OVERLAY_ID, patch_omit_boot_copyright)
        _apply_overlay_patch(rom, overlays, TITLE_OVERLAY_ID, patch_omit_title_menu)
        _apply_overlay_patch(rom, overlays, STAGE_ENGINE_OVERLAY_ID, patch_stage_keep_main_on_top)
        _apply_overlay_patch(rom, overlays, STAGE_SWAP_OVERLAY_52_ID, patch_stage_swap_ov52)
        _apply_overlay_patch(rom, overlays, STAGE_SWAP_OVERLAY_54_ID, patch_stage_swap_ov54)
        _apply_overlay_patch(rom, overlays, MENU_WINDOW_OVERLAY_ID, patch_menu_window_frame_ov11)
        _patch_all_game_bmgs(rom)

        # Patch English World Select banner ("Tap a world..." -> "Select a world...") if present:
        for bncd_path, bncl_path in [
            ("uiStudio/UI_O_1P_course_select_d.nce.bncd.EEN", "uiStudio/UI_O_1P_course_select_d.bncl.EEN"),
            ("uiStudio/UI_O_1P_course_select_d.nce.bncd", "uiStudio/UI_O_1P_course_select_d.bncl"),
        ]:
            bncd_id = rom.filenames.idOf(bncd_path)
            bncl_id = rom.filenames.idOf(bncl_path)
            if bncd_id is not None and bncl_id is not None:
                rom.files[bncd_id], rom.files[bncl_id] = patch_world_select_banner(
                    rom.files[bncd_id], rom.files[bncl_id]
                )

        # Patch "Touch!" -> "Press R!" speech bubble above the in-stage reserve item icon:
        for ncg_path in (
            "uiStudio/UI_O_1P_game_in_d_ncg.bin.EEN",
            "uiStudio/UI_O_1P_game_in_d_ncg.bin",
        ):
            ncg_id = rom.filenames.idOf(ncg_path)
            if ncg_id is not None:
                rom.files[ncg_id] = patch_press_r_bubble(rom.files[ncg_id])

        rom.arm9OverlayTable = ndspy.code.saveOverlayTable(overlays)

        output_rom.parent.mkdir(parents=True, exist_ok=True)
        rom.saveToFile(str(output_rom))
