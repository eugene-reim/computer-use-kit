# Computer-use tool fixes implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix post-click coordinate state, overlay-free captures and full KDE-aware text input.

**Architecture:** `ui.py` treats post-click diffs as verification-only output and keeps explicit shot state. `look.py` suppresses the current session overlay via its existing Unix socket during workspace capture. `ukey.py` gets a full keymap, text mode, and KDE layout detection/temporary switch via D-Bus.

**Tech Stack:** Python 3 standard library, Pillow, KWin ScreenShot2, `/dev/uinput`, KDE keyboard D-Bus.

**Spec:** `docs/superpowers/specs/2026-12-26-computer-use-tool-fixes-design.md`

## Global Constraints

- Tracked docs, scripts and code are English and ASCII only; ASCII hyphens only.
- Keep `ukey.py COMBO` backward compatible.
- Do not touch other sessions' overlays or saved cursor state.
- Scratch artifacts stay under `/tmp/opencode/`.

## Review Focus

- A post-click diff crop must never change click coordinates.
- An already hidden/idle overlay must stay hidden after capture.
- Overlay socket failures must never break screenshots.
- Text with uppercase and shifted punctuation must type exactly.
- Layout restore must happen even if typing fails.

---

### Task 1: Keep click state across post-shot diffs

**Files:**
- Modify: `skill/scripts/ui.py`
- Test: `tests/test_ui.py`

**Interfaces:**
- Produces: `emit_changed_result(session, res_stdout, source, xid, persist=True)`; `post_shot(...)` leaves explicit state unchanged when diffing the same window/desktop.

- [ ] **Step 1: Write failing tests** in `tests/test_ui.py` using `unittest`, temporary `ui.WORK_DIR`, patched `ui.run`/`ui.active_xid`:
  - desktop post-shot `changed=yes` crop leaves saved state crop/full/view unchanged and returns original state, while printing diff meta/`click-state=unchanged`;
  - window post-shot same behavior;
  - `changed=no` with new active X11 window still switches state to new window.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_ui -v`; expect failures because post-shot replaces state.
- [ ] **Step 3: Implement** `persist=False` for same-window/desktop post-diff, print `click-state=unchanged`, and use full desktop capture when a window closes.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_ui -v`; expect PASS.
- [ ] **Step 5: Commit** `git add skill/scripts/ui.py tests/test_ui.py && git commit -m "fix: keep click state across post-shot diffs"`.

### Task 2: Exclude session overlay from desktop captures

**Files:**
- Modify: `skill/scripts/look.py`
- Modify: `skill/scripts/ui.py` (pass `--session` to `look.py` desktop/changed calls)
- Test: `tests/test_look.py`

**Interfaces:**
- Produces: `overlay_socket_path(session) -> Path`; `overlay_hidden(session)` context manager; `look.py --session ID`; `--show-overlay` on `desktop` and `changed`.

- [ ] **Step 1: Write failing tests** in `tests/test_look.py` with a temporary Unix socket server:
  - visible overlay (`state hidden=0`) receives `hide`, then `show`;
  - hidden overlay (`state hidden=1`) receives only `state`;
  - missing socket is a no-op.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_look -v`; expect missing-symbol failures.
- [ ] **Step 3: Implement** socket-based hide/show context manager using the cursorctl socket naming, wrap `capture_workspace`, add `--session`/`--show-overlay`, and pass session from `ui.py`.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_look -v`; expect PASS.
- [ ] **Step 5: Commit** `git add skill/scripts/look.py skill/scripts/ui.py tests/test_look.py && git commit -m "fix: hide overlay in desktop captures"`.

### Task 3: Full keymap, text mode and KDE layout handling in ukey.py

**Files:**
- Modify: `skill/scripts/ukey.py`
- Test: `tests/test_ukey.py`

**Interfaces:**
- Produces: `resolve_combo(combo) -> list[int]`; `text_to_combos(text) -> list[list[int]]`; `run_combo(combo)`; `type_text(text, delay, switch_layout)`; layout helpers `get_layout_info()`, `find_us_layout(layouts)`, `with_us_layout(switch_layout)`.

- [ ] **Step 1: Write failing tests** in `tests/test_ukey.py`:
  - `resolve_combo("leftmeta-leftalt-k")` returns Meta/Alt/K codes;
  - `text_to_combos("kwin scripts")` uses expected unshifted keys;
  - `text_to_combos('Hello, World!')` adds Shift around uppercase and `!`;
  - shifted punctuation map covers `~!@#$%^&*()_+{}|:"<>?`;
  - non-ASCII raises `UKeyError`;
  - layout helpers switch non-US active layout to US and restore it; already-US causes no switch; `--no-layout-switch` refuses non-US.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_ukey -v`; expect import failures.
- [ ] **Step 3: Implement** full keymap, argparse `type` subcommand with `--no-layout-switch`/`--delay`, D-Bus layout detection/temporary switch and restore, keeping `COMBO` output unchanged.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_ukey -v`; expect PASS.
- [ ] **Step 5: Commit** `git add skill/scripts/ukey.py tests/test_ukey.py && git commit -m "feat: add layout-aware text typing to ukey"`.

### Task 4: Documentation and live verification

**Files:**
- Modify: `skill/SKILL.md`
- Modify: `README.md`
- Modify: `AGENTS.md` (unit test command)

- [ ] **Step 1: Update docs** for stable post-click state, overlay-hidden captures with `--show-overlay`, `ukey.py type`, and new traps.
- [ ] **Step 2: Run unit suite** `python3 -m unittest discover -s tests -v`; expect all tests PASS.
- [ ] **Step 3: Run compile and ASCII checks** per `AGENTS.md`.
- [ ] **Step 4: Run live GUI smoke checks** with scratch windows under `/tmp/opencode/` and restore/clean scratch processes and overlay state.
- [ ] **Step 5: Commit** docs and test runner note.
