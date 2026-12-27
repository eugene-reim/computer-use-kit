import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import element_map  # noqa: E402,F401
import ocr  # noqa: E402
import ui  # noqa: E402


class FakeResult:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class FakeStdout:
    def __init__(self, text="ready\n", on_read=None):
        self._file = tempfile.TemporaryFile(mode="w+")
        self._file.write(text)
        self._file.seek(0)
        self.on_read = on_read

    def fileno(self):
        return self._file.fileno()

    def readline(self):
        line = self._file.readline()
        if self.on_read is not None:
            self.on_read(line)
        return line

    def close(self):
        self._file.close()


class BlockingStdout:
    def __init__(self):
        read_fd, self.write_fd = os.pipe()
        self._file = os.fdopen(read_fd, "r")

    def fileno(self):
        return self._file.fileno()

    def readline(self):
        return self._file.readline()

    def close(self):
        try:
            self._file.close()
        finally:
            if self.write_fd is not None:
                os.close(self.write_fd)
                self.write_fd = None


class FakeProcess:
    def __init__(self, returncode=0, stdout="", stderr="",
                 on_communicate=None, timeout_once=False,
                 poll_before_communicate=None, stdout_stream=None):
        self.returncode = returncode
        self.comm_stdout = stdout
        self.stderr = stderr
        self.stdout_stream = stdout_stream
        if self.stdout_stream is None:
            self.stdout_stream = FakeStdout("ready\n")
        self.stdout = self.stdout_stream
        self.on_communicate = on_communicate
        self.timeout_once = timeout_once
        self.poll_before_communicate = poll_before_communicate
        self.communicate_calls = []
        self.killed = False

    def communicate(self, timeout=None):
        self.communicate_calls.append(timeout)
        if self.timeout_once and not self.killed:
            raise subprocess.TimeoutExpired(["kwinpointer"], timeout)
        if self.on_communicate is not None:
            self.on_communicate(self)
        self.stdout_stream.close()
        return self.comm_stdout, self.stderr

    def kill(self):
        self.killed = True
        self.returncode = -9

    def poll(self):
        if self.poll_before_communicate is not None and \
                not self.communicate_calls:
            return self.poll_before_communicate
        if not self.communicate_calls:
            return None
        return self.returncode


def meta_line(path, root_x=0, root_y=0, full_w=1920, full_h=1080,
              crop=(0, 0, 1920, 1080), view=(1280, 720), scale=0.666667):
    return (
        "path=%s root=(%d,%d) full=%dx%d crop=(%d,%d,%d,%d) "
        "view=%dx%d scale=%.6f source=desktop\n"
        % (path, root_x, root_y, full_w, full_h,
           crop[0], crop[1], crop[2], crop[3], view[0], view[1], scale)
    )


class UiStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_work_dir = ui.WORK_DIR
        ui.WORK_DIR = Path(self.tmp.name)
        self.session = "test-session"

    def tearDown(self):
        ui.WORK_DIR = self.old_work_dir
        self.tmp.cleanup()

    def _desktop_state(self):
        meta = ui.parse_look_meta(meta_line("/tmp/full.jpg"))
        state = ui.make_state("desktop", None, meta, self.session)
        ui.save_state(self.session, state)
        return state

    def test_desktop_post_shot_keeps_click_state(self):
        state = self._desktop_state()
        diff = (
            meta_line("/tmp/diff.jpg", crop=(283, 36, 1541, 834),
                      view=(1280, 693), scale=0.830629)
            + "changed=yes bbox=(283,36,1541,834)\n"
        )
        out = io.StringIO()
        with mock.patch.object(ui, "run", return_value=FakeResult(diff)), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            result = ui.post_shot(self.session, state, "desktop", None, None)
        saved = ui.load_state(self.session)
        self.assertEqual(result, state)
        self.assertEqual(saved["crop_x"], 0)
        self.assertEqual(saved["crop_y"], 0)
        self.assertEqual(saved["crop_w"], 1920)
        self.assertEqual(saved["view_w"], 1280)
        self.assertEqual(saved["path"], "/tmp/full.jpg")
        self.assertIn("click-state=unchanged", out.getvalue())
        self.assertIn("changed=yes", out.getvalue())

    def test_window_post_shot_keeps_click_state(self):
        meta = ui.parse_look_meta(
            meta_line("/tmp/win.jpg", full_w=1000, full_h=700,
                      crop=(0, 0, 1000, 700), view=(1000, 700), scale=1.0))
        state = ui.make_state("window", 0x123, meta, self.session)
        ui.save_state(self.session, state)
        diff = (
            "path=/tmp/wdiff.jpg root=(0,0) full=1000x700 "
            "crop=(10,20,300,200) view=300x200 scale=1.000000\n"
            "changed=yes bbox=(10,20,300,200)\n"
        )
        out = io.StringIO()
        with mock.patch.object(ui, "run", return_value=FakeResult(diff)), \
                mock.patch.object(ui, "active_xid", return_value=0x123), \
                contextlib.redirect_stdout(out):
            result = ui.post_shot(self.session, state, "window", 0x123, 0x123)
        saved = ui.load_state(self.session)
        self.assertEqual(result, state)
        self.assertEqual(saved["crop_x"], 0)
        self.assertEqual(saved["path"], "/tmp/win.jpg")
        self.assertIn("click-state=unchanged", out.getvalue())

    def test_changed_no_desktop_keeps_state_and_prints_marker(self):
        state = self._desktop_state()
        out = io.StringIO()
        with mock.patch.object(
                ui, "run",
                return_value=FakeResult(
                    "changed=no path= root=(0,0) full=1920x1080\n")), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            result = ui.post_shot(self.session, state, "desktop", None, None)
        self.assertEqual(result, state)
        self.assertEqual(ui.load_state(self.session), state)
        self.assertIn("click-state=unchanged", out.getvalue())

    def test_changed_no_window_keeps_state_and_prints_marker(self):
        meta = ui.parse_look_meta(
            meta_line("/tmp/win.jpg", full_w=1000, full_h=700,
                      crop=(0, 0, 1000, 700), view=(1000, 700),
                      scale=1.0))
        state = ui.make_state("window", 0x123, meta, self.session)
        ui.save_state(self.session, state)
        out = io.StringIO()
        with mock.patch.object(
                ui, "run",
                return_value=FakeResult(
                    "changed=no path= root=(0,0) full=1000x700\n")), \
                mock.patch.object(ui, "active_xid", return_value=0x123), \
                contextlib.redirect_stdout(out):
            result = ui.post_shot(self.session, state, "window", 0x123, 0x123)
        self.assertEqual(result, state)
        self.assertEqual(ui.load_state(self.session), state)
        self.assertIn("click-state=unchanged", out.getvalue())

    def test_closed_window_uses_fresh_desktop_capture(self):
        meta = ui.parse_look_meta(
            meta_line("/tmp/win.jpg", full_w=1000, full_h=700,
                      crop=(0, 0, 1000, 700), view=(1000, 700),
                      scale=1.0))
        state = ui.make_state("window", 0x123, meta, self.session)
        ui.save_state(self.session, state)
        commands = []

        def fake_run(cmd, timeout=30, check=True):
            cmd_s = [str(c) for c in cmd]
            commands.append(cmd_s)
            if "changed" in cmd_s:
                return FakeResult("", "no such window", 1)
            if "desktop" in cmd_s:
                return FakeResult(meta_line("/tmp/desk.jpg"))
            raise AssertionError("unexpected command: %r" % (cmd_s,))

        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=0x333), \
                contextlib.redirect_stdout(out):
            result = ui.post_shot(self.session, state, "window", 0x123, 0x123)
        saved = ui.load_state(self.session)
        self.assertEqual(result["source"], "desktop")
        self.assertEqual(result["xid"], None)
        self.assertEqual(result["path"], "/tmp/desk.jpg")
        self.assertEqual(saved, result)
        self.assertIn("window-closed", out.getvalue())
        self.assertFalse(any("window" in cmd for cmd in commands))

    def test_new_active_window_still_becomes_click_state(self):
        state = self._desktop_state()
        responses = []

        def fake_run(cmd, timeout=30, check=True):
            cmd_s = [str(c) for c in cmd]
            responses.append(cmd_s)
            if "changed" in cmd_s:
                return FakeResult(
                    "changed=no path= root=(0,0) full=1920x1080\n")
            if "window" in cmd_s:
                return FakeResult(
                    meta_line("/tmp/new.jpg", root_x=10, root_y=20,
                              full_w=800, full_h=600, crop=(0, 0, 800, 600),
                              view=(800, 600), scale=1.0))
            return FakeResult()

        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=0x222), \
                contextlib.redirect_stdout(io.StringIO()):
            result = ui.post_shot(self.session, state, "desktop", None, None)
        saved = ui.load_state(self.session)
        self.assertEqual(result["source"], "window")
        self.assertEqual(result["xid"], 0x222)
        self.assertEqual(saved["xid"], 0x222)
        self.assertEqual(saved["path"], "/tmp/new.jpg")


OCR_JSON = {
    "lines": [{"index": 1, "text": "Save", "x": 10, "y": 20, "w": 40,
               "h": 14, "cx": 30, "cy": 27, "conf": 90.0}]
}
AX_TEXT = (
    "app=demo role=button name=Open extents=100,200,300,40 actions=click\n"
    "elements=1\n"
)


class UiSharedPointerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_work_dir = ui.WORK_DIR
        ui.WORK_DIR = Path(self.tmp.name)
        self.session = "test-session"
        self.sleep_patch = mock.patch.object(ui.time, "sleep")
        self.sleep_mock = self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)
        self.clock = [100.0]
        self.monotonic_patch = mock.patch.object(
            ui.time, "monotonic", side_effect=lambda: self.clock[0])
        self.monotonic_patch.start()
        self.addCleanup(self.monotonic_patch.stop)
        self.sock = Path("/tmp/opencode/test.sock")
        self.socket_path_patch = mock.patch.object(
            ui.cursorctl_lib, "socket_path", return_value=self.sock)
        self.socket_path = self.socket_path_patch.start()
        self.addCleanup(self.socket_path_patch.stop)
        self.daemon_commands = []

        def record_daemon(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            return "ok " + command.split()[0]

        self.send_cmd_patch = mock.patch.object(
            ui.cursorctl_lib, "send_cmd", side_effect=record_daemon)
        self.send_cmd = self.send_cmd_patch.start()
        self.addCleanup(self.send_cmd_patch.stop)
        self.status_patch = mock.patch.object(
            ui, "cursorctl", return_value=FakeResult())
        self.status = self.status_patch.start()
        self.addCleanup(self.status_patch.stop)

    def tearDown(self):
        ui.WORK_DIR = self.old_work_dir
        self.tmp.cleanup()

    def _daemon_error(self, predicate, message):
        def handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if predicate(command):
                return "err " + message
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = handler

    def _daemon_cursor_error(self, predicate, message):
        def handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if predicate(command):
                raise ui.cursorctl_lib.CursorError(message)
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = handler

    def _daemon_state_ok(self, x, y, hidden=0, idle=0, positioned=1):
        def handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return (
                    "state hidden=%d idle=%d x=%d y=%d positioned=%d "
                    "idle_seconds=15.0"
                    % (hidden, idle, x, y, positioned)
                )
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = handler

    def _make_state(self, source="desktop", xid=None, root_x=0, root_y=0,
                    full_w=1920, full_h=1080, crop=(0, 0, 1920, 1080),
                    view=(1280, 720), scale=0.666667):
        meta = ui.parse_look_meta(
            meta_line("/tmp/full.jpg", root_x=root_x, root_y=root_y,
                      full_w=full_w, full_h=full_h, crop=crop, view=view,
                      scale=scale))
        state = ui.make_state(source, xid, meta, self.session)
        ui.save_state(self.session, state)
        return state

    def _fake_run(self, handler=None):
        commands = []

        def fake_run(cmd, timeout=30, check=True):
            cmd_s = [str(c) for c in cmd]
            commands.append(cmd_s)
            if handler is not None:
                response = handler(cmd_s)
                if response is not None:
                    return response
            return FakeResult()

        return commands, fake_run

    @staticmethod
    def _seq(commands):
        return [(Path(c[0]).name, c[1:]) for c in commands]

    def _assert_no_cursorctl_cli(self, commands):
        self.assertFalse(any(
            Path(c[0]).name == "cursorctl.py" for c in commands))

    def test_scroll_rejects_zero_deltas(self):
        args = argparse.Namespace(x=100.0, y=200.0, dy=0.0, dx=0.0,
                                  no_shot=True, shot=False)
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError):
                ui.cmd_scroll_at(args, self.session)
        run_mock.assert_not_called()
        self.assertEqual(self.daemon_commands, [])

    def test_scroll_rejects_zero_pixel_deltas(self):
        self._make_state()
        args = argparse.Namespace(px=10.0, py=20.0, dy=0.0, dx=0.0,
                                  no_shot=True, shot=False)
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError):
                ui.cmd_scroll_pixel(args, self.session)
        run_mock.assert_not_called()
        self.assertEqual(self.daemon_commands, [])

    def test_scroll_accepts_negative_deltas_and_no_shot(self):
        args = argparse.Namespace(x=100.0, y=200.0, dy=-2.0, dx=-1.0,
                                  no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid") as active_mock, \
                mock.patch.object(ui, "post_shot") as post_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_scroll_at(args, self.session)
        self.assertEqual(rc, 0)
        active_mock.assert_not_called()
        post_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "100", "200", "0"]),
            ("kwinpointer", ["scroll", "-2", "-1"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 100 200 0",
            "scroll -2 -1",
        ])
        text = out.getvalue()
        self.assertIn("scroll method=shared-pointer", text)
        self.assertIn("root=100,200", text)
        self.assertIn("dy=-2", text)
        self.assertIn("dx=-1", text)
        self.assertIn("pointer_left=100,200", text)
        self.assertNotIn("borrowed-pointer", text)
        self.assertNotIn("pointer_restored", text)
        self.assertNotIn("pointer_restore=", text)

    def test_shared_pointer_scroll_order_and_overlay(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            ui.shared_pointer_scroll(self.session, 900, 500, 3, -1)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "900", "500", "0"]),
            ("kwinpointer", ["scroll", "3", "-1"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 900 500 0",
            "scroll 3 -1",
        ])

    def test_shared_pointer_scroll_formats_fractional_deltas(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            ui.shared_pointer_scroll(self.session, 900, 500, 1.5, -2.25)
        self.assertIn("scroll 1.5 -2.25", self.daemon_commands)

    def test_shared_pointer_scroll_failure_skips_overlay(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1] == "scroll":
                raise ui.UIError("scroll failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_scroll(self.session, 900, 500, 2, 0)
        self.assertIn("scroll failed", str(cm.exception))
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "900", "500", "0"]),
            ("kwinpointer", ["scroll", "2", "0"]),
        ])
        self.assertEqual(self.daemon_commands, ["state"])

    def test_click_effect_cursor_error_does_not_autostart_daemon(self):
        self._daemon_cursor_error(
            lambda command: command.startswith("click"), "daemon gone")
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 300, 200, "left", 1)
        self.assertIn("daemon gone", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 300 200 0",
            "click left",
        ])
        self.status.assert_not_called()

    def test_scroll_effect_cursor_error_does_not_autostart_daemon(self):
        self._daemon_cursor_error(
            lambda command: command.startswith("scroll"), "daemon gone")
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_scroll(self.session, 300, 200, 2, 0)
        self.assertIn("daemon gone", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 300 200 0",
            "scroll 2 0",
        ])
        self.status.assert_not_called()

    def test_placement_move_autostarts_daemon_once_then_effects_are_raw(self):
        calls = []
        started = {"value": False}

        def handler(sock, command, timeout=1.0):
            calls.append(command)
            if not started["value"]:
                raise ui.cursorctl_lib.CursorError("no socket")
            if command.startswith("click"):
                raise ui.cursorctl_lib.CursorError("daemon gone")
            return "ok " + command.split()[0]

        def mark_started(*args, **kwargs):
            started["value"] = True
            return FakeResult()

        self.send_cmd.side_effect = handler
        self.status.side_effect = mark_started
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 300, 200, "left", 1)
        self.assertIn("daemon gone", err.getvalue())
        self.assertEqual(self.status.call_count, 1)
        self.assertEqual(calls, [
            "state",
            "move 300 200 0",
            "move 300 200 0",
            "click left",
        ])

    def test_drag_start_cursor_error_does_not_autostart_daemon(self):
        self._daemon_cursor_error(
            lambda command: command in ("drag-start", "drag-cancel"),
            "daemon gone")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertIn("daemon gone", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.status.assert_not_called()
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))
        self.assertNotIn("drag-end", self.daemon_commands)

    def test_drag_end_cursor_error_cancels_without_autostart(self):
        self._daemon_cursor_error(
            lambda command: command in ("drag-end", "drag-cancel"),
            "daemon gone")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertIn("daemon gone", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-end",
            "drag-cancel",
        ])
        self.status.assert_not_called()

    def test_drag_cancel_cursor_error_does_not_autostart_daemon(self):
        self._daemon_cursor_error(
            lambda command: command == "drag-cancel", "daemon gone")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=2, stderr="drag failed")
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("kwinpointer failed: drag failed", str(cm.exception))
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-cancel",
        ])
        self.status.assert_not_called()

    def test_shared_pointer_drag_order_and_overlay(self):
        events = []
        ready_stream = FakeStdout(
            "ready\n", on_read=lambda line: events.append(("ready", line)))
        proc = FakeProcess(
            returncode=0, stdout_stream=ready_stream,
            on_communicate=lambda p: events.append(("wait", None)))

        def fake_popen(cmd, **kwargs):
            events.append(("spawn", [str(c) for c in cmd], kwargs))
            return proc

        def handler(cmd_s):
            events.append(("run", cmd_s))
            return None

        def daemon_send(sock, command, timeout=1.0):
            events.append(("daemon", command))
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertEqual(commands, [])
        spawn = [e for e in events if e[0] == "spawn"]
        self.assertEqual(len(spawn), 1)
        self.assertEqual(
            spawn[0][1],
            [str(ui.KWINPOINTER), "drag", "100", "120", "400", "420", "350",
             "--ready"])
        self.assertTrue(spawn[0][2].get("text"))
        names = [e[0] for e in events]
        self.assertEqual(names, [
            "daemon", "daemon", "spawn", "ready", "daemon", "wait", "daemon"])
        self.assertEqual(
            [e[1] for e in events if e[0] == "daemon"],
            [
                "move 100 120 0",
                "drag-start",
                "move 400 420 350",
                "drag-end",
            ])
        self.assertTrue(proc.communicate_calls)
        self.assertIsNotNone(proc.communicate_calls[0])
        self.assertGreater(proc.communicate_calls[0], 10)
        self.sleep_mock.assert_not_called()

    def test_shared_pointer_drag_spawn_failure_cancels_overlay(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=OSError("no binary")):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("cannot run kwinpointer", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))

    def test_shared_pointer_drag_process_failure_cancels_drag(self):
        proc = FakeProcess(returncode=2, stderr="drag failed")
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("kwinpointer failed: drag failed", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-cancel",
        ])
        self.assertNotIn("drag-end", self.daemon_commands)

    def test_shared_pointer_drag_timeout_cleans_up(self):
        proc = FakeProcess(timeout_once=True)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("timeout after", str(cm.exception))
        self.assertTrue(proc.killed)
        self.assertEqual(len(proc.communicate_calls), 2)
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-cancel",
        ])
        self.assertNotIn("drag-end", self.daemon_commands)

    def test_shared_pointer_drag_early_process_failure_cancels_overlay(self):
        proc = FakeProcess(returncode=2, stderr="drag failed",
                           poll_before_communicate=2)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("kwinpointer failed: drag failed", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))

    def test_shared_pointer_drag_start_failure_cancels_overlay(self):
        self._daemon_error(
            lambda command: command == "drag-start", "drag-start failed")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertIn("drag-start failed", err.getvalue())
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))

    def test_shared_pointer_drag_endpoint_move_failure_warns_and_ends(self):
        self._daemon_error(
            lambda command: command.startswith("move 400 420"),
            "endpoint move failed")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertIn("endpoint move failed", err.getvalue())
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-end",
        ])

    def test_shared_pointer_drag_interrupt_kills_and_cancels(self):
        proc = FakeProcess(returncode=0)

        def daemon_send(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command.startswith("move 400 420"):
                raise KeyboardInterrupt
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(KeyboardInterrupt):
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertTrue(proc.killed)
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-cancel",
        ])

    def test_shared_pointer_drag_long_timeout_sized_to_ms(self):
        ms = 20000
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, ms)
        self.assertIn("move 400 420 20000", self.daemon_commands)
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 20000",
            "drag-end",
        ])
        self.sleep_mock.assert_not_called()
        self.assertTrue(proc.communicate_calls)
        self.assertGreaterEqual(proc.communicate_calls[0], 29.5)
        self.assertLess(proc.communicate_calls[0], 31.0)

    def test_shared_pointer_drag_overlay_startup_not_counted(self):
        def daemon_send(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "drag-start":
                self.clock[0] += 0.1
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-end",
        ])
        self.sleep_mock.assert_not_called()

    def test_shared_pointer_drag_readiness_delay_keeps_full_ms(self):
        def advance_clock(line):
            if line:
                self.clock[0] += 0.05

        ready_stream = FakeStdout("ready\n", on_read=advance_clock)
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0, stdout_stream=ready_stream)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            ui.shared_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.sleep_mock.assert_not_called()
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "move 400 420 350",
            "drag-end",
        ])

    def test_shared_pointer_drag_readiness_timeout_cleans_up(self):
        stream = BlockingStdout()
        self.addCleanup(stream.close)
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0, stdout_stream=stream)
        err = io.StringIO()
        with mock.patch.object(ui, "DRAG_READY_TIMEOUT", 0.05), \
                mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("kwinpointer ready", str(cm.exception))
        self.assertTrue(proc.killed)
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))
        self.assertNotIn("drag-end", self.daemon_commands)

    def test_shared_pointer_drag_missing_readiness_line_cleans_up(self):
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0, stdout_stream=FakeStdout(""))
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        self.assertIn("before ready", str(cm.exception))
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "drag-start",
            "drag-cancel",
        ])
        self.assertFalse(any(
            command.startswith("move 400 420")
            for command in self.daemon_commands))
        self.assertNotIn("drag-end", self.daemon_commands)

    def test_glide_duration_adapts_and_snaps_tiny_distance(self):
        self.assertEqual(ui.glide_duration(100, 100, 100, 100), 0)
        self.assertEqual(ui.glide_duration(100, 100, 104, 100), 0)
        self.assertEqual(ui.glide_duration(100, 100, 105, 100), 121)
        self.assertEqual(ui.glide_duration(100, 100, 150, 100), 130)
        self.assertEqual(ui.glide_duration(100, 100, 450, 100), 190)
        self.assertEqual(ui.glide_duration(100, 100, 800, 100), 260)
        self.assertEqual(ui.glide_duration(100, 100, 1100, 100), 260)

    def test_daemon_state_reports_unpositioned_as_unknown(self):
        responses = [
            "state hidden=1 idle=1 x=500 y=300 positioned=0 idle_seconds=15.0",
            "state hidden=0 idle=0 x=500 y=300 idle_seconds=15.0",
            "state hidden=0 idle=0 x=100 y=120 positioned=1 idle_seconds=15.0",
        ]
        with mock.patch.object(ui.cursorctl_lib, "send_cmd",
                               side_effect=responses) as send_cmd:
            self.assertIsNone(ui._daemon_state(self.session))
            self.assertIsNone(ui._daemon_state(self.session))
            self.assertEqual(ui._daemon_state(self.session), (100, 120))
        self.assertEqual(send_cmd.call_count, 3)

    def test_click_unpositioned_daemon_snaps_without_glide(self):
        self._daemon_state_ok(500, 300, hidden=1, idle=1, positioned=0)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 0",
            "click left",
        ])
        self.status.assert_not_called()

    def test_scroll_unpositioned_daemon_snaps_without_glide(self):
        self._daemon_state_ok(500, 300, hidden=1, idle=1, positioned=0)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            ui.shared_pointer_scroll(self.session, 450, 100, 2, -1)
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["scroll", "2", "-1"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 0",
            "scroll 2 -1",
        ])
        self.status.assert_not_called()

    def test_click_tiny_distance_snaps_without_glide(self):
        self._daemon_state_ok(100, 100)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            ui.shared_pointer_click(self.session, 102, 101, "left", 1)
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "102", "101", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 102 101 0",
            "click left",
        ])
        self.status.assert_not_called()

    def test_click_glides_before_action_with_adaptive_ms(self):
        events = []
        ready_stream = FakeStdout(
            "ready\n", on_read=lambda line: events.append(("ready", line)))
        proc = FakeProcess(
            returncode=0, stdout_stream=ready_stream,
            on_communicate=lambda p: events.append(("wait", None)))

        def fake_popen(cmd, **kwargs):
            events.append(("spawn", [str(c) for c in cmd], kwargs))
            return proc

        def daemon_send(sock, command, timeout=1.0):
            events.append(("daemon", command))
            if command == "state":
                return ("state hidden=0 idle=0 x=100 y=100 positioned=1 "
                        "idle_seconds=15.0")
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send

        def handler(cmd_s):
            events.append(("run", cmd_s))
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen):
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        spawn = [e for e in events if e[0] == "spawn"]
        self.assertEqual(len(spawn), 1)
        self.assertEqual(spawn[0][1], [
            str(ui.KWINPOINTER), "move-path", "100", "100", "450", "100",
            "190", "--ready"])
        self.assertTrue(spawn[0][2].get("text"))
        self.assertEqual([e[0] for e in events], [
            "daemon", "spawn", "ready", "daemon", "wait",
            "run", "daemon", "daemon"])
        self.assertEqual(
            [e[1] for e in events if e[0] == "daemon"],
            ["state", "move 450 100 190", "move 450 100 0", "click left"])
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["click", "272"]),
        ])
        self.sleep_mock.assert_not_called()
        self.status.assert_not_called()

    def test_scroll_glides_before_action_with_adaptive_ms(self):
        events = []
        ready_stream = FakeStdout(
            "ready\n", on_read=lambda line: events.append(("ready", line)))
        proc = FakeProcess(
            returncode=0, stdout_stream=ready_stream,
            on_communicate=lambda p: events.append(("wait", None)))

        def fake_popen(cmd, **kwargs):
            events.append(("spawn", [str(c) for c in cmd], kwargs))
            return proc

        def daemon_send(sock, command, timeout=1.0):
            events.append(("daemon", command))
            if command == "state":
                return ("state hidden=0 idle=0 x=100 y=100 positioned=1 "
                        "idle_seconds=15.0")
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send

        def handler(cmd_s):
            events.append(("run", cmd_s))
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen):
            ui.shared_pointer_scroll(self.session, 450, 100, 2, -1)
        spawn = [e for e in events if e[0] == "spawn"]
        self.assertEqual(len(spawn), 1)
        self.assertEqual(spawn[0][1], [
            str(ui.KWINPOINTER), "move-path", "100", "100", "450", "100",
            "190", "--ready"])
        self.assertEqual([e[0] for e in events], [
            "daemon", "spawn", "ready", "daemon", "wait",
            "run", "daemon", "daemon"])
        self.assertEqual(
            [e[1] for e in events if e[0] == "daemon"],
            ["state", "move 450 100 190", "move 450 100 0", "scroll 2 -1"])
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["scroll", "2", "-1"]),
        ])
        self.sleep_mock.assert_not_called()
        self.status.assert_not_called()

    def test_click_glide_failure_falls_back_to_instant(self):
        self._daemon_state_ok(100, 100)
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=OSError("no move-path")), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        self.assertIn("pointer glide failed", err.getvalue())
        self.assertIn("cannot run kwinpointer", err.getvalue())
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 0",
            "click left",
        ])
        self.status.assert_not_called()

    def test_click_glide_post_ready_failure_cancels_and_falls_back(self):
        self._daemon_state_ok(100, 100)
        proc = FakeProcess(returncode=2, stderr="move-path failed")
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        self.assertIn("pointer glide failed", err.getvalue())
        self.assertIn("kwinpointer failed: move-path failed", err.getvalue())
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 190",
            "move-cancel",
            "move 450 100 0",
            "click left",
        ])
        self.status.assert_not_called()

    def test_click_glide_post_ready_timeout_cancels_and_falls_back(self):
        self._daemon_state_ok(100, 100)
        proc = FakeProcess(timeout_once=True)
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        self.assertIn("pointer glide failed", err.getvalue())
        self.assertIn("timeout after", err.getvalue())
        self.assertTrue(proc.killed)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 190",
            "move-cancel",
            "move 450 100 0",
            "click left",
        ])

    def test_click_glide_ready_timeout_cleans_up_and_falls_back(self):
        self._daemon_state_ok(100, 100)
        stream = BlockingStdout()
        self.addCleanup(stream.close)
        proc = FakeProcess(returncode=0, stdout_stream=stream)
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "MOVE_READY_TIMEOUT", 0.05), \
                mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        self.assertIn("pointer glide failed", err.getvalue())
        self.assertIn("kwinpointer ready", err.getvalue())
        self.assertTrue(proc.killed)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 0",
            "click left",
        ])

    def test_scroll_glide_process_failure_falls_back_to_instant(self):
        self._daemon_state_ok(100, 100)
        proc = FakeProcess(
            returncode=2, stderr="move-path failed",
            poll_before_communicate=2)
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            ui.shared_pointer_scroll(self.session, 450, 100, 2, 0)
        self.assertIn("pointer glide failed", err.getvalue())
        self.assertIn("kwinpointer failed: move-path failed", err.getvalue())
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "450", "100", "0"]),
            ("kwinpointer", ["scroll", "2", "0"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 0",
            "scroll 2 0",
        ])

    def test_click_failure_after_glide_skips_pulse(self):
        self._daemon_state_ok(100, 100)
        proc = FakeProcess(returncode=0)

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1] == "click":
                raise ui.UIError("click failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_click(self.session, 450, 100, "left", 1)
        self.assertIn("click failed", str(cm.exception))
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 450 100 190",
        ])

    def test_shared_pointer_move_snap_ms_zero(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            result = ui.shared_pointer_move(self.session, 400, 420, 0)
        self.assertEqual(result, (400, 420, 0))
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "400", "420", "0"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, ["move 400 420 0"])
        self.status.assert_not_called()

    def test_shared_pointer_move_no_known_state_snaps_autostart_once(self):
        def daemon_send(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                raise ui.cursorctl_lib.CursorError("cannot talk")
            if self.daemon_commands.count(command) == 1:
                raise ui.cursorctl_lib.CursorError("cannot talk")
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            result = ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertEqual(result, (400, 420, 0))
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "400", "420", "0"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 0",
            "move 400 420 0",
        ])
        self.status.assert_called_once_with(self.session, "status")

    def test_shared_pointer_move_invalid_state_falls_back_to_snap(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            result = ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertEqual(result, (400, 420, 0))
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "400", "420", "0"]),
        ])
        self.assertEqual(self.daemon_commands, ["state", "move 400 420 0"])
        self.status.assert_not_called()

    def test_shared_pointer_move_unpositioned_daemon_snaps(self):
        self._daemon_state_ok(500, 300, hidden=1, idle=1, positioned=0)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen_mock:
            result = ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertEqual(result, (400, 420, 0))
        popen_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "400", "420", "0"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 0",
        ])
        self.status.assert_not_called()

    def test_shared_pointer_move_order_and_readiness_sync(self):
        events = []
        ready_stream = FakeStdout(
            "ready\n",
            on_read=lambda line: (
                self.clock.__setitem__(0, self.clock[0] + 0.05),
                events.append(("ready", line)),
            ))
        proc = FakeProcess(
            returncode=0, stdout_stream=ready_stream,
            on_communicate=lambda p: events.append(("wait", None)))

        def fake_popen(cmd, **kwargs):
            events.append(("spawn", [str(c) for c in cmd], kwargs))
            return proc

        def daemon_send(sock, command, timeout=1.0):
            events.append(("daemon", command))
            if command == "state":
                return ("state hidden=0 idle=0 x=100 y=120 positioned=1 "
                        "idle_seconds=15.0")
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen):
            result = ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertEqual(result, (100, 120, 350))
        self.assertEqual(commands, [])
        spawn = [e for e in events if e[0] == "spawn"]
        self.assertEqual(len(spawn), 1)
        self.assertEqual(spawn[0][1], [
            str(ui.KWINPOINTER), "move-path", "100", "120", "400", "420",
            "350", "--ready"])
        self.assertTrue(spawn[0][2].get("text"))
        self.assertEqual([e[0] for e in events], [
            "daemon", "spawn", "ready", "daemon", "wait"])
        self.assertEqual(
            [e[1] for e in events if e[0] == "daemon"],
            ["state", "move 400 420 350"])
        self.assertTrue(proc.communicate_calls)
        self.assertGreater(proc.communicate_calls[0], 10)
        self.status.assert_not_called()

    def test_shared_pointer_move_ready_timeout_skips_overlay(self):
        self._daemon_state_ok(100, 120)
        stream = BlockingStdout()
        self.addCleanup(stream.close)
        proc = FakeProcess(returncode=0, stdout_stream=stream)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "MOVE_READY_TIMEOUT", 0.05), \
                mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("kwinpointer ready", str(cm.exception))
        self.assertTrue(proc.killed)
        self.assertEqual(self.daemon_commands, ["state"])
        self.status.assert_not_called()

    def test_shared_pointer_move_spawn_failure_skips_overlay(self):
        self._daemon_state_ok(100, 120)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=OSError("no binary")):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("cannot run kwinpointer", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, ["state"])

    def test_shared_pointer_move_early_failure_skips_overlay(self):
        self._daemon_state_ok(100, 120)
        proc = FakeProcess(
            returncode=2, stderr="move failed", poll_before_communicate=2)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("kwinpointer failed: move failed", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, ["state"])

    def test_shared_pointer_move_missing_readiness_skips_overlay(self):
        self._daemon_state_ok(100, 120)
        proc = FakeProcess(returncode=0, stdout_stream=FakeStdout(""))
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("before ready", str(cm.exception))
        self.assertEqual(self.daemon_commands, ["state"])

    def test_shared_pointer_move_overlay_failure_warns_and_completes(self):
        def daemon_send(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return ("state hidden=0 idle=0 x=100 y=120 positioned=1 "
                        "idle_seconds=15.0")
            if command.startswith("move 400 420"):
                return "err daemon down"
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        proc = FakeProcess(returncode=0)
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            result = ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertEqual(result, (100, 120, 350))
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("daemon down", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 350",
        ])

    def test_shared_pointer_move_post_ready_failure_cancels_animation(self):
        self._daemon_state_ok(100, 120)
        proc = FakeProcess(returncode=2, stderr="move failed")
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("kwinpointer failed: move failed", str(cm.exception))
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 350",
            "move-cancel",
        ])

    def test_shared_pointer_move_post_ready_timeout_cancels_animation(self):
        self._daemon_state_ok(100, 120)
        proc = FakeProcess(timeout_once=True)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("timeout after", str(cm.exception))
        self.assertTrue(proc.killed)
        self.assertEqual(len(proc.communicate_calls), 2)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 350",
            "move-cancel",
        ])

    def test_shared_pointer_move_post_ready_interrupt_cancels_animation(self):
        self._daemon_state_ok(100, 120)

        def interrupt_wait(proc):
            raise KeyboardInterrupt

        proc = FakeProcess(returncode=None, on_communicate=interrupt_wait)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc):
            with self.assertRaises(KeyboardInterrupt):
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertTrue(proc.killed)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 350",
            "move-cancel",
        ])

    def test_shared_pointer_move_cancel_failure_preserves_error(self):
        def daemon_send(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return ("state hidden=0 idle=0 x=100 y=120 positioned=1 "
                        "idle_seconds=15.0")
            if command == "move-cancel":
                return "err cancel failed"
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        proc = FakeProcess(returncode=2, stderr="move failed")
        commands, fake_run = self._fake_run()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_move(self.session, 400, 420, 350)
        self.assertIn("kwinpointer failed: move failed", str(cm.exception))
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("cancel failed", err.getvalue())
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 400 420 350",
            "move-cancel",
        ])

    def test_move_pixel_maps_through_state(self):
        self._make_state(root_x=100, root_y=200, full_w=1000, full_h=800,
                         crop=(10, 20, 500, 400), view=(250, 200),
                         scale=0.5)
        self._daemon_state_ok(50, 60)
        args = argparse.Namespace(px=10.0, py=20.0, ms=420,
                                  no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        proc = FakeProcess(returncode=0)
        popen_calls = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append([str(c) for c in cmd])
            return proc

        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen), \
                mock.patch.object(ui, "active_xid") as active_mock, \
                mock.patch.object(ui, "post_shot") as post_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_move_pixel(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(popen_calls, [[
            str(ui.KWINPOINTER), "move-path", "50", "60", "130", "260",
            "420", "--ready"]])
        self.assertEqual(commands, [])
        active_mock.assert_not_called()
        post_mock.assert_not_called()
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 130 260 420",
        ])
        text = out.getvalue()
        self.assertIn("move method=shared-pointer", text)
        self.assertIn("start=50,60", text)
        self.assertIn("end=130,260", text)
        self.assertIn("ms=420", text)
        self.assertIn("pointer_left=130,260", text)

    def test_move_at_no_shot_snaps_and_prints_concise_output(self):
        args = argparse.Namespace(x=400.0, y=420.0, ms=0,
                                  no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid") as active_mock, \
                mock.patch.object(ui, "post_shot") as post_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_move_at(args, self.session)
        self.assertEqual(rc, 0)
        active_mock.assert_not_called()
        post_mock.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "400", "420", "0"]),
        ])
        self.assertEqual(self.daemon_commands, ["move 400 420 0"])
        text = out.getvalue().strip()
        self.assertEqual(
            text,
            "move method=shared-pointer start=400,420 end=400,420 "
            "ms=0 pointer_left=400,420")

    def test_move_at_default_post_shot_uses_window_state(self):
        state = self._make_state(source="window", xid=0x123)
        args = argparse.Namespace(x=10.0, y=20.0, ms=0,
                                  no_shot=False, shot=False)
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=0x123), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_move_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self.daemon_commands, ["move 10 20 0"])
        post.assert_called_once_with(
            self.session, state, "window", 0x123, 0x123)

    def test_move_ms_validation(self):
        self._make_state()
        for ms in (-1, 600001):
            with self.subTest(ms=ms):
                self.daemon_commands.clear()
                bad_at = argparse.Namespace(
                    x=10.0, y=20.0, ms=ms, no_shot=True, shot=False)
                bad_pixel = argparse.Namespace(
                    px=1.0, py=2.0, ms=ms, no_shot=True, shot=False)
                with mock.patch.object(ui, "run") as run_mock, \
                        mock.patch.object(ui.subprocess, "Popen") as popen:
                    with self.assertRaises(ui.UIError) as cm:
                        ui.cmd_move_at(bad_at, self.session)
                    self.assertIn("600000", str(cm.exception))
                    with self.assertRaises(ui.UIError) as cm:
                        ui.cmd_move_pixel(bad_pixel, self.session)
                    self.assertIn("600000", str(cm.exception))
                    with self.assertRaises(ui.UIError) as cm:
                        ui.shared_pointer_move(
                            self.session, 10, 20, ms)
                    self.assertIn("600000", str(cm.exception))
                run_mock.assert_not_called()
                popen.assert_not_called()
                self.assertEqual(self.daemon_commands, [])

        self.daemon_commands.clear()
        good_zero = argparse.Namespace(
            x=10.0, y=20.0, ms=0, no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen") as popen, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ui.cmd_move_at(good_zero, self.session), 0)
        popen.assert_not_called()
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "10", "20", "0"]),
        ])

        self.daemon_commands.clear()
        self._daemon_state_ok(10, 20)
        good_max = argparse.Namespace(
            x=30.0, y=40.0, ms=600000, no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        popen_calls = []
        proc = FakeProcess(returncode=0)

        def fake_popen(cmd, **kwargs):
            popen_calls.append([str(c) for c in cmd])
            return proc

        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ui.cmd_move_at(good_max, self.session), 0)
        self.assertEqual(popen_calls, [[
            str(ui.KWINPOINTER), "move-path", "10", "20", "30", "40",
            "600000", "--ready"]])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 30 40 600000",
        ])

    def test_shared_pointer_click_order_and_overlay(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            ui.shared_pointer_click(self.session, 300, 200, "left", 1)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "300", "200", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 300 200 0",
            "click left",
        ])

    def test_shared_pointer_click_middle_kind(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            ui.shared_pointer_click(self.session, 305, 205, "middle", 1)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "305", "205", "0"]),
            ("kwinpointer", ["click", "274"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 305 205 0",
            "click middle",
        ])

    def test_shared_pointer_double_right_click_sequence(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            ui.shared_pointer_click(self.session, 310, 210, "right", 2)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "310", "210", "0"]),
            ("kwinpointer", ["click", "273"]),
            ("kwinpointer", ["click", "273"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 310 210 0",
            "click right",
        ])

    def test_shared_pointer_click_failure_skips_overlay(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1] == "click":
                raise ui.UIError("click failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError) as cm:
                ui.shared_pointer_click(self.session, 300, 200, "left", 1)
        self.assertIn("click failed", str(cm.exception))
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "300", "200", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, ["state"])

    def test_click_overlay_failure_keeps_result_and_post_shot(self):
        state = self._make_state()
        args = argparse.Namespace(
            x=300.0, y=200.0, button="left", double=False,
            no_shot=False, shot=False, x11_silent=False)
        self._daemon_error(
            lambda command: command.startswith("click"),
            "overlay click failed")
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_click_at(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("click method=shared-pointer", text)
        self.assertIn("root=300,200", text)
        self.assertIn("pointer_left=300,200", text)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("overlay click failed", err.getvalue())
        post.assert_called_once_with(
            self.session, state, "desktop", None, None)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "300", "200", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 300 200 0",
            "click left",
        ])

    def test_scroll_overlay_failure_keeps_result_and_post_shot(self):
        state = self._make_state()
        args = argparse.Namespace(
            x=300.0, y=200.0, dy=3.0, dx=0.0,
            no_shot=False, shot=False)
        self._daemon_error(
            lambda command: command.startswith("move"),
            "overlay move failed")
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_scroll_at(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("scroll method=shared-pointer", text)
        self.assertIn("root=300,200", text)
        self.assertIn("pointer_left=300,200", text)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("overlay move failed", err.getvalue())
        post.assert_called_once_with(
            self.session, state, "desktop", None, None)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "300", "200", "0"]),
            ("kwinpointer", ["scroll", "3", "0"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, ["state", "move 300 200 0"])
        self.assertFalse(any(
            command.startswith(("scroll", "click"))
            for command in self.daemon_commands))

    def test_drag_overlay_failure_keeps_result_and_post_shot(self):
        state = self._make_state()
        args = argparse.Namespace(
            x1=10.0, y1=20.0, x2=30.0, y2=40.0, ms=300,
            no_shot=False, shot=False)
        self._daemon_error(
            lambda command: command.startswith("move"),
            "overlay unavailable")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        popen_calls = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append([str(c) for c in cmd])
            return proc

        post = mock.Mock(return_value=state)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_drag_at(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("drag method=shared-pointer", text)
        self.assertIn("start=10,20", text)
        self.assertIn("end=30,40", text)
        self.assertIn("pointer_left=30,40", text)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("overlay unavailable", err.getvalue())
        post.assert_called_once_with(
            self.session, state, "desktop", None, None)
        self.assertEqual(popen_calls, [[
            str(ui.KWINPOINTER), "drag", "10", "20", "30", "40", "300",
            "--ready"]])
        self.assertEqual(commands, [])
        self.assertEqual(self.daemon_commands, ["move 10 20 0"])
        self.assertNotIn("drag-start", self.daemon_commands)
        self.assertNotIn("move 30 40 300", self.daemon_commands)

    def test_drag_end_overlay_failure_warns_but_keeps_result(self):
        state = self._make_state()
        args = argparse.Namespace(
            x1=10.0, y1=20.0, x2=30.0, y2=40.0, ms=300,
            no_shot=True, shot=False)
        self._daemon_error(
            lambda command: command == "drag-end", "drag-end failed")
        commands, fake_run = self._fake_run()
        proc = FakeProcess(returncode=0)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  return_value=proc), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_drag_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("drag-end failed", err.getvalue())
        self.assertEqual(commands, [])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "move 10 20 0",
            "drag-start",
            "move 30 40 300",
            "drag-end",
            "drag-cancel",
        ])

    def test_scroll_pixel_maps_through_state(self):
        self._make_state(root_x=100, root_y=200, full_w=1000, full_h=800,
                         crop=(10, 20, 500, 400), view=(250, 200),
                         scale=0.5)
        args = argparse.Namespace(px=10.0, py=20.0, dy=2.0, dx=0.0,
                                  no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_scroll_pixel(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "130", "260", "0"]),
            ("kwinpointer", ["scroll", "2", "0"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 130 260 0",
            "scroll 2 0",
        ])
        text = out.getvalue()
        self.assertIn("scroll method=shared-pointer", text)
        self.assertIn("root=130,260", text)
        self.assertIn("pointer_left=130,260", text)
        self.assertNotIn("pointer_restored", text)

    def test_drag_pixel_maps_start_and_end(self):
        self._make_state(root_x=100, root_y=200, full_w=1000, full_h=800,
                         crop=(10, 20, 500, 400), view=(250, 200),
                         scale=0.5)
        args = argparse.Namespace(sx=10.0, sy=20.0, ex=50.0, ey=80.0,
                                  ms=420, no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        popen_calls = []
        proc = FakeProcess(returncode=0)

        def fake_popen(cmd, **kwargs):
            popen_calls.append([str(c) for c in cmd])
            return proc

        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_drag_pixel(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(popen_calls, [[
            str(ui.KWINPOINTER), "drag", "130", "260", "210", "380", "420",
            "--ready"]])
        self.assertEqual(commands, [])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "move 130 260 0",
            "drag-start",
            "move 210 380 420",
            "drag-end",
        ])
        self.assertFalse(any("changed" in c for c in commands))
        text = out.getvalue()
        self.assertIn("drag method=shared-pointer", text)
        self.assertIn("start=130,260", text)
        self.assertIn("end=210,380", text)
        self.assertIn("ms=420", text)
        self.assertIn("pointer_left=210,380", text)
        self.assertNotIn("pointer_restored", text)

    def test_click_pixel_default_uses_shared_pointer_for_window(self):
        self._make_state(source="window", xid=0x123, full_w=1000,
                         full_h=700, crop=(0, 0, 1000, 700),
                         view=(1000, 700), scale=1.0)
        args = argparse.Namespace(
            px=100.0, py=120.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_pixel(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "100", "120", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 100 120 0",
            "click left",
        ])
        text = out.getvalue()
        self.assertIn("click method=shared-pointer", text)
        self.assertIn("root=100,120", text)
        self.assertIn("button=left", text)
        self.assertIn("count=1", text)
        self.assertIn("pointer_left=100,120", text)
        self.assertFalse(any("xwin" in c[0] for c in commands))

    def test_click_at_default_uses_shared_pointer_double(self):
        args = argparse.Namespace(
            x=900.0, y=500.0, button="right", double=True,
            no_shot=True, shot=False, x11_silent=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "900", "500", "0"]),
            ("kwinpointer", ["click", "273"]),
            ("kwinpointer", ["click", "273"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 900 500 0",
            "click right",
        ])
        text = out.getvalue()
        self.assertIn("click method=shared-pointer", text)
        self.assertIn("root=900,500", text)
        self.assertIn("button=right", text)
        self.assertIn("count=2", text)
        self.assertIn("pointer_left=900,500", text)

    def test_click_pixel_default_post_shot_uses_state(self):
        state = self._make_state()
        args = argparse.Namespace(
            px=10.0, py=20.0, button="left", double=False,
            no_shot=False, shot=False, x11_silent=False)
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_click_pixel(args, self.session)
        self.assertEqual(rc, 0)
        post.assert_called_once_with(
            self.session, state, "desktop", None, None)

    def test_click_at_x11_silent_hits_x11_window(self):
        hit_line = (
            "0x2e0000c root=100,200 local=10,20 geom=200x150 "
            "name=Test wmclass=Test\n")

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "hittest":
                return FakeResult(hit_line)
            return None

        args = argparse.Namespace(
            x=100.0, y=200.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)
        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("xwin", ["hittest", "100", "200"]),
            ("xwin", ["click", "48234508", "10", "20",
                      "button=1", "count=1"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "move 100 200 0",
            "click left",
        ])
        text = out.getvalue()
        self.assertIn("click method=x11", text)
        self.assertIn("xid=0x2e0000c", text)
        self.assertIn("local=10,20", text)
        self.assertIn("root=100,200", text)
        self.assertNotIn("method=shared-pointer", text)
        self.assertFalse(any("kwinpointer" in c[0] for c in commands))

    def test_click_at_x11_silent_overlay_failure_still_clicks(self):
        hit_line = (
            "0x2e0000c root=100,200 local=10,20 geom=200x150 "
            "name=Test wmclass=Test\n")

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "hittest":
                return FakeResult(hit_line)
            return None

        self._daemon_error(
            lambda command: command.startswith("move"), "overlay down")
        args = argparse.Namespace(
            x=100.0, y=200.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)
        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_click_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("overlay down", err.getvalue())
        self.assertEqual(self._seq(commands), [
            ("xwin", ["hittest", "100", "200"]),
            ("xwin", ["click", "48234508", "10", "20",
                      "button=1", "count=1"]),
        ])
        self.assertEqual(self.daemon_commands, ["move 100 200 0"])
        self.assertIn("click method=x11", out.getvalue())

    def test_click_at_x11_silent_click_failure_skips_overlay(self):
        hit_line = (
            "0x2e0000c root=100,200 local=10,20 geom=200x150 "
            "name=Test wmclass=Test\n")

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "hittest":
                return FakeResult(hit_line)
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "click":
                raise ui.UIError("xwin click failed")
            return None

        args = argparse.Namespace(
            x=100.0, y=200.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)
        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ui.UIError) as cm:
                ui.cmd_click_at(args, self.session)
        self.assertIn("xwin click failed", str(cm.exception))
        self.assertEqual(self._seq(commands), [
            ("xwin", ["hittest", "100", "200"]),
            ("xwin", ["click", "48234508", "10", "20",
                      "button=1", "count=1"]),
        ])
        self.assertEqual(self.daemon_commands, [])

    def test_click_at_x11_silent_falls_back_without_hit(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "hittest":
                return FakeResult("none\n")
            return None

        args = argparse.Namespace(
            x=900.0, y=500.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)
        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("xwin", ["hittest", "900", "500"]),
            ("kwinpointer", ["move", "900", "500", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 900 500 0",
            "click left",
        ])
        text = out.getvalue()
        self.assertIn("click method=shared-pointer", text)
        self.assertIn("pointer_left=900,500", text)

    def test_click_pixel_x11_silent_window_source_uses_xwin(self):
        self._make_state(source="window", xid=0x123, full_w=1000,
                         full_h=700, crop=(0, 0, 1000, 700),
                         view=(1000, 700), scale=1.0)
        args = argparse.Namespace(
            px=100.0, py=120.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_pixel(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("xwin", ["click", "291", "100", "120",
                      "button=1", "count=1"]),
        ])
        self.assertEqual(self.daemon_commands, [
            "move 100 120 0",
            "click left",
        ])
        text = out.getvalue()
        self.assertIn("click method=x11", text)
        self.assertIn("xid=0x123", text)
        self.assertNotIn("method=shared-pointer", text)
        self.assertFalse(any("kwinpointer" in c[0] for c in commands))

    def test_click_pixel_x11_silent_failure_skips_overlay(self):
        self._make_state(source="window", xid=0x123, full_w=1000,
                         full_h=700, crop=(0, 0, 1000, 700),
                         view=(1000, 700), scale=1.0)
        args = argparse.Namespace(
            px=100.0, py=120.0, button="left", double=False,
            no_shot=True, shot=False, x11_silent=True)

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "xwin" and cmd_s[1] == "click":
                raise ui.UIError("xwin click failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ui.UIError) as cm:
                ui.cmd_click_pixel(args, self.session)
        self.assertIn("xwin click failed", str(cm.exception))
        self.assertEqual(self._seq(commands), [
            ("xwin", ["click", "291", "100", "120",
                      "button=1", "count=1"]),
        ])
        self.assertEqual(self.daemon_commands, [])

    def test_find_overlay_failure_keeps_ax_click_result(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "ax.py":
                return FakeResult(
                    "clicked app=Test role=button name=OK "
                    "extents=100,200,80,30\n")
            return None

        self._daemon_error(
            lambda command: command.startswith("move"), "overlay down")
        args = argparse.Namespace(text="OK", app=None, role=None,
                                  index=None, contains=False, shot=False)
        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_find(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("clicked app=Test", text)
        self.assertIn("overlay root=140,215", text)
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("overlay down", err.getvalue())
        self.assertEqual(self._seq(commands), [
            ("ax.py", ["click", "OK"]),
        ])
        self.assertEqual(self.daemon_commands, ["move 140 215 0"])

    def test_scroll_at_default_post_shot_unchanged(self):
        state = self._make_state()
        args = argparse.Namespace(x=100.0, y=200.0, dy=2.0, dx=0.0,
                                  no_shot=False, shot=False)

        def handler(cmd_s):
            if Path(cmd_s[0]).name == "look.py":
                return FakeResult(
                    "changed=no path= root=(0,0) full=1920x1080\n")
            return None

        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_scroll_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertTrue(any(
            Path(c[0]).name == "look.py" and "changed" in c
            for c in commands))
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 100 200 0",
            "scroll 2 0",
        ])
        text = out.getvalue()
        self.assertIn("scroll method=shared-pointer", text)
        self.assertIn("click-state=unchanged", text)
        self.assertEqual(ui.load_state(self.session), state)

    def test_drag_at_default_post_shot_uses_window_state(self):
        state = self._make_state(source="window", xid=0x123)
        args = argparse.Namespace(x1=10.0, y1=20.0, x2=30.0, y2=40.0,
                                  ms=300, no_shot=False, shot=False)
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        proc = FakeProcess(returncode=0)
        popen_calls = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append([str(c) for c in cmd])
            return proc

        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=fake_popen), \
                mock.patch.object(ui, "active_xid", return_value=0x123), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_drag_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(popen_calls, [[
            str(ui.KWINPOINTER), "drag", "10", "20", "30", "40", "300",
            "--ready"]])
        self.assertEqual(commands, [])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "move 10 20 0",
            "drag-start",
            "move 30 40 300",
            "drag-end",
        ])
        post.assert_called_once_with(
            self.session, state, "window", 0x123, 0x123)

    def test_drag_ms_validation(self):
        self._make_state()
        for ms in (-1, 600001):
            with self.subTest(ms=ms):
                bad = argparse.Namespace(x1=10.0, y1=20.0, x2=30.0, y2=40.0,
                                         ms=ms, no_shot=True, shot=False)
                with mock.patch.object(ui, "run") as run_mock:
                    with self.assertRaises(ui.UIError) as cm:
                        ui.cmd_drag_at(bad, self.session)
                run_mock.assert_not_called()
                self.assertIn("600000", str(cm.exception))
                pixel_bad = argparse.Namespace(
                    sx=10.0, sy=20.0, ex=30.0, ey=40.0,
                    ms=ms, no_shot=True, shot=False)
                with mock.patch.object(ui, "run") as run_mock:
                    with self.assertRaises(ui.UIError):
                        ui.cmd_drag_pixel(pixel_bad, self.session)
                run_mock.assert_not_called()
                with mock.patch.object(ui, "run") as run_mock:
                    with self.assertRaises(ui.UIError):
                        ui.shared_pointer_drag(
                            self.session, 10, 20, 30, 40, ms)
                run_mock.assert_not_called()

        for valid_ms in (0, 600000):
            with self.subTest(valid_ms=valid_ms):
                good = argparse.Namespace(
                    x1=10.0, y1=20.0, x2=30.0, y2=40.0,
                    ms=valid_ms, no_shot=True, shot=False)
                commands, fake_run = self._fake_run()
                popen_calls = []
                proc = FakeProcess(returncode=0)

                def fake_popen(cmd, **kwargs):
                    popen_calls.append([str(c) for c in cmd])
                    return proc

                with mock.patch.object(ui, "run", side_effect=fake_run), \
                        mock.patch.object(ui.subprocess, "Popen",
                                          side_effect=fake_popen), \
                        contextlib.redirect_stdout(io.StringIO()):
                    rc = ui.cmd_drag_at(good, self.session)
                self.assertEqual(rc, 0)
                self.assertEqual(popen_calls, [[
                    str(ui.KWINPOINTER), "drag", "10", "20", "30", "40",
                    str(valid_ms), "--ready"]])

    def test_parser_defaults_for_scroll_and_drag(self):
        captured = {}

        def fake_cmd(args, session):
            captured[args.cmd] = args
            return 0

        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_scroll_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(ui, "cmd_drag_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "scroll-at", "10", "20",
                                   "--dy", "3"]):
            self.assertEqual(ui.main(), 0)
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_scroll_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(ui, "cmd_drag_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "drag-at", "10", "20", "30", "40",
                                   "--no-shot"]):
            self.assertEqual(ui.main(), 0)
        scroll_args = captured["scroll-at"]
        self.assertEqual(scroll_args.dy, 3.0)
        self.assertEqual(scroll_args.dx, 0.0)
        self.assertFalse(scroll_args.no_shot)
        drag_args = captured["drag-at"]
        self.assertEqual(drag_args.ms, 350)
        self.assertTrue(drag_args.no_shot)

    def test_parser_defaults_for_move(self):
        captured = {}

        def fake_cmd(args, session):
            captured[args.cmd] = args
            return 0

        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_move_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "move-at", "10", "20",
                                   "--no-shot"]):
            self.assertEqual(ui.main(), 0)
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_move_pixel",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "move-pixel", "1", "2",
                                   "--ms", "0"]):
            self.assertEqual(ui.main(), 0)
        move_at = captured["move-at"]
        self.assertEqual(move_at.ms, 350)
        self.assertTrue(move_at.no_shot)
        self.assertFalse(move_at.shot)
        move_pixel = captured["move-pixel"]
        self.assertEqual(move_pixel.ms, 0)
        self.assertFalse(move_pixel.no_shot)
        self.assertFalse(move_pixel.shot)

    def test_parser_click_x11_silent_flag(self):
        captured = {}

        def fake_cmd(args, session):
            captured[args.cmd] = args
            return 0

        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_click_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "click-at", "10", "20"]):
            self.assertEqual(ui.main(), 0)
        self.assertFalse(captured["click-at"].x11_silent)
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_click_at",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "click-at", "10", "20",
                                   "--x11-silent"]):
            self.assertEqual(ui.main(), 0)
        self.assertTrue(captured["click-at"].x11_silent)

    def _map_args(self, **overrides):
        values = dict(app=None, limit=60, cv_max=20, no_ocr=False,
                      no_ax=False, no_cv=False, out=None, json=False)
        values.update(overrides)
        return argparse.Namespace(**values)

    def _make_map_state(self, **kwargs):
        state = self._make_state(**kwargs)
        img_path = ui.WORK_DIR / "map-shot.png"
        Image.new("RGB", (state["view_w"], state["view_h"]),
                  (255, 255, 255)).save(img_path, "PNG")
        state["path"] = str(img_path)
        ui.save_state(self.session, state)
        return state

    def _map_handler(self, ocr=None, ax_list=None, extra=None):
        def handler(cmd_s):
            name = Path(cmd_s[0]).name
            if name == "ocr.py" and len(cmd_s) > 1 and cmd_s[1] == "image":
                if ocr is not None:
                    return ocr(cmd_s)
                return FakeResult(stdout=json.dumps(OCR_JSON))
            if name == "ax.py" and len(cmd_s) > 1 and cmd_s[1] == "list":
                if ax_list is not None:
                    return ax_list(cmd_s)
                return FakeResult(stdout=AX_TEXT)
            if extra is not None:
                return extra(cmd_s)
            return None

        return handler

    def test_map_builds_overlay_table_and_json(self):
        state = self._make_map_state()
        before = ui.state_path(self.session).read_bytes()
        args = self._map_args()
        commands, fake_run = self._fake_run(self._map_handler())
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        overlay, map_path = ui.map_paths(self.session)
        self.assertTrue(overlay.exists())
        self.assertTrue(map_path.exists())
        self.assertEqual(ui.state_path(self.session).read_bytes(), before)
        text = out.getvalue()
        first = text.splitlines()[0]
        self.assertIn(
            "elements=2 truncated=0 ax=on ax_skipped=0 ax_unlocated=0 "
            "ocr=on cv=on", first)
        self.assertIn("mapping=root_x+crop_x+px/scale", text)
        for cmd_s in commands:
            self.assertNotIn("kwinpointer", " ".join(cmd_s))
            self.assertFalse(cmd_s[0].endswith("look.py"))
        doc = json.loads(map_path.read_text())
        for key in ("version", "session", "created", "overlay", "state",
                    "counters", "elements"):
            self.assertIn(key, doc)
        self.assertEqual(len(doc["elements"]), 2)
        self.assertEqual(doc["counters"]["elements"], 2)
        self.assertEqual(self._seq(commands), [
            ("ocr.py", ["image", state["path"], "--json"]),
            ("ax.py", ["list", "--limit", "300"]),
        ])

    def test_map_json_mode_prints_one_json_object(self):
        self._make_map_state()
        args = self._map_args(json=True)
        commands, fake_run = self._fake_run(self._map_handler())
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        doc = json.loads(out.getvalue())
        self.assertIn("elements", doc)
        self.assertIn("counters", doc)
        self.assertEqual(len(doc["elements"]), 2)
        self.assertEqual(doc["counters"]["ocr"], "on")
        self.assertEqual(doc["counters"]["ax"], "on")
        self.assertEqual(doc["counters"]["cv"], "on")

    def test_map_degrades_when_ocr_or_ax_unavailable(self):
        self._make_map_state()

        def ocr(cmd_s):
            return FakeResult(returncode=2, stderr="no tesseract")

        def ax_list(cmd_s):
            raise ui.UIError("timeout after 30s")

        args = self._map_args()
        commands, fake_run = self._fake_run(
            self._map_handler(ocr=ocr, ax_list=ax_list))
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("ax=unavailable", text)
        self.assertIn("ocr=unavailable", text)
        self.assertIn("cv=on", text)
        self.assertIn("elements=0", text)
        self.assertIn("ocr", err.getvalue())
        self.assertIn("ax", err.getvalue())

    def test_map_degrades_when_ocr_json_shape_is_malformed(self):
        self._make_map_state()

        def ocr(cmd_s):
            return FakeResult(stdout=json.dumps({"lines": [123]}))

        args = self._map_args()
        commands, fake_run = self._fake_run(self._map_handler(ocr=ocr))
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("ocr=unavailable", text)
        self.assertIn("ax=on", text)
        self.assertIn("elements=1", text)
        self.assertIn("ocr", err.getvalue())

    def test_map_ax_app_lookup_for_window_source(self):
        self._make_map_state(source="window", xid=0x123, root_x=10,
                             root_y=20, full_w=800, full_h=600,
                             crop=(0, 0, 800, 600), view=(1280, 720),
                             scale=0.666667)

        def extra(cmd_s):
            name = Path(cmd_s[0]).name
            if name == "xwin" and cmd_s[1] == "info" and \
                    cmd_s[2] in ("291", "0x123"):
                return FakeResult(stdout=(
                    "0x123 geom=800x600 root=10,20 name=Demo "
                    "wmclass=demo\n"))
            if name == "ax.py" and cmd_s[1] == "apps":
                return FakeResult(stdout="app=Demo\n")
            return None

        args = self._map_args()
        commands, fake_run = self._fake_run(
            self._map_handler(extra=extra))
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        ax_lists = [c for c in commands
                    if Path(c[0]).name == "ax.py" and c[1] == "list"]
        self.assertTrue(ax_lists)
        self.assertTrue(any("--app" in c and "Demo" in c
                            for c in ax_lists))

    def test_map_ax_app_lookup_matches_wmclass_parts(self):
        cases = (
            ("zenity/Zenity", "app=other\napp=zenity\n", "zenity"),
            ("zenity/Zenity", "app=other\napp=Zenity\n", "Zenity"),
        )
        for wmclass, apps_out, expected in cases:
            with self.subTest(wmclass=wmclass, apps=apps_out):
                self._make_map_state(
                    source="window", xid=0x123, root_x=10, root_y=20,
                    full_w=800, full_h=600, crop=(0, 0, 800, 600),
                    view=(1280, 720), scale=0.666667)

                def extra(cmd_s, wmclass=wmclass, apps_out=apps_out):
                    name = Path(cmd_s[0]).name
                    if name == "xwin" and cmd_s[1] == "info" and \
                            cmd_s[2] in ("291", "0x123"):
                        return FakeResult(stdout=(
                            "0x123 geom=800x600 root=10,20 name=Zenity "
                            "wmclass=%s\n" % wmclass))
                    if name == "ax.py" and cmd_s[1] == "apps":
                        return FakeResult(stdout=apps_out)
                    return None

                args = self._map_args()
                commands, fake_run = self._fake_run(
                    self._map_handler(extra=extra))
                out = io.StringIO()
                err = io.StringIO()
                with mock.patch.object(ui, "run", side_effect=fake_run), \
                        contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(err):
                    rc = ui.cmd_map(args, self.session)
                self.assertEqual(rc, 0)
                ax_lists = [c for c in commands
                            if Path(c[0]).name == "ax.py"
                            and c[1] == "list"]
                matches = [c[c.index("--app") + 1] for c in ax_lists
                           if "--app" in c]
                self.assertEqual(matches, [expected])

    def test_map_missing_image_file_errors(self):
        state = self._make_map_state()
        state["path"] = str(ui.WORK_DIR / "gone.png")
        ui.save_state(self.session, state)
        args = self._map_args()
        commands, fake_run = self._fake_run(self._map_handler())
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError):
                ui.cmd_map(args, self.session)
        self.assertEqual(commands, [])

    def test_map_rejects_limit_below_one(self):
        self._make_map_state()
        args = self._map_args(limit=0)
        commands, fake_run = self._fake_run(self._map_handler())
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError):
                ui.cmd_map(args, self.session)
        self.assertEqual(commands, [])

    def test_map_out_overrides_only_overlay(self):
        self._make_map_state()
        custom = ui.WORK_DIR / "sub" / "custom.png"
        args = self._map_args(out=str(custom))
        commands, fake_run = self._fake_run(self._map_handler())
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_map(args, self.session)
        self.assertEqual(rc, 0)
        self.assertTrue(custom.exists())
        default_overlay, map_path = ui.map_paths(self.session)
        self.assertFalse(default_overlay.exists())
        self.assertTrue(map_path.exists())
        doc = json.loads(map_path.read_text())
        self.assertEqual(doc["overlay"], str(custom))

    def test_map_parser_defaults(self):
        captured = {}

        def fake_cmd(args, session):
            captured["args"] = args
            return 0

        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_map", side_effect=fake_cmd), \
                mock.patch.object(sys, "argv", ["ui.py", "map"]):
            self.assertEqual(ui.main(), 0)
        args = captured["args"]
        self.assertEqual(args.limit, 60)
        self.assertEqual(args.cv_max, 20)
        self.assertIsNone(args.app)
        self.assertIsNone(args.out)
        self.assertFalse(args.no_ocr)
        self.assertFalse(args.no_ax)
        self.assertFalse(args.no_cv)
        self.assertFalse(args.json)

    def _write_map(self, state, elements):
        doc = {
            "version": 1, "session": self.session, "created": 1,
            "overlay": "/tmp/map.png",
            "state": element_map.state_snapshot(state),
            "counters": {"elements": len(elements), "truncated": 0,
                         "ax": "on", "ax_skipped": 0, "ax_unlocated": 0,
                         "ocr": "on", "cv": "on"},
            "elements": elements,
        }
        _overlay, map_path = ui.map_paths(self.session)
        map_path.parent.mkdir(parents=True, exist_ok=True)
        map_path.write_text(json.dumps(doc))

    def _click_map_element(self):
        return {
            "index": 1, "source": "ocr", "kind": "text", "label": "Save",
            "actions": "", "box": {"x": 90, "y": 90, "w": 20, "h": 20},
            "center": {"px": 100, "py": 100},
            "root": {"x": 150, "y": 150},
        }

    def _click_map_args(self, **overrides):
        values = dict(index=1, button="left", double=False, no_shot=True,
                      shot=False)
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_click_map_clicks_element_center(self):
        state = self._make_state()
        self._write_map(state, [self._click_map_element()])
        args = self._click_map_args()
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_click_map(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["move", "150", "150", "0"]),
            ("kwinpointer", ["click", "272"]),
        ])
        self._assert_no_cursorctl_cli(commands)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 150 150 0",
            "click left",
        ])
        self.assertIn(
            'map-element index=1 src=ocr kind=text label="Save" '
            'px=100,100', out.getvalue())

    def test_click_map_missing_map_errors(self):
        self._make_state()
        args = self._click_map_args()
        with self.assertRaises(ui.UIError):
            ui.cmd_click_map(args, self.session)

    def test_click_map_stale_map_errors(self):
        state = self._make_state()
        self._write_map(state, [self._click_map_element()])
        state["updated"] = int(state.get("updated", 0)) + 1
        ui.save_state(self.session, state)
        args = self._click_map_args()
        with self.assertRaises(ui.UIError) as ctx:
            ui.cmd_click_map(args, self.session)
        self.assertIn("stale", str(ctx.exception))

    def test_click_map_partial_or_missing_state_errors(self):
        state = self._make_state()
        _overlay, map_path = ui.map_paths(self.session)
        for bad_state in ("missing", {"updated": state.get("updated", 0)}):
            self._write_map(state, [self._click_map_element()])
            doc = json.loads(map_path.read_text())
            if bad_state == "missing":
                doc.pop("state", None)
            else:
                doc["state"] = bad_state
            map_path.write_text(json.dumps(doc))
            args = self._click_map_args()
            commands, fake_run = self._fake_run()
            with mock.patch.object(ui, "run", side_effect=fake_run):
                with self.assertRaises(ui.UIError) as ctx:
                    ui.cmd_click_map(args, self.session)
            self.assertIn("stale", str(ctx.exception))
            self.assertEqual(commands, [])

    def test_click_map_out_of_range_errors(self):
        state = self._make_state()
        self._write_map(state, [self._click_map_element()])
        for index in (0, 2):
            args = self._click_map_args(index=index)
            with self.assertRaises(ui.UIError) as ctx:
                ui.cmd_click_map(args, self.session)
            self.assertIn("out of range", str(ctx.exception))
            self.assertIn("run ui.py map first", str(ctx.exception))

    def test_click_map_parser_defaults(self):
        captured = {}

        def fake_cmd(args, session):
            captured["args"] = args
            return 0

        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cmd_click_map",
                                  side_effect=fake_cmd), \
                mock.patch.object(sys, "argv",
                                  ["ui.py", "click-map", "3"]):
            self.assertEqual(ui.main(), 0)
        args = captured["args"]
        self.assertEqual(args.index, 3)
        self.assertEqual(args.button, "left")
        self.assertFalse(args.double)
        self.assertFalse(args.no_shot)
        self.assertFalse(args.shot)
        self.assertFalse(hasattr(args, "x11_silent"))


