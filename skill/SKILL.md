---
name: computer-use
description: Use when a task needs a Linux desktop GUI with no usable CLI or API: inspect or screenshot an app window, click controls, type text, operate dialogs, or work inside Wine/Proton apps such as Mod Organizer 2 on KDE Plasma Wayland and Xwayland.
---

# Computer use on Linux (KDE Wayland, Xwayland, Wine)

Use an application CLI, config file or API first. Use GUI control only for what
those cannot reach. This skill records practices proven on this machine.

## Virtual sessions (default for agent-launched GUI work)

Each OpenCode session can own a headless KWin virtual session. Virtual
sessions are the default for GUI tasks where the agent launches its own apps
or tests: before the first GUI action, start or verify the current session's
virtual session, launch the app with `vsession.py run -- ...`, and use
`ui.py`, `shot.py`, `ax.py`, `ukey.py` and the other helpers normally. They
auto-target the current session's live virtual session. Stop scratch sessions
when the task is finished.

Use the user's real desktop only when the user explicitly asks about their
screen, an already-running real window or another real-session action. Add
`COMPUTER_USE_TARGET=real` to that command (for example
`COMPUTER_USE_TARGET=real ui.py shot`). Never move the real pointer or type
into real windows by default.

`vsession.py` lives in `scripts/`. `start`, `status`, `env`, `run` and `stop`
accept `--session ID` (default `OPENCODE_SESSION_ID`, then `default-session`);
`list` takes no options. `start` also accepts `--width`/`--height` (default
1920x1080, range 320..7680 by 240..4320):

```
vsession.py start              # idempotent; reuses a live session (reused=1)
vsession.py status             # exit 0 only when live, 1 when not live (absent/stale/failed/starting/corrupt)
vsession.py list               # known sessions; only to find own leftovers
vsession.py env                # live session only; shell export lines
vsession.py env --json
vsession.py run -- APP [ARGS]  # live session only; returns child exit status
vsession.py stop               # idempotent; stops owned processes, removes state
```

`start` prints `vsession=started|running session=... size=... wayland=...
display=... pid=... state_dir=...` (plus `reused=1` when reusing a live
session). `status` prints `vsession=<session> state=<status> state_dir=...
pid=... wayland=... display=...` (exit 0 only when `state=running`, 1 when
not running: `absent`, `stale`, `failed`, `starting` or `corrupt`); `list`
prints one `session=... state=... size=... state_dir=...` line per known
session. Session state lives under
`/tmp/opencode/computer-use/vsessions/<safe>-<digest8>/` (mode 0700) with
`session.json`, `env.json` (mode 0600), private `run/`, `config/`, `cache/`,
`state/`, `data/` and `logs/` (for example `logs/kwin.log`). The exported
`XDG_RUNTIME_DIR` is a short `/tmp/opencode/v<digest8>` symlink to the
session's `run/` directory so Wayland, KWin, AT-SPI and overlay socket paths
stay within the Unix socket path limit. Per-session locks live separately under
`.locks/` so concurrent manager calls serialize without deleting an active
lock.

Rules:

- No automatic start. `ui.py shot`, `shot.py`, `ukey.py` and the other helpers
  never start a virtual session for you; with no session state they keep the
  documented real-desktop behavior. Starting or reusing a session is an
  explicit step.
- Fail closed. If the current session's virtual state is stale, dead, failed
  or corrupt, helpers report a clear error naming the state/log paths instead
  of falling back to the real desktop or real pointer/keyboard. `start`
  cleans stale/failed state for that session and retries; `stop` removes it.
- Ownership and cleanup. `stop` only stops this session's recorded processes
  and same-UID processes carrying the exact
  `COMPUTER_USE_VIRTUAL_SESSION=<session id>` marker, verifying ownership
  before signalling. Every process launched via `vsession.py run` (and an
  exported `vsession.py env` shell) inherits that marker. Do not stop another
  session; `list` only helps find your own leftovers. Explicit `stop` is the
  only normal cleanup trigger in v1 (no background reaper); stop scratch
  sessions yourself.
- Target precedence. `COMPUTER_USE_TARGET` accepts `real`, `virtual` or
  `auto` (default). `real` always wins, including inside a `vsession.py
  env`/`run` shell, and replaces injected virtual display/session/private XDG
  values with the real desktop values and removes the marker. `virtual`
  requires a live virtual session for the current session or marker. `auto`
  uses a live virtual session for the current session or marker when present;
  existing state that is stale/dead/failed fails closed. With no session state
  it keeps the documented real-desktop behavior. Invalid values fail clearly.
  `vsession.py run` unsets an inherited `COMPUTER_USE_TARGET` for its child;
  opt into the real desktop per command with `env COMPUTER_USE_TARGET=real ...`.
- Bare KWin scope. A virtual session runs only headless
  `kwin_wayland --virtual --xwayland` with private runtime, D-Bus, AT-SPI and
  XDG config/cache/state/data directories. There is no Plasma shell, panel,
  system tray, kded services, portals, notifications or phone integration,
  and no clipboard, audio or notification sharing with the real desktop or
  other virtual sessions. Apps that need a portal file dialog or tray may not
  behave fully. The user's home directory and filesystem are shared: a virtual
  session isolates display, input and session services, not data or
  privileges, so it is not a security sandbox. The isolated Wine/Proton
  prefix rule under `/tmp/opencode/` and the no-Steam/no-real-game rules are
  unchanged.
- Display helpers. `ui.py`, `shot.py`/`look.py`, `cursorctl.py`, `kwinpointer`,
  `xwin`, `ax.py`, `ocr.py` and `doctor.py` use the resolved virtual display,
  private bus and private AT-SPI bus, so screenshots, pointer moves, overlays
  and accessibility trees exist only inside the virtual session; the real
  pointer, windows, clipboard and desktop stay untouched.
- Keyboard transport. In a virtual session `ukey.py` sends keys through
  `kwinpointer keys` using `org_kde_kwin_fake_input` on the virtual display.
  It never opens `/dev/uinput` and never calls the real `org.kde.keyboard`
  layout service. The virtual KWin layout is US; `ukey.py type` reports
  `layout=us restored=False` and accepts `--no-layout-switch` and
  `--restore-layout` without touching real settings. Non-ASCII text is still
  rejected. A keyboard connection failure is a normal error with no fallback
  to `/dev/uinput` or the real layout service.
- State namespacing. `ui.py`, `shot.py` and `ocr.py` keep real-session state
  filenames unchanged without a virtual marker; in a virtual session they key
  click/screenshot/OCR state and element map artifacts by both session id
  and the virtual marker id so virtual and real state never overwrite each
  other.

## Primary workflow: ui.py (least actions and vision)

`scripts/ui.py` is the primary entry point. It keeps per-session state in
`/tmp/opencode/computer-use/last-ui-<hash>.json` and maps image pixels to root
coordinates, so the model does not do coordinate math.

Minimal loop:

```
ui.py shot                       # active X11 window, else full desktop
# Read the printed path with the read tool
ui.py click-pixel PX PY          # maps view pixel, clicks, captures diff
# Read the diff path only if it changed; or pass --no-shot to skip capture
```

Post-click diffs are verification-only. `ui.py` prints
`click-state=unchanged` and keeps the saved state from the last explicit
`ui.py shot` (or new-window capture), so later `click-pixel` calls still map
against that explicit shot. Run `ui.py shot` again to click from a new view.
The same stable-state rule applies to default post-shots after scroll, drag and
move.

- `ui.py shot [--window XID] [--full] [--max-width W] [--out PATH]` prints
  look-style metadata (`path=... root=... crop=... view=... scale=...
mapping=... source=window|desktop xid=...`). By default it captures the
  active real mapped X11 window when sane; otherwise it captures the full
  desktop through KWin ScreenShot2 (never Spectacle).
