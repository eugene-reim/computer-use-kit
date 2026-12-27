# computer-use-kit

Standalone AI/OpenCode computer-use toolkit for KDE Plasma 6 Wayland,
including XWayland and Wine/Proton windows. It packages a reusable skill,
helper scripts and a small C overlay daemon into one portable repository.

The toolkit is for desktop GUI tasks that have no usable CLI or API: inspect
or screenshot an app window, click controls, type text, operate dialogs and
verify the result with minimal vision round trips.

## Features

- Per-agent headless virtual KDE sessions through `skill/scripts/vsession.py`.
  Virtual sessions are the default for agent-launched GUI work: each OpenCode
  session can start its own headless `kwin_wayland --virtual --xwayland`
  session with a private runtime directory, private D-Bus, private AT-SPI bus
  and private XDG config/cache/state/data directories, launch its apps with
  `vsession.py run -- ...`, and stop scratch sessions with `vsession.py stop`.
  Kit helpers target the current session's live virtual session
  automatically; the real desktop is explicit opt-in with
  `COMPUTER_USE_TARGET=real`. There is no auto-start and stale/failed state
  fails closed instead of falling back to the real desktop. A virtual session
  has no Plasma shell, panel, tray, portals, clipboard, audio or notification
  sharing; its shared home/filesystem is not a security sandbox. Lifecycle
  commands are `start`, `status`, `list`, `env`, `run` and `stop` with
  lock-serialized idempotent state and verified ownership/marker cleanup.
- Visible per-session labeled overlay indicator: a click-through layer-shell
  soft colored halo, thin ownership ring and compact label pill showing the
  agent name and OpenCode session title, with no duplicate arrow. Each session
  gets its own colored indicator, Unix socket and daemon state. User-facing
  dynamics show a fading movement trail, button-specific click rings (left,
  right, middle), directional scroll chevrons and a dashed drag state with a
  final pulse. The daemon starts hidden and draws nothing at its fallback
  position until an explicit show or action; the first move of an unpositioned
  daemon snaps unconditionally to its target (even after an explicit show) and
  marks the daemon positioned, while a later move after an idle hide animates
  from the last known position. Its `state`
  reply includes `positioned=0|1` and reports the animation target while a
  move is active. Screenshots hide the overlay by default, so these effects are user-facing
  feedback only. The overlay is strictly an indicator, never a second cursor:
  only `ui.py` real-pointer actions send internal move/click/scroll/drag
  commands directly to the daemon socket; manual indicator movement or click is
  not exposed on the `cursorctl.py` CLI.
- Cursor-driven animated selection highlight: `ui.py highlight-at X Y W H` and
  `ui.py highlight-pixel PX PY PW PH` draw a separate click-through
  layer-shell rectangle on its own surface using the session color (thin
  rounded border, soft outer glow, low-alpha translucent fill and corner
  accents). Like a mouse selection, the real pointer glides to the padded
  top-left (adaptive quick glide, snapping when the start is unknown or tiny),
  then moves smoothly to the bottom-right over the grow duration while the
  rectangle grows and the indicator follows in sync using motion-only
  `kwinpointer move-path`; no button, click, drag, scroll or key events are
  sent, and the pointer remains at the bottom-right. The rectangle grows from
  the top-left (default 500 ms), holds with a subtle glow pulse (1200 ms),
  then fades (300 ms) and destroys the surface. The box defaults to 6 px base
  padding on all sides plus 4 extra px right/bottom (like a selection dragged
  slightly past the element); `--padding N` sets the base padding and
  `--grow-ms`/`--hold-ms`/`--fade-ms` tune the timing. `--padding` accepts
  0..1024, the padded rectangle must be at most 8192x8192, and root x/y must
  be at most 1000000. Failure, timeout or interruption during the pointer
  sweep cancels the highlight and indicator motion cleanly. Find a target with
  vision, OCR, AT-SPI or `ui.py find`, then highlight its pixel box or root
  rectangle. Screenshots exclude the highlight by default; a new highlight
  replaces the active one, explicit `hide`/`quit` cancel it, and idle
  auto-hide of the main indicator leaves it running. `--show-overlay` includes
  it for verification.
