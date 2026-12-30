# OneDS

OneDS is a Python modding tool that modifies Nintendo DS (`.nds`) games into single-screen versions that only use the top screen.

## Scope

OneDS specifically targets Nintendo DS games that **do not rely on the touch screen as a primary control method**—games where core gameplay already works with D-pad/buttons, and the bottom screen is mainly used for HUD elements, secondary menus, or occasional prompts.

### Supported Games

| Game | Game Codes | Status | Guide |
| :--- | :--- | :--- | :--- |
| **New Super Mario Bros.** | `A2DE` (USA), `A2DP` (EUR), `A2DJ` (JPN), `A2DK` (KOR) | Playable (single-player Mario Game) | [Guide](docs/games/new-super-mario-bros.md) |

## Tech Stack

- **Python 3.10+** (cross-platform: macOS, Windows, Linux)
- **`ndspy`** for `.nds` ROM, ARM9/ARM7 binary, overlay, and NitroFS manipulation
- **`uv`** (or standard `venv` + `pip`) for reproducible environment management

## Project Structure

```text
OneDS/
├── pyproject.toml
├── docs/
│   └── games/
│       └── new-super-mario-bros.md   # Per-game player guide & controls
├── src/
│   └── oneds/
│       ├── cli.py          # CLI entry point (inspect, list-games, patch)
│       ├── rom.py          # .nds header parsing & ROM helpers
│       └── patches/
│           ├── base.py     # GamePatch interface
│           └── nsmb.py     # New Super Mario Bros. patch module
└── tests/
    ├── test_nsmb_patch.py
    └── test_rom.py
```

## Setup

### Using `uv` (recommended)

```bash
uv sync --extra dev
```

### Using `venv` + `pip`

```bash
python3 -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Usage

```bash
# List targeted games
oneds list-games

# Inspect an .nds ROM header and check support
oneds inspect path/to/game.nds

# Patch an .nds ROM (outputs "<Title> (OneDS).nds" by default)
oneds patch "path/to/New Super Mario Bros.nds"

# Or specify a custom output path
oneds patch "path/to/New Super Mario Bros.nds" -o "path/to/New Super Mario Bros (OneDS).nds"
```

## Running Tests

```bash
pytest
```

## Notes

- `.nds` files are excluded from version control via [`.gitignore`](.gitignore).
- This project does not include or distribute any copyrighted game ROMs. You must provide your own legally dumped `.nds` files.

## License

TBD
