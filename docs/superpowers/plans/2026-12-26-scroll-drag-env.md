# Scroll, drag and session environment implementation plan

**Goal:** Add session environment discovery, wheel scrolling and drag support.

**Spec:** `docs/superpowers/specs/2026-12-26-scroll-drag-env-design.md`

**Constraints:** English ASCII only; keep existing CLI/state compatible; scratch
under `/tmp/opencode/`; use `python3 scripts/check.py --build` for checks.

## Task 1: Session environment discovery

**Files:** `skill/scripts/session_env.py`, `skill/scripts/ui.py`,
`skill/scripts/shot.py`, `skill/scripts/cursorctl.py`, `skill/scripts/doctor.py`,
`skill/scripts/ax.py`, `skill/scripts/ukey.py`, `tests/test_session_env.py`.

- [ ] Write failing tests for fake `/proc` parsing, UID filtering, missing
  values, existing-env precedence and no-plasmashell no-op.
- [ ] Implement `session_environ` and `ensure_session_env`; call it at
  `main()` start in the listed entry points.
- [ ] Run `python3 scripts/check.py --build`; expect PASS.

## Task 2: Scroll and drag input

**Files:** `skill/scripts/kwinpointer.c`, `skill/scripts/ui.py`,
`tests/test_ui.py`.

- [ ] Write failing tests for scroll/drag CLI validation, pixel mapping,
  borrowed-pointer helper call order/restoration and post-shot behavior.
- [ ] Add `scroll` and `drag` commands to `kwinpointer.c`; calibrate scroll
  unit with a real scrollable widget.
- [ ] Add `scroll-pixel`, `scroll-at`, `drag-pixel`, `drag-at` to `ui.py`
  with save/restore pointer, overlay hide/show/pulse and stable post-shot.
- [ ] Run `python3 scripts/check.py --build`; expect PASS.

## Task 3: Documentation and live verification

**Files:** `skill/SKILL.md`, `README.md`, `AGENTS.md`, `docs/STATE.md` (ignored).

- [ ] Document mouse wheel/drag commands, coordinates/signs, calibration and
  auto session environment.
- [ ] Live smoke scroll/drag with scratch windows and restored pointer/overlay.
- [ ] Run `python3 scripts/check.py --build --gui`; report exact lines.
