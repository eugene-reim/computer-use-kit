import contextlib
import hashlib
import io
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
from session_env import (
    SessionEnvError,
    apply_session_env,
    ensure_session_env,
    session_environ,
)

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi  # noqa: F401
    import ax
except (ImportError, ValueError):
    ax = None

import cursorctl
import doctor
import ocr
import shot
import ui
import ukey
import vsession_lib


class StopMain(Exception):
    pass


class FakeProcTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name)
        self.uid = os.getuid()

    def tearDown(self):
        self.tmp.cleanup()

    def add_pid(self, pid, comm=None, environ=None, name=None):
        path = self.proc / (name if name is not None else str(pid))
        path.mkdir(parents=True, exist_ok=True)
        if comm is not None:
            (path / "comm").write_text(comm + "\n", encoding="utf-8")
        if environ is not None:
            (path / "environ").write_bytes(environ)
        return path


class SessionEnvironTests(FakeProcTestCase):
    def test_discovers_all_six_keys_from_plasmashell(self):
        self.add_pid(
            100,
            "plasmashell",
            b"DISPLAY=:1\0"
            b"WAYLAND_DISPLAY=wayland-0\0"
            b"XDG_RUNTIME_DIR=/run/user/1000\0"
            b"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus\0"
            b"XAUTHORITY=/home/user/.Xauthority\0"
            b"XDG_CURRENT_DESKTOP=KDE\0"
            b"UNRELATED=ignored\0",
        )
        self.add_pid(200, "firefox", b"DISPLAY=:99\0")
        (self.proc / "self").mkdir()
        (self.proc / "uptime").write_text("1\n", encoding="ascii")

        found = session_environ(self.proc, uid=self.uid)

        self.assertEqual(
            found,
            {
                "DISPLAY": ":1",
                "WAYLAND_DISPLAY": "wayland-0",
                "XDG_RUNTIME_DIR": "/run/user/1000",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                "XAUTHORITY": "/home/user/.Xauthority",
                "XDG_CURRENT_DESKTOP": "KDE",
            },
        )

    def test_default_uid_matches_current_user(self):
        self.add_pid(100, "plasmashell", b"DISPLAY=:1\0WAYLAND_DISPLAY=w\0")
        self.assertEqual(
            session_environ(self.proc),
            {"DISPLAY": ":1", "WAYLAND_DISPLAY": "w"},
        )

    def test_other_uid_is_filtered_out(self):
        self.add_pid(
            100, "plasmashell", b"DISPLAY=:1\0WAYLAND_DISPLAY=wayland-0\0")
        self.assertEqual(session_environ(self.proc, uid=self.uid + 1), {})

    def test_missing_and_invalid_data_is_ignored(self):
        self.add_pid(5, "plasmashell")
        self.add_pid(6, "plasmashell")
        (self.proc / "6" / "environ").mkdir()
        self.add_pid(
            7,
            "plasmashell",
            b"JUNK\0BAD=\xff\xfe\0WAYLAND_DISPLAY=wayland-9\0DISPLAY\xff=:9\0",
        )
        self.add_pid(8, "plasma", b"DISPLAY=:8\0")
        self.add_pid(9)
        (self.proc / "9" / "comm").write_text("plasmashell\n", encoding="utf-8")
        self.add_pid(12, "plasmashell", environ=b"DISPLAY=:12\0")
        (self.proc / "12").rename(self.proc / "not-a-pid")
        (self.proc / "77").write_text("not a directory\n", encoding="ascii")

        found = session_environ(self.proc, uid=self.uid)

        self.assertEqual(found, {"WAYLAND_DISPLAY": "wayland-9"})

    def test_lowest_pid_wins_deterministically(self):
        self.add_pid(200, "plasmashell", b"DISPLAY=:200\0")
        self.add_pid(100, "plasmashell", b"DISPLAY=:100\0")
        self.assertEqual(
            session_environ(self.proc, uid=self.uid), {"DISPLAY": ":100"})

    def test_broken_first_plasmashell_falls_back_to_next(self):
        self.add_pid(50, "plasmashell")
        self.add_pid(60, "plasmashell", b"DISPLAY=:60\0")
        self.assertEqual(
            session_environ(self.proc, uid=self.uid), {"DISPLAY": ":60"})

    def test_partial_first_plasmashell_merges_with_later_keys(self):
        self.add_pid(100, "plasmashell", b"DISPLAY=:100\0")
        self.add_pid(
            200,
            "plasmashell",
            b"DISPLAY=:200\0WAYLAND_DISPLAY=wayland-2\0",
        )
        self.assertEqual(
            session_environ(self.proc, uid=self.uid),
            {"DISPLAY": ":100", "WAYLAND_DISPLAY": "wayland-2"},
        )


