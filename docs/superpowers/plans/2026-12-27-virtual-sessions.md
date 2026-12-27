# Virtual Sessions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give each OpenCode agent session an isolated headless KDE KWin virtual session so its GUI applications, pointer/keyboard input, screenshots and overlays never touch the user's real desktop.

**Architecture:** `vsession.py` launches one `kwin_wayland --virtual` compositor per session with private XWayland, runtime directories, D-Bus, AT-SPI bus and XDG state. `session_env.py` resolves that session's environment automatically for existing helpers, `ukey.py` sends keys through KWin fake-input, and `vsession.py run`/`env` launch agent apps inside the session. Existing real-session behavior stays unchanged unless a virtual session is selected.

**Tech Stack:** Python 3 standard library, KDE Plasma 6.8.4 KWin Wayland (`kwin_wayland --virtual`, XWayland, ScreenShot2, fake-input, layer-shell), AT-SPI, system D-Bus tools, existing C helper `kwinpointer`, `unittest` and `python3 scripts/check.py`.

**Spec:** `docs/superpowers/specs/2026-12-27-virtual-sessions-design.md`

## Global Constraints

- Target environment: KDE Plasma 6.8.4, KWin Wayland, XWayland and Wine; `kwin_wayland --virtual` is available on this host.
- Tracked docs, scripts and code are English and ASCII only; use ASCII hyphens, no em dashes or en dashes, no emoji.
- Runtime and scratch state live under `/tmp/opencode/`; never commit generated binaries, logs, screenshots, session state or personal paths.
- Keep real-session behavior and existing CLI output contracts unchanged when no virtual session is active or `COMPUTER_USE_TARGET=real`.
- Virtual session isolation is display/input/session isolation, not a filesystem or security sandbox.
- Never touch another session's state, sockets or processes; signal only same-uid processes whose ownership marker or recorded pid/start time verifies.
- Keep the existing safety rules: no Spectacle, no Steam, no real game files; use isolated Wine/Proton prefixes under `/tmp/opencode/`.
- Native changes require `python3 scripts/check.py --build`; GUI verification uses scratch windows and cleanup.

## Review Focus

- Stale, failed or corrupt session state for the current session: auto mode must fail closed and never silently target the real desktop; test in Task 1 and Task 3.
- `COMPUTER_USE_TARGET=real` inside a virtualized shell, or an inherited `COMPUTER_USE_TARGET` under `vsession.py run`: real must clear virtual sockets/marker and target plasmashell; run must strip inherited target; test in Task 1 and Task 3.
- Reused pid, foreign process or another session's marker in `stop`: only verified owned processes are signaled and other sessions survive; test in Task 1 and Task 3.
- Concurrent manager calls and `stop` while a long `vsession.py run` child is alive: lock lives outside the session directory, does not serialize child lifetime, and stop terminates the owned child; test in Task 3.
- Failed `start` leaving logs/partial state, or a `start` retry after failure: no leftover KWin/dbus process, state is `failed`, auto mode fails closed, `start` recovers and `stop` clears; test in Task 3 and Task 4.

---

### Task 1: Virtual session state library, target resolution and state namespacing

**Files:**
- Create: `skill/scripts/vsession_lib.py`
- Modify: `skill/scripts/session_env.py`, `skill/scripts/ui.py`, `skill/scripts/shot.py`, `skill/scripts/ocr.py`
- Create tests: `tests/test_vsession_lib.py`
- Modify tests: `tests/test_session_env.py`, `tests/test_ui.py`, `tests/test_shot.py`

