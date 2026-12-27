#!/usr/bin/env python3
"""Discover display and session variables from the live plasmashell process."""
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import vsession_lib
from vsession_lib import MARKER, VIRTUAL_ENV_KEYS, VirtualSessionError

SESSION_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "XAUTHORITY",
    "XDG_CURRENT_DESKTOP",
)
SESSION_KEY_SET = frozenset(SESSION_KEYS)


class SessionEnvError(RuntimeError):
    pass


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


def state_session_key(session, env=None):
    if env is None:
        env = os.environ
    marker = env.get(MARKER)
    if not marker:
        return session
    return "%s\0virtual:%s" % (session, marker)


def session_state_digest(session, env=None):
    key = state_session_key(session, env)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def state_namespace_suffix(session, env=None):
    if env is None:
        env = os.environ
    if not env.get(MARKER):
        return ""
    key = state_session_key(session, env)
    return "-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _state_log_text(session, root):
    state_path = vsession_lib.session_dir(session, root)
    log_path = state_path / "logs" / "kwin.log"
    record = vsession_lib.read_session_record(session, root)
    if isinstance(record, dict):
        paths = record.get("paths")
        if isinstance(paths, dict):
            value = paths.get("kwin_log")
            if isinstance(value, str) and value:
                log_path = value
    return "state=%s log=%s" % (state_path, log_path)


def _apply_virtual(env, session_id, root, proc_root, uid):
    try:
        values = vsession_lib.load_virtual_env(
            session_id, root, proc_root, uid)
    except VirtualSessionError as exc:
        raise SessionEnvError(str(exc)) from None
    for key in VIRTUAL_ENV_KEYS:
        env.pop(key, None)
    env.pop("WAYLAND_SOCKET", None)
    for key, value in values.items():
        if key in VIRTUAL_ENV_KEYS:
            env[key] = value
    env[MARKER] = session_id


def _apply_real(env, marker_id, root, proc_root, uid):
    if marker_id:
        env_path = vsession_lib.session_dir(marker_id, root) / "env.json"
        try:
            data = json.loads(env_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        virtual_values = {}
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(key, str) and isinstance(value, str):
                    virtual_values[key] = value
        if virtual_values:
            for key, value in virtual_values.items():
                if env.get(key) == value:
                    env.pop(key, None)
        else:
            for key in VIRTUAL_ENV_KEYS:
                env.pop(key, None)
        for key in vsession_lib.PRIVATE_XDG_KEYS:
            env.pop(key, None)
    env.pop(MARKER, None)
    for key, value in session_environ(
            proc_root=proc_root, uid=uid).items():
        env.setdefault(key, value)


def apply_session_env(env=None, proc_root=Path("/proc"), uid=None,
                      state_root=None):
    if env is None:
        env = os.environ
    if state_root is None:
        root = vsession_lib.STATE_ROOT
    else:
        root = Path(state_root)
    raw_target = env.get("COMPUTER_USE_TARGET")
    target = "auto" if raw_target is None else raw_target
    if target not in ("auto", "real", "virtual"):
        raise SessionEnvError(
            "invalid COMPUTER_USE_TARGET=%r: expected auto, real or virtual"
            % (raw_target,))
    marker_id = env.get(MARKER) or None
    if target == "real":
        _apply_real(env, marker_id, root, proc_root, uid)
        return env
    if target == "virtual":
        session_id = marker_id or vsession_lib.resolve_session_id(None, env)
        _apply_virtual(env, session_id, root, proc_root, uid)
        return env
    if marker_id:
        _apply_virtual(env, marker_id, root, proc_root, uid)
        return env
    session_id = vsession_lib.resolve_session_id(None, env)
    status = vsession_lib.session_status(session_id, root, proc_root, uid)
    if status == "running":
        _apply_virtual(env, session_id, root, proc_root, uid)
        return env
    if status != "absent":
        raise SessionEnvError(
            "virtual session %s is %s; %s"
            % (session_id, status, _state_log_text(session_id, root)))
    for key, value in session_environ(
            proc_root=proc_root, uid=uid).items():
        env.setdefault(key, value)
    return env


def ensure_session_env(env=None, proc_root=Path("/proc"), uid=None,
                       state_root=None):
    """Fill session variables using virtual target resolution or plasmashell."""
    try:
        return apply_session_env(
            env=env, proc_root=proc_root, uid=uid, state_root=state_root)
    except SessionEnvError as exc:
        print("session_env: error: %s" % exc, file=sys.stderr)
        raise SystemExit(1)
