# computer-use-kit agent instructions

This repository is a standalone public-ready computer-use toolkit for KDE
Plasma 6 Wayland, XWayland and Wine. It is unrelated to S2MM; do not mix
changes, paths, tests or constraints from other projects into this repository.

## Workflow

- Read `skill/SKILL.md` before any GUI computer-use task. It is the
  operational playbook.
- Prefer an application CLI, config file or API over GUI control.
- Keep scratch screenshots, scripts and logs under `/tmp/opencode/` in a
  task-specific directory. Never commit scratch artifacts.
- Load the `computer-use` skill when installed in OpenCode, or read
  `skill/SKILL.md` directly.

## Development harness

- Artifact map: `docs/README.md`.
- OpenCode commands live in `.opencode/commands/`: `/start` (read-only
  status), `/handoff` (writes ignored `docs/STATE.md`), `/check` (canonical
  checks via `verifier`) and `/review` (exact `base..head` via `reviewer`).
- Project agents live in `.opencode/agents/`: primary `orchestrator` (the
  project default) coordinates work and does not implement; `implementer`
  makes approved scoped changes; `reviewer` and `verifier` are read-only.
  They inherit the session model and have edit/subagent restrictions in
  `.opencode/opencode.json`.
- `docs/STATE.md` is a compact ignored recovery snapshot, not a tracked task
  ledger. `docs/superpowers/` holds tracked specs and plans. `docs/decisions/`
  holds durable rationale.

## Verification

- Canonical local checks: `python3 scripts/check.py` (Python compile, full
  unit tests including `tests/test_harness.py`, ASCII scan of tracked and
  untracked non-ignored text files, `git diff --check`).
- Add `--build` when native helper sources changed, and `--gui` when a GUI
  session environment is available and the environment doctor is relevant.
- Scratch GUI smoke tests for changed behavior, using only test windows and
  temporary paths you created.

Report exact command result lines. Do not claim success from an exit code
alone when the UI change must also be verified with a screenshot.

## Safety constraints

- Agent-launched GUI work is virtual by default: start or verify the current
  session's virtual session with `vsession.py start` and launch its apps with
  `vsession.py run -- ...`. Touch the user's real desktop only when the user
  explicitly asks about their real screen, an already-running real window or
  another real-session action, using `COMPUTER_USE_TARGET=real` on that
  command. Never move the real pointer or type into real windows by default.
- Virtual state is fail-closed and explicit: helpers never auto-start a
  virtual session, and stale/failed/dead virtual state errors out with state
  and log paths instead of falling back to the real desktop. Stop your own
  scratch sessions with `vsession.py stop`; `vsession.py list` only helps find
  your own leftovers. Never stop, signal, modify or delete another session's
  virtual state, sockets or processes. `vsession.py stop` must keep verifying
  ownership, uid, start time and the exact
  `COMPUTER_USE_VIRTUAL_SESSION=<session id>` marker before signalling; do not
  bypass those checks.
- In a virtual session `ukey.py` sends keyboard input through `kwinpointer
  keys` on the virtual display with the virtual US layout; it must never open
  `/dev/uinput` or call the real `org.kde.keyboard` layout service, and it has
  no virtual fallback to uinput. Real-mode `ukey.py` keeps its `/dev/uinput`
  behavior.
- Never launch Spectacle. Use `shot.py` (KWin ScreenShot2) for capture;
  `look.py` is a compatible wrapper for existing commands.
