#!/usr/bin/env python3
"""Compatibility wrapper for shot.py.

Re-exports the historical look.py helpers and delegates the CLI to shot.main.
"""
import sys

from shot import (
    MAPPING,
    OUT_DIR,
    STATE_DIR,
    ShotError,
    X,
    XWindowAttributes,
    _capture_workspace_raw,
    _overlay_cmd,
    capture_window,
    capture_workspace,
    capture_workspace_daemon,
    capture_workspace_direct,
    cmd_changed,
    cmd_desktop,
    cmd_window,
    compare_and_emit,
    default_session,
    emit_image,
    main,
    metadata,
    overlay_hidden,
    overlay_socket_path,
    save_pil,
    xinfo,
)


if __name__ == '__main__':
    sys.exit(main())
