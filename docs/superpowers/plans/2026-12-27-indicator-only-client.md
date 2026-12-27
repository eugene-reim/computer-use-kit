# Indicator-only overlay client implementation plan

**Goal:** Make overlay indicator impossible to use as a separate cursor via public CLI.

**Spec:** `docs/superpowers/specs/2026-12-27-indicator-only-client-design.md`

**Constraints:** English ASCII only; keep doctor/status/quit compatibility;
daemon protocol stays backward compatible; live tests restore state and use
only ui.py pointer actions.

## Task 1: Restrict cursorctl and route ui.py directly

- [ ] Write failing tests: cursorctl CLI rejects move/click/clickat/scroll/drag-*;
  lifecycle commands still work; ui.py uses direct indicator socket helper with
  matching action coordinates; no subprocess cursorctl move/click invocation.
- [ ] Remove public low-level cursorctl CLI commands and legacy clickat path.
- [ ] Add direct daemon socket indicator helper in ui.py (auto-start via status,
  best-effort warnings, same coordinates as real pointer actions, cleanup on
  failures).
- [ ] Update tests/test_cursorctl.py, tests/test_ui.py, tests/test_session_env.py
  or add focused tests.

## Task 2: Docs and live verification

- [ ] Update SKILL/README/AGENTS: overlay is indicator only; cursorctl lifecycle
  commands only; no manual overlay movement/click for agents or verification.
- [ ] Run `python3 scripts/check.py --build --gui`.
- [ ] Live scratch verification through ui.py only: click/scroll/drag move real
  pointer and indicator together; cursorctl move/click/clickat rejected; restore
  pointer/layout and clean scratch state.