- `ui.py` high-level workflow: `shot`, `map`, `click-map`, `click-pixel`,
  `click-at`, `scroll-pixel`, `scroll-at`, `drag-pixel`, `drag-at`,
  `move-pixel`, `move-at`, `highlight-at`, `highlight-pixel`, `find`,
  `windows` and `active`. It maps image pixels to root
  coordinates, keeps per-session state and uses the real shared pointer via
  `kwinpointer` for clicks, scrolls, drags and moves by default, leaving the
  pointer at the action endpoint and moving the overlay indicator there
  without hiding it or restoring the pointer. Clicks and scrolls keep their
  simple model-facing CLI and output, but when the daemon reports a known
  positioned current position (`positioned=1`) they first glide the real
  pointer and indicator smoothly to the target with an adaptive 120 to 260 ms
  smoothstep move (snap for tiny distances or unknown/unpositioned start
  state), using `kwinpointer move-path --ready` plus a direct daemon-socket
  move for full-duration synchronized trail, then perform the click or scroll
  and show the button pulse or directional chevrons. Glide starts from the
  daemon's last known indicator/pointer point and can jump if the real pointer
  moved outside `ui.py` actions or after overlay-only `find`/`--x11-silent`
  actions; use `move-at`/`move-pixel ... --ms 0` for a direct snap. A failed
  or timed-out glide cleans up and falls back to an instant pointer move plus
  the action with a warning; if `kwinpointer` fails, times out or is
  interrupted after the daemon move was sent, best-effort `move-cancel` stops
  the indicator at its current animated point before the fallback. Drags place the indicator at the start in drag state before
  spawning `kwinpointer drag --ready` in the background, wait for its readiness
  line after the button press, then follow the endpoint with a direct
  daemon-socket smoothstep move for the full drag duration, and finish with a
  pulse; failed or timed-out drags cancel the overlay drag state, and a failed
  drag-end cleanup uses best-effort drag-cancel. `move-pixel` and `move-at`
  perform point-to-point real pointer moves (default 350 ms, `--ms` 0 to
  600000) with the same synchronized `move-path --ready` motion and indicator
  trail, snapping both when `--ms 0` or the daemon is unpositioned/unknown;
  post-ready `move-path` failure, timeout or interruption sends best-effort
  `move-cancel` so the indicator stops at its current animated point instead
  of continuing to the target. Overlay updates are
  best-effort and warn instead of failing an action that already moved the
  pointer. `ui.py` sends indicator protocol commands directly over the daemon
  socket, auto-starting the daemon through `cursorctl.py status` only for the
  placement move at action start; effect, drag lifecycle/cleanup and
  `move-cancel` commands never auto-start a daemon, and there is no separate
  overlay cursor path.
  `--x11-silent` selects
  the optional X11 hit-test/`xwin click` path. With a window source,
  shared-pointer clicks use mapped root coordinates and hit topmost content;
  keep the target topmost with a fresh shot or use `--x11-silent` for X11
  window-targeted clicks. Post-action diff images are verification-only and
  do not replace the explicit shot coordinate state.
- Element map through `ui.py map` and `ui.py click-map N`: builds a numbered
  element map from the last shot state without taking a screenshot or
  modifying the state file, combining actionable AT-SPI elements, OCR text
  lines and simple Pillow-only CV regions. Writes an annotated PNG and map
  JSON under `/tmp/opencode/computer-use/maps/` (`map-<hash>.png` and
  `last-map-<hash>.json`) and prints a summary line, numbered element lines
  and the `mapping=...` line (`--json` for the map document). `click-map N`
  clicks an element center through the normal click-pixel pipeline and refuses
  missing or stale maps with a clear error.
- Fast KWin ScreenShot2 vision through `shot.py`: desktop and X11 window
  captures, detail crops and changed-region diffs without launching an
  external compositor screenshot tool. Default desktop capture uses the
  session daemon's `capture` command, excluding the overlay and any active
  highlight without hide/show flicker; `--show-overlay` includes them
  explicitly. Supports `--json`, `--settle`, `--wait-change` and `--regions`;
  `look.py` remains a compatible wrapper.
- OCR through `ocr.py`: bundled Tesseract with `image`, `find` and
  `--version`, default `eng+rus` and `--psm 11`.
- AT-SPI semantic clicks through `ax.py` and `ui.py find`.
- X11 hit-testing and silent `XSendEvent` controls through `xwin`, plus the
  KWin fake-input shared-pointer path as primary mouse input for `ui.py`
  clicks, scrolls and drags. The optional `--x11-silent` click path uses an
  X11 hit-test and falls back to the shared pointer when no X11 window is hit.
- Automatic session environment and target resolution: Python entry points
  resolve `COMPUTER_USE_TARGET` (`auto` default, `real`, `virtual`), then the
  `COMPUTER_USE_VIRTUAL_SESSION` marker, then a live virtual session for the
  current session, then the real desktop. Real fallback fills missing
  `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`,
  `XAUTHORITY` and `XDG_CURRENT_DESKTOP` from the same-UID `plasmashell`
  process environment without overriding existing values.
  `COMPUTER_USE_TARGET=real` replaces injected virtual display/runtime/D-Bus
  and private XDG values with real desktop values and removes the marker.
  Virtual click/shot/OCR state is namespaced by the marker so it never
  overwrites real-session state.
- Keyboard input through `ukey.py`: full key names and modifiers via combos,
  plus `ukey.py type TEXT` for US-ASCII text. Real mode uses a short-lived
  `/dev/uinput` keyboard and switches KDE layout to English (US) by default
  (`--restore-layout` restores the previous layout). Virtual mode sends keys
  through `kwinpointer keys` using KWin fake-input on the virtual display with
  its US layout, reports `restored=False`, and never opens `/dev/uinput` or
  calls the real `org.kde.keyboard` layout service.
