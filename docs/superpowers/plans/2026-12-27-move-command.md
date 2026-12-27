# Move command implementation plan

**Goal:** Add point-to-point shared-pointer movement with synchronized overlay indicator.

**Spec:** real-pointer design plus this addendum:
- `kwinpointer move-path X1 Y1 X2 Y2 [ms] [--ready]`: move real pointer from explicit start to end with smoothstep and optional ready marker before motion; keep existing `move` command.
- Daemon tracks whether it has ever been positioned; first move from hidden snaps to target, later moves when hidden after idle animate from last known position.
- `ui.py move-at X Y [--ms N]` and `move-pixel PX PY [--ms N]`:
  - default 350ms, validate 0..600000;
  - ms=0 or no known daemon position snaps pointer and indicator to target;
  - otherwise read daemon state start position, launch kwinpointer move-path with --ready, then send raw daemon move to target with full ms for synchronized smoothstep trail;
  - best-effort overlay, pointer stays at endpoint, stable post-shot/--no-shot;
  - concise output `move method=shared-pointer start=...,end=...,ms=... pointer_left=...`.
- Tests for CLI validation/mapping, sync order, ready timeout/failure cleanup, hidden-after-idle animation, snap behavior; docs updates.
- Live demo between several screen points with indicator trail; restore pointer/layout and clean state.