class EnsureSessionEnvTests(FakeProcTestCase):
    def test_existing_values_win_and_missing_values_are_filled(self):
        self.add_pid(
            100,
            "plasmashell",
            b"DISPLAY=:from-plasma\0"
            b"WAYLAND_DISPLAY=wayland-0\0"
            b"XDG_RUNTIME_DIR=/run/user/1000\0",
        )
        env = {"DISPLAY": ":existing"}

        state_root = self.proc / "vsessions"
        returned = ensure_session_env(
            env, proc_root=self.proc, uid=self.uid, state_root=state_root)

        self.assertIs(returned, env)
        self.assertEqual(env["DISPLAY"], ":existing")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-0")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")

    def test_no_plasmashell_is_a_noop(self):
        self.add_pid(100, "bash", b"DISPLAY=:1\0")
        env = {"DISPLAY": ":existing"}

        state_root = self.proc / "vsessions"
        returned = ensure_session_env(
            env, proc_root=self.proc, uid=self.uid, state_root=state_root)

        self.assertIs(returned, env)
        self.assertEqual(env, {"DISPLAY": ":existing"})

    def test_default_environment_is_os_environ(self):
        state_root = self.proc / "vsessions"
        with mock.patch.dict(
                os.environ, {"OPENCODE_SESSION_ID": "isolated"},
                clear=True):
            returned = ensure_session_env(
                proc_root=self.proc, uid=self.uid, state_root=state_root)
        self.assertIs(returned, os.environ)

    def test_cursorctl_socket_paths_read_xdg_runtime_dir_at_call_time(self):
        session = "dynamic-env-session"
        digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
        expected_name = "cursor-%s-%s.sock" % (session, digest)
        with mock.patch.dict(os.environ, {}, clear=True):
            unset_path = cursorctl.socket_path(session)
        self.assertEqual(
            unset_path,
            Path("/tmp/opencode") / "computer-use" / expected_name,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ, {"XDG_RUNTIME_DIR": tmp}, clear=True
            ):
                discovered_path = cursorctl.socket_path(session)
            self.assertEqual(discovered_path.parent, Path(tmp) / "computer-use")


