# Visual highlight implementation plan

**Goal:** Add cursor-driven animated selection highlight commands.

**Spec:** `docs/superpowers/specs/2026-12-27-visual-highlight-design.md`

**Cursor-drag addendum:** `docs/superpowers/plans/2026-12-27-highlight-cursor-drag.md`

**Constraints:** English ASCII only; no button, click, drag, scroll or key
system input (the selection sweep uses motion-only `kwinpointer move-path`);
keep daemon protocol backward compatible; screenshots hide the overlay and any
active highlight by default; scratch live tests clean up and restore state.

## Task 1: Daemon highlight surface and animation

- [x] Add separate highlight layer-surface/buffer state in cursor-daemon.c,
  click-through, sized to target rect; create/replace/destroy safely.
- [x] Implement animated selection rectangle (grow from top-left, hold/glow,
  fade), session-color thin rounded border/glow/fill/corner accents; stop
  ticking when finished; hide/cleanup on daemon hide/quit.
- [x] Add internal `highlight X Y W H grow_ms hold_ms fade_ms` and
  `highlight-cancel` commands; cursor-driven sweep also sends internal `move`
  so the indicator follows the real pointer in sync with the growing rectangle.
- [x] Add C harness tests where practical; compile with build.sh.

## Task 2: ui.py commands and tests

- [x] Add `highlight-at X Y W H` and `highlight-pixel PX PY PW PH` with
  validation, padding/extension, option validation, pixel mapping via last
  shot state, glide to the padded top-left (daemon auto-start allowed for that
  placement move), and direct raw daemon socket calls after
  `kwinpointer move-path --ready`.
- [x] Ensure the highlight flow uses only motion-only `kwinpointer move-path`
  (no button, click, drag, scroll or key events) plus best-effort
  `highlight-cancel`/`move-cancel` cleanup; add tests for CLI/mapping/
  validation/motion-only arguments, ready synchronization and daemon failure.
- [x] Update docs SKILL/README/AGENTS with commands and "find and highlight"
  workflow; highlight is cursor-driven visual selection with no button, click,
  drag, scroll or key input.

## Task 3: Live verification

- [x] Run `python3 scripts/check.py --build --gui`.
- [x] Live scratch window: highlight a widget/bbox, capture mid-animation via
  shot.py --show-overlay; default shot excludes overlay and active highlight;
  widget receives motion only (no click/drag/scroll/key events); pointer
  travels from padded top-left to bottom-right in sync with the growing
  rectangle and stays at the bottom-right; restore/clean state.
