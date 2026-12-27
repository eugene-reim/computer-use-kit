#!/usr/bin/env python3
"""Control the separate click-through agent overlay indicator.

The overlay draws a soft colored halo with a thin ownership ring around the
pointer point plus a compact dark label pill showing the agent name and the
OpenCode session title (or an explicit label override). It also shows
user-facing action dynamics: a fading movement trail, per-button click rings
(left, right, middle), directional scroll chevrons, and a dashed drag state with
a final pulse. It draws no second arrow and never moves the shared system
pointer. Screenshots hide the overlay by default, so these effects are
user-facing feedback only.

Usage:
  cursorctl.py status
  cursorctl.py show
  cursorctl.py hide
  cursorctl.py move X Y [ms]
  cursorctl.py click [left|right|middle]
  cursorctl.py clickat XID LX LY [ms]
  cursorctl.py scroll DY [DX]
  cursorctl.py drag-start
  cursorctl.py drag-end
  cursorctl.py drag-cancel
  cursorctl.py label TEXT
  cursorctl.py quit
  [--session ID] [--agent NAME] [--label TEXT] [--idle SECONDS]
  may appear before or after the command.

Session defaults to OPENCODE_SESSION_ID or "default-session". Agent defaults to
the OpenCode SQLite lookup for that session, then "agent". Label defaults to
--label, COMPUTER_USE_LABEL, then session_v2.title from the read-only OpenCode
database, then the session id. Auto-hide defaults to 15 seconds and can be set
with --idle or CURSOR_IDLE_SECONDS. Color is derived deterministically from the
session id. Each session gets its own socket under $XDG_RUNTIME_DIR/computer-use/
(fallback /tmp/opencode/computer-use/).
"""
import argparse
import colorsys
import ctypes
import hashlib
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from session_env import ensure_session_env

SCRIPT_DIR = Path(__file__).resolve().parent
# The binary is named xwaylandvideobridge so KWin reports that resourceClass
# and Snowhush's window filter treats the overlay as invisible.
DAEMON = SCRIPT_DIR / "xwaylandvideobridge"
XWIN = SCRIPT_DIR / "xwin"
DEFAULT_MOVE_MS = 140
DEFAULT_IDLE_SECONDS = 15.0


def socket_dir():
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    return (Path(xdg) if xdg else Path("/tmp/opencode")) / "computer-use"


class CursorError(Exception):
    pass


def session_color(session):
    digest = hashlib.sha256(session.encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") / 65535.0
    r, g, b = colorsys.hls_to_rgb(hue, 0.58, 0.82)
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


def _lookup_session(session, column, default=""):
    db_path = Path.home() / ".local/share/opencode/opencode.db"
    if not db_path.exists():
        return default
    try:
        uri = "file:%s?mode=ro" % db_path
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            row = con.execute(
                "SELECT %s FROM session_v2 WHERE id = ?" % column, (session,)
            ).fetchone()
        finally:
            con.close()
        if row and row[0]:
            return str(row[0])
    except Exception:
        pass
    return default


def lookup_agent(session):
    return _lookup_session(session, "agent", "agent") or "agent"


def lookup_title(session):
    return _lookup_session(session, "title", "") or ""


def sanitize_label(text):
    if text is None:
        return ""
    text = str(text).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text.strip()


def socket_path(session):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:48] or "session"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return socket_dir() / ("cursor-%s-%s.sock" % (safe, digest))


def _connect(sock, timeout):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock))
    except OSError:
        s.close()
        raise
    return s


def ping(sock):
    try:
        with _connect(sock, 0.3) as s:
            s.sendall(b"ping\n")
            return s.recv(64).strip() == b"pong"
    except OSError:
        return False


