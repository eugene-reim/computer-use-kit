#!/usr/bin/env python3
"""Screenshot and diff helpers with daemon-side overlay-free capture."""
import argparse
import bisect
import contextlib
import ctypes
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from PIL import Image, ImageChops

from session_env import ensure_session_env, state_namespace_suffix

OUT_DIR = Path('/tmp/opencode/computer-use')
STATE_DIR = OUT_DIR / 'state'
OUT_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)
MAPPING = 'root_x+crop_x+px/scale,root_y+crop_y+py/scale'
REGION_GAP = 8
REGION_PAD = 18
MAX_CAPTURE_HEADER = 4096
MAX_CAPTURE_DIM = 16384
MAX_CAPTURE_STRIDE = MAX_CAPTURE_DIM * 4
MAX_CAPTURE_PAYLOAD = 512 * 1024 * 1024
SUPPORTED_CAPTURE_FORMATS = (4, 5, 14, 15, 16)


class ShotError(Exception):
    pass


def _prog():
    name = Path(sys.argv[0]).name
    return name if name in ('look.py', 'shot.py') else 'shot.py'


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
                tokens = set(state.split())
                main_visible = 'hidden=0' in tokens
                highlight_visible = 'highlight=1' in tokens
                if main_visible or highlight_visible:
                    resp = _overlay_cmd(candidate, 'hide')
                    if resp.startswith('ok'):
                        was_visible = main_visible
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


def _validate_capture_metadata(width, height, stride, fmt,
                               prefix='malformed capture header'):
    if width <= 0 or width > MAX_CAPTURE_DIM:
        raise ShotError(
            '%s: bad width (limit %d)' % (prefix, MAX_CAPTURE_DIM))
    if height <= 0 or height > MAX_CAPTURE_DIM:
        raise ShotError(
            '%s: bad height (limit %d)' % (prefix, MAX_CAPTURE_DIM))
    if stride < width * 4 or stride > MAX_CAPTURE_STRIDE:
        raise ShotError(
            '%s: bad stride (limit %d)' % (prefix, MAX_CAPTURE_STRIDE))
    if fmt not in SUPPORTED_CAPTURE_FORMATS:
        raise ShotError('unsupported capture format %d' % fmt)
    expected = stride * height
    if expected > MAX_CAPTURE_PAYLOAD:
        raise ShotError(
            'capture payload too large: %d bytes (limit %d)'
            % (expected, MAX_CAPTURE_PAYLOAD))
    return expected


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
                if len(data) > MAX_CAPTURE_HEADER:
                    raise ShotError('malformed capture header: too long')
                remaining = MAX_CAPTURE_HEADER + 1 - len(data)
                chunk = sock.recv(min(4096, remaining))
                if not chunk:
                    break
                data += chunk
            if b'\n' not in data:
                if len(data) > MAX_CAPTURE_HEADER:
                    raise ShotError('malformed capture header: too long')
                raise ShotError('malformed capture header: missing newline')
            header_bytes, rest = data.split(b'\n', 1)
            if len(header_bytes) > MAX_CAPTURE_HEADER:
                raise ShotError('malformed capture header: too long')
            line = header_bytes.decode('utf-8', 'replace').strip()
            if line == 'err' or line.startswith('err '):
                raise ShotError('daemon capture failed: %s' % line)
            width, height, stride, fmt = _parse_capture_header(line)
            expected = _validate_capture_metadata(width, height, stride, fmt)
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
    try:
        import gi
        gi.require_version('Gio', '2.0')
        from gi.repository import Gio, GLib
    except (ImportError, ValueError) as exc:
        raise ShotError('Gio capture unavailable: %s' % exc) from exc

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
        try:
            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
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
        except GLib.Error as exc:
            raise ShotError('KWin screenshot failed: %s' % exc) from exc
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
        expected = _validate_capture_metadata(
            w, h, stride, fmt, prefix='invalid KWin screenshot metadata')
        deadline = time.time() + 5.0
        while sum(len(c) for c in chunks) < expected and time.time() < deadline:
            time.sleep(0.01)
        data = b''.join(chunks)
        if len(data) < expected:
            raise ShotError(
                'invalid KWin screenshot metadata %s bytes=%d'
                % (meta, len(data)))
        if fmt in (14, 15, 16):
            raw_mode = 'RGBA'
        elif fmt in (4, 5):
            raw_mode = 'BGRA'
        else:
            raise ShotError('unsupported KWin screenshot format %d' % fmt)
        try:
            im = Image.frombuffer('RGBA', (w, h), data, 'raw', raw_mode,
                                  stride, 1)
            return im.convert('RGB')
        except (ValueError, OSError) as exc:
            raise ShotError('invalid KWin screenshot payload: %s' % exc) from exc
    finally:
        stop.set()
        if wfd >= 0:
            try:
                os.close(wfd)
            except OSError:
                pass
        t.join(1.0)
        try:
            os.close(rfd)
        except OSError:
            pass


