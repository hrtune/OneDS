# Tomb Raider: Underworld — OneDS Guide

Single-screen (top-screen-only, touchless) conversion guide for **Tomb Raider: Underworld** (`YX8E` USA, Rev 0 only).

## Changed Controls Summary

| Screen | Action | Original DS | OneDS |
| :--- | :--- | :--- | :--- |
| **Title Screen** | Advance to Profiles / Main Menu | *(Profiles shown on bottom screen simultaneously)* | Press **A** or **Start** |
| **Chapter Transition** | Advance from Splash Artwork to Chapter Intro | *(Artwork on top, intro text on bottom)* | Press **A** or **Start** |
| **In-Game** | Open / Close Weapon & Item Screen | Always visible on bottom screen (tap icons) | Press **Select** (pauses gameplay and shows on top screen; **B** or **Select** closes) |
| **Item Screen** | Select & Equip Weapon / Use Health Bag | Tap icon on bottom screen | **D-Pad** (3×2 grid: Shotgun, Rifle, Hammer, Uzi, Pistols, Health Bag) + **A** |
| **In-Game** | Help On Demand (Hint) | Press **Select** | Press **Select + A** |
| **Touch Puzzles** | Move virtual stylus cursor | Touch / drag with stylus on bottom screen | **D-Pad** (`2 px/frame`; `6 px/frame` in Bat Shooting) |
| **Touch Puzzles** | Fast cursor movement | *(n/a)* | Hold **L** (`4 px/frame`; `12 px/frame` in Bat Shooting) |
| **Touch Puzzles** | Tap / Drag | Touch & drag stylus | Hold **A** (cursor turns red while active) |
| **Touch Puzzles** | Blow dust off Plinths (Moon / Sun / Eye) | Blow into DS microphone | Hold **A** (or **R**) — real microphone also still works |
| **Touch Puzzles** | Peek at the other screen (e.g., Shiva dial / Lara) | *(both screens visible simultaneously)* | Hold **X** |
| **Touch Puzzles** | Skip / Auto-complete puzzle | *(n/a)* | Press **Select** |

> All other core gameplay controls (movement, jumping, grappling, combat, grenades on **L**, **Start** for Pause Menu) are unchanged from the original game.

## Changes from the Original

### Top-Screen-Only Display & Visual Polish
- **Bottom screen disabled**: A VBlank hardware brightness filter forces whichever engine is on the bottom screen to pure black (`0x8010`) at all times, eliminating bottom-screen bleed-through and 60 Hz menu flashing.
- **No menu or tutorial dimming**: Removed screen-dimming effects on the Start Menu, tutorial popups, and Weapon/Item Screen so everything displays at full brightness on the top screen.
- **Sequential Title & Chapter Transitions**:
  - **Title Screen → Profiles**: Shows Lara Croft's title screen on top first, then transitions to the Profiles / Main Menu on top when **A** or **Start** is pressed.
  - **Chapter Artwork → Chapter Intro**: Shows the full-screen chapter artwork on top first, then switches to the chapter introduction text on top when **A** or **Start** is pressed (skipping unnecessary blank black transition screens).
- **Relocated UI**: Loading spinner (`BabyLoadingScreen`), all tutorial/dialog/hint popups (`PopupMenu`), and the in-game Start Menu (`ScopedPause` + submenus) are all routed to the top screen.

### Weapon & Item Screen
- Press **Select** during gameplay to freeze the game and bring up the Weapon/Item Screen on the top screen.
- Navigate with a fixed **3×2 D-pad grid cursor** across **Shotgun**, **Rifle**, **Hammer**, **Uzi**, **Pistols**, and **Health Bag** (Grenade is skipped since it already has a dedicated **L** button), and press **A** to equip or heal.
- Press **B** or **Select** to return to gameplay, or **Start** to go straight into the Start Menu.
- **Help On Demand (Hint)** is reassigned to **Select + A**.

### Touch Puzzles & Minigames
- **Virtual Stylus + OAM Arrow Cursor**: Works across all touch puzzles (Tangram, Sun/Moon/Eye Plinths, Shiva, Xibalba Mayan Calendar, Bat House, Helheim, Serpent, Rescue). The arrow cursor renders on top of puzzle graphics without corrupting sprite Z-order or affine transforms.
- **Dual-3D & Engine-A Puzzles**:
  - **Xibalba Mayan Calendar (`XibalbaPuzzle`)**: The game's only Dual-3D puzzle is patched at the VBlank `GX_SetDispSelect` level so the interactive 3D calendar dial stays on the top screen across both alternating frames (with **Hold X** to peek at Lara).
  - **Bat Shooting (`BatPuzzle`)**: Routed to the top screen with **3× faster cursor speed** (`6 px/frame`, `12 px/frame` with **L**) to compensate for its 30 fps update rate.
- **Helheim Serpent (`SerpentPuzzle`)**: Reduced the total orb count from **100** to **15 orbs** for comfortable D-pad play.
- **Victory Animations**: Solving a puzzle automatically switches back to the 3D scene on the top screen so the completion animation is visible.
- **Updated In-Game Tutorials**: English tutorial text (`loc/en.lang`) is updated for dust-blowing (mentioning **Hold A**) and the Shiva puzzle (introducing **Hold X** to peek and **Select** to skip).

## Patching

```bash
python oneds.py patch "Tomb Raider - Underworld (USA) (En,Fr,Es).nds"
```

Outputs `Tomb Raider - Underworld (USA) (En,Fr,Es) (OneDS).nds` by default (use `-o <path>` to override).

## Scope & Limitations

- **USA ROM only**: Supports `YX8E` (USA, Rev 0) only. European (`YX8P`) and other regional builds are not currently supported.
- **Tutorial text updates**: Updated control hints in `loc/en.lang` apply to English; French and Spanish still have full functionality with original prompt text.
