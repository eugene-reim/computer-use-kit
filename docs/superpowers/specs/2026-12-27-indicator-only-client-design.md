# Indicator-only overlay client design

## Intent

The overlay is strictly a visual ownership/action indicator, never a second
cursor. Only `ui.py`, while performing a real shared-pointer action, may move
or trigger indicator effects. Manual indicator movement/click commands must
not be public CLI tools because they let a verifier or user move the overlay
away from the real pointer and look like a separate cursor.

## Contract

- Real actions live only in `ui.py` click/scroll/drag and move the real pointer
  with kwinpointer; indicator commands are sent to the daemon socket in the
  same operation using the same coordinates.
- `cursorctl.py` CLI keeps only lifecycle/identity commands:
  `status`, `show`, `hide`, `label`, `quit`.
- Remove public `cursorctl.py` commands `move`, `click`, `clickat`, `scroll`,
  `drag-start`, `drag-end`, `drag-cancel`. The daemon Unix protocol remains
  internal and backward compatible for `ui.py`.
- `ui.py` talks directly to the daemon socket for indicator movement/effects
  (auto-starting via `cursorctl status` when needed), avoiding subprocess
  latency and making it impossible to mistake indicator commands for cursor
  control.
- Docs, tests and verification protocols must exercise actions only through
  `ui.py` with the real pointer; do not demo/verify by moving the indicator
  independently.
- Remove legacy overlay-click path (`clickat`) entirely.

## Verification

- `cursorctl.py` rejects removed commands as invalid CLI arguments; lifecycle
  commands still work and doctor passes.
- Unit tests assert ui.py sends indicator commands with the same root
  coordinates as the real pointer action and uses the direct socket helper.
- Live scratch test: only `ui.py` actions move pointer + indicator together;
  no way to move indicator separately via CLI; restore pointer/layout and clean
  state; run `python3 scripts/check.py --build --gui`.
