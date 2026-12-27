# Virtual sessions for agents design

## Intent

Agents currently work on the user's real KDE Plasma Wayland desktop. Every
screenshot, window, click, key press and overlay is therefore visible to and
can interfere with the user's own work: the shared pointer moves, keyboard
input goes to the focused real window, and agent windows cover the user's
desktop.

The goal is a per-agent headless KDE KWin virtual session. The agent launches
and controls its own GUI applications there with the existing helpers, while
the user's real pointer, keyboard, focus, clipboard, windows, audio and
notifications stay untouched. A plain KWin virtual session with XWayland,
private D-Bus, private accessibility bus and private XDG state is enough for
this first version; a full Plasma shell, panels, tray and portals are not
required.

## Goals

- Give each OpenCode session (`OPENCODE_SESSION_ID`, fallback
  `default-session`) an isolated headless virtual display owned by that
  session. Multiple agent sessions can run at the same time without seeing or
  affecting each other.
- Reuse the existing toolkit with minimal changes: `ui.py`, `shot.py`,
  `look.py`, `cursorctl.py`, `kwinpointer` pointer actions, `ax.py`,
  `ocr.py`, `doctor.py`, `xwin` and Wine/Proton applications must work inside
  the virtual session.
- No window, overlay, pointer movement, keyboard event, focus change,
  clipboard change, sound or notification from the virtual session may appear
  or take effect in the user's real session.
- Keyboard input inside a virtual session must go through KWin fake-input on
  that virtual display, never through global `/dev/uinput` or the user's real
  `org.kde.keyboard` layout service.
- Make virtual targeting the default for agent-launched GUI work. Existing
  commands automatically use the current session's running virtual session;
  the real desktop is an explicit opt-in with `COMPUTER_USE_TARGET=real`.
- Provide a deterministic lifecycle manager that is idempotent, serializes
  concurrent commands, verifies process ownership before stopping anything,
  and cleans up its own processes and sockets on failure. Every process
  launched inside a virtual session carries the session marker so `stop` can
  terminate infrastructure, auto-started helpers and agent applications
  without touching unrelated processes.
- Keep the real-session behavior unchanged when no virtual session is in use
  and preserve existing CLI output contracts.
- Update agent instructions, the operational playbook and artifact docs so a
  fresh agent knows when and how to use a virtual session.
- Verify with unit tests, harness checks and a live GUI smoke test that the
  real desktop stays untouched.

## Non-goals and anti-goals

- Not a security sandbox. A virtual session has the same user id, home
  directory, filesystem, network and process rights. It isolates display,
  input and session services, not data or privileges.
- No full Plasma desktop in v1: no panel, system tray, kded services, portals,
  notifications or phone integration. Applications that require a portal file
  dialog or tray may not behave fully; add those only after a concrete need.
- No multi-monitor or multi-output layout, no remote streaming, no live
  preview window on the user's desktop, and no browser/client UI.
- No moving or cloning the user's existing windows into the virtual session.
- No clipboard, audio or notification sharing between the real session, the
  virtual session and other virtual sessions. With a private runtime
  directory, PipeWire/Pulse and session-bus notifications are naturally
  disconnected; this is expected v1 behavior.
- No automatic fallback from a broken or stale virtual session to the real
  pointer/keyboard/display. A stale session state is an error, never a silent
  switch to the user's desktop.
- No automatic start of a virtual session from plain `ui.py shot` or other
  helpers. Agents start or ensure the session explicitly so a read-only look
  at the user's screen is never confused with an empty virtual desktop.
- No changes to existing overlay dynamics, glide, highlight visuals,
  `--x11-silent`, or real-session pointer behavior beyond target resolution.
- Do not start Steam or touch real game files, appmanifests, Lutris configs
  or real profiles; the existing isolated Wine/Proton prefix rule stays.

## Constraints

- Target environment is KDE Plasma 6.8.4 with KWin Wayland and XWayland;
  `kwin_wayland --virtual` is available on this host.