- Environment self-check through `doctor.py`, including a `session_target`
  line that reports whether it resolved a virtual session or the real target.

## Tested environment

- Fedora 45
- KDE Plasma 6.8.4 / KWin 6.8.4
- KDE Wayland session (`WAYLAND_DISPLAY=wayland-1`)
- OpenCode

Other KDE Plasma 6 Wayland systems with the required protocols and D-Bus
interfaces should work, but this is the tested baseline.

## Requirements and dependencies

A Linux x86_64 desktop running KDE Plasma 6 on Wayland, with KWin exposing:

- `org.kde.KWin.ScreenShot2` over session D-Bus
- `org_kde_kwin_fake_input` version 6
- `zwlr_layer_shell_v1`
- XWayland for X11 windows, hit-testing and `xwin` controls

Build dependencies:

- `cc`, `pkg-config`
- `wayland-client` development files
- `libX11` and `libXtst` development files
- `cairo` and `pangocairo` development files
- `gio-2.0` development files for the daemon-side `capture` command

Runtime dependencies:

- Python 3 with standard library
- Pillow (`PIL`) for `shot.py`/`look.py` image processing
- PyGObject (`gi`) with GIO for KWin ScreenShot2 direct capture and fallback
- Optional PyGObject AT-SPI support for `ax.py` and `ui.py find`
- ImageMagick `import` for X11 window capture fallback
- `wayland-info`, `gdbus` and a session D-Bus environment for `doctor.py`
- `kwin_wayland --virtual`, `dbus-daemon` and the AT-SPI bus launcher for
  virtual sessions
- `/dev/uinput` write access for real-mode `ukey.py` (optional; not used in
  virtual sessions)
- Bundled `skill/vendor/tesseract/` runtime; the system supplies `libc`,
  `libstdc++`, `libm`, `libgcc_s`, `libcurl.so.4` and `libleptonica.so.6`
- A system `tesseract` on `PATH` is an optional fallback when the bundled
  runtime is unavailable

## Installation

```sh
git clone https://github.com/eugene-reim/computer-use-kit.git computer-use-kit
cd computer-use-kit
./install.sh
```

`install.sh` builds the helper binaries with `skill/scripts/build.sh` and
symlinks the skill into `${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills/computer-use`.
It refuses to replace an existing non-symlink directory at that path. The
symlink lets OpenCode load the skill directly from this repository. Generated
binary files stay on disk but are ignored by git.

Verify the environment after installation:

```sh
skill/scripts/doctor.py
```

## Quick start

Run commands from `skill/scripts/` or prefix them with that path. Use a
scratch directory under `/tmp/opencode/` for task screenshots and evidence.

```sh
# Per-agent virtual session (default for agent-launched GUI work)
./vsession.py start
./vsession.py status
./vsession.py list
./vsession.py env
./vsession.py run -- xmessage "hello"
./vsession.py stop

# Real desktop is explicit opt-in (user request only)
COMPUTER_USE_TARGET=real ./ui.py shot

# High-level workflow: capture, map pixels, click, capture diff
./ui.py shot
./ui.py map
./ui.py click-map 3
./ui.py map --app zenity --limit 40 --json
./ui.py click-map 3 --double --no-shot
./ui.py click-pixel 300 160
./ui.py click-at 900 500 --x11-silent --no-shot
./ui.py scroll-pixel 300 160 --dy 3
./ui.py scroll-at 900 500 --dy -2 --dx 1 --no-shot
./ui.py drag-pixel 300 160 500 260 --ms 400
./ui.py drag-at 900 500 1100 620 --no-shot
./ui.py move-pixel 300 160 --ms 400
./ui.py move-at 900 500 --no-shot
# Cursor-driven highlight (motion only, no click/drag events, excluded from shots)
./ui.py highlight-at 880 480 120 48
./ui.py highlight-pixel 300 160 120 48 --padding 8 --hold-ms 1500
./ui.py find "OK" --app zenity
./ui.py windows
./ui.py active

# Screenshot helpers (shot.py is primary; look.py remains compatible)
./shot.py desktop
./shot.py desktop --show-overlay
./shot.py desktop --json --settle 0.5
./shot.py window 0x2e00004
./shot.py window 0x2e00004 --crop 300,200,500,300
./shot.py changed desktop
./shot.py changed desktop --wait-change 2 --json
# --regions N requires N >= 2; regions appears only when requested
./shot.py changed desktop --regions 3
./look.py desktop

# Keyboard input (text mode switches KDE layout to US and leaves it active;
# --restore-layout restores the previous layout)
./ukey.py type "kwin scripts"
./ukey.py type --restore-layout "kwin scripts"
./ukey.py leftmeta-leftalt-k

# OCR (coordinates are image pixels; no --image uses the last ui.py shot)
./ocr.py --version
./ocr.py find "Save"
./ocr.py find "Save" --image /path/printed/by/look-or-ui.jpg

# Overlay indicator lifecycle (movement/click effects are internal to ui.py)
./cursorctl.py status
./cursorctl.py label "S2MM: continuation"
./cursorctl.py hide
./cursorctl.py show
./cursorctl.py quit

# Self-check
./doctor.py
```

