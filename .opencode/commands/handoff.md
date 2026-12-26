---
description: Persist compact recovery state for a fresh session
---

Reconcile Git and the current task state. Do not repeat successful checks or
start new work.

- Update ignored `docs/STATE.md` with branch/HEAD, task phase, committed and
  uncommitted changes, last applicable verification result lines, scratch
  artifact paths, blockers and exact next action.
- Keep it compact, not a chronology. Do not publish machine-specific details,
  secrets or raw logs.
- Do not stage, commit, push or merge.
- Report current status and exact continuation instructions.