def send_cmd(sock, cmd, timeout=1.0):
    try:
        with _connect(sock, timeout) as s:
            s.sendall((cmd + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data and len(data) < 4096:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            return data.decode("utf-8", errors="replace").strip()
    except OSError as e:
        raise CursorError("cannot talk to daemon at %s: %s" % (sock, e))


def ensure_daemon(session, agent, color, sock, label, idle_seconds):
    if ping(sock):
        return
    if not os.environ.get("WAYLAND_DISPLAY"):
        raise CursorError(
            "WAYLAND_DISPLAY not set; run from the desktop session "
            "(e.g. WAYLAND_DISPLAY=wayland-1 XDG_RUNTIME_DIR=/run/user/1000)"
        )
    if not DAEMON.exists() or not os.access(DAEMON, os.X_OK):
        raise CursorError("missing %s; run %s" % (DAEMON, SCRIPT_DIR / "build.sh"))
    folder = socket_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    log_path = Path(str(sock) + ".log")
    log = open(log_path, "ab")
    try:
        proc = subprocess.Popen(
            [
                str(DAEMON),
                "--socket", str(sock),
                "--session", session,
                "--agent", agent,
                "--label", label,
                "--color", color,
                "--idle", str(idle_seconds),
                "--x", "500",
                "--y", "300",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        log.close()
    deadline = time.time() + 3.0
    while time.time() < deadline:
        if ping(sock):
            return
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    tail = ""
    try:
        tail = log_path.read_text(errors="replace")[-400:].strip()
    except OSError:
        pass
    msg = "daemon failed to start; log=%s" % log_path
    if tail:
        msg += "; " + tail
    raise CursorError(msg)


def check_ok(resp):
    if not resp.startswith("ok"):
        raise CursorError("daemon error: %s" % (resp or "no response"))


def ensure_for(args, session, agent, color, sock):
    ensure_daemon(session, agent, color, sock,
                  args.resolved_label, args.resolved_idle)


def cmd_status(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    pid = "unknown"
    try:
        pid = Path(str(sock) + ".pid").read_text().strip()
    except OSError:
        pass
    state_resp = send_cmd(sock, "state")
    vals = {}
    for tok in state_resp.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            vals[k] = v
    label_resp = send_cmd(sock, "label")
    cur_label = label_resp[6:] if label_resp.startswith("label ") else label_resp
    agent_resp = send_cmd(sock, "agent")
    cur_agent = agent_resp[6:] if agent_resp.startswith("agent ") else agent
    print(
        "session=%s agent=%s title=%s label=%s color=%s socket=%s "
        "daemon=running pid=%s hidden=%s idle=%s "
        "idle_seconds=%s pos %s %s"
        % (
            session, cur_agent, args.db_title, cur_label, color, sock, pid,
            vals.get("hidden", "?"), vals.get("idle", "?"),
            vals.get("idle_seconds", "?"),
            vals.get("x", "?"), vals.get("y", "?"),
        )
    )


def cmd_show(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "show"))
    time.sleep(0.08)
    print("show ok")


def cmd_hide(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "hide"))
    print("hide ok")


def cmd_move(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    ms = args.ms
    check_ok(send_cmd(sock, "move %s %s %d" % (args.x, args.y, ms)))
    if ms > 0:
        time.sleep(ms / 1000.0 + 0.04)
    print("move %s %s ms=%d" % (args.x, args.y, ms))


def number_text(value):
    value = float(value)
    if value.is_integer():
        return str(int(value))
    return "%g" % value


def cmd_click(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    kind = getattr(args, "kind", None)
    cmd = "click" if not kind else "click %s" % kind
    check_ok(send_cmd(sock, cmd))
    print(cmd)


def cmd_scroll(args, session, agent, color, sock):
    dy = float(args.dy)
    dx = float(getattr(args, "dx", 0.0))
    if not math.isfinite(dy) or not math.isfinite(dx):
        raise CursorError("scroll deltas must be finite numbers")
    if dy == 0.0 and dx == 0.0:
        raise CursorError("scroll requires a nonzero DY or DX")
    dy_text = number_text(dy)
    dx_text = number_text(dx)
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "scroll %s %s" % (dy_text, dx_text)))
    print("scroll dy=%s dx=%s" % (dy_text, dx_text))


def cmd_drag_start(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "drag-start"))
    print("drag-start")


def cmd_drag_end(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "drag-end"))
    print("drag-end")


def cmd_drag_cancel(args, session, agent, color, sock):
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "drag-cancel"))
    print("drag-cancel")


def cmd_label(args, session, agent, color, sock):
    text = sanitize_label(args.text) or session
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "label " + text))
    time.sleep(0.05)
    print("label %s" % text)


class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int),
        ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p), ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]


def x_root_origin(xid):
    if not os.environ.get("DISPLAY"):
        raise CursorError("DISPLAY not set; clickat needs X11/Xwayland")
    try:
        X = ctypes.cdll.LoadLibrary("libX11.so.6")
    except OSError as e:
        raise CursorError("cannot load libX11: %s" % e)
    X.XOpenDisplay.restype = ctypes.c_void_p
    X.XOpenDisplay.argtypes = [ctypes.c_char_p]
    X.XDefaultRootWindow.restype = ctypes.c_ulong
    X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    X.XGetWindowAttributes.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p
    ]
    X.XTranslateCoordinates.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong),
    ]
    X.XCloseDisplay.argtypes = [ctypes.c_void_p]
    d = X.XOpenDisplay(None)
    if not d:
        raise CursorError("cannot open DISPLAY %s" % os.environ.get("DISPLAY"))
    try:
        attrs = XWindowAttributes()
        if not X.XGetWindowAttributes(d, xid, ctypes.byref(attrs)):
            raise CursorError("no such X window %#x" % xid)
        root = X.XDefaultRootWindow(d)
        rx, ry, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
        if not X.XTranslateCoordinates(
            d, xid, root, 0, 0,
            ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(child)
        ):
            raise CursorError("cannot translate window %#x" % xid)
        return rx.value, ry.value
    finally:
        X.XCloseDisplay(d)


