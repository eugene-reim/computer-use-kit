# Highlight cursor-drag addendum

**Goal:** Make visual highlight look like a mouse selection: real pointer
glides to the padded box top-left, then moves smoothly to bottom-right in sync
with the growing highlight rectangle, without any button/click/drag events.

## Behavior

- `ui.py highlight-at` / `highlight-pixel`:
  1. Validate/map/pad box as now.
  2. If daemon/pointer start is known, glide pointer to padded box top-left
     (existing adaptive quick glide, snap when tiny/unknown); if no pointer
     start, snap to top-left.
  3. Launch `kwinpointer move-path x0 y0 x1 y1 grow_ms --ready` (motion only;
     no button events), wait readiness, then send raw daemon `highlight` and
     raw daemon `move x1 y1 grow_ms` together so highlight growth, pointer and
     indicator are synchronized with smoothstep.
  4. Wait for kwinpointer completion; pointer remains at bottom-right; hold/fade
     continues in daemon. No click/scroll/drag events; only pointer motion.
  5. On failure/timeout/interrupt: best-effort raw `highlight-cancel` and
     `move-cancel`, propagate error; preserve cleanup semantics.
- Pointers/indicator must not be moved by highlight before the real pointer
  path starts; no manual overlay-only cursor path.
- Tests: highlight command now calls kwinpointer move-path (motion only, no
  click/buttons), glide-to-start, ready sync, highlight+move daemon commands,
  failure cleanup/cancel, no drag/button events; update CLI output unchanged.
- Docs: highlight is visual selection driven by real pointer motion; no
  button/click/drag events; pointer ends at bottom-right.
- Live demo: cursor visibly drags selection rectangle; scratch widget receives
  motion only (no button/key/wheel/drag); restore pointer/layout, cleanup.
