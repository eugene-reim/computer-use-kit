# Overlay indicator dynamics design

## Intent

Replace the small thick ownership ring with a modern, readable indicator for the
real pointer and add tasteful per-action dynamics so the user can see what the
agent is doing: movement, left/right/middle click, scroll and drag/selection.

## Visual design

- Indicator surface grows to 320x88 with tip/center at (44,44), buffer scale 2.
- Ownership marker: soft radial halo (radius ~26, low alpha fading to 0) plus
  a thin 1.2-1.5 px colored ring (radius ~16-17) with at most a very subtle
  dark contrast edge; no thick dark outline.
- Label pill: compact dark rounded pill offset right/down from the pointer,
  existing agent/session text, colored thin border, no arrow.
- Click pulse colors: depending on button; expanding thin ring(s) over ~260 ms.
- Scroll: 2-3 thin directional chevrons moving/fading in the scroll direction
  near the pointer over ~420 ms; up/down/left/right; both axes supported.
- Drag/selection: dashed/bracketed ring style while drag is active, stronger
  fading trail, final pulse on release.
- Movement trail: short fading curved tail/dots behind the indicator using
  recent pointer history, ~300-450 ms lifetime, soft alpha and tapered width.
- All effects are contained inside the layer surface, click-through, excluded
  from normal screenshots, and stop animating when finished to remain cheap.

## Protocol and CLI

Daemon commands (backward compatible):
- `click` -> left click pulse; `click left|right|middle` -> button-specific pulse.
- `scroll DY DX` -> scroll effect in notch direction (positive down/right).
- `drag-start` / `drag-end` -> drag visual state and final pulse.
- Existing `move`, `hide`, `show`, `label`, `state`, `capture`, `quit` unchanged.

`cursorctl.py` adds:
- `click [left|right|middle]` (no argument still means left).
- `scroll DY [DX]`.
- `drag-start`, `drag-end`.

## ui.py wiring

- Clicks call overlay pulse with the actual button kind.
- Scroll calls `overlay` move + `scroll DY DX` after the real pointer action.
- Drag starts the indicator at start and animates it to the end while the real
  KWin drag runs, then calls `drag-end`; use a background kwinpointer process
  so the indicator moves during the drag. Keep best-effort overlay semantics:
  overlay errors warn on stderr but never fail an already-performed action.
- Failed pointer actions still skip overlay effects.

## Verification

- Unit tests for cursorctl CLI/protocol, ui.py button effects, scroll effect,
  animated drag orchestration, and best-effort/failure behavior.
- Compile daemon/kwinpointer; live scratch demo shows halo+thin ring, trail,
  click variants, scroll chevrons, drag state; restore pointer/layout and clean
  scratch state.
- Run `python3 scripts/check.py --build --gui`.
