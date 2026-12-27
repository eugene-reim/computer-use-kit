# Overlay indicator dynamics implementation plan

**Goal:** Modern soft-halo indicator with movement trail and per-action dynamics.

**Spec:** `docs/superpowers/specs/2026-12-27-overlay-dynamics-design.md`

**Constraints:** English ASCII only; keep daemon protocol backward compatible;
screenshots hide overlay by default; live tests restore pointer/layout and clean
scratch state; run `python3 scripts/check.py --build --gui`.

## Task 1: Daemon visual redesign and effects

**Files:** `skill/scripts/cursor-daemon.c`, `tests/test_daemon_c.py` or new
focused C harness tests.

- [ ] Resize surface to 320x88, tip (44,44); draw soft radial halo + thin ring,
  compact label pill, no arrow.
- [ ] Add fading movement trail driven by recent pointer history during move
  animation and short decay.
- [ ] Add click kind parsing and distinct left/right/middle pulse effects.
- [ ] Add scroll DY DX directional chevron animation.
- [ ] Add drag-start/drag-end visual state; keep animation loop ticking until
  effects/trail finish, then idle.
- [ ] Compile and add C harness/source checks where practical.

## Task 2: cursorctl and ui.py wiring

**Files:** `skill/scripts/cursorctl.py`, `skill/scripts/ui.py`,
`tests/test_ui.py`, `tests/test_session_env.py` or new tests.

- [ ] Add cursorctl `click [kind]`, `scroll DY [DX]`, `drag-start`, `drag-end`.
- [ ] Wire ui.py click button kind, scroll effect, animated drag orchestration
  with background kwinpointer drag; preserve best-effort overlay and failure
  skip behavior.
- [ ] Unit tests for command order, effect arguments, drag background process
  failure/cleanup, no overlay on failed pointer action.

## Task 3: Docs and live evaluation

**Files:** `skill/SKILL.md`, `README.md`, `AGENTS.md`, `docs/STATE.md`
(ignored).

- [ ] Update overlay description and cursorctl/ui docs for new dynamics.
- [ ] Run `python3 scripts/check.py --build --gui`.
- [ ] Live scratch demo with click left/right/middle, scroll, drag, movement;
  capture/inspect indicators and report UX; restore pointer/layout and clean.
