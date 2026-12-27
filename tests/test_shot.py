import contextlib
import hashlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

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
                chunks = resp if isinstance(resp, (list, tuple)) else [resp]
                try:
                    for chunk in chunks:
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8")
                        conn.sendall(chunk)
                        if len(chunks) > 1:
                            time.sleep(0.01)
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

    def test_daemon_capture_header_split_across_recv_calls(self):
        session = "split-header-session"
        payload = bytes([1, 2, 3, 255, 4, 5, 6, 255])
        response = [
            b"ok cap",
            b"ture width=2 ",
            b"height=1 stride=8 format=16\n",
            payload[:3],
            payload[3:],
        ]
        server = self.start_server(session, lambda cmd: response)
        im = shot.capture_workspace_daemon(session)
        self.assertEqual(server.commands, ["capture"])
        self.assertEqual(im.size, (2, 1))
        self.assertEqual(im.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(im.getpixel((1, 0)), (4, 5, 6))

    def test_daemon_oversized_header_raises(self):
        session = "oversized-header-session"
        response = b"ok capture " + b"x" * 5000 + b"\n"
        self.start_server(session, lambda cmd: response)
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        self.assertIn("too long", str(ctx.exception).lower())

    def test_daemon_unsupported_format_raises_before_payload(self):
        session = "unsupported-format-session"
        header = (
            b"ok capture width=2 height=1 stride=8 format=99\n"
        )
        self.start_server(session, lambda cmd: header)
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        self.assertIn("unsupported capture format 99", str(ctx.exception))

    def test_daemon_rejects_out_of_bounds_metadata(self):
        cases = {
            "width-too-large": (
                b"ok capture width=16385 height=1 stride=65540 format=16\n",
                "bad width",
            ),
            "height-too-large": (
                b"ok capture width=1 height=16385 stride=4 format=16\n",
                "bad height",
            ),
            "stride-too-large": (
                b"ok capture width=1 height=1 stride=65537 format=16\n",
                "bad stride",
            ),
            "stride-too-small": (
                b"ok capture width=2 height=1 stride=4 format=16\n",
                "bad stride",
            ),
            "payload-too-large": (
                b"ok capture width=16384 height=16384 stride=65536 "
                b"format=16\n",
                "too large",
            ),
        }
        for name, (response, needle) in cases.items():
            with self.subTest(case=name):
                session = "bounds-%s" % name
                self.start_server(session, lambda cmd, r=response: r)
                with self.assertRaises(shot.ShotError) as ctx:
                    shot.capture_workspace_daemon(session)
                self.assertIn(needle, str(ctx.exception).lower())

    def test_daemon_payload_boundary_is_not_rejected_as_too_large(self):
        session = "payload-boundary"
        header = (
            b"ok capture width=16384 height=8192 stride=65536 format=16\n"
        )
        self.start_server(session, lambda cmd: header)
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        self.assertIn("short", str(ctx.exception).lower())
        self.assertNotIn("too large", str(ctx.exception).lower())

    def test_daemon_oversized_header_without_newline_rejected_promptly(self):
        session = "oversized-no-newline"
        path = shot.overlay_socket_path(session)
        path.parent.mkdir(parents=True, exist_ok=True)
        release = threading.Event()
        ready = threading.Event()
        errors = []

        def serve():
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                srv.bind(str(path))
                srv.listen(1)
                ready.set()
                conn, _ = srv.accept()
                with conn:
                    conn.recv(4096)
                    conn.sendall(b"ok capture " + b"x" * 4097)
                    release.wait(2.0)
            except OSError as exc:
                errors.append(exc)
            finally:
                srv.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.assertTrue(ready.wait(2.0))
        start = time.monotonic()
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
        elapsed = time.monotonic() - start
        release.set()
        thread.join(2.0)
        path.unlink(missing_ok=True)
        self.assertFalse(errors, errors)
        self.assertIn("too long", str(ctx.exception).lower())
        self.assertLess(elapsed, 1.0)

    def test_daemon_short_payload_with_split_chunks_raises(self):
        session = "short-split-session"
        response = [
            b"ok capture width=2 height=1 stride=8 format=16\n",
            b"\x00" * 3,
            b"\x00" * 4,
        ]
        self.start_server(session, lambda cmd: response)
        with self.assertRaises(shot.ShotError) as ctx:
            shot.capture_workspace_daemon(session)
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


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, seconds)


