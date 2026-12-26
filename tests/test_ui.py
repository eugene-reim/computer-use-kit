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


class FakeResult:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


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


class UiScrollDragTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_work_dir = ui.WORK_DIR
        ui.WORK_DIR = Path(self.tmp.name)
        self.session = "test-session"
        self.sleep_patch = mock.patch.object(ui.time, "sleep")
        self.sleep_mock = self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)

    def tearDown(self):
        ui.WORK_DIR = self.old_work_dir
        self.tmp.cleanup()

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
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1:] == ["pos"]:
                return FakeResult("40 50\n")
            return FakeResult()

        return commands, fake_run

    @staticmethod
    def _seq(commands):
        return [(Path(c[0]).name, c[1:]) for c in commands]

    def test_scroll_rejects_zero_deltas(self):
        args = argparse.Namespace(x=100.0, y=200.0, dy=0.0, dx=0.0,
                                  no_shot=True, shot=False)
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError):
                ui.cmd_scroll_at(args, self.session)
        run_mock.assert_not_called()

    def test_scroll_rejects_zero_pixel_deltas(self):
        self._make_state()
        args = argparse.Namespace(px=10.0, py=20.0, dy=0.0, dx=0.0,
                                  no_shot=True, shot=False)
        with mock.patch.object(ui, "run") as run_mock:
            with self.assertRaises(ui.UIError):
                ui.cmd_scroll_pixel(args, self.session)
        run_mock.assert_not_called()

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
        seq = self._seq(commands)
        self.assertIn(("kwinpointer", ["move", "100", "200", "0"]), seq)
        self.assertIn(("kwinpointer", ["scroll", "-2", "-1"]), seq)
        text = out.getvalue()
        self.assertIn("scroll method=borrowed-pointer", text)
        self.assertIn("root=100,200", text)
        self.assertIn("dy=-2", text)
        self.assertIn("dx=-1", text)
        self.assertIn("pointer_restored=40,50", text)

    def test_borrowed_pointer_scroll_order_and_restore(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            saved, restored = ui.borrowed_pointer_scroll(
                self.session, 900, 500, 3, -1)
        self.assertEqual(saved, (40, 50))
        self.assertTrue(restored)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["pos"]),
            ("cursorctl.py", ["--session", self.session, "hide"]),
            ("kwinpointer", ["move", "900", "500", "0"]),
            ("kwinpointer", ["scroll", "3", "-1"]),
            ("kwinpointer", ["move", "40", "50", "0"]),
            ("cursorctl.py", ["--session", self.session, "move",
                              "900", "500", "0"]),
            ("cursorctl.py", ["--session", self.session, "click"]),
        ])

    def test_borrowed_pointer_scroll_failure_restores_pointer_and_overlay(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1] == "scroll":
                raise ui.UIError("scroll failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError):
                ui.borrowed_pointer_scroll(self.session, 900, 500, 2, 0)
        seq = self._seq(commands)
        self.assertEqual(seq[-3:], [
            ("kwinpointer", ["move", "40", "50", "0"]),
            ("cursorctl.py", ["--session", self.session, "move",
                              "900", "500", "0"]),
            ("cursorctl.py", ["--session", self.session, "click"]),
        ])
        self.assertIn(
            ("cursorctl.py", ["--session", self.session, "hide"]), seq)

    def test_restore_failure_still_reshows_overlay(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1:] == ["move", "40", "50", "0"]:
                raise ui.UIError("restore failed")
            return None

        commands, fake_run = self._fake_run(handler)
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            saved, restored = ui.borrowed_pointer_scroll(
                self.session, 900, 500, 2, 0)
        self.assertEqual(saved, (40, 50))
        self.assertFalse(restored)
        self.assertIn("pointer restore failed", err.getvalue())
        seq = self._seq(commands)
        self.assertEqual(seq[-2:], [
            ("cursorctl.py", ["--session", self.session, "move",
                              "900", "500", "0"]),
            ("cursorctl.py", ["--session", self.session, "click"]),
        ])

    def test_scroll_restore_failure_reports_failed_marker(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1:] == ["move", "40", "50", "0"]:
                return FakeResult(stderr="restore failed\n", returncode=1)
            return None

        args = argparse.Namespace(x=100.0, y=200.0, dy=2.0, dx=0.0,
                                  no_shot=True, shot=False)
        commands, fake_run = self._fake_run(handler)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = ui.cmd_scroll_at(args, self.session)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("scroll method=borrowed-pointer", text)
        self.assertIn("pointer_restore=failed target=40,50", text)
        self.assertNotIn("pointer_restored=", text)
        self.assertIn("pointer restore failed", err.getvalue())

    def test_borrowed_pointer_drag_order_and_endpoint(self):
        commands, fake_run = self._fake_run()
        with mock.patch.object(ui, "run", side_effect=fake_run):
            saved, restored = ui.borrowed_pointer_drag(
                self.session, 100, 120, 400, 420, 350)
        self.assertEqual(saved, (40, 50))
        self.assertTrue(restored)
        self.assertEqual(self._seq(commands), [
            ("kwinpointer", ["pos"]),
            ("cursorctl.py", ["--session", self.session, "hide"]),
            ("kwinpointer", ["drag", "100", "120", "400", "420", "350"]),
            ("kwinpointer", ["move", "40", "50", "0"]),
            ("cursorctl.py", ["--session", self.session, "move",
                              "400", "420", "0"]),
            ("cursorctl.py", ["--session", self.session, "click"]),
        ])

    def test_borrowed_pointer_drag_failure_restores_at_end(self):
        def handler(cmd_s):
            if Path(cmd_s[0]).name == "kwinpointer" and \
                    cmd_s[1] == "drag":
                raise ui.UIError("drag failed")
            return None

        commands, fake_run = self._fake_run(handler)
        with mock.patch.object(ui, "run", side_effect=fake_run):
            with self.assertRaises(ui.UIError):
                ui.borrowed_pointer_drag(
                    self.session, 100, 120, 400, 420, 350)
        seq = self._seq(commands)
        self.assertEqual(seq[-3:], [
            ("kwinpointer", ["move", "40", "50", "0"]),
            ("cursorctl.py", ["--session", self.session, "move",
                              "400", "420", "0"]),
            ("cursorctl.py", ["--session", self.session, "click"]),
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
        seq = self._seq(commands)
        self.assertIn(("kwinpointer", ["move", "130", "260", "0"]), seq)
        self.assertIn(("kwinpointer", ["scroll", "2", "0"]), seq)
        self.assertIn("root=130,260", out.getvalue())
        self.assertIn("pointer_restored=40,50", out.getvalue())

    def test_drag_pixel_maps_start_and_end(self):
        self._make_state(root_x=100, root_y=200, full_w=1000, full_h=800,
                         crop=(10, 20, 500, 400), view=(250, 200),
                         scale=0.5)
        args = argparse.Namespace(sx=10.0, sy=20.0, ex=50.0, ey=80.0,
                                  ms=420, no_shot=True, shot=False)
        commands, fake_run = self._fake_run()
        out = io.StringIO()
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            rc = ui.cmd_drag_pixel(args, self.session)
        self.assertEqual(rc, 0)
        seq = self._seq(commands)
        self.assertIn(
            ("kwinpointer", ["drag", "130", "260", "210", "380", "420"]),
            seq)
        self.assertFalse(any("changed" in c for c in commands))
        text = out.getvalue()
        self.assertIn("drag method=borrowed-pointer", text)
        self.assertIn("start=130,260", text)
        self.assertIn("end=210,380", text)
        self.assertIn("ms=420", text)
        self.assertIn("pointer_restored=40,50", text)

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
        text = out.getvalue()
        self.assertIn("scroll method=borrowed-pointer", text)
        self.assertIn("click-state=unchanged", text)
        self.assertEqual(ui.load_state(self.session), state)

    def test_drag_at_default_post_shot_uses_window_state(self):
        state = self._make_state(source="window", xid=0x123)
        args = argparse.Namespace(x1=10.0, y1=20.0, x2=30.0, y2=40.0,
                                  ms=300, no_shot=False, shot=False)
        commands, fake_run = self._fake_run()
        post = mock.Mock(return_value=state)
        with mock.patch.object(ui, "run", side_effect=fake_run), \
                mock.patch.object(ui, "active_xid", return_value=0x123), \
                mock.patch.object(ui, "post_shot", post), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ui.cmd_drag_at(args, self.session)
        self.assertEqual(rc, 0)
        self.assertIn(("kwinpointer", ["drag", "10", "20", "30", "40", "300"]),
                      self._seq(commands))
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
                        ui.borrowed_pointer_drag(
                            self.session, 10, 20, 30, 40, ms)
                run_mock.assert_not_called()

        for valid_ms in (0, 600000):
            with self.subTest(valid_ms=valid_ms):
                good = argparse.Namespace(
                    x1=10.0, y1=20.0, x2=30.0, y2=40.0,
                    ms=valid_ms, no_shot=True, shot=False)
                commands, fake_run = self._fake_run()
                with mock.patch.object(ui, "run", side_effect=fake_run), \
                        contextlib.redirect_stdout(io.StringIO()):
                    rc = ui.cmd_drag_at(good, self.session)
                self.assertEqual(rc, 0)
                self.assertIn(
                    ("kwinpointer", ["drag", "10", "20", "30", "40",
                                     str(valid_ms)]),
                    self._seq(commands))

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


if __name__ == "__main__":
    unittest.main()