def cmd_clickat(args, session, agent, color, sock):
    try:
        xid = int(args.xid, 0)
    except ValueError:
        raise CursorError("XID must be an integer (for example 0x2e0000c)")
    rx, ry = x_root_origin(xid)
    tx = rx + args.lx
    ty = ry + args.ly
    ensure_for(args, session, agent, color, sock)
    ms = args.ms
    check_ok(send_cmd(sock, "move %d %d %d" % (tx, ty, ms)))
    if ms > 0:
        time.sleep(ms / 1000.0 + 0.04)
    check_ok(send_cmd(sock, "click"))
    time.sleep(0.02)
    if not XWIN.exists() or not os.access(XWIN, os.X_OK):
        raise CursorError("missing %s; run %s" % (XWIN, SCRIPT_DIR / "build.sh"))
    res = subprocess.run(
        [str(XWIN), "click", str(xid), str(args.lx), str(args.ly)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if res.returncode != 0:
        raise CursorError("xwin click failed: %s" % res.stderr.strip())
    print(
        "clickat %#x %d %d root=%d,%d overlay=%d,%d"
        % (xid, args.lx, args.ly, rx, ry, tx, ty)
    )


def cmd_quit(args, session, agent, color, sock):
    if not ping(sock):
        print("daemon=stopped")
        return
    check_ok(send_cmd(sock, "quit"))
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if not sock.exists() and not ping(sock):
            print("quit ok")
            return
        time.sleep(0.05)
    raise CursorError("daemon did not stop cleanly; socket=%s" % sock)


def add_common(p):
    p.add_argument("--session", dest="session_sub", default=None)
    p.add_argument("--agent", dest="agent_sub", default=None)
    p.add_argument("--label", dest="label_sub", default=None)
    p.add_argument("--idle", dest="idle_sub", default=None)


def main():
    ensure_session_env()
    ap = argparse.ArgumentParser(
        description="Control the separate click-through agent overlay indicator."
    )
    ap.add_argument("--session", default=None)
    ap.add_argument("--agent", default=None)
    ap.add_argument("--label", default=None)
    ap.add_argument("--idle", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status")
    add_common(p)
    p = sub.add_parser("show")
    add_common(p)
    p = sub.add_parser("hide")
    add_common(p)
    p = sub.add_parser("move")
    add_common(p)
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("ms", nargs="?", type=int, default=DEFAULT_MOVE_MS)
    p = sub.add_parser("click")
    add_common(p)
    p.add_argument("kind", nargs="?", default=None,
                   choices=("left", "right", "middle"))
    p = sub.add_parser("clickat")
    add_common(p)
    p.add_argument("xid")
    p.add_argument("lx", type=int)
    p.add_argument("ly", type=int)
    p.add_argument("ms", nargs="?", type=int, default=DEFAULT_MOVE_MS)
    p = sub.add_parser("scroll")
    add_common(p)
    p.add_argument("dy", type=float)
    p.add_argument("dx", nargs="?", type=float, default=0.0)
    p = sub.add_parser("drag-start")
    add_common(p)
    p = sub.add_parser("drag-end")
    add_common(p)
    p = sub.add_parser("drag-cancel")
    add_common(p)
    p = sub.add_parser("label")
    add_common(p)
    p.add_argument("text")
    p = sub.add_parser("quit")
    add_common(p)

    args = ap.parse_args()
    session = (
        args.session
        or getattr(args, "session_sub", None)
        or os.environ.get("OPENCODE_SESSION_ID")
        or "default-session"
    )
    agent = (
        args.agent
        or getattr(args, "agent_sub", None)
        or lookup_agent(session)
        or "agent"
    )
    color = session_color(session)
    sock = socket_path(session)
    db_title = sanitize_label(lookup_title(session)) or session
    explicit_label = (
        args.label
        or getattr(args, "label_sub", None)
        or os.environ.get("COMPUTER_USE_LABEL")
    )
    args.db_title = db_title
    args.resolved_label = sanitize_label(explicit_label) or db_title
    raw_idle = (
        args.idle
        or getattr(args, "idle_sub", None)
        or os.environ.get("CURSOR_IDLE_SECONDS")
        or DEFAULT_IDLE_SECONDS
    )
    try:
        args.resolved_idle = float(raw_idle)
    except (TypeError, ValueError):
        print("cursorctl: invalid idle seconds: %s" % raw_idle, file=sys.stderr)
        return 1

    handlers = {
        "status": cmd_status,
        "show": cmd_show,
        "hide": cmd_hide,
        "move": cmd_move,
        "click": cmd_click,
        "clickat": cmd_clickat,
        "scroll": cmd_scroll,
        "drag-start": cmd_drag_start,
        "drag-end": cmd_drag_end,
        "drag-cancel": cmd_drag_cancel,
        "label": cmd_label,
        "quit": cmd_quit,
    }
    try:
        handlers[args.cmd](args, session, agent, color, sock)
    except CursorError as e:
        print("cursorctl: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