## Architecture and file map

```text
.
|-- AGENTS.md
|-- LICENSE
|-- README.md
|-- .gitignore
|-- install.sh
`-- skill/
    |-- SKILL.md
    |-- scripts/
    |   |-- build.sh
    |   |-- ui.py
    |   |-- element_map.py
    |   |-- shot.py
    |   |-- look.py
    |   |-- cursorctl.py
    |   |-- cursor-daemon.c
    |   |-- ax.py
    |   |-- ocr.py
    |   |-- doctor.py
    |   |-- vsession.py
    |   |-- vsession_lib.py
    |   |-- xwin.c
    |   |-- kwinpointer.c
    |   |-- ukey.py
    |   |-- session_env.py
    |   |-- fake-input.xml
    |   |-- fake-input-protocol.c
    |   |-- fake-input-client-protocol.h
    |   |-- wlr-layer-shell-unstable-v1.xml
    |   |-- wlr-layer-shell-unstable-v1-protocol.c
    |   `-- wlr-layer-shell-unstable-v1-client-protocol.h
    `-- vendor/
        `-- tesseract/
```

- `skill/SKILL.md`: full operational playbook loaded by OpenCode; read this
  before GUI work.
- `skill/scripts/ui.py`: primary stateful workflow. Keeps per-session state in
  `/tmp/opencode/computer-use/last-ui-<hash>.json`, maps view pixels to root
  coordinates, and uses the real shared pointer through `kwinpointer` for
  click, scroll, drag and move by default. The pointer is left at the action
  endpoint and the overlay ownership indicator moves there without hiding the
  overlay or restoring the pointer. Shared-pointer clicks and scrolls read the
  raw daemon state and, when a start position is known (`positioned=1`), glide
  both pointer and indicator with an adaptive 120 to 260 ms smoothstep move
  before acting, snapping for tiny distances or an unpositioned fresh daemon
  and falling back to an instant move on glide failure; `move-at` and
  `move-pixel` expose explicit synchronized point-to-point moves (default
  350 ms, `--ms` 0 to 600000, snapping when zero or unknown start). Glide and
  explicit moves start from the daemon's last known indicator/pointer point and
  can jump if the real pointer moved outside `ui.py` actions or after
  overlay-only `find`/`--x11-silent` actions; use `--ms 0` to snap directly to
  the target. The internal path launches `kwinpointer move-path ... --ready`,
  waits for readiness, then sends the direct daemon-socket move for the full
  duration; post-ready failure, timeout or interruption cleans up with
  best-effort `move-cancel` before any glide fallback. The optional `--x11-silent`
  click path uses X11 hit-testing/`xwin` and falls back to the shared pointer
  when no X11 window is hit. Window-state shared-pointer clicks hit topmost
  content at mapped root coordinates; keep the target topmost with a fresh
  shot or use `--x11-silent` for X11 window-targeted clicks. Scroll values are
  wheel notches (positive down/right, negative up/left); drag defaults to
  350 ms and accepts `--ms` from 0 to 600000 inclusive. Output prints
  `method=shared-pointer ... pointer_left=x,y` for shared-pointer actions.
  `map` builds an element map from the last shot state without taking a
  screenshot or changing state, writing the annotated PNG and map JSON under
  `/tmp/opencode/computer-use/maps/` (`--out` overrides only the PNG); the
  `maps/` subdirectory keeps `ocr.py`'s newest-image fallback from picking the
  annotated overlay. `click-map N` clicks element N center through the
  click-pixel pipeline and refuses missing or stale maps.
  `highlight-at` and `highlight-pixel` are cursor-driven visual selections:
  they pad the box (default 6 px base plus 4 extra px right/bottom, `--padding
  N` overrides the base in 0..1024), clamp root x/y to non-negative up to
  1000000, enforce a padded width/height of at most 8192, and map pixel boxes
  through the last explicit shot state. They glide the real pointer to the
  padded top-left (adaptive quick glide; snap when the start is unknown or
  tiny, auto-starting the daemon through `cursorctl.py status` for that
  placement when needed), then launch motion-only `kwinpointer move-path X0 Y0
  X1 Y1 grow_ms --ready` to the bottom-right; after `ready` they send raw
  daemon `highlight X0 Y0 W H grow_ms hold_ms fade_ms` and raw daemon `move X1
  Y1 grow_ms` so the growing rectangle, real pointer and indicator are
  synchronized with smoothstep. No button, click, drag, scroll or key events
  are emitted and the pointer stays at the bottom-right. Failure, timeout or
  interruption sends best-effort raw `highlight-cancel` and `move-cancel` and
  propagates the error. They print
  `highlight root=...,grow_ms=...,hold_ms=...,fade_ms=...`, and exit 1 if the
  highlight cannot be shown. A new highlight replaces the active one; cancel
  it with `hide`/`quit` (or by replacing it).
