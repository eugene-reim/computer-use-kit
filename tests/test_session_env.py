import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

from session_env import ensure_session_env, session_environ

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi  # noqa: F401
    import ax
except (ImportError, ValueError):
    ax = None

import cursorctl
import doctor
import shot
import ui
import ukey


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

        returned = ensure_session_env(env, proc_root=self.proc, uid=self.uid)

        self.assertIs(returned, env)
        self.assertEqual(env["DISPLAY"], ":existing")
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-0")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")

    def test_no_plasmashell_is_a_noop(self):
        self.add_pid(100, "bash", b"DISPLAY=:1\0")
        env = {"DISPLAY": ":existing"}

        returned = ensure_session_env(env, proc_root=self.proc, uid=self.uid)

        self.assertIs(returned, env)
        self.assertEqual(env, {"DISPLAY": ":existing"})

    def test_default_environment_is_os_environ(self):
        returned = ensure_session_env(proc_root=self.proc)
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


if __name__ == "__main__":
    unittest.main()
