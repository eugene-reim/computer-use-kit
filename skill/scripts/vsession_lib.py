#!/usr/bin/env python3
"""Shared state, process ownership and environment helpers for virtual sessions."""
import hashlib
import json
import os
import re
from pathlib import Path

MARKER = "COMPUTER_USE_VIRTUAL_SESSION"
STATE_ROOT = Path("/tmp/opencode/computer-use/vsessions")
VIRTUAL_ENV_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "AT_SPI_BUS_ADDRESS",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_DATA_HOME",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    MARKER,
)
REQUIRED_ENV_KEYS = (
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)
PRIVATE_XDG_KEYS = (
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_DATA_HOME",
)
LIVE_ENV_KEYS = REQUIRED_ENV_KEYS + PRIVATE_XDG_KEYS
READY_KEYS = (
    "wayland_socket",
    "wayland_protocols",
    "x11",
    "screenshot2",
    "capture",
    "atspi",
)


class VirtualSessionError(RuntimeError):
    pass


def session_key(session):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:48] or "session"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return "%s-%s" % (safe, digest)


def session_dir(session, root=STATE_ROOT):
    return Path(root) / session_key(session)


def lock_path(session, root=STATE_ROOT):
    return Path(root) / ".locks" / (session_key(session) + ".lock")


def resolve_session_id(args_session=None, env=None):
    if args_session:
        return args_session
    if env is None:
        env = os.environ
    value = env.get("OPENCODE_SESSION_ID")
    if value:
        return value
    return "default-session"


def _proc_pid_dir(pid, proc_root):
    return Path(proc_root) / str(int(pid))


def _stat_fields(pid, proc_root):
    try:
        text = (_proc_pid_dir(pid, proc_root) / "stat").read_text(
            encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 1:].split()
    if len(fields) < 20:
        return None
    return fields


def proc_start_time(pid, proc_root=Path("/proc")):
    fields = _stat_fields(pid, proc_root)
    if fields is None:
        return None
    value = fields[19]
    return value if value else None


def proc_ppid(pid, proc_root=Path("/proc")):
    fields = _stat_fields(pid, proc_root)
    if fields is None:
        return None
    try:
        return int(fields[1])
    except ValueError:
        return None


def proc_cmdline(pid, proc_root=Path("/proc")):
    try:
        data = (_proc_pid_dir(pid, proc_root) / "cmdline").read_bytes()
    except (OSError, ValueError):
        return []
    parts = data.split(b"\0")
    while parts and parts[-1] == b"":
        parts.pop()
    return [item.decode("utf-8", errors="replace") for item in parts]


def proc_marker_state(pid, session, proc_root=Path("/proc")):
    """Classify the exact session marker in /proc/<pid>/environ.

    Returns "match", "missing" (readable without the exact marker), or
    "unreadable" (for example a permission error on environ).
    """
    expected = ("%s=%s" % (MARKER, session)).encode("utf-8")
    try:
        data = (_proc_pid_dir(pid, proc_root) / "environ").read_bytes()
    except (OSError, ValueError):
        return "unreadable"
    if expected in data.split(b"\0"):
        return "match"
    return "missing"


def proc_has_marker(pid, session, proc_root=Path("/proc")):
    return proc_marker_state(pid, session, proc_root) == "match"


def pid_owned(pid, start_time, uid=None, proc_root=Path("/proc")):
    if uid is None:
        uid = os.getuid()
    if not isinstance(start_time, str) or not start_time:
        return False
    try:
        st = os.stat(_proc_pid_dir(pid, proc_root))
    except (OSError, ValueError):
        return False
    if st.st_uid != uid:
        return False
    current = proc_start_time(pid, proc_root)
    if current is None or current != start_time:
        return False
    return True