- `skill/scripts/element_map.py`: pure element-map module using only the
  standard library and Pillow. Parses AT-SPI and OCR elements, runs the simple
  edge-based CV candidate pass, merges, deduplicates and orders elements,
  draws the numbered overlay, formats map text/JSON and snapshots/matches shot
  state.
- `skill/scripts/shot.py`: primary screenshot CLI and library. Provides
  KWin ScreenShot2 desktop and X11 window capture, crops, changed-region
  diffs, JSON, `--settle`, `--wait-change`, `--regions` and `--show-overlay`.
  `regions` metadata appears only when `--regions` is requested (N >= 2);
  `changed=no`, first and resize modes return `regions: []` when it is
  requested.
  Default desktop capture goes through the session daemon's `capture`
  command so the overlay and any active highlight stay visible and are
  excluded without hide/show flicker; direct KWin capture is used for
  `--show-overlay`, and a fallback that hides a visible overlay or active
  highlight over its socket and restores a visible main overlay is used when
  the daemon is unavailable or errors. `hide`/`quit` cancel an active
  highlight. Prints the existing metadata line by default.
- `skill/scripts/look.py`: compatibility wrapper that re-exports the public
  helpers from `shot.py` and delegates its CLI to `shot.main()` for existing
  `ui.py`, `doctor.py` and documented commands.
- `skill/scripts/cursorctl.py`: lifecycle and identity client for the
  per-session overlay indicator daemon. Public commands are `status`, `show`,
  `hide`, `label TEXT` and `quit` only. The daemon Unix protocol keeps internal
  `move`, `move-cancel`, `click [left|right|middle]`, `scroll DY [DX]`,
  `drag-start` / `drag-end` / `drag-cancel`, `highlight X Y W H grow_ms
  hold_ms fade_ms` / `highlight-cancel` and the `state` query
  for `ui.py` actions; they are not public CLI commands. `ui.py` sends the
  indicator action, `highlight` and highlight cleanup commands directly to
  the socket; only placement moves auto-start the daemon via `status`.
  `state` includes `positioned=0|1` and `highlight=0|1`; `hide` and `quit`
  cancel an active highlight, replacement replaces it, and idle auto-hide
  leaves it running.
- `skill/scripts/cursor-daemon.c`: overlay indicator daemon source. Uses a
  320x88 surface at buffer scale 2 with the tip/center at (44,44) and draws a
  soft radial halo plus a thin colored ring and compact dark label pill (no
  second arrow). It animates a fading tapered movement trail,
  button-specific click rings (left session color, right amber, middle cyan),
  directional scroll chevrons, and a dashed/bracketed drag state with a
  stronger trail and final pulse. A separate transparent click-through
  layer-shell surface (namespace `computer-use-highlight`, empty input region,
  buffer scale 1) draws the visual highlight with a thin rounded session-color
  border, soft outer glow, low-alpha fill, corner accents, smooth grow from
  top-left synchronized with cursor-driven selection motion, hold pulse and
  fade before destroy; a new highlight replaces the active one and
  `hide`/`quit` clean it up while idle auto-hide only hides the main
  indicator. It starts hidden without drawing at the
  default `500,300` point; the first move of an unpositioned daemon snaps
  unconditionally to its target (even after an explicit show) and sets
  `positioned=1` in `state`, a later move after an idle hide animates from the
  last known position, move easing is smoothstep
  matching `kwinpointer` drags and move-path, `state` reports the animation
  target while a move is active, `move-cancel` stops animation at the current
  animated point without jumping, and configure does not render before an
  explicit action. It also handles the `capture` command with
  Gio D-Bus KWin ScreenShot2 and `hide-caller-windows=true`. `build.sh` links
  `gio-2.0` and compiles it to `skill/scripts/xwaylandvideobridge`. The binary
  must keep that basename; see safety notes.
- `skill/scripts/ax.py`: AT-SPI accessibility helper with `apps`, `list` and
  `click`.
- `skill/scripts/ocr.py`: OCR helper wrapping the bundled Tesseract runtime
  with `image`, `find` and `--version`. When `--image` is omitted, `find`
  resolves `COMPUTER_USE_IMAGE`, then the current session's
  `last-ui-<hash>.json` shot path (`OPENCODE_SESSION_ID`, or
  `default-session` when unset) if it exists, then the newest `.jpg`/`.png`
  directly under `/tmp/opencode/computer-use/`; otherwise it exits with an
  actionable error.
- `skill/scripts/doctor.py`: environment self-check that reports `PASS`,
  `WARN` and `FAIL` lines and exits nonzero on failures. It resolves the
  target through `session_env.py` and first emits `PASS session_target:
  target=virtual session=<id> state_dir=<path>` when the virtual marker is set
  or `PASS session_target: target=real` otherwise; `vsession.py` is required.