class StateNamespaceTests(unittest.TestCase):
    def test_ui_and_ocr_state_paths_match_and_are_namespaced_by_marker(self):
        session = "S 1"
        digest = hashlib.sha256(b"S 1").hexdigest()[:16]
        real_path = ui.WORK_DIR / ("last-ui-%s.json" % digest)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ui.state_path(session), real_path)
            self.assertEqual(ocr.session_state_path(session), real_path)
        virtual_key = "S 1\0virtual:vid"
        virtual_digest = hashlib.sha256(
            virtual_key.encode("utf-8")).hexdigest()[:16]
        virtual_path = ui.WORK_DIR / ("last-ui-%s.json" % virtual_digest)
        with mock.patch.dict(
                os.environ,
                {"COMPUTER_USE_VIRTUAL_SESSION": "vid"},
                clear=True):
            self.assertEqual(ui.state_path(session), virtual_path)
            self.assertEqual(ocr.session_state_path(session), virtual_path)
        self.assertNotEqual(virtual_path, real_path)

    def test_map_paths_are_namespaced_by_marker(self):
        session = "S 1"
        base = ui.WORK_DIR / "maps"
        digest = hashlib.sha256(b"S 1").hexdigest()[:16]
        real_paths = (base / ("map-%s.png" % digest),
                      base / ("last-map-%s.json" % digest))
        virtual_key = "S 1\0virtual:vid"
        virtual_digest = hashlib.sha256(
            virtual_key.encode("utf-8")).hexdigest()[:16]
        virtual_paths = (base / ("map-%s.png" % virtual_digest),
                         base / ("last-map-%s.json" % virtual_digest))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ui.map_paths(session), real_paths)
        with mock.patch.dict(
                os.environ,
                {"COMPUTER_USE_VIRTUAL_SESSION": "vid"},
                clear=True):
            self.assertEqual(ui.map_paths(session), virtual_paths)
        self.assertNotEqual(virtual_paths, real_paths)

    def test_ocr_resolve_find_image_uses_default_session_state(self):
        digest = hashlib.sha256(b"default-session").hexdigest()[:16]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            image = work / "shot.jpg"
            image.write_bytes(b"image")
            state = work / ("last-ui-%s.json" % digest)
            state.write_text(
                json.dumps({"path": str(image)}), encoding="utf-8")
            with mock.patch.object(ocr, "WORK_DIR", work), \
                    mock.patch.dict(os.environ, {}, clear=True):
                path, source = ocr.resolve_find_image(
                    SimpleNamespace(image=None))
        self.assertEqual(path, image)
        self.assertEqual(source, "session last-ui state")