def owned_session_pids(session, uid=None, proc_root=Path("/proc"),
                       exclude=None):
    if uid is None:
        uid = os.getuid()
    excluded = set(exclude or ())
    root = Path(proc_root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    pids = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in excluded:
            continue
        try:
            st = os.stat(entry)
        except OSError:
            continue
        if st.st_uid != uid:
            continue
        if proc_has_marker(pid, session, root):
            pids.append(pid)
    pids.sort()
    return pids


def read_session_record(session, root=STATE_ROOT):
    path = session_dir(session, root) / "session.json"
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_env_json(session, root):
    path = session_dir(session, root) / "env.json"
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _required_env_ok(data):
    if not isinstance(data, dict):
        return False
    for key in LIVE_ENV_KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value:
            return False
    return True


def _log_path(session, root, record=None):
    state_path = session_dir(session, root)
    if record is None:
        record = read_session_record(session, root)
    if isinstance(record, dict):
        paths = record.get("paths")
        if isinstance(paths, dict):
            value = paths.get("kwin_log")
            if isinstance(value, str) and value:
                return value
    return state_path / "logs" / "kwin.log"


def _state_paths_text(session, root, record=None):
    state_path = session_dir(session, root)
    log_path = _log_path(session, root, record)
    return "state=%s log=%s" % (state_path, log_path)


def _command_matches(pid, entry, proc_root):
    cmd = entry.get("cmd")
    cmdline = proc_cmdline(pid, proc_root)
    if isinstance(cmd, list) and cmd:
        return cmdline[:len(cmd)] == [str(item) for item in cmd]
    if not isinstance(cmd, str) or not cmd:
        return False
    try:
        comm = (_proc_pid_dir(pid, proc_root) / "comm").read_text(
            encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        comm = ""
    cmd_name = os.path.basename(cmd)
    if cmd == comm or cmd_name == comm:
        return True
    if cmdline:
        first = cmdline[0]
        first_name = os.path.basename(first)
        if cmd == first or cmd_name == first_name:
            return True
        joined = " ".join(cmdline)
        if cmd == joined or joined.startswith(cmd + " "):
            return True
    return False


def _kwin_owned(entry, proc_root, uid):
    if not isinstance(entry, dict):
        return False
    pid = entry.get("pid")
    start_time = entry.get("start_time")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if not isinstance(start_time, str) or not start_time:
        return False
    if not pid_owned(pid, start_time, uid, proc_root):
        return False
    return _command_matches(pid, entry, proc_root)


def _kwin_entries(record):
    processes = record.get("processes")
    if not isinstance(processes, list):
        return []
    return [
        entry for entry in processes
        if isinstance(entry, dict) and entry.get("role") == "kwin"
    ]


def session_ready(record):
    if not isinstance(record, dict):
        return False
    ready = record.get("ready")
    if not isinstance(ready, dict):
        return False
    for key in READY_KEYS:
        if ready.get(key) is not True:
            return False
    return True


def session_status(session, root=STATE_ROOT, proc_root=Path("/proc"),
                   uid=None, require_ready=True):
    state_path = session_dir(session, root)
    if not state_path.is_dir():
        return "absent"
    record = read_session_record(session, root)
    if record is None:
        return "corrupt"
    state = record.get("state")
    if state in ("failed", "starting"):
        return state
    if state != "running":
        return "corrupt"
    if require_ready and not session_ready(record):
        return "stale"
    kwin_entries = _kwin_entries(record)
    if not kwin_entries or not any(
            _kwin_owned(entry, proc_root, uid) for entry in kwin_entries):
        return "stale"
    if not _required_env_ok(_read_env_json(session, root)):
        return "stale"
    return "running"


def load_virtual_env(session, root=STATE_ROOT, proc_root=Path("/proc"),
                     uid=None):
    state_path = session_dir(session, root)
    record = read_session_record(session, root)
    status = session_status(session, root, proc_root, uid)
    paths_text = _state_paths_text(session, root, record)
    if status != "running":
        raise VirtualSessionError(
            "virtual session %s is not live (status=%s); %s"
            % (session, status, paths_text))
    env_path = state_path / "env.json"
    try:
        data = json.loads(env_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VirtualSessionError(
            "virtual session %s env.json is unreadable (%s): %s; %s"
            % (session, exc, env_path, paths_text)) from None
    if not isinstance(data, dict):
        raise VirtualSessionError(
            "virtual session %s env.json is invalid: %s; %s"
            % (session, env_path, paths_text))
    missing = [
        key for key in LIVE_ENV_KEYS
        if not isinstance(data.get(key), str) or not data.get(key)
    ]
    if missing:
        raise VirtualSessionError(
            "virtual session %s env.json is missing required keys %s: %s; %s"
            % (session, ", ".join(missing), env_path, paths_text))
    values = {}
    for key in VIRTUAL_ENV_KEYS:
        if key == MARKER:
            continue
        value = data.get(key)
        if isinstance(value, str):
            values[key] = value
    values[MARKER] = session
    return values
