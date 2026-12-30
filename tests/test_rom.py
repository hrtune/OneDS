"""Unit tests for ROM header parsing and patch lookup."""

from __future__ import annotations

from pathlib import Path
import struct

import pytest

from oneds.patches import get_patch_for_game
from oneds.rom import NDS_HEADER_SIZE, read_header


def _make_fake_nds(tmp_path: Path, title: str, game_code: str, maker_code: str = "01") -> Path:
    header = bytearray(NDS_HEADER_SIZE)
    header[0x00 : len(title)] = title.encode("ascii")
    header[0x0C:0x10] = game_code.encode("ascii")
    header[0x10:0x12] = maker_code.encode("ascii")
    header[0x1E] = 1
    struct.pack_into(
        "<8I",
        header,
        0x20,
        0x4000,
        0x02000800,
        0x02000000,
        0x80000,
        0x90000,
        0x02380000,
        0x02380000,
        0x24000,
    )
    rom_path = tmp_path / "test.nds"
    rom_path.write_bytes(header)
    return rom_path


def test_read_header_parses_nsmb_metadata(tmp_path: Path) -> None:
    rom_path = _make_fake_nds(tmp_path, "NEW MARIO", "A2DE")
    header = read_header(rom_path)

    assert header.title == "NEW MARIO"
    assert header.game_code == "A2DE"
    assert header.region_code == "E"
    assert header.maker_code == "01"
    assert header.rom_version == 1
    assert header.arm9_ram_address == 0x02000000
    assert header.arm9_size == 0x80000


def test_read_header_rejects_truncated_file(tmp_path: Path) -> None:
    bad_file = tmp_path / "tiny.nds"
    bad_file.write_bytes(b"short")
    with pytest.raises(ValueError, match="too small"):
        read_header(bad_file)


@pytest.mark.parametrize("code", ["A2DE", "A2DP", "A2DJ", "A2DK"])
def test_nsmb_patch_registered(code: str) -> None:
    patch = get_patch_for_game(code)
    assert patch is not None
    assert patch.name == "New Super Mario Bros."


def test_unknown_game_returns_none() -> None:
    assert get_patch_for_game("XXXX") is None


def test_default_output_path_format() -> None:
    from oneds.cli import default_output_path

    assert default_output_path(Path("New Super Mario Bros.nds")) == Path(
        "New Super Mario Bros (OneDS).nds"
    )
