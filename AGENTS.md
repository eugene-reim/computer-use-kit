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

- Never launch Spectacle. Use `shot.py` (KWin ScreenShot2) for capture;
  `look.py` is a compatible wrapper for existing commands.
- The borrowed shared-pointer path (click fallback, scrolls and drags) must
  always restore the saved shared pointer position and re-show the hidden
  overlay; do not leave the pointer moved or the overlay hidden.
- Keep overlays hidden or cleanly stopped after scratch tests. Clean scratch
  daemons, sockets, pid files and test dialogs; close only processes you
  started.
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
  X11-or-borrowed click selection, always-borrowed scroll/drag commands with
  saved-pointer restore reporting and stable post-shot diffs.
- `skill/scripts/session_env.py`: fills missing KDE display/session variables
  from the same-UID `plasmashell` `/proc` environment at Python entry points;
  existing values always win and a missing `plasmashell` is a no-op.
- `skill/scripts/shot.py`: primary KWin ScreenShot2 desktop and X11 window
  capture, crops, changed-region diffs, JSON, settle/wait-change and regions.
  Default desktop capture uses the session daemon `capture` command, which
  excludes the overlay without hiding it; `--show-overlay` includes it.
- `skill/scripts/look.py`: compatibility wrapper re-exporting `shot.py`
  helpers and delegating its CLI to `shot.main()`.
- `skill/scripts/cursorctl.py`: per-session overlay client.
- `skill/scripts/cursor-daemon.c`: overlay daemon source with GIO D-Bus
  `capture`, compiled to `skill/scripts/xwaylandvideobridge`. Keep the output
  basename `xwaylandvideobridge`; KWin resourceClass and Snowhush's filter
  depend on it. Do not rename it.
- `skill/scripts/ax.py`: AT-SPI accessibility helper.
- `skill/scripts/ocr.py`: OCR wrapper for the bundled Tesseract runtime with
  PATH fallback.
- `skill/scripts/doctor.py`: environment self-check.
- `skill/scripts/xwin.c`, `kwinpointer.c`, `ukey.py`: X11, shared-pointer and
  keyboard helpers. `kwinpointer` supports `scroll VERTICAL [HORIZONTAL]` in
  wheel notches (10 fake-input axis units per notch, positive down/right,
  negative up/left) and left-button `drag X1 Y1 X2 Y2 [ms]` (default 350 ms,
  range 0 to 600000).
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
