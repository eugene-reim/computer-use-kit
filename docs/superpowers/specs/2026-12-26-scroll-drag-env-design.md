# Scroll, drag and session environment design

## Intent

Reduce daily friction in GUI tasks: support mouse wheel scrolling and drag
with the shared-pointer borrowed path, and automatically discover the live
KDE Plasma session environment when scripts are launched from a shell that
does not export it.

## Goals

- Python entry points fill missing display/session variables from the running
  `plasmashell` process environment without overriding existing values.
- `kwinpointer` gains `scroll` and `drag` commands over KDE fake input.
- `ui.py` maps last-shot pixels to root coordinates for scroll and drag,
  saves and restores the shared pointer position, hides the overlay during
  the action, re-shows it at the action end, and posts a stable diff like
  clicks.
- Existing click, screenshot and state behavior remains unchanged.

## Non-goals

- Native Wayland window enumeration or relative-to-window input.
- Touch input, middle/right-button drag, or inertia scrolling.
- Automatically setting environment for directly executed C binaries; Python
  helpers export it for their child processes.

## Session environment

New `skill/scripts/session_env.py`:

- `session_environ(proc_root='/proc', uid=None)` scans numeric `/proc` entries
  owned by `uid` (default current uid), reads `comm`, finds `plasmashell`, and
  parses `environ`. Returns a dict containing discovered values for missing
  keys.
- Keys filled only when absent from the current environment:
  `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`,
  `DBUS_SESSION_BUS_ADDRESS`, `XAUTHORITY`, `XDG_CURRENT_DESKTOP`.
- `ensure_session_env()` applies those values via `os.environ.setdefault`.
- If no suitable `plasmashell` or values are missing, it is a no-op; existing
  values always win.
- Called at the start of `main()` in `ui.py`, `shot.py` (therefore `look.py`),
  `cursorctl.py`, `doctor.py`, `ax.py` and `ukey.py`.

## Scroll and drag

### kwinpointer

- `kwinpointer scroll VERTICAL [HORIZONTAL]`: wheel notches, positive scrolls
  down/right, negative up/left. Calibrate the axis multiplier against a real
  scrollable widget and document the chosen unit. Sends KDE fake-input axis
  events (`axis 0` vertical, `axis 1` horizontal).
- `kwinpointer drag X1 Y1 X2 Y2 [ms]`: left-button drag from start to end via
  absolute pointer motion with smooth steps (default about 350 ms).
- Existing commands keep working.

### ui.py

- `ui.py scroll-pixel PX PY --dy N [--dx N] [--no-shot]`
- `ui.py scroll-at X Y --dy N [--dx N] [--no-shot]`
- `ui.py drag-pixel SX SY EX EY [--ms N] [--no-shot]`
- `ui.py drag-at X1 Y1 X2 Y2 [--ms N] [--no-shot]`
- Pixel variants map through the last explicit shot state (`compute_pixel`).
- Scroll requires at least one nonzero delta. Positive `dy` scrolls down,
  positive `dx` scrolls right.
- All input uses the borrowed shared-pointer path: save `kwinpointer pos`,
  hide overlay, move/act via `kwinpointer`, restore saved pointer in
  `finally`, move overlay to the action endpoint and pulse. Default post-shot
  uses the existing stable-state flow; `--no-shot` skips it.
- Output lines are concise and ASCII, reporting method, root/end coordinates,
  deltas or duration, and `pointer_restored=x,y`.

## Verification

- Unit tests for `session_environ`/`ensure_session_env` with a fake `/proc`
  tree (UID filter, missing values, existing values win), plus integration
  checks that entry points call it.
- Unit tests for ui.py scroll/drag argument validation, coordinate mapping,
  kwinpointer invocation order, pointer/overlay restore, and post-shot
  behavior with mocked subprocesses.
- Build `kwinpointer`; live smoke: scroll a scratch scrollable widget and
  drag in a scratch test window/desktop, confirm pointer restored and overlay
  visibility preserved; run `python3 scripts/check.py --build --gui`.