- `ui.py click-pixel PX PY [--button left|right|middle] [--double]
[--x11-silent] [--no-shot] [--shot]` reads the last shot state and clicks
  the mapped root point with the real shared pointer by default. When the
  indicator daemon reports a known positioned start (`state` has
  `positioned=1`, set after its first move), the shared-pointer path first
  glides the real pointer and indicator smoothly to the target with an
  adaptive quick duration (120 to 260 ms, snapping for tiny distances or when
  no start position is known, including a fresh unpositioned daemon at its
  hidden fallback point), using `kwinpointer move-path ... --ready` and a
  direct daemon-socket `move` for the full duration so the smoothstep motion
  and fading trail stay synchronized. The glide starts from the daemon's last
  known indicator/pointer point and can jump if the real pointer moved outside
  `ui.py` actions or after overlay-only paths such as `find` or `--x11-silent`
  clicks; use `move-at`/`move-pixel ... --ms 0` for a direct snap when a clean
  start is needed. A failed or timed-out glide cleans up and falls back to an
  instant pointer move plus the action, with a warning on stderr; if
  `kwinpointer` fails, times out or is interrupted after the daemon move was
  sent, cleanup sends best-effort `move-cancel` so the indicator stops at its
  current animated point instead of continuing while the pointer stopped.
  `kwinpointer` then sends the click or double click (button codes
  272/273/274), and the overlay plays a button-specific pulse at the point
  (left uses the session color, right is warm amber, middle is cyan). The
  pointer is left at the target; the overlay is not hidden and the pointer is
  not restored. The model-facing command and output stay unchanged; the glide
  is internal user-facing feedback. `--x11-silent` selects the optional X11 path
  instead: for a window source it sends `xwin click` to that window at mapped
  local coordinates; for a desktop source it hit-tests the topmost visible
  X11 InputOutput window under the mapped root point (filtering tiny/helper
  windows and `xwaylandvideobridge`/recording bridge) and uses `xwin click`
  when one is found, falling back to the shared pointer when no X11 window is
  hit. The overlay indicator is an action indicator only, never a second
  cursor, and marks the action point; there is no manual indicator movement
  command. With a window source, the default shared-pointer
  path clicks the mapped root coordinates, which hits the topmost content
  there; keep the target window topmost and take a fresh `ui.py shot`, or use
  `--x11-silent` to target an X11 window directly.
- Default post-click capture uses the compatible `look.py changed` wrapper
  (backed by `shot.py`) for the window or desktop (`--no-shot` disables it).
  The diff output is verification-only: it prints `click-state=unchanged` and
  does not replace the saved shot state used by `click-pixel`. If a new real
  X11 active window appeared, it captures that window via the `look.py window`
  wrapper and prints `new-window ...`; if the captured window closed, it takes
  a fresh desktop capture instead of following an unrelated active window.
  State is updated to the new context.
- `ui.py click-at X Y [same click options]` clicks root coordinates with the
  same shared-pointer default, optional `--x11-silent` hit-test path and
  default post-shot.
- `ui.py map [--app NAME] [--limit N] [--cv-max N] [--no-ocr] [--no-ax]
  [--no-cv] [--out PATH] [--json]` builds an element map from the last
  `ui.py shot` state without taking a screenshot or modifying the state file.
  It combines actionable AT-SPI elements (`ax`), OCR text lines (`ocr`) and
  simple Pillow CV regions (`cv`), merges and numbers them in reading order,
  and writes the annotated PNG and the map JSON under
  `/tmp/opencode/computer-use/maps/` (`map-<hash>.png` and
  `last-map-<hash>.json`; `--out PATH` overrides only the PNG path, so the
  `maps/` subdirectory keeps `ocr.py`'s newest-image fallback away from the
  annotated overlay). It prints a summary line (`overlay=... map=...
  elements=N truncated=N ax=... ax_skipped=N ax_unlocated=N ocr=... cv=...`),
  numbered element lines
  (`[i] src=... kind=... label="..." px=...,... root=...,... box=...,...`)
  and the `mapping=...` line; `--json` prints the map document instead.
  `--limit` defaults to 60 and `--cv-max` to 20. A disabled source shows `off`
  and a source that fails or times out shows `unavailable` with a warning on
  stderr while the remaining sources continue. After `ui.py shot`, run
  `ui.py map`, read the annotated PNG plus the numbered table, and act with
  `ui.py click-map N` or `ui.py click-pixel PX PY`.
- `ui.py click-map N [--button left|right|middle] [--double] [--no-shot]
  [--shot]` clicks the center of element N from the last map through the
  normal `click-pixel` pointer, mapping, indicator and post-shot pipeline. It
  refuses missing or stale maps and out-of-range N with a `UIError` asking to
  rerun `ui.py map`; run `ui.py map` again after any new `ui.py shot`.
- `ui.py scroll-pixel PX PY --dy N [--dx N] [--no-shot] [--shot]` and
  `ui.py scroll-at X Y --dy N [--dx N] [--no-shot] [--shot]` send wheel
  notches at mapped pixels or root coordinates. At least one of `--dy`/`--dx`
  must be nonzero; positive `dy` scrolls down, positive `dx` scrolls right,
  negative values scroll up/left (for example `scroll-pixel 300 200 --dy 3`,
  `scroll-at 900 500 --dy -2 --dx 0`). They always use the real shared
  pointer. Like clicks, shared-pointer scrolls first glide the pointer and
  indicator smoothly to the target when the daemon reports a known positioned
  start (adaptive 120 to 260 ms; snap when the distance is tiny or no known
  positioned state is available, including a fresh daemon), using the same
  last-known-point caveat and best-effort `move-cancel` cleanup, with an
  instant move fallback if the glide fails, then `kwinpointer scroll` at the
  target and directional scroll chevrons on the indicator. No pointer restore
  or overlay hide/show happens. Default
  post-shot is the stable-state flow; `--no-shot` skips it. Output prints
  method, root point, deltas and `pointer_left=x,y`.
- `ui.py drag-pixel SX SY EX EY [--ms N] [--no-shot] [--shot]` and
  `ui.py drag-at X1 Y1 X2 Y2 [--ms N] [--no-shot] [--shot]` perform a
  left-button drag between mapped pixels or root coordinates using smooth
  absolute pointer motion (default 350 ms; `--ms` must be between 0 and
  600000 inclusive). They use the same real shared-pointer path, leave the
  pointer at the drag end point, and run the default stable-state post-shot
  unless `--no-shot` is passed. The indicator moves to the start in
  the dashed drag state before the background `kwinpointer drag --ready`
  spawns, waits for kwinpointer's readiness line after the button press, then
  follows the end point with a direct daemon-socket smoothstep move for the
  full `--ms` duration while the drag runs, and plays a final pulse after the
  drag process exits cleanly. Spawn failure, process failure or timeout
  cancels the overlay drag state; a failed overlay start never leaves a stuck
  drag indicator, and a failed drag-end cleanup uses best-effort drag-cancel.
  These indicator effects are internal daemon-socket protocol commands; there
  is no manual cursorctl command for them.
  Output prints method, start/end points, duration and `pointer_left=x,y`.
  No pointer restore or overlay hide/show happens.
- `ui.py move-pixel PX PY [--ms N] [--no-shot] [--shot]` and
  `ui.py move-at X Y [--ms N] [--no-shot] [--shot]` move the real shared
  pointer point to point from the mapped or root coordinates to the target
  without clicking (default 350 ms; `--ms` must be between 0 and 600000
  inclusive). When `--ms` is positive and the internal daemon `state` query
  returns a known positioned start (`positioned=1`; a fresh unpositioned
  daemon is `positioned=0` and unknown), they launch `kwinpointer move-path
  SX SY X Y MS --ready` in the background, wait for its readiness line, then
  send the raw daemon-socket `move X Y MS` command directly for the full
  duration so the indicator smoothstep motion and fading trail match the real
  pointer. `--ms 0` or no known daemon state snaps both the pointer and the
  indicator directly to the target (auto-starting the daemon at most once for
  that placement move). Pointer move-path spawn failure, early failure,
  readiness timeout or missing readiness line skips the overlay motion; if
  `kwinpointer` fails, times out or is interrupted after the daemon move was
  sent, best-effort `move-cancel` stops the indicator at its current animated
  point without jumping to the target instead of letting it continue while
  the pointer stopped. An overlay warning is best-effort and never fails a
  pointer move that succeeded. The pointer stays at the endpoint, the default
  stable-state post-shot runs unless `--no-shot` is passed, and output prints
  `move method=shared-pointer start=x,y end=x,y ms=N pointer_left=x,y`.
  No pointer restore or overlay hide/show happens. The same last-known-start
  caveat as automatic glide applies; use `--ms 0` to snap directly to the
  target.
- `ui.py find TEXT [--app NAME] [--role ROLE] [--index N] [--contains]
[--shot]` uses AT-SPI through `ax.py click`, so accessible apps need no
  vision. On success it moves the overlay to the returned extents center when
  valid and prints the result; `--shot` captures changed context. If screen
  extents are invalid (this KDE/Wayland setup often reports 0,0 for AT-SPI
  screen extents), it skips overlay placement but still invokes the action.
