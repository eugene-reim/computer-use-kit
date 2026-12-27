# Visual highlight design

## Intent

Add an explicitly invoked animated highlight rectangle over a screen area
found by the model or requested by the user ("find ..."). With the
cursor-drag addendum it looks like a mouse selection: the real pointer glides
to the padded top-left, then moves smoothly to the bottom-right while the
rectangle grows, emitting only pointer motion and never button, click, drag,
scroll or key events.

## Visual design

- A dedicated transparent layer-surface separate from the pointer indicator
  surface, click-through and with empty input region, sized to the highlighted
  rectangle.
- Model box (top-left x,y,width,height) is padded slightly and extended a few
  pixels to the right/bottom so it looks like a selection dragged slightly
  past the element.
- Animation: starts at top-left, grows smoothly to the full padded rectangle
  (selection-like sweep ~450-550 ms), holds ~1.1-1.3 s with a subtle glow
  pulse, then fades out ~250-350 ms and destroys/hides the surface.
- Pointer path: glide the real pointer (and indicator) to the padded top-left
  with the existing adaptive quick glide or snap when the start is unknown or
  tiny; launch motion-only `kwinpointer move-path X0 Y0 X1 Y1 grow_ms --ready`;
  after readiness send raw daemon `highlight` and raw daemon `move X1 Y1
  grow_ms` so smoothstep growth, pointer and indicator stay synchronized. The
  pointer remains at bottom-right; no button/drag/click events.
- Modern style: session-color thin rounded border, soft outer glow,
  low-alpha translucent fill, small corner accents; no duplicate pointer arrow.
- Default desktop screenshots exclude the highlight (daemon capture hides
  caller windows; direct fallback hides transparency surfaces); explicit
  `--show-overlay` may include it for verification.

## CLI and protocol

- `ui.py highlight-at X Y W H [--padding N] [--grow-ms N] [--hold-ms N] [--fade-ms N]`
- `ui.py highlight-pixel PX PY PW PH [same options]` maps through the last
  explicit `ui.py shot` state (top-left pixel coords + width/height).
- Motion-only `kwinpointer move-path` drives the selection; no button,
  click, scroll, drag or key events. Best-effort raw `highlight-cancel` and
  `move-cancel` cleanup runs on failure, timeout or interruption.
- Explicit highlight may auto-start the session daemon for the start
  placement; the indicator follows the real pointer rather than appearing at
  its fallback point.
- Internal daemon command `highlight X Y W H grow_ms hold_ms fade_ms` plus raw
  `move` synchronization and optional `highlight-cancel`; new highlight
  replaces an active one.
- Keep output simple ASCII: `highlight root=x,y,w,h grow_ms=... hold_ms=... fade_ms=...`.

## Workflow

When the user asks to find/highlight something, the model locates the target
(vision/OCR/AT-SPI), obtains a bounding box and calls `highlight-pixel` or
`highlight-at`. The call drives only pointer motion and does not click or
otherwise change application state.

## Verification

- Unit tests for CLI validation/mapping/protocol, glide-to-start, motion-only
  move-path command, ready sync, highlight plus move daemon order, no button
  or click/drag events, unknown/tiny snap and failure/timeout/interruption
  highlight-cancel plus move-cancel cleanup.
- Daemon compile/harness checks for highlight command/surface lifecycle.
- Live scratch window: run highlight over a widget; verify pointer travels
  top-left to bottom-right, capture mid-animation with `shot.py --show-overlay`
  showing animated rectangle; confirm default shot excludes it; confirm
  scratch window receives motion events only and pointer ends at bottom-right;
  restore/clean state; run `python3 scripts/check.py --build --gui`.