**Interfaces:**
- Consumes: existing `session_env.session_environ(proc_root, uid)`, `ui.WORK_DIR`, `shot.STATE_DIR`, `ocr.WORK_DIR`.
- Produces exact `vsession_lib.py` API:
  - `MARKER = "COMPUTER_USE_VIRTUAL_SESSION"`
  - `STATE_ROOT = Path("/tmp/opencode/computer-use/vsessions")`
  - `VIRTUAL_ENV_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", MARKER)`
  - `class VirtualSessionError(RuntimeError)`
  - `session_key(session: str) -> str` using the cursor socket style: safe `[A-Za-z0-9_.-]` prefix max 48 chars (fallback `session`) plus `-` and sha256(session)[:8].
  - `session_dir(session: str, root: Path = STATE_ROOT) -> Path`
  - `lock_path(session: str, root: Path = STATE_ROOT) -> Path` = `root / ".locks" / (session_key(session) + ".lock")`
  - `resolve_session_id(args_session: str | None = None, env: Mapping[str, str] | None = None) -> str`: args, then `OPENCODE_SESSION_ID`, then `default-session`.
  - `proc_start_time(pid: int, proc_root: Path = Path("/proc")) -> str | None`, `proc_cmdline(pid: int, proc_root=...) -> list[str]`, `proc_ppid(pid: int, proc_root=...) -> int | None`, `proc_has_marker(pid: int, session: str, proc_root=...) -> bool`, `pid_owned(pid: int, start_time: str | None, uid: int | None = None, proc_root=...) -> bool`, `owned_session_pids(session: str, uid: int | None = None, proc_root=..., exclude: set[int] | None = None) -> list[int]`.
  - `read_session_record(session: str, root: Path = STATE_ROOT) -> dict | None`
  - `session_status(session: str, root: Path = STATE_ROOT, proc_root=Path("/proc"), uid: int | None = None) -> str` returns one of `"absent"`, `"corrupt"`, `"failed"`, `"starting"`, `"stale"`, `"running"`.
  - `load_virtual_env(session: str, root: Path = STATE_ROOT, proc_root=Path("/proc"), uid: int | None = None) -> dict[str, str]`: requires status `"running"`, reads `env.json`, requires string values for `WAYLAND_DISPLAY`, `DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, sets `MARKER` to the session id, returns only `VIRTUAL_ENV_KEYS`; raises `VirtualSessionError` naming the state/log path when not live.
- Produces exact `session_env.py` additions:
  - `class SessionEnvError(RuntimeError)`
  - `apply_session_env(env=None, proc_root=Path("/proc"), uid=None, state_root=None) -> Mapping[str, str]` resolves target and updates `env` in place; raises `SessionEnvError`.
  - `ensure_session_env(env=None, proc_root=Path("/proc"), uid=None, state_root=None) -> Mapping[str, str]` calls `apply_session_env`, and on `SessionEnvError` prints `session_env: error: <message>` to stderr and raises `SystemExit(1)`. Existing default calls keep working.
  - `state_session_key(session: str, env=None) -> str`: session unchanged without `MARKER`; with marker returns `"%s\0virtual:%s" % (session, marker)`.
  - `session_state_digest(session: str, env=None) -> str`: sha256 of `state_session_key(...)` first 16 hex chars.
  - `state_namespace_suffix(session: str, env=None) -> str`: empty string in real mode; otherwise `"-" + sha256(state_session_key(...))[:8]`.

**Target resolution rules (implement in `apply_session_env`):**

- `COMPUTER_USE_TARGET` must be `auto`, `real` or `virtual`; any other value raises `SessionEnvError`.
- Precedence: explicit `COMPUTER_USE_TARGET`, then marker `COMPUTER_USE_VIRTUAL_SESSION`, then auto lookup for the current session, then real plasmashell setdefault behavior.
- `real`: if `MARKER` was present, load the old `env.json` by marker id if readable and remove keys whose values match virtual values, always pop `MARKER`, and remove all private virtual XDG keys (`XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME`) from the virtual env; then apply `session_environ()` with `setdefault`, preserving genuinely explicit values when no marker existed. Virtual display/runtime/D-Bus values must never survive a nested `real` request.
- `virtual`: session id is marker id or `resolve_session_id`; call `load_virtual_env`, overwrite every `VIRTUAL_ENV_KEYS` value in `env` (including inherited real values), set `MARKER`; any error raises `SessionEnvError`.
- `auto` with marker: `load_virtual_env(marker_id)` and overwrite; failures raise.
- `auto` without marker: inspect `session_status(current_session)`. `"running"` loads and overwrites virtual environment; `"absent"` falls through to existing real plasmashell setdefault behavior; any other status (`failed`, `starting`, `stale`, `corrupt`) raises `SessionEnvError` with state/log path (fail closed, never real fallback).
- State namespace helper must change hashes only virtual mode: existing tests that assert real-session filenames stay green.

- [ ] **Step 1: Write failing tests for `vsession_lib`**

Create `tests/test_vsession_lib.py` with a fake `/proc` builder like `tests/test_session_env.py` (owned directories with `comm`, `stat`, `cmdline`, `environ`). Tests:
- `test_session_key_and_paths_match_cursor_style`: assert `session_key("S 1") == "S_1-" + hashlib.sha256(b"S 1").hexdigest()[:8]`, `session_dir` under temp root, `lock_path` under `<root>/.locks` (outside session dir).
- `test_session_status_classifies_absent_corrupt_failed_starting_stale_running`: create temp root/session dirs and records; assert each status exactly. A running record has a kwin process entry with pid/start_time/cmd `kwin_wayland` and valid `env.json`; a dead/mismatched kwin or missing env makes it `"stale"`; malformed JSON is `"corrupt"`.
- `test_load_virtual_env_requires_live_required_keys_and_sets_marker`: returns only virtual keys with marker set; missing `WAYLAND_DISPLAY` or non-running status raises `VirtualSessionError` whose message includes the log path.
- `test_owned_session_pids_uses_exact_marker_and_uid`: same-uid marker process included, another session marker excluded, foreign uid and wrong token excluded, exclude set honored.
- `test_state_session_key_digest_and_suffix_change_only_in_virtual_mode`.

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `python3 -m unittest tests.test_vsession_lib -v`
Expected: FAIL because `vsession_lib` does not exist.

- [ ] **Step 3: Implement `skill/scripts/vsession_lib.py`**

Use only stdlib (`hashlib`, `os`, `json`, `re`, `pathlib`). Parse `/proc/<pid>/stat` after the last `)` so command names with spaces are safe; field after `)` index 0 is state, index 2 is ppid, index 19 is starttime (field 22). Read uid with `os.stat(entry).st_uid` or `entry.stat().st_uid`. Compare marker as a complete NUL-separated `COMPUTER_USE_VIRTUAL_SESSION=<session>` token; never substring match. `session_status` returns `"corrupt"` for unreadable/invalid `session.json`, the record state for `failed`/`starting`, `"stale"` for a `running` record whose kwin entry is not owned or whose `env.json` lacks required keys, and `"running"` only when all checks pass.

- [ ] **Step 4: Write failing tests for `session_env` resolution and namespacing**

Extend `tests/test_session_env.py` and `tests/test_ui.py`/`tests/test_shot.py`:
- `test_auto_uses_live_virtual_session_and_overrides_inherited_real_values`: temp state root with running record/env; `env` contains real `WAYLAND_DISPLAY`/`DISPLAY`/`XDG_RUNTIME_DIR` and no marker; `apply_session_env` overwrites with virtual values and adds marker/private XDG dirs.
- `test_auto_stale_failed_corrupt_state_fails_closed_without_real_fallback`: parameterize statuses; assert `SessionEnvError` and fake plasmashell values are not written.
- `test_auto_absent_state_keeps_existing_real_setdefault_behavior`: existing tests pass with temp `state_root`; assert explicit values win.
- `test_target_real_overrides_marker_and_clears_virtual_sockets`: env has marker + virtual env values from env.json plus an explicit outer `DISPLAY`; after `apply_session_env` marker removed, virtual values replaced by real plasmashell values, no private virtual XDG values remain, and no `VirtualSessionError` occurs even if session state is stale.
- `test_target_real_without_marker_preserves_explicit_values`: existing setdefault semantics.
- `test_target_virtual_and_marker_missing_or_invalid_target_raise`: clear messages.
- `test_run_strips_inherited_target` is in Task 3; here test `ui.state_path` and `ocr.session_state_path` match and differ from real filenames under marker, while real names stay unchanged. In `test_shot.py` test changed baseline path differs under marker and stays `STATE_DIR/desktop.png` in real mode.
- Update existing `EnsureSessionEnvTests` calls to pass an empty temp `state_root` (or `COMPUTER_USE_TARGET=real` where testing real setdefault) so local dev sessions cannot leak into tests.

- [ ] **Step 5: Implement `session_env.py` changes and wire state namespacing**

Add the API above to `skill/scripts/session_env.py`. In `ui.py` use `session_state_digest(session)` in `state_path`. In `ocr.py` import and call `ensure_session_env()` at the start of `main` (after the `--version` early return), and use `session_state_digest(session)` in `session_state_path`. In `shot.py` import `state_namespace_suffix` and use it for the `changed` baseline filenames (`desktop<sfx>.png`, `win-<xid:x><sfx>.png` with `sfx = state_namespace_suffix(session)`, where real mode gives the existing names). Resolve the session once with `args.session or default_session()` in `changed`.

- [ ] **Step 6: Run targeted tests and full check**

Run: `python3 -m unittest tests.test_vsession_lib tests.test_session_env tests.test_ui tests.test_shot -v`
Expected: all PASS; existing tests unchanged in real mode.
Run: `python3 scripts/check.py`
Expected: `check=PASS`.

- [ ] **Step 7: Commit**

```bash
git add skill/scripts/vsession_lib.py skill/scripts/session_env.py skill/scripts/ui.py skill/scripts/shot.py skill/scripts/ocr.py tests/test_vsession_lib.py tests/test_session_env.py tests/test_ui.py tests/test_shot.py
git commit -m "feat: add virtual session state and env resolution"
```

---

### Task 2: Keyboard input through KWin fake-input for virtual sessions

**Files:**
- Modify: `skill/scripts/kwinpointer.c`, `skill/scripts/ukey.py`
- Modify tests: `tests/test_kwinpointer.py`, `tests/test_ukey.py`

**Interfaces:**
- Consumes: `ukey.py` `KEYCODES`/`resolve_combo`/`text_to_combos`; `session_env.ensure_session_env`; `vsession_lib.MARKER`; existing `connect_wayland()` and `org_kde_kwin_fake_input__keyboard_key(fake_input, code, state)` from `fake-input-client-protocol.h`.
- Produces: `kwinpointer keys [--delay MS] COMBO [COMBO ...]` where each `COMBO` is `+`-joined positive Linux key codes (for example `"42+30"`); each combo presses codes in order with state `1`, releases in reverse with state `0`, roundtrips/flushes, and sleeps `MS` milliseconds between combos (default 0; accept 0..600000, reject bad args with stderr `kwinpointer: bad arguments\n` and rc 2 before connecting). Missing Wayland keeps rc 1 with `kwinpointer: no WAYLAND_DISPLAY\n`. Existing pointer commands are unchanged.
- Produces in `ukey.py`: `using_virtual_session() -> bool` (true when `COMPUTER_USE_VIRTUAL_SESSION` is set after `ensure_session_env`), `KWINPOINTER = SCRIPT_DIR / "kwinpointer"`, `send_virtual_combos(combos: list[list[int]], delay: float) -> None`, and transport selection inside `send_combos`/`send_combo`; virtual mode never constructs `VirtualKeyboard`, never opens `/dev/uinput`, never calls `_busctl`/`get_layout_info`/`set_layout`, and never falls back to them on error. Virtual `send_combo` prints the existing `sent <combo> <codes>` line; virtual `type_text` prints `typed N chars layout=us restored=False` (same format as existing no-switch path, with `switched-from` omitted) and accepts `--no-layout-switch`/`--restore-layout` as accepted flags with no real-layout side effects. Empty text still prints `typed 0 chars` without launching a helper.

- [ ] **Step 1: Write failing C helper tests**

Extend `tests/test_kwinpointer.py` harness/stub tests:
- `test_keys_rejects_bad_arguments_before_wayland`: `kwinpointer keys` (no combos), `"42+"`, `"abc"`, `"0"`, `--delay -1`, `--delay 600001`, missing `--delay` value all rc 2, stderr contains `bad arguments`, no `WAYLAND_DISPLAY` in stderr.
- `test_keys_without_wayland_fails_with_wayland_error`: valid `kwinpointer keys 42` with missing `WAYLAND_DISPLAY` returns rc 1 and `no WAYLAND_DISPLAY`.
- Harness test records fake events and asserts for combos `["42+30", "42"]` with delay: events are `key 42 down`, `key 30 down`, `key 30 up`, `key 42 up`, then `key 42 down`, `key 42 up`, with flush/roundtrip after each state and sleep milliseconds between combos.

- [ ] **Step 2: Run C tests to verify they fail**

Run: `python3 -m unittest tests.test_kwinpointer -v`
Expected: FAIL because `keys` is unknown.

- [ ] **Step 3: Implement `kwinpointer keys` and rebuild/test**

Add `do_keys(int argc, char **argv)` with strict parsing, `auth` via existing `connect_wayland()`, and keyboard events through `org_kde_kwin_fake_input_keyboard_key`. Keep error style and rc conventions. Run `python3 -m unittest tests.test_kwinpointer -v` and `python3 scripts/check.py --build`; expected new tests PASS and `build=OK`.

- [ ] **Step 4: Write failing `ukey.py` virtual transport tests**

Add to `tests/test_ukey.py`:
- `test_virtual_combo_uses_kwinpointer_and_not_uinput`: patch env `COMPUTER_USE_VIRTUAL_SESSION`, patch `VirtualKeyboard` to raise, patch `subprocess.run` to capture argv/return rc 0; `send_combo("leftctrl-a")` invokes `[KWINPOINTER, "keys", "--delay", "50", "29+30"]` (use actual `KEYCODES` values), prints `sent leftctrl-a [...]`, never calls uinput.
- `test_virtual_type_builds_one_batch_and_skips_layout_services`: patch `_busctl` and `get_layout_info` to raise; type `"Hi!"`; assert one subprocess call, combo list `["42+...?"]` built from `text_to_combos("Hi!")` joined with `+`, `--delay` milliseconds from delay argument, output `typed 3 chars layout=us restored=False`, and `--restore-layout`/`--no-layout-switch` don't change that or call D-Bus.
- `test_virtual_keyboard_failure_does_not_fall_back_to_uinput`: subprocess rc 1 / OSError raises `UKeyError` and `VirtualKeyboard` untouched.
- `test_real_mode_still_uses_uinput_and_layout_flow`: with marker unset, existing behavior passes (existing tests already cover most; add explicit marker absent assertion).
- `test_empty_virtual_text_does_not_spawn_helper`.

- [ ] **Step 5: Run tests to verify failure, implement, verify pass**

Run: `python3 -m unittest tests.test_ukey -v` (expect initial FAIL), implement virtual helpers/transport in `ukey.py` without changing real-mode output/tests, then rerun expected PASS. Run `python3 scripts/check.py --build`; expected `check=PASS`.

- [ ] **Step 6: Commit**

```bash
git add skill/scripts/kwinpointer.c skill/scripts/ukey.py tests/test_kwinpointer.py tests/test_ukey.py
git commit -m "feat: add fake-input keyboard transport for virtual sessions"
```

---

### Task 3: Virtual session manager CLI (`start`, `status`, `list`, `env`, `run`, `stop`)

**Files:**
- Create: `skill/scripts/vsession.py`
- Create tests: `tests/test_vsession.py`

**Interfaces:**
- Consumes: everything from Task 1 (`vsession_lib`); existing `shot._capture_workspace_raw(show_overlay=False)` for one readiness capture probe; existing scripts `ax.py`, `xwin`, `wayland-info`, `gdbus`, `kwin_wayland`, `dbus-daemon`, `/usr/libexec/at-spi-bus-launcher`.
- Produces CLI `vsession.py` with exact public subcommands and result contracts:
  - `start [--session ID] [--width W] [--height H]`: default 1920x1080; validate width 320..7680 and height 240..4320; idempotently reuse live session; on fresh start write state `starting` -> `running`, or on failure `failed`; success line `vsession=started session=<id> size=<W>x<H> wayland=<display> display=<x11> pid=<kwin_pid> state_dir=<path>` (reuse prints `vsession=running session=<id> size=<W>x<H> wayland=<display> display=<x11> pid=<kwin_pid> state_dir=<path> reused=1`); failure prints `vsession.py: error: ...` with log path to stderr and returns 1.
  - `status [--session ID]`: prints `vsession=<id> state=<status> state_dir=<path> pid=<pid-or--> wayland=<display-or--> display=<display-or-->`; exit 0 only for `running`, 1 otherwise.
  - `list`: sorted lines `session=<id> state=<status> size=<W>x<H> state_dir=<path>` for each non-dot directory under root; yields nothing when root absent; exit 0.
  - `env [--session ID] [--json]`: live session required; default prints one `export KEY=<shlex.quote(value)>` line per sorted key; `--json` prints sorted JSON; non-live prints error and returns 1.
  - `run [--session ID] -- COMMAND [ARGS...]`: live session required; child env merges virtual env over current env, removes `COMPUTER_USE_TARGET` inherited by the caller, sets marker; returns child exit code (negative signal -> 128+signal); does not hold session lock while child runs.
  - `stop [--session ID]`: stops owned processes, removes session directory, leaves `<root>/.locks`, returns `vsession=stopped session=<id>` or `vsession=absent session=<id>`, exit 0; idempotent.
  - Internal `_bootstrap ENV_PATH`: writes selected `VIRTUAL_ENV_KEYS` present in its environment (`WAYLAND_DISPLAY`, `DISPLAY`, `XAUTHORITY`, runtime/bus/XDG keys) atomically to JSON mode 0600; exit 0.
- Produces testable helpers in `vsession.py`: `session_lock(session, root=STATE_ROOT)` context manager, `build_kwin_command(width, height, bootstrap_argv) -> list[str]`, `build_private_env(session, dirs, dbus_address, base_env=None) -> dict[str,str]`, `bootstrap_env_file(env_path, env=None) -> None`, `probe_readiness(env, timeout=15.0) -> dict[str,bool]`, `start_session(session, width=1920, height=1080, root=STATE_ROOT) -> dict`, `stop_session(session, root=STATE_ROOT, grace=1.0) -> str`.

**Manager behavior details (implement exactly):**

- Lock: create `<root>/.locks` mode 0700 and use blocking `fcntl.flock` on `lock_path`; lock files stay after session directory deletion. `start`/`stop`/`status`/`env` resolution take the lock; `run` holds it only while loading/validating env, not during `subprocess.run`.
- Private layout: root session dir mode 0700 with `run/`, `config/`, `cache/`, `state/`, `data/`, `logs/` (all 0700); `session.json` includes `version: 1`, `session`, `state`, `created`, `width`, `height`, `paths` (`dir`, `runtime`, `config`, `cache`, `state`, `data`, `logs`, `kwin_log`, `bus_log`, `atspi_log`), `processes` list entries `{role, pid, start_time, cmd}` for `dbus`, `kwin` and any tracked AT-SPI launcher, and `ready` booleans.
- `start` reads `session_status`: `running` returns reused; any other existing status cleans that session first (terminate owned processes with the same safe helper as stop, keep/clean logs as described) then creates fresh dirs; write `session.json` state `starting` before launching children.
- Private bus: spawn `[dbus-daemon, "--session", "--nofork", "--address=unix:path=<run>/bus", "--nopidfile"]` with private env and stderr to `logs/bus.log`; record pid/start_time; `DBUS_SESSION_BUS_ADDRESS=unix:path=<run>/bus`; wait for bus socket and `gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.ListNames` success.
- KWin: spawn `kwin_wayland --virtual --xwayland --no-lockscreen --socket wayland-0 --width W --height H <sys.executable> <abs vsession.py> _bootstrap <env.json>` with private env: private `XDG_RUNTIME_DIR`/`XDG_CONFIG_HOME`/`XDG_CACHE_HOME`/`XDG_STATE_HOME`/`XDG_DATA_HOME`, private `DBUS_SESSION_BUS_ADDRESS`, `XDG_CURRENT_DESKTOP=KDE`, `XDG_SESSION_TYPE=wayland`, `XKB_DEFAULT_LAYOUT=us`, `COMPUTER_USE_VIRTUAL_SESSION=<id>`, keeping `HOME`, `PATH`, locale and unrelated env; write `config/kxkbrc` with `[Layout]` `Use=true`, `LayoutList=us`; redirect stdout/stderr to `logs/kwin.log`; start new session/process group; record pid/start_time.
- Bootstrap/env merge: wait for `env.json` written by bootstrap; merge values for all `VIRTUAL_ENV_KEYS` from launcher env, bootstrap env, and runtime paths; ensure marker set; rewrite `env.json` atomically mode 0600 (this is authoritative).
- AT-SPI: with private env, call `gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus --method org.a11y.Bus.GetAddress` (D-Bus activates `/usr/libexec/at-spi-bus-launcher` on the private bus); the gdbus output is a quoted GVariant string such as `('unix:path=...',)`; extract the quoted address, fail if missing, write `AT_SPI_BUS_ADDRESS` into `env.json`, and include it in env; readiness runs `ax.py apps` with private env and accepts rc 0 (empty app list is fine) and no AT-SPI import/transport failure.
- Readiness inside 15s deadline (poll short intervals, fail fast if KWin Popen exited): Wayland socket exists; `wayland-info` output contains `org_kde_kwin_fake_input` and `zwlr_layer_shell_v1`; `xwin list` on private env rc 0; `gdbus` on private session bus shows `org.kde.KWin` owns name and ScreenShot2 `Version` property call succeeds; actual capture succeeds via subprocess with private env and `python3 -c "import shot; img=shot._capture_workspace_raw(False); print('size=%dx%d' % img.size)"` with `PYTHONPATH=skill/scripts` (timeout 5s, output starts `size=`); `ax.py apps` rc 0. Because `ax.py` calls `ensure_session_env()`, write `session.json` state `running` with `ready` booleans initially false once `env.json` is complete (so readiness helpers using the marker resolve the session), and rewrite state `failed` on any failure; on success update `ready` booleans to true. On any failure or timeout terminate owned processes, record state `failed` with paths/processes but do not delete logs, print error with log path, return nonzero.
- Ownership/stop: `stop_session` under lock reads record; if directory absent return `absent`; compute exclude set = current process and its ancestor chain via `proc_ppid`; candidates = verified recorded infrastructure pids plus `owned_session_pids(session, exclude=exclude)` (exact marker, same uid); for recorded pids require `pid_owned`; signal owned candidates with SIGTERM (compositor included), wait up to `grace` for disappearance, then SIGKILL only still-verified owned candidates; remove session dir (sockets/pid/logs) with `shutil.rmtree`; keep `.locks`; never signal unrelated pids; if recorded ownership mismatches, do not signal it and still report safely.
- `list` uses `session_status` per entry (skip dot dirs/files); `status` resolves session id via `resolve_session_id(args.session)`; all CLI errors print to stderr and return nonzero.

- [ ] **Step 1: Write failing unit tests with fakes**

Create `tests/test_vsession.py`:
- `test_start_builds_private_commands_and_env`: call `build_kwin_command(1280,800,["/usr/bin/python3","/x/vsession.py","_bootstrap","/tmp/env"])` and `build_private_env`; assert exact option order, private paths, marker, `XKB_DEFAULT_LAYOUT=us`, private XDG/D-Bus values, and that real HOME/PATH survive.
- `test_bootstrap_env_file_writes_selected_keys_mode_0600_atomically`: temp path; env includes unrelated + selected keys; assert JSON contents only selected virtual keys and mode 0600; no leftover temp file.
- `test_start_reuses_live_and_cleans_failed_then_fails_closed_on_readiness`: patch `vsession_lib.session_status`, `Popen`, `probe_readiness`, `time`; verify reused path launches nothing; failed status cleaned then new state created; readiness failure writes `session.json` state `failed`, signals only owned fakes, keeps logs, returns nonzero error with log path.
- `test_status_list_env_output_and_failures`: capture stdout/stderr; verify exact result lines, exit codes for running/absent/failed/stale, `env` export quoting and `--json`, `list` skip `.locks` and sorting; `env`/`run` fail for non-live.
- `test_run_strips_inherited_target_and_returns_child_status`: create running temp state + fake proc, patch `subprocess.run` inspecting env and returning code 7; assert `COMPUTER_USE_TARGET` absent (when outer had `real`), marker and virtual values present, output/return 7; negative return maps to 128+signal.
- `test_stop_terminates_only_verified_owned_and_is_idempotent`: temp root + fake proc with one exact-marker pid, one other-session pid, one same-session pid of foreign uid, recorded kwin pid; patch `os.kill` / wait helpers; assert only exact marker + verified kwin signaled; session dir removed; lock file remains; second stop prints absent; ancestor/current process never signaled.
- `test_stop_while_run_child_alive_does_not_deadlock`: use a running session, start a `vsession.py run` subprocess/thread with a fake long command? Prefer patch `subprocess.run` not holding lock; verify lock is free during child by acquiring `session_lock` from another thread while fake run waits on an event; then stop terminates the simulated owned pid and returns while run unblocks. Keep test deterministic with events/timeouts.
- `test_start_validation_and_error_paths`: invalid width/height returns 2; missing command/`--` returns 2; invalid target/env errors nonzero; `_bootstrap` missing arg returns 2.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_vsession -v`
Expected: FAIL because `vsession.py` does not exist.