def capture_workspace_direct(session=None, show_overlay=False):
    """Capture via KWin directly, hiding the overlay only as fallback."""
    session = session or default_session()
    if show_overlay:
        return _capture_workspace_raw(show_overlay=True)
    with overlay_hidden(session, suppress=True):
        return _capture_workspace_raw(show_overlay=False)


def _frames_equal(first, second):
    if first.size != second.size or first.mode != second.mode:
        return False
    return ImageChops.difference(first, second).getbbox() is None


def _capture_settled(capture_frame, settle):
    settle = float(settle or 0.0)
    if settle <= 0:
        return capture_frame()
    deadline = time.monotonic() + settle
    prev = capture_frame()
    while time.monotonic() < deadline:
        cur = capture_frame()
        if _frames_equal(prev, cur):
            return cur
        prev = cur
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.02, remaining))
    return prev


def capture_workspace(session=None, show_overlay=False, settle=0.0):
    """Capture the full desktop, preferring the session daemon backend."""
    session = session or default_session()
    settle = float(settle or 0.0)
    if show_overlay:
        if settle <= 0:
            return capture_workspace_direct(session, show_overlay=True)
        return _capture_settled(
            lambda: _capture_workspace_raw(show_overlay=True), settle)
    if settle <= 0:
        if overlay_socket_path(session).exists():
            try:
                return capture_workspace_daemon(session)
            except (ShotError, OSError):
                pass
        return capture_workspace_direct(session, show_overlay=False)
    if overlay_socket_path(session).exists():
        try:
            return _capture_settled(
                lambda: capture_workspace_daemon(session), settle)
        except (ShotError, OSError):
            pass
    with overlay_hidden(session, suppress=True):
        return _capture_settled(
            lambda: _capture_workspace_raw(show_overlay=False), settle)


# --- Xlib window geometry (no python-xlib dependency) ---
X = ctypes.cdll.LoadLibrary('libX11.so.6')
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = ctypes.c_ulong
X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
X.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
X.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
    ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_ulong)]
X.XFree.argtypes = [ctypes.c_void_p]
X.XCloseDisplay.argtypes = [ctypes.c_void_p]
X.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]


class XWindowAttributes(ctypes.Structure):
    _fields_ = [('x', ctypes.c_int), ('y', ctypes.c_int), ('width', ctypes.c_int), ('height', ctypes.c_int),
        ('border_width', ctypes.c_int), ('depth', ctypes.c_int), ('visual', ctypes.c_void_p),
        ('root', ctypes.c_ulong), ('c_class', ctypes.c_int), ('bit_gravity', ctypes.c_int),
        ('win_gravity', ctypes.c_int), ('backing_store', ctypes.c_int), ('backing_planes', ctypes.c_ulong),
        ('backing_pixel', ctypes.c_ulong), ('save_under', ctypes.c_int), ('colormap', ctypes.c_ulong),
        ('map_installed', ctypes.c_int), ('map_state', ctypes.c_int), ('all_event_masks', ctypes.c_long),
        ('your_event_mask', ctypes.c_long), ('do_not_propagate_mask', ctypes.c_long),
        ('override_redirect', ctypes.c_int), ('screen', ctypes.c_void_p)]


