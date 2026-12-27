# Real pointer and overlay indicator design

## Intent

Make the real shared pointer the primary agent input tool. The overlay
becomes an ownership indicator instead of a second cursor. Remove automatic
pointer-position and keyboard-layout restoration by default to cut extra
movements and layout toggles.

## Goals

- Default `ui.py` click, scroll and drag use the real shared pointer via
  `kwinpointer`, leave it at the action endpoint, and do not hide the overlay.
- Keep optional `--x11-silent` click path for X11 diagnostics/special cases.
- Overlay daemon draws no second arrow: draw an ownership ring around the real
  pointer position plus the existing label pill and click pulse ring.
- `ukey.py type` switches to US when needed and leaves that layout active by
  default; add explicit `--restore-layout` for the old behavior.
- Update docs/tests/safety rules to match the new contract.

## Non-goals

- Multi-agent pointer coordination or virtual desktops.
- Tracking arbitrary user mouse movement without a new KWin integration.
- Removing `cursorctl.py` control commands; they now position the indicator.

## Behavior

### ui.py

- Click: move pointer to mapped root point, click via `kwinpointer`, leave
  pointer there, move overlay indicator to the point and pulse. Output:
  `click method=shared-pointer root=x,y button=... count=... pointer_left=x,y`.
- Scroll: move pointer to point, scroll via `kwinpointer`, leave pointer there,
  move indicator to the point and pulse. Output uses
  `scroll method=shared-pointer ... pointer_left=x,y`.
- Drag: `kwinpointer drag` start->end, leave pointer at end, move indicator
  to end and pulse. Output uses `drag method=shared-pointer ... pointer_left=x,y`.
- Drop save/restore pointer and overlay hide/show from these paths. No
  `pointer_restored` lines. `--no-shot` and stable post-shot stay unchanged.

### Overlay indicator

- `draw_frame` no longer calls `cursor_arrow_path`; draw a thin colored ring
  with dark outline centered at the indicator point, keep the label pill, and
  keep the expanding click pulse ring.
- `cursorctl.py` commands and socket API stay compatible; labels/move/pulse
  now position the indicator.

### Keyboard layout

- `ukey.py type` defaults to `restore_layout=False`: switch to US and leave
  it active. `--restore-layout` restores the previous layout in `finally`.
- Update output to report whether layout was restored.

## Verification

- Unit tests for shared-pointer click/scroll/drag call order, no hide/show,
  no restore, overlay move/pulse, failure handling and `--x11-silent`.
- Unit tests for `ukey.py` default leave-US and `--restore-layout`.
- Build daemon/kwinpointer; live scratch-window test for click, scroll, drag,
  overlay indicator screenshot and layout behavior; restore user pointer and
  layout at cleanup; run `python3 scripts/check.py --build --gui`.