- `ui.py` click, scroll, drag and move use the real shared pointer, leave it
  at the action endpoint, and move the overlay ownership indicator there; they
  do not restore the pointer or hide the overlay. The overlay is strictly an
  indicator, never a second cursor: only `ui.py` real-pointer actions may move
  or trigger indicator effects, sending internal commands directly to the
  daemon socket. Manual indicator movement or click is forbidden for agents,
  demos and verification; there is no public CLI command for it. The overlay
  daemon starts hidden and draws nothing at its fallback point; the first move
  on an unpositioned daemon snaps unconditionally to its target (even after
  explicit show) and sets `positioned=1`, a later move after an idle hide
  animates from the last known position, clicks/scrolls
  auto-glide the pointer and indicator before acting when daemon state is
  positioned (snapping when unknown/fresh or tiny), and drags synchronize the
  indicator before and during the background kwinpointer process with
  smoothstep motion. Glide starts from the daemon's last known
  indicator/pointer point and can jump if the real pointer moved outside
  `ui.py` actions or after overlay-only `find`/`--x11-silent` actions;
  `move-at`/`move-pixel --ms 0` snaps directly to the target. Consecutive
  click/scroll/move commands keep the same simple CLI and output; glide
  failure falls back to an instant move plus the action with a warning, and
  post-ready `move-path` failure/timeout/interruption sends best-effort
  internal `move-cancel` so the indicator stops at its current animated point.
  `ui.py highlight-at X Y W H [--padding N] [--grow-ms N] [--hold-ms N]
  [--fade-ms N]` and `ui.py highlight-pixel PX PY PW PH [same]` draw a
  cursor-driven animated selection highlight over a root or mapped pixel box
  (default 6 px base padding plus 4 extra px right/bottom, grow/hold/fade
  defaults 500/1200/300 ms). `--padding` is 0..1024, padded width/height must
  be at most 8192, and root x/y must be at most 1000000. After validation they
  glide the real pointer to the padded top-left with the adaptive quick glide
  (snapping when the start is unknown or tiny), then launch motion-only
  `kwinpointer move-path` from top-left to bottom-right for the grow duration,
  wait for its ready line, and send raw daemon `highlight` plus raw daemon
  `move` so the growing rectangle, pointer and indicator move in smoothstep
  sync. They never send button, click, drag, scroll or key events, and the
  pointer stays at the bottom-right. Best-effort raw `highlight-cancel` and
  `move-cancel` cleanup runs on move-path failure, timeout or interruption;
  the daemon may auto-start via `cursorctl.py status` for the start placement.
  A new highlight replaces the active one, the highlight is excluded from
  screenshots by default, and `hide`/`quit` cancel it.
  Use `ui.py` real-pointer actions only for verification and demos. Move the pointer only deliberately
  for the task, never race the user's mouse, and use the optional
  `--x11-silent` path only when requested.
  `cursorctl.py` is lifecycle/identity only (`status`, `show`, `hide`,
  `label`, `quit`). `ukey.py type` leaves the US layout active by
  default; use `--restore-layout` only when restoration is wanted.
- Keep overlays hidden or cleanly stopped after scratch tests. For scratch
  tests, capture the user's original pointer position and keyboard layout
  beforehand and restore them manually during cleanup. Clean scratch daemons,
  sockets, pid files and test dialogs; close only processes you started.
- Do not start Steam or modify real game files, Steam appmanifests, Lutris
  configuration or real profiles. Use isolated Wine/Proton prefixes under
  `/tmp/opencode/` when a Wine app is needed.
- Do not touch another session's `/tmp` evidence or runtime sockets.
- Never put secrets, tokens, credentials or personal absolute paths in
  tracked files.
- Do not bypass permission denials.

## Architecture notes

- `skill/SKILL.md`: operational instructions, routes, traps and helper
  examples.
- `skill/scripts/ui.py`: primary stateful workflow and pixel-to-root mapping;
  real shared-pointer click, scroll, drag and move (`move-at`/`move-pixel`)
  by default with `pointer_left` output, optional `--x11-silent` X11 click
  path, best-effort overlay updates through direct daemon-socket commands
  (auto-starting via `cursorctl status` only for the placement move). Clicks
  and scrolls auto-glide pointer and indicator to the target before acting
  when raw daemon state reports `positioned=1` and a known start (adaptive 120
  to 260 ms smoothstep, snap for tiny distance or unknown/unpositioned fresh
  state; glide failure warns and falls back to instant move plus action), then
  play button-specific pulse or scroll chevrons. `move-path --ready` plus a
  direct daemon-socket move for the full duration keeps click/scroll/move glide
  and background-drag animation synchronized using kwinpointer's readiness
  marker; `state` reports target position while animating and `move-cancel`
  stops animation at the current point without jumping (best-effort cleanup
  after post-ready move-path failure/timeout/interruption). Glide starts from
  the daemon's last known indicator/pointer point and can jump after external
  pointer moves or overlay-only `find`/`--x11-silent` actions; `--ms 0` snaps.
  Highlight commands reuse that glide to the padded top-left, then run a
  motion-only `kwinpointer move-path` top-left to bottom-right for `grow_ms`,
  and at ready send raw `highlight` and raw `move` for synchronized highlight
  growth, pointer and indicator motion; post-ready failure, timeout or
  interruption sends best-effort raw `highlight-cancel` and `move-cancel`.
  Stable post-shot diffs; no automatic pointer restore and no manual indicator
  movement path. `map` builds an element map from the last shot state without
  taking a screenshot or modifying state (writes `maps/map-<hash>.png` and
  `maps/last-map-<hash>.json`; `--out` overrides only the PNG) and
  `click-map N` clicks element N center through the click-pixel pipeline,
  refusing missing or stale maps with a UIError asking to rerun `ui.py map`.
