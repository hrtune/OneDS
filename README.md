# OneDS

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/hrtune)

OneDS is a Python modding tool that modifies Nintendo DS (`.nds`) games into single-screen versions that only use the top screen.

## Scope

OneDS specifically targets Nintendo DS games that **do not rely on the touch screen as a primary control method**—games where core gameplay already works with D-pad/buttons, and the bottom screen is mainly used for HUD elements, secondary menus, or occasional prompts.

## Supported Games

| Game | Game Codes | Status | Guide |
| :--- | :--- | :--- | :--- |
| **New Super Mario Bros.** | `A2DE` (USA), `A2DP` (EUR) | Playable (single-player Mario Game) | [Guide](docs/games/new-super-mario-bros.md) |
| **Tomb Raider: Underworld** | `YX8E` (USA) | Playable | [Guide](docs/games/tomb-raider-underworld.md) |
| **Mario Kart DS** | `AMCE` (USA) | Playable | [Guide](docs/games/mario-kart-ds.md) |

![New Super Mario Bros. OneDS Pause Menu](ScreenShots/new-super-mario-bros-menu.png)

## Tech Stack

- **Python 3.10+** (cross-platform: macOS, Windows, Linux)
- **`ndspy`** for `.nds` ROM, ARM9/ARM7 binary, overlay, and NitroFS manipulation
- **`uv`** (or standard `venv` + `pip`) for reproducible environment management

## Project Structure

```text
OneDS/
├── oneds.py                # Root CLI entry point
├── pyproject.toml
├── docs/
│   └── games/
│       ├── mario-kart-ds.md            # Per-game player guide & controls
│       ├── new-super-mario-bros.md     # Per-game player guide & controls
│       └── tomb-raider-underworld.md   # Per-game player guide & controls
├── src/
│   └── oneds/
│       ├── cli.py          # CLI implementation (inspect, list-games, patch)
│       ├── rom.py          # .nds header parsing & ROM helpers
│       └── patches/
│           ├── base.py     # GamePatch interface
│           ├── mario_kart_ds.py             # Mario Kart DS patch module
│           ├── nsmb.py     # New Super Mario Bros. patch module
│           └── tomb_raider_underworld.py  # Tomb Raider: Underworld patch module
└── tests/
    ├── test_mario_kart_patch.py
    ├── test_nsmb_patch.py
    ├── test_rom.py
    └── test_tomb_raider_patch.py
```

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/hrtune/OneDS.git
cd OneDS
```

### 2. Install dependencies with `uv` (recommended)

If you don't have [`uv`](https://docs.astral.sh/uv/) installed yet:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then install OneDS and its dependencies into `.venv`:

```bash
uv sync
```

*(For development / running tests, use `uv sync --extra dev`.)*

### Alternative: Using `venv` + `pip`

```bash
python3 -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Usage

Run directly from the repository root with `oneds.py` (or `uv run python oneds.py ...`):

```bash
# List supported games
python oneds.py list-games

# Inspect an .nds ROM header and check support
python oneds.py inspect "path/to/New Super Mario Bros.nds"

# Patch an .nds ROM (outputs "<Title> (OneDS).nds" by default)
python oneds.py patch "path/to/New Super Mario Bros.nds"

# Or specify a custom output path
python oneds.py patch "path/to/New Super Mario Bros.nds" -o "path/to/New Super Mario Bros (OneDS).nds"
```

> If your virtual environment is activated (or you use `uv run oneds ...`), you can also run `oneds` directly instead of `python oneds.py`.

## Running Tests

```bash
pytest
```

## Notes

- `.nds` files are excluded from version control via [`.gitignore`](.gitignore).
- This project does not include or distribute any copyrighted game ROMs. You must provide your own legally dumped `.nds` files.

## Support

OneDS is completely free and open-source. If you enjoy using it and want to support ongoing development and support for more games, you can leave a voluntary tip on Ko-fi:

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/hrtune)

## License

TBD
