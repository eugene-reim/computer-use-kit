import argparse
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import ui  # noqa: E402


def meta_line(path, root_x=0, root_y=0, full_w=1920, full_h=1080,
              crop=(0, 0, 1920, 1080), view=(1280, 720), scale=0.666667):
    return (
        "path=%s root=(%d,%d) full=%dx%d crop=(%d,%d,%d,%d) "
        "view=%dx%d scale=%.6f source=desktop\n"
        % (path, root_x, root_y, full_w, full_h,
           crop[0], crop[1], crop[2], crop[3], view[0], view[1], scale)
    )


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
        try:
            if self.timeout_once and not self.killed:
                raise subprocess.TimeoutExpired(["kwinpointer"], timeout)
            if self.on_communicate is not None:
                self.on_communicate(self)
        finally:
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


class HighlightLogicTests(unittest.TestCase):
    def test_padding_adds_extra_right_bottom(self):
        self.assertEqual(
            ui.pad_highlight_box(100, 200, 50, 30, 6),
            (94, 194, 66, 46))
        self.assertEqual(
            ui.pad_highlight_box(100, 200, 50, 30, 0),
            (100, 200, 54, 34))
        self.assertEqual(
            ui.pad_highlight_box(0, 0, 10, 12, 6),
            (0, 0, 20, 22))

    def test_padding_clamps_top_left_to_zero(self):
        self.assertEqual(
            ui.pad_highlight_box(2, 3, 10, 10, 6),
            (0, 0, 22, 23))
        self.assertEqual(
            ui.pad_highlight_box(-5, 10, 20, 10, 6),
            (0, 4, 25, 26))

    def test_padding_rejects_box_outside_visible_area(self):
        with self.assertRaises(ui.UIError):
            ui.pad_highlight_box(-100, 10, 20, 10, 6)
        with self.assertRaises(ui.UIError):
            ui.pad_highlight_box(10, -100, 10, 20, 6)

    def test_box_validation(self):
        self.assertEqual(ui.check_highlight_box(10.4, 20.6, 30, 40),
                         (10, 21, 30, 40))
        self.assertEqual(
            ui.check_highlight_box(ui.MAX_HIGHLIGHT_COORD,
                                   ui.MAX_HIGHLIGHT_COORD, 10, 10),
            (ui.MAX_HIGHLIGHT_COORD, ui.MAX_HIGHLIGHT_COORD, 10, 10))
        for args in ((10, 20, 0, 5), (10, 20, 5, -1),
                     (float("nan"), 0, 5, 5),
                     (0, float("inf"), 5, 5),
                     (ui.MAX_HIGHLIGHT_COORD + 1, 0, 5, 5),
                     (0, ui.MAX_HIGHLIGHT_COORD + 1, 5, 5),
                     (0, 0, ui.MAX_HIGHLIGHT_DIM + 1, 5)):
            with self.subTest(args=args), self.assertRaises(ui.UIError):
                ui.check_highlight_box(*args)

    def test_padded_box_dimension_limit(self):
        with self.assertRaises(ui.UIError):
            ui.pad_highlight_box(0, 0, ui.MAX_HIGHLIGHT_DIM, 10, 0)
        with self.assertRaises(ui.UIError):
            ui.pad_highlight_box(0, 0, 10, ui.MAX_HIGHLIGHT_DIM, 0)
        with self.assertRaises(ui.UIError):
            ui.pad_highlight_box(ui.MAX_HIGHLIGHT_COORD + 1, 0, 10, 10, 6)

    def test_compute_pixel_rejects_zero_scale(self):
        state = ui.parse_look_meta(meta_line("/tmp/full.jpg", scale=1.0))
        state["scale"] = 0.0
        with self.assertRaises(ui.UIError):
            ui.compute_pixel(state, 10, 10)
        with self.assertRaises(ui.UIError):
            ui.compute_pixel_box(state, 10, 10, 5, 5)

    def test_compute_pixel_missing_scale_defaults_to_one(self):
        state = ui.parse_look_meta(meta_line(
            "/tmp/full.jpg", root_x=10, root_y=20,
            crop=(0, 0, 100, 100), view=(100, 100), scale=1.0))
        state["scale"] = None
        self.assertEqual(ui.compute_pixel(state, 5, 7), (5, 7, 15, 27))
        self.assertEqual(ui.compute_pixel_box(state, 5, 7, 10, 8),
                         (15, 27, 10, 8))

    def test_option_validation(self):
        self.assertEqual(
            ui.check_highlight_options(6, 500, 1200, 300),
            (6, 500, 1200, 300))
        self.assertEqual(ui.check_highlight_options(0, 0, 0, 0),
                         (0, 0, 0, 0))
        bad = [
            (-1, 500, 1200, 300),
            (ui.MAX_HIGHLIGHT_PADDING + 1, 500, 1200, 300),
            (6, -1, 1200, 300),
            (6, ui.MAX_HIGHLIGHT_MS + 1, 1200, 300),
            (6, 500, -1, 300),
            (6, 500, ui.MAX_HIGHLIGHT_MS + 1, 300),
            (6, 500, 1200, -1),
            (6, 500, 1200, ui.MAX_HIGHLIGHT_MS + 1),
            (6, 1.5, 1200, 300),
        ]
        for opts in bad:
            with self.subTest(opts=opts), self.assertRaises(ui.UIError):
                ui.check_highlight_options(*opts)

    def test_compute_pixel_box_maps_root_coordinates(self):
        state = ui.parse_look_meta(meta_line(
            "/tmp/win.jpg", root_x=100, root_y=50, full_w=1000, full_h=800,
            crop=(10, 20, 800, 600), view=(500, 400), scale=0.5))
        self.assertEqual(
            ui.compute_pixel_box(state, 50, 40, 100, 80),
            (210, 150, 200, 160))

    def test_compute_pixel_box_rejects_invalid_bounds(self):
        state = ui.parse_look_meta(meta_line(
            "/tmp/full.jpg", crop=(0, 0, 1920, 1080),
            view=(1280, 720), scale=0.666667))
        bad = [
            (0, 0, 0, 10), (0, 0, 10, -1),
            (-1, 0, 10, 10), (0, -1, 10, 10),
            (1280, 0, 10, 10), (0, 720, 10, 10),
            (1200, 0, 200, 10), (0, 700, 10, 100),
        ]
        for bounds in bad:
            with self.subTest(bounds=bounds), self.assertRaises(ui.UIError):
                ui.compute_pixel_box(state, *bounds)


class HighlightCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_work_dir = ui.WORK_DIR
        ui.WORK_DIR = Path(self.tmp.name)
        self.session = "test-session"
        self.sock = Path("/tmp/opencode/test-highlight.sock")
        self.socket_path_patch = mock.patch.object(
            ui.cursorctl_lib, "socket_path", return_value=self.sock)
        self.socket_path_patch.start()
        self.addCleanup(self.socket_path_patch.stop)
        self.daemon_commands = []
        self.start = (10, 20)
        self.positioned = 1

        def record_daemon(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return self._state_reply()
            return "ok " + command.split()[0]

        self.send_cmd_patch = mock.patch.object(
            ui.cursorctl_lib, "send_cmd", side_effect=record_daemon)
        self.send_cmd = self.send_cmd_patch.start()
        self.addCleanup(self.send_cmd_patch.stop)
        self.status_patch = mock.patch.object(
            ui, "cursorctl", return_value=object())
        self.status = self.status_patch.start()
        self.addCleanup(self.status_patch.stop)

    def tearDown(self):
        ui.WORK_DIR = self.old_work_dir
        self.tmp.cleanup()

    def _state_reply(self):
        x, y = self.start
        return (
            "state hidden=0 idle=0 x=%d y=%d positioned=%d "
            "idle_seconds=15.0" % (x, y, self.positioned))

    def _save_state(self, **overrides):
        values = {
            "root_x": 100, "root_y": 50, "full_w": 1000, "full_h": 800,
            "crop": (10, 20, 800, 600), "view": (500, 400), "scale": 0.5,
        }
        values.update(overrides)
        meta = ui.parse_look_meta(meta_line("/tmp/win.jpg", **values))
        state = ui.make_state("window", 0x123, meta, self.session)
        ui.save_state(self.session, state)
        return state

    @staticmethod
    def _args(**values):
        args = argparse.Namespace(
            x=100.0, y=200.0, w=50.0, h=30.0,
            padding=ui.DEFAULT_HIGHLIGHT_PADDING,
            grow_ms=ui.DEFAULT_HIGHLIGHT_GROW_MS,
            hold_ms=ui.DEFAULT_HIGHLIGHT_HOLD_MS,
            fade_ms=ui.DEFAULT_HIGHLIGHT_FADE_MS,
        )
        for key, value in values.items():
            setattr(args, key, value)
        return args

    def _patch_popen(self, procs=None, handler=None):
        calls = []
        if procs is not None:
            proc_iter = iter(procs)
        else:
            proc_iter = None

        def fake_popen(cmd, **kwargs):
            cmd_s = [str(c) for c in cmd]
            calls.append(cmd_s)
            if handler is not None:
                return handler(cmd_s, kwargs)
            if proc_iter is not None:
                return next(proc_iter)
            return FakeProcess(returncode=0)

        patcher = mock.patch.object(
            ui.subprocess, "Popen", side_effect=fake_popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def _assert_no_button_or_input_events(self, popen_calls):
        for cmd in popen_calls:
            self.assertEqual(cmd[1], "move-path")
            self.assertNotIn("click", cmd)
            self.assertNotIn("drag", cmd)
            self.assertNotIn("scroll", cmd)
            self.assertNotIn("down", cmd)
            self.assertNotIn("up", cmd)
        for command in self.daemon_commands:
            self.assertFalse(command.startswith((
                "click", "scroll", "drag", "label", "show", "hide")))

    def test_highlight_at_glides_to_start_then_moves_to_bottom_right(self):
        out = io.StringIO()
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.status.assert_not_called()
        self.assertEqual(popen_calls, [
            [str(ui.KWINPOINTER), "move-path", "10", "20", "94", "194",
             "159", "--ready"],
            [str(ui.KWINPOINTER), "move-path", "94", "194", "160", "240",
             "500", "--ready"],
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
        ])
        self.assertEqual(
            out.getvalue().strip(),
            "highlight root=94,194,66,46 grow_ms=500 hold_ms=1200 fade_ms=300")
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_at_uses_namespace_defaults_without_options(self):
        args = argparse.Namespace(x=10.0, y=10.0, w=20.0, h=10.0)
        out = io.StringIO()
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(args, self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(popen_calls, [
            [str(ui.KWINPOINTER), "move-path", "10", "20", "4", "4",
             "123", "--ready"],
            [str(ui.KWINPOINTER), "move-path", "4", "4", "40", "30",
             "500", "--ready"],
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 4 4 123",
            "highlight 4 4 36 26 500 1200 300",
            "move 40 30 500",
        ])
        self.assertEqual(
            out.getvalue().strip(),
            "highlight root=4,4,36,26 grow_ms=500 hold_ms=1200 fade_ms=300")

    def test_highlight_at_custom_options_sync_pointer_and_highlight(self):
        args = self._args(padding=0, grow_ms=450, hold_ms=1100, fade_ms=250)
        out = io.StringIO()
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(args, self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(popen_calls[-1], [
            str(ui.KWINPOINTER), "move-path", "100", "200", "154", "234",
            "450", "--ready",
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 100 200 160",
            "highlight 100 200 54 34 450 1100 250",
            "move 154 234 450",
        ])
        self.assertIn(
            "highlight root=100,200,54,34 grow_ms=450 hold_ms=1100 fade_ms=250",
            out.getvalue())

    def test_highlight_at_rejects_invalid_options_before_daemon(self):
        self._patch_popen()
        for kwargs in ({"padding": -1},
                       {"padding": ui.MAX_HIGHLIGHT_PADDING + 1},
                       {"grow_ms": -1},
                       {"hold_ms": ui.MAX_HIGHLIGHT_MS + 1},
                       {"fade_ms": -1}, {"w": 0}, {"h": -5},
                       {"x": ui.MAX_HIGHLIGHT_COORD + 1},
                       {"y": ui.MAX_HIGHLIGHT_COORD + 1},
                       {"w": ui.MAX_HIGHLIGHT_DIM}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ui.UIError):
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(**kwargs), self.session)
        self.assertEqual(self.daemon_commands, [])
        self.status.assert_not_called()
        ui.subprocess.Popen.assert_not_called()

    def test_highlight_pixel_maps_pads_and_glides_then_moves(self):
        self._save_state()
        args = argparse.Namespace(
            px=50.0, py=40.0, pw=100.0, ph=80.0,
            padding=6, grow_ms=500, hold_ms=1200, fade_ms=300)
        out = io.StringIO()
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_pixel(args, self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(popen_calls, [
            [str(ui.KWINPOINTER), "move-path", "10", "20", "204", "144",
             "166", "--ready"],
            [str(ui.KWINPOINTER), "move-path", "204", "144", "420", "320",
             "500", "--ready"],
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 204 144 166",
            "highlight 204 144 216 176 500 1200 300",
            "move 420 320 500",
        ])
        self.assertEqual(
            out.getvalue().strip(),
            "highlight root=204,144,216,176 grow_ms=500 hold_ms=1200 "
            "fade_ms=300")

    def test_highlight_pixel_requires_previous_shot(self):
        args = argparse.Namespace(
            px=50.0, py=40.0, pw=100.0, ph=80.0,
            padding=6, grow_ms=500, hold_ms=1200, fade_ms=300)
        with self.assertRaises(ui.UIError) as cm:
            ui.cmd_highlight_pixel(args, self.session)
        self.assertIn("no previous shot", str(cm.exception))
        self.assertEqual(self.daemon_commands, [])

    def test_highlight_pixel_rejects_out_of_view_box(self):
        self._save_state()
        args = argparse.Namespace(
            px=450.0, py=40.0, pw=100.0, ph=80.0,
            padding=6, grow_ms=500, hold_ms=1200, fade_ms=300)
        with self.assertRaises(ui.UIError):
            ui.cmd_highlight_pixel(args, self.session)
        self.assertEqual(self.daemon_commands, [])

    def test_highlight_unpositioned_daemon_snaps_to_top_left(self):
        self.start = (500, 300)
        self.positioned = 0
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_called_once_with(
            [ui.KWINPOINTER, "move", "94", "194", "0"], timeout=10)
        self.assertEqual(len(popen_calls), 1)
        self.assertEqual(popen_calls[0], [
            str(ui.KWINPOINTER), "move-path", "94", "194", "160", "240",
            "500", "--ready",
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 0",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
        ])
        self.status.assert_not_called()

    def test_highlight_tiny_distance_snaps_to_top_left(self):
        self.start = (95, 195)
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_called_once_with(
            [ui.KWINPOINTER, "move", "94", "194", "0"], timeout=10)
        self.assertEqual(len(popen_calls), 1)
        self.assertEqual(popen_calls[0], [
            str(ui.KWINPOINTER), "move-path", "94", "194", "160", "240",
            "500", "--ready",
        ])
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 0",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
        ])
        self.status.assert_not_called()

    def test_highlight_auto_starts_daemon_when_socket_missing(self):
        calls = []
        started = {"value": False}

        def handler(sock, command, timeout=1.0):
            calls.append(command)
            self.daemon_commands.append(command)
            if not started["value"]:
                raise ui.cursorctl_lib.CursorError("no socket")
            if command == "state":
                return self._state_reply()
            return "ok " + command.split()[0]

        def mark_started(*args, **kwargs):
            started["value"] = True
            return object()

        self.send_cmd.side_effect = handler
        self.status.side_effect = mark_started
        popen_calls = self._patch_popen()
        commands = []

        def run_handler(args, timeout=30, check=True):
            commands.append([str(a) for a in args])
            return None

        with mock.patch.object(ui, "run", side_effect=run_handler), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(self.status.call_count, 1)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 0",
            "move 94 194 0",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
        ])
        self.assertEqual(commands, [
            [str(ui.KWINPOINTER), "move", "94", "194", "0"],
        ])
        self.assertEqual(len(popen_calls), 1)
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_daemon_error_cleans_up_and_raises(self):
        def handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return self._state_reply()
            if command.startswith("highlight "):
                return "err highlight unavailable"
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = handler
        proc = FakeProcess(returncode=0)
        popen_calls = self._patch_popen(procs=[FakeProcess(returncode=0), proc])
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("err highlight unavailable", str(cm.exception))
        self.assertIn("highlight unavailable", str(cm.exception))
        self.status.assert_not_called()
        run_mock.assert_not_called()
        self.assertTrue(proc.killed)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight 94 194 66 46 500 1200 300",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_autostart_failure_raises_before_final_move(self):
        self.send_cmd.side_effect = ui.cursorctl_lib.CursorError("gone")
        self.status.side_effect = ui.UIError("daemon failed to start")
        popen_calls = self._patch_popen()
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("daemon failed to start", str(cm.exception))
        run_mock.assert_called_once_with(
            [ui.KWINPOINTER, "move", "94", "194", "0"], timeout=10)
        self.assertEqual(popen_calls, [])
        self.assertEqual(self.status.call_count, 1)

    def test_highlight_ready_sync_order_and_motion_only_commands(self):
        events = []
        spawn_args = []

        def daemon_send(sock, command, timeout=1.0):
            events.append(("daemon", command))
            self.daemon_commands.append(command)
            if command == "state":
                return self._state_reply()
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = daemon_send
        index = {"value": 0}

        def fake_popen(cmd, **kwargs):
            index["value"] += 1
            i = index["value"]
            cmd_s = [str(c) for c in cmd]
            spawn_args.append(cmd_s)
            events.append(("spawn", cmd_s, kwargs))
            stream = FakeStdout(
                "ready\n", on_read=lambda line: events.append(("ready", i)))
            return FakeProcess(
                returncode=0, stdout_stream=stream,
                on_communicate=lambda p: events.append(("wait", i)))

        patcher = mock.patch.object(
            ui.subprocess, "Popen", side_effect=fake_popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(len(spawn_args), 2)
        self.assertEqual([e[0] for e in events], [
            "daemon", "spawn", "ready", "daemon", "wait",
            "spawn", "ready", "daemon", "daemon", "wait",
        ])
        self.assertEqual(
            [e[1] for e in events if e[0] == "daemon"],
            ["state", "move 94 194 159",
             "highlight 94 194 66 46 500 1200 300", "move 160 240 500"],
        )
        self.assertTrue(all(
            e[2].get("text") for e in events if e[0] == "spawn"))
        highlight_idx = next(
            i for i, e in enumerate(events)
            if e[0] == "daemon" and e[1].startswith("highlight "))
        move_idx = next(
            i for i, e in enumerate(events)
            if e[0] == "daemon" and e[1] == "move 160 240 500")
        final_ready_idx = next(
            i for i, e in enumerate(events)
            if e[0] == "ready" and i > 5)
        final_wait_idx = next(
            i for i, e in enumerate(events)
            if e[0] == "wait" and i > final_ready_idx)
        self.assertLess(final_ready_idx, highlight_idx)
        self.assertLess(highlight_idx, move_idx)
        self.assertLess(move_idx, final_wait_idx)
        self._assert_no_button_or_input_events(spawn_args)

    def test_highlight_post_ready_failure_cancels_both(self):
        final_proc = FakeProcess(returncode=2, stderr="move-path failed")
        popen_calls = self._patch_popen(
            procs=[FakeProcess(returncode=0), final_proc])
        with mock.patch.object(ui, "run"):
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("kwinpointer failed: move-path failed", str(cm.exception))
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_post_ready_timeout_cancels_both(self):
        final_proc = FakeProcess(timeout_once=True)
        popen_calls = self._patch_popen(
            procs=[FakeProcess(returncode=0), final_proc])
        with mock.patch.object(ui, "run"):
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("timeout after", str(cm.exception))
        self.assertTrue(final_proc.killed)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_post_ready_interrupt_cancels_both(self):
        def interrupt_wait(proc):
            raise KeyboardInterrupt

        final_proc = FakeProcess(
            returncode=None, on_communicate=interrupt_wait)
        popen_calls = self._patch_popen(
            procs=[FakeProcess(returncode=0), final_proc])
        with mock.patch.object(ui, "run"):
            with self.assertRaises(KeyboardInterrupt):
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertTrue(final_proc.killed)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight 94 194 66 46 500 1200 300",
            "move 160 240 500",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_ready_timeout_cleans_up_without_highlight(self):
        stream = BlockingStdout()
        self.addCleanup(stream.close)
        final_proc = FakeProcess(returncode=0, stdout_stream=stream)
        popen_calls = self._patch_popen(
            procs=[FakeProcess(returncode=0), final_proc])
        with mock.patch.object(ui, "MOVE_READY_TIMEOUT", 0.05), \
                mock.patch.object(ui, "run"):
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("kwinpointer ready", str(cm.exception))
        self.assertTrue(final_proc.killed)
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_spawn_failure_cleans_up_and_raises(self):
        procs = iter([FakeProcess(returncode=0)])

        def handler(cmd_s, kwargs):
            try:
                return next(procs)
            except StopIteration:
                raise OSError("no move-path")

        popen_calls = self._patch_popen(handler=handler)
        with mock.patch.object(ui, "run"):
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("cannot run kwinpointer", str(cm.exception))
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 94 194 159",
            "highlight-cancel",
            "move-cancel",
        ])
        self._assert_no_button_or_input_events(popen_calls)

    def test_highlight_cleanup_failure_preserves_process_error(self):
        def handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return self._state_reply()
            if command.endswith("-cancel"):
                return "err cancel failed"
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = handler
        final_proc = FakeProcess(returncode=2, stderr="move-path failed")
        self._patch_popen(procs=[FakeProcess(returncode=0), final_proc])
        err = io.StringIO()
        with mock.patch.object(ui, "run"), contextlib.redirect_stderr(err):
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("kwinpointer failed: move-path failed", str(cm.exception))
        self.assertIn("overlay update failed", err.getvalue())
        self.assertIn("cancel failed", err.getvalue())
        self.assertEqual(self.daemon_commands[-2:], [
            "highlight-cancel", "move-cancel"])

    def test_cli_main_parses_highlight_at_and_reports_failure_exit(self):
        success_procs = [FakeProcess(returncode=0), FakeProcess(returncode=0)]
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=success_procs), \
                mock.patch.object(ui, "run") as run_mock, \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-at", "100", "200", "50", "30",
                     "--padding", "0", "--grow-ms", "450",
                     "--hold-ms", "1100", "--fade-ms", "250",
                     "--session", self.session]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rc = ui.main()
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertIn(
            "highlight root=100,200,54,34 grow_ms=450 hold_ms=1100 "
            "fade_ms=250",
            out.getvalue())
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 100 200 160",
            "highlight 100 200 54 34 450 1100 250",
            "move 154 234 450",
        ])

        self.daemon_commands = []

        def err_handler(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
            if command == "state":
                return self._state_reply()
            if command.startswith("highlight "):
                return "err highlight unavailable"
            return "ok " + command.split()[0]

        self.send_cmd.side_effect = err_handler
        err = io.StringIO()
        failure_procs = [FakeProcess(returncode=0), FakeProcess(returncode=0)]
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=failure_procs), \
                mock.patch.object(ui, "run"), \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-at", "100", "200", "50", "30",
                     "--session", self.session]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            rc = ui.main()
        self.assertEqual(rc, 1)
        self.assertIn("err highlight unavailable", err.getvalue())
        self.assertEqual(self.daemon_commands[-2:], [
            "highlight-cancel", "move-cancel"])

    def test_cli_main_parses_highlight_pixel(self):
        self._save_state()
        out = io.StringIO()
        procs = [FakeProcess(returncode=0), FakeProcess(returncode=0)]
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(ui.subprocess, "Popen",
                                  side_effect=procs), \
                mock.patch.object(ui, "run") as run_mock, \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-pixel", "50", "40", "100", "80",
                     "--padding", "6", "--session", self.session]), \
                contextlib.redirect_stdout(out):
            rc = ui.main()
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(self.daemon_commands, [
            "state",
            "move 204 144 166",
            "highlight 204 144 216 176 500 1200 300",
            "move 420 320 500",
        ])
        self.assertIn(
            "highlight root=204,144,216,176 grow_ms=500 hold_ms=1200 "
            "fade_ms=300",
            out.getvalue())


if __name__ == "__main__":
    unittest.main()