def run_main(args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        shot.main(args)
    return buf.getvalue()


class ShotRegionHelperTests(unittest.TestCase):
    def test_limit_boxes_merges_more_than_limit_boxes(self):
        boxes = [
            [0, 0, 10, 10],
            [50, 0, 60, 10],
            [100, 0, 110, 10],
            [0, 100, 10, 110],
        ]
        limited = shot._limit_boxes(boxes, 2, gap=1)
        self.assertEqual(limited, [[0, 0, 110, 10], [0, 100, 10, 110]])

    def test_changed_boxes_handles_many_separated_runs(self):
        size = (480, 12)
        prev = Image.new("RGB", size, (0, 0, 0))
        cur = prev.copy()
        draw = ImageDraw.Draw(cur)
        expected = []
        for index in range(30):
            x = index * 16
            draw.rectangle((x, 0, x + 3, 11), fill=(255, 255, 255))
            expected.append([x, 0, x + 4, 12])
        boxes = shot._changed_boxes(prev, cur, shot.REGION_GAP)
        self.assertEqual(boxes, expected)

    def test_changed_boxes_dense_vertical_stripes_avoids_quadratic_scan(self):
        stripes = 200
        spacing = 11
        height = 15
        size = (stripes * spacing, height)
        prev = Image.new("RGB", size, (0, 0, 0))
        cur = prev.copy()
        draw = ImageDraw.Draw(cur)
        expected = []
        for index in range(stripes):
            x = index * spacing
            draw.rectangle((x, 0, x + 1, height - 1),
                           fill=(255, 255, 255))
            expected.append([x, 0, x + 2, height])
        calls = 0
        original = shot._boxes_close

        def counting(first, second, gap):
            nonlocal calls
            calls += 1
            return original(first, second, gap)

        with mock.patch.object(shot, "_boxes_close", side_effect=counting):
            boxes = shot._changed_boxes(prev, cur, shot.REGION_GAP)
        self.assertEqual(boxes, expected)
        self.assertLess(calls, 100000)


class ShotCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.old_xdg = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.out_dir = self.tmp_path / "out"
        self.state_dir = self.tmp_path / "state"
        self.out_dir.mkdir()
        self.state_dir.mkdir()
        self.patches = [
            mock.patch.object(shot, "OUT_DIR", self.out_dir),
            mock.patch.object(shot, "STATE_DIR", self.state_dir),
            mock.patch.object(shot, "ensure_session_env"),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        if self.old_xdg is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_xdg
        self.tmp.cleanup()

    def _stub_socket(self, session):
        path = shot.overlay_socket_path(session)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stub")
        return path

    def test_desktop_json_output(self):
        img = Image.new("RGB", (100, 50), (12, 34, 56))
        calls = []

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            calls.append((session, show_overlay, settle))
            return img

        out = self.out_dir / "desktop.jpg"
        with mock.patch.object(shot, "capture_workspace", side_effect=fake_capture):
            text = run_main([
                "desktop", "--session", "s1", "--out", str(out),
                "--max-width", "50", "--json", "--settle", "0.25",
            ])
        self.assertEqual(calls, [("s1", False, 0.25)])
        data = json.loads(text)
        self.assertEqual(data["path"], str(out))
        self.assertEqual(data["root_x"], 0)
        self.assertEqual(data["root_y"], 0)
        self.assertEqual(data["full_w"], 100)
        self.assertEqual(data["full_h"], 50)
        self.assertEqual(data["crop_x"], 0)
        self.assertEqual(data["crop_y"], 0)
        self.assertEqual(data["crop_w"], 100)
        self.assertEqual(data["crop_h"], 50)
        self.assertEqual(data["view_w"], 50)
        self.assertEqual(data["view_h"], 25)
        self.assertAlmostEqual(data["scale"], 0.5)
        self.assertEqual(
            data["mapping"],
            "root_x+crop_x+px/scale,root_y+crop_y+py/scale",
        )
        self.assertEqual(data["source"], "desktop")
        self.assertIsNone(data["xid"])
        self.assertIs(data["overlay_included"], False)
        self.assertTrue(out.is_file())
        self.assertEqual(Image.open(out).size, (50, 25))

    def test_desktop_default_metadata_byte_compatible(self):
        img = Image.new("RGB", (100, 50), (1, 2, 3))
        out = self.out_dir / "desktop.jpg"
        with mock.patch.object(shot, "capture_workspace", return_value=img):
            text = run_main([
                "desktop", "--out", str(out), "--max-width", "50",
            ])
        expected = (
            "path=%s root=(0,0) full=100x50 crop=(0,0,100,50) "
            "view=50x25 scale=0.500000 "
            "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale\n"
            % out
        )
        self.assertEqual(text, expected)

    def test_desktop_show_overlay_json_flag(self):
        img = Image.new("RGB", (10, 10), (4, 5, 6))
        calls = []

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            calls.append(show_overlay)
            return img

        out = self.out_dir / "overlay.jpg"
        with mock.patch.object(shot, "capture_workspace", side_effect=fake_capture):
            text = run_main([
                "desktop", "--show-overlay", "--json", "--out", str(out),
            ])
        self.assertEqual(calls, [True])
        self.assertIs(json.loads(text)["overlay_included"], True)

    def test_window_json_output(self):
        img = Image.new("RGB", (25, 20), (7, 8, 9))
        out = self.out_dir / "window.jpg"
        calls = []

        def fake_window(xid, out_path, max_width, crop=None, png=False):
            calls.append((xid, max_width, crop, png))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(out_path, "JPEG")
            return (
                200, 100, 10, 20, crop or (0, 0, 200, 100),
                25, 20, 25.0 / (crop[2] if crop else 200),
            )

        with mock.patch.object(shot, "capture_window", side_effect=fake_window):
            text = run_main([
                "window", "0x123", "--crop", "5,6,100,50",
                "--max-width", "50", "--json", "--out", str(out),
            ])
        self.assertEqual(calls, [(0x123, 50, (5, 6, 100, 50), False)])
        data = json.loads(text)
        self.assertEqual(data["path"], str(out))
        self.assertEqual(data["root_x"], 10)
        self.assertEqual(data["root_y"], 20)
        self.assertEqual(data["full_w"], 200)
        self.assertEqual(data["full_h"], 100)
        self.assertEqual(data["crop_x"], 5)
        self.assertEqual(data["crop_y"], 6)
        self.assertEqual(data["crop_w"], 100)
        self.assertEqual(data["crop_h"], 50)
        self.assertEqual(data["view_w"], 25)
        self.assertEqual(data["view_h"], 20)
        self.assertAlmostEqual(data["scale"], 0.25)
        self.assertEqual(data["source"], "window")
        self.assertEqual(data["xid"], 0x123)
        self.assertIs(data["overlay_included"], False)

    def test_window_default_metadata_byte_compatible(self):
        img = Image.new("RGB", (25, 20), (7, 8, 9))
        out = self.out_dir / "window.jpg"

        def fake_window(xid, out_path, max_width, crop=None, png=False):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(out_path, "JPEG")
            return (200, 100, 10, 20, (5, 6, 100, 50), 25, 20, 0.25)

        with mock.patch.object(shot, "capture_window", side_effect=fake_window):
            text = run_main([
                "window", "0x123", "--crop", "5,6,100,50",
                "--max-width", "50", "--out", str(out),
            ])
        expected = (
            "path=%s root=(10,20) full=200x100 crop=(5,6,100,50) "
            "view=25x20 scale=0.250000 "
            "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale\n"
            % out
        )
        self.assertEqual(text, expected)

    def test_changed_desktop_default_metadata_and_changed_lines(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = a.copy()
        b.putpixel((40, 40), (255, 255, 255))
        state = {"im": a}

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            return state["im"]

        out1 = self.out_dir / "one.jpg"
        out2 = self.out_dir / "two.jpg"
        out3 = self.out_dir / "three.jpg"
        with mock.patch.object(shot, "capture_workspace", side_effect=fake_capture):
            first = run_main(["changed", "desktop", "--out", str(out1)])
            same = run_main(["changed", "desktop", "--out", str(out2)])
            state["im"] = b
            diff = run_main(["changed", "desktop", "--out", str(out3)])

        expected_first = (
            "path=%s root=(0,0) full=100x100 crop=(0,0,100,100) "
            "view=100x100 scale=1.000000 "
            "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale\n"
            "changed=first\n"
            % out1
        )
        self.assertEqual(first, expected_first)
        self.assertEqual(
            same,
            "changed=no path= root=(0,0) full=100x100\n",
        )
        expected_diff = (
            "path=%s root=(0,0) full=100x100 crop=(22,22,37,37) "
            "view=37x37 scale=1.000000 "
            "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale\n"
            "changed=yes bbox=(22,22,37,37)\n"
            % out3
        )
        self.assertEqual(diff, expected_diff)

    def test_changed_desktop_json_output(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = a.copy()
        b.putpixel((40, 40), (255, 255, 255))
        state = {"im": a}

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            return state["im"]

        out1 = self.out_dir / "one.jpg"
        out2 = self.out_dir / "two.jpg"
        out3 = self.out_dir / "three.jpg"
        with mock.patch.object(shot, "capture_workspace", side_effect=fake_capture):
            first = json.loads(run_main([
                "changed", "desktop", "--out", str(out1), "--json",
            ]))
            same = json.loads(run_main([
                "changed", "desktop", "--out", str(out2), "--json",
            ]))
            state["im"] = b
            diff = json.loads(run_main([
                "changed", "desktop", "--out", str(out3), "--json",
            ]))

        self.assertIs(first["changed"], True)
        self.assertIsNone(first["bbox"])
        self.assertIs(first["timeout"], False)
        self.assertEqual(first["path"], str(out1))
        self.assertEqual(first["source"], "desktop")
        self.assertIsNone(first["xid"])
        self.assertIs(first["overlay_included"], False)
        self.assertNotIn("regions", first)

        self.assertIs(same["changed"], False)
        self.assertIsNone(same["bbox"])
        self.assertIs(same["timeout"], False)
        self.assertEqual(same["path"], "")
        self.assertEqual(same["full_w"], 100)
        self.assertEqual(same["full_h"], 100)
        self.assertEqual(same["crop_w"], 0)
        self.assertEqual(same["view_w"], 0)

        self.assertIs(diff["changed"], True)
        self.assertEqual(diff["bbox"], [22, 22, 37, 37])
        self.assertIs(diff["timeout"], False)
        self.assertEqual(diff["path"], str(out3))
        self.assertEqual(diff["crop_x"], 22)
        self.assertEqual(diff["crop_y"], 22)
        self.assertEqual(diff["crop_w"], 37)
        self.assertEqual(diff["crop_h"], 37)
        self.assertIs(diff["overlay_included"], False)

    def test_changed_window_json_output(self):
        img = Image.new("RGB", (100, 80), (3, 4, 5))
        out = self.out_dir / "win.jpg"
        with mock.patch.object(
            shot, "_capture_window_image",
            return_value=(img, 100, 80, 15, 25),
        ):
            data = json.loads(run_main([
                "changed", "0x123", "--json", "--out", str(out),
            ]))
        self.assertIs(data["changed"], True)
        self.assertIsNone(data["bbox"])
        self.assertEqual(data["root_x"], 15)
        self.assertEqual(data["root_y"], 25)
        self.assertEqual(data["full_w"], 100)
        self.assertEqual(data["full_h"], 80)
        self.assertEqual(data["source"], "window")
        self.assertEqual(data["xid"], 0x123)
        self.assertIs(data["overlay_included"], False)

    def test_settle_stops_on_two_identical_frames(self):
        session = "settle-two"
        self._stub_socket(session)
        frames = [
            Image.new("RGB", (2, 1), (1, 2, 3)),
            Image.new("RGB", (2, 1), (1, 2, 3)),
        ]
        calls = []

        def fake_daemon(session_id=None):
            calls.append(session_id)
            return frames[len(calls) - 1]

        clock = FakeClock()
        with mock.patch.object(shot, "capture_workspace_daemon",
                               side_effect=fake_daemon), \
                mock.patch.object(shot, "time", clock):
            result = shot.capture_workspace(session, settle=1.0)
        self.assertEqual(calls, [session, session])
        self.assertIs(result, frames[1])

    def test_settle_timeout_uses_last_frame(self):
        session = "settle-timeout"
        self._stub_socket(session)
        frames = [
            Image.new("RGB", (2, 1), (i, 0, 0)) for i in range(20)
        ]
        calls = []

        def fake_daemon(session_id=None):
            calls.append(session_id)
            return frames[len(calls) - 1]

        clock = FakeClock()
        with mock.patch.object(shot, "capture_workspace_daemon",
                               side_effect=fake_daemon), \
                mock.patch.object(shot, "time", clock):
            result = shot.capture_workspace(session, settle=0.05)
        self.assertGreaterEqual(len(calls), 2)
        self.assertIs(result, frames[len(calls) - 1])

    def _seed_desktop_baseline(self, image):
        state = {"im": image}

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            return state["im"]

        out = self.out_dir / "baseline.jpg"
        with mock.patch.object(shot, "capture_workspace", side_effect=fake_capture):
            run_main(["changed", "desktop", "--out", str(out)])
        return state

    def test_changed_baseline_namespaced_under_marker_and_real_default(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        session = "S 1"
        real_state = self.state_dir / "desktop.png"
        suffix = "-" + hashlib.sha256(
            ("S 1\0virtual:vid").encode("utf-8")).hexdigest()[:8]
        virtual_state = self.state_dir / ("desktop%s.png" % suffix)
        out1 = self.out_dir / "real.jpg"
        out2 = self.out_dir / "virtual.jpg"
        out3 = self.out_dir / "real2.jpg"

        with mock.patch.dict(
                os.environ, {"OPENCODE_SESSION_ID": session}, clear=True):
            with mock.patch.object(
                    shot, "capture_workspace", return_value=a):
                first = run_main(["changed", "desktop", "--out", str(out1)])
        self.assertIn("changed=first", first)
        self.assertTrue(real_state.is_file())
        self.assertFalse(virtual_state.exists())

        with mock.patch.dict(
                os.environ,
                {"OPENCODE_SESSION_ID": session,
                 "COMPUTER_USE_VIRTUAL_SESSION": "vid"},
                clear=True):
            with mock.patch.object(
                    shot, "capture_workspace", return_value=a):
                virtual_first = run_main([
                    "changed", "desktop", "--out", str(out2)])
        self.assertIn("changed=first", virtual_first)
        self.assertTrue(virtual_state.is_file())

        with mock.patch.dict(
                os.environ, {"OPENCODE_SESSION_ID": session}, clear=True):
            with mock.patch.object(
                    shot, "capture_workspace", return_value=a):
                real_again = run_main(["changed", "desktop", "--out", str(out3)])
        self.assertIn("changed=no", real_again)
        self.assertEqual(real_state, self.state_dir / "desktop.png")

    def test_changed_window_baseline_namespaced_under_marker(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        session = "S 1"
        suffix = "-" + hashlib.sha256(
            ("S 1\0virtual:vid").encode("utf-8")).hexdigest()[:8]
        real_state = self.state_dir / "win-123.png"
        virtual_state = self.state_dir / ("win-123%s.png" % suffix)
        out1 = self.out_dir / "win-real.jpg"
        out2 = self.out_dir / "win-virtual.jpg"

        with mock.patch.dict(
                os.environ, {"OPENCODE_SESSION_ID": session}, clear=True):
            with mock.patch.object(
                    shot, "_capture_window_image",
                    return_value=(a, 100, 100, 0, 0)):
                real_first = run_main([
                    "changed", "0x123", "--out", str(out1)])
        self.assertIn("changed=first", real_first)
        self.assertTrue(real_state.is_file())

        with mock.patch.dict(
                os.environ,
                {"OPENCODE_SESSION_ID": session,
                 "COMPUTER_USE_VIRTUAL_SESSION": "vid"},
                clear=True):
            with mock.patch.object(
                    shot, "_capture_window_image",
                    return_value=(a, 100, 100, 0, 0)):
                virtual_first = run_main([
                    "changed", "0x123", "--out", str(out2)])
        self.assertIn("changed=first", virtual_first)
        self.assertTrue(virtual_state.is_file())

    def test_wait_change_timeout_marks_timeout(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        state = self._seed_desktop_baseline(a)
        calls = []

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            calls.append(settle)
            return state["im"]

        clock = FakeClock()
        out = self.out_dir / "timeout.jpg"
        with mock.patch.object(shot, "capture_workspace",
                               side_effect=fake_capture), \
                mock.patch.object(shot, "time", clock):
            text = run_main([
                "changed", "desktop", "--wait-change", "0.05",
                "--out", str(out),
            ])
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(
            text,
            "changed=no path= root=(0,0) full=100x100 timeout=1\n",
        )

    def test_wait_change_json_timeout(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        state = self._seed_desktop_baseline(a)
        clock = FakeClock()
        out = self.out_dir / "timeout.jpg"
        with mock.patch.object(shot, "capture_workspace",
                               return_value=state["im"]), \
                mock.patch.object(shot, "time", clock):
            data = json.loads(run_main([
                "changed", "desktop", "--wait-change", "0.05",
                "--json", "--out", str(out),
            ]))
        self.assertIs(data["changed"], False)
        self.assertIs(data["timeout"], True)
        self.assertIsNone(data["bbox"])
        self.assertEqual(data["path"], "")

    def test_wait_change_detects_change_and_updates_baseline(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = a.copy()
        b.putpixel((40, 40), (255, 255, 255))
        self._seed_desktop_baseline(a)
        frames = [a, b]
        calls = []

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            calls.append(settle)
            return frames[min(len(calls) - 1, len(frames) - 1)]

        clock = FakeClock()
        out = self.out_dir / "changed.jpg"
        with mock.patch.object(shot, "capture_workspace",
                               side_effect=fake_capture), \
                mock.patch.object(shot, "time", clock):
            text = run_main([
                "changed", "desktop", "--wait-change", "1.0",
                "--out", str(out),
            ])
        self.assertEqual(len(calls), 2)
        lines = text.strip().splitlines()
        self.assertEqual(lines[1], "changed=yes bbox=(22,22,37,37)")
        saved = Image.open(shot.STATE_DIR / "desktop.png").convert("RGB")
        self.assertEqual(saved.getpixel((40, 40)), (255, 255, 255))

    def test_changed_large_diff_keeps_full_view_fallback(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = Image.new("RGB", (100, 100), (255, 255, 255))
        self._seed_desktop_baseline(a)
        out = self.out_dir / "large.jpg"
        with mock.patch.object(shot, "capture_workspace", return_value=b):
            text = run_main(["changed", "desktop", "--out", str(out)])
        lines = text.strip().splitlines()
        self.assertEqual(
            lines[1], "changed=large bbox=(0,0,100,100)")
        self.assertIn("crop=(0,0,100,100)", lines[0])
        self.assertEqual(Image.open(out).size, (100, 100))

    def test_regions_splits_two_separated_rectangles(self):
        a = Image.new("RGB", (200, 120), (0, 0, 0))
        b = a.copy()
        draw = ImageDraw.Draw(b)
        draw.rectangle((20, 20, 39, 39), fill=(255, 255, 255))
        draw.rectangle((140, 80, 169, 109), fill=(255, 255, 255))
        self._seed_desktop_baseline(a)
        out = self.out_dir / "regions.jpg"
        with mock.patch.object(shot, "capture_workspace", return_value=b):
            data = json.loads(run_main([
                "changed", "desktop", "--regions", "2", "--out", str(out),
            ]))
        self.assertIs(data["changed"], True)
        self.assertIs(data["timeout"], False)
        self.assertEqual(data["source"], "desktop")
        self.assertIs(data["overlay_included"], False)
        regions = data["regions"]
        self.assertEqual(len(regions), 2)
        expected_keys = {
            "path", "bbox", "root_x", "root_y", "full_w", "full_h",
            "crop_x", "crop_y", "crop_w", "crop_h", "view_w", "view_h",
            "scale", "mapping",
        }
        for entry in regions:
            self.assertEqual(set(entry), expected_keys)
            self.assertTrue(Path(entry["path"]).is_file())
            self.assertEqual(entry["root_x"], 0)
            self.assertEqual(entry["root_y"], 0)
            self.assertEqual(entry["full_w"], 200)
            self.assertEqual(entry["full_h"], 120)
            self.assertEqual(entry["scale"], 1.0)
            self.assertEqual(entry["view_w"], entry["crop_w"])
            self.assertEqual(entry["view_h"], entry["crop_h"])
            self.assertEqual(
                entry["mapping"],
                "root_x+crop_x+px/scale,root_y+crop_y+py/scale",
            )
        # Sorted by area, largest first.
        self.assertEqual(regions[0]["crop_w"], 66)
        self.assertEqual(regions[0]["crop_h"], 58)
        self.assertEqual(regions[0]["bbox"], [122, 62, 66, 58])
        self.assertEqual(regions[1]["crop_w"], 56)
        self.assertEqual(regions[1]["crop_h"], 56)
        self.assertEqual(regions[1]["bbox"], [2, 2, 56, 56])
        self.assertNotEqual(regions[0]["path"], regions[1]["path"])
        self.assertEqual(data["path"], regions[0]["path"])
        self.assertEqual(data["bbox"], regions[0]["bbox"])
        self.assertEqual(data["crop_x"], 122)
        self.assertEqual(data["crop_y"], 62)
        self.assertEqual(data["crop_w"], 66)
        self.assertEqual(data["crop_h"], 58)

    def test_regions_merges_nearby_rectangles_to_single(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = a.copy()
        draw = ImageDraw.Draw(b)
        draw.rectangle((20, 20, 25, 25), fill=(255, 255, 255))
        draw.rectangle((20, 30, 25, 35), fill=(255, 255, 255))
        self._seed_desktop_baseline(a)
        out = self.out_dir / "near.jpg"
        with mock.patch.object(shot, "capture_workspace", return_value=b):
            data = json.loads(run_main([
                "changed", "desktop", "--regions", "2", "--out", str(out),
            ]))
        self.assertEqual(len(data["regions"]), 1)
        self.assertEqual(data["regions"][0]["path"], str(out))
        self.assertEqual(data["path"], str(out))
        self.assertTrue(out.is_file())
        self.assertEqual(data["bbox"], [2, 2, 42, 52])

    def test_regions_requires_at_least_two(self):
        for value in ("0", "-1", "1"):
            with self.subTest(value=value):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit):
                        shot.main([
                            "changed", "desktop", "--regions", value,
                        ])
                self.assertIn("regions", err.getvalue().lower())

    def test_regions_empty_for_first_resize_and_no_change(self):
        a = Image.new("RGB", (100, 100), (0, 0, 0))
        b = Image.new("RGB", (120, 100), (0, 0, 0))
        state = {"im": a}

        def fake_capture(session=None, show_overlay=False, settle=0.0):
            return state["im"]

        out = self.out_dir / "regions-empty.jpg"
        with mock.patch.object(shot, "capture_workspace",
                               side_effect=fake_capture):
            first = json.loads(run_main([
                "changed", "desktop", "--regions", "2",
                "--out", str(out),
            ]))
            same = json.loads(run_main([
                "changed", "desktop", "--regions", "2",
                "--out", str(out),
            ]))
            state["im"] = b
            resized = json.loads(run_main([
                "changed", "desktop", "--regions", "2",
                "--out", str(out),
            ]))
        self.assertIs(first["changed"], True)
        self.assertEqual(first["regions"], [])
        self.assertIs(same["changed"], False)
        self.assertEqual(same["regions"], [])
        self.assertIs(resized["changed"], True)
        self.assertEqual(resized["regions"], [])


class ShotCaptureErrorTests(unittest.TestCase):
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

    def test_unexpected_daemon_error_is_not_swallowed(self):
        session = "unexpected-error"
        self.start_server(session, overlay_handler)
        with mock.patch.object(
            shot, "capture_workspace_daemon",
            side_effect=RuntimeError("daemon bug"),
        ):
            with self.assertRaises(RuntimeError):
                shot.capture_workspace(session)

    def test_direct_capture_missing_gio_raises_shot_error(self):
        with mock.patch.dict(sys.modules, {"gi": None}):
            with self.assertRaises(shot.ShotError) as ctx:
                shot._capture_workspace_raw()
        self.assertIn("gio", str(ctx.exception).lower())

    def test_capture_window_corrupt_output_raises_shot_error(self):
        for payload in (b"", b"not an image"):
            with self.subTest(payload=payload):
                out = Path(self.tmp.name) / "window.jpg"
                out.write_bytes(payload)
                with mock.patch.object(
                    shot, "xinfo", return_value=(100, 80, 5, 6)
                ):
                    with mock.patch.object(shot.subprocess, "run") as run:
                        run.return_value = mock.Mock(returncode=0)
                        with self.assertRaises(shot.ShotError) as ctx:
                            shot.capture_window(0x123, out, 100)
                self.assertIn("window capture failed", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
