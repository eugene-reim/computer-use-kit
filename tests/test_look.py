import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import look  # noqa: E402


class FakeOverlayServer:
    def __init__(self, path, hidden):
        self.path = path
        self.hidden = hidden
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
                if cmd == "state":
                    resp = (
                        "state hidden=%d idle=0 x=0 y=0 idle_seconds=15.0\n"
                        % self.hidden
                    )
                elif cmd == "hide":
                    self.hidden = 1
                    resp = "ok hide\n"
                elif cmd == "show":
                    self.hidden = 0
                    resp = "ok show\n"
                else:
                    resp = "err unknown\n"
                conn.sendall(resp.encode("utf-8"))

    def stop(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(2)
        self.path.unlink(missing_ok=True)


class OverlayHiddenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_xdg = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.session = "test-session"

    def tearDown(self):
        if self.old_xdg is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_xdg
        self.tmp.cleanup()

    def test_visible_overlay_is_hidden_then_shown(self):
        path = look.overlay_socket_path(self.session)
        server = FakeOverlayServer(path, hidden=0).start()
        try:
            with look.overlay_hidden(self.session):
                pass
        finally:
            server.stop()
        self.assertEqual(server.commands, ["state", "hide", "show"])

    def test_hidden_overlay_is_left_hidden(self):
        path = look.overlay_socket_path(self.session)
        server = FakeOverlayServer(path, hidden=1).start()
        try:
            with look.overlay_hidden(self.session):
                pass
        finally:
            server.stop()
        self.assertEqual(server.commands, ["state"])

    def test_missing_socket_is_noop(self):
        with look.overlay_hidden(self.session):
            entered = True
        self.assertTrue(entered)

    def test_broken_socket_path_does_not_break_capture(self):
        path = look.overlay_socket_path(self.session)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not a socket")
        with look.overlay_hidden(self.session):
            entered = True
        self.assertTrue(entered)

    def test_suppress_false_does_not_contact_socket(self):
        path = look.overlay_socket_path(self.session)
        server = FakeOverlayServer(path, hidden=0).start()
        try:
            with look.overlay_hidden(self.session, suppress=False):
                pass
        finally:
            server.stop()
        self.assertEqual(server.commands, [])


if __name__ == "__main__":
    unittest.main()
