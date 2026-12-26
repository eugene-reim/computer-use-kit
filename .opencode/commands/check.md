---
description: Run canonical computer-use-kit verification checks
agent: verifier
subagent: true
---

Run the canonical checks for the current revision from the repository root:

`python3 scripts/check.py $ARGUMENTS`

Use `--build` when native helper sources changed. Use `--gui` only when a GUI
session environment is available and the change needs the environment doctor.

Do not skip, narrow or replace a check. Keep full logs in scratch files if
they are large. Report the revision, commands, exit codes and exact result lines
(`check=PASS`, test `OK`, `ascii_scan=OK`, and any failures). A failed,
canceled or unfinished check is not a passing check. Do not claim success
without evidence and do not commit as part of this command.