- [ ] **Step 3: Implement `skill/scripts/vsession.py`**

Implement CLI and helpers above with `argparse`, `subprocess`, `json`, `os`, `shutil`, `signal`, `time`, `fcntl`, `shlex`, `sys`, `pathlib`. Use explicit `Popen(..., text=True, stdin=DEVNULL, stdout=file, stderr=STDOUT, start_new_session=True)`; never shell=True. Keep all messages ASCII. Tests must not spawn real KWin/dbus; patch processes/probes. Ensure `_bootstrap` exits without importing heavy dependencies.

- [ ] **Step 4: Run unit tests and check/build**

Run: `python3 -m unittest tests.test_vsession -v`; expected all PASS.
Run: `python3 scripts/check.py --build`; expected `check=PASS`, `build=OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/vsession.py tests/test_vsession.py
git commit -m "feat: add virtual session lifecycle manager"
```

---

### Task 4: Doctor target reporting, documentation and playbooks

**Files:**
- Modify: `skill/scripts/doctor.py`
- Modify: `AGENTS.md`, `skill/SKILL.md`, `README.md`, `docs/README.md`
- Modify tests: `tests/test_doctor.py`, `tests/test_harness.py` if needed for new docs/artifact assertions

**Interfaces:**
- Consumes: `COMPUTER_USE_VIRTUAL_SESSION`, `vsession_lib.session_dir`, existing doctor `report`/check list.
- Produces `doctor.check_session_target() -> None` reporting exactly one line:
  - `PASS session_target: target=virtual session=<id> state_dir=<path>` when marker set;
  - `PASS session_target: target=real` otherwise.
  Add it to `main`'s check list after `ensure_session_env()`; add `vsession.py` to `doctor.REQUIRED`.

