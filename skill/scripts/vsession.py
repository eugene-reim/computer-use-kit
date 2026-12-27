#!/usr/bin/env python3
"""Manage headless virtual KDE sessions for computer-use helpers."""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import vsession_lib
from vsession_lib import (
    MARKER,
    READY_KEYS,
    STATE_ROOT,
    VIRTUAL_ENV_KEYS,
    VirtualSessionError,
)

SCRIPT_DIR = Path(__file__).resolve().parent
XWIN = SCRIPT_DIR / "xwin"
AX_SCRIPT = SCRIPT_DIR / "ax.py"
ATSPI_LAUNCHER = Path("/usr/libexec/at-spi-bus-launcher")
ATSPI_REGISTRY = Path("/usr/libexec/at-spi2-registryd")
ATSPI_SEARCH_DIRS = ("/usr/libexec", "/usr/lib", "/usr/lib64", "/libexec")
RUNTIME_ALIAS_ROOT = Path("/tmp/opencode")

MIN_WIDTH = 320
MAX_WIDTH = 7680
MIN_HEIGHT = 240
MAX_HEIGHT = 4320
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
START_TIMEOUT = 15.0


@contextlib.contextmanager
def _start_signal_handlers():
    previous = {}

    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, interrupt)
        except (OSError, ValueError):
            previous.pop(sig, None)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass


def _print_error(message):
    print("vsession.py: error: %s" % message, file=sys.stderr)


def _atomic_write_json(path, data, mode=0o600):
    target = Path(path)
    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(directory))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_json(path):
    try:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _size_text(width, height):
    for value in (width, height):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            return "?x?"
    return "%dx%d" % (width, height)


def _validate_dimensions(width, height):
    if (not isinstance(width, int) or isinstance(width, bool)
            or width < MIN_WIDTH or width > MAX_WIDTH):
        raise VirtualSessionError(
            "width must be between %d and %d" % (MIN_WIDTH, MAX_WIDTH))
    if (not isinstance(height, int) or isinstance(height, bool)
            or height < MIN_HEIGHT or height > MAX_HEIGHT):
        raise VirtualSessionError(
            "height must be between %d and %d" % (MIN_HEIGHT, MAX_HEIGHT))


