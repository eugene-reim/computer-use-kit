import argparse
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import cursorctl  # noqa: E402


REMOVED_COMMANDS = [
    ["move", "10", "20"],
    ["click"],
    ["click", "left"],
    ["clickat", "0x100", "1", "2"],
    ["scroll", "2"],
    ["drag-start"],
    ["drag-end"],
    ["drag-cancel"],
]


class CursorCtlCliTests(unittest.TestCase):
    def _run_main(self, argv):
        captured = {}

        def make_handler(name):
            def handler(args, session, agent, color, sock):
                captured[name] = (args, session, agent, color, sock)
                return 0
            return handler

        names = ("status", "show", "hide", "label", "quit")
        patches = [
            mock.patch.object(cursorctl, "ensure_session_env"),
            mock.patch.object(cursorctl, "lookup_agent", return_value="agent"),
            mock.patch.object(cursorctl, "lookup_title", return_value=""),
            mock.patch.object(sys, "argv", ["cursorctl.py"] + argv),
            mock.patch.dict(os.environ, {}, clear=True),
        ]
        for name in names:
            patches.append(mock.patch.object(
                cursorctl, "cmd_" + name, side_effect=make_handler(name)))
        for p in patches:
            p.start()
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                try:
                    rc = cursorctl.main()
                except SystemExit as exc:
                    rc = exc.code
        finally:
            for p in reversed(patches):
                p.stop()
        return rc, captured, err.getvalue()

    def test_cli_rejects_removed_indicator_commands(self):
        for argv in REMOVED_COMMANDS:
            with self.subTest(argv=argv):
                rc, captured, err = self._run_main(argv)
                self.assertNotEqual(rc, 0)
                self.assertIn("invalid choice", err)
                self.assertEqual(captured, {})

    def test_cli_lifecycle_commands_dispatch(self):
        cases = [
            (["status"], "status"),
            (["show"], "show"),
            (["hide"], "hide"),
            (["label", "my label"], "label"),
            (["quit"], "quit"),
        ]
        for argv, name in cases:
            with self.subTest(argv=argv):
                rc, captured, _ = self._run_main(
                    ["--session", "test-session"] + argv)
                self.assertEqual(rc, 0)
                self.assertIn(name, captured)
                args, session, _, _, _ = captured[name]
                self.assertEqual(session, "test-session")
                if name == "label":
                    self.assertEqual(args.text, "my label")

    def test_legacy_clickat_helpers_removed(self):
        for name in ("cmd_clickat", "x_root_origin", "XWindowAttributes",
                     "XWIN", "cmd_move", "cmd_click", "cmd_scroll",
                     "cmd_drag_start", "cmd_drag_end", "cmd_drag_cancel"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(cursorctl, name))

    def test_internal_socket_helpers_stay_available(self):
        for name in ("socket_path", "send_cmd", "ping", "ensure_daemon",
                     "CursorError"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(cursorctl, name))


class CursorCtlLifecycleTests(unittest.TestCase):
    sock = Path("/tmp/opencode/test.sock")

    def _invoke(self, fn, args, response="ok"):
        out = io.StringIO()
        with mock.patch.object(cursorctl, "ensure_for") as ensure, \
                mock.patch.object(cursorctl, "send_cmd") as send, \
                contextlib.redirect_stdout(out):
            send.return_value = response
            fn(args, "test-session", "agent", "#ff8c1a", self.sock)
        return ensure, send, out.getvalue()

    def test_show_sends_show(self):
        ensure, send, text = self._invoke(
            cursorctl.cmd_show, argparse.Namespace(), "ok show")
        ensure.assert_called_once()
        send.assert_called_once_with(self.sock, "show")
        self.assertEqual(text.strip(), "show ok")

    def test_hide_sends_hide(self):
        ensure, send, text = self._invoke(
            cursorctl.cmd_hide, argparse.Namespace(), "ok hide")
        ensure.assert_called_once()
        send.assert_called_once_with(self.sock, "hide")
        self.assertEqual(text.strip(), "hide ok")

    def test_label_sanitizes_text(self):
        _, send, text = self._invoke(
            cursorctl.cmd_label, argparse.Namespace(text="  my\nlabel  "),
            "ok label")
        send.assert_called_once_with(self.sock, "label my label")
        self.assertIn("label my label", text)

    def test_status_prints_lifecycle_state(self):
        args = argparse.Namespace(db_title="Session title")
        responses = [
            "ok state hidden=0 idle=1 idle_seconds=15 x=10 y=20",
            "label My Label",
            "agent Bob",
        ]
        out = io.StringIO()
        with mock.patch.object(cursorctl, "ensure_for") as ensure, \
                mock.patch.object(cursorctl, "send_cmd",
                                  side_effect=responses), \
                contextlib.redirect_stdout(out):
            cursorctl.cmd_status(
                args, "test-session", "agent", "#ff8c1a", self.sock)
        ensure.assert_called_once()
        text = out.getvalue()
        self.assertIn("session=test-session", text)
        self.assertIn("agent=Bob", text)
        self.assertIn("title=Session title", text)
        self.assertIn("label=My Label", text)
        self.assertIn("color=#ff8c1a", text)
        self.assertIn("socket=%s" % self.sock, text)
        self.assertIn("daemon=running", text)
        self.assertIn("hidden=0", text)
        self.assertIn("idle=1", text)
        self.assertIn("idle_seconds=15", text)
        self.assertIn("pos 10 20", text)

    def test_quit_when_daemon_stopped(self):
        out = io.StringIO()
        with mock.patch.object(cursorctl, "ping", return_value=False), \
                mock.patch.object(cursorctl, "send_cmd") as send, \
                contextlib.redirect_stdout(out):
            cursorctl.cmd_quit(
                argparse.Namespace(), "test-session", "agent", "#ff8c1a",
                self.sock)
        send.assert_not_called()
        self.assertEqual(out.getvalue().strip(), "daemon=stopped")

    def test_quit_running_daemon(self):
        out = io.StringIO()
        with mock.patch.object(cursorctl, "ping",
                               side_effect=[True, False]), \
                mock.patch.object(cursorctl, "send_cmd",
                                  return_value="ok") as send, \
                contextlib.redirect_stdout(out):
            cursorctl.cmd_quit(
                argparse.Namespace(), "test-session", "agent", "#ff8c1a",
                self.sock)
        send.assert_called_once_with(self.sock, "quit")
        self.assertEqual(out.getvalue().strip(), "quit ok")


if __name__ == "__main__":
    unittest.main()