- [ ] **Step 1: Write failing doctor tests**

Extend `tests/test_doctor.py`:
- `test_required_includes_vsession` and missing `vsession.py` reports FAIL through existing binary check.
- `test_session_target_reports_virtual_and_real`: patch env marker and temp `STATE_ROOT`/`session_dir`; capture `report` calls; assert exact `PASS`/name/detail for both modes; with invalid/empty detail no crash.

- [ ] **Step 2: Implement doctor changes and run doctor tests**

Add `check_session_target` and REQUIRED entry; include in `main` check list. Run `python3 -m unittest tests.test_doctor -v`; expected PASS.

- [ ] **Step 3: Update documentation and playbooks**

In `skill/SKILL.md` add a clear "Virtual sessions" section and update helper notes:
- Default rule: for GUI tasks where the agent launches its own apps/tests, run `vsession.py start` for the current session, launch programs with `vsession.py run -- ...`, use `ui.py`/`shot.py`/`ax.py`/`ukey.py` normally (auto-target virtual), and stop scratch sessions when done. Use `COMPUTER_USE_TARGET=real` only when the user explicitly asks about their real screen/window; never move the real pointer or type into real windows by default.
- Commands and outputs for `start`, `status`, `list`, `env`, `run`, `stop`, state/log paths, idempotency, no auto-start, fail-closed stale/failed behavior, `list` only to find own leftovers, never stop another session.
- Bare KWin scope: no Plasma shell/panel/tray/portals, no shared clipboard/audio/notifications, private XDG dirs, shared home/files/network (not a security sandbox), Wine prefix rule unchanged, Steam/real game prohibition.
- Keyboard: virtual `ukey.py` uses KWin fake-input on virtual display, US layout, never `/dev/uinput` or real layout; `--restore-layout` accepted with `restored=False`; `kwinpointer keys` helper documented.
- Update `session_env.py` description (virtual target resolution precedence), `ukey.py`, `kwinpointer`, `doctor.py`, and state namespacing notes.
In `AGENTS.md` update Architecture notes and Safety constraints for `vsession.py`, virtual-default workflow, real target explicit, ownership/marker stop rules, virtual state isolation, no auto-start, no real desktop fallback, no other session interference, and keyboard transport. In `README.md` and `docs/README.md` update artifact/feature descriptions to mention `vsession.py` and virtual sessions. Keep all files ASCII English and preserve existing warnings.