@contextlib.contextmanager
def session_lock(session, root=STATE_ROOT):
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    os.chmod(root_path, 0o700)
    lock_dir = vsession_lib.lock_path(session, root).parent
    lock_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(lock_dir, 0o700)
    fd = os.open(
        str(vsession_lib.lock_path(session, root)),
        os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def runtime_alias(session, alias_root=None):
    base = (Path(alias_root) if alias_root is not None
            else RUNTIME_ALIAS_ROOT)
    digest = vsession_lib.session_key(session).rsplit("-", 1)[-1]
    return base / ("v" + digest)


def _alias_matches_target(alias, link_target, target):
    target_str = str(target)
    if link_target == target_str:
        return True
    try:
        return Path(alias).resolve() == target.resolve()
    except (OSError, RuntimeError):
        return False


def _ensure_runtime_alias(session, run_dir):
    alias = runtime_alias(session)
    target = Path(os.path.abspath(str(run_dir)))
    alias.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        if not os.path.lexists(alias):
            try:
                os.symlink(str(target), str(alias))
                return alias
            except FileExistsError:
                continue
        if not alias.is_symlink():
            raise VirtualSessionError(
                "runtime alias path exists and is not a symlink: %s"
                % alias)
        try:
            link_target = os.readlink(alias)
        except OSError as exc:
            raise VirtualSessionError(
                "cannot read runtime alias %s: %s"
                % (alias, exc)) from None
        if _alias_matches_target(alias, link_target, target):
            return alias
        raise VirtualSessionError(
            "runtime alias %s points to foreign path %s (expected %s)"
            % (alias, link_target, target))
    raise VirtualSessionError(
        "could not create runtime alias: %s" % alias)


def _remove_runtime_alias(session, run_dir):
    alias = runtime_alias(session)
    if not os.path.lexists(alias):
        return False
    target = Path(os.path.abspath(str(run_dir)))
    if not alias.is_symlink():
        raise VirtualSessionError(
            "runtime alias path is not a symlink: %s" % alias)
    try:
        link_target = os.readlink(alias)
    except OSError as exc:
        raise VirtualSessionError(
            "cannot read runtime alias %s: %s"
            % (alias, exc)) from None
    if not _alias_matches_target(alias, link_target, target):
        raise VirtualSessionError(
            "runtime alias %s points to foreign path %s (expected %s)"
            % (alias, link_target, target))
    try:
        alias.unlink()
    except FileNotFoundError:
        return False
    return True


def build_kwin_command(width, height, bootstrap_app):
    if isinstance(bootstrap_app, (list, tuple)):
        if len(bootstrap_app) != 1:
            raise VirtualSessionError(
                "kwin_wayland requires a single bootstrap application")
        bootstrap_app = bootstrap_app[0]
    return [
        "kwin_wayland",
        "--virtual",
        "--xwayland",
        "--no-lockscreen",
        "--socket", "wayland-0",
        "--width", str(int(width)),
        "--height", str(int(height)),
        str(bootstrap_app),
    ]


def build_private_env(session, dirs, dbus_address, base_env=None):
    if base_env is None:
        base_env = os.environ
    env = dict(base_env)
    for key in VIRTUAL_ENV_KEYS:
        env.pop(key, None)
    env.pop("COMPUTER_USE_TARGET", None)
    env.pop("WAYLAND_SOCKET", None)
    env.update({
        "XDG_RUNTIME_DIR": str(dirs["runtime"]),
        "XDG_CONFIG_HOME": str(dirs["config"]),
        "XDG_CACHE_HOME": str(dirs["cache"]),
        "XDG_STATE_HOME": str(dirs["state"]),
        "XDG_DATA_HOME": str(dirs["data"]),
        "DBUS_SESSION_BUS_ADDRESS": dbus_address,
        "XDG_CURRENT_DESKTOP": "KDE",
        "XDG_SESSION_TYPE": "wayland",
        "XKB_DEFAULT_LAYOUT": "us",
        MARKER: session,
    })
    return env


def bootstrap_env_file(env_path, env=None):
    if env is None:
        env = os.environ
    selected = {}
    for key in VIRTUAL_ENV_KEYS:
        value = env.get(key)
        if isinstance(value, str) and value:
            selected[key] = value
    _atomic_write_json(env_path, selected, mode=0o600)


def _write_bootstrap_wrapper(run_dir, env_path):
    wrapper = Path(run_dir) / "bootstrap.sh"
    script = Path(__file__).resolve()
    content = "#!/bin/sh\nexec %s %s _bootstrap %s\n" % (
        shlex.quote(sys.executable),
        shlex.quote(str(script)),
        shlex.quote(str(env_path)),
    )
    fd = os.open(
        str(wrapper), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(wrapper, 0o700)
    return wrapper


def _find_atspi_binary(name, default_path):
    found = shutil.which(name)
    if found:
        return Path(found)
    if default_path.is_file():
        return default_path
    for directory in ATSPI_SEARCH_DIRS:
        candidate = Path(directory) / name
        if candidate.is_file():
            return candidate
    return None


def _require_binaries():
    found = {}
    for key, name in (
        ("kwin", "kwin_wayland"),
        ("dbus", "dbus-daemon"),
        ("wayland_info", "wayland-info"),
        ("gdbus", "gdbus"),
    ):
        path = shutil.which(name)
        if not path:
            raise VirtualSessionError("missing required command: %s" % name)
        found[key] = path
    if not XWIN.is_file() or not os.access(str(XWIN), os.X_OK):
        raise VirtualSessionError("missing required helper: %s" % XWIN)
    if not AX_SCRIPT.is_file():
        raise VirtualSessionError("missing required helper: %s" % AX_SCRIPT)
    for key, name, default, label in (
        ("atspi_launcher", "at-spi-bus-launcher",
         ATSPI_LAUNCHER, "launcher"),
        ("atspi_registry", "at-spi2-registryd",
         ATSPI_REGISTRY, "registry"),
    ):
        path = _find_atspi_binary(name, default)
        if path is None:
            raise VirtualSessionError(
                "missing required AT-SPI %s: %s" % (label, default))
        found[key] = str(path)
    found["xwin"] = str(XWIN)
    found["ax"] = [sys.executable, str(AX_SCRIPT)]
    return found


def _spawn(cmd, env, log_path):
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as handle:
        return subprocess.Popen(
            [str(item) for item in cmd],
            env=env,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _run_quiet(cmd, env, timeout):
    try:
        return subprocess.run(
            [str(item) for item in cmd],
            env=env,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _create_session_dirs(session, root):
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    os.chmod(root_path, 0o700)
    base = vsession_lib.session_dir(session, root)
    base.mkdir(mode=0o700, exist_ok=True)
    os.chmod(base, 0o700)
    dirs = {"dir": base}
    for name in ("run", "config", "cache", "state", "data", "logs"):
        path = base / name
        path.mkdir(mode=0o700, exist_ok=True)
        os.chmod(path, 0o700)
        dirs[name] = path
    dirs["kwin_log"] = base / "logs" / "kwin.log"
    dirs["bus_log"] = base / "logs" / "bus.log"
    dirs["atspi_log"] = base / "logs" / "atspi.log"
    return dirs


def _paths_dict(dirs):
    paths = {
        "dir": str(dirs["dir"]),
        "runtime": str(dirs["runtime"]),
        "runtime_alias": str(dirs["runtime"]),
        "runtime_dir": str(dirs["run"]),
    }
    for key in (
        "config", "cache", "state", "data", "logs",
        "kwin_log", "bus_log", "atspi_log",
    ):
        paths[key] = str(dirs[key])
    return paths


def _save_record(session, root, record):
    path = vsession_lib.session_dir(session, root) / "session.json"
    _atomic_write_json(path, record, mode=0o600)


def _append_process(record, role, proc, cmd):
    pid = proc.pid
    start_time = vsession_lib.proc_start_time(pid)
    if not isinstance(start_time, str) or not start_time:
        raise VirtualSessionError(
            "%s process %s exited immediately" % (role, pid))
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise VirtualSessionError("invalid %s pid: %r" % (role, pid))
    record["processes"].append({
        "role": role,
        "pid": pid,
        "start_time": start_time,
        "cmd": [str(item) for item in cmd],
    })


def _wait_for_bus(proc, bus_path, gdbus_bin, env, deadline):
    while True:
        if bus_path.exists():
            remaining = deadline - time.monotonic()
            timeout = (min(5.0, max(0.1, remaining))
                       if remaining > 0 else 0.05)
            res = _run_quiet([
                gdbus_bin, "call", "--session",
                "--dest", "org.freedesktop.DBus",
                "--object-path", "/org/freedesktop/DBus",
                "--method", "org.freedesktop.DBus.ListNames",
            ], env, timeout)
            if res is not None and res.returncode == 0:
                return
        if proc.poll() is not None:
            raise VirtualSessionError(
                "private D-Bus exited before becoming ready")
        if time.monotonic() >= deadline:
            raise VirtualSessionError(
                "private D-Bus did not become ready")
        time.sleep(0.05)


def _wait_for_bootstrap(proc, env_path, deadline):
    while True:
        data = _load_json(env_path)
        if (isinstance(data, dict)
                and isinstance(data.get("WAYLAND_DISPLAY"), str)
                and data.get("WAYLAND_DISPLAY")
                and isinstance(data.get("DISPLAY"), str)
                and data.get("DISPLAY")):
            return data
        if proc.poll() is not None:
            raise VirtualSessionError(
                "kwin_wayland exited before bootstrap environment was written")
        if time.monotonic() >= deadline:
            raise VirtualSessionError(
                "kwin_wayland did not write bootstrap environment")
        time.sleep(0.05)


def _merge_env(session, dirs, launcher_env, bootstrap_env):
    merged = {}
    for key in VIRTUAL_ENV_KEYS:
        if key == MARKER:
            continue
        value = bootstrap_env.get(key)
        if isinstance(value, str) and value:
            merged[key] = value
    for key in VIRTUAL_ENV_KEYS:
        if key == MARKER:
            continue
        value = launcher_env.get(key)
        if isinstance(value, str) and value:
            merged[key] = value
    merged["XDG_RUNTIME_DIR"] = str(dirs["runtime"])
    merged["XDG_CONFIG_HOME"] = str(dirs["config"])
    merged["XDG_CACHE_HOME"] = str(dirs["cache"])
    merged["XDG_STATE_HOME"] = str(dirs["state"])
    merged["XDG_DATA_HOME"] = str(dirs["data"])
    merged["DBUS_SESSION_BUS_ADDRESS"] = launcher_env[
        "DBUS_SESSION_BUS_ADDRESS"]
    merged["XDG_CURRENT_DESKTOP"] = "KDE"
    merged["XDG_SESSION_TYPE"] = "wayland"
    merged[MARKER] = session
    for key in vsession_lib.REQUIRED_ENV_KEYS:
        if not isinstance(merged.get(key), str) or not merged.get(key):
            raise VirtualSessionError(
                "bootstrap environment is missing %s" % key)
    return merged


def _extract_gvariant_string(text):
    for pattern in (r"'((?:[^'\\]|\\.)*)'", r'"([^"]+)"'):
        match = re.search(pattern, text or "")
        if match:
            value = match.group(1)
            if value:
                return value
    return None


def _query_atspi(bins, env, deadline):
    last_error = "no response"
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VirtualSessionError(
                "AT-SPI bus address query failed: %s" % last_error)
        res = _run_quiet([
            bins["gdbus"], "call", "--session",
            "--dest", "org.a11y.Bus",
            "--object-path", "/org/a11y/bus",
            "--method", "org.a11y.Bus.GetAddress",
        ], env, min(5.0, max(0.1, remaining)))
        if res is not None and res.returncode == 0:
            address = _extract_gvariant_string(res.stdout or "")
            if not address:
                raise VirtualSessionError(
                    "AT-SPI bus query returned no address: %r"
                    % (res.stdout or ""))
            return address
        elif res is not None:
            last_error = "gdbus rc=%d stderr=%r" % (
                res.returncode, (res.stderr or "")[:200])
        else:
            last_error = "gdbus failed or timed out"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VirtualSessionError(
                "AT-SPI bus address query failed: %s" % last_error)
        time.sleep(min(0.1, remaining))


def _wait_for_atspi_bus(proc, bins, env, deadline):
    last_error = "name not owned"
    while True:
        if proc.poll() is not None:
            raise VirtualSessionError(
                "at-spi-bus-launcher exited before owning org.a11y.Bus")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VirtualSessionError(
                "at-spi-bus-launcher did not own org.a11y.Bus: %s"
                % last_error)
        res = _run_quiet([
            bins["gdbus"], "call", "--session",
            "--dest", "org.freedesktop.DBus",
            "--object-path", "/org/freedesktop/DBus",
            "--method", "org.freedesktop.DBus.NameHasOwner",
            "org.a11y.Bus",
        ], env, min(5.0, max(0.1, remaining)))
        if res is not None and res.returncode == 0:
            if "true" in (res.stdout or "").lower():
                break
            last_error = "org.a11y.Bus not owned: %r" % (
                res.stdout or "")
        elif res is not None:
            last_error = "gdbus rc=%d stderr=%r" % (
                res.returncode, (res.stderr or "")[:200])
        else:
            last_error = "gdbus failed or timed out"
        if proc.poll() is not None:
            raise VirtualSessionError(
                "at-spi-bus-launcher exited before owning org.a11y.Bus")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VirtualSessionError(
                "at-spi-bus-launcher did not own org.a11y.Bus: %s"
                % last_error)
        time.sleep(min(0.05, remaining))
    return _query_atspi(bins, env, deadline)


def _track_atspi_processes(session, record):
    recorded = {
        entry.get("pid") for entry in record.get("processes", [])
        if isinstance(entry, dict)
    }
    for pid in vsession_lib.owned_session_pids(session):
        if pid in recorded:
            continue
        cmdline = vsession_lib.proc_cmdline(pid)
        if not cmdline:
            continue
        joined = " ".join(cmdline).lower()
        if "at-spi" not in joined and "atspi" not in joined:
            continue
        start_time = vsession_lib.proc_start_time(pid)
        if not isinstance(start_time, str) or not start_time:
            continue
        record["processes"].append({
            "role": "atspi",
            "pid": pid,
            "start_time": start_time,
            "cmd": [str(item) for item in cmdline],
        })
        recorded.add(pid)


def probe_readiness(env, timeout=15.0, kwin_proc=None, root=STATE_ROOT):
    env = dict(env)
    results = {key: False for key in READY_KEYS}
    deadline = time.monotonic() + max(0.0, timeout)
    session = env.get(MARKER)
    runtime = env.get("XDG_RUNTIME_DIR")
    wayland = env.get("WAYLAND_DISPLAY")
    while True:
        if kwin_proc is not None:
            poll = getattr(kwin_proc, "poll", None)
            if poll is not None and poll() is not None:
                break
        if session and vsession_lib.session_status(
                session, root, require_ready=False) == "stale":
            break
        if not results["wayland_socket"] and runtime and wayland:
            try:
                results["wayland_socket"] = (
                    Path(runtime) / wayland).exists()
            except OSError:
                results["wayland_socket"] = False
        remaining = deadline - time.monotonic()
        probe_timeout = (min(5.0, max(0.1, remaining))
                         if remaining > 0 else 0.05)
        if results["wayland_socket"] and not results["wayland_protocols"]:
            res = _run_quiet(["wayland-info"], env, probe_timeout)
            if res is not None and res.returncode == 0:
                text = res.stdout or ""
                results["wayland_protocols"] = (
                    "org_kde_kwin_fake_input" in text
                    and "zwlr_layer_shell_v1" in text)
        if results["wayland_protocols"]:
            if not results["x11"]:
                res = _run_quiet([str(XWIN), "list"], env, probe_timeout)
                results["x11"] = res is not None and res.returncode == 0
            if not results["screenshot2"]:
                res = _run_quiet([
                    "gdbus", "call", "--session",
                    "--dest", "org.freedesktop.DBus",
                    "--object-path", "/org/freedesktop/DBus",
                    "--method", "org.freedesktop.DBus.ListNames",
                ], env, probe_timeout)
                names_ok = (
                    res is not None and res.returncode == 0
                    and "org.kde.KWin" in (res.stdout or ""))
                if names_ok:
                    res2 = _run_quiet([
                        "gdbus", "call", "--session",
                        "--dest", "org.kde.KWin",
                        "--object-path", "/org/kde/KWin/ScreenShot2",
                        "--method", "org.freedesktop.DBus.Properties.Get",
                        "org.kde.KWin.ScreenShot2", "Version",
                    ], env, probe_timeout)
                    version_ok = (
                        res2 is not None and res2.returncode == 0
                        and bool((res2.stdout or "").strip()))
                    results["screenshot2"] = names_ok and version_ok
            if not results["capture"]:
                cap_env = dict(env)
                existing = cap_env.get("PYTHONPATH")
                cap_env["PYTHONPATH"] = str(SCRIPT_DIR) + (
                    (os.pathsep + existing) if existing else "")
                code = (
                    "import shot; "
                    "img=shot._capture_workspace_raw(False); "
                    "print('size=%dx%d' % img.size)")
                res = _run_quiet(
                    [sys.executable, "-c", code], cap_env, probe_timeout)
                results["capture"] = (
                    res is not None and res.returncode == 0
                    and (res.stdout or "").strip().startswith("size="))
            if not results["atspi"]:
                atspi_env = dict(env)
                existing = atspi_env.get("PYTHONPATH")
                atspi_env["PYTHONPATH"] = str(SCRIPT_DIR) + (
                    (os.pathsep + existing) if existing else "")
                code = "import ax; ax.cmd_apps(None)"
                res = _run_quiet(
                    [sys.executable, "-c", code],
                    atspi_env, probe_timeout)
                if res is not None and res.returncode == 0:
                    stderr = res.stderr or ""
                    results["atspi"] = (
                        "ax.py:" not in stderr
                        and "cannot load AT-SPI" not in stderr)
        if all(results.values()):
            break
        if kwin_proc is not None:
            poll = getattr(kwin_proc, "poll", None)
            if poll is not None and poll() is not None:
                break
        if session and vsession_lib.session_status(
                session, root, require_ready=False) == "stale":
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))
    return results


def _excluded_pids():
    excluded = set()
    pid = os.getpid()
    while isinstance(pid, int) and pid > 0 and pid not in excluded:
        excluded.add(pid)
        ppid = vsession_lib.proc_ppid(pid)
        if not isinstance(ppid, int):
            break
        pid = ppid
    return excluded


def _candidate_owned(pid, info, session, excluded):
    if pid in excluded:
        return False
    start_time = info.get("start_time")
    if not isinstance(start_time, str) or not start_time:
        return False
    if not vsession_lib.pid_owned(pid, start_time):
        return False
    recorded = bool(info.get("recorded"))
    if recorded:
        if not vsession_lib._command_matches(pid, info, Path("/proc")):
            return False
    marker_state = vsession_lib.proc_marker_state(pid, session)
    if marker_state == "match":
        return True
    if recorded and marker_state == "unreadable":
        return True
    return False


def _collect_candidates(session, record, excluded):
    candidates = {}
    if isinstance(record, dict):
        processes = record.get("processes")
        if isinstance(processes, list):
            for entry in processes:
                if not isinstance(entry, dict):
                    continue
                if entry.get("role") not in ("dbus", "kwin", "atspi"):
                    continue
                pid = entry.get("pid")
                if (not isinstance(pid, int) or isinstance(pid, bool)
                        or pid <= 0):
                    continue
                if pid in excluded or pid in candidates:
                    continue
                start_time = entry.get("start_time")
                if not vsession_lib.pid_owned(pid, start_time):
                    continue
                candidates[pid] = {
                    "start_time": start_time,
                    "recorded": True,
                    "cmd": entry.get("cmd"),
                }
    for pid in vsession_lib.owned_session_pids(
            session, exclude=sorted(excluded)):
        if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
            continue
        if pid in excluded or pid in candidates:
            continue
        start_time = vsession_lib.proc_start_time(pid)
        if not isinstance(start_time, str) or not start_time:
            continue
        candidates[pid] = {
            "start_time": start_time,
            "recorded": False,
        }
    return candidates


def _safe_kill(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def _wait_for_gone(session, candidates, excluded, grace):
    remaining = dict(candidates)
    deadline = time.monotonic() + max(0.0, grace)
    while remaining:
        for pid in list(remaining):
            if not _candidate_owned(
                    pid, remaining[pid], session, excluded):
                del remaining[pid]
        if not remaining:
            break
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(0.05, max(0.0, deadline - now)))
    return remaining


def _stop_owned_locked(session, root, grace=1.0, record=None,
                       remove_dir=True):
    base = Path(vsession_lib.session_dir(session, root))
    run_dir = base / "run"
    if not base.exists():
        _remove_runtime_alias(session, run_dir)
        return "absent"
    if record is None:
        record = vsession_lib.read_session_record(session, root)
    excluded = _excluded_pids()
    candidates = _collect_candidates(session, record, excluded)
    if candidates:
        for pid in sorted(candidates):
            info = candidates[pid]
            if _candidate_owned(pid, info, session, excluded):
                _safe_kill(pid, signal.SIGTERM)
        remaining = _wait_for_gone(
            session, candidates, excluded, grace)
        for pid in sorted(remaining):
            info = remaining[pid]
            if _candidate_owned(pid, info, session, excluded):
                _safe_kill(pid, signal.SIGKILL)
    if remove_dir:
        if base.exists():
            if base.is_dir():
                shutil.rmtree(base)
            else:
                base.unlink()
        _remove_runtime_alias(session, run_dir)
    return "stopped"


def stop_session(session, root=STATE_ROOT, grace=1.0):
    with session_lock(session, root=root):
        return _stop_owned_locked(
            session, root, grace=grace, remove_dir=True)


def _record_kwin_pid(record):
    if isinstance(record, dict):
        processes = record.get("processes")
        if isinstance(processes, list):
            for entry in processes:
                if (isinstance(entry, dict)
                        and entry.get("role") == "kwin"):
                    pid = entry.get("pid")
                    if (isinstance(pid, int) and not isinstance(pid, bool)
                            and pid > 0):
                        return pid
    return None


def _reused_result(session, root):
    base = vsession_lib.session_dir(session, root)
    record = vsession_lib.read_session_record(session, root) or {}
    if not vsession_lib.session_ready(record):
        paths_text = vsession_lib._state_paths_text(session, root, record)
        raise VirtualSessionError(
            "virtual session %s is not ready (incomplete readiness); %s"
            % (session, paths_text))
    env = vsession_lib.load_virtual_env(session, root=root)
    width = record.get("width")
    height = record.get("height")
    kwin_pid = _record_kwin_pid(record)
    return {
        "session": session,
        "reused": True,
        "state": "running",
        "width": width,
        "height": height,
        "size": _size_text(width, height),
        "wayland": env.get("WAYLAND_DISPLAY", "-"),
        "display": env.get("DISPLAY", "-"),
        "pid": kwin_pid if kwin_pid is not None else "-",
        "state_dir": str(base),
        "paths": record.get("paths", {}),
        "processes": record.get("processes", []),
        "ready": record.get("ready", {}),
    }


def _launch_session(session, root, dirs, paths, record, bins, width, height):
    deadline = time.monotonic() + START_TIMEOUT
    dbus_address = "unix:path=%s" % (dirs["run"] / "bus")
    launcher_env = build_private_env(session, dirs, dbus_address)

    bus_cmd = [
        bins["dbus"], "--session", "--nofork",
        "--address=" + dbus_address,
        "--nopidfile",
    ]
    bus_proc = _spawn(bus_cmd, launcher_env, dirs["bus_log"])
    _append_process(record, "dbus", bus_proc, bus_cmd)
    _save_record(session, root, record)
    _wait_for_bus(
        bus_proc, dirs["run"] / "bus", bins["gdbus"],
        launcher_env, deadline)

    (dirs["config"] / "kxkbrc").write_text(
        "[Layout]\nUse=true\nLayoutList=us\n", encoding="utf-8")
    env_path = dirs["dir"] / "env.json"
    bootstrap_wrapper = _write_bootstrap_wrapper(
        dirs["run"], env_path)
    kwin_cmd = build_kwin_command(
        width, height, str(bootstrap_wrapper))
    kwin_cmd[0] = bins["kwin"]
    kwin_proc = _spawn(kwin_cmd, launcher_env, dirs["kwin_log"])
    _append_process(record, "kwin", kwin_proc, kwin_cmd)
    _save_record(session, root, record)

    bootstrap_env = _wait_for_bootstrap(kwin_proc, env_path, deadline)
    merged = _merge_env(session, dirs, launcher_env, bootstrap_env)
    _atomic_write_json(env_path, merged, mode=0o600)

    runtime_env = dict(launcher_env)
    for key, value in merged.items():
        runtime_env[key] = value
    runtime_env[MARKER] = session
    atspi_cmd = [bins["atspi_launcher"], "--launch-immediately"]
    atspi_proc = _spawn(atspi_cmd, runtime_env, dirs["atspi_log"])
    _append_process(record, "atspi", atspi_proc, atspi_cmd)
    atspi_address = _wait_for_atspi_bus(
        atspi_proc, bins, runtime_env, deadline)
    registry_env = dict(runtime_env)
    registry_env["AT_SPI_BUS_ADDRESS"] = atspi_address
    registry_cmd = [bins["atspi_registry"]]
    registry_proc = _spawn(
        registry_cmd, registry_env, dirs["atspi_log"])
    _append_process(record, "atspi", registry_proc, registry_cmd)
    _save_record(session, root, record)
    merged["AT_SPI_BUS_ADDRESS"] = atspi_address
    _atomic_write_json(env_path, merged, mode=0o600)
    probe_env = dict(runtime_env)
    probe_env["AT_SPI_BUS_ADDRESS"] = atspi_address
    _track_atspi_processes(session, record)

    record["state"] = "running"
    record["ready"] = {key: False for key in READY_KEYS}
    _save_record(session, root, record)

    remaining = deadline - time.monotonic()
    if remaining < 0:
        remaining = 0.0
    ready_results = probe_readiness(
        probe_env, timeout=remaining, kwin_proc=kwin_proc, root=root)
    if isinstance(ready_results, dict):
        ready = {
            key: bool(ready_results.get(key)) for key in READY_KEYS
        }
    else:
        ready = {key: False for key in READY_KEYS}
    record["ready"] = ready
    if not all(ready.values()):
        failed_keys = [key for key in READY_KEYS if not ready[key]]
        raise VirtualSessionError(
            "readiness check failed: %s" % ", ".join(failed_keys))
    record["state"] = "running"
    _save_record(session, root, record)
    kwin_pid = _record_kwin_pid(record)
    return {
        "session": session,
        "reused": False,
        "state": "running",
        "width": width,
        "height": height,
        "size": _size_text(width, height),
        "wayland": merged.get("WAYLAND_DISPLAY", "-"),
        "display": merged.get("DISPLAY", "-"),
        "pid": kwin_pid if kwin_pid is not None else "-",
        "state_dir": str(dirs["dir"]),
        "paths": paths,
        "processes": record["processes"],
        "ready": ready,
    }


def _record_failed_start(session, root, record, exc):
    base = vsession_lib.session_dir(session, root)
    log_path = base / "logs" / "kwin.log"
    record["state"] = "failed"
    record["error"] = str(exc) or exc.__class__.__name__
    try:
        _save_record(session, root, record)
    except OSError:
        pass
    cleanup_note = ""
    try:
        _stop_owned_locked(
            session, root, grace=1.0, record=record, remove_dir=False)
    except Exception as cleanup_exc:
        cleanup_note = "; cleanup_error=%s" % cleanup_exc
    try:
        (base / "run" / "bootstrap.sh").unlink()
    except OSError:
        pass
    try:
        _remove_runtime_alias(session, base / "run")
    except Exception as alias_exc:
        cleanup_note += "; alias_cleanup_error=%s" % alias_exc
    return base, log_path, cleanup_note


def _fail_start(session, root, record, exc):
    base, log_path, cleanup_note = _record_failed_start(
        session, root, record, exc)
    raise VirtualSessionError(
        "virtual session %s failed to start: %s; state=%s log=%s%s"
        % (session, exc, base, log_path, cleanup_note)) from None


def start_session(session, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT,
                  root=STATE_ROOT):
    _validate_dimensions(width, height)
    with _start_signal_handlers():
        with session_lock(session, root=root):
            status = vsession_lib.session_status(session, root)
            if status == "running":
                record = vsession_lib.read_session_record(session, root)
                if vsession_lib.session_ready(record):
                    return _reused_result(session, root)
                status = "stale"
            bins = _require_binaries()
            base = vsession_lib.session_dir(session, root)
            if status != "absent" or base.exists():
                _stop_owned_locked(
                    session, root, grace=1.0, remove_dir=True)
            dirs = _create_session_dirs(session, root)
            try:
                dirs["runtime"] = _ensure_runtime_alias(
                    session, dirs["run"])
            except Exception:
                shutil.rmtree(dirs["dir"], ignore_errors=True)
                raise
            paths = _paths_dict(dirs)
            record = {
                "version": 1,
                "session": session,
                "state": "starting",
                "created": time.time(),
                "width": width,
                "height": height,
                "paths": paths,
                "processes": [],
                "ready": {key: False for key in READY_KEYS},
            }
            _save_record(session, root, record)
            try:
                return _launch_session(
                    session, root, dirs, paths, record, bins, width, height)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    _record_failed_start(session, root, record, exc)
                    raise
                _fail_start(session, root, record, exc)


def build_run_env(session, root=STATE_ROOT, base_env=None):
    with session_lock(session, root=root):
        values = vsession_lib.load_virtual_env(session, root=root)
    env = dict(os.environ if base_env is None else base_env)
    for key in VIRTUAL_ENV_KEYS:
        env.pop(key, None)
    env.pop("COMPUTER_USE_TARGET", None)
    env.pop("WAYLAND_SOCKET", None)
    for key, value in values.items():
        env[key] = value
    env[MARKER] = session
    return env


def _kwin_pid_text(record):
    pid = _record_kwin_pid(record)
    return str(pid) if pid is not None else "-"


def _env_value_text(session, root, key):
    data = _load_json(
        vsession_lib.session_dir(session, root) / "env.json")
    if isinstance(data, dict):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return "-"


def _list_lines(root):
    root_path = Path(root)
    if not root_path.is_dir():
        return []
    try:
        children = sorted(
            root_path.iterdir(), key=lambda item: item.name)
    except OSError:
        return []
    entries = []
    for entry in children:
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record = _load_json(entry / "session.json")
        session_id = None
        if isinstance(record, dict):
            candidate = record.get("session")
            if isinstance(candidate, str) and candidate:
                session_id = candidate
        if (session_id is not None
                and vsession_lib.session_dir(session_id, root_path) == entry):
            status = vsession_lib.session_status(session_id, root_path)
        else:
            status = "corrupt"
            if session_id is None:
                session_id = entry.name
        width = record.get("width") if isinstance(record, dict) else None
        height = record.get("height") if isinstance(record, dict) else None
        entries.append("session=%s state=%s size=%s state_dir=%s" % (
            session_id, status, _size_text(width, height), entry))
    return sorted(entries)


def _dimension_arg(low, high, label):
    def parse(text):
        try:
            value = int(text)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(
                "%s must be an integer: %r" % (label, text)) from None
        if value < low or value > high:
            raise argparse.ArgumentTypeError(
                "%s must be between %d and %d: %d"
                % (label, low, high, value))
        return value
    return parse


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="vsession.py",
        description="Manage headless virtual KDE sessions.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("start")
    p.add_argument("--session", default=None)
    p.add_argument(
        "--width", type=_dimension_arg(MIN_WIDTH, MAX_WIDTH, "width"),
        default=DEFAULT_WIDTH)
    p.add_argument(
        "--height", type=_dimension_arg(MIN_HEIGHT, MAX_HEIGHT, "height"),
        default=DEFAULT_HEIGHT)

    p = sub.add_parser("status")
    p.add_argument("--session", default=None)

    sub.add_parser("list")

    p = sub.add_parser("env")
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true", dest="json_output")

    p = sub.add_parser("run")
    p.add_argument("--session", default=None)
    p.add_argument("argv", nargs=argparse.REMAINDER)

    p = sub.add_parser("stop")
    p.add_argument("--session", default=None)

    p = sub.add_parser("_bootstrap")
    p.add_argument("env_path")
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = None
    if args.cmd == "run":
        tokens = list(args.argv or [])
        if not tokens or tokens[0] != "--" or len(tokens) < 2:
            parser.error("run requires -- COMMAND [ARGS...]")
        command = tokens[1:]
    try:
        root = STATE_ROOT
        if args.cmd == "_bootstrap":
            bootstrap_env_file(args.env_path)
            return 0
        if args.cmd == "start":
            session = vsession_lib.resolve_session_id(args.session)
            result = start_session(
                session, width=args.width, height=args.height, root=root)
            line = (
                "vsession=%s session=%s size=%s wayland=%s "
                "display=%s pid=%s state_dir=%s" % (
                    "running" if result.get("reused") else "started",
                    result.get("session", session),
                    result.get("size") or "?x?",
                    result.get("wayland") or "-",
                    result.get("display") or "-",
                    result.get("pid") if result.get("pid") not in (
                        None, "") else "-",
                    result.get("state_dir", ""),
                )
            )
            if result.get("reused"):
                line += " reused=1"
            print(line)
            return 0
        if args.cmd == "status":
            session = vsession_lib.resolve_session_id(args.session)
            with session_lock(session, root=root):
                status = vsession_lib.session_status(session, root)
                record = vsession_lib.read_session_record(
                    session, root)
                base = vsession_lib.session_dir(session, root)
                pid = _kwin_pid_text(record)
                wayland = _env_value_text(
                    session, root, "WAYLAND_DISPLAY")
                display = _env_value_text(session, root, "DISPLAY")
            print(
                "vsession=%s state=%s state_dir=%s pid=%s "
                "wayland=%s display=%s"
                % (session, status, base, pid, wayland, display))
            return 0 if status == "running" else 1
        if args.cmd == "list":
            for line in _list_lines(root):
                print(line)
            return 0
        if args.cmd == "env":
            session = vsession_lib.resolve_session_id(args.session)
            with session_lock(session, root=root):
                values = vsession_lib.load_virtual_env(
                    session, root=root)
            if args.json_output:
                print(json.dumps(values, sort_keys=True))
            else:
                for key in sorted(values):
                    print(
                        "export %s=%s"
                        % (key, shlex.quote(str(values[key]))))
            return 0
        if args.cmd == "run":
            session = vsession_lib.resolve_session_id(args.session)
            env = build_run_env(session, root=root)
            completed = subprocess.run(command, env=env)
            code = completed.returncode
            if not isinstance(code, int):
                return 1
            if code < 0:
                return 128 + (-code)
            return code
        if args.cmd == "stop":
            session = vsession_lib.resolve_session_id(args.session)
            outcome = stop_session(session, root=root)
            print("vsession=%s session=%s" % (outcome, session))
            return 0
    except VirtualSessionError as exc:
        _print_error(str(exc))
        return 1
    except OSError as exc:
        _print_error(str(exc))
        return 1
    parser.error("unknown command")


if __name__ == "__main__":
    sys.exit(main())
