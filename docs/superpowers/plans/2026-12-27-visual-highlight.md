# Visual highlight implementation plan

**Goal:** Add visual-only animated selection highlight commands.

**Spec:** `docs/superpowers/specs/2026-12-27-visual-highlight-design.md`

**Constraints:** English ASCII only; no pointer movement/system input; keep
daemon protocol backward compatible; screenshots hide overlay by default;
scratch live tests clean up and restore state.

## Task 1: Daemon highlight surface and animation

- [x] Add separate highlight layer-surface/buffer state in cursor-daemon.c,
  click-through, sized to target rect; create/replace/destroy safely.
- [x] Implement animated selection rectangle (grow from top-left, hold/glow,
  fade), session-color thin rounded border/glow/fill/corner accents; stop
  ticking when finished; hide/cleanup on daemon hide/quit.
- [x] Add internal `highlight X Y W H grow_ms hold_ms fade_ms` and
  `highlight-cancel` commands; no main indicator movement.
- [x] Add C harness tests where practical; compile with build.sh.

## Task 2: ui.py commands and tests

- [x] Add `highlight-at X Y W H` and `highlight-pixel PX PY PW PH` with
  validation, padding/extension, option validation, pixel mapping via last
  shot state, direct raw daemon socket call (auto-start allowed for explicit
  highlight without showing indicator at fallback).
- [x] Ensure no kwinpointer/pointer/input calls; add tests for CLI/mapping/
  validation/no input/call arguments and daemon failure best-effort.
- [x] Update docs SKILL/README/AGENTS with commands and "find and highlight"
  workflow; highlight visual-only/no system input.

## Task 3: Live verification

- [x] Run `python3 scripts/check.py --build --gui`.
- [x] Live scratch window: highlight a widget/bbox, capture mid-animation via
  shot.py --show-overlay; default shot excludes highlight; widget receives no
  click/drag/scroll; pointer unchanged; restore/clean state.