- [ ] **Step 4: Add/adjust harness assertions if useful**

If docs/artifact assertions in `tests/test_harness.py` cover new artifacts, add checks that `AGENTS.md` and `skill/SKILL.md` mention `vsession.py`, virtual session default, and `COMPUTER_USE_TARGET=real`; keep existing required files passing. Do not add personal paths or non-ASCII examples.

- [ ] **Step 5: Run docs/doctor tests and canonical check**

Run: `python3 -m unittest tests.test_doctor tests.test_harness -v`; expected PASS.
Run: `python3 scripts/check.py --build`; expected `check=PASS`.

- [ ] **Step 6: Commit**

```bash
git add skill/scripts/doctor.py AGENTS.md skill/SKILL.md README.md docs/README.md tests/test_doctor.py tests/test_harness.py
git commit -m "docs: document virtual agent sessions and doctor target"
```

---

### Task 5: Live end-to-end virtual session verification and cleanup

**Files:**
- No committed source files expected unless a live defect requires a scoped fix (then add a regression test and small fix commit).
- Scratch only under `/tmp/opencode/vsession-smoke-<pid>/`; clean up all processes, sockets, scratch dialogs and scratch files you create.

**Interfaces:**
- Consumes: tasks 1-4; `vsession.py`, `ui.py`, `shot.py`, `ukey.py`, `ax.py`, `xwin`, `kwinpointer`, `zenity`, Tkinter, optional Wine.
- Produces evidence: exact live result lines and before/after real-session safety evidence.