- `skill/scripts/vsession.py`: standard-library virtual session lifecycle
  manager (`start`, `status`, `list`, `env`, `run`, `stop`, internal
  `_bootstrap`). State lives under
  `/tmp/opencode/computer-use/vsessions/<safe>-<digest8>/` (mode 0700) with
  `session.json`, `env.json` (mode 0600), private `run/`, `config/`, `cache/`,
  `state/`, `data/` and `logs/`; the exported `XDG_RUNTIME_DIR` is a short
  `/tmp/opencode/v<digest8>` symlink to that session's `run/` directory so
  socket paths stay within the Unix socket path limit; per-session locks live
  separately under `.locks/`. Starts private `dbus-daemon` and headless
  `kwin_wayland --virtual --xwayland`, merges bootstrap display values into
  `env.json`, validates readiness, and stops only verified owned/recorded and
  exact `COMPUTER_USE_VIRTUAL_SESSION` marker processes. `start` is idempotent
  and reuses live sessions; `status` exits 0 only when live; `env` and `run`
  require a live session; `stop` is idempotent. There is no auto-start and
  stale/failed state fails closed.
- `skill/scripts/vsession_lib.py`: shared virtual-session state names, session
  key/directory/lock helpers, `/proc` ownership and exact marker checks,
  status/stale classification and `env.json` loading.
- `skill/scripts/xwin.c`: X11 window metadata, hit-testing, activation and
  silent window-local clicks/keys.
- `skill/scripts/kwinpointer.c`: KDE fake-input helper to inspect, move,
  click, wheel-scroll and drag the shared system pointer, plus batched keyboard
  input. `kwinpointer pos`
  uses XQueryPointer and can be stale over native Wayland surfaces; pointer
  moves, clicks, scrolls, drags and the overlay indicator still work. Scroll
  takes wheel notches; each notch sends 10 axis units on horizontal/vertical
  axes (the calibrated unit for this tested KDE session; positive down/right,
  negative up/left, zero axes skipped). Drag uses left button 272 with smooth
  absolute motion and safe button release. `move-path X1 Y1 X2 Y2 [ms]
  [--ready]` moves the pointer from an explicit start to an end with the same
  smoothstep curve as drag, optionally printing and flushing `ready`
  immediately before motion; the existing `move` command is unchanged.
  `keys [--delay MS] COMBO...` sends batched fake-input keyboard presses and
  releases on the current `WAYLAND_DISPLAY`; each combo is `+`-joined positive
  Linux evdev key codes and `--delay MS` waits between combos.
- `skill/scripts/session_env.py`: resolves the target at Python entry points
  with precedence `COMPUTER_USE_TARGET` (`auto` default, `real`, `virtual`),
  the virtual marker, auto live virtual session, then real-desktop fallback.
  Real fallback scans same-UID `/proc/*/environ` for `plasmashell` and fills
  missing KDE session variables without overriding existing values; real
  target removes virtual marker/values and private XDG overrides. It also
  provides state namespace helpers for `ui.py`, `shot.py` and `ocr.py`.
- `skill/scripts/ukey.py`: keyboard helper for key combos and US-ASCII text
  typing. Real mode uses a short-lived `/dev/uinput` virtual keyboard and
  switches to US layout by default (`--restore-layout` restores it). Virtual
  mode sends batches through `kwinpointer keys` on the virtual display with
  the virtual US layout, reports `restored=False`, and never uses `/dev/uinput`
  or the real `org.kde.keyboard` service.
- `skill/scripts/fake-input.xml` and
  `skill/scripts/wlr-layer-shell-unstable-v1.xml`: protocol definitions with
  their checked-in generated C/H protocol bindings.
- `skill/scripts/build.sh`: compiles `xwin`, `kwinpointer` and
  `xwaylandvideobridge` (linked with `gio-2.0`), and removes any stale
  `cursor-daemon` binary.
- `skill/vendor/tesseract/`: bundled Tesseract 5.5.6 runtime for Linux x86_64
  (Fedora build), shared library, `eng`/`rus` traineddata, configs, README and
  Apache-2.0 LICENSE.

## Safety and limitations

- **Virtual sessions are the default for agent-launched GUI work.** Start or
  verify the current session's virtual session with `vsession.py start` and
  launch apps with `vsession.py run -- ...`; touch the user's real desktop only
  when the user explicitly asks about their screen, an already-running real
  window or another real-session action, using `COMPUTER_USE_TARGET=real` on
  that command. Never move the real pointer or type into real windows by
  default. Helpers never auto-start a virtual session, and stale/failed/dead
  state fails closed with state and log paths rather than falling back to the
  real desktop. Stop your own scratch sessions with `vsession.py stop`; `list`
  only finds your own leftovers, and `stop` verifies ownership and the exact
  `COMPUTER_USE_VIRTUAL_SESSION` marker before signalling. Never touch another
  session's state, sockets or processes. A virtual session has no Plasma
  shell/panel/tray/kded/portals/notifications and no clipboard, audio or
  notification sharing with the real desktop or other virtual sessions; its
  home directory and filesystem are shared, so it is not a security sandbox.
  The isolated Wine/Proton prefix rule under `/tmp/opencode/` and the
  no-Steam/no-real-game rules are unchanged.
