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

## Verification

Run relevant checks after changes:

- Build helpers: `skill/scripts/build.sh`
- Compile-check Python:
  `python3 -m py_compile skill/scripts/*.py` then remove generated
  `skill/scripts/__pycache__/`
- Unit tests: `python3 -m unittest discover -s tests -v`
- ASCII scan of docs and sources (expected no output):
  `rg -n --pcre2 '[^\x00-\x7F]' README.md AGENTS.md LICENSE install.sh .gitignore skill/SKILL.md skill/scripts/*.py skill/scripts/*.c skill/scripts/*.h skill/scripts/*.xml skill/scripts/*.sh skill/vendor/tesseract/README tests/*.py docs/superpowers/specs/*.md docs/superpowers/plans/*.md`
- Environment self-check with a GUI session environment:
  `WAYLAND_DISPLAY=wayland-1 XDG_RUNTIME_DIR=/run/user/1000 skill/scripts/doctor.py`
- Scratch GUI smoke tests for changed behavior, using only test windows and
  temporary paths you created.

Report exact command result lines. Do not claim success from an exit code
alone when the UI change must also be verified with a screenshot.

## Safety constraints

- Never launch Spectacle. Use `look.py` (KWin ScreenShot2) for capture.
- The borrowed-pointer fallback must always restore the saved shared pointer
  position; do not leave the pointer moved.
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
- `skill/scripts/ui.py`: primary stateful workflow and pixel-to-root mapping.
- `skill/scripts/look.py`: fast KWin ScreenShot2 desktop and X11 window
  capture, crops and changed-region diffs.
- `skill/scripts/cursorctl.py`: per-session overlay client.
- `skill/scripts/cursor-daemon.c`: overlay daemon source, compiled to
  `skill/scripts/xwaylandvideobridge`. Keep the output basename
  `xwaylandvideobridge`; KWin resourceClass and Snowhush's filter depend on
  it. Do not rename it.
- `skill/scripts/ax.py`: AT-SPI accessibility helper.
- `skill/scripts/ocr.py`: OCR wrapper for the bundled Tesseract runtime with
  PATH fallback.
- `skill/scripts/doctor.py`: environment self-check.
- `skill/scripts/xwin.c`, `kwinpointer.c`, `ukey.py`: X11, shared-pointer and
  keyboard helpers.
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
