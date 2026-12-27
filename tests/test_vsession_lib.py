import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import session_env
import vsession_lib

READY_KEYS = (
    "wayland_socket",
    "wayland_protocols",
    "x11",
    "screenshot2",
    "capture",
    "atspi",
)


def _stat_text(pid, comm, state, ppid, starttime):
    fields = [state, str(ppid)] + ["0"] * 17 + [str(starttime)]
    return "%d (%s) %s\n" % (pid, comm, " ".join(fields))


class FakeProcMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.proc = self.base / "proc"
        self.proc.mkdir()
        self.root = self.base / "state"
        self.uid = os.getuid()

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

    def write_session(self, session, record, env_data=None):
        directory = vsession_lib.session_dir(session, self.root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "session.json").write_text(
            json.dumps(record), encoding="utf-8")
        if env_data is not None:
            (directory / "env.json").write_text(
                json.dumps(env_data), encoding="utf-8")
        return directory


class SessionKeyAndPathTests(FakeProcMixin, unittest.TestCase):
    def test_session_key_and_paths_match_cursor_style(self):
        session = "S 1"
        digest = hashlib.sha256(b"S 1").hexdigest()[:8]
        self.assertEqual(vsession_lib.session_key(session), "S_1-" + digest)
        self.assertEqual(
            vsession_lib.session_key("x" * 80),
            ("x" * 48) + "-" + hashlib.sha256(("x" * 80).encode()).hexdigest()[:8],
        )
        self.assertEqual(
            vsession_lib.session_key("???"),
            "___-" + hashlib.sha256(b"???").hexdigest()[:8],
        )
        self.assertEqual(
            vsession_lib.session_dir(session, self.root),
            self.root / ("S_1-" + digest),
        )
        lock = vsession_lib.lock_path(session, self.root)
        self.assertEqual(
            lock, self.root / ".locks" / ("S_1-" + digest + ".lock"))
        self.assertNotEqual(lock.parent, vsession_lib.session_dir(
            session, self.root))

    def test_resolve_session_id_precedence(self):
        self.assertEqual(
            vsession_lib.resolve_session_id("arg", {"OPENCODE_SESSION_ID": "env"}),
            "arg")
        self.assertEqual(
            vsession_lib.resolve_session_id(None, {"OPENCODE_SESSION_ID": "env"}),
            "env")
        self.assertEqual(vsession_lib.resolve_session_id(None, {}),
                         "default-session")
        self.assertEqual(
            vsession_lib.resolve_session_id("", {"OPENCODE_SESSION_ID": "env"}),
            "env")


