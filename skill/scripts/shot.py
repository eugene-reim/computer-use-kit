#!/usr/bin/env python3
"""Screenshot helpers with daemon-side overlay-free desktop capture."""
import contextlib
import hashlib
import os
import re
import socket
from pathlib import Path
from PIL import Image


class ShotError(Exception):
    pass


def default_session():
    return os.environ.get('OPENCODE_SESSION_ID') or 'default-session'


def overlay_socket_path(session):
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', session)[:48] or 'session'
    digest = hashlib.sha256(session.encode('utf-8')).hexdigest()[:8]
    xdg = os.environ.get('XDG_RUNTIME_DIR')
    base = Path(xdg) if xdg else Path('/tmp/opencode')
    return base / 'computer-use' / ('cursor-%s-%s.sock' % (safe, digest))


def _overlay_cmd(sock_path, cmd, timeout=0.4):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        s.sendall((cmd + '\n').encode('utf-8'))
        data = b''
        while b'\n' not in data and len(data) < 4096:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return data.decode('utf-8', 'replace').strip()


@contextlib.contextmanager
def overlay_hidden(session, suppress=True):
    was_visible = False
    sock_path = None
    if suppress and session:
        candidate = overlay_socket_path(session)
        if candidate.exists():
            try:
                state = _overlay_cmd(candidate, 'state')
                if 'hidden=0' in state:
                    resp = _overlay_cmd(candidate, 'hide')
                    if resp.startswith('ok'):
                        was_visible = True
                        sock_path = candidate
            except OSError:
                was_visible = False
    try:
        yield
    finally:
        if was_visible and sock_path is not None:
            try:
                _overlay_cmd(sock_path, 'show')
            except OSError:
                pass


def _parse_capture_header(line):
    parts = line.split()
    if len(parts) != 6 or parts[0] != 'ok' or parts[1] != 'capture':
        raise ShotError('malformed capture header: %r' % line)
    fields = {}
    for item in parts[2:]:
        if '=' not in item:
            raise ShotError('malformed capture header: %r' % line)
        key, value = item.split('=', 1)
        if key in fields or key not in ('width', 'height', 'stride', 'format'):
            raise ShotError('malformed capture header: %r' % line)
        fields[key] = value
    if len(fields) != 4:
        raise ShotError('malformed capture header: %r' % line)
    try:
        return (int(fields['width']), int(fields['height']),
                int(fields['stride']), int(fields['format']))
    except ValueError:
        raise ShotError('malformed capture header: %r' % line) from None


def capture_workspace_daemon(session=None):
    """Capture the desktop through the session cursor daemon socket."""
    session = session or default_session()
    path = overlay_socket_path(session)
    if not path.exists():
        raise ShotError('daemon capture socket missing: %s' % path)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10.0)
            sock.connect(str(path))
            sock.sendall(b'capture\n')
            data = b''
            while b'\n' not in data:
                if len(data) > 4096:
                    raise ShotError('malformed capture header: too long')
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            if b'\n' not in data:
                raise ShotError('malformed capture header: missing newline')
            header_bytes, rest = data.split(b'\n', 1)
            line = header_bytes.decode('utf-8', 'replace').strip()
            if line == 'err' or line.startswith('err '):
                raise ShotError('daemon capture failed: %s' % line)
            width, height, stride, fmt = _parse_capture_header(line)
            if width <= 0 or height <= 0 or stride < width * 4:
                raise ShotError('malformed capture header: %r' % line)
            expected = stride * height
            chunks = [rest] if rest else []
            got = len(rest)
            while got < expected:
                chunk = sock.recv(min(1 << 20, expected - got))
                if not chunk:
                    break
                chunks.append(chunk)
                got += len(chunk)
            if got < expected:
                raise ShotError(
                    'short capture payload: got %d bytes, expected %d'
                    % (got, expected))
            payload = b''.join(chunks)[:expected]
    except OSError as exc:
        raise ShotError('daemon capture socket error: %s' % exc) from exc

    if fmt in (14, 15, 16):
        raw_mode = 'RGBA'
    elif fmt in (4, 5):
        raw_mode = 'BGRA'
    else:
        raise ShotError('unsupported capture format %d' % fmt)
    try:
        im = Image.frombuffer('RGBA', (width, height), payload, 'raw',
                              raw_mode, stride, 1)
        return im.convert('RGB')
    except Exception as exc:
        raise ShotError('invalid capture payload: %s' % exc) from exc