- [ ] **Step 1: Build and check preconditions**

Run: `python3 scripts/check.py --build`; expected `build=OK`, all tests PASS, `check=PASS`.
Run: `python3 skill/scripts/doctor.py`; expected all PASS/WARN, no FAIL.

- [ ] **Step 2: Start an isolated live session with unique session id**

Use `SMOKE=vsession-smoke-$$` and scratch dir `/tmp/opencode/$SMOKE`. Before starting virtual, capture real pointer and real active window in the *real* environment:
`python3 skill/scripts/kwinpointer pos` and `python3 skill/scripts/xwin active` (outside virtual env). Then run:
`python3 skill/scripts/vsession.py start --session "$SMOKE" --width 1280 --height 800`
Expected: `vsession=started ... pid=<kwin_pid> state_dir=...`; real pointer/window unchanged.
Run `python3 skill/scripts/vsession.py status --session "$SMOKE"` (rc 0, `state=running`) and `python3 skill/scripts/vsession.py list`.

- [ ] **Step 3: Exercise virtual screenshots, pointer, keyboard, accessibility and isolation**

Use `python3 skill/scripts/vsession.py run --session "$SMOKE" -- ...` for every app and for helper invocations that must target this custom session id (or `vsession.py env --session "$SMOKE"` export in a subshell). Create a scratch Tk window under `/tmp/opencode/$SMOKE/app.py` with an entry, a button that writes the entry text to `/tmp/opencode/$SMOKE/result.txt`, and a label; launch it inside the session. Then verify:
- `shot.py desktop --session "$SMOKE" --json`/`ui.py shot` inside virtual shows only the virtual window and its app is listed by `ui.py windows`/`xwin list`; the real `xwin list` outside virtual does not show it.
- `ui.py click-pixel`, `scroll-pixel` (on a scrollable/entry area), `drag-pixel`, `move-pixel` and `highlight-pixel` operate in the virtual screenshot while the real pointer position from `kwinpointer pos` (outside virtual) and real active window stay identical.
- `ukey.py type "Hello 123!"` after focusing the entry and clicking the button writes exactly `Hello 123!` to `result.txt`; a `ukey.py leftctrl-a` combo works; no real keyboard layout/input change occurred (`busctl --user get-property org.kde.keyboard /Layouts org.kde.KeyboardLayouts GetLayout` before/after if available).
- `ax.py apps`/`ui.py find` finds the virtual window when AT-SPI exposes it; `zenity --info` or `gtk3-demo` launched inside virtual shows a native Wayland window in a virtual screenshot (if GTK selects Wayland; otherwise record XWayland result).
- If Wine is available, run an isolated scratch prefix under `/tmp/opencode/$SMOKE/wineprefix` (`WINEPREFIX=... vsession.py run --session "$SMOKE" -- wine notepad` or a simple wine app with timeout) and verify it appears only in the virtual screenshot, not on the real desktop; skip with a recorded reason only if Wine prefix startup is unavailable.

- [ ] **Step 4: Verify concurrent sessions and failure/stale safety**

Start a second session `SMOKE2=${SMOKE}-b` with a different size and a distinct test window; verify screenshots/window lists of both sessions are isolated and neither appears on the real desktop. Stop both with `vsession.py stop --session ...`; confirm result lines, state dirs removed, `.locks` remains, no `kwin_wayland`/private dbus/owned app processes remain (`ps`/`pgrep` filtered to your state dir/session), real pointer/active window unchanged. Also run a tampered/stale state check in a temp session root (not the real one) or unit-equivalent command to confirm auto mode fails closed rather than touching the real desktop, and clean it via `stop`.

- [ ] **Step 5: Run canonical full checks and report**

Run: `python3 scripts/check.py --build` and `python3 scripts/check.py --gui` (when GUI environment is available).
Expected: `build=OK`, all unit tests `OK`, `ascii_scan=OK`, `diff_check=OK`, `gui_doctor=OK`, `SUMMARY ... fail=0`, `check=PASS`.
Restore/clean scratch state: no leftover test windows, virtual processes, sockets or logs outside `/tmp/opencode`; leave real pointer/layout unchanged. Commit any scoped fix + regression test if live verification uncovered a defect; otherwise no source commit is needed for this task.
