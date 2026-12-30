"""Command-line interface for OneDS."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from oneds import __version__
from oneds.patches import ALL_PATCHES, get_patch_for_game
from oneds.rom import read_header


def cmd_inspect(args: argparse.Namespace) -> int:
    header = read_header(args.rom)
    patch = get_patch_for_game(header.game_code)

    print(f"Title:      {header.title}")
    print(f"Game Code:  {header.game_code} (Region: {header.region_code})")
    print(f"Maker Code: {header.maker_code}")
    print(f"Version:    {header.rom_version}")
    print(f"ARM9:       offset=0x{header.arm9_rom_offset:X} size=0x{header.arm9_size:X} ram=0x{header.arm9_ram_address:X}")
    print(f"ARM7:       offset=0x{header.arm7_rom_offset:X} size=0x{header.arm7_size:X} ram=0x{header.arm7_ram_address:X}")
    if patch:
        print(f"Support:    {patch.name} [{patch.status}]")
    else:
        print("Support:    Unsupported game code")
    return 0


def cmd_list_games(_args: argparse.Namespace) -> int:
    for patch in ALL_PATCHES:
        codes = ", ".join(patch.supported_game_codes)
        print(f"- {patch.name} ({codes}) — {patch.status}")
    return 0


def default_output_path(input_path: Path) -> Path:
    """Return the default output path: '<input_stem> (OneDS).nds'."""
    return input_path.with_stem(f"{input_path.stem} (OneDS)")


def cmd_patch(args: argparse.Namespace) -> int:
    input_path = Path(args.input_rom)
    output_path = Path(args.output) if args.output else default_output_path(input_path)

    header = read_header(input_path)
    patch = get_patch_for_game(header.game_code)
    if patch is None:
        print(
            f"Error: Unsupported game '{header.title}' (game code: {header.game_code}).",
            file=sys.stderr,
        )
        return 1

    try:
        patch.apply(input_path, output_path)
    except NotImplementedError as exc:
        print(f"Not yet implemented: {exc}", file=sys.stderr)
        return 2

    print(f"Patched ROM written to {output_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oneds",
        description="Convert Nintendo DS (.nds) games into top-screen-only versions.",
    )
    parser.add_argument("--version", action="version", version=f"oneds {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_p = subparsers.add_parser("inspect", help="Inspect an .nds ROM header and check support.")
    inspect_p.add_argument("rom", type=Path, help="Path to the .nds ROM file.")
    inspect_p.set_defaults(func=cmd_inspect)

    list_p = subparsers.add_parser("list-games", help="List targeted/supported games.")
    list_p.set_defaults(func=cmd_list_games)

    patch_p = subparsers.add_parser("patch", help="Patch an .nds ROM for top-screen-only play.")
    patch_p.add_argument("input_rom", type=Path, help="Path to the input .nds ROM file.")
    patch_p.add_argument("-o", "--output", type=Path, help="Path to the output .nds ROM file.")
    patch_p.set_defaults(func=cmd_patch)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
