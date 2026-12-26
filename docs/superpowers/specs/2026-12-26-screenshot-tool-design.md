# Screenshot tool design

## Intent

Build a project-owned screenshot tool for computer-use-kit that excludes the
current session overlay by default without hiding or flickering it, includes
it only on explicit request, and adds workflow features that reduce agent
round trips: JSON output, stable-frame waiting, change waiting and multi-region
diffs.

## Goals

- Default desktop capture excludes the current session overlay without
  hide/show and without changing overlay visibility or idle state.
- `--show-overlay` includes the overlay explicitly.
- `shot.py` is the primary CLI/library; `look.py` remains a compatible wrapper
  and executable for `ui.py`, `doctor.py` and existing docs.
- Add `--json`, `--settle SECONDS`, `--wait-change SECONDS` and
  `--regions N` for `changed`.
- Keep existing metadata lines and `ui.py` behavior unchanged by default.

## Non-goals

- Native Wayland window enumeration or relative window coordinates.
- Mouse wheel and drag support.
- Excluding overlays of other sessions; KWin filters only the caller process.
- Changing the overlay visual design.

## Architecture

### Capture backends

`shot.py` owns capture selection:

1. **Daemon backend (default):** connect to the current session cursor daemon
   Unix socket using the same naming as `cursorctl.py`; send `capture\n`; read
   one header line `ok capture width=W height=H stride=S format=F\n` followed
   by exactly `stride * height` raw bytes. The daemon calls KWin ScreenShot2
   from its own process with `hide-caller-windows=true`, so KWin filters the
   daemon's layer surface from the frame without hiding it. Decode format 16
   (RGBA) and 4/5 (BGRA) like the existing KWin capture path.
2. **Direct backend:** existing Python Gio KWin ScreenShot2 call. Used for
   `--show-overlay` with `hide-caller-windows=false`, and as fallback when the
   daemon socket is missing, old, or returns an error. Fallback uses the
   existing `overlay_hidden` hide/show context so old daemons keep working.

`capture_workspace(session, show_overlay=False, settle=0.0)` returns a PIL RGB
image. `--show-overlay` never hides the overlay.

### Daemon capture command

`cursor-daemon.c` gains a `capture` command implemented with Gio D-Bus:
- call `org.kde.KWin.ScreenShot2.CaptureWorkspace` with options
  `include-cursor=false`, `native-resolution=false`,
  `hide-caller-windows=true`;
- read the returned pipe fd into a buffer;
- send the text header and raw bytes on the existing client socket;
- on failure send `err capture <message>\n` and keep the daemon running.

`build.sh` links the daemon with `gio-2.0` in addition to existing libraries.

### CLI and compatibility

`shot.py` supports the existing subcommands and options:
- `desktop [--session ID] [--show-overlay] [--max-width W] [--out PATH] [--png] [--json] [--settle SECONDS]`
- `window XID [--max-width W] [--crop X,Y,W,H] [--out PATH] [--png] [--json]`
- `changed XID|desktop [--session ID] [--show-overlay] [--max-width W] [--out PATH] [--png] [--json] [--settle SECONDS] [--wait-change SECONDS] [--regions N]`

Default output remains the existing metadata line plus `changed=...` lines.
`--json` prints one JSON object with fields: `path`, `root_x`, `root_y`,
`full_w`, `full_h`, `crop_x`, `crop_y`, `crop_w`, `crop_h`, `view_w`,
`view_h`, `scale`, `mapping`, `source`, `xid`, `overlay_included`, and for
`changed`: `changed`, `bbox`, `timeout`, and `regions` only when `--regions`
is requested. `--regions N` requires N >= 2; `changed=no`, first and resize
modes return an empty `regions` list when `--regions` is requested.

`look.py` re-exports the existing public helpers (`overlay_socket_path`,
`overlay_hidden`, `capture_workspace`, etc.) and delegates its CLI to
`shot.main()`.

### Settle, wait-change and regions

- `--settle SECONDS`: capture repeatedly until two consecutive raw frames are
  identical or timeout; use the last frame. Supported for desktop captures.
- `--wait-change SECONDS` on `changed`: compare against the stored baseline
  until a difference appears or timeout; emit the diff or `changed=no` with
  timeout metadata. Baseline updates follow existing `changed` semantics.
- `--regions N` (N >= 2) on `changed`: compute changed-pixel mask, group into
  up to N padded bounding boxes (merge nearby boxes), write one crop per
  region and emit JSON with a `regions` list of objects with flattened keys
  (`path`, `bbox`, `root_x`, `root_y`, `full_w`, `full_h`, `crop_x`, `crop_y`,
  `crop_w`, `crop_h`, `view_w`, `view_h`, `scale`, `mapping`). Top-level
  metadata mirrors the primary region. If only one region remains, keep the
  single-image behavior. `regions` appears only when `--regions` is
  requested; `changed=no`, first and resize modes return `regions: []` when
  requested. `--regions` implies JSON output.

## Verification

- Unit tests with a fake daemon Unix socket for header/payload decoding,
  error fallback and `--show-overlay` selection.
- Unit tests for JSON output, settle/wait-change timing with injected capture
  functions, and multi-region detection on synthetic images.
- `python3 scripts/check.py --build` compiles the daemon and runs all tests.
- Live smoke: daemon capture succeeds, overlay remains visible (`hidden=0`)
  during/after capture, default capture excludes overlay, `--show-overlay`
  includes it, and `look.py` compatibility commands still work.