- `skill/scripts/element_map.py`: pure element-map module (standard library
  and Pillow only): AT-SPI/OCR parsing, simple edge-based CV candidate pass,
  merge/order/limit, numbered overlay drawing, text/JSON formatting and shot
  state snapshot/match helpers.
- `skill/scripts/vsession.py`: per-agent headless virtual KDE session manager
  (`start`, `status`, `list`, `env`, `run`, `stop`, internal `_bootstrap`).
  State lives under `/tmp/opencode/computer-use/vsessions/<safe>-<digest8>/`
  (mode 0700) with `session.json`, `env.json` (mode 0600), private
  `run`/`config`/`cache`/`state`/`data`/`logs`; the exported
  `XDG_RUNTIME_DIR` is a short `/tmp/opencode/v<digest8>` symlink to the
  session's `run` directory so socket paths stay within the Unix limit;
  per-session locks live outside the session directory under `.locks/`.
  `start` is idempotent and reuses a
  live session; `status` exits 0 only when live; `run` requires a live session
  and returns the child's exit status; `stop` is idempotent and terminates
  only verified owned/recorded and exact-marker processes. It starts headless
  `kwin_wayland --virtual --xwayland` with a private D-Bus and AT-SPI bus; no
  auto-start, no background reaper, fail-closed stale/failed state.
- `skill/scripts/vsession_lib.py`: shared virtual-session state names,
  cursor-style session key/directory/lock helpers, `/proc` ownership and exact
  marker checks, session status/stale classification and authoritative
  `env.json` loading.
- `skill/scripts/session_env.py`: resolves the active target at Python entry
  points before real plasmashell lookup. Precedence is explicit
  `COMPUTER_USE_TARGET` (`auto` default, `real`, `virtual`), then the
  `COMPUTER_USE_VIRTUAL_SESSION=<id>` marker, then auto discovery of a live
  virtual session for the current session, then the real-desktop fallback.
  `COMPUTER_USE_TARGET=real` replaces injected virtual display/runtime/D-Bus
  and private XDG values with real desktop values and removes the marker;
  stale/failed/dead virtual state fails closed instead of falling back to the
  real desktop. Real fallback fills missing KDE display/session variables from
  the same-UID `plasmashell` `/proc` environment without overriding existing
  values; a missing `plasmashell` is a no-op. It also provides the state
  namespace helpers used by `ui.py`, `shot.py` and `ocr.py` so virtual and
  real click/shot/OCR state stay separate.
- `skill/scripts/shot.py`: primary KWin ScreenShot2 desktop and X11 window
  capture, crops, changed-region diffs, JSON, settle/wait-change and regions.
  Default desktop capture uses the session daemon `capture` command, which
  excludes the overlay and any highlight without hiding them; `--show-overlay`
  includes them.
- `skill/scripts/look.py`: compatibility wrapper re-exporting `shot.py`
  helpers and delegating its CLI to `shot.main()`.
- `skill/scripts/cursorctl.py`: per-session overlay indicator lifecycle and
  identity client. Public CLI commands are `status`, `show`, `hide`, `label`
  and `quit` only. The daemon Unix protocol keeps internal `move`,
  `move-cancel`, `click`, `scroll`, `drag-*`, `highlight`/`highlight-cancel`
  commands and the `state` query (`positioned=0|1`, `highlight=0|1`) for
  `ui.py` actions, but they are not exposed on the CLI; there is no manual
  indicator cursor path. `ui.py` sends `highlight` and best-effort
  `highlight-cancel` cleanup on highlight failure; a new highlight replaces
  the active one, and explicit `hide` or `quit` cancels it. Idle auto-hide
  only hides the main indicator and leaves an active highlight running.
