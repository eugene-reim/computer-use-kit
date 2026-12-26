# Computer-use tool fixes design

## Intent

Fix the three problems that caused extra actions during a mouse-only
System Settings task: post-click diffs replacing the coordinate state,
the overlay cursor polluting screenshots and diffs, and incomplete text
input in `ukey.py`.

## Goals

- `ui.py click-pixel` keeps using the last explicit `ui.py shot` (or the
  last new-window capture) as its coordinate source after post-click
  diff captures.
- Desktop captures from `look.py` (and therefore `ui.py shot --full`)
  do not include the session overlay cursor unless explicitly requested.
- `ukey.py` supports full US ASCII typing in one process, all common key
  names and modifiers, and types reliably on KDE Plasma even when the
  active keyboard layout is not US.

## Non-goals

- Native Wayland window enumeration, relative window coordinates.
- Mouse wheel and drag support.
- Overlay label layout changes.

## Design

### Stable click state

`post_shot` uses changed-region output only for visual verification. It
prints the diff metadata and `changed=...` line, plus
`click-state=unchanged`, but does not overwrite `last-ui-<hash>.json`.
The saved state remains the explicit shot state, so later `click-pixel`
coordinates still refer to the image the agent last asked for with
`ui.py shot`. New active X11 windows still trigger the existing
new-window capture and update state. If a captured window closes, a
fresh desktop capture replaces the stale window state.

### Overlay exclusion

`look.py` temporarily hides the current session overlay through its
existing Unix socket while capturing the workspace. It only acts when
the socket exists, preserves an already hidden or idle-hidden overlay,
and restores visibility afterwards. `--show-overlay` opts out for
explicit overlay checks. `look.py` accepts `--session`; `ui.py` passes
its session through. Window captures through `import -window` are
unaffected because the overlay is a separate layer surface.

### Complete text input

`ukey.py` keeps `ukey.py COMBO` compatibility and adds
`ukey.py type [--no-layout-switch] TEXT`. Key names cover all US
letters, digits, punctuation, navigation keys and modifiers including
Meta/Super. `type` maps ASCII text to one virtual keyboard session,
using Shift for uppercase and shifted punctuation, and rejects
non-ASCII characters with a clear error.

Before typing, `ukey.py` queries KDE's
`org.kde.keyboard /Layouts org.kde.KeyboardLayouts` over D-Bus. If the
active layout is not `us`, it switches to the configured US layout via
`setLayout`, types, and restores the previous layout in `finally`.
With `--no-layout-switch` it refuses non-US layouts instead of sending
wrong characters. If the layout cannot be detected, it prints a clear
warning and assumes US keycodes.

## Verification

- Unit tests for state retention, overlay socket hide/show, and key/
  text mapping and layout switching logic.
- Live smoke checks on KDE Plasma: post-click diff leaves state intact,
  desktop screenshot/diff excludes a visible overlay, and
  `ukey.py type "kwin scripts"` into a scratch entry window produces
  the exact text while active layout is Russian and restores it.
- ASCII scan and Python compile check per `AGENTS.md`.
