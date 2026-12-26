#!/usr/bin/env python3
"""Fast look helper: capture an X11/Xwayland window (or desktop) as a compact image.

Usage:
  look.py window XID [--max-width W] [--crop X,Y,CW,CH] [--out PATH] [--scale S] [--png]
  look.py changed XID [--max-width W] [--out PATH]
  look.py changed desktop [--max-width W] [--out PATH]
  look.py desktop [--max-width W] [--out PATH]
Prints one metadata line; then Read the printed path with the read tool.
The desktop capture uses KWin ScreenShot2 directly and never launches Spectacle.
"""
import argparse, contextlib, ctypes, hashlib, os, re, socket, subprocess, sys
from pathlib import Path
from PIL import Image, ImageChops

OUT_DIR = Path('/tmp/opencode/computer-use')
STATE_DIR = OUT_DIR / 'state'
OUT_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)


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
        raise SystemExit('look.py: no DISPLAY')
    try:
        a = XWindowAttributes()
        if not X.XGetWindowAttributes(d, xid, ctypes.byref(a)):
            raise SystemExit(f'look.py: no such window {xid:#x}')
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

def emit_image(src, out_path, max_width, crop=None, png=False):
    im = Image.open(src).convert('RGB')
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
        raise SystemExit('look.py: crop outside window')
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
    subprocess.run(cmd, check=True, timeout=15)
    with Image.open(out_path) as im:
        vw, vh = im.size
    scale = vw / cw
    return w, h, rx, ry, (cx, cy, cw, ch), vw, vh, scale

def cmd_window(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    crop = None
    if args.crop:
        try:
            cx, cy, cw, ch = (int(v) for v in args.crop.split(','))
        except ValueError:
            raise SystemExit('look.py: --crop must be X,Y,W,H')
        crop = (cx, cy, cw, ch)
    w, h, rx, ry, (cx, cy, cw, ch), vw, vh, scale = capture_window(
        int(args.xid, 0), out, args.max_width, crop, args.png)
    metadata(out, rx, ry, w, h, cx, cy, cw, ch, vw, vh, scale)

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


def capture_workspace(session=None, show_overlay=False):
    """Capture the full desktop with the session overlay hidden by default."""
    with overlay_hidden(session or default_session(),
                        suppress=not show_overlay):
        return _capture_workspace_raw()


def _capture_workspace_raw():
    """Capture the full desktop via KWin ScreenShot2 directly (no Spectacle process)."""
    import select, threading, time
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
        w = int(meta['width']); h = int(meta['height']); stride = int(meta['stride'])
        fmt = int(meta.get('format', 16))
        expected = stride * h
        deadline = time.time() + 5.0
        while sum(len(c) for c in chunks) < expected and time.time() < deadline:
            time.sleep(0.01)
        data = b''.join(chunks)
        if w <= 0 or h <= 0 or stride < w * 4 or len(data) < expected:
            raise SystemExit(f'look.py: invalid KWin screenshot metadata {meta} bytes={len(data)}')
        if fmt in (14, 15, 16):
            mode = 'RGBA'
        elif fmt in (4, 5):
            mode = 'BGRA'
        else:
            raise SystemExit(f'look.py: unsupported KWin screenshot format {fmt}')
        im = Image.frombuffer(mode, (w, h), data, 'raw', mode, stride, 1)
        if mode == 'BGRA':
            im = im.convert('RGBA')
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


def cmd_desktop(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    im = capture_workspace(session=getattr(args, 'session', None),
                           show_overlay=getattr(args, 'show_overlay', False))
    w, h = im.size
    vw, vh = save_pil(im, out, args.max_width, args.png)
    metadata(out, 0, 0, w, h, 0, 0, w, h, vw, vh, vw / w)


def compare_and_emit(cur, state, out, root_x, root_y, w, h, max_width, png=False):
    if not state.exists():
        cur.save(state, 'PNG', optimize=True)
        vw, vh = emit_image(state, out, max_width, None, png)
        metadata(out, root_x, root_y, w, h, 0, 0, w, h, vw, vh, vw / w)
        print('changed=first')
        return
    prev = Image.open(state).convert('RGB')
    if prev.size != cur.size:
        cur.save(state, 'PNG', optimize=True)
        vw, vh = emit_image(state, out, max_width, None, png)
        metadata(out, root_x, root_y, w, h, 0, 0, w, h, vw, vh, vw / w)
        print('changed=resize')
        return
    bbox = ImageChops.difference(prev, cur).getbbox()
    cur.save(state, 'PNG', optimize=True)
    if not bbox:
        print(f'changed=no path= root=({root_x},{root_y}) full={w}x{h}')
        return
    x0, y0, x1, y1 = bbox
    pad = 18
    x0 = max(0, x0 - pad); y0 = max(0, y0 - pad)
    x1 = min(w, x1 + pad); y1 = min(h, y1 + pad)
    cw, ch = x1 - x0, y1 - y0
    # If most of the area changed, show the full view scaled instead of a huge crop.
    if cw * ch > 0.65 * w * h:
        vw, vh = emit_image(state, out, max_width, None, png)
        metadata(out, root_x, root_y, w, h, 0, 0, w, h, vw, vh, vw / w)
        print(f'changed=large bbox=({x0},{y0},{cw},{ch})')
    else:
        vw, vh = emit_image(state, out, max_width, (x0, y0, cw, ch), png)
        metadata(out, root_x, root_y, w, h, x0, y0, cw, ch, vw, vh, vw / cw)
        print(f'changed=yes bbox=({x0},{y0},{cw},{ch})')


def cmd_changed(args):
    out = Path(args.out) if args.out else OUT_DIR / f'look-{os.getpid()}.jpg'
    if args.xid == 'desktop':
        state = STATE_DIR / 'desktop.png'
        cur = capture_workspace(session=getattr(args, 'session', None),
                                show_overlay=getattr(args, 'show_overlay', False))
        w, h = cur.size
        compare_and_emit(cur, state, out, 0, 0, w, h, args.max_width, args.png)
        return
    xid = int(args.xid, 0)
    state = STATE_DIR / f'win-{xid:x}.png'
    tmp = OUT_DIR / f'capture-{os.getpid()}.tmp.png'
    w, h, rx, ry = xinfo(xid)
    try:
        subprocess.run(['import', '-window', str(xid), f'png:{tmp}'],
                       check=True, timeout=15)
        cur = Image.open(tmp).convert('RGB')
    finally:
        tmp.unlink(missing_ok=True)
    compare_and_emit(cur, state, out, rx, ry, w, h, args.max_width, args.png)

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('window', 'changed'):
        p = sub.add_parser(name)
        p.add_argument('xid')
        p.add_argument('--max-width', type=int, default=1100)
        p.add_argument('--out', default=None)
        p.add_argument('--png', action='store_true')
        p.add_argument('--session', default=None)
        if name == 'window':
            p.add_argument('--crop', default=None)
        else:
            p.add_argument('--show-overlay', action='store_true')
    p = sub.add_parser('desktop')
    p.add_argument('--max-width', type=int, default=1280)
    p.add_argument('--out', default=None)
    p.add_argument('--png', action='store_true')
    p.add_argument('--session', default=None)
    p.add_argument('--show-overlay', action='store_true')
    args = ap.parse_args()
    if args.cmd == 'window': cmd_window(args)
    elif args.cmd == 'desktop': cmd_desktop(args)
    else: cmd_changed(args)

if __name__ == '__main__':
    main()
