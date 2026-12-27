# Real pointer and overlay indicator implementation plan

**Goal:** Switch default UI input to the real pointer, make the overlay an indicator, and leave keyboard layout changed by default.

**Spec:** `docs/superpowers/specs/2026-12-27-real-pointer-indicator-design.md`

**Constraints:** English ASCII only; keep `--no-shot`/post-shot state compatibility; no destructive controls; live tests must restore the user's pointer position and layout afterwards; use `python3 scripts/check.py --build`.

## Task 1: Shared-pointer UI and overlay indicator

**Files:** `skill/scripts/cursor-daemon.c`, `skill/scripts/ui.py`, `tests/test_ui.py`, `skill/scripts/cursorctl.py` docs.

- [ ] Write failing tests: click/scroll/drag default shared-pointer path, no overlay hide/show, no pointer restore, overlay move/pulse, failure handling, `--x11-silent` optional click.
- [ ] Modify `ui.py` to use shared pointer by default and keep `--x11-silent` optional.
- [ ] Modify `cursor-daemon.c` to draw ownership ring + label without arrow; keep pulse and protocol.
- [ ] Build and run tests; verify overlay indicator visually in scratch screenshot.

## Task 2: Keyboard layout default

**Files:** `skill/scripts/ukey.py`, `tests/test_ukey.py`, docs.

- [ ] Write failing tests for default leave-US and explicit `--restore-layout`.
- [ ] Implement `restore_layout` option; update output/tests.

## Task 3: Documentation and live evaluation

**Files:** `skill/SKILL.md`, `README.md`, `AGENTS.md`, `docs/STATE.md` (ignored).

- [ ] Update safety rules, overlay description and command docs.
- [ ] Run canonical checks (`--build --gui`).
- [ ] Live scratch GUI test: real click/scroll/drag leave pointer at endpoint,
  overlay indicator visible without duplicate arrow, typing leaves US layout;
  record observations, restore pointer/layout and clean scratch state.