- `skill/scripts/cursor-daemon.c`: overlay indicator daemon source with a
  320x88 surface at buffer scale 2, tip/center (44,44), soft radial halo,
  thin colored ring and compact label pill (no second arrow), movement trail,
  button-specific click rings, directional scroll chevrons, dashed drag state
  with final pulse, a separate click-through `computer-use-highlight`
  layer-surface (empty input region, buffer scale 1) drawing the session-color
  rounded border/glow/fill/corner-accent highlight with grow/hold/fade
  animation synchronized to cursor-driven selection motion (replaced by a new
  highlight, destroyed on finish/`hide`/`quit`; idle auto-hide leaves it
  running),
  `state` (`positioned=0|1`, `highlight=0|1`, target x/y while animating),
  `move-cancel` (stop animation at current point without jump) and GIO D-Bus
  `capture`, starts hidden (configure does not draw at the default point,
  first move of an unpositioned daemon snaps unconditionally to target even
  after explicit show and sets positioned; later move after idle hide animates
  from last known position) with smoothstep move
  easing matching kwinpointer drags and move-path, compiled to
  `skill/scripts/xwaylandvideobridge`. Keep the output basename
  `xwaylandvideobridge`; KWin resourceClass and Snowhush's filter depend on
  it. Do not rename it. Existing protocol commands stay backward compatible.
- `skill/scripts/ax.py`: AT-SPI accessibility helper.
- `skill/scripts/ocr.py`: OCR wrapper for the bundled Tesseract runtime with
  PATH fallback; uses the namespaced session state path in virtual mode.
- `skill/scripts/doctor.py`: environment self-check that resolves the target
  through `session_env.py` and reports `PASS session_target: target=virtual
  session=<id> state_dir=<path>` when the virtual marker is set or
  `PASS session_target: target=real` otherwise. `vsession.py` is a required
  helper binary.
- `skill/scripts/xwin.c`, `kwinpointer.c`, `ukey.py`: X11, shared-pointer and
  keyboard helpers. `kwinpointer` is the primary shared-pointer input for
  `ui.py`, supports `scroll VERTICAL [HORIZONTAL]` in wheel notches (10
  fake-input axis units per notch, positive down/right, negative up/left) and
  left-button `drag X1 Y1 X2 Y2 [ms] [--ready]` and
  `move-path X1 Y1 X2 Y2 [ms] [--ready]` (default 350 ms, range 0 to 600000);
  `--ready` prints and flushes `ready` after the press roundtrip for drag or
  after the explicit start move for move-path, just before motion. Existing
  `move` stays unchanged. `keys [--delay MS] COMBO...` sends batched KWin
  fake-input keyboard presses/releases on the current `WAYLAND_DISPLAY`; each
  combo is `+`-joined positive Linux evdev key codes.
  `ukey.py type` leaves US layout active by default; `--restore-layout`
  restores the previous layout in real mode. In virtual mode `ukey.py` uses
  `kwinpointer keys` and the virtual KWin US layout, reports `layout=us
  restored=False`, accepts `--no-layout-switch`/`--restore-layout` without
  touching real settings, and never opens `/dev/uinput` or calls the real
  `org.kde.keyboard` service.
- `skill/scripts/build.sh`: helper build script.
- `skill/vendor/tesseract/`: bundled Tesseract 5.5.6 Linux x86_64 runtime,
  language data, README and Apache-2.0 license.

## Style

- Tracked docs, scripts and code are English and ASCII only.
- Use ASCII hyphens, not em dashes or en dashes. No emoji.
- Preserve existing safety warnings and tested-environment notes when editing
  documentation.

## Git hygiene

- Do not commit generated helper binaries (`xwin`, `kwinpointer`,
  `xwaylandvideobridge`, `cursor-daemon`), `__pycache__` or `*.pyc` files.
- Do not commit screenshots, logs, temporary scripts or test artifacts.
- Track source files, generated protocol C/H/XML, `build.sh`, scripts,
  `SKILL.md` and the bundled `vendor/tesseract` files including its README and
  LICENSE.
- Do not make git remote calls or publish without the primary workflow's
  approval.
