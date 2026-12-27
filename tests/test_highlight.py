import argparse
import contextlib
import io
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

        def record_daemon(sock, command, timeout=1.0):
            self.daemon_commands.append(command)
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

    def test_highlight_at_defaults_and_daemon_command(self):
        out = io.StringIO()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.status.assert_not_called()
        self.assertEqual(
            self.daemon_commands,
            ["highlight 94 194 66 46 500 1200 300"])
        self.assertEqual(
            out.getvalue().strip(),
            "highlight root=94,194,66,46 grow_ms=500 hold_ms=1200 fade_ms=300")

    def test_highlight_at_uses_namespace_defaults_without_options(self):
        args = argparse.Namespace(x=10.0, y=10.0, w=20.0, h=10.0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.daemon_commands,
            ["highlight 4 4 36 26 500 1200 300"])

    def test_highlight_at_custom_options(self):
        args = self._args(padding=0, grow_ms=450, hold_ms=1100, fade_ms=250)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.daemon_commands,
            ["highlight 100 200 54 34 450 1100 250"])
        self.assertIn(
            "highlight root=100,200,54,34 grow_ms=450 hold_ms=1100 fade_ms=250",
            out.getvalue())

    def test_highlight_at_rejects_invalid_options_before_daemon(self):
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

    def test_highlight_pixel_maps_pads_and_sends_command(self):
        self._save_state()
        args = argparse.Namespace(
            px=50.0, py=40.0, pw=100.0, ph=80.0,
            padding=6, grow_ms=500, hold_ms=1200, fade_ms=300)
        out = io.StringIO()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_pixel(args, self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(
            self.daemon_commands,
            ["highlight 204 144 216 176 500 1200 300"])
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

    def test_highlight_auto_starts_daemon_without_indicator_commands(self):
        calls = []
        started = {"value": False}

        def handler(sock, command, timeout=1.0):
            calls.append(command)
            if not started["value"]:
                raise ui.cursorctl_lib.CursorError("no socket")
            return "ok highlight"

        def mark_started(*args, **kwargs):
            started["value"] = True
            return object()

        self.send_cmd.side_effect = handler
        self.status.side_effect = mark_started
        out = io.StringIO()
        with mock.patch.object(ui, "run") as run_mock, \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_highlight_at(self._args(), self.session)
        self.assertEqual(rc, 0)
        run_mock.assert_not_called()
        self.assertEqual(self.status.call_count, 1)
        self.assertEqual(calls, [
            "highlight 94 194 66 46 500 1200 300",
            "highlight 94 194 66 46 500 1200 300",
        ])
        for command in calls:
            self.assertTrue(command.startswith("highlight "))
            self.assertFalse(command.startswith((
                "move", "click", "scroll", "drag", "show", "label")))

    def test_highlight_daemon_error_raises_without_status(self):
        self.send_cmd.side_effect = None
        self.send_cmd.return_value = "err highlight unavailable"
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("err highlight unavailable", str(cm.exception))
        self.status.assert_not_called()
        run_mock.assert_not_called()

    def test_highlight_autostart_failure_raises(self):
        self.send_cmd.side_effect = ui.cursorctl_lib.CursorError("gone")
        self.status.side_effect = ui.UIError("daemon failed to start")
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError) as cm:
                with contextlib.redirect_stdout(io.StringIO()):
                    ui.cmd_highlight_at(self._args(), self.session)
        self.assertIn("daemon failed to start", str(cm.exception))
        run_mock.assert_not_called()

    def test_cli_main_parses_highlight_at_and_reports_failure_exit(self):
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-at", "100", "200", "50", "30",
                     "--padding", "0", "--grow-ms", "450",
                     "--hold-ms", "1100", "--fade-ms", "250",
                     "--session", self.session]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rc = ui.main()
        self.assertEqual(rc, 0)
        self.assertIn(
            "highlight root=100,200,54,34 grow_ms=450 hold_ms=1100 "
            "fade_ms=250",
            out.getvalue())
        self.assertEqual(
            self.daemon_commands,
            ["highlight 100 200 54 34 450 1100 250"])

        self.send_cmd.side_effect = None
        self.send_cmd.return_value = "err highlight unavailable"
        err = io.StringIO()
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-at", "100", "200", "50", "30",
                     "--session", self.session]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            rc = ui.main()
        self.assertEqual(rc, 1)
        self.assertIn("err highlight unavailable", err.getvalue())

    def test_cli_main_parses_highlight_pixel(self):
        self._save_state()
        out = io.StringIO()
        with mock.patch.object(ui, "ensure_session_env"), \
                mock.patch.object(ui, "cursorctl", return_value=object()), \
                mock.patch.object(
                    sys, "argv",
                    ["ui.py", "highlight-pixel", "50", "40", "100", "80",
                     "--padding", "6", "--session", self.session]), \
                contextlib.redirect_stdout(out):
            rc = ui.main()
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.daemon_commands,
            ["highlight 204 144 216 176 500 1200 300"])
        self.assertIn(
            "highlight root=204,144,216,176 grow_ms=500 hold_ms=1200 "
            "fade_ms=300",
            out.getvalue())


if __name__ == "__main__":
    unittest.main()