def xinfo(xid):
    d = X.XOpenDisplay(None)
    if not d:
        raise SystemExit('%s: no DISPLAY' % _prog())
    try:
        a = XWindowAttributes()
        if not X.XGetWindowAttributes(d, xid, ctypes.byref(a)):
            raise SystemExit('%s: no such window %#x' % (_prog(), xid))
        root = X.XDefaultRootWindow(d)
        rx, ry, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
        X.XTranslateCoordinates(d, xid, root, 0, 0, ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(child))
        return a.width, a.height, rx.value, ry.value
    finally:
        X.XCloseDisplay(d)


def metadata(path, root_x, root_y, full_w, full_h, crop_x, crop_y, crop_w, crop_h, view_w, view_h, scale):
    print(f'path={path} root=({root_x},{root_y}) full={full_w}x{full_h} '
          f'crop=({crop_x},{crop_y},{crop_w},{crop_h}) view={view_w}x{view_h} scale={scale:.6f} '
          f'mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale')


def _meta_fields(path, root_x, root_y, full_w, full_h,
                 crop_x, crop_y, crop_w, crop_h,
                 view_w, view_h, scale,
                 source, xid, overlay_included):
    return {
        'path': str(path),
        'root_x': int(root_x),
        'root_y': int(root_y),
        'full_w': int(full_w),
        'full_h': int(full_h),
        'crop_x': int(crop_x),
        'crop_y': int(crop_y),
        'crop_w': int(crop_w),
        'crop_h': int(crop_h),
        'view_w': int(view_w),
        'view_h': int(view_h),
        'scale': float(scale),
        'mapping': MAPPING,
        'source': source,
        'xid': int(xid) if xid is not None else None,
        'overlay_included': bool(overlay_included),
    }