- Tracked files stay English and ASCII only; no emoji, em dashes or en dashes.
- Scratch and runtime state live under `/tmp/opencode/computer-use/`; do not
  commit generated binaries, logs, screenshots or session state.
- Never touch another session's runtime sockets, state directories or
  processes. Never kill a process unless its user id, start time and command
  ownership were verified from this session's metadata.
- The existing `python3 scripts/check.py` gates, including ASCII scan and
  `git diff --check`, must pass. Native helper changes require
  `python3 scripts/check.py --build`.
- No personal absolute paths, secrets or credentials in tracked files.

## Approaches

1. Headless KWin with `kwin_wayland --virtual` (chosen). One isolated KWin
   instance per agent session, with its own Wayland socket, XWayland display,
   private runtime directory, private D-Bus, private accessibility bus and
   private XDG state. Existing ScreenShot2, fake-input, layer-shell and
   XWayland paths work against the virtual compositor, and the agent never
   needs a window on the real desktop. The main work is lifecycle management,
   environment routing, an isolated keyboard transport and verification.
2. Nested windowed KWin on the user's desktop. It reuses the same code paths,
   but creates a visible window, consumes focus and leaves input routing
   dependent on the host compositor. It directly violates the non-interference
   goal and was rejected.
3. Xvfb plus a lightweight X11 window manager. It is easy to run headless, but
   loses Wayland-native windows, KWin fake-input, ScreenShot2 and layer-shell.
   It would diverge from the real target environment and make Wayland apps and
   the overlay behave differently; rejected.
4. Sway or Weston headless. It is lightweight and isolated, but requires new
   screenshot (wlr-screencopy), virtual input and overlay implementations, and
   does not provide KWin ScreenShot2/fake-input. That is a broad rewrite with
   different behavior from the real desktop; rejected.

The chosen approach keeps the same compositor and protocols as the real
target while being fully headless.

## Design

### Session manager

Add `skill/scripts/vsession.py`, a standard-library Python CLI that manages
one headless virtual session per agent session.

Commands:

- `vsession.py start [--session ID] [--width W] [--height H]` starts a fresh
  session or reuses a live session for the same id. Width and height default
  to 1920x1080 and are validated to a sane positive range (at least 320x240,
  at most 7680x4320). If a live session exists, it is reused; explicit
  dimensions apply only to a fresh start. Stale metadata is cleaned before a
  fresh start.
- `vsession.py status [--session ID]` prints a compact status and exits 0
  only when the session is live, 1 when absent or stale.
- `vsession.py list` lists known session state directories with session id,
  liveness, size and state path.
- `vsession.py env [--session ID] [--json]` prints the session's environment
  as shell-export lines (default) or JSON. It fails when the session is not
  live.
- `vsession.py run [--session ID] -- COMMAND [ARGS...]` executes a command
  with the virtual session environment and returns its natural exit status.
  It requires a live session; it does not auto-start one.
- `vsession.py stop [--session ID]` stops the session's owned processes,
  removes its runtime files and state directory, and is idempotent when the
  session is absent.

Session identity resolves from `--session`, then `OPENCODE_SESSION_ID`, then
`default-session`, matching the existing overlay/session convention. State
lives under `/tmp/opencode/computer-use/vsessions/<safe>-<digest8>/`, using
the same sanitization and 8-hex sha256 digest style as cursor sockets. The
directory is mode 0700. Lock files live separately in
`/tmp/opencode/computer-use/vsessions/.locks/<safe>-<digest8>.lock` so
deleting a session directory never unlinks an active lock. The directory
contains:

- `session.json`: version, session id, dimensions, created timestamp, state
  (`running`, `starting` or `failed`), owned process records (pid, `/proc`
  start time, command marker), paths and readiness summary.
- `env.json`: authoritative session environment values for display, runtime
  and D-Bus keys, mode 0600.
