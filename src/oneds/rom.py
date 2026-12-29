"""Nintendo DS ROM header inspection and loading utilities."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

NDS_HEADER_SIZE = 0x200


@dataclass(frozen=True)
class RomHeader:
    """Subset of the standard 512-byte Nintendo DS ROM header."""

    title: str
    game_code: str
    maker_code: str
    unit_code: int
    rom_version: int
    arm9_rom_offset: int
    arm9_entry_address: int
    arm9_ram_address: int
    arm9_size: int
    arm7_rom_offset: int
    arm7_entry_address: int
    arm7_ram_address: int
    arm7_size: int

    @property
    def region_code(self) -> str:
        """Fourth character of the 4-byte game code (e.g. E=USA, P=EUR, J=JPN, K=KOR)."""
        return self.game_code[3] if len(self.game_code) == 4 else "?"


def read_header(rom_path: str | Path) -> RomHeader:
    """Parse the 512-byte header from an .nds ROM file without loading the full ROM."""
    path = Path(rom_path)
    with path.open("rb") as f:
        data = f.read(NDS_HEADER_SIZE)

    if len(data) < NDS_HEADER_SIZE:
        raise ValueError(
            f"File is too small to be a valid .nds ROM ({len(data)} bytes < {NDS_HEADER_SIZE} bytes)."
        )

    title = data[0x00:0x0C].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    game_code = data[0x0C:0x10].decode("ascii", errors="replace")
    maker_code = data[0x10:0x12].decode("ascii", errors="replace")
    unit_code = data[0x12]
    rom_version = data[0x1E]

    (
        arm9_rom_offset,
        arm9_entry_address,
        arm9_ram_address,
        arm9_size,
        arm7_rom_offset,
        arm7_entry_address,
        arm7_ram_address,
        arm7_size,
    ) = struct.unpack_from("<8I", data, 0x20)

    return RomHeader(
        title=title,
        game_code=game_code,
        maker_code=maker_code,
        unit_code=unit_code,
        rom_version=rom_version,
        arm9_rom_offset=arm9_rom_offset,
        arm9_entry_address=arm9_entry_address,
        arm9_ram_address=arm9_ram_address,
        arm9_size=arm9_size,
        arm7_rom_offset=arm7_rom_offset,
        arm7_entry_address=arm7_entry_address,
        arm7_ram_address=arm7_ram_address,
        arm7_size=arm7_size,
    )
