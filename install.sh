#!/bin/sh
# Build helper binaries and link the computer-use skill into OpenCode.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SKILL="$ROOT/skill"
CONFIG_HOME=${XDG_CONFIG_HOME:-"$HOME/.config"}
SKILLS_DIR="$CONFIG_HOME/opencode/skills"
LINK="$SKILLS_DIR/computer-use"

"$SKILL/scripts/build.sh"

mkdir -p "$SKILLS_DIR"

if [ -e "$LINK" ] && [ ! -L "$LINK" ]; then
    printf 'Refusing to replace existing non-symlink path: %s\n' "$LINK" >&2
    printf 'Move it aside manually, then rerun install.sh.\n' >&2
    exit 1
fi

ln -sfn "$SKILL" "$LINK"

printf 'Installed computer-use helper binaries and linked:\n'
printf '  %s -> %s\n' "$LINK" "$SKILL"
printf 'Run the environment self-check next:\n'
printf '  %s/scripts/doctor.py\n' "$SKILL"