class UiDaemonCommandTests(unittest.TestCase):
    sock = Path("/tmp/opencode/test.sock")

    def test_daemon_move_sends_direct_move_command(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock) as socket_path, \
                mock.patch.object(ui.cursorctl_lib, "send_cmd",
                                  return_value="ok move") as send_cmd, \
                mock.patch.object(ui, "cursorctl") as cursorctl:
            resp = ui._daemon_move("test-session", 400.4, 420.6, 350)
        socket_path.assert_called_once_with("test-session")
        send_cmd.assert_called_once_with(
            self.sock, "move 400 420 350", timeout=1.0)
        cursorctl.assert_not_called()
        self.assertEqual(resp, "ok move")

    def test_daemon_command_auto_starts_daemon_via_status(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(
                    ui.cursorctl_lib, "send_cmd",
                    side_effect=[ui.cursorctl_lib.CursorError(
                        "cannot talk to daemon"), "ok move"]) as send_cmd, \
                mock.patch.object(ui, "cursorctl") as cursorctl:
            resp = ui._daemon_move("test-session", 10, 20, 30,
                                   auto_start=True)
        cursorctl.assert_called_once_with("test-session", "status")
        self.assertEqual(send_cmd.call_args_list, [
            mock.call(self.sock, "move 10 20 30", timeout=1.0),
            mock.call(self.sock, "move 10 20 30", timeout=1.0),
        ])
        self.assertEqual(resp, "ok move")

    def test_daemon_command_status_failure_propagates_warning_error(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(
                    ui.cursorctl_lib, "send_cmd",
                    side_effect=ui.cursorctl_lib.CursorError("missing")), \
                mock.patch.object(ui, "cursorctl",
                                  side_effect=ui.UIError("no wayland")):
            with self.assertRaises(ui.UIError) as cm:
                ui._daemon_move("test-session", 10, 20, 30, auto_start=True)
        self.assertIn("no wayland", str(cm.exception))

    def test_daemon_move_wraps_socket_error(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(
                    ui.cursorctl_lib, "send_cmd",
                    side_effect=ui.cursorctl_lib.CursorError(
                        "cannot talk to daemon")) as send_cmd, \
                mock.patch.object(ui, "cursorctl") as cursorctl:
            with self.assertRaises(ui.UIError) as cm:
                ui._daemon_move("test-session", 10, 20, 30, auto_start=True)
        self.assertIn("cannot talk to daemon", str(cm.exception))
        cursorctl.assert_called_once_with("test-session", "status")
        self.assertEqual(send_cmd.call_count, 2)

    def test_daemon_move_raw_does_not_auto_start_on_cursor_error(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(
                    ui.cursorctl_lib, "send_cmd",
                    side_effect=ui.cursorctl_lib.CursorError(
                        "cannot talk to daemon")) as send_cmd, \
                mock.patch.object(ui, "cursorctl") as cursorctl:
            with self.assertRaises(ui.UIError) as cm:
                ui._daemon_move("test-session", 10, 20, 30)
        self.assertIn("cannot talk to daemon", str(cm.exception))
        cursorctl.assert_not_called()
        send_cmd.assert_called_once_with(
            self.sock, "move 10 20 30", timeout=1.0)

    def test_daemon_move_rejects_error_reply(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(ui.cursorctl_lib, "send_cmd",
                                  return_value="err usage: move") as send_cmd,\
                mock.patch.object(ui, "cursorctl") as cursorctl:
            with self.assertRaises(ui.UIError) as cm:
                ui._daemon_move("test-session", 10, 20, 30, auto_start=True)
        self.assertIn("daemon error", str(cm.exception))
        send_cmd.assert_called_once_with(
            self.sock, "move 10 20 30", timeout=1.0)
        cursorctl.assert_not_called()

    def test_daemon_click_and_scroll_direct_commands(self):
        responses = ["ok click", "ok click", "ok scroll"]
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(ui.cursorctl_lib, "send_cmd",
                                  side_effect=responses) as send_cmd:
            ui._daemon_click("test-session", None)
            ui._daemon_click("test-session", "middle")
            ui._daemon_scroll("test-session", -1.5, 2.25)
        self.assertEqual(send_cmd.call_args_list, [
            mock.call(self.sock, "click", timeout=1.0),
            mock.call(self.sock, "click middle", timeout=1.0),
            mock.call(self.sock, "scroll -1.5 2.25", timeout=1.0),
        ])

    def test_overlay_move_pulse_uses_direct_socket_only(self):
        with mock.patch.object(ui.cursorctl_lib, "socket_path",
                               return_value=self.sock), \
                mock.patch.object(ui.cursorctl_lib, "send_cmd",
                                  return_value="ok") as send_cmd, \
                mock.patch.object(ui, "run") as run_mock, \
                mock.patch.object(ui, "cursorctl") as cursorctl:
            ui.overlay_move_pulse("test-session", 140, 215)
        run_mock.assert_not_called()
        cursorctl.assert_not_called()
        self.assertEqual(send_cmd.call_args_list, [
            mock.call(self.sock, "move 140 215 0", timeout=1.0),
            mock.call(self.sock, "click", timeout=1.0),
        ])


if __name__ == "__main__":
    unittest.main()
