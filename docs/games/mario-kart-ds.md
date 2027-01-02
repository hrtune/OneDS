# Mario Kart DS — OneDS Guide

Single-screen (top-screen-only, touchless) conversion guide for **Mario Kart DS** (`AMCE` USA, Rev 0 only).

## Changed Controls Summary

| Screen | Action | OneDS |
| :--- | :--- | :--- |
| **In-Race** | Peek at Course Map & Racer Positions | Hold **X** (swaps map onto top screen; release to return to 3D race) |
| **In-Race** | Use / Hold Item | **L** only (**X** is unmapped from items so peeking never fires or drops held items) |
| **In-Race** | Toggle Map Zoom (Full Course ↔ Zoomed) | Press **Y** (works while holding **X** or during a race) |

> All other controls (**A** accelerate, **B** brake/reverse, **R** hop/drift, **D-Pad** steering & menu navigation, **Start** pause) are unchanged from the original game.

## Changes from the Original

### Top-Screen-Only Menus & Display
- **All selection menus moved to the top screen**: Every interactive bottom-screen menu scene (`Menu`, `Emblem`, `WLMenu`, `Option`, `Record`, `Result`, `Nickname`, `WiFiMenu`, `Ghost`, `Keyboard`) is automatically routed to the **top screen** (`REG_POWCNT1` bit 15 = `0`) via `SetupDisplay` and `GXi_SetMasterBrightness` hooks.
- **3D & presentation screens preserved**: `Title`, `Race`, `Logo`, `Ending`, and Dual-3D sequences (**Award Ceremony** and **pre-race course intro flyovers**) stay on the top screen cleanly without flashing or phase inversion.
- **Bottom screen disabled**: During normal single-screen gameplay and menus, whichever engine is assigned to the bottom screen is forced to pure black (`0x8010`).

### Hold-X Course Map Peeking
- **Instant 60 Hz map peek**: Holding **X** during a race (after the pre-race course intro movie finishes) immediately brings the course map, racer standings, and held-item icons onto the **top screen** and blanks the bottom screen. Releasing **X** snaps right back to the 3D race view.
- **Safe item handling**: `X` (`0x0400`) is masked out of all 4 ARM9 `PAD_Read` key-mask pools (`0x00002FFF` → `0x00002BFF`), so holding **X** to check the map never accidentally fires or drops an item. Use **L** to use or trail items.
- **Dual-3D intro safety**: Detects MKDS's Dual-3D display-capture mode (`*(*0x0217a9e4) == 1`) during pre-race course intro movies and leaves `REG_POWCNT1` and master brightness untouched until the race starts.

## Scope & Limitations

- **USA ROM only**: Supports `AMCE` (USA, Rev 0) only. European (`AMCP`), Japanese (`AMCJ`), and Korean (`AMCK`) builds are not currently supported.
- **Emblem Editor**: Routed to the top screen; drawing pixels still uses the game's built-in D-pad / button controls (or touch if available).
