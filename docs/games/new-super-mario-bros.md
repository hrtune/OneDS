# New Super Mario Bros. — OneDS Guide

Single-screen (top-screen-only, touchless) conversion guide for **New Super Mario Bros.** (`A2DE` USA, `A2DP` EUR).

## Changed Controls Summary

| Screen | Action | OneDS |
| :--- | :--- | :--- |
| **Title Screen** | Start *Mario Game* | Press **Start** or **A** |
| **File Select** | Return to Title Screen | Press **B** (now on top screen) |
| **Stage Select** | Open World Select | Press **Select** |
| **World Select** | Move world cursor (`▼`) | **D-Pad** (**Left/Right**, plus **Up/Down** for W3/W4 and W6/W7) |
| **World Select** | Travel to selected world | Press **A** |
| **World Select** | Close World Select | Press **B** or **Select** |
| **In-Stage** | Peek at Bottom Screen (Stage Progress, Reserve Item, HUD) | Hold **X** (swaps bottom screen onto top; release to return) |
| **In-Stage** | Quick-Use Reserve Item | Hold **X** + press **R** (or **Start** → **Use Item** → **A**) |
| **In-Stage** | Run / Fireball | **Y** only (**X** is unmapped so peeking never throws fireballs or dashes) |
| **In-Stage** | Check Score, Lives, Star Coins & Reserve Item | Hold **X** or press **Start** (shown inside the Pause Menu) |

> All other gameplay controls (movement, jumping, ground pound, wall jump, **Start** for Stage Select menu / Pause Menu) are unchanged from the original game.

## Changes from the Original

### Omitted / Disabled
- **Boot copyright screen**: The initial bottom-screen copyright notice is hidden.
- **Title mode menu**: The bottom-screen 4-mode menu (*Mario Game*, *Mario vs. Luigi*, *Minigames*, *Options*) is omitted; the game goes straight into **Mario Game**.
- **In-stage Quit option**: Removed **Quit** from the in-stage Pause Menu to keep the menu compact.
- **Bottom screen output & touch**: All bottom-screen graphics and touch inputs are disabled during Title Screen, Stage Select, and in-stage gameplay.

### Relocated to the Top Screen
- **File Select**: Moved from the bottom screen to the top screen when entering *Mario Game*.
- **World Select**: Toggled onto the top screen with **Select** from Stage Select, with full D-pad cursor navigation (`▼` over unlocked worlds `W1–W8`) and **A** to travel. The bottom banner graphic is updated from *"Tap a world to travel there."* to *"Select a world to travel there."*
- **Stage HUD Peek (Hold X) & Quick-Use Item (X + R)**: Holding **X** during a stage temporarily swaps the full bottom-screen Stage HUD (Mario's progress bar, reserve item box, score, lives, and Star Coins) onto the top screen while blanking the bottom screen. Pressing **R** while holding **X** immediately drops the reserve item without pausing, and the speech bubble above the reserve item icon is updated from *"Touch!"* to *"Press R!"* (shown whenever a usable item is held). Releasing **X** (or pressing **Start**) immediately returns gameplay to the top screen. `X` is unmapped from Run/Fireball (**Y** handles Run/Fireball).
- **Stage HUD & Reserve Item**: Moved into the in-stage **Pause Menu** (`Start`), expanded to 7 lines inside the white-framed menu box (with **Quit** removed):
  - **Use Item: `<Item>`** — selectable; closes the pause menu and drops the reserve item (or plays an error buzz if `None`).
  - **Score: `00000000`** — live 8-digit score (non-selectable).
  - **Mario x `N`** — live remaining lives (non-selectable).
  - **Star Coin: `★ ☆ ★`** — 1st, 2nd, and 3rd Star Coins collected (`★`) or missing (`☆`) in the current stage (non-selectable).

### Screen-Swap Prevention
- **Pipes, underground rooms, vertical towers, and Toad Houses**: Stage views and camera transitions that originally swapped main gameplay to the bottom screen (e.g., underground pipes in World 1-2) are patched to stay on the **top screen**.

## Patching

```bash
python oneds.py patch "New Super Mario Bros.nds"
```

Outputs `New Super Mario Bros (OneDS).nds` by default (use `-o <path>` to override).

## Conversion Considerations & Testing Checklist

Areas still to verify or consider across a full single-player playthrough:

- [x] **Options Menu** (from in-stage Pause Menu or Stage Select `Start` menu): Verify it renders on the top screen and works without touch.
- [x] **Toad Houses** (Red / Green / Mega Mushroom): Verify item-block/chest selection and prompts stay on the top screen and work with buttons only.
- [x] **World Map Prompts**: Verify post-Tower/Castle **Save** prompts, **Star Coin signs** (spending 5 Star Coins to unlock paths/Toad Houses), and **Warp Cannons** work cleanly on the top screen.
- [x] **File Select Sub-actions**: Verify creating, copying, and erasing save files stay on the top screen without touch.
- [x] **Game Over / Continue Screen**: Verify the Game Over prompt renders on the top screen and responds to buttons.
- [ ] **Bosses, Ending & Credits**: Verify the World 8 finale, Peach rescue cutscene, and credits don't rely on the bottom screen or swap displays.
- [ ] **Vertical / 2-Screen Setpieces**: Test tall vertical towers, climbing areas, and boss rooms to ensure no other overlay or camera mode hides gameplay off-screen.
- [ ] **Non-English World Select Banner**: Localize the *"Select a world to travel there."* banner graphic for European non-English UI files (`EFR`, `EGE`, `EIT`, `ESP`).
- [ ] **Additional Regions & Revisions**: Test and enable `A2DJ` (JPN), `A2DK` (KOR), and Rev 1 builds.

## Scope & Limitations

- Targets the **single-player Mario Game** mode; *Minigames* and *Mario vs. Luigi* are not targeted.
- The updated World Select banner graphic (*"Select a world to travel there."*) currently applies to English (`EEN` / default) UI files; other languages still have full D-pad and **A**-button navigation.