- `ui.py highlight-at X Y W H [--padding N] [--grow-ms N] [--hold-ms N]
  [--fade-ms N]` and `ui.py highlight-pixel PX PY PW PH [same options]` draw a
  cursor-driven visual selection rectangle over a root rectangle or a pixel
  box mapped through the last explicit `ui.py shot` state. Use them for a
  "find and highlight" request after locating a target with vision, OCR,
  AT-SPI or `ui.py find`: highlight-pixel uses the image pixel box, while
  highlight-at uses root coordinates. Like a mouse selection, the real
  pointer first glides to the padded top-left corner (adaptive 120 to 260 ms
  move, snapping when the daemon start is unknown or tiny; the daemon may
  auto-start through `cursorctl.py status` for that placement). A motion-only
  `kwinpointer move-path` then sweeps the pointer from top-left to bottom-right
  over the grow duration; at its `ready` line the daemon receives raw
  `highlight` and raw `move` so the growing rectangle, real pointer and
  indicator are synchronized with the same smoothstep curve. The pointer
  remains at the bottom-right; no button, click, drag, scroll or key events
  are emitted, so the target receives only hover/motion events. On move-path
  failure, timeout or interruption, best-effort raw `highlight-cancel` and
  `move-cancel` cleanup runs and the error propagates. Default padding is 6
  px on all sides plus 4 extra px on the right and bottom so it resembles a
  selection dragged slightly past the element; `--padding N` sets the base
  padding (0..1024) and the 4 px right/bottom extension stays. Root x/y are
  clamped to non-negative values and must be at most 1000000; the padded
  width and height must be at most 8192 each. The animation defaults to 500
  ms grow from the top-left, 1200 ms hold with a subtle glow pulse, then 300
  ms fade and surface destroy; grow/hold/fade are non-negative integers up to
  600000 ms. A new highlight replaces the active one, and `hide`/`quit`
  cancel it; idle auto-hide only hides the main indicator and leaves an
  active highlight running. Output is
  `highlight root=x,y,w,h grow_ms=... hold_ms=... fade_ms=...`; failure to
  show the highlight prints an error and exits 1. Screenshots exclude the
  highlight by default, like the main overlay.
- `ui.py windows` lists concise X11 windows plus accessible app names;
  `ui.py active` prints the active real X11 window or `active=none
fallback=desktop`.
- All commands accept `--session ID` (default `OPENCODE_SESSION_ID`).
  Indicator updates talk directly to that session's daemon Unix socket. The
  daemon is auto-started through `cursorctl.py status` only for the placement
  move at the start of an action; effect, drag lifecycle and cleanup commands
  never auto-start a daemon, so a daemon that died mid-action cannot spawn a
  fresh indicator at its fallback point. Write actions never touch another
  session's overlay. Overlay warnings are best-effort and never fail an action
  that already moved the real pointer.
  The visual dynamics are user-facing feedback only: desktop screenshots and
  `capture` still exclude the overlay by default (`--show-overlay` includes
  it). The overlay is an indicator only, never a second cursor: do not move or
  click it manually (and no public CLI command exists for that). Verification
  and demos must exercise `ui.py` real-pointer actions only.

AT-SPI (`ax.py`) limitations: Electron/OpenCode may need accessibility enabled
to expose a useful tree; Wine apps expose no useful AT-SPI here. `ax.py apps`,
`ax.py list [--app NAME] [--role ROLE] [--limit N]`, and `ax.py click TEXT
[--app NAME] [--role ROLE] [--index N] [--contains]` are also usable directly;
ambiguous click matches print candidates and exit nonzero until `--index` is
given.

## Safety and ownership

- Never bypass a tool permission denial through shell, Python, git or another
  tool. Report it and stop that action.
- Virtual sessions are the default for agent-launched GUI work; use
  `COMPUTER_USE_TARGET=real` only when the user explicitly asks about their
  real screen or an already-running real window. Never move the real pointer
  or type into real windows by default, never silently fall back to the real
  desktop from a stale/failed virtual session, and never touch another
  session's virtual state, sockets or processes.
- The desktop belongs to the user. `ui.py` uses the real shared pointer for
  click, scroll, drag and move by default and leaves it at the action endpoint; the
  overlay ownership indicator marks that point without drawing a second
  cursor. The overlay is indicator-only: only `ui.py` real-pointer actions may
  move or trigger it, and manual indicator movement/click is forbidden for
  agents, demos and verification. The visual highlight is a separate
  click-through layer surface with an empty input region synchronized with
  motion-only pointer travel from its top-left to bottom-right; it emits no
  button, click, drag, scroll or key events, leaves the pointer at the
  bottom-right, and `hide`/`quit` cancel it.
  Move the pointer only for the task, never
  race the user's own mouse, and do not click destructive controls without
  approval. No automatic pointer
  or keyboard-layout restore happens; for scratch tests, capture the user's
  original pointer position and layout first and restore them manually during
  cleanup.
- Never start Steam or the real game for a GUI reference task. Use an isolated
  `WINEPREFIX` or `STEAM_COMPAT_DATA_PATH` and scratch paths under
  `/tmp/opencode`.
- Do not edit game files, Steam appmanifests, Lutris configs or real profiles.
  Capture before and after metadata for any real game folder you inspect.
- Close only windows and processes you started. Do not duplicate a running app.
- Look, act, then verify. Capture a screenshot and read it before acting, then
  capture the result after each action. A command exit code is not proof that
  the UI changed.

## Environment facts

- Display and session variables live in `plasmashell`'s environment:
  `DISPLAY=:0`, `WAYLAND_DISPLAY=wayland-1`,
  `XAUTHORITY=/run/user/1000/xauth_*`, `XDG_RUNTIME_DIR` and
  `DBUS_SESSION_BUS_ADDRESS`. Read them from `/proc/<plasmashell-pid>/environ`
  when launching a GUI app from shell.
- Python entry points (`ui.py`, `shot.py`/`look.py`, `cursorctl.py`,
  `doctor.py`, `ax.py`, `ukey.py`, `ocr.py`) resolve the target through
  `session_env.py` at `main()` start; `vsession.py` manages session state
  directly rather than through that resolver. Precedence is an explicit
  `COMPUTER_USE_TARGET` (`auto` default, `real`, `virtual`), then the
  `COMPUTER_USE_VIRTUAL_SESSION=<id>` marker, then auto discovery of a live
  virtual session for the current session, then the existing real-desktop
  behavior. `COMPUTER_USE_TARGET=real` replaces injected virtual display,
  runtime, D-Bus and private XDG values with real desktop values and removes
  the marker; stale/failed/dead virtual state fails closed instead of falling
  back to the real desktop. In auto/real fallback, missing `DISPLAY`,
  `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`,
  `XAUTHORITY` and `XDG_CURRENT_DESKTOP` are filled from the same-UID
  `plasmashell` process environment without overriding existing values. The
  Python wrappers export the resolved values for child processes; directly
  executed C helpers such as `kwinpointer` and `xwin` need them in the shell,
  for example through `vsession.py run` or `vsession.py env`.
- Per-session state for `ui.py`, `shot.py` and `ocr.py` lives under
  `/tmp/opencode/computer-use/`. Real mode keeps the existing
  session-id-keyed filenames; virtual mode keys state by both session id and
  the virtual marker id (a namespace suffix) so real and virtual click, shot,
  diff and OCR state stay separate.
- `scripts/shot.py` is the primary screenshot helper; `scripts/look.py` remains
  a compatible wrapper with the same CLI and helper re-exports. Default full
  desktop capture goes through the current session cursor daemon Unix socket:
  the daemon calls KWin `org.kde.KWin.ScreenShot2.CaptureWorkspace` from its
  own process with `hide-caller-windows=true`, so its overlay and any active
  highlight are excluded from the frame without hiding, showing or flickering
  them. Direct KWin Gio D-Bus capture takes about 0.35 s, ~61 MB peak RSS and
  no external process; it is used for `--show-overlay` with
  `hide-caller-windows=false` (including the overlay and active highlight
  explicitly) and as fallback when the daemon socket is missing, old or
  returns an error (the fallback hides a visible overlay or active highlight
  over its socket and restores a visible main overlay afterward; `hide`/`quit`
  cancel an active highlight).
- NEVER use or launch `spectacle` for screenshots on this machine: background
  full-screen capture was observed consuming 23 GB anonymous RSS, triggering
  the kernel OOM killer and killing the whole OpenCode process group. Always
  use `shot.py desktop` (or the compatible `look.py` wrapper) for the full
  desktop and `shot.py window` for X windows.
- `import -window <xid> out.png` captures one X window. `import -window root`
  may fail under Xwayland.
- List managed windows with `xprop -root _NET_CLIENT_LIST`, then query
  `WM_NAME`, `WM_CLASS` and geometry. Use Xlib for geometry. Window IDs change
  after a restart; recompute coordinates after dialogs open.
