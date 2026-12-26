# Screenshot tool implementation plan

**Goal:** Implement the screenshot tool design with daemon-side overlay-free capture and the new `shot.py` workflow features.

**Spec:** `docs/superpowers/specs/2026-12-26-screenshot-tool-design.md`

**Constraints:** English ASCII only; keep `look.py` CLI and metadata compatible; do not touch other sessions' overlays; scratch under `/tmp/opencode/`; use `python3 scripts/check.py --build` for canonical checks.

## Task 1: Daemon capture command and Python client

**Files:** `skill/scripts/cursor-daemon.c`, `skill/scripts/build.sh`, `skill/scripts/shot.py` (new capture client helpers), `tests/test_shot.py` (new), `skill/SKILL.md`/`README.md` later.

**Interfaces:**
- Daemon command `capture` -> `ok capture width=W height=H stride=S format=F\n` + raw bytes, or `err capture ...\n`.
- Python `capture_workspace_daemon(session)` -> PIL RGB image or raises.
- Python `overlay_socket_path(session)` and `overlay_hidden(session, suppress=True)` preserved.

- [ ] Write failing tests with a fake Unix socket server for header/payload decode, malformed header, error response, and missing socket fallback.
- [ ] Implement Gio D-Bus capture in `cursor-daemon.c` with `hide-caller-windows=true`, blocking-safe send of header + payload, and `build.sh` `gio-2.0` link.
- [ ] Implement Python daemon client and fallback selection in `shot.py`; keep `look.py` re-exports working.
- [ ] Run `python3 scripts/check.py --build`; expect tests pass and daemon builds.

## Task 2: Primary `shot.py` CLI, JSON, settle/wait-change and regions

**Files:** `skill/scripts/shot.py`, `skill/scripts/look.py` (wrapper), `tests/test_shot.py`, `tests/test_look.py`, `skill/scripts/doctor.py` if needed.

**Interfaces:**
- `shot.py` subcommands `desktop`, `window`, `changed` with existing options plus `--json`, `--settle`, `--wait-change`, `--regions`.
- `look.py` delegates CLI to `shot.main()` and re-exports public helpers.
- JSON schema from the spec; default metadata lines unchanged.

- [ ] Write failing tests for JSON desktop/window/changed output, settle loop, wait-change timeout/change, multi-region synthetic diff, and `look.py` wrapper compatibility.
- [ ] Move capture/diff implementation into `shot.py`; keep default metadata output byte-compatible for `ui.py`.
- [ ] Implement `--show-overlay` direct path with `hide-caller-windows=false`; default daemon path; fallback hide/show.
- [ ] Implement settle/wait-change and multi-region diff; update `look.py` wrapper.
- [ ] Run `python3 scripts/check.py --build`; expect all tests pass.

## Task 3: Documentation and live verification

**Files:** `skill/SKILL.md`, `README.md`, `AGENTS.md`, `docs/STATE.md` (ignored), `skill/scripts/doctor.py` if needed.

- [ ] Update docs for `shot.py`, daemon capture, `--show-overlay`, JSON, settle/wait-change, regions and compatibility.
- [ ] Run `python3 scripts/check.py --build` and `--gui` where applicable.
- [ ] Live smoke with scratch test window/overlay: capture via daemon, verify overlay stays visible and excluded by default, `--show-overlay` includes it, `look.py` compatibility, cleanup scratch state.
