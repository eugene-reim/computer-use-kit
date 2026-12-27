#!/usr/bin/env python3
"""Manage the lifecycle of the separate click-through overlay indicator.

The overlay draws a soft colored halo with a thin ownership ring around the
pointer point plus a compact dark label pill showing the agent name and the
OpenCode session title (or an explicit label override). It also shows
user-facing action dynamics: a fading movement trail, per-button click rings
(left, right, middle), directional scroll chevrons, and a dashed drag state with
a final pulse. It draws no second arrow and never moves the shared system
pointer. Screenshots hide the overlay by default, so these effects are
user-facing feedback only.

This CLI is lifecycle and identity only:
  cursorctl.py status
  cursorctl.py show
  cursorctl.py hide
  cursorctl.py label TEXT
  cursorctl.py quit
  [--session ID] [--agent NAME] [--label TEXT] [--idle SECONDS]
  may appear before or after the command.

Manual indicator movement, clicks, scrolls and drag effects are intentionally
not exposed here: the overlay is an indicator, not a second cursor. Only
ui.py, while performing real shared-pointer actions, sends the internal move,
click, scroll and drag commands directly to the daemon Unix socket.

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
import hashlib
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


def cmd_label(args, session, agent, color, sock):
    text = sanitize_label(args.text) or session
    ensure_for(args, session, agent, color, sock)
    check_ok(send_cmd(sock, "label " + text))
    time.sleep(0.05)
    print("label %s" % text)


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
        description="Manage lifecycle and identity of the overlay indicator "
                    "(lifecycle-only; indicator movement/click is internal "
                    "to ui.py real-pointer actions)."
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
