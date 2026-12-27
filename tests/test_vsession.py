import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import session_env
import vsession
import vsession_lib

READY_KEYS = (
    "wayland_socket",
    "wayland_protocols",
    "x11",
    "screenshot2",
    "capture",
    "atspi",
)

ENV_DEFAULTS = {
    "WAYLAND_DISPLAY": "wayland-0",
    "DISPLAY": ":7",
    "XAUTHORITY": "/tmp/private/Xauthority",
    "XDG_RUNTIME_DIR": "/tmp/private/run",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/private/run/bus",
    "AT_SPI_BUS_ADDRESS": "unix:path=/tmp/private/atspi/bus",
    "XDG_CONFIG_HOME": "/tmp/private/config",
    "XDG_CACHE_HOME": "/tmp/private/cache",
    "XDG_STATE_HOME": "/tmp/private/state",
    "XDG_DATA_HOME": "/tmp/private/data",
    "XDG_CURRENT_DESKTOP": "KDE",
    "XDG_SESSION_TYPE": "wayland",
    "COMPUTER_USE_VIRTUAL_SESSION": "sess",
}


def _stat_text(pid, comm, state, ppid, starttime):
    fields = [state, str(ppid)] + ["0"] * 17 + [str(starttime)]
    return "%d (%s) %s\n" % (pid, comm, " ".join(fields))


def _process(pid, returncode=None):
    proc = SimpleNamespace(pid=pid, returncode=returncode)
    proc.poll = lambda: returncode
    return proc


class FakeOps:
    def __init__(self):
        self.owned = set()
        self.markers = set()
        self.start_times = {}
        self.cmdlines = {}
        self.signals = []

    def register(self, pid, owned=True, marker=True, start_time=None,
                 cmdline=None):
        self.start_times[pid] = start_time or ("st%d" % pid)
        if cmdline is None:
            cmdline = ["app"]
        self.cmdlines[pid] = [str(item) for item in cmdline]
        if owned:
            self.owned.add(pid)
        if marker:
            self.markers.add(pid)
        return self.start_times[pid]

    def proc_start_time(self, pid, *args, **kwargs):
        return self.start_times.get(pid)

    def pid_owned(self, pid, start_time, *args, **kwargs):
        return (
            pid in self.owned
            and isinstance(start_time, str)
            and self.start_times.get(pid) == start_time
        )

    def proc_marker_state(self, pid, session, *args, **kwargs):
        if pid in self.markers:
            return "match"
        return "missing"

    def proc_has_marker(self, pid, session, *args, **kwargs):
        return self.proc_marker_state(pid, session) == "match"

    def owned_session_pids(self, session, *args, **kwargs):
        exclude = set(kwargs.get("exclude") or ())
        return sorted(pid for pid in self.markers if pid not in exclude)

    def proc_cmdline(self, pid, *args, **kwargs):
        return list(self.cmdlines.get(pid, []))

    def kill(self, pid, sig):
        self.signals.append((pid, int(sig)))
        if sig in (signal.SIGTERM, signal.SIGKILL):
            self.owned.discard(pid)
            self.markers.discard(pid)


class FakeBins:
    def __init__(self):
        self.values = {
            "kwin": "/fake/bin/kwin_wayland",
            "dbus": "/fake/bin/dbus-daemon",
            "wayland_info": "/fake/bin/wayland-info",
            "gdbus": "/fake/bin/gdbus",
            "xwin": "/fake/bin/xwin",
            "ax": ["/usr/bin/python3", "/fake/ax.py"],
            "atspi_launcher": "/usr/libexec/at-spi-bus-launcher",
            "atspi_registry": "/usr/libexec/at-spi2-registryd",
        }


class FakeSpawner:
    def __init__(self, bins, ops, session_dir=None):
        self.bins = bins
        self.ops = ops
        self.session_dir = Path(session_dir) if session_dir else None
        self.calls = []
        self.observed_states = []
        self.pid = 9000

    def __call__(self, cmd, **kwargs):
        cmd = [str(item) for item in cmd]
        self.calls.append((cmd, kwargs))
        if self.session_dir is not None:
            record_path = self.session_dir / "session.json"
            try:
                record = json.loads(record_path.read_text(encoding="utf-8"))
                self.observed_states.append(record.get("state"))
            except (OSError, ValueError):
                self.observed_states.append(None)
        pid = self.pid
        self.pid += 1
        self.ops.register(pid, owned=True, marker=True, cmdline=cmd)
        if cmd[0] == self.bins.values["dbus"]:
            for arg in cmd:
                if arg.startswith("--address=unix:path="):
                    bus_path = Path(arg.split("=", 1)[1][len("unix:path="):])
                    bus_path.write_text("", encoding="utf-8")
        elif cmd[0] == self.bins.values["kwin"]:
            if self.session_dir is not None:
                env_path = self.session_dir / "env.json"
            else:
                env_path = Path(cmd[-1])
            env_path.write_text(json.dumps({
                "WAYLAND_DISPLAY": "wayland-0",
                "DISPLAY": ":7",
                "XAUTHORITY": "/tmp/private/Xauthority",
            }), encoding="utf-8")
        return _process(pid)


class FakeRunner:
    def __init__(self, atspi_address="unix:path=/tmp/private/atspi/bus"):
        self.atspi_address = atspi_address
        self.calls = []

    def __call__(self, cmd, **kwargs):
        cmd = [str(item) for item in cmd]
        self.calls.append((cmd, kwargs))
        joined = " ".join(cmd)
        if "NameHasOwner" in joined:
            return subprocess.CompletedProcess(cmd, 0, "(true,)\n", "")
        if "GetAddress" in joined:
            out = "('%s',)\n" % self.atspi_address
            return subprocess.CompletedProcess(cmd, 0, out, "")
        if "ListNames" in joined:
            out = "['org.freedesktop.DBus', 'org.kde.KWin']\n"
            return subprocess.CompletedProcess(cmd, 0, out, "")
        return subprocess.CompletedProcess(cmd, 0, "ok\n", "")


class FakeProcTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.uid = os.getuid()
        self.proc = self.base / "proc"
        self.proc.mkdir()
        self.alias_root = self.base / "aliases"
        alias_patch = mock.patch.object(
            vsession, "RUNTIME_ALIAS_ROOT", self.alias_root)
        alias_patch.start()
        self.addCleanup(alias_patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def add_proc(self, pid, comm="kwin_wayland", starttime="12345",
                 ppid=1, cmdline=None, environ=None, state="S"):
        path = self.proc / str(pid)
        path.mkdir(parents=True, exist_ok=True)
        (path / "stat").write_text(
            _stat_text(pid, comm, state, ppid, starttime),
            encoding="utf-8")
        (path / "comm").write_text(comm + "\n", encoding="utf-8")
        if cmdline is None:
            cmdline = [comm, "--virtual"]
        (path / "cmdline").write_bytes(
            b"\0".join(item.encode("utf-8") for item in cmdline) + b"\0")
        if environ is not None:
            (path / "environ").write_bytes(environ)
        return path

    def install_fake_proc(self):
        orig_ppid = vsession_lib.proc_ppid
        orig_start = vsession_lib.proc_start_time
        orig_owned = vsession_lib.pid_owned
        orig_owned_pids = vsession_lib.owned_session_pids
        orig_has = vsession_lib.proc_has_marker
        orig_marker_state = vsession_lib.proc_marker_state
        orig_cmdline = vsession_lib.proc_cmdline
        proc_root = self.proc

        def wrap_ppid(pid, *args, **kwargs):
            return orig_ppid(pid, proc_root)

        def wrap_start(pid, *args, **kwargs):
            return orig_start(pid, proc_root)

        def wrap_owned(pid, start_time, *args, **kwargs):
            return orig_owned(pid, start_time, uid=kwargs.get("uid"),
                              proc_root=proc_root)

        def wrap_owned_pids(session, *args, **kwargs):
            return orig_owned_pids(session, uid=kwargs.get("uid"),
                                   proc_root=proc_root,
                                   exclude=kwargs.get("exclude"))

        def wrap_has(pid, session, *args, **kwargs):
            return orig_has(pid, session, proc_root)

        def wrap_marker_state(pid, session, *args, **kwargs):
            return orig_marker_state(pid, session, proc_root)

        def wrap_cmdline(pid, *args, **kwargs):
            return orig_cmdline(pid, proc_root)

        patcher = mock.patch.multiple(
            vsession_lib,
            proc_ppid=wrap_ppid,
            proc_start_time=wrap_start,
            pid_owned=wrap_owned,
            owned_session_pids=wrap_owned_pids,
            proc_has_marker=wrap_has,
            proc_marker_state=wrap_marker_state,
            proc_cmdline=wrap_cmdline,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_session(self, session, record, env_data=None, root=None):
        if root is None:
            root = self.base / "state"
        directory = vsession_lib.session_dir(session, root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "session.json").write_text(
            json.dumps(record), encoding="utf-8")
        if env_data is not None:
            (directory / "env.json").write_text(
                json.dumps(env_data), encoding="utf-8")
        return directory


class BuildAndBootstrapTests(FakeProcTestCase):
    def test_start_builds_private_commands_and_env(self):
        dirs = {
            "dir": Path("/tmp/sess"),
            "runtime": Path("/tmp/sess/run"),
            "config": Path("/tmp/sess/config"),
            "cache": Path("/tmp/sess/cache"),
            "state": Path("/tmp/sess/state"),
            "data": Path("/tmp/sess/data"),
            "logs": Path("/tmp/sess/logs"),
        }
        bootstrap_app = "/tmp/sess/run/bootstrap.sh"
        expected = [
            "kwin_wayland",
            "--virtual",
            "--xwayland",
            "--no-lockscreen",
            "--socket", "wayland-0",
            "--width", "1280",
            "--height", "800",
            bootstrap_app,
        ]
        self.assertEqual(
            vsession.build_kwin_command(1280, 800, bootstrap_app), expected)
        self.assertEqual(
            vsession.build_kwin_command(1280, 800, [bootstrap_app]), expected)
        with self.assertRaises(vsession.VirtualSessionError):
            vsession.build_kwin_command(
                1280, 800,
                ["/usr/bin/python3", "/x/vsession.py",
                 "_bootstrap", "/tmp/env"])
        base = {
            "HOME": "/home/tester",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "UNRELATED": "keep",
            "DISPLAY": ":99",
            "WAYLAND_DISPLAY": "wayland-real",
            "XAUTHORITY": "/real/Xauthority",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
            "AT_SPI_BUS_ADDRESS": "unix:path=/real/atspi",
            "XDG_CONFIG_HOME": "/home/tester/.config",
            "COMPUTER_USE_TARGET": "real",
        }
        env = vsession.build_private_env(
            "sess-1", dirs, "unix:path=/tmp/sess/run/bus", base_env=base)
        self.assertEqual(env["HOME"], "/home/tester")
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertEqual(env["LANG"], "C.UTF-8")
        self.assertEqual(env["UNRELATED"], "keep")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/tmp/sess/run")
        self.assertEqual(env["XDG_CONFIG_HOME"], "/tmp/sess/config")
        self.assertEqual(env["XDG_CACHE_HOME"], "/tmp/sess/cache")
        self.assertEqual(env["XDG_STATE_HOME"], "/tmp/sess/state")
        self.assertEqual(env["XDG_DATA_HOME"], "/tmp/sess/data")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"],
                         "unix:path=/tmp/sess/run/bus")
        self.assertEqual(env["XDG_CURRENT_DESKTOP"], "KDE")
        self.assertEqual(env["XDG_SESSION_TYPE"], "wayland")
        self.assertEqual(env["XKB_DEFAULT_LAYOUT"], "us")
        self.assertEqual(env[vsession_lib.MARKER], "sess-1")
        for leaked in (
            "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
            "AT_SPI_BUS_ADDRESS", "COMPUTER_USE_TARGET",
        ):
            self.assertNotIn(leaked, env)

    def test_bootstrap_wrapper_runs_bootstrap_with_quoted_paths(self):
        run_dir = self.base / "run dir"
        run_dir.mkdir(mode=0o700)
        env_path = self.base / "env with space.json"
        wrapper = vsession._write_bootstrap_wrapper(run_dir, env_path)
        self.assertEqual(wrapper, run_dir / "bootstrap.sh")
        self.assertEqual(
            stat.S_IMODE(os.stat(wrapper).st_mode), 0o700)
        text = wrapper.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn("_bootstrap", text)
        self.assertIn(shlex.quote(sys.executable), text)
        self.assertIn(shlex.quote(str(env_path)), text)
        result = subprocess.run(
            [str(wrapper)],
            env={
                "WAYLAND_DISPLAY": "wayland-0",
                "DISPLAY": ":9",
                "UNRELATED": "ignored",
            },
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(env_path.read_text(encoding="utf-8"))
        self.assertEqual(
            data, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":9"})
        self.assertEqual(
            stat.S_IMODE(os.stat(env_path).st_mode), 0o600)

    def test_bootstrap_env_file_writes_selected_keys_mode_0600_atomically(self):
        env_path = self.base / "nested" / "env.json"
        env_path.parent.mkdir(mode=0o700)
        source = {
            "HOME": "/home/tester",
            "UNRELATED": "ignored",
            "WAYLAND_DISPLAY": "wayland-0",
            "DISPLAY": ":2",
            "XAUTHORITY": "/tmp/private/Xauthority",
            "XDG_RUNTIME_DIR": "/tmp/private/run",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/private/run/bus",
            "XDG_CONFIG_HOME": "/tmp/private/config",
            "AT_SPI_BUS_ADDRESS": "unix:path=/tmp/private/atspi/bus",
            vsession_lib.MARKER: "sess-boot",
        }
        vsession.bootstrap_env_file(env_path, env=source)
        self.assertEqual(
            stat.S_IMODE(os.stat(env_path).st_mode), 0o600)
        data = json.loads(env_path.read_text(encoding="utf-8"))
        expected = {
            key: value for key, value in source.items()
            if key in vsession_lib.VIRTUAL_ENV_KEYS
        }
        self.assertEqual(data, expected)
        self.assertNotIn("HOME", data)
        self.assertNotIn("UNRELATED", data)
        self.assertEqual(
            sorted(p.name for p in env_path.parent.iterdir()),
            ["env.json"])

class AtspiStartupTests(FakeProcTestCase):
    def test_require_binaries_resolves_and_reports_missing_atspi(self):
        def fake_which(name):
            return "/usr/bin/" + name

        with mock.patch.object(
                vsession.shutil, "which", side_effect=fake_which), \
                mock.patch.object(
                    vsession, "_find_atspi_binary",
                    side_effect=lambda name, default: (
                        Path("/usr/libexec/" + name)
                        if name == "at-spi-bus-launcher" else None)):
            with self.assertRaises(vsession.VirtualSessionError) as cm:
                vsession._require_binaries()
        self.assertIn("at-spi2-registryd", str(cm.exception))

        with mock.patch.object(
                vsession.shutil, "which", side_effect=fake_which), \
                mock.patch.object(
                    vsession, "_find_atspi_binary",
                    side_effect=lambda name, default: None):
            with self.assertRaises(vsession.VirtualSessionError) as cm:
                vsession._require_binaries()
        self.assertIn("at-spi-bus-launcher", str(cm.exception))

        with mock.patch.object(
                vsession.shutil, "which", side_effect=fake_which), \
                mock.patch.object(
                    vsession, "_find_atspi_binary",
                    side_effect=lambda name, default: Path("/x/" + name)):
            found = vsession._require_binaries()
        self.assertEqual(
            found["atspi_launcher"], "/x/at-spi-bus-launcher")
        self.assertEqual(
            found["atspi_registry"], "/x/at-spi2-registryd")

    def test_wait_for_atspi_bus_waits_for_name_owner_and_parses_address(self):
        bins = FakeBins().values
        env = {
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/bus",
            vsession_lib.MARKER: "sess",
        }
        calls = []
        state = {"owned": False}

        def fake_run(cmd, **kwargs):
            cmd = [str(item) for item in cmd]
            calls.append(cmd)
            joined = " ".join(cmd)
            if "NameHasOwner" in joined:
                self.assertEqual(cmd[-1], "org.a11y.Bus")
                state["owned"] = True
                return subprocess.CompletedProcess(
                    cmd, 0, "(true,)\n", "")
            if "GetAddress" in joined:
                self.assertTrue(state["owned"])
                return subprocess.CompletedProcess(
                    cmd, 0,
                    "('unix:path=/tmp/private/atspi/bus',)\n", "")
            raise AssertionError("unexpected command: %r" % (cmd,))

        with mock.patch.object(
                vsession.subprocess, "run", side_effect=fake_run):
            address = vsession._wait_for_atspi_bus(
                _process(123), bins, env, time.monotonic() + 2.0)
        self.assertEqual(address, "unix:path=/tmp/private/atspi/bus")
        self.assertEqual(len(calls), 2)
        self.assertIn("NameHasOwner", " ".join(calls[0]))
        self.assertIn("GetAddress", " ".join(calls[1]))

    def test_wait_for_atspi_bus_rejects_missing_address(self):
        bins = FakeBins().values
        env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/bus"}

        def fake_run(cmd, **kwargs):
            joined = " ".join(str(item) for item in cmd)
            if "NameHasOwner" in joined:
                return subprocess.CompletedProcess(cmd, 0, "(true,)\n", "")
            if "GetAddress" in joined:
                return subprocess.CompletedProcess(cmd, 0, "(nil,)\n", "")
            raise AssertionError("unexpected command: %r" % (cmd,))

        with mock.patch.object(
                vsession.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(vsession.VirtualSessionError) as cm:
                vsession._wait_for_atspi_bus(
                    _process(123), bins, env, time.monotonic() + 2.0)
        self.assertIn("no address", str(cm.exception))

    def test_wait_for_atspi_bus_fails_fast_when_launcher_exited(self):
        with mock.patch.object(
                vsession.subprocess, "run",
                side_effect=AssertionError("must not call gdbus")):
            with self.assertRaises(vsession.VirtualSessionError) as cm:
                vsession._wait_for_atspi_bus(
                    _process(123, returncode=1),
                    FakeBins().values, {}, time.monotonic() + 5.0)
        self.assertIn("at-spi-bus-launcher", str(cm.exception))

class RuntimeAliasTests(FakeProcTestCase):
    def test_runtime_alias_socket_path_lengths_for_long_session_id(self):
        session = "opencode-session-0123456789abcdef-abcdef0123"
        self.assertGreaterEqual(len(session), 35)
        alias = vsession.runtime_alias(session, alias_root="/tmp/opencode")
        self.assertEqual(
            alias.name,
            "v" + vsession_lib.session_key(session).rsplit("-", 1)[-1])
        self.assertEqual(len(str(alias)), 23)
        eis_socket = alias / (
            "kwin-xwayland-eis-socket.%d" % 999999)
        self.assertLess(len(str(eis_socket)), 107)
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:48] or "session"
        digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
        cursor_socket = alias / "computer-use" / (
            "cursor-%s-%s.sock" % (safe, digest))
        self.assertLess(len(str(cursor_socket)), 107)

    def test_runtime_alias_create_verify_and_remove(self):
        session = "alias-sess"
        root = self.base / "aliasroot"
        run_dir = vsession_lib.session_dir(session, root) / "run"
        run_dir.mkdir(parents=True, mode=0o700)
        alias = vsession._ensure_runtime_alias(session, run_dir)
        self.assertEqual(alias, vsession.runtime_alias(session))
        self.assertEqual(alias, self.alias_root / alias.name)
        self.assertTrue(alias.is_symlink())
        self.assertEqual(os.readlink(alias), str(run_dir))
        self.assertEqual(alias.resolve(), run_dir.resolve())
        self.assertEqual(
            vsession._ensure_runtime_alias(session, run_dir), alias)
        self.assertTrue(vsession._remove_runtime_alias(session, run_dir))
        self.assertFalse(os.path.lexists(alias))
        self.assertFalse(vsession._remove_runtime_alias(session, run_dir))

    def test_runtime_alias_refuses_foreign_and_non_symlink_paths(self):
        session = "foreign-sess"
        root = self.base / "foreignroot"
        run_dir = vsession_lib.session_dir(session, root) / "run"
        run_dir.mkdir(parents=True, mode=0o700)
        alias = vsession.runtime_alias(session)
        alias.parent.mkdir(parents=True, exist_ok=True)
        foreign = self.base / "foreign-target"
        foreign.mkdir()
        os.symlink(str(foreign), str(alias))
        with self.assertRaises(vsession.VirtualSessionError) as cm:
            vsession._ensure_runtime_alias(session, run_dir)
        self.assertIn("foreign", str(cm.exception))
        self.assertEqual(os.readlink(alias), str(foreign))
        with self.assertRaises(vsession.VirtualSessionError) as cm:
            vsession._remove_runtime_alias(session, run_dir)
        self.assertIn("foreign", str(cm.exception))
        self.assertEqual(os.readlink(alias), str(foreign))
        alias.unlink()
        alias.write_text("not a symlink", encoding="utf-8")
        with self.assertRaises(vsession.VirtualSessionError) as cm:
            vsession._ensure_runtime_alias(session, run_dir)
        self.assertIn("not a symlink", str(cm.exception))
        self.assertEqual(alias.read_text(encoding="utf-8"), "not a symlink")
        with self.assertRaises(vsession.VirtualSessionError) as cm:
            vsession._remove_runtime_alias(session, run_dir)
        self.assertIn("not a symlink", str(cm.exception))
        self.assertEqual(alias.read_text(encoding="utf-8"), "not a symlink")

    def test_start_refuses_foreign_runtime_alias_without_touching_it(self):
        root = self.base / "startforeign"
        session = "start-foreign"
        alias = vsession.runtime_alias(session)
        alias.parent.mkdir(parents=True, exist_ok=True)
        foreign = self.base / "foreign-start"
        foreign.mkdir()
        os.symlink(str(foreign), str(alias))
        bins = FakeBins()
        with mock.patch.object(
                vsession, "_require_binaries",
                return_value=bins.values), \
                mock.patch.object(
                    vsession.subprocess, "Popen",
                    side_effect=AssertionError("must not spawn")):
            with self.assertRaises(vsession.VirtualSessionError) as cm:
                vsession.start_session(session, root=root)
        self.assertIn("foreign", str(cm.exception))
        self.assertEqual(os.readlink(alias), str(foreign))
        self.assertFalse(
            vsession_lib.session_dir(session, root).exists())


class StartSessionTests(FakeProcTestCase):
    def test_start_does_not_reuse_running_record_with_incomplete_readiness(self):
        root = self.base / "halfroot"
        bins = FakeBins()
        ops = FakeOps()
        ops.register(
            4004, owned=True, marker=True, start_time="st4004",
            cmdline=["kwin_wayland"])
        self._install_ops(ops)
        state_dir = self.write_session(
            "half-sess",
            {
                "version": 1,
                "session": "half-sess",
                "state": "running",
                "created": 1.0,
                "width": 1024,
                "height": 768,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 4004,
                    "start_time": "st4004", "cmd": ["kwin_wayland"],
                }],
                "ready": {key: False for key in READY_KEYS},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-4", DISPLAY=":4"),
            root=root,
        )
        spawner = FakeSpawner(bins, ops, session_dir=state_dir)
        runner = FakeRunner()
        probe_ok = {key: True for key in READY_KEYS}
        with mock.patch.object(vsession, "STATE_ROOT", root), \
                mock.patch.object(
                    vsession, "_require_binaries",
                    return_value=bins.values), \
                mock.patch.object(
                    vsession.subprocess, "Popen", side_effect=spawner), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=runner), \
                mock.patch.object(
                    vsession, "probe_readiness", return_value=probe_ok), \
                mock.patch.object(vsession.os, "kill", side_effect=ops.kill):
            result = vsession.start_session("half-sess", root=root)
        self.assertFalse(result["reused"])
        self.assertEqual(result["state"], "running")
        self.assertIn((4004, signal.SIGTERM), ops.signals)
        final_record = json.loads(
            (state_dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(final_record["state"], "running")
        self.assertTrue(all(final_record["ready"].values()))
        self.assertNotIn(
            4004, [entry["pid"] for entry in final_record["processes"]])

    def test_start_signal_interrupt_writes_failed_and_cleans_up(self):
        bins = FakeBins()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                root = self.base / ("term-root-%d" % int(sig))
                session = "term-sess-%d" % int(sig)
                ops = FakeOps()
                self._install_ops(ops)
                state_dir = vsession_lib.session_dir(session, root)
                spawner = FakeSpawner(bins, ops, session_dir=state_dir)
                spawner.pid = 6201 + int(sig)
                runner = FakeRunner()
                original_handler = signal.getsignal(sig)

                def terminating_probe(*args, **kwargs):
                    handler = signal.getsignal(sig)
                    self.assertNotEqual(handler, signal.SIG_DFL)
                    handler(sig, None)
                    raise AssertionError("signal handler did not interrupt")

                with mock.patch.object(vsession, "STATE_ROOT", root), \
                        mock.patch.object(
                            vsession, "_require_binaries",
                            return_value=bins.values), \
                        mock.patch.object(
                            vsession.subprocess, "Popen",
                            side_effect=spawner), \
                        mock.patch.object(
                            vsession.subprocess, "run",
                            side_effect=runner), \
                        mock.patch.object(
                            vsession, "probe_readiness",
                            side_effect=terminating_probe), \
                        mock.patch.object(
                            vsession.os, "kill", side_effect=ops.kill):
                    with self.assertRaises(SystemExit) as cm:
                        vsession.start_session(session, root=root)
                self.assertEqual(cm.exception.code, 128 + int(sig))
                self.assertEqual(signal.getsignal(sig), original_handler)
                record = json.loads(
                    (state_dir / "session.json").read_text(encoding="utf-8"))
                self.assertEqual(record["state"], "failed")
                self.assertTrue(record["error"])
                self.assertFalse(all(record["ready"].values()))
                self.assertEqual(
                    vsession_lib.session_status(session, root), "failed")
                spawned = {entry["pid"] for entry in record["processes"]}
                signaled = {pid for pid, _ in ops.signals}
                self.assertEqual(signaled, spawned)
                self.assertTrue(all(
                    sig_value == signal.SIGTERM
                    for _, sig_value in ops.signals))
                self.assertTrue((state_dir / "logs" / "kwin.log").exists())
                self.assertTrue((state_dir / "env.json").exists())
                self.assertFalse(
                    (state_dir / "run" / "bootstrap.sh").exists())
                self.assertFalse(os.path.lexists(
                    vsession.runtime_alias(session)))

    def _install_ops(self, ops):
        p1 = mock.patch.object(
            vsession_lib, "proc_start_time",
            side_effect=ops.proc_start_time)
        p2 = mock.patch.object(
            vsession_lib, "pid_owned", side_effect=ops.pid_owned)
        p3 = mock.patch.object(
            vsession_lib, "proc_has_marker",
            side_effect=ops.proc_has_marker)
        p4 = mock.patch.object(
            vsession_lib, "owned_session_pids",
            side_effect=ops.owned_session_pids)
        p5 = mock.patch.object(
            vsession_lib, "proc_cmdline",
            side_effect=ops.proc_cmdline)
        p6 = mock.patch.object(
            vsession_lib, "proc_marker_state",
            side_effect=ops.proc_marker_state)
        for patcher in (p1, p2, p3, p4, p5, p6):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_start_reuses_live_and_cleans_failed_then_fails_closed_on_readiness(self):
        bins = FakeBins()

        # 1. Live session is reused without launching anything.
        reuse_root = self.base / "reuse"
        reuse_dir = self.write_session(
            "sess-a",
            {
                "version": 1,
                "session": "sess-a",
                "state": "running",
                "created": 1.0,
                "width": 1024,
                "height": 768,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 4001,
                    "start_time": "40010", "cmd": ["kwin_wayland"],
                }],
                "ready": {key: True for key in READY_KEYS},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-5", DISPLAY=":5"),
            root=reuse_root,
        )
        out = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", reuse_root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="running"), \
                mock.patch.object(
                    vsession, "_require_binaries",
                    side_effect=AssertionError("must not resolve bins")), \
                mock.patch.object(
                    vsession.subprocess, "Popen",
                    side_effect=AssertionError("must not spawn")), \
                contextlib.redirect_stdout(out):
            rc = vsession.main([
                "start", "--session", "sess-a",
                "--width", "800", "--height", "600",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().strip(),
            "vsession=running session=sess-a size=1024x768 "
            "wayland=wayland-5 display=:5 pid=4001 "
            "state_dir=%s reused=1" % reuse_dir)

        # 2. Existing failed state is cleaned (owned pid stopped) then fresh.
        clean_root = self.base / "clean"
        clean_dir = self.write_session(
            "sess-b",
            {
                "version": 1,
                "session": "sess-b",
                "state": "failed",
                "created": 1.0,
                "width": 640,
                "height": 480,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 4002,
                    "start_time": "st4002", "cmd": ["kwin_wayland"],
                }],
                "ready": {},
            },
            root=clean_root,
        )
        (clean_dir / "logs").mkdir(parents=True)
        (clean_dir / "logs" / "kwin.log").write_text(
            "old-log-content\n", encoding="utf-8")
        ops = FakeOps()
        ops.register(4002, owned=True, marker=True, start_time="st4002",
                     cmdline=["kwin_wayland"])
        self._install_ops(ops)
        spawner = FakeSpawner(bins, ops, session_dir=clean_dir)
        runner = FakeRunner()
        probe_ok = {key: True for key in READY_KEYS}
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", clean_root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="failed"), \
                mock.patch.object(
                    vsession, "_require_binaries",
                    return_value=bins.values), \
                mock.patch.object(
                    vsession.subprocess, "Popen", side_effect=spawner), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=runner), \
                mock.patch.object(
                    vsession, "probe_readiness", return_value=probe_ok), \
                mock.patch.object(vsession.os, "kill", side_effect=ops.kill), \
                mock.patch.dict(os.environ, {
                    "HOME": "/home/tester",
                    "PATH": "/usr/bin:/bin",
                }), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = vsession.main([
                "start", "--session", "sess-b",
                "--width", "1280", "--height", "800",
            ])
        self.assertEqual(rc, 0, err.getvalue())
        err_text = err.getvalue()
        self.assertEqual(err_text, "")
        final_record = json.loads(
            (clean_dir / "session.json").read_text(encoding="utf-8"))
        kwin_pid = [
            entry["pid"] for entry in final_record["processes"]
            if entry["role"] == "kwin"
        ][0]
        self.assertEqual(
            out.getvalue().strip(),
            "vsession=started session=sess-b size=1280x800 "
            "wayland=wayland-0 display=:7 pid=%d state_dir=%s"
            % (kwin_pid, clean_dir))
        self.assertIn((4002, signal.SIGTERM), ops.signals)
        self.assertEqual(len(spawner.calls), 4)
        self.assertTrue(all(
            state == "starting" for state in spawner.observed_states))
        bus_cmd, bus_kwargs = spawner.calls[0]
        self.assertEqual(bus_cmd, [
            bins.values["dbus"], "--session", "--nofork",
            "--address=unix:path=%s" % (clean_dir / "run" / "bus"),
            "--nopidfile",
        ])
        kwin_cmd, kwin_kwargs = spawner.calls[1]
        bootstrap_wrapper = clean_dir / "run" / "bootstrap.sh"
        self.assertEqual(kwin_cmd, [
            bins.values["kwin"], "--virtual", "--xwayland",
            "--no-lockscreen", "--socket", "wayland-0",
            "--width", "1280", "--height", "800",
            str(bootstrap_wrapper),
        ])
        atspi_cmd, atspi_kwargs = spawner.calls[2]
        self.assertEqual(
            atspi_cmd, [bins.values["atspi_launcher"],
                        "--launch-immediately"])
        self.assertNotIn("AT_SPI_BUS_ADDRESS", atspi_kwargs["env"])
        registry_cmd, registry_kwargs = spawner.calls[3]
        self.assertEqual(registry_cmd, [bins.values["atspi_registry"]])
        self.assertEqual(
            registry_kwargs["env"]["AT_SPI_BUS_ADDRESS"],
            "unix:path=/tmp/private/atspi/bus")
        self.assertTrue((clean_dir / "logs" / "atspi.log").exists())
        self.assertTrue(bootstrap_wrapper.exists())
        self.assertEqual(
            stat.S_IMODE(os.stat(bootstrap_wrapper).st_mode), 0o700)
        wrapper_text = bootstrap_wrapper.read_text(encoding="utf-8")
        self.assertIn("_bootstrap", wrapper_text)
        self.assertIn(shlex.quote(str(clean_dir / "env.json")),
                      wrapper_text)
        self.assertIn(shlex.quote(sys.executable), wrapper_text)
        for kwargs in (bus_kwargs, kwin_kwargs,
                       atspi_kwargs, registry_kwargs):
            self.assertTrue(kwargs.get("text"))
            self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
            self.assertEqual(kwargs.get("stderr"), subprocess.STDOUT)
            self.assertTrue(kwargs.get("start_new_session"))
            env = kwargs["env"]
            self.assertEqual(env[vsession_lib.MARKER], "sess-b")
            runtime_alias = vsession.runtime_alias("sess-b")
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(runtime_alias))
            self.assertEqual(
                env["XDG_CONFIG_HOME"], str(clean_dir / "config"))
            self.assertEqual(
                env["DBUS_SESSION_BUS_ADDRESS"],
                "unix:path=%s" % (clean_dir / "run" / "bus"))
            self.assertEqual(env["XKB_DEFAULT_LAYOUT"], "us")
            self.assertEqual(env["XDG_CURRENT_DESKTOP"], "KDE")
            self.assertEqual(env["XDG_SESSION_TYPE"], "wayland")
            self.assertEqual(env["HOME"], "/home/tester")
            self.assertTrue(env["PATH"])
        self.assertEqual(
            (clean_dir / "logs" / "kwin.log").read_text(encoding="utf-8"),
            "")
        self.assertEqual(
            (clean_dir / "config" / "kxkbrc").read_text(encoding="utf-8"),
            "[Layout]\nUse=true\nLayoutList=us\n")
        self.assertEqual(
            stat.S_IMODE(os.stat(clean_dir).st_mode), 0o700)
        for name in ("run", "config", "cache", "state", "data", "logs"):
            self.assertEqual(
                stat.S_IMODE(os.stat(clean_dir / name).st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE(os.stat(clean_dir / "env.json").st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE(os.stat(clean_dir / "session.json").st_mode),
            0o600)
        merged_env = json.loads(
            (clean_dir / "env.json").read_text(encoding="utf-8"))
        self.assertEqual(merged_env["WAYLAND_DISPLAY"], "wayland-0")
        self.assertEqual(merged_env["DISPLAY"], ":7")
        self.assertEqual(
            merged_env["XAUTHORITY"], "/tmp/private/Xauthority")
        self.assertEqual(
            merged_env["AT_SPI_BUS_ADDRESS"],
            "unix:path=/tmp/private/atspi/bus")
        self.assertEqual(merged_env[vsession_lib.MARKER], "sess-b")
        runtime_alias = vsession.runtime_alias("sess-b")
        self.assertEqual(merged_env["XDG_RUNTIME_DIR"],
                         str(runtime_alias))
        self.assertTrue(runtime_alias.is_symlink())
        self.assertEqual(
            os.readlink(runtime_alias), str(clean_dir / "run"))
        self.assertTrue((clean_dir / "run").is_dir())
        self.assertEqual(
            final_record["paths"]["runtime"], str(runtime_alias))
        self.assertEqual(
            final_record["paths"]["runtime_alias"], str(runtime_alias))
        self.assertEqual(
            final_record["paths"]["runtime_dir"], str(clean_dir / "run"))
        self.assertEqual(final_record["state"], "running")
        self.assertEqual(final_record["width"], 1280)
        self.assertEqual(final_record["height"], 800)
        self.assertEqual(final_record["version"], 1)
        self.assertTrue(all(final_record["ready"].values()))
        roles = [entry["role"] for entry in final_record["processes"]]
        self.assertIn("dbus", roles)
        self.assertIn("kwin", roles)
        self.assertEqual(roles.count("atspi"), 2)
        for entry in final_record["processes"]:
            self.assertEqual(entry["start_time"], "st%d" % entry["pid"])
            self.assertTrue(entry["cmd"])

        # 3. Readiness failure writes failed, keeps logs, stops owned only.
        fail_root = self.base / "fail"
        ops = FakeOps()
        ops.register(5100, owned=True, marker=True)
        ops.register(5101, owned=False, marker=True)
        ops.register(5102, owned=True, marker=False)
        self._install_ops(ops)
        fail_dir = vsession_lib.session_dir("sess-c", fail_root)
        spawner = FakeSpawner(bins, ops, session_dir=fail_dir)
        spawner.pid = 5201
        runner = FakeRunner()
        seen = {}

        def failing_probe(env, timeout=15.0, kwin_proc=None, **kwargs):
            record = json.loads(
                (fail_dir / "session.json").read_text(encoding="utf-8"))
            seen["state"] = record.get("state")
            seen["ready"] = record.get("ready")
            seen["env"] = dict(env)
            return {
                "wayland_socket": True,
                "wayland_protocols": False,
                "x11": False,
                "screenshot2": False,
                "capture": False,
                "atspi": False,
            }

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", fail_root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="absent"), \
                mock.patch.object(
                    vsession, "_require_binaries",
                    return_value=bins.values), \
                mock.patch.object(
                    vsession.subprocess, "Popen", side_effect=spawner), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=runner), \
                mock.patch.object(
                    vsession, "probe_readiness", side_effect=failing_probe), \
                mock.patch.object(vsession.os, "kill", side_effect=ops.kill), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = vsession.main(["start", "--session", "sess-c"])
        self.assertEqual(rc, 1)
        self.assertEqual(out.getvalue(), "")
        error_text = err.getvalue()
        self.assertIn("vsession.py: error:", error_text)
        self.assertIn(str(fail_dir / "logs" / "kwin.log"), error_text)
        record = json.loads(
            (fail_dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "failed")
        self.assertIn("paths", record)
        self.assertIn("processes", record)
        self.assertFalse(all(record["ready"].values()))
        self.assertTrue((fail_dir / "logs" / "kwin.log").exists())
        self.assertTrue((fail_dir / "env.json").exists())
        self.assertFalse(
            (fail_dir / "run" / "bootstrap.sh").exists())
        self.assertFalse(os.path.lexists(
            vsession.runtime_alias("sess-c")))
        self.assertEqual(seen["state"], "running")
        self.assertFalse(any(seen["ready"].values()))
        self.assertEqual(
            seen["env"]["AT_SPI_BUS_ADDRESS"],
            "unix:path=/tmp/private/atspi/bus")
        self.assertEqual(seen["env"][vsession_lib.MARKER], "sess-c")
        signaled = {pid for pid, sig in ops.signals}
        expected_signaled = {5100} | {
            entry["pid"] for entry in record["processes"]}
        self.assertEqual(signaled, expected_signaled)
        self.assertNotIn(5101, signaled)
        self.assertNotIn(5102, signaled)
        self.assertTrue(all(
            sig == signal.SIGTERM for _, sig in ops.signals))


    def test_start_keyboard_interrupt_writes_failed_and_terminates_owned(self):
        root = self.base / "kbroot"
        bins = FakeBins()
        ops = FakeOps()
        self._install_ops(ops)
        state_dir = vsession_lib.session_dir("kb-sess", root)
        spawner = FakeSpawner(bins, ops, session_dir=state_dir)
        spawner.pid = 6101
        runner = FakeRunner()
        with mock.patch.object(vsession, "STATE_ROOT", root), \
                mock.patch.object(
                    vsession, "_require_binaries",
                    return_value=bins.values), \
                mock.patch.object(
                    vsession.subprocess, "Popen", side_effect=spawner), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=runner), \
                mock.patch.object(
                    vsession, "probe_readiness",
                    side_effect=KeyboardInterrupt), \
                mock.patch.object(vsession.os, "kill", side_effect=ops.kill):
            with self.assertRaises(KeyboardInterrupt):
                vsession.start_session("kb-sess", root=root)
        record = json.loads(
            (state_dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "failed")
        self.assertTrue(record["error"])
        self.assertFalse(all(record["ready"].values()))
        self.assertEqual(
            vsession_lib.session_status("kb-sess", root), "failed")
        spawned = {entry["pid"] for entry in record["processes"]}
        signaled = {pid for pid, sig in ops.signals}
        self.assertEqual(signaled, spawned)
        self.assertTrue(all(sig == signal.SIGTERM for _, sig in ops.signals))
        self.assertTrue((state_dir / "logs" / "kwin.log").exists())
        self.assertTrue((state_dir / "env.json").exists())
        self.assertFalse(
            (state_dir / "run" / "bootstrap.sh").exists())
        self.assertFalse(os.path.lexists(
            vsession.runtime_alias("kb-sess")))

class StatusListEnvRunTests(FakeProcTestCase):
    def _setup_status_sessions(self):
        root = self.base / "statusroot"
        statuses = {
            "alpha": "running",
            "failed": "failed",
            "stale": "stale",
            "corrupt": "corrupt",
        }
        alpha_dir = self.write_session(
            "alpha",
            {
                "version": 1,
                "session": "alpha",
                "state": "running",
                "created": 1.0,
                "width": 1920,
                "height": 1080,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 4321,
                    "start_time": "43210", "cmd": ["kwin_wayland"],
                }],
                "ready": {key: True for key in READY_KEYS},
            },
            {
                "WAYLAND_DISPLAY": "wayland-0",
                "DISPLAY": ":1",
                "XAUTHORITY": "/tmp/my auth's",
                "XDG_RUNTIME_DIR": "/tmp/alpha/run",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/alpha/run/bus",
                "AT_SPI_BUS_ADDRESS": "unix:path=/tmp/alpha/atspi",
                "XDG_CONFIG_HOME": "/tmp/alpha/config",
                "XDG_CACHE_HOME": "/tmp/alpha/cache",
                "XDG_STATE_HOME": "/tmp/alpha/state",
                "XDG_DATA_HOME": "/tmp/alpha/data",
            },
            root=root,
        )
        failed_dir = self.write_session(
            "failed",
            {
                "version": 1,
                "session": "failed",
                "state": "failed",
                "created": 1.0,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 555,
                    "start_time": "5550", "cmd": ["kwin_wayland"],
                }],
                "ready": {},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-1", DISPLAY=":2"),
            root=root,
        )
        stale_dir = self.write_session(
            "stale",
            {
                "version": 1,
                "session": "stale",
                "state": "running",
                "created": 1.0,
                "width": 1280,
                "height": 800,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 666,
                    "start_time": "6660", "cmd": ["kwin_wayland"],
                }],
                "ready": {},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-2", DISPLAY=":3"),
            root=root,
        )
        corrupt_dir = self.write_session(
            "corrupt",
            {"session": "corrupt", "state": "bogus"},
            root=root,
        )
        (root / ".locks").mkdir(parents=True)
        (root / ".locks" / "some.lock").write_text("", encoding="utf-8")
        (root / "notes.txt").write_text("not a session", encoding="utf-8")
        return root, statuses, {
            "alpha": alpha_dir,
            "failed": failed_dir,
            "stale": stale_dir,
            "corrupt": corrupt_dir,
        }

    def test_status_list_env_output_and_failures(self):
        root, statuses, dirs = self._setup_status_sessions()

        def fake_status(session, *args, **kwargs):
            return statuses.get(session, "absent")

        with mock.patch.object(vsession, "STATE_ROOT", root), \
                mock.patch.object(
                    vsession_lib, "session_status",
                    side_effect=fake_status):
            def run_cli(argv):
                out = io.StringIO()
                err = io.StringIO()
                with contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(err):
                    code = vsession.main(argv)
                return code, out.getvalue(), err.getvalue()

            code, out, err = run_cli(
                ["status", "--session", "alpha"])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertEqual(
                out.strip(),
                "vsession=alpha state=running state_dir=%s "
                "pid=4321 wayland=wayland-0 display=:1" % dirs["alpha"])

            code, out, err = run_cli(["status", "--session", "missing"])
            self.assertEqual(code, 1)
            self.assertEqual(
                out.strip(),
                "vsession=missing state=absent state_dir=%s "
                "pid=- wayland=- display=-"
                % vsession_lib.session_dir("missing", root))

            code, out, err = run_cli(["status", "--session", "failed"])
            self.assertEqual(code, 1)
            self.assertEqual(
                out.strip(),
                "vsession=failed state=failed state_dir=%s "
                "pid=555 wayland=wayland-1 display=:2" % dirs["failed"])

            code, out, err = run_cli(["status", "--session", "stale"])
            self.assertEqual(code, 1)
            self.assertEqual(
                out.strip(),
                "vsession=stale state=stale state_dir=%s "
                "pid=666 wayland=wayland-2 display=:3" % dirs["stale"])

            code, out, err = run_cli(["status", "--session", "corrupt"])
            self.assertEqual(code, 1)
            self.assertEqual(
                out.strip(),
                "vsession=corrupt state=corrupt state_dir=%s "
                "pid=- wayland=- display=-" % dirs["corrupt"])

            with mock.patch.dict(
                    os.environ, {"OPENCODE_SESSION_ID": "alpha"}):
                code, out, err = run_cli(["status"])
            self.assertEqual(code, 0)
            self.assertIn("vsession=alpha state=running", out)

            code, out, err = run_cli(["list"])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertEqual(out.splitlines(), [
                "session=alpha state=running size=1920x1080 "
                "state_dir=%s" % dirs["alpha"],
                "session=corrupt state=corrupt size=?x? "
                "state_dir=%s" % dirs["corrupt"],
                "session=failed state=failed size=?x? "
                "state_dir=%s" % dirs["failed"],
                "session=stale state=stale size=1280x800 "
                "state_dir=%s" % dirs["stale"],
            ])

            expected_env = {
                "WAYLAND_DISPLAY": "wayland-0",
                "DISPLAY": ":1",
                "XAUTHORITY": "/tmp/my auth's",
                "XDG_RUNTIME_DIR": "/tmp/alpha/run",
                "DBUS_SESSION_BUS_ADDRESS":
                    "unix:path=/tmp/alpha/run/bus",
                "AT_SPI_BUS_ADDRESS": "unix:path=/tmp/alpha/atspi",
                "XDG_CONFIG_HOME": "/tmp/alpha/config",
                "XDG_CACHE_HOME": "/tmp/alpha/cache",
                "XDG_STATE_HOME": "/tmp/alpha/state",
                "XDG_DATA_HOME": "/tmp/alpha/data",
                vsession_lib.MARKER: "alpha",
            }
            code, out, err = run_cli(["env", "--session", "alpha"])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            expected_lines = [
                "export %s=%s" % (
                    key, shlex.quote(str(expected_env[key])))
                for key in sorted(expected_env)
            ]
            self.assertEqual(out.splitlines(), expected_lines)

            code, out, err = run_cli(
                ["env", "--session", "alpha", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertEqual(
                out, json.dumps(expected_env, sort_keys=True) + "\n")

            for session in ("failed", "missing"):
                code, out, err = run_cli(
                    ["env", "--session", session])
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("vsession.py: error:", err)
                self.assertIn("not live", err)

            with mock.patch.object(
                    vsession.subprocess, "run",
                    side_effect=AssertionError("must not spawn")):
                code, out, err = run_cli(
                    ["run", "--session", "missing", "--", "true"])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("vsession.py: error:", err)

        # list yields nothing when root is absent and exits 0.
        absent_root = self.base / "no-root"
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", absent_root), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = vsession.main(["list"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    def test_run_strips_inherited_target_and_returns_child_status(self):
        root = self.base / "runroot"
        self.write_session(
            "rsess",
            {
                "version": 1,
                "session": "rsess",
                "state": "running",
                "created": 1.0,
                "width": 1920,
                "height": 1080,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 4321,
                    "start_time": "43210", "cmd": ["kwin_wayland"],
                }],
                "ready": {key: True for key in READY_KEYS},
            },
            dict(
                ENV_DEFAULTS,
                WAYLAND_DISPLAY="wayland-9",
                DISPLAY=":42",
                XAUTHORITY="/tmp/my auth's",
                XDG_RUNTIME_DIR="/tmp/rsess/run",
                DBUS_SESSION_BUS_ADDRESS="unix:path=/tmp/rsess/run/bus",
            ),
            root=root,
        )
        seen = []

        def fake_run(cmd, env=None, **kwargs):
            seen.append((list(cmd), dict(env or {}), kwargs))
            sys.stdout.write("child-out\n")
            return SimpleNamespace(returncode=7)

        outer = {
            "COMPUTER_USE_TARGET": "real",
            "OUTER_VAR": "keep",
            "DISPLAY": ":0",
            "WAYLAND_DISPLAY": "wayland-real",
            "WAYLAND_SOCKET": "9",
            "XAUTHORITY": "/real/Xauthority",
        }
        with mock.patch.object(vsession, "STATE_ROOT", root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="running"), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=fake_run), \
                mock.patch.dict(os.environ, outer, clear=False):
            os.environ.pop(vsession_lib.MARKER, None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = vsession.main([
                    "run", "--session", "rsess", "--",
                    "fake-cmd", "arg1",
                ])
        self.assertEqual(code, 7)
        self.assertEqual(out.getvalue(), "child-out\n")
        self.assertEqual(len(seen), 1)
        cmd, env, kwargs = seen[0]
        self.assertEqual(cmd, ["fake-cmd", "arg1"])
        self.assertNotIn("COMPUTER_USE_TARGET", env)
        self.assertNotIn("WAYLAND_SOCKET", env)
        self.assertEqual(env[vsession_lib.MARKER], "rsess")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-9")
        self.assertEqual(env["DISPLAY"], ":42")
        self.assertEqual(env["XAUTHORITY"], "/tmp/my auth's")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/tmp/rsess/run")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"],
                         "unix:path=/tmp/rsess/run/bus")
        self.assertEqual(env["OUTER_VAR"], "keep")

        for negative, expected in ((-15, 143), (-9, 137)):
            def fake_negative_run(cmd, env=None, **kwargs):
                return SimpleNamespace(returncode=negative)
            with mock.patch.object(vsession, "STATE_ROOT", root), \
                    mock.patch.object(
                        vsession_lib, "session_status",
                        return_value="running"), \
                    mock.patch.object(
                        vsession.subprocess, "run",
                        side_effect=fake_negative_run), \
                    mock.patch.dict(os.environ, outer, clear=False):
                code = vsession.main([
                    "run", "--session", "rsess", "--", "fake-cmd",
                ])
            self.assertEqual(code, expected)