- `_NET_ACTIVE_WINDOW` may be a hidden helper window with no WM_NAME (for
  example Wine's `0x200000`). Do not treat it as the app window.
- Capture the **new** window after an action. Old windows disappear when an app
  page changes or an instance launches; `import` can hang on a dead window.
- On this KDE Plasma 6 desktop, KWin supports `zwlr_layer_shell_v1` and
  `org_kde_kwin_fake_input` v6. The daemon source is `cursor-daemon.c` and its
  binary is `scripts/xwaylandvideobridge`. That basename makes KWin report the
  overlay resourceClass as `xwaylandvideobridge`, which Snowhush's window
  filter (`invisible(window)`) excludes; do not rename the binary. It creates a
  compact transparent ARGB8888 overlay layer surface (320x88, namespace
  `computer-use-cursor`) anchored top-left with an empty input region and no
  keyboard interactivity. The overlay is click-through, stays above native
  Wayland and Xwayland windows, and is separate from the shared system pointer.
- The overlay is an ownership indicator, not a second cursor: it draws a soft
  radial halo (radius about 26px) and a thin colored ring (radius about 16.5px)
  with a subtle dark contrast edge centered at surface-local `(44,44)` over
  the real pointer position, plus a dark rounded label pill 218x42 px at
  offset `(84,32)` (radius 10, no colored dot): bold agent name about 9.5px
  absolute on the first line and session title about 10px absolute on the
  second line (Pango `ELLIPSIZE_END`, max text width 202px). It draws no
  second arrow. The overlay is rendered at 2x buffer scale with Noto Sans and
  Cairo grayscale antialiasing (`CAIRO_HINT_STYLE_SLIGHT`, hint metrics off)
  for smooth text. Click pulses expand thin ring(s) to about 27px radius
  around the same center and fit inside the surface without clipping. The
  color is a deterministic bright color from the session hash.
  Session identity comes from `OPENCODE_SESSION_ID` (or `--session`). The agent
  and session title are read read-only from `~/.local/share/opencode/opencode.db`
  table `session_v2` columns `agent` and `title` (fallbacks `agent` and the
  session id, or `--agent`/`--label`). `--label`, `COMPUTER_USE_LABEL` and the
  runtime command `cursorctl.py label TEXT` override the title. Each session
  has its own Unix socket and overlay under `$XDG_RUNTIME_DIR/computer-use/`
  (fallback `/tmp/opencode/computer-use/`), so multiple sessions can show
  separate labeled overlays at the same time. The socket directory is mode 0700.
- The overlay auto-hides after 15 seconds of no cursor action by default.
  Configure it with `--idle SECONDS` or `CURSOR_IDLE_SECONDS`. Internal
  `move`, `click`, `scroll` and `drag-*` protocol commands sent by `ui.py`
  real-pointer actions, plus `show` and `label`, reset the timer and re-show a
  hidden overlay; `move-cancel` stops an active move animation without
  resetting idle or showing; `hide` hides it manually and `quit` stops the
  daemon and removes its socket. `cursorctl.py` exposes only `status`, `show`,
  `hide`, `label` and `quit`; it has no manual indicator movement/click
  command.
- `scripts/kwinpointer` uses `org_kde_kwin_fake_input` v6 to move the shared
  real Wayland pointer with absolute coordinates, click, scroll, drag and
  move; it works across native Wayland, Xwayland and Wine windows. It needs
  `WAYLAND_DISPLAY` and `XDG_RUNTIME_DIR` (normally inherited by the shell).
  `scroll VERTICAL [HORIZONTAL]` takes wheel notches (positive scrolls
  down/right, negative up/left; zero axes are skipped) and converts each notch
  to 10 KDE fake-input axis units (axis 0 vertical, axis 1 horizontal);
  10 units is one wheel notch in this KDE Plasma 6.8.4 session (verified with
  Tk XWayland and GTK3 native Wayland scratch views).
  `drag X1 Y1 X2 Y2 [ms] [--ready]` performs a left-button drag (button 272)
  with smooth absolute motion
  (`ms` from 0 to 600000 inclusive, default 350 ms) and releases the button
  on completion, interruption or error. With `--ready` it prints and flushes
  `ready` after moving to the start, pressing the button and completing the
  roundtrip, immediately before the motion loop; without the flag it prints
  nothing. `move-path X1 Y1 X2 Y2 [ms] [--ready]` moves the shared pointer
  from the explicit start point to the end point with the same smoothstep
  curve (`ms` from 0 to 600000 inclusive, default 350 ms); with `--ready` it
  prints and flushes `ready` after the explicit start move, immediately before
  motion, and the existing `move` command is unchanged.
  `keys [--delay MS] COMBO [COMBO ...]` sends one batch of KWin fake-input
  keyboard presses and releases on the current `WAYLAND_DISPLAY` (each `COMBO`
  is `+`-joined positive Linux evdev key codes; `--delay MS` waits between
  combos; missing Wayland or bad arguments fail before connecting). `ukey.py`
  uses it as the virtual-session keyboard transport. `kwinpointer` is the
  primary shared-pointer input for `ui.py` click, scroll, drag and move; the
  overlay ring marks the point without drawing a second cursor.

## Input routes, in order

1. **Application CLI, config or keyboard shortcut.** Prefer a direct API or a
   keyboard shortcut over mouse coordinates.
2. **Keyboard via `ukey.py` (uinput on the real desktop, KWin fake-input in
   virtual sessions).** In real mode, focus the target window with EWMH
   `_NET_ACTIVE_WINDOW` plus `XRaiseWindow` and `XSetInputFocus`, then send keys
   with `scripts/ukey.py` (the user has ACL write access to `/dev/uinput`). In
   a virtual session `ukey.py` sends the same key names, combos and US-ASCII
   text through `kwinpointer keys` on the virtual display with the virtual
   KWin US layout; it never opens `/dev/uinput` or calls the real
   `org.kde.keyboard` service, and `--no-layout-switch`/`--restore-layout` are
   accepted with `layout=us restored=False` output. There is no fallback to
   `/dev/uinput` in virtual mode.
   `ukey.py COMBO` accepts full key names and modifiers (including
   `leftmeta`/`meta`); `ukey.py type [--no-layout-switch] [--restore-layout]
   [--delay SECONDS] TEXT` types literal US-ASCII text in one process. On the
   real desktop `type` detects the active layout through `org.kde.keyboard`,
   switches to the configured English (US) layout when needed, and leaves the
   US layout active by default; pass `--restore-layout` to restore the
   previous layout in a finally block. `--no-layout-switch` refuses non-US
   layouts instead. Non-ASCII text is rejected. `Tab`, `Shift+Tab`, `Enter`,
   `Space`, `Esc`, `Ctrl+A`, `Backspace` and ASCII typing reach KDE Wayland and
   Xwayland/Wine windows. Verify the focused control with a screenshot before
   pressing Enter.
3. **Overlay indicator (`scripts/cursorctl.py`).** `ui.py` moves this overlay
   automatically to mark the real shared-pointer action point. It draws a soft
   colored radial halo with a thin ownership ring, plus a compact dark label
   pill showing the agent and session title, and does not move the shared
   system pointer. The overlay is strictly an indicator, never a second
   cursor: do not move or click it manually, and verification/demos must use
   `ui.py` real-pointer actions only. A fading tapered trail follows animated
   moves and drags. Screenshots hide the overlay by default, so the dynamics
   are user-facing only:
   - The `cursorctl.py` CLI is lifecycle/identity only:
     - `cursorctl.py status` auto-starts the per-session daemon if needed and
       prints session, agent, title, current label, color, socket, daemon
       status, hidden/idle state, idle timeout and current position.
     - `cursorctl.py label TEXT` changes the displayed human label at runtime
       and redraws. `--label`, `COMPUTER_USE_LABEL` and `--idle` are also
       accepted before or after the command; `show` resets idle and shows;
       `hide` hides manually; `quit` stops the daemon and removes the socket
       and pid file.
   - `ui.py` sends the internal daemon-socket protocol commands directly with
     the same root coordinates as the real pointer action:
     - `move X Y [ms]` smoothly moves the indicator center to root layout
       coordinates (smoothstep easing matching `kwinpointer` drags and
       move-path), leaves a short fading trail, resets the idle timer and
       re-shows the overlay if hidden. The daemon starts hidden and draws
       nothing at its default `500,300` point until the first action; the first
       move of an unpositioned daemon snaps unconditionally to its target (even
       after an explicit `show`) and marks the daemon positioned
       (`positioned=1`). Later moves animate, and a move after an idle hide
       animates from the last known position. `ui.py` click and
       scroll actions glide the pointer and indicator first with a direct
       daemon-socket `move X Y MS` for the adaptive duration, then send
       `move X Y 0` before the pulse or chevrons so the indicator finishes at
       the action target; drags use smoothstep endpoint moves synchronized
       with `kwinpointer drag --ready`. Automatic glide starts from the
       daemon's last known indicator/pointer point and can jump if the real
       pointer moved outside `ui.py` actions or after overlay-only paths such
       as `find` or `--x11-silent` clicks.
     - `move-cancel` stops an active move animation at its current animated
       point without jumping to the target. It does not show or reset idle;
       `ui.py` sends it best-effort when `kwinpointer move-path` fails, times
       out or is interrupted after the daemon move was sent, so the indicator
       does not keep moving while the pointer stopped; glide actions then fall
       back to an instant pointer move plus the action.
     - `state` reports hidden/idle state, current x/y (the target while a move
       animation is active), `positioned=0|1` and idle_seconds. `ui.py` treats
       `positioned=0` (or an older reply omitting the field) as an unknown
       start and snaps instead of gliding.
     - `click [left|right|middle]` plays a brief about-260 ms expanding ring
       effect at the indicator center only (no argument means left; it never
       sends an application click). Left uses the session color with a center
       dot, right is warm amber with staggered rings, and middle is cyan with a
       larger center dot at the same alpha.
     - `scroll DY [DX]` plays two to three thin directional chevrons moving and
       fading along the scroll direction near the pointer for about 420 ms;
       positive `dy` is down, positive `dx` is right, and a missing `dx`
       defaults to 0. Both axes and diagonal scrolls work.
     - `drag-start`, `drag-end` and `drag-cancel` switch the ring to a
       dashed/bracketed drag style with a stronger trail; `drag-end` plays a
       final session-color pulse and `drag-cancel` clears drag state and trail
       without a pulse (used on failed or interrupted drags).
     - These low-level commands are internal protocol and are not exposed on
       the `cursorctl.py` CLI. Manual indicator movement/click is forbidden;
       perform a real `ui.py` click, scroll, drag or move instead.
   - For native Wayland surfaces where XSendEvent cannot reach the window, use
     keyboard input or `kwinpointer` (which moves the shared pointer); the
     optional `ui.py click-pixel --x11-silent` and `ui.py click-at --x11-silent`
     paths handle X11 clicks.
     `cursorctl.py` accepts `--session` and `--agent`; by default the agent and
     session title come from the read-only OpenCode database lookup and the
     color from the session hash. Coordinates such as `X,Y` are root layout
     coordinates. The overlay auto-hides after 15 seconds by default.
4. **Shared pointer via KDE fake input (`scripts/kwinpointer`).** This is the
   primary mouse-input route used by `ui.py` click, scroll, drag and move. Use
   it directly when needed, including native Wayland surfaces that ignore
   XSendEvent. `kwinpointer pos` is read-only but uses XQueryPointer and can
   report stale coordinates over native Wayland surfaces; `move`, `move-path`,
   `click`, `double`, `down`, `up`, `scroll` and `drag` still move, click,
   scroll or drag with the shared real Wayland pointer, and the overlay
   indicator tracks actions with movement trail, click, scroll and drag
   dynamics. `scroll` values are wheel notches (positive down/right, negative
   up/left); `drag` uses the left button with smooth motion in the given
   milliseconds (default 350); `move-path X1 Y1 X2 Y2 [ms] [--ready]` moves
   from an explicit start to an end with smoothstep easing and optional
   readiness marker before motion. Move first, confirm with `shot.py` (or the
   `look.py` wrapper), then click; never race the user's mouse. `ui.py` leaves
   the pointer at the action endpoint and updates the overlay indicator there;
   no automatic pointer restore happens.
5. **Direct XSendEvent fallback (`scripts/xwin`).** Use for window metadata,
   events or the optional `ui.py click-pixel --x11-silent` /
   `ui.py click-at --x11-silent` paths when `kwinpointer` is not wanted:
   `xwin click <xid>
X Y [button=1] [count=1]`, `type`, `key`, `selectall`, `altkey`, `active`,
   `hittest X Y`. Coordinates are window-local; click targets the deepest
   visible child window under that point, and `button`/`count` support double
   click (`count=2`, 80ms gap). `hittest` returns the topmost visible X11
   InputOutput window at root coordinates while filtering helper windows.
   List rows, checkboxes, wizard buttons and text fields usually respond, but
   some native Wine dialogs ignore clicks; inspect behavior rather than
   assuming mechanics.
6. **Accessibility or OCR** for native GTK/Qt apps when useful (`ui.py find`
   or `scripts/ax.py`); Electron/OpenCode may need accessibility enabled and
   Wine apps do not expose useful AT-SPI here. A uinput relative mouse and
   XWarpPointer/XTest are unreliable under KDE Wayland; avoid them now that
   `ui.py`, the overlay indicator and `kwinpointer` exist.

## Fast vision

Use `scripts/shot.py` instead of manually saving a full PNG and reading it.
`scripts/look.py` remains a compatible wrapper with the same CLI and helper
re-exports. `shot.py` prints one metadata line by default (path, root origin,
crop, view size, scale and mapping) and writes a compact image.

- `shot.py window XID` - full window, auto-scaled to max width 1100 JPEG.
- `shot.py window XID --crop X,Y,W,H` - full-resolution detail crop in
  window-local coordinates. `--json` prints one metadata object.
- `shot.py changed XID` - capture the window and diff against the last capture
  for that XID. Prints `changed=no` (do not read anything) or writes a padded
  crop of only the changed region (`changed=large` falls back to a scaled full
  view). Baseline state is kept per window ID as
  `/tmp/opencode/computer-use/state/win-<xid>.png` (a virtual session adds its
  state namespace suffix so real and virtual baselines stay separate).
- `shot.py changed desktop` - same diff flow for the full desktop with baseline
  `/tmp/opencode/computer-use/state/desktop.png` (a virtual session adds its
  state namespace suffix so real and virtual baselines stay separate); no
  Spectacle process. The
  default daemon-side capture excludes the current session overlay and any
  active highlight without hiding or flickering them. `--wait-change SECONDS` polls the baseline until a
  difference appears or the timeout expires (JSON timeout metadata when
  `--json`); `--regions N` (N >= 2) splits the change into up to N padded
  crops.
- `shot.py desktop` - full desktop captured through the current session daemon
  with no Spectacle process, scaled (default max width 1280). The daemon calls
  KWin ScreenShot2 with `hide-caller-windows=true`, so the overlay and active
  highlight stay visible (no hide/show flicker) and are excluded by default.
  Pass `--show-overlay` to use a direct KWin capture with
  `hide-caller-windows=false` and include the overlay explicitly. If the
  session daemon socket is missing, old or returns an error, capture falls
  back to direct KWin capture (hiding a visible overlay or active highlight
  through its socket and restoring a visible main overlay afterward). All desktop commands accept `--session ID`; `--settle SECONDS`
  captures until two consecutive raw frames match or the timeout expires;
  `--json` prints one JSON object with `path`, `root_x`, `root_y`, `full_w`,
  `full_h`, `crop_x`, `crop_y`, `crop_w`, `crop_h`, `view_w`, `view_h`,
  `scale`, `mapping`, `source`, `xid`, `overlay_included`, plus `changed`,
  `bbox` and `timeout` for `changed`; `regions` appears only when `--regions`
  is requested. `--regions N` requires N >= 2, implies JSON, and each region
  object has flattened keys (`path`, `bbox`, `root_x`, `root_y`, `full_w`,
  `full_h`, `crop_x`, `crop_y`, `crop_w`, `crop_h`, `view_w`, `view_h`,
  `scale`, `mapping`); top-level fields mirror the primary region, and a
  single remaining region keeps single-image behavior. When `--regions` is
  used, `first` and `resize` modes (and `changed=no` JSON) return an empty
  `regions` list.
- Coordinate mapping is printed: `root = (root_x + crop_x + px/scale,
root_y + crop_y + py/scale)`.

Combine an action and the following capture in one shell command when no
decision is needed between them, for example
`ui.py shot && ui.py click-pixel PX PY --no-shot && sleep 0.3 && shot.py
changed 0x2e0000c` with `PX PY` taken from that fresh `ui.py shot` view, or
`ui.py click-at ROOT_X ROOT_Y --no-shot && sleep 0.3 && shot.py changed
0x2e0000c` with explicit root coordinates. `click-pixel` maps its pixel
arguments through the last `ui.py shot` state and is not window-local; both
actions use the real shared pointer and leave it at the action point. Then
read only the printed path. Do not read a full image again
when `changed=no`. If a dialog opened, list windows and capture the new small
window directly. Use `shot.py desktop --show-overlay` (or the `look.py`
wrapper) when checking that the overlay label is above both native Wayland and
Xwayland windows.

Measured here: raw `import -window` is 0.03-0.10 s; `shot.py window` about
0.09 s and `shot.py changed` about 0.2 s including diff. Capture is not the
bottleneck; the number of round trips and image pixels/tokens are. A 1625x1000
window at 1100x677 removes about 2.2x pixels; a 600x250 crop removes about 10x
versus the full window; small diff crops remove much more. Use crops or
`changed` for verification and a full view only for layout.

## OCR and self-check

OCR is optional and supplementary: it helps locate or verify a text label
without reading the image yourself, but it is not a replacement for visual
layout understanding. Use it when text is known and a coordinate lookup is
enough.

`scripts/ocr.py` uses the bundled Tesseract 5.5.6 runtime under
`vendor/tesseract/` first (a Linux x86_64 Fedora build with its own libraries
and language data), then falls back to a `tesseract` binary on `PATH` when the
bundled runtime is absent. `scripts/ocr.py --version` reports the version and
whether `source=bundled` or `source=system` was selected.

- `ocr.py image PATH [--lang LANG] [--psm N] [--min-conf 0..100] [--json]`
  prints word and line boxes. Defaults are `eng+rus` when both language packs
  are available, `--psm 11` (sparse text) and `--min-conf 30`. Coordinates are
  in pixels of the source image; when that image is the current `ui.py shot`
  view, pass the printed center to `ui.py click-pixel PX PY`.
- `ocr.py find TEXT [--image PATH] [--lang LANG] [--psm N] [--min-conf N]
[--contains] [--index N] [--json]` finds text case-insensitively (exact
  match first, then substring fallback; `--contains` forces substring) and
  prints the click center. It looks up text without requiring you to read the
  image. If several candidates match, it prints numbered candidates and exits
  nonzero until `--index N` selects one. Explicit `--image PATH` wins. When
  `--image` is omitted, `find` resolves the image in this order:
  1. `COMPUTER_USE_IMAGE` if set.
  2. Otherwise, the `path` field in
     `/tmp/opencode/computer-use/last-ui-<sha256[:16]>.json` for the current
     session id (`OPENCODE_SESSION_ID`, or `default-session` when unset) if it
     is an existing file (virtual mode uses its namespaced session-state hash,
     which `ui.py` and `ocr.py` share). After `ui.py shot`, `ocr.py find
     "Save"` therefore uses that last shot without needing an image path.
  3. Otherwise, the newest existing `.jpg` or `.png` directly under
     `/tmp/opencode/computer-use/` by mtime.
     If none is found it exits nonzero and tells you to pass `--image PATH`, set
     `COMPUTER_USE_IMAGE`, or run `ui.py shot` first. `shot.py` (and the
     `look.py` wrapper) prints its unique `path=...` (for example
     `look-<pid>.jpg`), which can be passed explicitly.
- OCR boxes are in image pixels, not root coordinates. For a scaled or cropped
  `shot.py`/`look.py` image, convert with the printed mapping before using
  `ui.py click-at`, `scroll-at`, `drag-at` or `xwin`; `ui.py click-pixel`
  handles the mapping itself for the last `ui.py shot` image.

`scripts/doctor.py` is the environment self-check. Run it after environment,
KDE/KWin, driver or skill updates. It resolves the target through
`session_env.py` and first reports the session target: `PASS session_target:
target=virtual session=<id> state_dir=<path>` when
`COMPUTER_USE_VIRTUAL_SESSION` is set, otherwise `PASS session_target:
target=real`. It uses only the Python standard library plus optional gi/Atspi
and checks: Wayland environment and socket; required
Wayland protocols via `wayland-info`; KWin ScreenShot2 D-Bus availability;
required helper binaries and scripts (including executable `shot.py`,
`look.py` and `vsession.py`); the overlay binary basename (`xwaylandvideobridge`); the
`look.py desktop` wrapper capture time, child RSS and that no Spectacle
process was spawned; an ephemeral overlay indicator daemon start, label
and clean socket/process shutdown; bundled Tesseract version and a tiny OCR
smoke test; and AT-SPI availability. It prints one `PASS`, `WARN` or `FAIL`
line per check and a `SUMMARY` line. `WARN` is non-fatal (for example optional
AT-SPI unavailable or a non-bundled Tesseract), while `FAIL` makes the command
exit nonzero and should be fixed before relying on the helper.

## Working loop

0. For agent-launched GUI work, start or verify the current session's virtual
   session with `vsession.py start` and launch the app with
   `vsession.py run -- ...`; use the real desktop only on explicit user
   request with `COMPUTER_USE_TARGET=real`. Stop your scratch session when
   done.
1. Prefer `ui.py shot` (auto active X11 window or full desktop), read the
   printed image path, then `ui.py click-pixel PX PY` and read only the diff if
   it changed. Use `ui.py find TEXT` for accessible apps to avoid vision.
2. If using lower-level helpers, list windows and identify the exact window ID,
   title, size and origin; capture with `shot.py window <id>` or `shot.py
desktop` (or the compatible `look.py` wrapper), and read the printed
   coordinate mapping.
3. Compute coordinates using the printed mapping. When fonts or DPI change,
   every coordinate scales; a crop prints its own offset and scale.
4. Act, wait a bounded moment, list windows again in case a modal child opened,
   then capture and read the new top window. `ui.py` detects a new active X11
   window and prints `new-window ...` automatically on post-shot.
5. If a button appears inert, check for a modal child blocking the parent,
   whether the list row is actually selected, whether a required field is
   filled, and where keyboard focus is. Try keyboard activation or AT-SPI
   before repeating the same click.
6. Keep temporary scripts, screenshots and evidence under `/tmp/opencode/` in a
   task-specific directory. Do not paste raw logs into the conversation.

## Wine and Proton specifics

- Launch a Proton/Wine app in a dedicated prefix with
  `STEAM_COMPAT_DATA_PATH=<prefix>` and
  `STEAM_COMPAT_CLIENT_INSTALL_PATH=$HOME/.local/share/Steam` via
  `.../GE-Proton11-18-x86_64/proton run <exe>`. Do not start Steam. `Z:` maps
  Linux `/`, so `Z:\home\...` is the user's home.
- **Readable UI font:** Wine may render tiny aliased text. Add
  `HKCU\Software\Wine\Fonts\Replacements` entries mapping `MS Shell Dlg`,
  `MS Shell Dlg 2`, `Tahoma`, `Segoe UI`, `Segoe UI Semibold`, `MS Sans Serif`,
  `Microsoft Sans Serif`, `Arial`, `Helvetica`, `Verdana` to `Noto Sans`; set
  `HKCU\Control Panel\Desktop\LogPixels=120` and
  `HKCU\Control Panel\WindowMetrics\AppliedDPI=120`. Restart the app. Windows
  grow about 1.25x; recompute all coordinates.
- Qt/Wine `Select Folder` dialogs: select the target folder in the parent
  folder's **right-hand list** before activating `Open`; entering an empty
  folder and clicking `Open` may do nothing. A picker cannot accept an empty or
  invalid folder for apps that validate it. For Mod Organizer 2, a downloaded
  game support plugin plus isolated registry/fake-Steam entries can make a game
  appear installed without touching the real installation.
- Never run a third-party game plugin blindly against a real game folder. MO2's
  Stalker 2 basic plugin creates `~mods` inside the game folder in its stock
  `initializeProfile`; patch or skip that in a reference install, or use a
  dummy path, and compare the real folder against a baseline before and after.
- A Qt modal child blocks input to its parent: always inspect the window list
  for new top-level windows such as `Select Folder`, `Unrecognized game`,
  `Category Setup`, `Show tutorial?`, `Register?` before continuing.
- Closing or restarting Wine: use the app's Cancel/Exit or terminate only the
  `proton run` process tree in that prefix; verify with `pgrep` and window list.

## Helper scripts

Run scripts from this skill's `scripts/` directory. Run `scripts/build.sh` once
if `xwin`, `kwinpointer` or `xwaylandvideobridge` is missing; it compiles all
three helpers (the overlay daemon links `gio-2.0` for daemon-side capture) and
removes any stale `cursor-daemon` binary.

```
# virtual session lifecycle (default for agent-launched GUI work)
vsession.py start
vsession.py status
vsession.py list
vsession.py env
vsession.py env --json
vsession.py run -- xmessage "hello"
vsession.py stop

# primary high-level workflow (state, mapping, click, diff in one helper)
ui.py shot
ui.py map
ui.py map --app zenity --limit 40 --json
ui.py click-map 3
ui.py click-map 3 --double --no-shot
ui.py click-pixel 300 160
ui.py click-pixel 300 160 --double --no-shot
ui.py click-at 900 500 --button left
ui.py click-at 900 500 --x11-silent --no-shot
ui.py scroll-pixel 300 160 --dy 3
ui.py scroll-at 900 500 --dy -2 --dx 1 --no-shot
ui.py drag-pixel 300 160 500 260 --ms 400
ui.py drag-at 900 500 1100 620 --no-shot
ui.py move-pixel 300 160 --ms 400
ui.py move-at 900 500 --no-shot
ui.py highlight-at 880 480 120 48
ui.py highlight-pixel 300 160 120 48 --padding 8 --hold-ms 1500
ui.py find "OKTOUCH" --app zenity --shot
ui.py windows
ui.py active

# AT-SPI directly
ax.py apps
ax.py list --app zenity --role button
ax.py click OKTOUCH --app zenity

# overlay indicator lifecycle only (ui.py real-pointer actions move/trigger it)
cursorctl.py status
cursorctl.py label "S2MM: continuation"
CURSOR_IDLE_SECONDS=5 cursorctl.py status
cursorctl.py hide
cursorctl.py show
cursorctl.py quit

# shared-pointer fallback (moves the real Wayland pointer)
kwinpointer pos
kwinpointer move 1200 700 160
kwinpointer click 272
kwinpointer double 272
kwinpointer scroll 3 0
kwinpointer scroll -2 1
kwinpointer drag 300 400 700 500 350
kwinpointer move-path 300 400 700 500 350
kwinpointer move-path 300 400 700 500 350 --ready
kwinpointer keys 28
kwinpointer keys --delay 50 30+31

# keyboard
ukey.py enter
ukey.py leftshift-tab
ukey.py leftalt-o
ukey.py leftmeta-leftalt-k
ukey.py type "kwin scripts"
ukey.py type --restore-layout "kwin scripts"
ukey.py type --no-layout-switch "ascii only"

# fast vision (shot.py is primary; look.py remains a compatible wrapper)
shot.py window 0x2e00004
shot.py window 0x2e00004 --crop 300,200,500,300 --json
shot.py changed 0x2e00004
shot.py changed desktop
shot.py changed desktop --wait-change 2 --json
shot.py changed desktop --regions 3
shot.py desktop
shot.py desktop --show-overlay
shot.py desktop --json --settle 0.5
shot.py desktop --session SESSION_ID
look.py desktop

# OCR (optional; coordinates are image pixels; no --image uses last ui.py shot)
ocr.py --version
ocr.py find "Save"
ocr.py find "Save" --image <printed-path>
ocr.py image <printed-path>
ocr.py find "Save" --image <printed-path> --index 0

# environment self-check (resolves virtual session or real session env)
doctor.py

# silent X11/Xwayland controls and window metadata
xwin list
xwin active
xwin hittest 900 500
xwin info 0x2e00004
xwin activate 0x2e00004
xwin click 0x2e00004 300 160
xwin click 0x2e00004 300 160 button=1 count=2
xwin type 0x2e00004 "z:\tmp\opencode\game"
```

`cursorctl.py` is lifecycle-only: `status` auto-starts `xwaylandvideobridge`
for the current session (or queries the running daemon), `label`/`show`/`hide`
manage identity and visibility, and `quit` stops it. `hide` and `quit` also
cancel and destroy any active visual highlight. It has no public manual
indicator movement or click commands; only `ui.py` real-pointer actions send
internal indicator protocol commands directly to the daemon socket, and
`ui.py highlight-at`/`highlight-pixel` send the internal `highlight` and
motion-only `move`/`move-cancel` commands, plus best-effort
`highlight-cancel` cleanup on failure. A new highlight replaces the active
one, `hide`/`quit` cancel it, and idle auto-hide only hides the main
indicator and leaves an active highlight running. The label
shows the agent name and the OpenCode session title (Cyrillic/UTF-8 is
supported); if the title is missing or empty it falls back to the session id.
`--label TEXT`, `COMPUTER_USE_LABEL` and `cursorctl.py label TEXT` override the
title, and long labels are ellipsized with Pango to fit the compact pill. The
color is deterministic from the session hash, so the same session keeps its
color and different sessions get different colors. Each session has a separate
socket and overlay, so multiple agents can show their own indicators at once.
For a click that must reach a native Wayland surface use keyboard input or
`kwinpointer` through `ui.py`. The overlay auto-hides after 15 seconds of
inactivity by default; `--idle SECONDS` or `CURSOR_IDLE_SECONDS` changes the
timeout, and any new action re-shows it. The daemon binary is deliberately named
`xwaylandvideobridge` so KWin reports that resourceClass and Snowhush's window
filter excludes the overlay; do not rename it.

`vsession.py` is the per-agent virtual session lifecycle manager (`start`,
`status`, `list`, `env`, `run`, `stop`; see "Virtual sessions" above). It
keeps private state under `/tmp/opencode/computer-use/vsessions/`, serializes
commands with locks outside the session directory, starts headless
`kwin_wayland --virtual --xwayland` with a private D-Bus and AT-SPI bus, and
stops only verified owned/marked processes. `vsession.py env` exports the
authoritative session environment (including the marker) for a shell;
`vsession.py run` requires a live session and preserves the child's exit code.
`ui.py`, `shot.py`, `ocr.py` use namespaced state (including element map
artifacts) with the marker, while real mode keeps today's filenames.
`doctor.py` reports `session_target` first and
requires `vsession.py`.

`ui.py` is the primary workflow: it maps view pixels from the last shot and
uses the real shared pointer through `kwinpointer` for click, scroll, drag and
move by default. It leaves the pointer at the action endpoint and moves the
overlay ownership indicator there without hiding it or restoring the pointer.
`highlight-at`/`highlight-pixel` are cursor-driven visual selections: they
glide the real pointer to the padded top-left (snapping when the start is
unknown or tiny; the daemon may auto-start via `cursorctl.py status`), then
run motion-only `kwinpointer move-path` to the bottom-right for `grow_ms` and
send the internal `highlight X Y W H grow_ms hold_ms fade_ms` plus `move X2
Y2 grow_ms` commands directly to the daemon socket after `ready`, keeping
pointer, indicator and growing rectangle in smoothstep sync without any
button, click, drag, scroll or key events. Failure, timeout or interruption
sends best-effort `highlight-cancel` and `move-cancel`; the pointer stays at
the bottom-right. The daemon draws the highlight on a separate click-through
layer surface using the session color and destroys it after the fade; a new
highlight replaces the active one, and explicit `hide`/`quit` plus the
direct-capture fallback cancel it too (idle auto-hide leaves it running).
`state` reports `highlight=0|1`.
Clicks and scrolls glide the pointer and indicator first when the daemon
reports a positioned start, and `move-at`/`move-pixel` expose explicit
synchronized point-to-point moves; failed glides fall back to an instant move,
and post-ready `move-path` failures use best-effort `move-cancel` cleanup. The
optional `--x11-silent` click path selects X11 `xwin click` via hit-testing when
an X11 window handles the point, falling back to the shared pointer otherwise.
It prints concise metadata and changed diff results; use `--no-shot` to skip
the post-click capture. `ax.py` handles AT-SPI accessibility; its click matches
prefer click/press/activate/toggle actions and interactive roles.
`kwinpointer` uses KDE `org_kde_kwin_fake_input` v6; its real cursor moves and
clicks so the user can watch, and `kwinpointer keys [--delay MS] COMBO...`
sends batched keyboard input on the current Wayland display. In a virtual
session `ukey.py` uses that helper and never `/dev/uinput` or the real
`org.kde.keyboard` layout service; the virtual layout is US and
`--restore-layout` reports `restored=False`. On the real desktop `ukey.py`
creates a short-lived virtual keyboard; keys go to the currently focused
Wayland window, so activate the intended window
first. `ukey.py type` switches the KDE layout to US when needed and leaves it
active by default; pass `--restore-layout` to restore the previous layout, or
use `--no-layout-switch` to refuse non-US layouts instead. In Wine file dialogs,
clicking a text field or clearing it can clear the list selection.

## Traps observed here

- NEVER run Spectacle for screenshots on this machine: a full-screen capture
  was observed using 23 GB anonymous RSS and triggering the kernel OOM killer,
  killing the whole OpenCode process group. Always use `shot.py desktop` (or
  the compatible `look.py` wrapper) for the full desktop and `shot.py window`
  for X windows.
- `xprop _NET_CLIENT_LIST` shows managed top-level windows only; a recursive
  `XQueryTree` can confirm hidden mapped dialogs. A title may stay unchanged
  while another modal opens.
- Synthetic `ButtonPress`/`ButtonRelease` needs local `x`, `y` and proper root
  coordinates; include `Button1Mask` in release state. Missing state can make a
  button inert.
- In a folder picker, field focus and list selection are separate; do not click
  the `File name` field after selecting a folder row. Use the focused `Open`
  button via keyboard.
- A gray highlighted row is still selected when focus moved away; verify with
  the file name/path field or the resulting action.
- Empty fake executables can be rejected by application validation. For a
  harmless dummy game use a real executable copy when needed.
- Restarting the app resets window IDs and often window position.
- Background shell commands that hang on a dead X window must be terminated by
  their own PID; do not start another copy or poll them.
- Check every tab and dialog of a new app before reporting status; a screenshot
  taken in the same command as a click may show the old screen.
- `shot.py changed` (and its `look.py` wrapper) reports a large bbox when
  focus/active styling changes (for example after a window gains focus); it
  then uses a scaled full view. State is keyed by XID, so restarting an app
  starts a fresh baseline.
- `kwinpointer` moves the shared system cursor. If the user moves the mouse at
  the same time, do not race. `kwinpointer pos` uses XQueryPointer and can be
  stale over native Wayland surfaces; the pointer itself still moves and real
  actions plus the overlay indicator still work.
- `shot.py`/`look.py` metadata mapping uses image pixels in the saved view,
  not native window pixels when `scale != 1`; convert before calling
  `ui.py click-at`, `scroll-at`, `drag-at` or `xwin`.
- The overlay surface is 320x88, indicator ring center `(44,44)`. The overlay
  draws a soft radial halo and a thin colored ownership ring with a subtle
  dark contrast edge and no second arrow. The label pill is 218x42 px.
  Click pulses expand to about 27px radius around the center and stay inside
  the surface without clipping. Long session titles are ellipsized at the
  pill edge.
- The overlay daemon binary must stay named `scripts/xwaylandvideobridge`:
  KWin derives resourceClass from the executable basename, and Snowhush's
  `invisible(window)` filter ignores that class so the cursor does not appear
  in Snowhush's window list.
- The overlay auto-hides after 15 seconds idle by default. The daemon starts
  hidden and does not draw at the default `500,300` point until the first
  explicit `show` or action; the first `move` of an unpositioned daemon snaps
  unconditionally to its target (even after an explicit `show`), while a later
  move after an idle hide animates from the last known position. Use
  `CURSOR_IDLE_SECONDS=1` or `--idle 1` for
  short tests; internal protocol movement/click/scroll/drag commands from
  `ui.py` real-pointer actions, plus `show` and `label`, re-show it and reset
  the timer, while `move-cancel` stops an active move without showing or
  resetting idle, `hide` hides it manually and `quit` destroys the daemon.
  `ui.py` clicks and scrolls glide the pointer and indicator before acting when
  daemon state is positioned (snapping for tiny distances or an unpositioned
  fresh daemon), falling back to an instant move on glide failure; drags start
  the indicator before the background kwinpointer process and follow its
  smoothstep motion using a direct daemon-socket endpoint move;
  `move-at`/`move-pixel` use the same synchronized `move-path` motion and snap
  on `--ms 0` or unknown daemon state. Automatic glide and explicit moves
  start from the daemon's last known indicator/pointer point and can jump if
  the real pointer moved outside `ui.py` actions or after overlay-only paths
  such as `find` or `--x11-silent` clicks; use `move-at`/`move-pixel --ms 0`
  to snap directly to the target when a clean start is needed.
- The overlay has no public manual move/click CLI command: it only indicates
  `ui.py` actions. Do not move or click the indicator independently for demos
  or verification; exercise `ui.py` real-pointer click, scroll, drag or move
  instead. Use `ui.py click-pixel`/`click-at` with the shared pointer for an
  application click, optional `ui.py --x11-silent` when an X11-targeted click
  is requested, or keyboard input. The daemon `click` protocol command only
  animates a pulse when sent by `ui.py`; it does not click an application.
- The overlay is click-through and never receives pointer or keyboard input;
  it stays above native Wayland and Xwayland windows. A native Wayland app
  click cannot be sent through `xwin`, so use keyboard or `kwinpointer` there.
- `cursorctl.py` auto-starts one daemon per session socket. Use `--session` to
  target another session; use `quit` to remove that session's socket and stop
  its daemon. Stale sockets are removed by the daemon on startup.
- `kwinpointer pos` is the read-only XQueryPointer check for the shared system
  pointer and can be stale over native Wayland surfaces; the actual pointer
  still moves and real actions work. The overlay indicator does not change
  pointer coordinates. `ui.py` click, scroll, drag and move use the real
  shared pointer, leave it at the action endpoint and move the overlay
  indicator there without hiding it or restoring the pointer.
  Output prints `pointer_left=x,y`. Scroll/drag notches map to 10 fake-input
  axis units per notch on this tested KDE Plasma 6.8.4 session; positive values
  scroll down/right and negative up/left.
- GTK4 X11 apps (for example zenity 4.x with `GDK_BACKEND=x11`) use XI2 and
  ignore core synthetic `XSendEvent` button events from `xwin click`. For such
  apps use AT-SPI (`ui.py find` / `ax.py`), the shared-pointer path or keyboard
  input; Xaw, Qt/Wine and other core-X11 windows respond to `xwin click`, which
  targets the deepest child window under the point. Xaw/Xt apps such as
  xmessage need that child targeting.
- On this KDE/Wayland setup AT-SPI screen extents often report `0,0` (window
  extents can still be valid relative to the window), so `ui.py find` skips
  overlay placement when extents look invalid but still performs the AT-SPI
  action; the shared pointer is not moved by AT-SPI actions. Because `find`
  and `--x11-silent` clicks can move only the indicator, a later automatic
  glide starts from that indicator point rather than the real pointer and can
  jump; use `move-at`/`move-pixel ... --ms 0` to snap directly to the target.
- Window-state `ui.py click-pixel` with the shared pointer clicks the mapped
  root point, which hits topmost content there. Keep the target window topmost
  and take a fresh `ui.py shot`, or use `--x11-silent` for X11
  window-targeted clicks.
- `ui.py shot` state is keyed per session under `/tmp/opencode/computer-use/`
  and is updated by explicit shots and new-window captures. Post-click diff
  output prints `click-state=unchanged` and does not replace the coordinate
  state used by `click-pixel`. `shot.py changed desktop` keeps its own
  baseline at `/tmp/opencode/computer-use/state/desktop.png`; the `look.py`
  wrapper shares it.
- Default desktop captures use the session cursor daemon's `capture` command,
  which calls KWin with `hide-caller-windows=true`; the overlay and any active
  highlight stay visible (no hide/show flicker) and are excluded from the
  frame. `--show-overlay` uses a direct KWin call with
  `hide-caller-windows=false`, includes the overlay and active highlight
  explicitly, and never changes overlay visibility. If the daemon socket is
  missing, old or returns an error, `shot.py` falls back to direct capture
  that hides a visible overlay or active highlight over its Unix socket and
  restores a visible main overlay afterward; an already hidden or idle-hidden
  overlay stays hidden and socket errors never fail a capture. `hide`/`quit`
  cancel an active highlight. Use `--show-overlay` only when deliberately
  testing the overlay or highlight itself.
- `--regions N` on `shot.py changed` requires N >= 2, implies `--json` and
  emits a `regions` list whose entries use flattened keys (`path`, `bbox`,
  `root_x`, `root_y`, `full_w`, `full_h`, `crop_x`, `crop_y`, `crop_w`,
  `crop_h`, `view_w`, `view_h`, `scale`, `mapping`); top-level metadata
  mirrors the primary region. `regions` appears only when `--regions` was
  requested. If only one region remains, the single-image behavior is kept;
  `changed=no`, `first` and `resize` JSON include an empty `regions` list
  when `--regions` was requested.
- `ukey.py type` switches KDE's active keyboard layout to US via
  `org.kde.keyboard` when needed and leaves it active by default; pass
  `--restore-layout` to restore the previous layout in a `finally` block.
  Older behavior sent physical keycodes into the active layout, so on Russian
  layout `kwin scripts` became Cyrillic text. Use `--no-layout-switch` when a
  layout change is unwanted; it refuses non-US layouts instead of typing
  garbled text. In a virtual session the layout is the virtual compositor's
  US layout, sent through `kwinpointer keys`; no `/dev/uinput` or real layout
  service is touched.
- Virtual sessions do not auto-start, and stale/failed virtual state fails
  closed with state/log paths rather than falling back to the real desktop.
  A virtual session has no Plasma shell/tray/portals and no clipboard, audio
  or notification sharing; its filesystem is shared, so it is not a security
  sandbox. Use `COMPUTER_USE_TARGET=real` only on explicit user request, stop
  scratch sessions yourself, and never stop or inspect another session's
  virtual state or processes.
- Virtual and real state are namespaced by the
  `COMPUTER_USE_VIRTUAL_SESSION` marker, so the same OpenCode session id does
  not confuse real `last-ui`/`shot.py changed`/OCR state with virtual state.