- **Wayland security model.** Wayland clients cannot globally capture or
  inject input. This toolkit relies on KWin ScreenShot2 over D-Bus for desktop
  capture, the layer-shell protocol for the overlay, KWin fake input for the
  shared pointer, XWayland/X11 for X11 window controls, AT-SPI where apps
  expose it and uinput for real-mode keyboard combos (KWin fake-input keyboard
  via `kwinpointer keys` for virtual sessions). Native Wayland apps may ignore
  X11 synthetic events.
- **Real pointer is primary; indicator only; no automatic restore.** The
  overlay indicator draws a soft halo, thin colored ring and label with action
  dynamics and never draws a second arrow or moves the shared system pointer;
  screenshots still exclude it by default. The separate visual highlight
  rectangle is click-through and driven by motion-only real-pointer travel
  from its top-left to bottom-right in sync with the indicator; it emits no
  button, click, drag, scroll or key events, leaves the pointer at the
  bottom-right, and `hide`/`quit` cancel it. Only `ui.py` real-pointer click,
  scroll, drag and move actions may move or trigger indicator effects, sending
  internal commands directly to the daemon socket with the same root
  coordinates as the real pointer action. Manual indicator movement/click is
  forbidden for agents, demos and verification; `cursorctl.py` is lifecycle and
  identity only (`status`, `show`, `hide`, `label`, `quit`), and verification
  or demos must use `ui.py` real-pointer actions only. `ui.py` click, scroll,
  drag and move use the real shared pointer through KWin fake input, leave it
  at the action endpoint, and move the overlay indicator there without hiding
  the overlay or restoring the pointer; output prints `pointer_left=x,y`.
  Automatic smooth glide before clicks and scrolls is internal user-facing
  feedback only; the model-facing command and output stay unchanged, and
  failed glides fall back transparently to an instant pointer move, with
  best-effort `move-cancel` cleanup when `kwinpointer move-path` fails, times
  out or is interrupted after the daemon move was sent. Glide and explicit
  moves start from the daemon's last known indicator/pointer point and can jump
  if the real pointer moved outside `ui.py` actions or after overlay-only
  `find`/`--x11-silent` actions; `move-at`/`move-pixel --ms 0` snaps directly
  to the target. Fresh unpositioned daemon state (`positioned=0`) snaps
  instead of gliding. `--x11-silent` is an
  optional click path using X11 hit-testing/`xwin` with shared-pointer fallback
  when no X11 window is hit. Window-state shared-pointer clicks use mapped root
  coordinates and hit topmost content; keep the target topmost with a fresh
  shot or use `--x11-silent` for X11 window-targeted clicks. `kwinpointer pos`
  uses XQueryPointer and can be stale over native Wayland surfaces; the actual
  pointer moves, actions and overlay indicator still work. Direct
  `kwinpointer` scroll values are wheel notches (positive down/right, negative
  up/left); the calibrated unit is 10
  fake-input axis units per notch on the tested KDE Plasma 6.8.4 session. Drag
  `--ms` must be between 0 and 600000 inclusive (default 350), and the same
  range applies to `move-at`/`move-pixel`. Move the pointer
  only deliberately for the task, do not race the user's own mouse, and do not
  click destructive controls without approval. `ui.py` and `ukey.py type` do not
  automatically restore pointer position or keyboard layout; after scratch
  tests, capture the user's original pointer and layout beforehand and restore
  them manually during cleanup.
- **Session environment and target resolution.** Python entry points (`ui.py`,
  `shot.py`, `look.py`, `cursorctl.py`, `doctor.py`, `ax.py`, `ukey.py`,
  `ocr.py`) resolve the target at `main()` start; `vsession.py` manages
  session state directly rather than through `session_env.py`. Precedence:
  explicit `COMPUTER_USE_TARGET` (`auto` default, `real`, `virtual`), then the
  `COMPUTER_USE_VIRTUAL_SESSION` marker, then a live virtual session for the
  current session, then real-desktop fallback. `COMPUTER_USE_TARGET=real`
  replaces injected virtual values with the real desktop and removes the
  marker; stale/failed/dead virtual state fails closed. In real fallback,
  missing display/session variables come from the same-UID `plasmashell`
  environment without overriding existing values, and no `plasmashell` is a
  no-op. Directly executed C helpers still need the environment in their
  parent shell, for example through `vsession.py run` or `vsession.py env`.
  Virtual and real click/shot/OCR state are namespaced by the marker.
- **X11 GTK4 limitation.** GTK4 X11 apps (for example zenity 4.x with
  `GDK_BACKEND=x11`) use XI2 and ignore core synthetic `XSendEvent` button
  events from `xwin click`. Use AT-SPI (`ui.py find` or `ax.py`), the
  shared-pointer path or keyboard input for those apps.