class StopSessionTests(FakeProcTestCase):
    def test_stop_terminates_only_verified_owned_and_is_idempotent(self):
        root = self.base / "stoproot"
        session = "stop-sess"
        current_pid = os.getpid()
        ancestor_pid = 450
        marker = ("%s=%s" % (vsession_lib.MARKER, session)).encode("utf-8")
        self.add_proc(
            current_pid, comm="python3", starttime="100",
            ppid=ancestor_pid,
            environ=marker + b"\0COMPUTER_USE_TARGET=real\0")
        self.add_proc(
            ancestor_pid, comm="bash", starttime="101", ppid=1,
            environ=marker + b"\0")
        self.add_proc(
            501, comm="app", starttime="50100", ppid=1,
            environ=marker + b"\0OTHER=1\0")
        self.add_proc(
            502, comm="app", starttime="50200", ppid=1,
            environ=b"COMPUTER_USE_VIRTUAL_SESSION=other\0")
        self.add_proc(
            503, comm="app", starttime="50300", ppid=1,
            environ=marker + b"\0")
        self.add_proc(
            601, comm="kwin_wayland", starttime="60100", ppid=1,
            cmdline=["/usr/bin/kwin_wayland", "--virtual"],
            environ=marker + b"\0")
        self.add_proc(
            602, comm="dbus-daemon", starttime="60200", ppid=1,
            cmdline=["/usr/bin/dbus-daemon", "--session"],
            environ=b"OTHER=1\0")
        state_dir = self.write_session(
            session,
            {
                "version": 1,
                "session": session,
                "state": "running",
                "created": 1.0,
                "width": 800,
                "height": 600,
                "paths": {
                    "dir": str(root / "x"),
                    "kwin_log": str(root / "x" / "logs" / "kwin.log"),
                },
                "processes": [
                    {
                        "role": "kwin", "pid": 601,
                        "start_time": "60100",
                        "cmd": ["/usr/bin/kwin_wayland", "--virtual"],
                    },
                    {
                        "role": "dbus", "pid": 602,
                        "start_time": "wrong-start",
                        "cmd": ["/usr/bin/dbus-daemon", "--session"],
                    },
                ],
                "ready": {},
            },
            root=root,
        )
        (state_dir / "logs").mkdir()
        (state_dir / "logs" / "kwin.log").write_text("log\n",
                                                      encoding="utf-8")
        (state_dir / "run").mkdir()
        (state_dir / "run" / "bootstrap.sh").write_text(
            "#!/bin/sh\n", encoding="utf-8")
        stop_alias = vsession.runtime_alias(session)
        vsession._ensure_runtime_alias(session, state_dir / "run")
        self.install_fake_proc()
        real_stat = os.stat
        foreign_target = str(self.proc / "503")

        def fake_stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            try:
                matches = str(path) == foreign_target
            except Exception:
                matches = False
            if matches:
                return SimpleNamespace(
                    st_uid=self.uid + 1, st_mode=result.st_mode)
            return result

        signals = []

        def fake_kill(pid, sig):
            signals.append((pid, int(sig)))
            if pid == 601 and sig == signal.SIGTERM:
                return
            if sig in (signal.SIGTERM, signal.SIGKILL):
                shutil.rmtree(self.proc / str(pid), ignore_errors=True)

        with mock.patch.object(
                vsession_lib.os, "stat", side_effect=fake_stat), \
                mock.patch.object(
                    vsession.os, "kill", side_effect=fake_kill):
            result = vsession.stop_session(
                session, root=root, grace=0.05)
        self.assertEqual(result, "stopped")
        signaled_pids = {pid for pid, sig in signals}
        self.assertEqual(signaled_pids, {501, 601})
        self.assertIn((601, signal.SIGTERM), signals)
        self.assertIn((601, signal.SIGKILL), signals)
        self.assertEqual(
            [sig for pid, sig in signals if pid == 501],
            [signal.SIGTERM])
        for untouched in (current_pid, ancestor_pid, 502, 503, 602):
            self.assertNotIn(untouched, signaled_pids)
        self.assertFalse(state_dir.exists())
        self.assertFalse((state_dir / "run" / "bootstrap.sh").exists())
        self.assertFalse(os.path.lexists(stop_alias))
        lock_file = vsession_lib.lock_path(session, root)
        self.assertTrue(lock_file.exists())
        self.assertEqual(
            stat.S_IMODE(os.stat(lock_file.parent).st_mode), 0o700)

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", root), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = vsession.main(["stop", "--session", session])
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(
            out.getvalue().strip(),
            "vsession=absent session=%s" % session)
        self.assertTrue(lock_file.exists())

    def test_stop_while_run_child_alive_does_not_deadlock(self):
        root = self.base / "liveroot"
        session = "live-run"
        marker = ("%s=%s" % (vsession_lib.MARKER, session)).encode("utf-8")
        self.add_proc(
            701, comm="kwin_wayland", starttime="70100", ppid=1,
            cmdline=["kwin_wayland", "--virtual"],
            environ=marker + b"\0")
        self.add_proc(
            702, comm="sleep", starttime="70200", ppid=1,
            cmdline=["sleep", "100"], environ=marker + b"\0")
        state_dir = self.write_session(
            session,
            {
                "version": 1,
                "session": session,
                "state": "running",
                "created": 1.0,
                "width": 800,
                "height": 600,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 701,
                    "start_time": "70100",
                    "cmd": ["kwin_wayland", "--virtual"],
                }],
                "ready": {key: True for key in READY_KEYS},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-9",
                 DISPLAY=":42"),
            root=root,
        )
        self.install_fake_proc()
        signals = []

        def fake_kill(pid, sig):
            signals.append((pid, int(sig)))
            if sig in (signal.SIGTERM, signal.SIGKILL):
                shutil.rmtree(self.proc / str(pid), ignore_errors=True)

        child_started = threading.Event()
        release = threading.Event()
        results = []

        def fake_run(cmd, env=None, **kwargs):
            child_started.set()
            release.wait(5)
            return SimpleNamespace(returncode=0)

        def worker():
            results.append(vsession.main([
                "run", "--session", session, "--", "sleep", "100",
            ]))

        with mock.patch.object(vsession, "STATE_ROOT", root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="running"), \
                mock.patch.object(
                    vsession.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(
                    vsession.os, "kill", side_effect=fake_kill):
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            try:
                self.assertTrue(child_started.wait(2.0))
                lock_ok = threading.Event()

                def acquire():
                    with vsession.session_lock(session, root=root):
                        lock_ok.set()

                locker = threading.Thread(target=acquire, daemon=True)
                locker.start()
                self.assertTrue(lock_ok.wait(2.0))
                locker.join(2.0)
                self.assertEqual(
                    vsession.stop_session(
                        session, root=root, grace=0.05),
                    "stopped")
                self.assertEqual(
                    {pid for pid, sig in signals}, {701, 702})
                self.assertTrue(thread.is_alive())
                self.assertEqual(results, [])
            finally:
                release.set()
                thread.join(2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [0])
        self.assertFalse(state_dir.exists())


    def test_stop_kills_recorded_process_with_unreadable_environ(self):
        root = self.base / "unreadable-root"
        session = "unreadable-env-sess"
        self.add_proc(
            621, comm="kwin_wayland", starttime="62100", ppid=1,
            cmdline=["/usr/bin/kwin_wayland", "--virtual"])
        (self.proc / "621" / "environ").mkdir()
        state_dir = self.write_session(
            session,
            {
                "version": 1,
                "session": session,
                "state": "running",
                "created": 1.0,
                "width": 800,
                "height": 600,
                "paths": {},
                "processes": [{
                    "role": "kwin", "pid": 621,
                    "start_time": "62100",
                    "cmd": ["/usr/bin/kwin_wayland", "--virtual"],
                }],
                "ready": {key: True for key in READY_KEYS},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-7", DISPLAY=":7"),
            root=root,
        )
        self.install_fake_proc()
        signals = []

        def fake_kill(pid, sig):
            signals.append((pid, int(sig)))
            if sig in (signal.SIGTERM, signal.SIGKILL):
                shutil.rmtree(self.proc / str(pid), ignore_errors=True)

        with mock.patch.object(vsession.os, "kill", side_effect=fake_kill):
            result = vsession.stop_session(
                session, root=root, grace=0.05)
        self.assertEqual(result, "stopped")
        self.assertEqual(signals, [(621, signal.SIGTERM)])
        self.assertFalse(state_dir.exists())

    def test_stop_skips_recorded_process_with_mismatched_command_or_missing_marker(self):
        root = self.base / "guardroot"
        session = "guard-sess"
        marker = ("%s=%s" % (vsession_lib.MARKER, session)).encode("utf-8")
        self.add_proc(
            611, comm="kwin_wayland", starttime="61100", ppid=1,
            cmdline=["/usr/bin/kwin_wayland", "--virtual"],
            environ=marker + b"\0")
        self.add_proc(
            612, comm="dbus-daemon", starttime="61200", ppid=1,
            cmdline=["/usr/bin/dbus-daemon", "--session"],
            environ=marker + b"\0")
        self.add_proc(
            613, comm="at-spi-bus-laun", starttime="61300", ppid=1,
            cmdline=["/usr/libexec/at-spi-bus-launcher",
                     "--launch-immediately"],
            environ=b"OTHER=1\0")
        state_dir = self.write_session(
            session,
            {
                "version": 1,
                "session": session,
                "state": "running",
                "created": 1.0,
                "width": 800,
                "height": 600,
                "paths": {},
                "processes": [
                    {
                        "role": "kwin", "pid": 611,
                        "start_time": "61100",
                        "cmd": ["/usr/bin/kwin_wayland", "--virtual"],
                    },
                    {
                        "role": "dbus", "pid": 612,
                        "start_time": "61200",
                        "cmd": ["/usr/bin/other-dbus", "--session"],
                    },
                    {
                        "role": "atspi", "pid": 613,
                        "start_time": "61300",
                        "cmd": ["/usr/libexec/at-spi-bus-launcher",
                                "--launch-immediately"],
                    },
                ],
                "ready": {key: True for key in READY_KEYS},
            },
            dict(ENV_DEFAULTS, WAYLAND_DISPLAY="wayland-8", DISPLAY=":8"),
            root=root,
        )
        self.install_fake_proc()
        signals = []

        def fake_kill(pid, sig):
            signals.append((pid, int(sig)))
            if sig in (signal.SIGTERM, signal.SIGKILL):
                shutil.rmtree(self.proc / str(pid), ignore_errors=True)

        with mock.patch.object(vsession.os, "kill", side_effect=fake_kill):
            result = vsession.stop_session(
                session, root=root, grace=0.05)
        self.assertEqual(result, "stopped")
        self.assertEqual(signals, [(611, signal.SIGTERM)])
        self.assertFalse(state_dir.exists())


class ReadinessProbeTests(FakeProcTestCase):
    def test_probe_readiness_runs_all_checks_and_accepts_private_env(self):
        runtime = self.base / "probe-run"
        runtime.mkdir(mode=0o700)
        (runtime / "wayland-0").write_text("", encoding="utf-8")
        env = dict(ENV_DEFAULTS)
        env["XDG_RUNTIME_DIR"] = str(runtime)
        env["WAYLAND_DISPLAY"] = "wayland-0"
        env[vsession_lib.MARKER] = "probe-sess"
        calls = []

        def fake_run(cmd, **kwargs):
            cmd = [str(item) for item in cmd]
            calls.append((cmd, kwargs))
            joined = " ".join(cmd)
            if Path(cmd[0]).name == "wayland-info":
                out = (
                    "interface: org_kde_kwin_fake_input\n"
                    "interface: zwlr_layer_shell_v1\n"
                )
                return subprocess.CompletedProcess(cmd, 0, out, "")
            if Path(cmd[0]).name == "xwin":
                self.assertEqual(cmd[1:], ["list"])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "Properties.Get" in joined:
                return subprocess.CompletedProcess(cmd, 0, "(<10>)\n", "")
            if "ListNames" in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, "['org.kde.KWin']\n", "")
            if "-c" in cmd and "cmd_apps" in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, "no accessible applications\n", "")
            if "-c" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, "size=800x600\n", "")
            raise AssertionError("unexpected command: %r" % (cmd,))

        with mock.patch.object(
                vsession.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(
                    vsession_lib, "session_status",
                    return_value="running"):
            result = vsession.probe_readiness(
                env, timeout=1.0, kwin_proc=_process(1))
        self.assertEqual(result, {key: True for key in READY_KEYS})
        capture_calls = [
            kwargs for cmd, kwargs in calls
            if "-c" in cmd and "shot._capture_workspace_raw" in " ".join(cmd)
        ]
        self.assertEqual(len(capture_calls), 1)
        pythonpath = capture_calls[0]["env"]["PYTHONPATH"]
        self.assertTrue(pythonpath.startswith(
            str(ROOT / "skill" / "scripts")))
        atspi_calls = [
            kwargs for cmd, kwargs in calls
            if "-c" in cmd and "cmd_apps" in " ".join(cmd)
        ]
        self.assertEqual(len(atspi_calls), 1)
        self.assertTrue(atspi_calls[0]["env"]["PYTHONPATH"].startswith(
            str(ROOT / "skill" / "scripts")))
        for cmd, kwargs in calls:
            self.assertEqual(
                kwargs["env"][vsession_lib.MARKER], "probe-sess")

    def test_probe_readiness_fails_fast_when_kwin_exited(self):
        env = dict(ENV_DEFAULTS)
        with mock.patch.object(
                vsession.subprocess, "run",
                side_effect=AssertionError("must not probe")), \
                mock.patch.object(
                    vsession_lib, "session_status",
                    return_value="running"):
            result = vsession.probe_readiness(
                env, timeout=5.0,
                kwin_proc=_process(1, returncode=1))
        self.assertEqual(result, {key: False for key in READY_KEYS})


class ValidationAndErrorTests(FakeProcTestCase):
    def test_start_validation_and_error_paths(self):
        root = self.base / "valroot"

        for argv in (
            ["start", "--width", "319"],
            ["start", "--width", "7681"],
            ["start", "--height", "239"],
            ["start", "--height", "4321"],
            ["start", "--width", "abc"],
        ):
            err = io.StringIO()
            with mock.patch.object(vsession, "STATE_ROOT", root), \
                    contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    vsession.main(argv)
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("error", err.getvalue())

        for argv in (
            ["run", "--session", "x", "--"],
            ["run", "--session", "x", "echo", "hi"],
            ["run"],
            ["_bootstrap"],
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    vsession.main(argv)
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("error", err.getvalue())

        env_path = self.base / "boot" / "env.json"
        env_path.parent.mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {
            "WAYLAND_DISPLAY": "wayland-0",
            "DISPLAY": ":1",
            "UNRELATED": "ignored",
        }, clear=True):
            code = vsession.main(["_bootstrap", str(env_path)])
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(env_path.read_text(encoding="utf-8")),
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":1"})
        self.assertEqual(
            stat.S_IMODE(os.stat(env_path).st_mode), 0o600)

        # Invalid session environment fails nonzero.
        bad_root = self.base / "badenv"
        self.write_session(
            "badenv",
            {
                "version": 1, "session": "badenv", "state": "running",
                "created": 1.0, "width": 800, "height": 600,
                "paths": {}, "processes": [], "ready": {},
            },
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":1"},
            root=bad_root,
        )
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(vsession, "STATE_ROOT", bad_root), \
                mock.patch.object(
                    vsession_lib, "session_status", return_value="running"), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = vsession.main(["env", "--session", "badenv"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("vsession.py: error:", err.getvalue())
        self.assertIn("missing required keys", err.getvalue())

        # Invalid COMPUTER_USE_TARGET from the shared resolver fails nonzero.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                session_env.ensure_session_env(
                    env={"COMPUTER_USE_TARGET": "bogus"},
                    state_root=root)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("COMPUTER_USE_TARGET", err.getvalue())

        # Missing binary fails closed without creating session state.
        missing_root = self.base / "missingbins"
        err = io.StringIO()
        with mock.patch.object(
                vsession, "STATE_ROOT", missing_root), \
                mock.patch.object(
                    vsession.shutil, "which",
                    side_effect=lambda name: (
                        None if name == "kwin_wayland"
                        else "/usr/bin/" + name)), \
                contextlib.redirect_stderr(err):
            code = vsession.main(["start", "--session", "nobins"])
        self.assertEqual(code, 1)
        self.assertIn("vsession.py: error:", err.getvalue())
        self.assertIn("kwin_wayland", err.getvalue())
        self.assertFalse(
            vsession_lib.session_dir("nobins", missing_root).exists())


if __name__ == "__main__":
    unittest.main()
