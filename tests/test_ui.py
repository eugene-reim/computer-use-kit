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


if __name__ == "__main__":
    unittest.main()
