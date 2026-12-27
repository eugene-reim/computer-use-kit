# Visual highlight design

## Intent

Add an explicitly invoked, purely visual animated highlight rectangle over a
screen area found by the model or requested by the user ("find ..."). It must
not move the real pointer or emit clicks, drags, scrolls or any system input.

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
- Modern style: session-color thin rounded border, soft outer glow,
  low-alpha translucent fill, small corner accents; no duplicate pointer arrow
  and no movement of the main ownership indicator/label.
- Default desktop screenshots exclude the highlight (daemon capture hides
  caller windows; direct fallback hides transparency surfaces); explicit
  `--show-overlay` may include it for verification.

## CLI and protocol

- `ui.py highlight-at X Y W H [--padding N] [--grow-ms N] [--hold-ms N] [--fade-ms N]`
- `ui.py highlight-pixel PX PY PW PH [same options]` maps through the last
  explicit `ui.py shot` state (top-left pixel coords + width/height).
- No pointer motion, no kwinpointer calls, no click/scroll/drag events.
- Explicit highlight command may auto-start the session daemon, but must not
  move/show the main indicator at its fallback point.
- Internal daemon command `highlight X Y W H grow_ms hold_ms fade_ms` (and
  optional `highlight-cancel`); new highlight replaces an active one.
- Keep output simple ASCII: `highlight root=x,y,w,h grow_ms=... hold_ms=... fade_ms=...`.

## Workflow

When the user asks to find/highlight something, the model locates the target
(vision/OCR/AT-SPI), obtains a bounding box and calls `highlight-pixel` or
`highlight-at`. The call is visual only and does not affect application state.

## Verification

- Unit tests for CLI validation/mapping/protocol/no kwinpointer invocation.
- Daemon compile/harness checks for highlight command/surface lifecycle.
- Live scratch window: run highlight over a widget; capture mid-animation with
  `shot.py --show-overlay` showing animated rectangle; confirm default shot
  excludes it; confirm scratch window receives no input events and pointer
  unchanged; restore/clean state; run `python3 scripts/check.py --build --gui`.