def _capture_workspace_raw(show_overlay=False):
    """Capture the full desktop via KWin ScreenShot2 directly."""
    import select
    import threading
    import time
    import gi
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio, GLib

    conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    rfd, wfd = os.pipe()
    chunks = []
    stop = threading.Event()

    def drain():
        try:
            while not stop.is_set():
                ready, _, _ = select.select([rfd], [], [], 0.2)
                if not ready:
                    continue
                data = os.read(rfd, 1 << 20)
                if not data:
                    break
                chunks.append(data)
        except OSError:
            pass

    t = threading.Thread(target=drain, daemon=True)
    t.start()
    try:
        fdlist = Gio.UnixFDList.new()
        idx = fdlist.append(wfd)
        opts = {
            'include-cursor': GLib.Variant('b', False),
            'native-resolution': GLib.Variant('b', False),
            'hide-caller-windows': GLib.Variant('b', not show_overlay),
        }
        params = GLib.Variant('(a{sv}h)', (opts, idx))
        res = conn.call_with_unix_fd_list_sync(
            'org.kde.KWin', '/org/kde/KWin/ScreenShot2',
            'org.kde.KWin.ScreenShot2', 'CaptureWorkspace',
            params, GLib.VariantType('(a{sv})'),
            Gio.DBusCallFlags.NONE, 5000, fdlist, None)
        try:
            os.close(wfd)
        except OSError:
            pass
        wfd = -1
        meta = res[0].unpack()[0]
        w = int(meta['width'])
        h = int(meta['height'])
        stride = int(meta['stride'])
        fmt = int(meta.get('format', 16))
        expected = stride * h
        deadline = time.time() + 5.0
        while sum(len(c) for c in chunks) < expected and time.time() < deadline:
            time.sleep(0.01)
        data = b''.join(chunks)
        if w <= 0 or h <= 0 or stride < w * 4 or len(data) < expected:
            raise ShotError(
                'invalid KWin screenshot metadata %s bytes=%d'
                % (meta, len(data)))
        if fmt in (14, 15, 16):
            raw_mode = 'RGBA'
        elif fmt in (4, 5):
            raw_mode = 'BGRA'
        else:
            raise ShotError('unsupported KWin screenshot format %d' % fmt)
        im = Image.frombuffer('RGBA', (w, h), data, 'raw', raw_mode,
                              stride, 1)
        return im.convert('RGB')
    finally:
        stop.set()
        if wfd >= 0:
            try:
                os.close(wfd)
            except OSError:
                pass
        try:
            os.close(rfd)
        except OSError:
            pass
        t.join(0.5)


def capture_workspace_direct(session=None, show_overlay=False):
    """Capture via KWin directly, hiding the overlay only as fallback."""
    session = session or default_session()
    if show_overlay:
        return _capture_workspace_raw(show_overlay=True)
    with overlay_hidden(session, suppress=True):
        return _capture_workspace_raw(show_overlay=False)


def capture_workspace(session=None, show_overlay=False):
    """Capture the full desktop, preferring the session daemon backend."""
    session = session or default_session()
    if show_overlay:
        return capture_workspace_direct(session, show_overlay=True)
    if overlay_socket_path(session).exists():
        try:
            return capture_workspace_daemon(session)
        except Exception:
            pass
    return capture_workspace_direct(session, show_overlay=False)