- `run/`: actual private runtime directory, containing the Wayland socket and
  private D-Bus socket. The exported `XDG_RUNTIME_DIR` is a short
  `/tmp/opencode/v<digest8>` symlink to this directory so Wayland, KWin
  Xwayland EIS, AT-SPI and overlay socket paths stay within the Unix socket
  path limit.
- `config/`, `cache/`, `state/`, `data/`: private XDG directories for KWin and
  virtual-session applications.
- `logs/`: KWin, private bus and accessibility-bus logs.
- `lock`: advisory lock serializing start/status/stop for this session.

All short manager metadata operations (`start`, `stop`, `status`, `env`
resolution) take the per-session lock so concurrent starts or stops do not
race. `run` takes the lock only long enough to read and verify the session
state, then executes the child without holding the lock for the child's
lifetime. A long-running `vsession.py run` command therefore does not block
`status` or `stop`; `stop` is allowed while such a command is active and
terminates the owned processes as described below.

### Starting a session

1. Validate arguments and acquire the per-session lock.
2. If metadata exists and the recorded compositor/process ownership still
   verifies live and ready, reuse and report the existing session. If state
   is stale or dead, remove only this state directory and its owned runtime
   files, then continue.
3. Create fresh private directories and start a private D-Bus session daemon
   with its socket inside `run/`. Export its address to all child processes.
   Launch it in its own process session and record pid, start time and
   command marker.
4. Launch `kwin_wayland --virtual --xwayland --no-lockscreen --socket
   wayland-0 --width W --height H` in its own process session, with private
   `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME`,
   `XDG_DATA_HOME`, private `DBUS_SESSION_BUS_ADDRESS`,
   `XDG_CURRENT_DESKTOP=KDE` and `XDG_SESSION_TYPE=wayland`. Keep the user's
   `HOME`, `PATH` and unrelated environment. Redirect output to
   `logs/kwin.log` and record pid, start time and command marker.
5. Pass a small internal bootstrap command to KWin as its startup
   application. KWin starts it with the real Wayland/XWayland environment;
   the bootstrap atomically writes `WAYLAND_DISPLAY`, `DISPLAY` and
   `XAUTHORITY` (and any other display keys KWin provides) to `env.json` with
   mode 0600, then exits. This avoids guessing XWayland display numbers or
   Xauthority paths. Merge known launcher values (runtime, bus, XDG dirs,
   desktop, target marker) into the same file.
6. Start or activate a private accessibility bus in the private environment
   (for example through the standard AT-SPI bus launcher on the private
   session bus) so `ax.py` sees only virtual-session applications. Record its
   address in `env.json` if the environment requires it.
7. Wait for readiness with a bounded timeout (about 15 seconds), checking all
   of: bootstrap env file written; Wayland socket exists; `wayland-info` on
   the private display reports `org_kde_kwin_fake_input` and
   `zwlr_layer_shell_v1`; an X11 client can connect to the captured `DISPLAY`;
   `wayland-info`/`gdbus` shows `org.kde.KWin` ScreenShot2 and its `Version`
   call succeeds; an actual ScreenShot2 capture succeeds once; the private
   AT-SPI bus is reachable from `ax.py`; and a private `/dev/uinput`-free
   keyboard path is available. On timeout or failure, terminate only the
   processes this start launched, write `session.json` with state `failed`
   (never `running`), keep logs for diagnosis, print the log path and exit
   nonzero.
8. Write final `session.json` as `running` and print concise result lines
   including session id, dimensions, Wayland/X11 identifiers, state directory
   and pids.

Every process launched inside the session, including private daemons, KWin,
the overlay daemon, helpers and applications launched via `vsession.py run` or
an exported `vsession.py env` shell, inherits the exact marker
`COMPUTER_USE_VIRTUAL_SESSION=<session id>` in its environment.

The virtual session has no Plasma shell or portals. System `/usr/share`
resources remain available, while user XDG config/cache/state/data are
private to the session so KWin and agent apps do not rewrite the user's
profiles. The user's home directory and filesystem are intentionally shared;
this is not a sandbox.