def emit_image(src, out_path, max_width, crop=None, png=False):
    with Image.open(src) as raw:
        im = raw.convert('RGB')
    if crop:
        cx, cy, cw, ch = crop
        im = im.crop((cx, cy, cx + cw, cy + ch))
    if im.width > max_width and max_width > 0:
        nh = max(1, round(im.height * max_width / im.width))
        im = im.resize((max_width, nh), Image.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if png or out_path.suffix.lower() == '.png':
        im.save(out_path, 'PNG', optimize=True)
    else:
        im.save(out_path, 'JPEG', quality=84, optimize=True)
    return im.width, im.height


def capture_window(xid, out_path, max_width, crop=None, png=False):
    w, h, rx, ry = xinfo(xid)
    cx, cy, cw, ch = crop if crop else (0, 0, w, h)
    if not (0 <= cx < w and 0 <= cy < h and cx + cw <= w and cy + ch <= h and cw > 0 and ch > 0):
        raise SystemExit('%s: crop outside window' % _prog())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ['import', '-window', str(xid)]
    if crop:
        cmd += ['-crop', f'{cw}x{ch}+{cx}+{cy}', '+repage']
    if max_width > 0 and cw > max_width:
        cmd += ['-resize', f'{max_width}x']
    use_png = png or out_path.suffix.lower() == '.png'
    if use_png:
        cmd += [f'png:{out_path}']
    else:
        cmd += ['-quality', '84', f'jpg:{out_path}']
    try:
        subprocess.run(cmd, check=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ShotError('window capture failed: %s' % exc) from exc
    try:
        with Image.open(out_path) as im:
            vw, vh = im.size
    except (OSError, ValueError) as exc:
        raise ShotError('window capture failed: %s' % exc) from exc
    scale = vw / cw
    return w, h, rx, ry, (cx, cy, cw, ch), vw, vh, scale


def _capture_window_image(xid):
    tmp = OUT_DIR / f'capture-{os.getpid()}.tmp.png'
    try:
        w, h, rx, ry = xinfo(xid)
        subprocess.run(['import', '-window', str(xid), f'png:{tmp}'],
                       check=True, timeout=15)
        with Image.open(tmp) as im:
            cur = im.convert('RGB')
    except (OSError, subprocess.SubprocessError) as exc:
        raise ShotError('window capture failed: %s' % exc) from exc
    finally:
        tmp.unlink(missing_ok=True)
    return cur, w, h, rx, ry


def save_pil(im, out_path, max_width, png=False):
    if im.width > max_width and max_width > 0:
        nh = max(1, round(im.height * max_width / im.width))
        im = im.resize((max_width, nh), Image.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if png or out_path.suffix.lower() == '.png':
        im.save(out_path, 'PNG', optimize=True)
    else:
        im.save(out_path, 'JPEG', quality=84, optimize=True)
    return im.width, im.height


def _boxes_gaps(first, second):
    dx = max(first[0] - second[2], second[0] - first[2], 0)
    dy = max(first[1] - second[3], second[1] - first[3], 0)
    return dx, dy


def _boxes_close(first, second, gap):
    dx, dy = _boxes_gaps(first, second)
    return dx <= gap and dy <= gap


def _merge_boxes_nearby(boxes, gap):
    boxes = [list(box) for box in boxes]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if _boxes_close(boxes[i], boxes[j], gap):
                    a = boxes[i]
                    b = boxes[j]
                    boxes[i] = [
                        min(a[0], b[0]), min(a[1], b[1]),
                        max(a[2], b[2]), max(a[3], b[3]),
                    ]
                    boxes.pop(j)
                    merged = True
                    break
            if merged:
                break
    return boxes


def _changed_boxes(prev, cur, gap=REGION_GAP):
    w, h = cur.size
    diff = ImageChops.difference(prev, cur)
    r, g, b = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b)
    data = mask.point(lambda value: 255 if value else 0).tobytes()
    pattern = re.compile(rb'[^\x00]+')
    active = []
    done = []
    for y in range(h):
        still = []
        for box in active:
            if y - box[3] > gap:
                done.append(box)
            else:
                still.append(box)
        active = still
        row = data[y * w:(y + 1) * w]
        runs = [[match.start(), y, match.end(), y + 1]
                for match in pattern.finditer(row)]
        if not runs:
            continue
        nodes = active + runs
        active_count = len(active)
        parent = list(range(len(nodes)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(first, second):
            ri, rj = find(first), find(second)
            if ri != rj:
                parent[rj] = ri

        run_x1 = [run[2] for run in runs]
        for i in range(active_count):
            box = nodes[i]
            start = bisect.bisect_left(run_x1, box[0] - gap)
            for j in range(start, len(runs)):
                if runs[j][0] > box[2] + gap:
                    break
                if _boxes_close(box, runs[j], gap):
                    union(i, active_count + j)
        for j in range(len(runs) - 1):
            if _boxes_close(runs[j], runs[j + 1], gap):
                union(active_count + j, active_count + j + 1)
        comps = {}
        for i, box in enumerate(nodes):
            root = find(i)
            if root not in comps:
                comps[root] = list(box)
            else:
                comp = comps[root]
                comp[0] = min(comp[0], box[0])
                comp[1] = min(comp[1], box[1])
                comp[2] = max(comp[2], box[2])
                comp[3] = max(comp[3], box[3])
        active = list(comps.values())
    done.extend(active)
    return _merge_boxes_nearby(done, gap)


def _limit_boxes(boxes, limit, gap):
    boxes = _merge_boxes_nearby(boxes, gap)
    while len(boxes) > limit:
        best = None
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                dx, dy = _boxes_gaps(boxes[i], boxes[j])
                distance = max(dx, dy)
                if best is None or distance < best[0]:
                    best = (distance, i, j)
        _, i, j = best
        a = boxes[i]
        b = boxes[j]
        boxes[i] = [
            min(a[0], b[0]), min(a[1], b[1]),
            max(a[2], b[2]), max(a[3], b[3]),
        ]
        boxes.pop(j)
        boxes = _merge_boxes_nearby(boxes, gap)
    boxes.sort(
        key=lambda box: (box[2] - box[0]) * (box[3] - box[1]),
        reverse=True)
    return boxes


def _pad_box(box, width, height, pad=REGION_PAD):
    x0 = max(0, box[0] - pad)
    y0 = max(0, box[1] - pad)
    x1 = min(width, box[2] + pad)
    y1 = min(height, box[3] + pad)
    return x0, y0, x1 - x0, y1 - y0


def _process_changed(capture_frame, state, out, args, source, xid,
                     overlay_included):
    state = Path(state)
    out_path = Path(out)
    wait_change = float(getattr(args, 'wait_change', 0.0) or 0.0)
    regions_limit = int(getattr(args, 'regions', 0) or 0)
    json_output = bool(getattr(args, 'json', False) or regions_limit)
    max_width = args.max_width
    png = args.png

    cur, root_x, root_y, full_w, full_h = capture_frame()
    prev = None
    if state.exists():
        with Image.open(state) as raw:
            prev = raw.convert('RGB')
    timeout = False
    if prev is None:
        mode = 'first'
    elif prev.size != cur.size:
        mode = 'resize'
    else:
        diff_bbox = ImageChops.difference(prev, cur).getbbox()
        mode = 'no' if diff_bbox is None else 'changed'
    if mode == 'no' and wait_change > 0:
        deadline = time.monotonic() + wait_change
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timeout = True
                break
            time.sleep(min(0.05, remaining))
            cur, root_x, root_y, full_w, full_h = capture_frame()
            if prev.size != cur.size:
                mode = 'resize'
                break
            diff_bbox = ImageChops.difference(prev, cur).getbbox()
            if diff_bbox is not None:
                mode = 'changed'
                break
    state.parent.mkdir(parents=True, exist_ok=True)
    cur.save(state, 'PNG', optimize=True)

    if mode == 'no':
        if json_output:
            fields = _meta_fields(
                '', root_x, root_y, full_w, full_h,
                0, 0, 0, 0, 0, 0, 1.0,
                source, xid, overlay_included)
            fields.update({
                'changed': False,
                'bbox': None,
                'timeout': timeout,
            })
            if regions_limit:
                fields['regions'] = []
            print(json.dumps(fields))
        else:
            suffix = ' timeout=1' if timeout else ''
            print(
                f'changed=no path= root=({root_x},{root_y}) '
                f'full={full_w}x{full_h}{suffix}')
        return

    if mode in ('first', 'resize'):
        vw, vh = emit_image(state, out_path, max_width, None, png)
        scale = vw / full_w
        fields = _meta_fields(
            out_path, root_x, root_y, full_w, full_h,
            0, 0, full_w, full_h, vw, vh, scale,
            source, xid, overlay_included)
        if json_output:
            fields.update({
                'changed': True,
                'bbox': None,
                'timeout': timeout,
            })
            if regions_limit:
                fields['regions'] = []
            print(json.dumps(fields))
        else:
            metadata(out_path, root_x, root_y, full_w, full_h,
                     0, 0, full_w, full_h, vw, vh, scale)
            print('changed=%s' % mode)
        return

    img_w, img_h = cur.size
    raw_bbox = ImageChops.difference(prev, cur).getbbox()
    if raw_bbox is None:
        return
    boxes = None
    if regions_limit:
        boxes = _changed_boxes(prev, cur, REGION_GAP)
        if len(boxes) > 1:
            boxes = _limit_boxes(boxes, regions_limit, REGION_GAP)
        else:
            boxes = None
    if boxes:
        regions = []
        for index, box in enumerate(boxes, 1):
            x0, y0, cw, ch = _pad_box(box, img_w, img_h)
            region_out = out_path.with_name(
                '%s-r%d%s' % (out_path.stem, index, out_path.suffix))
            vw, vh = emit_image(
                state, region_out, max_width, (x0, y0, cw, ch), png)
            scale = vw / cw
            bbox_list = [x0, y0, cw, ch]
            regions.append({
                'path': str(region_out),
                'bbox': bbox_list,
                'root_x': int(root_x),
                'root_y': int(root_y),
                'full_w': int(full_w),
                'full_h': int(full_h),
                'crop_x': x0,
                'crop_y': y0,
                'crop_w': cw,
                'crop_h': ch,
                'view_w': vw,
                'view_h': vh,
                'scale': float(scale),
                'mapping': MAPPING,
            })
        primary = regions[0]
        fields = _meta_fields(
            primary['path'], root_x, root_y, full_w, full_h,
            primary['crop_x'], primary['crop_y'],
            primary['crop_w'], primary['crop_h'],
            primary['view_w'], primary['view_h'], primary['scale'],
            source, xid, overlay_included)
        fields.update({
            'changed': True,
            'bbox': primary['bbox'],
            'timeout': timeout,
            'regions': regions,
        })
        print(json.dumps(fields))
        return

    x0, y0, x1, y1 = raw_bbox
    pad = REGION_PAD
    x0 = max(0, x0 - pad)
    y0 = max(0, y0 - pad)
    x1 = min(img_w, x1 + pad)
    y1 = min(img_h, y1 + pad)
    cw, ch = x1 - x0, y1 - y0
    bbox_list = [x0, y0, cw, ch]
    if cw * ch > 0.65 * img_w * img_h:
        vw, vh = emit_image(state, out_path, max_width, None, png)
        crop = (0, 0, img_w, img_h)
        scale = vw / img_w
        label = 'large'
    else:
        vw, vh = emit_image(
            state, out_path, max_width, (x0, y0, cw, ch), png)
        crop = (x0, y0, cw, ch)
        scale = vw / cw
        label = 'yes'
    fields = _meta_fields(
        out_path, root_x, root_y, full_w, full_h,
        crop[0], crop[1], crop[2], crop[3], vw, vh, scale,
        source, xid, overlay_included)
    if regions_limit:
        fields['regions'] = [{
            'path': str(out_path),
            'bbox': bbox_list,
            'root_x': int(root_x),
            'root_y': int(root_y),
            'full_w': int(full_w),
            'full_h': int(full_h),
            'crop_x': crop[0],
            'crop_y': crop[1],
            'crop_w': crop[2],
            'crop_h': crop[3],
            'view_w': vw,
            'view_h': vh,
            'scale': float(scale),
            'mapping': MAPPING,
        }]
    if json_output:
        fields.update({
            'changed': True,
            'bbox': bbox_list,
            'timeout': timeout,
        })
        print(json.dumps(fields))
    else:
        metadata(out_path, root_x, root_y, full_w, full_h,
                 crop[0], crop[1], crop[2], crop[3], vw, vh, scale)
        print(f'changed={label} bbox=({x0},{y0},{cw},{ch})')


def compare_and_emit(cur, state, out, root_x, root_y, w, h, max_width,
                     png=False):
    args = argparse.Namespace(
        max_width=max_width, png=png, json=False, regions=None,
        wait_change=0.0)

    def capture_frame():
        return cur, root_x, root_y, w, h

    _process_changed(
        capture_frame, state, out, args, 'desktop', None, False)


def cmd_desktop(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    show_overlay = bool(getattr(args, 'show_overlay', False))
    settle = float(getattr(args, 'settle', 0.0) or 0.0)
    im = capture_workspace(session=getattr(args, 'session', None),
                           show_overlay=show_overlay,
                           settle=settle)
    w, h = im.size
    vw, vh = save_pil(im, out, args.max_width, args.png)
    scale = vw / w
    if getattr(args, 'json', False):
        fields = _meta_fields(
            out, 0, 0, w, h, 0, 0, w, h, vw, vh, scale,
            'desktop', None, show_overlay)
        print(json.dumps(fields))
    else:
        metadata(out, 0, 0, w, h, 0, 0, w, h, vw, vh, scale)


def cmd_window(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    crop = None
    if args.crop:
        try:
            cx, cy, cw, ch = (int(v) for v in args.crop.split(','))
        except ValueError:
            raise SystemExit('%s: --crop must be X,Y,W,H' % _prog())
        crop = (cx, cy, cw, ch)
    xid = int(args.xid, 0)
    w, h, rx, ry, (cx, cy, cw, ch), vw, vh, scale = capture_window(
        xid, out, args.max_width, crop, args.png)
    if getattr(args, 'json', False):
        fields = _meta_fields(
            out, rx, ry, w, h, cx, cy, cw, ch, vw, vh, scale,
            'window', xid, False)
        print(json.dumps(fields))
    else:
        metadata(out, rx, ry, w, h, cx, cy, cw, ch, vw, vh, scale)


def cmd_changed(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    session = getattr(args, 'session', None) or default_session()
    suffix = state_namespace_suffix(session)
    show_overlay = bool(getattr(args, 'show_overlay', False))
    settle = float(getattr(args, 'settle', 0.0) or 0.0)
    if args.xid == 'desktop':
        state = STATE_DIR / f'desktop{suffix}.png'

        def capture_frame():
            im = capture_workspace(
                session=session, show_overlay=show_overlay, settle=settle)
            w, h = im.size
            return im, 0, 0, w, h

        _process_changed(
            capture_frame, state, out, args, 'desktop', None,
            show_overlay)
        return
    xid = int(args.xid, 0)
    state = STATE_DIR / f'win-{xid:x}{suffix}.png'

    def capture_window_frame():
        im, w, h, rx, ry = _capture_window_image(xid)
        return im, rx, ry, w, h

    _process_changed(
        capture_window_frame, state, out, args, 'window', xid, False)


def main(argv=None):
    ensure_session_env()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('window', 'changed'):
        p = sub.add_parser(name)
        p.add_argument('xid')
        p.add_argument('--max-width', type=int, default=1100)
        p.add_argument('--out', default=None)
        p.add_argument('--png', action='store_true')
        p.add_argument('--json', action='store_true')
        p.add_argument('--session', default=None)
        if name == 'window':
            p.add_argument('--crop', default=None)
        else:
            p.add_argument('--show-overlay', action='store_true')
            p.add_argument('--settle', type=float, default=0.0)
            p.add_argument('--wait-change', type=float, default=0.0)
            p.add_argument('--regions', type=int, default=None)
    p = sub.add_parser('desktop')
    p.add_argument('--max-width', type=int, default=1280)
    p.add_argument('--out', default=None)
    p.add_argument('--png', action='store_true')
    p.add_argument('--json', action='store_true')
    p.add_argument('--session', default=None)
    p.add_argument('--show-overlay', action='store_true')
    p.add_argument('--settle', type=float, default=0.0)
    args = ap.parse_args(argv)
    if args.cmd == 'changed' and args.regions is not None:
        if args.regions < 2:
            ap.error('--regions must be at least 2')
        args.json = True
    try:
        if args.cmd == 'window':
            cmd_window(args)
        elif args.cmd == 'desktop':
            cmd_desktop(args)
        else:
            cmd_changed(args)
    except ShotError as exc:
        print('%s: %s' % (_prog(), exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
