#!/usr/bin/env python3
"""Discover display and session variables from the live plasmashell process."""
import os
import stat
from pathlib import Path

SESSION_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "XAUTHORITY",
    "XDG_CURRENT_DESKTOP",
)
SESSION_KEY_SET = frozenset(SESSION_KEYS)


def _parse_environ(data):
    values = {}
    for item in data.split(b"\0"):
        if not item or b"=" not in item:
            continue
        key_raw, value_raw = item.split(b"=", 1)
        try:
            key = key_raw.decode("utf-8")
            value = value_raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if key in SESSION_KEY_SET and value and key not in values:
            values[key] = value
    return values


def _owned_dir(entry, uid):
    try:
        st = entry.stat()
    except OSError:
        return False
    return st.st_uid == uid and stat.S_ISDIR(st.st_mode)


def session_environ(proc_root=Path("/proc"), uid=None):
    """Return discovered session values from the user's plasmashell."""
    root = Path(proc_root)
    if uid is None:
        uid = os.getuid()
    try:
        entries = list(root.iterdir())
    except OSError:
        return {}
    pids = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pids.append((int(entry.name), entry.name, entry))
    pids.sort(key=lambda item: (item[0], item[1]))
    values = {}
    for _, _, entry in pids:
        if not _owned_dir(entry, uid):
            continue
        try:
            comm = (entry / "comm").read_text(
                encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if comm != "plasmashell":
            continue
        try:
            data = (entry / "environ").read_bytes()
        except OSError:
            continue
        for key, value in _parse_environ(data).items():
            if key not in values:
                values[key] = value
    return values


def ensure_session_env(env=None, proc_root=Path("/proc"), uid=None):
    """Fill missing session variables in env without overriding values."""
    if env is None:
        env = os.environ
    for key, value in session_environ(proc_root=proc_root, uid=uid).items():
        env.setdefault(key, value)
    return env
