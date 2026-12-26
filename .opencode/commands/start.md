---
description: Load live computer-use-kit state and next step
---

Read-only startup. Reconcile the current branch, HEAD and working tree with
`docs/STATE.md` if present. Treat a mismatched snapshot as historical. Do not
load implementation skills or start work yet.

Reuse the collected Git output. Report branch, working tree state, active
task, last applicable verification, blockers and exact next action. Mark
unknowns explicitly.

Do not modify files or start implementation.

!`git status --short --branch`
!`git log -3 --oneline`