class ProcHelperTests(FakeProcMixin, unittest.TestCase):
    def test_proc_helpers_parse_stat_cmdline_and_ppid(self):
        self.add_proc(
            200, comm="weird (name) with spaces", starttime="987654", ppid=41,
            cmdline=["weird (name) with spaces", "--flag"])
        self.assertEqual(vsession_lib.proc_start_time(200, self.proc), "987654")
        self.assertEqual(vsession_lib.proc_ppid(200, self.proc), 41)
        self.assertEqual(
            vsession_lib.proc_cmdline(200, self.proc),
            ["weird (name) with spaces", "--flag"])
        self.assertIsNone(vsession_lib.proc_start_time(999, self.proc))
        self.assertIsNone(vsession_lib.proc_ppid(999, self.proc))
        self.assertEqual(vsession_lib.proc_cmdline(999, self.proc), [])

    def test_pid_owned_checks_uid_start_time_and_command(self):
        self.add_proc(301, comm="kwin_wayland", starttime="555")
        self.assertTrue(vsession_lib.pid_owned(301, "555", self.uid, self.proc))
        self.assertFalse(vsession_lib.pid_owned(301, "556", self.uid, self.proc))
        self.assertFalse(vsession_lib.pid_owned(
            301, "555", self.uid + 1, self.proc))
        self.assertFalse(vsession_lib.pid_owned(301, None, self.uid, self.proc))
        self.assertFalse(vsession_lib.pid_owned(999, "555", self.uid, self.proc))

    def test_proc_marker_state_distinguishes_match_missing_and_unreadable(self):
        session = "marker-state-session"
        marker = ("%s=%s" % (vsession_lib.MARKER, session)).encode("utf-8")
        self.add_proc(331, environ=marker + b"\0")
        self.add_proc(332, environ=b"OTHER=1\0")
        self.add_proc(333)
        self.add_proc(334, environ=b"OTHER=1\0")

        self.assertEqual(
            vsession_lib.proc_marker_state(331, session, self.proc), "match")
        self.assertTrue(vsession_lib.proc_has_marker(331, session, self.proc))
        self.assertEqual(
            vsession_lib.proc_marker_state(332, session, self.proc),
            "missing")
        self.assertFalse(vsession_lib.proc_has_marker(332, session, self.proc))
        self.assertEqual(
            vsession_lib.proc_marker_state(333, session, self.proc),
            "unreadable")
        self.assertFalse(vsession_lib.proc_has_marker(333, session, self.proc))
        with mock.patch.object(
                Path, "read_bytes",
                side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(
                vsession_lib.proc_marker_state(334, session, self.proc),
                "unreadable")
            self.assertFalse(
                vsession_lib.proc_has_marker(334, session, self.proc))

        self.assertEqual(
            vsession_lib.owned_session_pids(
                session, uid=self.uid, proc_root=self.proc),
            [331])


class SessionStatusTests(FakeProcMixin, unittest.TestCase):
    REQUIRED_ENV = {
        "WAYLAND_DISPLAY": "wayland-0",
        "DISPLAY": ":91",
        "XDG_RUNTIME_DIR": "/tmp/run",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/run/bus",
        "XDG_CONFIG_HOME": "/tmp/run/config",
        "XDG_CACHE_HOME": "/tmp/run/cache",
        "XDG_STATE_HOME": "/tmp/run/state",
        "XDG_DATA_HOME": "/tmp/run/data",
    }

    def running_record(self, session, kwin_pid=300, start_time="12345",
                       cmd="kwin_wayland", ready=None):
        directory = vsession_lib.session_dir(session, self.root)
        if ready is None:
            ready = {key: True for key in READY_KEYS}
        return {
            "version": 1,
            "session": session,
            "state": "running",
            "paths": {
                "dir": str(directory),
                "logs": str(directory / "logs"),
                "kwin_log": str(directory / "logs" / "kwin.log"),
            },
            "processes": [
                {"role": "kwin", "pid": kwin_pid,
                 "start_time": start_time, "cmd": cmd},
            ],
            "ready": ready,
        }

    def test_session_status_classifies_absent_corrupt_failed_starting_stale_running(self):
        session = "status-session"
        self.assertEqual(
            vsession_lib.session_status(session, self.root, self.proc, self.uid),
            "absent")

        corrupt = self.write_session("corrupt-session", {})
        (corrupt / "session.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(
            vsession_lib.session_status(
                "corrupt-session", self.root, self.proc, self.uid),
            "corrupt")
        missing = vsession_lib.session_dir("missing-record", self.root)
        missing.mkdir(parents=True)
        self.assertEqual(
            vsession_lib.session_status(
                "missing-record", self.root, self.proc, self.uid),
            "corrupt")
        self.write_session("bad-type", [])
        self.assertEqual(
            vsession_lib.session_status(
                "bad-type", self.root, self.proc, self.uid),
            "corrupt")

        self.write_session(
            "failed-session", {"state": "failed", "paths": {}})
        self.assertEqual(
            vsession_lib.session_status(
                "failed-session", self.root, self.proc, self.uid),
            "failed")
        self.write_session(
            "starting-session", {"state": "starting", "paths": {}})
        self.assertEqual(
            vsession_lib.session_status(
                "starting-session", self.root, self.proc, self.uid),
            "starting")

        self.add_proc(300, comm="kwin_wayland", starttime="12345",
                      cmdline=["kwin_wayland", "--virtual"])
        self.write_session(
            session, self.running_record(session), dict(self.REQUIRED_ENV))
        self.assertEqual(
            vsession_lib.session_status(session, self.root, self.proc, self.uid),
            "running")

        self.write_session(
            "dead-kwin", self.running_record("dead-kwin", kwin_pid=999),
            dict(self.REQUIRED_ENV))
        self.assertEqual(
            vsession_lib.session_status(
                "dead-kwin", self.root, self.proc, self.uid),
            "stale")
        self.write_session(
            "mismatch-start",
            self.running_record("mismatch-start", start_time="99999"),
            dict(self.REQUIRED_ENV))
        self.assertEqual(
            vsession_lib.session_status(
                "mismatch-start", self.root, self.proc, self.uid),
            "stale")
        self.write_session(
            "mismatch-cmd",
            self.running_record("mismatch-cmd", cmd="other_process"),
            dict(self.REQUIRED_ENV))
        self.assertEqual(
            vsession_lib.session_status(
                "mismatch-cmd", self.root, self.proc, self.uid),
            "stale")
        self.write_session(
            "incomplete-ready",
            self.running_record(
                "incomplete-ready",
                ready={"wayland_socket": True, "x11": True}),
            dict(self.REQUIRED_ENV))
        self.assertEqual(
            vsession_lib.session_status(
                "incomplete-ready", self.root, self.proc, self.uid),
            "stale")
        self.write_session(
            "missing-env", self.running_record("missing-env"))
        self.assertEqual(
            vsession_lib.session_status(
                "missing-env", self.root, self.proc, self.uid),
            "stale")
        partial = dict(self.REQUIRED_ENV)
        del partial["WAYLAND_DISPLAY"]
        self.write_session(
            "partial-env", self.running_record("partial-env"), partial)
        self.assertEqual(
            vsession_lib.session_status(
                "partial-env", self.root, self.proc, self.uid),
            "stale")
        partial_xdg = dict(self.REQUIRED_ENV)
        del partial_xdg["XDG_CACHE_HOME"]
        self.write_session(
            "partial-xdg", self.running_record("partial-xdg"), partial_xdg)
        self.assertEqual(
            vsession_lib.session_status(
                "partial-xdg", self.root, self.proc, self.uid),
            "stale")
        self.write_session(
            "corrupt-env", self.running_record("corrupt-env"))
        env_path = (
            vsession_lib.session_dir("corrupt-env", self.root) / "env.json")
        env_path.write_text("not json", encoding="utf-8")
        self.assertEqual(
            vsession_lib.session_status(
                "corrupt-env", self.root, self.proc, self.uid),
            "stale")

    def test_load_virtual_env_requires_live_required_keys_and_sets_marker(self):
        session = "env-session"
        self.add_proc(300, comm="kwin_wayland", starttime="12345",
                      cmdline=["kwin_wayland", "--virtual"])
        env_data = dict(self.REQUIRED_ENV)
        env_data.update({
            "XAUTHORITY": "/tmp/run/xauth",
            "AT_SPI_BUS_ADDRESS": "unix:path=/tmp/run/atspi",
            "XDG_CONFIG_HOME": "/tmp/session/config",
            "XDG_CACHE_HOME": "/tmp/session/cache",
            "XDG_STATE_HOME": "/tmp/session/state",
            "XDG_DATA_HOME": "/tmp/session/data",
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_SESSION_TYPE": "wayland",
            "UNRELATED": "ignored",
        })
        self.write_session(
            session, self.running_record(session), env_data)

        loaded = vsession_lib.load_virtual_env(
            session, self.root, self.proc, self.uid)

        self.assertEqual(loaded, dict(
            [item for item in env_data.items() if item[0] != "UNRELATED"],
            **{vsession_lib.MARKER: session},
        ))
        self.assertTrue(set(loaded) <= set(vsession_lib.VIRTUAL_ENV_KEYS))
        self.assertEqual(loaded[vsession_lib.MARKER], session)

        directory = self.write_session(
            "env-missing", self.running_record("env-missing"))
        partial = dict(self.REQUIRED_ENV)
        del partial["WAYLAND_DISPLAY"]
        (directory / "env.json").write_text(
            json.dumps(partial), encoding="utf-8")
        log_path = directory / "logs" / "kwin.log"
        with self.assertRaises(vsession_lib.VirtualSessionError) as cm:
            vsession_lib.load_virtual_env(
                "env-missing", self.root, self.proc, self.uid)
        self.assertIn(str(log_path), str(cm.exception))

        directory_xdg = self.write_session(
            "env-missing-xdg", self.running_record("env-missing-xdg"))
        partial_xdg = dict(self.REQUIRED_ENV)
        del partial_xdg["XDG_DATA_HOME"]
        (directory_xdg / "env.json").write_text(
            json.dumps(partial_xdg), encoding="utf-8")
        xdg_log_path = directory_xdg / "logs" / "kwin.log"
        with self.assertRaises(vsession_lib.VirtualSessionError) as cm:
            vsession_lib.load_virtual_env(
                "env-missing-xdg", self.root, self.proc, self.uid)
        message = str(cm.exception)
        self.assertIn("not live", message)
        self.assertIn("status=stale", message)
        self.assertIn(str(xdg_log_path), message)

        failed_dir = self.write_session(
            "env-failed",
            {"state": "failed", "paths": {
                "dir": str(vsession_lib.session_dir("env-failed", self.root)),
                "kwin_log": str(
                    vsession_lib.session_dir("env-failed", self.root)
                    / "logs" / "custom-kwin.log"),
            }},
            dict(self.REQUIRED_ENV))
        failed_log = failed_dir / "logs" / "custom-kwin.log"
        with self.assertRaises(vsession_lib.VirtualSessionError) as cm:
            vsession_lib.load_virtual_env(
                "env-failed", self.root, self.proc, self.uid)
        self.assertIn(str(failed_log), str(cm.exception))


class OwnedProcessTests(FakeProcMixin, unittest.TestCase):
    def test_owned_session_pids_uses_exact_marker_and_uid(self):
        session = "S 1"
        marker = vsession_lib.MARKER.encode("utf-8")
        self.add_proc(101, environ=(
            b"OTHER=1\0" + marker + b"=" + session.encode() + b"\0"))
        self.add_proc(102, environ=(
            marker + b"=other\0"))
        self.add_proc(103, environ=(
            marker + b"=S 1 extra\0"))
        self.add_proc(104, environ=(
            marker + b"=" + session.encode() + b"\0"))
        self.add_proc(105, environ=(
            marker + b"=" + session.encode() + b"\0TAIL=x\0"))
        self.add_proc(106, environ=(
            b"X=" + marker + b"=S 1\0"))
        self.add_proc(107, environ=(marker + b"=S 10\0"))

        found = vsession_lib.owned_session_pids(
            session, uid=self.uid, proc_root=self.proc)
        self.assertEqual(found, [101, 104, 105])

        excluded = vsession_lib.owned_session_pids(
            session, uid=self.uid, proc_root=self.proc,
            exclude={101, 105})
        self.assertEqual(excluded, [104])

        real_stat = os.stat
        foreign_path = self.proc / "104"

        def fake_stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            try:
                same = Path(path) == foreign_path
            except TypeError:
                same = False
            if same:
                values = list(result)
                values[4] = self.uid + 1
                return os.stat_result(values)
            return result

        with mock.patch.object(vsession_lib.os, "stat", side_effect=fake_stat):
            mixed = vsession_lib.owned_session_pids(
                session, uid=self.uid, proc_root=self.proc)
        self.assertEqual(mixed, [101, 105])

        foreign = vsession_lib.owned_session_pids(
            session, uid=self.uid + 1, proc_root=self.proc)
        self.assertEqual(foreign, [])


class StateNamespacingHelperTests(unittest.TestCase):
    def test_state_session_key_digest_and_suffix_change_only_in_virtual_mode(self):
        session = "S 1"
        real_digest = hashlib.sha256(b"S 1").hexdigest()[:16]
        self.assertEqual(
            session_env.state_session_key(session, {}), session)
        self.assertEqual(
            session_env.session_state_digest(session, {}), real_digest)
        self.assertEqual(
            session_env.state_namespace_suffix(session, {}), "")

        virtual_env = {vsession_lib.MARKER: "vid"}
        key = "S 1\0virtual:vid"
        self.assertEqual(
            session_env.state_session_key(session, virtual_env), key)
        self.assertEqual(
            session_env.session_state_digest(session, virtual_env),
            hashlib.sha256(key.encode("utf-8")).hexdigest()[:16])
        self.assertEqual(
            session_env.state_namespace_suffix(session, virtual_env),
            "-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8])
        self.assertNotEqual(
            session_env.session_state_digest(session, virtual_env),
            real_digest)
        self.assertEqual(
            session_env.state_session_key(session, {vsession_lib.MARKER: ""}),
            session)
        self.assertEqual(
            session_env.state_namespace_suffix(
                session, {vsession_lib.MARKER: ""}),
            "")


if __name__ == "__main__":
    unittest.main()