- **AT-SPI limitations.** Electron/OpenCode may need accessibility enabled to
  expose a useful tree; Wine apps expose no useful AT-SPI tree here. On this
  KDE/Wayland setup AT-SPI screen extents often report `0,0`, so `ui.py find`
  skips overlay placement when extents look invalid while still invoking the
  action. Ambiguous matches list candidates and require `--index`.
- **Never launch Spectacle.** A background full-screen Spectacle capture was
  observed consuming 23 GB anonymous RSS, triggering the kernel OOM killer
  and killing the whole OpenCode process group. Always use `shot.py desktop`
  (or the compatible `look.py` wrapper) for desktop capture and
  `shot.py window` for X windows.
- **Snowhush naming requirement.** The overlay daemon binary must stay named
  `skill/scripts/xwaylandvideobridge`. KWin derives the overlay resourceClass
  from the executable basename, and Snowhush's `invisible(window)` filter
  excludes that class so the overlay does not appear in Snowhush's window
  list. Do not rename the binary.
- **Wine and Proton notes.** Do not start Steam. Use an isolated `WINEPREFIX`
  or `STEAM_COMPAT_DATA_PATH` and scratch paths under `/tmp/opencode/`. Wine
  may render tiny aliased UI text; font replacements and `LogPixels=120` can
  make it readable, but windows grow about 1.25x so recompute coordinates. A
  modal child can block its parent; check the window list for new dialogs
  before continuing. Do not run third-party game plugins blindly against a
  real game folder.
- **No game, Steam or profile edits.** Never modify original game files,
  Steam appmanifests, Lutris configuration or real profiles. If a task must
  inspect a real game folder, compare metadata before and after. Do not start
  Steam or the real game for a GUI reference task. Close only windows and
  processes you started, and clean scratch daemons, sockets and dialogs.
- **OCR is supplementary.** OCR is optional and helps locate or verify known
  text without reading an image, but it does not replace visual layout
  understanding. OCR boxes are in source-image pixels; convert with the
  printed mapping unless using the last `ui.py shot` image with
  `ui.py click-pixel`. When `--image` is omitted, `ocr.py find` resolves
  `COMPUTER_USE_IMAGE`, then the current session's (`OPENCODE_SESSION_ID`
  or `default-session` when unset) last `ui.py shot` state path if that
  file exists, then the newest `.jpg`/`.png`
  under `/tmp/opencode/computer-use/`; if nothing exists it tells you to pass
  `--image PATH`, set `COMPUTER_USE_IMAGE`, or run `ui.py shot` first. The
  bundled Tesseract is a Linux x86_64 Fedora build with PATH fallback.
- **uinput permissions.** Real-mode `ukey.py` needs write access to
  `/dev/uinput`. Virtual-mode `ukey.py` uses `kwinpointer keys` on the virtual
  display and does not open `/dev/uinput`. Real-mode keys go to the currently
  focused window, so activate the intended window first and verify focus with
  a screenshot.
- **Post-action diffs do not move action state.** `ui.py` prints
  `click-state=unchanged` after post-click, scroll, drag and move diffs; the
  pixel-mapped commands still map against the last explicit `ui.py shot` or
  new-window capture. Take a new `ui.py shot` to act from a changed view.
- **Overlay-free desktop captures.** Default `desktop` and `changed desktop`
  captures use the current session cursor daemon's `capture` command, which
  calls KWin ScreenShot2 with `hide-caller-windows=true`; the overlay and any
  active highlight stay visible (no hide/show flicker) and are excluded from
  the frame. `--show-overlay`
  uses a direct KWin call with `hide-caller-windows=false` and never changes
  overlay visibility. When the daemon socket is missing, old, or returns an
  error, `shot.py` falls back to direct capture that hides a visible overlay
  or active highlight over its Unix socket and restores a visible main
  overlay afterward; an already hidden or idle-hidden overlay stays hidden and
  socket errors never fail the capture. `hide`/`quit` cancel the highlight.
  Use `--show-overlay` when testing the overlay or highlight itself.
- **Keyboard layout during typing.** On the real desktop `ukey.py type` queries
  `org.kde.keyboard`, switches to the configured English (US) layout when
  needed and leaves it active by default; `--restore-layout` restores the
  previous layout in a `finally` block. Non-ASCII text is rejected.
  `--no-layout-switch` refuses non-US layouts instead of sending wrong
  characters. Combo mode still sends physical keycodes into the active layout.
  In a virtual session the virtual compositor's US layout is used via
  `kwinpointer keys`; `--no-layout-switch` and `--restore-layout` are accepted
  with `restored=False` and the real layout service is never touched.

## Development checks

Run the canonical local checks with `python3 scripts/check.py`. Add `--build`
after native helper changes and `--gui` when the GUI environment self-check is
relevant. Project-local OpenCode commands and agents are mapped in
`docs/README.md`.

## License

This project is released under the MIT License; see `LICENSE`.

The bundled Tesseract runtime under `skill/vendor/tesseract/` is licensed
under the Apache License 2.0. See `skill/vendor/tesseract/LICENSE` and
`skill/vendor/tesseract/README`.
