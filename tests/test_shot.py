import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import shot  # noqa: E402


class FakeSocketServer:
    def __init__(self, path, handler):
        self.path = Path(path)
        self.handler = handler
        self.commands = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._sock.bind(str(self.path))
        self._sock.listen(8)
        self._sock.settimeout(0.1)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                cmd = data.decode("utf-8", "replace").strip()
                if not cmd:
                    continue
                self.commands.append(cmd)
                try:
                    resp = self.handler(cmd)
                except Exception:
                    resp = b""
                if isinstance(resp, str):
                    resp = resp.encode("utf-8")
                try:
                    conn.sendall(resp)
                except OSError:
                    pass

    def stop(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(2)
        self.path.unlink(missing_ok=True)


def capture_response(width, height, stride, fmt, payload):
    header = (
        "ok capture width=%d height=%d stride=%d format=%d\n"
        % (width, height, stride, fmt)
    ).encode("ascii")
    return header + payload


def overlay_handler(cmd):
    if cmd == "state":
        return "state hidden=0 idle=0 x=0 y=0 idle_seconds=15.0\n"
    if cmd == "hide":
        return "ok hide\n"
    if cmd == "show":
        return "ok show\n"
    return "err unknown\n"


class ShotCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_xdg = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.stop()
        if self.old_xdg is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_xdg
        self.tmp.cleanup()

    def start_server(self, session, handler):
        path = shot.overlay_socket_path(session)
        server = FakeSocketServer(path, handler)
        server.start()
        self.servers.append(server)
        return server

    def test_daemon_capture_rgba_decodes_pixels_with_stride_padding(self):
        session = "rgba-session"
        payload = bytes([
            10, 20, 30, 255, 40, 50, 60, 255, 1, 2, 3, 4,
            70, 80, 90, 255, 100, 110, 120, 255, 5, 6, 7, 8,
        ])
        server = self.start_server(
            session,
            lambda cmd: capture_response(2, 2, 12, 16, payload),
        )
        im = shot.capture_workspace_daemon(session)
        self.assertEqual(server.commands, ["capture"])
        self.assertEqual(im.mode, "RGB")
        self.assertEqual(im.size, (2, 2))
        self.assertEqual(im.getpixel((0, 0)), (10, 20, 30))
        self.assertEqual(im.getpixel((1, 0)), (40, 50, 60))
        self.assertEqual(im.getpixel((0, 1)), (70, 80, 90))
        self.assertEqual(im.getpixel((1, 1)), (100, 110, 120))

    def test_daemon_capture_bgra_formats_decode_pixels(self):
        payload = bytes([30, 20, 10, 255, 60, 50, 40, 128])
        for fmt in (4, 5):
            with self.subTest(fmt=fmt):
                session = "bgra-session-%d" % fmt
                server = self.start_server(
                    session,
                    lambda cmd, fmt=fmt: capture_response(
                        2, 1, 8, fmt, payload
                    ),
                )
                im = shot.capture_workspace_daemon(session)
                self.assertEqual(server.commands, ["capture"])
                self.assertEqual(im.mode, "RGB")
                self.assertEqual(im.size, (2, 1))
                self.assertEqual(im.getpixel((0, 0)), (10, 20, 30))
                self.assertEqual(im.getpixel((1, 0)), (40, 50, 60))

    def test_daemon_error_response_raises(self):
        session = "error-session"
        server = self.start_server(
            session,
            lambda cmd: b"err capture KWin failed\n",
        )
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        self.assertEqual(server.commands, ["capture"])
        self.assertIn("KWin failed", str(ctx.exception))

    def test_daemon_missing_socket_raises(self):
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon("missing-session")
        self.assertIn("socket", str(ctx.exception).lower())

    def test_daemon_malformed_headers_raise(self):
        cases = {
            "missing-field": b"ok capture width=2 height=2 stride=8\n",
            "wrong-command": (
                b"ok desktop width=2 height=2 stride=8 format=16\n"
            ),
            "garbage": b"not a capture header\n",
            "bad-int": b"ok capture width=x height=2 stride=8 format=16\n",
        }
        for name, response in cases.items():
            with self.subTest(case=name):
                session = "bad-%s" % name
                self.start_server(session, lambda cmd, r=response: r)
                with self.assertRaises(shot.ShotError) as ctx:
                    shot.capture_workspace_daemon(session)
                self.assertIn("header", str(ctx.exception).lower())

    def test_daemon_short_payload_raises(self):
        session = "short-session"
        server = self.start_server(
            session,
            lambda cmd: capture_response(2, 2, 8, 16, b"\x00" * 10),
        )
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        self.assertEqual(server.commands, ["capture"])
        self.assertIn("short", str(ctx.exception).lower())

    def test_default_capture_uses_daemon_when_socket_exists(self):
        session = "default-daemon"
        payload = bytes([1, 2, 3, 255, 4, 5, 6, 255])
        self.start_server(
            session,
            lambda cmd: capture_response(2, 1, 8, 16, payload),
        )
        with mock.patch.object(
            shot, "capture_workspace_direct", side_effect=AssertionError()
        ):
            im = shot.capture_workspace(session)
        self.assertEqual(im.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(im.getpixel((1, 0)), (4, 5, 6))

    def test_missing_socket_falls_back_to_direct(self):
        session = "fallback-session"
        sentinel = Image.new("RGB", (1, 1), (7, 8, 9))
        calls = []

        def fake_direct(session=None, show_overlay=False):
            calls.append((session, show_overlay))
            return sentinel

        with mock.patch.object(
            shot, "capture_workspace_direct", side_effect=fake_direct
        ):
            result = shot.capture_workspace(session)
        self.assertIs(result, sentinel)
        self.assertEqual(calls, [(session, False)])

    def test_daemon_error_falls_back_to_direct(self):
        session = "error-fallback"
        self.start_server(session, lambda cmd: b"err capture boom\n")
        sentinel = Image.new("RGB", (1, 1), (2, 3, 4))
        calls = []

        def fake_direct(session=None, show_overlay=False):
            calls.append((session, show_overlay))
            return sentinel

        with mock.patch.object(
            shot, "capture_workspace_direct", side_effect=fake_direct
        ):
            result = shot.capture_workspace(session)
        self.assertIs(result, sentinel)
        self.assertEqual(calls, [(session, False)])

    def test_show_overlay_selects_direct_without_hiding_overlay(self):
        session = "show-overlay-session"
        server = self.start_server(session, overlay_handler)
        sentinel = Image.new("RGB", (1, 1), (9, 8, 7))
        raw_calls = []

        def fake_raw(show_overlay=False):
            raw_calls.append(show_overlay)
            return sentinel

        with mock.patch.object(
            shot, "_capture_workspace_raw", side_effect=fake_raw
        ):
            result = shot.capture_workspace(session, show_overlay=True)
        self.assertIs(result, sentinel)
        self.assertEqual(raw_calls, [True])
        self.assertEqual(server.commands, [])

    def test_direct_fallback_hides_visible_overlay_and_shows_it(self):
        session = "direct-fallback-session"
        server = self.start_server(session, overlay_handler)
        sentinel = Image.new("RGB", (1, 1), (5, 6, 7))
        raw_calls = []

        def fake_raw(show_overlay=False):
            raw_calls.append(show_overlay)
            return sentinel

        with mock.patch.object(
            shot, "_capture_workspace_raw", side_effect=fake_raw
        ):
            result = shot.capture_workspace_direct(session)
        self.assertIs(result, sentinel)
        self.assertEqual(raw_calls, [False])
        self.assertEqual(server.commands, ["state", "hide", "show"])


if __name__ == "__main__":
    unittest.main()