### Stopping and ownership safety

`stop` acquires the lock and defines owned processes as: the recorded KWin,
private D-Bus and accessibility-bus processes, plus any same-uid process
whose `/proc/<pid>/environ` contains the exact marker token
`COMPUTER_USE_VIRTUAL_SESSION=<this session id>`. The marker captures
applications launched through `vsession.py run`, exported-environment shells,
the auto-started cursor daemon and daemonized children. `stop` excludes
itself and other manager calls, verifies every candidate's uid and marker (and
pid start time/command for recorded infrastructure), then sends graceful
termination to the compositor and owned processes, waits briefly, and
escalates only still-verified owned processes. Never signal a pid whose
ownership no longer matches. Processes that deliberately clear the marker are
not tracked after they detach; closing the compositor still ends normal GUI
applications. Remove sockets and pid files, and delete the session directory
on clean stop. Errors leave logs and diagnostics in place and report them.
Stopping one session never touches another session's directory, sockets or
processes.

### Environment resolution and targeting

Extend `skill/scripts/session_env.py` with virtual-session discovery while
keeping `session_environ()` for the real plasmashell lookup.

- `virtual_session_state(session)` resolves the session's state directory and
  returns parsed metadata plus environment only when the session directory
  exists, metadata is present, ownership/liveness verifies, and `env.json` is
  valid. A present directory whose metadata says it was started but whose
  processes are dead is reported as stale, not as absent.
- `ensure_session_env()` resolves the active target before real plasmashell
  lookup. Precedence is: explicit `COMPUTER_USE_TARGET`, then session marker
  `COMPUTER_USE_VIRTUAL_SESSION=<id>` (set by `vsession.py run`/`env`), then
  auto discovery of a virtual session for the current session, then the
  existing real-desktop behavior.
  - `COMPUTER_USE_TARGET=real` always wins, including inside a shell exported
    by `vsession.py env`/`run`. It ignores the virtual marker and replaces
    (not just setdefault-fills) all session-injected display, runtime, D-Bus
    and private XDG values with the real desktop values discovered from
    plasmashell, removing the virtual marker and private XDG overrides so
    real-mode scripts never keep virtual sockets. It then uses the existing
    setdefault plasmashell behavior for any still-missing real values.
    `vsession.py run` unsets an inherited `COMPUTER_USE_TARGET` for its child
    so a virtual session shell cannot be accidentally escaped by the caller's
    outer environment; a command can still opt into the real desktop
    explicitly with `env COMPUTER_USE_TARGET=real ...`.
  - `COMPUTER_USE_TARGET=virtual` requires a live virtual session for the
    current session (or the marker id) and fails with a clear error otherwise.
  - `COMPUTER_USE_TARGET=auto` (default) uses a live virtual session when one
    exists for the current session or the marker. When it does, its
    display/session keys are written into the process environment even if the
    agent shell already inherited real `WAYLAND_DISPLAY`, `DISPLAY` or runtime
    values, because those inherited values are the normal OpenCode shell
    state. If the session state exists but is stale, dead or failed, fail
    clearly instead of falling back to the real desktop. If no session state
    exists, keep the current real-desktop behavior.
  - Invalid `COMPUTER_USE_TARGET` values fail clearly.
