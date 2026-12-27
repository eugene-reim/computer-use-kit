import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import cursorctl  # noqa: E402


class CursorCtlCommandTests(unittest.TestCase):
    def _invoke(self, fn, args, response="ok"):
        out = io.StringIO()
        with mock.patch.object(cursorctl, "ensure_for") as ensure, \
                mock.patch.object(cursorctl, "send_cmd",
                                  return_value=response) as send, \
                contextlib.redirect_stdout(out):
            fn(args, "test-session", "agent", "#ff8c1a",
               Path("/tmp/opencode/test.sock"))
        return ensure, send, out.getvalue()

    def test_click_no_arg_sends_legacy_click(self):
        args = argparse.Namespace(kind=None)
        _, send, text = self._invoke(cursorctl.cmd_click, args, "ok click")
        send.assert_called_once_with(Path("/tmp/opencode/test.sock"), "click")
        self.assertEqual(text.strip(), "click")

    def test_click_explicit_kinds(self):
        for kind in ("left", "right", "middle"):
            with self.subTest(kind=kind):
                args = argparse.Namespace(kind=kind)
                _, send, text = self._invoke(
                    cursorctl.cmd_click, args, "ok click")
                send.assert_called_once_with(
                    Path("/tmp/opencode/test.sock"), "click " + kind)
                self.assertIn("click " + kind, text)

    def test_click_error_response_raises(self):
        args = argparse.Namespace(kind="right")
        with mock.patch.object(cursorctl, "ensure_for"), \
                mock.patch.object(cursorctl, "send_cmd",
                                  return_value="err bad"):
            with self.assertRaises(cursorctl.CursorError):
                cursorctl.cmd_click(
                    args, "s", "a", "#fff", Path("/tmp/opencode/x.sock"))

    def test_scroll_defaults_dx_zero_and_formats_numbers(self):
        _, send, _ = self._invoke(
            cursorctl.cmd_scroll,
            argparse.Namespace(dy=2.0, dx=0.0), "ok scroll")
        send.assert_called_once_with(
            Path("/tmp/opencode/test.sock"), "scroll 2 0")

    def test_scroll_fractional_and_negative_deltas(self):
        _, send, _ = self._invoke(
            cursorctl.cmd_scroll,
            argparse.Namespace(dy=-1.5, dx=2.25), "ok scroll")
        send.assert_called_once_with(
            Path("/tmp/opencode/test.sock"), "scroll -1.5 2.25")

    def test_scroll_rejects_zero_and_nonfinite(self):
        for dy, dx in ((0.0, 0.0), (float("nan"), 0.0),
                       (0.0, float("inf"))):
            with self.subTest(dy=dy, dx=dx):
                with mock.patch.object(cursorctl, "ensure_for"), \
                        mock.patch.object(cursorctl, "send_cmd") as send:
                    with self.assertRaises(cursorctl.CursorError):
                        cursorctl.cmd_scroll(
                            argparse.Namespace(dy=dy, dx=dx),
                            "s", "a", "#fff", Path("/tmp/opencode/x.sock"))
                    send.assert_not_called()

    def test_drag_commands(self):
        _, send, text = self._invoke(
            cursorctl.cmd_drag_start, argparse.Namespace(), "ok drag-start")
        send.assert_called_once_with(
            Path("/tmp/opencode/test.sock"), "drag-start")
        self.assertIn("drag-start", text)
        _, send, text = self._invoke(
            cursorctl.cmd_drag_end, argparse.Namespace(), "ok drag-end")
        send.assert_called_once_with(
            Path("/tmp/opencode/test.sock"), "drag-end")
        self.assertIn("drag-end", text)
        _, send, text = self._invoke(
            cursorctl.cmd_drag_cancel, argparse.Namespace(),
            "ok drag-cancel")
        send.assert_called_once_with(
            Path("/tmp/opencode/test.sock"), "drag-cancel")
        self.assertIn("drag-cancel", text)


class CursorCtlParserTests(unittest.TestCase):
    def _main_capture(self, argv):
        captured = {}

        def make_handler(name):
            def handler(args, session, agent, color, sock):
                captured[name] = args
                return 0
            return handler

        handlers = {
            "cmd_click": make_handler("click"),
            "cmd_scroll": make_handler("scroll"),
            "cmd_drag_start": make_handler("drag-start"),
            "cmd_drag_end": make_handler("drag-end"),
            "cmd_drag_cancel": make_handler("drag-cancel"),
        }
        patches = [
            mock.patch.object(cursorctl, "ensure_session_env"),
            mock.patch.object(cursorctl, "lookup_agent", return_value="agent"),
            mock.patch.object(cursorctl, "lookup_title", return_value=""),
            mock.patch.object(sys, "argv", ["cursorctl.py"] + argv),
        ]
        for name, fn in handlers.items():
            patches.append(mock.patch.object(cursorctl, name, side_effect=fn))
        for p in patches:
            p.start()
        try:
            rc = cursorctl.main()
        finally:
            for p in reversed(patches):
                p.stop()
        return rc, captured

    def test_parser_click_default_and_kind(self):
        rc, captured = self._main_capture(["click"])
        self.assertEqual(rc, 0)
        self.assertIsNone(captured["click"].kind)
        rc, captured = self._main_capture(["click", "right"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["click"].kind, "right")

    def test_parser_scroll_default_dx_and_both(self):
        rc, captured = self._main_capture(["scroll", "3"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["scroll"].dy, 3.0)
        self.assertEqual(captured["scroll"].dx, 0.0)
        rc, captured = self._main_capture(["scroll", "-2", "4"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["scroll"].dy, -2.0)
        self.assertEqual(captured["scroll"].dx, 4.0)

    def test_parser_drag_commands(self):
        rc, captured = self._main_capture(["drag-start"])
        self.assertEqual(rc, 0)
        self.assertIn("drag-start", captured)
        rc, captured = self._main_capture(["drag-end"])
        self.assertEqual(rc, 0)
        self.assertIn("drag-end", captured)
        rc, captured = self._main_capture(["drag-cancel"])
        self.assertEqual(rc, 0)
        self.assertIn("drag-cancel", captured)


if __name__ == "__main__":
    unittest.main()