class VirtualSessionEnvTests(FakeProcTestCase):
    def setUp(self):
        super().setUp()
        self.state_root = self.proc / "vsessions"

    def add_proc(self, pid, comm="kwin_wayland", starttime="12345",
                 cmdline=None, environ=None):
        path = self.add_pid(pid, comm, environ=environ)
        fields = ["S", "1"] + ["0"] * 17 + [str(starttime)]
        (path / "stat").write_text(
            "%d (%s) %s\n" % (pid, comm, " ".join(fields)),
            encoding="utf-8")
        if cmdline is None:
            cmdline = [comm, "--virtual"]
        (path / "cmdline").write_bytes(
            b"\0".join(item.encode("utf-8") for item in cmdline) + b"\0")
        return path

    def add_plasmashell(self):
        self.add_pid(
            100,
            "plasmashell",
            b"DISPLAY=:1\0"
            b"WAYLAND_DISPLAY=wayland-real\0"
            b"XDG_RUNTIME_DIR=/run/user/1000\0"
            b"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus\0"
            b"XAUTHORITY=/home/real/.Xauthority\0"
            b"XDG_CURRENT_DESKTOP=KDE\0",
        )

    def virtual_env_data(self, session):
        directory = vsession_lib.session_dir(session, self.state_root)
        return {
            "WAYLAND_DISPLAY": "wayland-0",
            "DISPLAY": ":91",
            "XAUTHORITY": str(directory / "run" / "xauth"),
            "XDG_RUNTIME_DIR": str(directory / "run"),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=%s" % (
                directory / "run" / "bus"),
            "AT_SPI_BUS_ADDRESS": "unix:path=%s" % (
                directory / "run" / "atspi"),
            "XDG_CONFIG_HOME": str(directory / "config"),
            "XDG_CACHE_HOME": str(directory / "cache"),
            "XDG_STATE_HOME": str(directory / "state"),
            "XDG_DATA_HOME": str(directory / "data"),
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_SESSION_TYPE": "wayland",
            vsession_lib.MARKER: session,
        }

    def write_session(self, session, state="running", env_data=None,
                      write_env=True, kwin_pid=300, start_time="12345",
                      create_kwin=True):
        directory = vsession_lib.session_dir(session, self.state_root)
        (directory / "logs").mkdir(parents=True, exist_ok=True)
        if create_kwin:
            self.add_proc(
                kwin_pid, comm="kwin_wayland", starttime=start_time,
                cmdline=["kwin_wayland", "--virtual"])
        record = {
            "version": 1,
            "session": session,
            "state": state,
            "width": 1280,
            "height": 800,
            "created": 1,
            "paths": {
                "dir": str(directory),
                "logs": str(directory / "logs"),
                "kwin_log": str(directory / "logs" / "kwin.log"),
            },
            "processes": [],
            "ready": {},
        }
        if state == "running":
            record["processes"] = [{
                "role": "kwin",
                "pid": kwin_pid,
                "start_time": start_time,
                "cmd": "kwin_wayland",
            }]
            record["ready"] = {
                key: True for key in vsession_lib.READY_KEYS
            }
        (directory / "session.json").write_text(
            json.dumps(record), encoding="utf-8")
        if write_env:
            if env_data is None:
                env_data = self.virtual_env_data(session)
            (directory / "env.json").write_text(
                json.dumps(env_data), encoding="utf-8")
        return directory

    def write_corrupt(self, session):
        directory = vsession_lib.session_dir(session, self.state_root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "session.json").write_text("{broken", encoding="utf-8")
        return directory

    def test_auto_uses_live_virtual_session_and_overrides_inherited_real_values(self):
        session = "S 1"
        self.add_plasmashell()
        self.write_session(session)
        env = {
            "OPENCODE_SESSION_ID": session,
            "WAYLAND_DISPLAY": "wayland-real",
            "DISPLAY": ":1",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
            "XAUTHORITY": "/home/real/.Xauthority",
            "KEEP": "yes",
        }

        returned = apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertIs(returned, env)
        expected = self.virtual_env_data(session)
        for key, value in expected.items():
            self.assertEqual(env[key], value, key)
        self.assertEqual(env["KEEP"], "yes")
        self.assertNotEqual(env["WAYLAND_DISPLAY"], "wayland-real")
        self.assertNotEqual(env["DISPLAY"], ":1")

    def test_auto_stale_failed_corrupt_state_fails_closed_without_real_fallback(self):
        self.add_plasmashell()
        cases = [
            ("failed", lambda s: self.write_session(s, state="failed")),
            ("starting", lambda s: self.write_session(s, state="starting")),
            ("stale", lambda s: self.write_session(
                s, state="running", kwin_pid=999, create_kwin=False)),
            ("corrupt", self.write_corrupt),
        ]
        for status, make in cases:
            with self.subTest(status=status):
                session = "case-" + status
                directory = make(session)
                env = {
                    "OPENCODE_SESSION_ID": session,
                    "DISPLAY": ":keeper",
                }
                with self.assertRaises(SessionEnvError) as cm:
                    apply_session_env(
                        env, proc_root=self.proc, uid=self.uid,
                        state_root=self.state_root)
                self.assertEqual(
                    env, {"OPENCODE_SESSION_ID": session,
                          "DISPLAY": ":keeper"})
                self.assertNotIn("WAYLAND_DISPLAY", env)
                self.assertNotIn(vsession_lib.MARKER, env)
                message = str(cm.exception)
                self.assertIn(str(directory), message)
                self.assertIn(str(directory / "logs" / "kwin.log"), message)

    def test_auto_absent_state_keeps_existing_real_setdefault_behavior(self):
        self.add_plasmashell()
        env = {"OPENCODE_SESSION_ID": "absent-session",
               "DISPLAY": ":existing"}

        returned = apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertIs(returned, env)
        self.assertEqual(env["DISPLAY"], ":existing")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-real")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(
            env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertNotIn(vsession_lib.MARKER, env)

    def test_target_real_overrides_marker_and_clears_virtual_sockets(self):
        session = "stale-virtual"
        self.add_plasmashell()
        self.write_session(
            session, state="running", kwin_pid=999, create_kwin=False)
        virtual = self.virtual_env_data(session)
        env = dict(virtual)
        env["COMPUTER_USE_TARGET"] = "real"
        env["OPENCODE_SESSION_ID"] = "outer-session"
        env["DISPLAY"] = ":outer"

        returned = apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertIs(returned, env)
        self.assertNotIn(vsession_lib.MARKER, env)
        self.assertEqual(env["DISPLAY"], ":outer")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-real")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(
            env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertEqual(env["XAUTHORITY"], "/home/real/.Xauthority")
        self.assertNotIn("AT_SPI_BUS_ADDRESS", env)
        for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_DATA_HOME"):
            self.assertNotIn(key, env)

        env_matching = dict(virtual)
        env_matching["COMPUTER_USE_TARGET"] = "real"
        apply_session_env(
            env_matching, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)
        self.assertEqual(env_matching["DISPLAY"], ":1")
        self.assertNotIn(vsession_lib.MARKER, env_matching)

    def test_target_real_without_readable_env_still_clears_virtual_values(self):
        session = "unreadable-env"
        self.add_plasmashell()
        directory = self.write_session(
            session, state="failed", write_env=False)
        virtual = self.virtual_env_data(session)
        env = dict(virtual)
        env["COMPUTER_USE_TARGET"] = "real"
        env["KEEP"] = "yes"

        apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertNotIn(vsession_lib.MARKER, env)
        self.assertEqual(env["KEEP"], "yes")
        self.assertEqual(env["DISPLAY"], ":1")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-real")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(
            env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertNotEqual(env["XDG_RUNTIME_DIR"], virtual["XDG_RUNTIME_DIR"])
        for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_DATA_HOME",
                    "AT_SPI_BUS_ADDRESS"):
            self.assertNotIn(key, env)
        self.assertTrue(directory.is_dir())

    def test_target_real_without_marker_preserves_explicit_values(self):
        session = "live-ignored"
        self.add_plasmashell()
        self.write_session(session)
        env = {
            "COMPUTER_USE_TARGET": "real",
            "OPENCODE_SESSION_ID": session,
            "DISPLAY": ":existing",
            "WAYLAND_DISPLAY": "wayland-existing",
            "XDG_CONFIG_HOME": "/custom/config",
        }

        apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertEqual(env["DISPLAY"], ":existing")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-existing")
        self.assertEqual(env["XDG_CONFIG_HOME"], "/custom/config")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(
            env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertNotIn(vsession_lib.MARKER, env)

    def test_target_virtual_uses_marker_then_current_session(self):
        marker_session = "marker-session"
        current_session = "current-session"
        self.write_session(marker_session)
        self.write_session(current_session)
        env = {
            "COMPUTER_USE_TARGET": "virtual",
            "OPENCODE_SESSION_ID": "other-session",
            vsession_lib.MARKER: marker_session,
            "DISPLAY": ":inherited",
            "WAYLAND_SOCKET": "9",
        }

        apply_session_env(
            env, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)

        self.assertEqual(env[vsession_lib.MARKER], marker_session)
        self.assertEqual(env["DISPLAY"], ":91")
        self.assertEqual(
            env["WAYLAND_DISPLAY"],
            self.virtual_env_data(marker_session)["WAYLAND_DISPLAY"])
        self.assertNotIn("WAYLAND_SOCKET", env)

        env_current = {
            "COMPUTER_USE_TARGET": "virtual",
            "OPENCODE_SESSION_ID": current_session,
            "DISPLAY": ":inherited",
            "WAYLAND_SOCKET": "8",
        }
        apply_session_env(
            env_current, proc_root=self.proc, uid=self.uid,
            state_root=self.state_root)
        self.assertEqual(env_current[vsession_lib.MARKER], current_session)
        self.assertEqual(env_current["DISPLAY"], ":91")
        self.assertNotIn("WAYLAND_SOCKET", env_current)

    def test_target_virtual_and_marker_missing_or_invalid_target_raise(self):
        self.add_plasmashell()
        env = {"COMPUTER_USE_TARGET": "bogus",
               "OPENCODE_SESSION_ID": "target-test"}
        with self.assertRaises(SessionEnvError) as cm:
            apply_session_env(
                env, proc_root=self.proc, uid=self.uid,
                state_root=self.state_root)
        self.assertIn("COMPUTER_USE_TARGET", str(cm.exception))
        self.assertIn("bogus", str(cm.exception))
        self.assertEqual(env["COMPUTER_USE_TARGET"], "bogus")

        env_virtual = {
            "COMPUTER_USE_TARGET": "virtual",
            "OPENCODE_SESSION_ID": "missing-virtual",
        }
        with self.assertRaises(SessionEnvError) as cm:
            apply_session_env(
                env_virtual, proc_root=self.proc, uid=self.uid,
                state_root=self.state_root)
        message = str(cm.exception)
        self.assertIn("missing-virtual", message)
        self.assertIn("absent", message)
        self.assertIn(
            str(vsession_lib.session_dir("missing-virtual", self.state_root)),
            message)
        self.assertEqual(
            env_virtual,
            {"COMPUTER_USE_TARGET": "virtual",
             "OPENCODE_SESSION_ID": "missing-virtual"})

        env_marker = {
            vsession_lib.MARKER: "missing-marker",
            "OPENCODE_SESSION_ID": "current-session",
        }
        with self.assertRaises(SessionEnvError) as cm:
            apply_session_env(
                env_marker, proc_root=self.proc, uid=self.uid,
                state_root=self.state_root)
        message = str(cm.exception)
        self.assertIn("missing-marker", message)
        self.assertIn(
            str(vsession_lib.session_dir("missing-marker", self.state_root)),
            message)

    def test_ensure_session_env_prints_error_and_exits_on_failure(self):
        env = {"COMPUTER_USE_TARGET": "bogus"}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                ensure_session_env(
                    env, proc_root=self.proc, uid=self.uid,
                    state_root=self.state_root)
        self.assertEqual(cm.exception.code, 1)
        self.assertTrue(err.getvalue().startswith("session_env: error: "))
        self.assertIn("COMPUTER_USE_TARGET", err.getvalue())


class EntryPointIntegrationTests(unittest.TestCase):
    def _assert_called_at_main_start(self, module, runner):
        stop = StopMain("ensure called")
        with mock.patch.object(
            module, "ensure_session_env", side_effect=stop
        ) as ensure:
            with self.assertRaises(StopMain):
                runner()
        ensure.assert_called_once_with()

    def test_ui_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(ui, ui.main)

    def test_shot_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(shot, lambda: shot.main([]))

    def test_cursorctl_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(cursorctl, cursorctl.main)

    def test_doctor_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(doctor, doctor.main)

    @unittest.skipIf(ax is None, "AT-SPI/GI unavailable")
    def test_ax_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(ax, ax.main)

    def test_ukey_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(ukey, lambda: ukey.main([]))

    def test_ocr_main_calls_ensure_session_env(self):
        self._assert_called_at_main_start(ocr, lambda: ocr.main([]))

    def test_ocr_version_skips_ensure_session_env(self):
        with mock.patch.object(ocr, "ensure_session_env") as ensure, \
                mock.patch.object(ocr, "cmd_version", return_value=0):
            self.assertEqual(ocr.main(["--version"]), 0)
        ensure.assert_not_called()


if __name__ == "__main__":
    unittest.main()