- Virtual environment keys include `WAYLAND_DISPLAY`, `DISPLAY`,
  `XAUTHORITY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`,
  `AT_SPI_BUS_ADDRESS` when applicable, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`,
  `XDG_STATE_HOME`, `XDG_DATA_HOME`, `XDG_CURRENT_DESKTOP`,
  `XDG_SESSION_TYPE` and `COMPUTER_USE_VIRTUAL_SESSION`.
- `COMPUTER_USE_TARGET=real` is the single documented way to address the
  user's real desktop from an agent shell. Existing real-mode behavior and
  explicit-value-wins semantics of `session_environ()` remain unchanged.

All Python entry points already call `ensure_session_env()` early. Children
spawned by them (`kwinpointer`, `xwin`, `cursorctl.py`, daemon, `ukey.py`,
`ax.py`) inherit the resolved environment. `vsession.py run` provides the
same environment to arbitrarily launched GUI applications and shells.

State namespacing: `ui.py`, `shot.py` and `ocr.py` store click/shot state under
`/tmp/opencode/computer-use/`. To prevent virtual and real click state from
being confused in the same OpenCode session, add one shared state-key helper
used by all three: real mode keeps today's session-id hash and filenames
unchanged; virtual mode keys by both session id and virtual session id (for
example session id plus a virtual marker/id before hashing). Screenshot and
state files for virtual sessions therefore do not overwrite real-session
state, and OCR/`ui.py` read the same namespaced state.

### Keyboard input inside virtual sessions

`ukey.py` currently opens `/dev/uinput`, which injects into the real input
stack and would affect the user's desktop. In virtual mode (`ukey.py` calls
`ensure_session_env()` and sees the virtual marker plus virtual
`WAYLAND_DISPLAY`):

- Never open `/dev/uinput` and never call the real `org.kde.keyboard` D-Bus
  layout service.
- Reuse the existing key name, combo and US-ASCII text mapping in `ukey.py`
  and send key down/up events through `org_kde_kwin_fake_input` keyboard
  requests on the virtual Wayland display.
- Extend the existing compiled Wayland helper (or add one small helper built
  by `skill/scripts/build.sh`) with a batch keyboard transport so a combo or
  a whole `type` call uses one Wayland connection and one authentication
  roundtrip rather than one process per character. Pointer commands in
  `kwinpointer` remain unchanged and backward compatible.
- The virtual KWin keyboard layout is US (configure it in the private KWin
  config if the default is not US). Since this is the virtual compositor's
  layout, `type` does not inspect or switch the user's layout. Existing
  `--no-layout-switch` and `--restore-layout` flags remain accepted; output
  reports the virtual US layout and `restored=false` without touching real
  settings.
- Failure to connect or authenticate the fake-input keyboard is a normal
  `ukey.py` error; there is no fallback to `/dev/uinput` in virtual mode.

Existing real-mode `ukey.py` behavior and tests stay unchanged.

### Pointer, screenshots, overlay, accessibility and Wine

- Pointer actions reuse `kwinpointer` on the virtual `WAYLAND_DISPLAY`; KWin
  fake-input pointer events move and click only the virtual compositor's
  pointer. The user's real pointer is untouched.
- `shot.py` and `look.py` reuse ScreenShot2 on the private session bus and the
  session cursor daemon; the daemon uses the private Wayland display and
  runtime socket directory, so its layer-shell overlay and highlight surfaces
  exist only inside the virtual session. They never appear on the real
  desktop or in the user's desktop screenshots. Capture commands and output
  formats stay the same.
- `ui.py` click, scroll, drag, move, find and highlight flows work against the
  virtual session through the resolved environment and namespaced state.
- `ax.py` connects to the private AT-SPI bus and sees only virtual-session
  applications. `xwin` and `ui.py windows/active` use the virtual XWayland
  `DISPLAY` and see only virtual X11 windows.
- Wine/Proton applications run inside the virtual session via `vsession.py
  run -- env WINEPREFIX=... wine ...` or Proton with a scratch prefix under
  `/tmp/opencode/`; they use the virtual XWayland/Wayland display and cannot
  pop windows onto the user's desktop. The existing no-Steam and no-real-game
  rules remain.
- `doctor.py` continues to run with resolved environment, reports when it is
  targeting a virtual session, and validates the same capabilities inside it.
  Readiness checks in `vsession.py` may share small helpers but must not
  weaken real-session doctor checks.

### Agent workflow and documentation

Update `AGENTS.md`, `skill/SKILL.md`, `README.md` and `docs/README.md`:

- State the default rule: before launching its own GUI application or doing
  an interactive GUI task, an agent starts or verifies its virtual session for
  the current OpenCode session and launches GUI programs with `vsession.py
  run -- ...`. Kit commands then target that session automatically.
- Touch the user's real desktop only when the user explicitly asks about
  their screen, their already-running window or another real-session action;
  use `COMPUTER_USE_TARGET=real` for that command. Never move the real pointer
  or type into real windows by accident.
- Document lifecycle commands, the state/log locations, the no-auto-start
  rule, `COMPUTER_USE_TARGET` values, keyboard US-layout behavior, missing
  audio/clipboard/portals and the fact that a virtual session is not a
  security sandbox.
- Preserve existing safety warnings, tested-environment notes and real-session
  instructions.
- Add the new runtime helper to the artifact architecture lists.

### Failure behavior and edge cases

- Missing binaries (`kwin_wayland`, `dbus-daemon`, `wayland-info`, `gdbus`,
  AT-SPI launcher, helper): start fails with a clear missing-capability error
  and no running state.
- KWin exits early, XWayland does not come up, screenshot fails, or readiness
  times out: stop launched processes, retain logs and report them.
- Stale state directory, dead pid, reused pid or mismatched command: treated
  as stale; cleanup only removes this session's own directory/files after
  ownership checks, never signals unrelated processes.
- A failed or interrupted `start` leaves `session.json` with state `failed`
  and diagnostic logs. Auto mode treats any existing non-live state directory
  for the current session as stale/failed and fails clearly (fail closed)
  rather than falling back to the real desktop; the error names the log path.
  `start` clears failed state for this session and retries; `stop` removes it.
- Two agents start concurrently: separate state dirs and private buses/displays
  run independently. Same-session concurrent manager calls serialize on lock;
  `start` is idempotent.
- An action run while the virtual session dies fails on the dead socket/bus;
  auto mode must not silently retarget the real desktop while stale state
  exists.
- Explicit `stop` is the only normal cleanup trigger in v1; there is no
  background reaper or OpenCode session-end hook. Agent documentation requires
  stopping scratch sessions when finished, `list` helps find leftovers, and
  the next `start` cleans stale state for that session. Explicit `stop`
  removes the session directory so a later auto-mode command without a
  running session follows the documented no-session behavior.

## Verification

- Unit tests: session key/path generation, metadata/env parsing and stale
  detection, target precedence (`auto`, `real`, `virtual`, marker, invalid),
  state namespacing, manager argument validation and idempotency, fake process
  command construction, pid/start-time ownership checks, cleanup of only owned
  paths/processes, keyboard transport selection and no `/dev/uinput` in virtual
  mode, C helper keyboard protocol tests where practical.
- Extend `tests/test_session_env.py`, `tests/test_ukey.py`, `tests/test_ui.py`,
  `tests/test_shot.py`/OCR state tests as needed, and add
  `tests/test_vsession.py`. Update `tests/test_harness.py` expectations for
  docs/artifacts if applicable.
- Live smoke on this KDE Plasma 6.8.4 session: start a virtual session; verify
  no new real window and the real pointer/active window stay unchanged; run a
  test X11 window and a native Wayland window if available inside the session;
  exercise `ui.py shot`, click, scroll, drag, move, `ukey.py type` and combo,
  `ax.py`/`ui.py find`, highlight, `shot.py`/`look.py`, and `xwin`; verify the
  virtual screenshot reflects actions and the real desktop does not. Run two
  virtual sessions concurrently to verify isolation. Test a scratch Wine
  prefix if Wine is available. Verify `COMPUTER_USE_TARGET=real` still reaches
  the real desktop when explicitly requested. Stop sessions and confirm no
  owned processes, sockets or state remain, while the real session is
  unaffected.
- Run `python3 scripts/check.py --build` and, when the GUI environment is
  available, `python3 scripts/check.py --gui`; report exact result lines.
