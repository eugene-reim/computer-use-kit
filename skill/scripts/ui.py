#!/usr/bin/env python3
"""High-level UI action helper for the computer-use skill.

Primary workflow: ui.py shot -> Read image -> ui.py click-pixel PX PY.
State is kept per session in /tmp/opencode/computer-use/last-ui-<hash>.json.

Commands:
  ui.py shot [--window XID] [--full] [--max-width W] [--out PATH]
  ui.py click-pixel PX PY [--button left|right|middle] [--double] [--x11-silent] [--no-shot] [--shot]
  ui.py click-at X Y [--button left|right|middle] [--double] [--x11-silent] [--no-shot] [--shot]
  ui.py scroll-pixel PX PY --dy N [--dx N] [--no-shot] [--shot]
  ui.py scroll-at X Y --dy N [--dx N] [--no-shot] [--shot]
  ui.py drag-pixel SX SY EX EY [--ms N] [--no-shot] [--shot]
  ui.py drag-at X1 Y1 X2 Y2 [--ms N] [--no-shot] [--shot]
  ui.py move-pixel PX PY [--ms N] [--no-shot] [--shot]
  ui.py move-at X Y [--ms N] [--no-shot] [--shot]
  ui.py map [--app NAME] [--limit N] [--cv-max N] [--no-ocr] [--no-ax]
            [--no-cv] [--out PATH] [--json]
  ui.py click-map N [--button left|right|middle] [--double] [--no-shot]
            [--shot]
  ui.py highlight-at X Y W H [--padding N] [--grow-ms N] [--hold-ms N] [--fade-ms N]
  ui.py highlight-pixel PX PY PW PH [same options]
  ui.py find TEXT [--app NAME] [--role ROLE] [--index N] [--contains] [--shot]
  ui.py windows
  ui.py active
All commands accept --session ID before or after the command.

Highlight commands are cursor-driven visual selections: they draw an animated
selection rectangle over a screen area found by the model or requested by the
user ("find and highlight") while the real pointer moves like a mouse
selection. The pointer glides to the padded top-left corner (or snaps when the
start is unknown or tiny), then a motion-only kwinpointer move-path carries the
pointer smoothly to the bottom-right over the grow duration while the
highlight and main indicator grow in sync; no button, click, drag, scroll or
key events are sent. highlight-pixel maps a pixel box through the last
explicit ui.py shot state. By default the box is padded 6 pixels on all sides
and extended 4 extra pixels to the right and bottom so it looks like a
selection dragged slightly past the element; --padding N sets the base padding
(0..1024) while the 4-pixel right/bottom extension stays. Root x/y are clamped
to non-negative and must be at most 1000000; the padded width and height must
be at most 8192 each. The default animation grows from the top-left for 500
ms, holds and pulses for 1200 ms, then fades for 300 ms; the pointer remains
at the bottom-right. Explicit highlight commands may auto-start the session
daemon for the start placement. A new highlight replaces the active one, and
hide/quit cancel it; idle auto-hide leaves it running. Screenshots exclude the
highlight by default.

Overlay indicator effects are user-facing feedback only and are sent directly
to the session daemon Unix socket by real pointer actions: clicks play
button-specific pulses, scrolls play directional chevrons, drags animate the
dashed drag state alongside the background kwinpointer process, and moving
leaves a fading trail. Clicks and scrolls glide the real pointer and indicator
smoothly before acting when the daemon reports a positioned start (`state`
has `positioned=1`); unpositioned/fresh state and tiny distances snap, and a
failed glide falls back to an instant move plus the action. Post-ready
move-path failure, timeout or interruption sends best-effort internal
`move-cancel` so the indicator stops at its current animated point. Screenshots
exclude the overlay by default. There is no public manual indicator movement
or click command.
"""
import argparse
import hashlib
import json
import math
import os
import re
import select
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

import cursorctl as cursorctl_lib
import element_map
from session_env import ensure_session_env, session_state_digest

SCRIPT_DIR = Path(__file__).resolve().parent
LOOK = SCRIPT_DIR / "look.py"
XWIN = SCRIPT_DIR / "xwin"
CURSORCTL = SCRIPT_DIR / "cursorctl.py"
KWINPOINTER = SCRIPT_DIR / "kwinpointer"
AX = SCRIPT_DIR / "ax.py"
OCR = SCRIPT_DIR / "ocr.py"
WORK_DIR = Path("/tmp/opencode/computer-use")
BUTTON_X = {"left": 1, "middle": 2, "right": 3}
BUTTON_KWIN = {"left": 272, "right": 273, "middle": 274}
MAX_DRAG_MS = 600000
DRAG_READY_TIMEOUT = 5.0
MAX_MOVE_MS = 600000
MOVE_READY_TIMEOUT = 5.0
GLIDE_MIN_MS = 120
GLIDE_MAX_MS = 260
GLIDE_FULL_DISTANCE = 700.0
GLIDE_SNAP_DISTANCE = 4.0
DEFAULT_HIGHLIGHT_PADDING = 6
HIGHLIGHT_EXTRA_RIGHT_BOTTOM = 4
DEFAULT_HIGHLIGHT_GROW_MS = 500
DEFAULT_HIGHLIGHT_HOLD_MS = 1200
DEFAULT_HIGHLIGHT_FADE_MS = 300
MAX_HIGHLIGHT_PADDING = 1024
MAX_HIGHLIGHT_MS = 600000
MAX_HIGHLIGHT_DIM = 8192
MAX_HIGHLIGHT_COORD = 1000000
META_RE = re.compile(
    r"path=(\S+)\s+root=\((-?\d+),(-?\d+)\)\s+full=(\d+)x(\d+)\s+"
    r"crop=\((-?\d+),(-?\d+),(\d+),(\d+)\)\s+view=(\d+)x(\d+)\s+"
    r"scale=([0-9.]+)"
)


class UIError(Exception):
    pass


def run(args, timeout=30, check=True):
    cmd = [str(a) for a in args]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UIError("timeout after %ss: %s" % (timeout, Path(cmd[0]).name))
    except OSError as e:
        raise UIError("cannot run %s: %s" % (Path(cmd[0]).name, e))
    if check and res.returncode != 0:
        msg = res.stderr.strip() or res.stdout.strip() or ("exit %d" % res.returncode)
        raise UIError("%s failed: %s" % (Path(cmd[0]).name, msg))
    return res


def session_digest(session):
    return hashlib.sha256(session.encode("utf-8")).hexdigest()[:16]


def state_path(session):
    return WORK_DIR / ("last-ui-%s.json" % session_state_digest(session))


def map_paths(session):
    digest = session_digest(session)
    base = WORK_DIR / "maps"
    return (base / ("map-%s.png" % digest),
            base / ("last-map-%s.json" % digest))


def load_state(session):
    p = state_path(session)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        if isinstance(data, dict) and data.get("source") in ("window", "desktop"):
            return data
    except Exception:
        pass
    return None


def save_state(session, state):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    p = state_path(session)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    os.replace(tmp, p)


def parse_look_meta(text):
    m = META_RE.search(text or "")
    if not m:
        return None
    return {
        "path": m.group(1),
        "root_x": int(m.group(2)), "root_y": int(m.group(3)),
        "full_w": int(m.group(4)), "full_h": int(m.group(5)),
        "crop_x": int(m.group(6)), "crop_y": int(m.group(7)),
        "crop_w": int(m.group(8)), "crop_h": int(m.group(9)),
        "view_w": int(m.group(10)), "view_h": int(m.group(11)),
        "scale": float(m.group(12)),
    }


def make_state(source, xid, meta, session):
    st = dict(meta)
    st["source"] = source
    st["xid"] = xid
    st["session"] = session
    st["updated"] = int(time.time())
    return st


def xid_text(xid):
    return ("0x%x" % int(xid)) if xid else "none"


def format_meta(st):
    return (
        "path=%s root=(%d,%d) full=%dx%d crop=(%d,%d,%d,%d) "
        "view=%dx%d scale=%.6f "
        "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale "
        "source=%s xid=%s"
        % (
            st.get("path", ""), st.get("root_x", 0), st.get("root_y", 0),
            st.get("full_w", 0), st.get("full_h", 0),
            st.get("crop_x", 0), st.get("crop_y", 0),
            st.get("crop_w", 0), st.get("crop_h", 0),
            st.get("view_w", 0), st.get("view_h", 0),
            float(st.get("scale", 1.0)), st.get("source", ""),
            xid_text(st.get("xid")),
        )
    )


def active_xid():
    res = run([XWIN, "active"], timeout=5, check=False)
    if res.returncode != 0:
        return None
    tok = res.stdout.strip().split()
    if not tok or tok[0] == "none":
        return None
    try:
        return int(tok[0], 0)
    except ValueError:
        return None


def capture_window(session, xid, max_width=None, out=None):
    cmd = [LOOK, "window", str(xid)]
    if max_width:
        cmd += ["--max-width", str(max_width)]
    if out:
        cmd += ["--out", out]
    res = run(cmd, timeout=30)
    meta = parse_look_meta(res.stdout)
    if not meta:
        raise UIError("look.py window returned no metadata: %s" % res.stdout.strip())
    st = make_state("window", int(xid), meta, session)
    save_state(session, st)
    return st


def capture_desktop(session, max_width=None, out=None):
    cmd = [LOOK, "desktop", "--session", session]
    if max_width:
        cmd += ["--max-width", str(max_width)]
    if out:
        cmd += ["--out", out]
    res = run(cmd, timeout=30)
    meta = parse_look_meta(res.stdout)
    if not meta:
        raise UIError("look.py desktop returned no metadata: %s" % res.stdout.strip())
    st = make_state("desktop", None, meta, session)
    save_state(session, st)
    return st


def cmd_shot(args, session):
    max_width = args.max_width
    if args.window:
        try:
            xid = int(args.window, 0)
        except ValueError:
            raise UIError("--window must be a window id such as 0x2e0000c")
        st = capture_window(session, xid, max_width or 1100, args.out)
    elif args.full:
        st = capture_desktop(session, max_width or 1280, args.out)
    else:
        xid = active_xid()
        if xid:
            st = capture_window(session, xid, max_width or 1100, args.out)
        else:
            st = capture_desktop(session, max_width or 1280, args.out)
    print(format_meta(st))
    return 0


def cursorctl(session, *args, timeout=15, check=True):
    return run([CURSORCTL, "--session", session] + list(args),
               timeout=timeout, check=check)


def _warn_overlay(overlay_error):
    print("ui.py: warning: overlay update failed: %s" % overlay_error,
          file=sys.stderr)


def _overlay_best_effort(fn):
    try:
        fn()
    except UIError as overlay_error:
        _warn_overlay(overlay_error)


def _daemon_reply(resp):
    if not resp.startswith("ok"):
        raise UIError("daemon error: %s" % (resp or "no response"))
    return resp


def _daemon_send_once(sock, command, timeout=1.0):
    try:
        resp = cursorctl_lib.send_cmd(sock, command, timeout=timeout)
    except cursorctl_lib.CursorError as e:
        raise UIError(str(e))
    return _daemon_reply(resp)


def _daemon_cmd_raw(session, command, timeout=1.0):
    """Send one indicator command without starting or retrying the daemon."""
    sock = cursorctl_lib.socket_path(session)
    return _daemon_send_once(sock, command, timeout=timeout)


def _daemon_cmd(session, command, timeout=1.0):
    """Placement command: auto-start the daemon once if unreachable."""
    sock = cursorctl_lib.socket_path(session)
    try:
        resp = cursorctl_lib.send_cmd(sock, command, timeout=timeout)
    except cursorctl_lib.CursorError:
        cursorctl(session, "status")
        return _daemon_send_once(sock, command, timeout)
    return _daemon_reply(resp)


def _daemon_move(session, x, y, ms, timeout=1.0, auto_start=False):
    command = "move %d %d %d" % (int(x), int(y), int(ms))
    if auto_start:
        return _daemon_cmd(session, command, timeout=timeout)
    return _daemon_cmd_raw(session, command, timeout=timeout)


def _daemon_click(session, kind=None):
    command = "click" if kind is None else "click %s" % kind
    return _daemon_cmd_raw(session, command)


def _daemon_scroll(session, dy, dx):
    return _daemon_cmd_raw(
        session, "scroll %s %s" % (number_text(dy), number_text(dx)))


def overlay_move_pulse(session, x, y, kind=None):
    _daemon_move(session, x, y, 0, auto_start=True)
    _daemon_click(session, kind)


def overlay_scroll(session, x, y, dy, dx):
    _daemon_move(session, x, y, 0, auto_start=True)
    _daemon_scroll(session, dy, dx)


def _daemon_state(session, timeout=1.0):
    """Read the indicator position raw without starting the daemon.

    Returns (x, y) only when the daemon reports positioned=1; an unpositioned
    daemon (positioned=0 or an older reply without the field) returns None so
    callers snap instead of starting from the hidden fallback point.
    """
    sock = cursorctl_lib.socket_path(session)
    try:
        resp = cursorctl_lib.send_cmd(sock, "state", timeout=timeout)
    except cursorctl_lib.CursorError as e:
        raise UIError(str(e))
    if not resp or resp.startswith("err"):
        raise UIError("daemon error: %s" % (resp or "no response"))
    fields = {}
    for tok in resp.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            fields[k] = v
    try:
        x = int(round(float(fields["x"])))
        y = int(round(float(fields["y"])))
    except (KeyError, ValueError):
        raise UIError("invalid daemon state: %s" % resp)
    if fields.get("positioned") != "1":
        return None
    return x, y


def _shared_pointer_action(session, endpoint_x, endpoint_y, action,
                           overlay=None):
    action()
    if overlay is None:
        overlay = lambda: overlay_move_pulse(session, endpoint_x, endpoint_y)
    _overlay_best_effort(overlay)


def number_text(value):
    value = float(value)
    if value.is_integer():
        return str(int(value))
    return "%g" % value


def check_scroll_deltas(dy, dx):
    dy = float(dy)
    dx = float(dx)
    if not math.isfinite(dy) or not math.isfinite(dx):
        raise UIError("scroll deltas must be finite numbers")
    if dy == 0.0 and dx == 0.0:
        raise UIError("scroll requires a nonzero --dy or --dx")
    return dy, dx


def check_drag_ms(ms):
    ms = int(ms)
    if ms < 0 or ms > MAX_DRAG_MS:
        raise UIError("--ms must be between 0 and %d" % MAX_DRAG_MS)
    return ms


def check_move_ms(ms):
    ms = int(ms)
    if ms < 0 or ms > MAX_MOVE_MS:
        raise UIError("--ms must be between 0 and %d" % MAX_MOVE_MS)
    return ms


def glide_duration(sx, sy, tx, ty):
    distance = math.hypot(float(tx) - float(sx), float(ty) - float(sy))
    if distance <= GLIDE_SNAP_DISTANCE:
        return 0
    scale = min(distance / GLIDE_FULL_DISTANCE, 1.0)
    return int(round(GLIDE_MIN_MS + (GLIDE_MAX_MS - GLIDE_MIN_MS) * scale))


def _instant_pointer_move(x, y):
    run([KWINPOINTER, "move", str(int(x)), str(int(y)), "0"], timeout=10)


def shared_pointer_click(session, x, y, button, count):
    tx = int(x)
    ty = int(y)
    glided = _glide_before_action(session, tx, ty)

    def action():
        if not glided:
            _instant_pointer_move(tx, ty)
            time.sleep(0.18)
        code = BUTTON_KWIN[button]
        if count >= 2:
            run([KWINPOINTER, "click", str(code)], timeout=10)
            time.sleep(0.08)
            run([KWINPOINTER, "click", str(code)], timeout=10)
        else:
            run([KWINPOINTER, "click", str(code)], timeout=10)

    _shared_pointer_action(
        session, tx, ty, action,
        lambda: overlay_move_pulse(session, tx, ty, button))


def shared_pointer_scroll(session, x, y, dy, dx):
    dy, dx = check_scroll_deltas(dy, dx)
    tx = int(x)
    ty = int(y)
    glided = _glide_before_action(session, tx, ty)

    def action():
        if not glided:
            _instant_pointer_move(tx, ty)
            time.sleep(0.18)
        run([KWINPOINTER, "scroll", number_text(dy), number_text(dx)],
            timeout=10)

    _shared_pointer_action(
        session, tx, ty, action,
        lambda: overlay_scroll(session, tx, ty, dy, dx))


def _wait_drag_process(proc, timeout):
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise UIError("timeout after %ss: kwinpointer" % timeout)
    except OSError as e:
        raise UIError("cannot run kwinpointer: %s" % e)
    if proc.returncode != 0:
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        msg = (err or out or "").strip() or ("exit %d" % proc.returncode)
        raise UIError("kwinpointer failed: %s" % msg)


def _read_drag_ready(proc, timeout):
    stream = getattr(proc, "stdout", None)
    if stream is None:
        return False
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UIError(
                "timeout after %ss waiting for kwinpointer ready" % timeout)
        try:
            readable, _, _ = select.select([stream], [], [], remaining)
        except (OSError, ValueError) as e:
            raise UIError("cannot read kwinpointer ready: %s" % e)
        if not readable:
            raise UIError(
                "timeout after %ss waiting for kwinpointer ready" % timeout)
        line = stream.readline()
        if line == "":
            return False
        if line.strip() == "ready":
            return True
        raise UIError(
            "unexpected kwinpointer ready output: %s" % line.strip())


def _run_move_path(session, sx, sy, tx, ty, ms):
    cmd = [
        str(KWINPOINTER), "move-path", str(int(sx)), str(int(sy)),
        str(int(tx)), str(int(ty)), str(int(ms)), "--ready",
    ]
    proc = None
    daemon_move_sent = False
    try:
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True)
        except OSError as e:
            raise UIError("cannot run kwinpointer: %s" % e)
        started = time.monotonic()
        total_timeout = max(10.0, ms / 1000.0 + 10.0)
        early = proc.poll()
        if early is not None and early != 0:
            remaining = total_timeout - (time.monotonic() - started)
            _wait_drag_process(proc, max(0.1, remaining))
        if not _read_drag_ready(proc, MOVE_READY_TIMEOUT):
            remaining = total_timeout - (time.monotonic() - started)
            _wait_drag_process(proc, max(0.1, remaining))
            raise UIError("kwinpointer exited before ready")
        try:
            _daemon_move(session, tx, ty, ms)
            daemon_move_sent = True
        except UIError as overlay_error:
            _warn_overlay(overlay_error)
        remaining = total_timeout - (time.monotonic() - started)
        _wait_drag_process(proc, max(0.1, remaining))
    except BaseException:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=2)
            except BaseException:
                pass
        if daemon_move_sent:
            _overlay_best_effort(
                lambda: _daemon_cmd_raw(session, "move-cancel"))
        raise

def _glide_before_action(session, tx, ty):
    """Glide real pointer and indicator to target before an action.

    Returns True when the pointer reached the target via move-path. Returns
    False when the caller must perform an instant pointer move instead.
    """
    try:
        start = _daemon_state(session)
    except UIError:
        return False
    if start is None:
        return False
    sx, sy = start
    ms = glide_duration(sx, sy, tx, ty)
    if ms <= 0:
        return False
    try:
        _run_move_path(session, sx, sy, tx, ty, ms)
    except UIError as glide_error:
        print(
            "ui.py: warning: pointer glide failed; using instant move: %s"
            % glide_error, file=sys.stderr)
        return False
    return True

def shared_pointer_move(session, x, y, ms):
    ms = check_move_ms(ms)
    tx = int(round(x))
    ty = int(round(y))
    start = None
    if ms > 0:
        try:
            start = _daemon_state(session)
        except UIError:
            start = None
    if ms <= 0 or start is None:
        _instant_pointer_move(tx, ty)
        _overlay_best_effort(
            lambda: _daemon_move(session, tx, ty, 0, auto_start=True))
        return tx, ty, 0
    sx, sy = start
    _run_move_path(session, sx, sy, tx, ty, ms)
    return sx, sy, ms

def shared_pointer_drag(session, x1, y1, x2, y2, ms):
    ms = check_drag_ms(ms)
    cmd = [
        str(KWINPOINTER), "drag", str(int(x1)), str(int(y1)),
        str(int(x2)), str(int(y2)), str(ms), "--ready",
    ]
    proc = None
    overlay_started = False
    overlay_dirty = False
    try:
        try:
            _daemon_move(session, x1, y1, 0, auto_start=True)
            overlay_dirty = True
            _daemon_cmd_raw(session, "drag-start")
            overlay_started = True
        except UIError as overlay_error:
            _warn_overlay(overlay_error)
            if overlay_dirty and not overlay_started:
                _overlay_best_effort(
                    lambda: _daemon_cmd_raw(session, "drag-cancel"))
                overlay_dirty = False
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True)
        except OSError as e:
            raise UIError("cannot run kwinpointer: %s" % e)
        drag_started = time.monotonic()
        total_timeout = max(10.0, ms / 1000.0 + 10.0)
        early = proc.poll()
        if early is not None and early != 0:
            remaining = total_timeout - (time.monotonic() - drag_started)
            _wait_drag_process(proc, max(0.1, remaining))
        if not _read_drag_ready(proc, DRAG_READY_TIMEOUT):
            remaining = total_timeout - (time.monotonic() - drag_started)
            _wait_drag_process(proc, max(0.1, remaining))
            raise UIError("kwinpointer exited before ready")
        if overlay_started:
            try:
                _daemon_move(session, x2, y2, ms)
            except UIError as overlay_error:
                _warn_overlay(overlay_error)
        remaining = total_timeout - (time.monotonic() - drag_started)
        _wait_drag_process(proc, max(0.1, remaining))
    except BaseException:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
        if overlay_dirty or overlay_started:
            _overlay_best_effort(
                lambda: _daemon_cmd_raw(session, "drag-cancel"))
        raise
    if overlay_started:
        try:
            _daemon_cmd_raw(session, "drag-end")
        except UIError as overlay_error:
            _warn_overlay(overlay_error)
            _overlay_best_effort(
                lambda: _daemon_cmd_raw(session, "drag-cancel"))


def hittest(x, y):
    res = run([XWIN, "hittest", str(int(x)), str(int(y))],
              timeout=5, check=False)
    if res.returncode != 0:
        raise UIError("xwin hittest failed: %s" % res.stderr.strip())
    line = res.stdout.strip()
    if not line or line == "none":
        return None
    m = re.match(
        r"^(0x[0-9a-fA-F]+) root=(-?\d+),(-?\d+) local=(-?\d+),(-?\d+) "
        r"geom=(\d+)x(\d+) name=(.*) wmclass=(.*)$", line)
    if not m:
        return None
    return {
        "xid": int(m.group(1), 16),
        "root_x": int(m.group(2)), "root_y": int(m.group(3)),
        "local_x": int(m.group(4)), "local_y": int(m.group(5)),
        "width": int(m.group(6)), "height": int(m.group(7)),
        "name": m.group(8), "wmclass": m.group(9),
    }


def emit_changed_result(session, res_stdout, source, xid, persist=True):
    lines = [ln for ln in res_stdout.strip().splitlines() if ln.strip()]
    changed_line = next((ln for ln in lines if ln.startswith("changed=")), "")
    meta = parse_look_meta(res_stdout)
    if meta:
        st = make_state(source, xid, meta, session)
        if persist:
            save_state(session, st)
        print(format_meta(st))
        if changed_line:
            print(changed_line)
        return st, changed_line
    if changed_line:
        print(changed_line)
    return None, changed_line


def post_shot(session, state, source, xid, pre_active, max_width=None, out=None):
    if source == "window" and xid:
        cmd = [LOOK, "changed", str(xid), "--max-width",
               str(max_width or 1100), "--session", session]
        if out:
            cmd += ["--out", out]
        res = run(cmd, timeout=30, check=False)
        if res.returncode == 0:
            st, changed_line = emit_changed_result(
                session, res.stdout, "window", int(xid), persist=False)
            post_active = active_xid()
            if changed_line.startswith("changed=no") and post_active and \
                    post_active != pre_active:
                return capture_new_window(session, post_active, max_width, out)
            if state is not None:
                print("click-state=unchanged")
                return state
            return st
        # The captured window closed; replace stale state with a fresh
        # desktop capture rather than switching to an unrelated window.
        print("window-closed xid=%s" % xid_text(xid))
        return capture_desktop(session, max_width or 1280, out)
    # Desktop source. Diff output is only for verification and must not
    # replace the explicit shot state used by click-pixel.
    cmd = [LOOK, "changed", "desktop", "--max-width", str(max_width or 1280),
           "--session", session]
    if out:
        cmd += ["--out", out]
    res = run(cmd, timeout=30)
    persist = state is None
    st, changed_line = emit_changed_result(
        session, res.stdout, "desktop", None, persist=persist)
    post_active = active_xid()
    if changed_line.startswith("changed=no") and post_active and \
            post_active != pre_active:
        return capture_new_window(session, post_active, max_width, out)
    if persist:
        return st
    print("click-state=unchanged")
    return state


def capture_new_window(session, xid, max_width=None, out=None):
    st = capture_window(session, xid, max_width, out)
    print(format_meta(st))
    print("new-window xid=%s" % xid_text(xid))
    return st


def _state_scale(state):
    raw_scale = state.get("scale")
    if raw_scale is None:
        return 1.0
    try:
        scale = float(raw_scale)
    except (TypeError, ValueError):
        raise UIError("invalid state scale")
    if not math.isfinite(scale) or scale <= 0.0:
        raise UIError("invalid state scale")
    return scale


def compute_pixel(state, px, py):
    scale = _state_scale(state)
    vw = int(state.get("view_w") or 0)
    vh = int(state.get("view_h") or 0)
    if px < 0 or py < 0 or px >= vw or py >= vh:
        raise UIError("pixel %s,%s outside last shot view %dx%d" % (px, py, vw, vh))
    local_x = state["crop_x"] + px / scale
    local_y = state["crop_y"] + py / scale
    root_x = state["root_x"] + local_x
    root_y = state["root_y"] + local_y
    return int(round(local_x)), int(round(local_y)), int(round(root_x)), int(round(root_y))


def do_shot_after(args):
    return not getattr(args, "no_shot", False)


def _x11_window_click(session, xid, lx, ly, sx, sy, button, count):
    run([XWIN, "click", str(xid), str(lx), str(ly),
         "button=%d" % BUTTON_X[button], "count=%d" % count], timeout=10)
    _overlay_best_effort(
        lambda: overlay_move_pulse(session, sx, sy, button))
    print("click method=x11 xid=0x%x local=%d,%d root=%d,%d button=%s count=%d"
          % (int(xid), lx, ly, sx, sy, button, count))


def _x11_hit_click(session, sx, sy, button, count):
    hit = hittest(sx, sy)
    if not hit:
        return False
    run([XWIN, "click", str(hit["xid"]), str(hit["local_x"]),
         str(hit["local_y"]), "button=%d" % BUTTON_X[button],
         "count=%d" % count], timeout=10)
    _overlay_best_effort(
        lambda: overlay_move_pulse(session, sx, sy, button))
    print("click method=x11 xid=0x%x local=%d,%d root=%d,%d button=%s count=%d"
          % (hit["xid"], hit["local_x"], hit["local_y"], sx, sy,
             button, count))
    return True


def _shared_click(session, sx, sy, button, count):
    shared_pointer_click(session, sx, sy, button, count)
    print("click method=shared-pointer root=%d,%d button=%s count=%d "
          "pointer_left=%d,%d"
          % (sx, sy, button, count, sx, sy))


def cmd_click_pixel(args, session):
    state = load_state(session)
    if not state:
        raise UIError("no previous shot for this session; run ui.py shot first")
    lx, ly, sx, sy = compute_pixel(state, args.px, args.py)
    button = args.button
    count = 2 if args.double else 1
    x11_silent = getattr(args, "x11_silent", False)
    pre_active = active_xid() if do_shot_after(args) else None
    if state.get("source") == "window" and state.get("xid"):
        xid = int(state["xid"])
        if x11_silent:
            _x11_window_click(session, xid, lx, ly, sx, sy, button, count)
        else:
            _shared_click(session, sx, sy, button, count)
        if do_shot_after(args):
            post_shot(session, state, "window", xid, pre_active)
        return 0
    if x11_silent and _x11_hit_click(session, sx, sy, button, count):
        pass
    else:
        _shared_click(session, sx, sy, button, count)
    if do_shot_after(args):
        post_shot(session, state, "desktop", None, pre_active)
    return 0


def cmd_click_at(args, session):
    x = int(round(args.x))
    y = int(round(args.y))
    button = args.button
    count = 2 if args.double else 1
    x11_silent = getattr(args, "x11_silent", False)
    state = load_state(session)
    pre_active = active_xid() if do_shot_after(args) else None
    if x11_silent and _x11_hit_click(session, x, y, button, count):
        pass
    else:
        _shared_click(session, x, y, button, count)
    if do_shot_after(args):
        if state and state.get("source") == "window" and state.get("xid"):
            post_shot(session, state, "window", int(state["xid"]), pre_active)
        else:
            post_shot(session, state, "desktop", None, pre_active)
    return 0


def _post_shot_for_state(args, session, state, source, xid, pre_active):
    if not do_shot_after(args):
        return
    if source == "window" and xid:
        post_shot(session, state, "window", int(xid), pre_active)
    else:
        post_shot(session, state, "desktop", None, pre_active)


def cmd_scroll_pixel(args, session):
    dy, dx = check_scroll_deltas(args.dy, args.dx)
    state = load_state(session)
    if not state:
        raise UIError("no previous shot for this session; run ui.py shot first")
    _, _, sx, sy = compute_pixel(state, args.px, args.py)
    source = "window" if (
        state.get("source") == "window" and state.get("xid")) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    shared_pointer_scroll(session, sx, sy, dy, dx)
    print("scroll method=shared-pointer root=%d,%d dy=%s dx=%s "
          "pointer_left=%d,%d"
          % (sx, sy, number_text(dy), number_text(dx), sx, sy))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0


def cmd_scroll_at(args, session):
    dy, dx = check_scroll_deltas(args.dy, args.dx)
    x = int(round(args.x))
    y = int(round(args.y))
    state = load_state(session)
    source = "window" if (
        state and state.get("source") == "window" and state.get("xid")
    ) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    shared_pointer_scroll(session, x, y, dy, dx)
    print("scroll method=shared-pointer root=%d,%d dy=%s dx=%s "
          "pointer_left=%d,%d"
          % (x, y, number_text(dy), number_text(dx), x, y))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0


def cmd_drag_pixel(args, session):
    ms = check_drag_ms(args.ms)
    state = load_state(session)
    if not state:
        raise UIError("no previous shot for this session; run ui.py shot first")
    _, _, sx, sy = compute_pixel(state, args.sx, args.sy)
    _, _, ex, ey = compute_pixel(state, args.ex, args.ey)
    source = "window" if (
        state.get("source") == "window" and state.get("xid")) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    shared_pointer_drag(session, sx, sy, ex, ey, ms)
    print("drag method=shared-pointer start=%d,%d end=%d,%d ms=%d "
          "pointer_left=%d,%d"
          % (sx, sy, ex, ey, ms, ex, ey))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0


def cmd_drag_at(args, session):
    ms = check_drag_ms(args.ms)
    x1 = int(round(args.x1))
    y1 = int(round(args.y1))
    x2 = int(round(args.x2))
    y2 = int(round(args.y2))
    state = load_state(session)
    source = "window" if (
        state and state.get("source") == "window" and state.get("xid")
    ) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    shared_pointer_drag(session, x1, y1, x2, y2, ms)
    print("drag method=shared-pointer start=%d,%d end=%d,%d ms=%d "
          "pointer_left=%d,%d"
          % (x1, y1, x2, y2, ms, x2, y2))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0


def cmd_move_pixel(args, session):
    ms = check_move_ms(args.ms)
    state = load_state(session)
    if not state:
        raise UIError("no previous shot for this session; run ui.py shot first")
    _, _, tx, ty = compute_pixel(state, args.px, args.py)
    source = "window" if (
        state.get("source") == "window" and state.get("xid")) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    sx, sy, move_ms = shared_pointer_move(session, tx, ty, ms)
    print("move method=shared-pointer start=%d,%d end=%d,%d ms=%d "
          "pointer_left=%d,%d"
          % (sx, sy, tx, ty, move_ms, tx, ty))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0

def cmd_move_at(args, session):
    ms = check_move_ms(args.ms)
    tx = int(round(args.x))
    ty = int(round(args.y))
    state = load_state(session)
    source = "window" if (
        state and state.get("source") == "window" and state.get("xid")
    ) else "desktop"
    xid = int(state["xid"]) if source == "window" else None
    pre_active = active_xid() if do_shot_after(args) else None
    sx, sy, move_ms = shared_pointer_move(session, tx, ty, ms)
    print("move method=shared-pointer start=%d,%d end=%d,%d ms=%d "
          "pointer_left=%d,%d"
          % (sx, sy, tx, ty, move_ms, tx, ty))
    _post_shot_for_state(args, session, state, source, xid, pre_active)
    return 0


def map_ax_app(state, explicit_app):
    if explicit_app:
        return explicit_app
    if state.get("source") != "window" or not state.get("xid"):
        return None
    xid = state.get("xid")
    try:
        xid_arg = str(int(str(xid), 0))
    except ValueError:
        xid_arg = str(xid)
    try:
        info = run([XWIN, "info", xid_arg], timeout=5, check=False)
    except UIError:
        return None
    if info.returncode != 0 or not info.stdout.strip():
        return None
    m = re.search(r"wmclass=(.*)", info.stdout)
    wmcls = m.group(1).strip() if m else ""
    if not wmcls:
        return None
    try:
        apps = run([AX, "apps"], timeout=15, check=False)
    except UIError:
        return None
    if apps.returncode != 0:
        return None
    candidates = {wmcls.casefold()}
    for part in wmcls.split("/"):
        part = part.strip()
        if part:
            candidates.add(part.casefold())
    for line in apps.stdout.splitlines():
        if not line.startswith("app="):
            continue
        name = line[4:].strip()
        if name and name.casefold() in candidates:
            return name
    return None


def cmd_map(args, session):
    state = load_state(session)
    if state is None:
        raise UIError("no previous shot for this session; run ui.py shot first")
    if args.limit < 1:
        raise UIError("--limit must be >= 1")
    if args.cv_max < 0:
        raise UIError("--cv-max must be >= 0")
    try:
        with Image.open(state["path"]) as src:
            image = src.copy()
    except OSError:
        raise UIError("screenshot not found: %s" % state["path"])

    ax_status = "off"
    ocr_status = "off"
    cv_status = "off"
    ax_els = []
    ocr_els = []
    cv_els = []
    ax_skipped = 0
    ax_unlocated = 0

    if not args.no_ocr:
        try:
            res = run([OCR, "image", state["path"], "--json"],
                      timeout=60, check=False)
            if res.returncode != 0:
                raise UIError(
                    res.stderr.strip() or res.stdout.strip()
                    or "exit %d" % res.returncode)
            data = json.loads(res.stdout)
            ocr_els = element_map.ocr_elements(data, state)
            ocr_status = "on"
        except Exception as e:
            print("ui.py: warning: ocr unavailable: %s" % e,
                  file=sys.stderr)
            ocr_status = "unavailable"
            ocr_els = []

    if not args.no_ax:
        try:
            app = map_ax_app(state, args.app)
            cmd = [AX, "list", "--limit", "300"]
            if app:
                cmd += ["--app", app]
            res = run(cmd, timeout=30, check=False)
            if res.returncode != 0 or not res.stdout.strip():
                raise UIError(
                    res.stderr.strip() or res.stdout.strip()
                    or "exit %d" % res.returncode)
            ax_els, ax_skipped, ax_unlocated = element_map.ax_elements(
                res.stdout, state)
            ax_status = "on"
        except UIError as e:
            print("ui.py: warning: ax unavailable: %s" % e,
                  file=sys.stderr)
            ax_status = "unavailable"
            ax_els = []
            ax_skipped = 0
            ax_unlocated = 0

    if not args.no_cv:
        try:
            cv_els = element_map.cv_elements(image, state, args.cv_max)
            cv_status = "on"
        except Exception as e:
            print("ui.py: warning: cv unavailable: %s" % e,
                  file=sys.stderr)
            cv_status = "unavailable"
            cv_els = []

    elements, truncated = element_map.combine_elements(
        ax_els, ocr_els, cv_els, args.limit)
    counters = {
        "elements": len(elements),
        "truncated": truncated,
        "ax": ax_status,
        "ax_skipped": ax_skipped,
        "ax_unlocated": ax_unlocated,
        "ocr": ocr_status,
        "cv": cv_status,
    }
    default_overlay, map_path = map_paths(session)
    overlay_path = Path(args.out) if args.out else default_overlay
    try:
        overlay_path.parent.mkdir(parents=True, exist_ok=True)
        element_map.annotate_image(image, elements).save(
            overlay_path, "PNG")
    except OSError as e:
        raise UIError("cannot write overlay: %s" % e)
    doc = element_map.build_map_document(
        state, session, int(time.time()), str(overlay_path), elements,
        counters)
    map_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = map_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True))
    os.replace(tmp, map_path)
    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print(element_map.format_map_text(doc, str(map_path)))
    return 0


def cmd_click_map(args, session):
    state = load_state(session)
    if state is None:
        raise UIError("no previous shot for this session; run ui.py shot first")
    _overlay, map_path = map_paths(session)
    try:
        doc = json.loads(map_path.read_text())
    except (OSError, ValueError):
        raise UIError(
            "no element map for this session; run ui.py map first")
    if not isinstance(doc, dict):
        raise UIError(
            "no element map for this session; run ui.py map first")
    if not element_map.state_matches(doc.get("state"), state):
        raise UIError("element map is stale; run ui.py map first")
    elements = doc.get("elements") or []
    index = args.index
    if index < 1 or index > len(elements):
        raise UIError(
            "element %d out of range (1..%d); run ui.py map first"
            % (index, len(elements)))
    el = elements[index - 1]
    center = el.get("center") or {}
    px = float(center["px"])
    py = float(center["py"])
    print('map-element index=%d src=%s kind=%s label="%s" px=%d,%d'
          % (index, el.get("source", ""), el.get("kind", ""),
             element_map.text_label(el.get("label", "")),
             int(round(px)), int(round(py))))
    click_args = argparse.Namespace(
        px=px, py=py, button=args.button, double=args.double,
        x11_silent=False, no_shot=args.no_shot, shot=args.shot)
    return cmd_click_pixel(click_args, session)


def check_highlight_box(x, y, w, h):
    values = []
    for value, label in ((x, "x"), (y, "y"), (w, "width"), (h, "height")):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise UIError("highlight %s must be a finite number" % label)
        if not math.isfinite(number):
            raise UIError("highlight %s must be a finite number" % label)
        values.append(int(round(number)))
    xi, yi, wi, hi = values
    if wi <= 0 or hi <= 0:
        raise UIError("highlight width and height must be positive")
    if wi > MAX_HIGHLIGHT_DIM or hi > MAX_HIGHLIGHT_DIM:
        raise UIError(
            "highlight width and height must be at most %d"
            % MAX_HIGHLIGHT_DIM)
    if xi > MAX_HIGHLIGHT_COORD or yi > MAX_HIGHLIGHT_COORD:
        raise UIError(
            "highlight x and y must be at most %d" % MAX_HIGHLIGHT_COORD)
    return xi, yi, wi, hi


def _highlight_int(value, label, minimum, maximum):
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise UIError("%s must be an integer" % label)
        number = int(value)
    else:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise UIError("%s must be an integer" % label)
    if number < minimum or number > maximum:
        raise UIError(
            "%s must be between %d and %d" % (label, minimum, maximum))
    return number


def check_highlight_options(padding=None, grow_ms=None, hold_ms=None,
                            fade_ms=None):
    if padding is None:
        padding = DEFAULT_HIGHLIGHT_PADDING
    if grow_ms is None:
        grow_ms = DEFAULT_HIGHLIGHT_GROW_MS
    if hold_ms is None:
        hold_ms = DEFAULT_HIGHLIGHT_HOLD_MS
    if fade_ms is None:
        fade_ms = DEFAULT_HIGHLIGHT_FADE_MS
    pad = _highlight_int(
        padding, "--padding", 0, MAX_HIGHLIGHT_PADDING)
    grow = _highlight_int(
        grow_ms, "--grow-ms", 0, MAX_HIGHLIGHT_MS)
    hold = _highlight_int(
        hold_ms, "--hold-ms", 0, MAX_HIGHLIGHT_MS)
    fade = _highlight_int(
        fade_ms, "--fade-ms", 0, MAX_HIGHLIGHT_MS)
    return pad, grow, hold, fade


def pad_highlight_box(x, y, w, h, padding=DEFAULT_HIGHLIGHT_PADDING):
    pad = _highlight_int(
        padding, "--padding", 0, MAX_HIGHLIGHT_PADDING)
    xi, yi, wi, hi = int(x), int(y), int(w), int(h)
    if wi <= 0 or hi <= 0:
        raise UIError("highlight width and height must be positive")
    if xi > MAX_HIGHLIGHT_COORD or yi > MAX_HIGHLIGHT_COORD:
        raise UIError(
            "highlight x and y must be at most %d" % MAX_HIGHLIGHT_COORD)
    x0 = xi - pad
    y0 = yi - pad
    x1 = xi + wi + pad + HIGHLIGHT_EXTRA_RIGHT_BOTTOM
    y1 = yi + hi + pad + HIGHLIGHT_EXTRA_RIGHT_BOTTOM
    if x0 < 0:
        x0 = 0
    if y0 < 0:
        y0 = 0
    if x0 > MAX_HIGHLIGHT_COORD or y0 > MAX_HIGHLIGHT_COORD:
        raise UIError(
            "highlight x and y must be at most %d" % MAX_HIGHLIGHT_COORD)
    pw = x1 - x0
    ph = y1 - y0
    if pw <= 0 or ph <= 0:
        raise UIError("highlight box is outside visible area")
    if pw > MAX_HIGHLIGHT_DIM or ph > MAX_HIGHLIGHT_DIM:
        raise UIError(
            "padded highlight box must be at most %dx%d"
            % (MAX_HIGHLIGHT_DIM, MAX_HIGHLIGHT_DIM))
    return x0, y0, pw, ph


def compute_pixel_box(state, px, py, pw, ph):
    nums = []
    for value, label in ((px, "px"), (py, "py"),
                         (pw, "pixel width"), (ph, "pixel height")):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise UIError("%s must be a finite number" % label)
        if not math.isfinite(number):
            raise UIError("%s must be a finite number" % label)
        nums.append(number)
    px, py, pw, ph = nums
    if pw <= 0.0 or ph <= 0.0:
        raise UIError("highlight pixel width and height must be positive")
    scale = _state_scale(state)
    vw = int(state.get("view_w") or 0)
    vh = int(state.get("view_h") or 0)
    if px < 0.0 or py < 0.0 or px >= vw or py >= vh:
        raise UIError(
            "pixel %g,%g outside last shot view %dx%d" % (px, py, vw, vh))
    if px + pw > vw + 1e-9 or py + ph > vh + 1e-9:
        raise UIError(
            "highlight box %g,%g %gx%g outside last shot view %dx%d"
            % (px, py, pw, ph, vw, vh))
    root_x = float(state.get("root_x") or 0)
    root_y = float(state.get("root_y") or 0)
    crop_x = float(state.get("crop_x") or 0)
    crop_y = float(state.get("crop_y") or 0)
    x0 = int(round(root_x + crop_x + px / scale))
    y0 = int(round(root_y + crop_y + py / scale))
    x1 = int(round(root_x + crop_x + (px + pw) / scale))
    y1 = int(round(root_y + crop_y + (py + ph) / scale))
    width = max(1, x1 - x0)
    height = max(1, y1 - y0)
    return x0, y0, width, height


def _daemon_highlight(session, x, y, w, h, grow_ms, hold_ms, fade_ms):
    command = "highlight %d %d %d %d %d %d %d" % (
        int(x), int(y), int(w), int(h),
        int(grow_ms), int(hold_ms), int(fade_ms))
    return _daemon_cmd_raw(session, command, timeout=2.0)


def _run_highlight_move_path(session, sx, sy, tx, ty, w, h, grow_ms,
                             hold_ms, fade_ms):
    cmd = [
        str(KWINPOINTER), "move-path", str(int(sx)), str(int(sy)),
        str(int(tx)), str(int(ty)), str(int(grow_ms)), "--ready",
    ]
    proc = None
    try:
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True)
        except OSError as e:
            raise UIError("cannot run kwinpointer: %s" % e)
        started = time.monotonic()
        total_timeout = max(10.0, grow_ms / 1000.0 + 10.0)
        early = proc.poll()
        if early is not None and early != 0:
            remaining = total_timeout - (time.monotonic() - started)
            _wait_drag_process(proc, max(0.1, remaining))
        if not _read_drag_ready(proc, MOVE_READY_TIMEOUT):
            remaining = total_timeout - (time.monotonic() - started)
            _wait_drag_process(proc, max(0.1, remaining))
            raise UIError("kwinpointer exited before ready")
        _daemon_highlight(session, sx, sy, w, h, grow_ms, hold_ms, fade_ms)
        _daemon_move(session, tx, ty, grow_ms)
        remaining = total_timeout - (time.monotonic() - started)
        _wait_drag_process(proc, max(0.1, remaining))
    except BaseException:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=2)
            except BaseException:
                pass
        _overlay_best_effort(
            lambda: _daemon_cmd_raw(session, "highlight-cancel"))
        _overlay_best_effort(
            lambda: _daemon_cmd_raw(session, "move-cancel"))
        raise


def _emit_highlight(session, raw_box, padding=None, grow_ms=None,
                    hold_ms=None, fade_ms=None):
    pad, grow, hold, fade = check_highlight_options(
        padding, grow_ms, hold_ms, fade_ms)
    x, y, w, h = check_highlight_box(*raw_box)
    rx, ry, rw, rh = pad_highlight_box(x, y, w, h, pad)
    if not _glide_before_action(session, rx, ry):
        _instant_pointer_move(rx, ry)
        _daemon_move(session, rx, ry, 0, auto_start=True)
    _run_highlight_move_path(
        session, rx, ry, rx + rw, ry + rh, rw, rh, grow, hold, fade)
    print("highlight root=%d,%d,%d,%d grow_ms=%d hold_ms=%d fade_ms=%d"
          % (rx, ry, rw, rh, grow, hold, fade))
    return 0


def cmd_highlight_at(args, session):
    return _emit_highlight(
        session,
        (args.x, args.y, args.w, args.h),
        getattr(args, "padding", None),
        getattr(args, "grow_ms", None),
        getattr(args, "hold_ms", None),
        getattr(args, "fade_ms", None))


def cmd_highlight_pixel(args, session):
    state = load_state(session)
    if not state:
        raise UIError("no previous shot for this session; run ui.py shot first")
    raw_box = compute_pixel_box(
        state, args.px, args.py, args.pw, args.ph)
    return _emit_highlight(
        session,
        raw_box,
        getattr(args, "padding", None),
        getattr(args, "grow_ms", None),
        getattr(args, "hold_ms", None),
        getattr(args, "fade_ms", None))


def cmd_find(args, session):
    cmd = [AX, "click", args.text]
    if args.app:
        cmd += ["--app", args.app]
    if args.role:
        cmd += ["--role", args.role]
    if args.index is not None:
        cmd += ["--index", str(args.index)]
    if args.contains:
        cmd.append("--contains")
    res = run(cmd, timeout=30, check=False)
    if res.stdout.strip():
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr.strip():
            print(res.stderr.strip(), file=sys.stderr)
        return res.returncode
    line = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
    m = re.search(r"extents=(-?\d+),(-?\d+),(\d+),(\d+)", line)
    if m:
        ex, ey, ew, eh = (int(m.group(i)) for i in range(1, 5))
        if ew > 0 and eh > 0 and (ex > 0 or ey > 0):
            cx = int(round(ex + ew / 2.0))
            cy = int(round(ey + eh / 2.0))
            _overlay_best_effort(
                lambda: overlay_move_pulse(session, cx, cy))
            print("overlay root=%d,%d" % (cx, cy))
        else:
            print("overlay=skipped extents_invalid")
    if args.shot:
        state = load_state(session)
        pre_active = active_xid()
        if state and state.get("source") == "window" and state.get("xid"):
            post_shot(session, state, "window", int(state["xid"]), pre_active)
        else:
            post_shot(session, state, "desktop", None, pre_active)
    return 0


def cmd_windows(args, session):
    res = run([XWIN, "list"], timeout=5)
    for line in res.stdout.splitlines():
        m = re.match(
            r"^(0x[0-9a-fA-F]+) class=(\d+) geom=(-?\d+),(-?\d+) "
            r"(\d+)x(\d+) name=(.*) wmclass=(.*)$", line)
        if not m:
            continue
        xid, cls, x, y, w, h, name, wmcls = m.groups()
        if cls != "1":
            continue
        if not name and not wmcls:
            continue
        low = (name + " " + wmcls).casefold()
        if "xwaylandvideobridge" in low or \
                "wayland to x recording bridge" in low:
            continue
        if int(w) < 10 or int(h) < 10:
            continue
        print("x11 %s geom=%s,%s %sx%s class=%s name=%s"
              % (xid, x, y, w, h, wmcls or "-", name or "-"))
    ares = run([AX, "apps"], timeout=15, check=False)
    if ares.returncode == 0:
        for line in ares.stdout.splitlines():
            if line.startswith("app="):
                print("ax-app %s" % line[4:])
    return 0


def cmd_active(args, session):
    xid = active_xid()
    if not xid:
        print("active=none fallback=desktop")
        return 0
    res = run([XWIN, "info", str(xid)], timeout=5, check=False)
    if res.returncode == 0 and res.stdout.strip():
        print("active=window %s" % res.stdout.strip())
    else:
        print("active=none fallback=desktop")
    return 0


def add_session(p):
    p.add_argument("--session", dest="session_sub", default=None)


def add_shot_opts(p):
    p.add_argument("--no-shot", action="store_true")
    p.add_argument("--shot", action="store_true")


def add_click_opts(p):
    p.add_argument("--button", choices=("left", "right", "middle"),
                   default="left")
    p.add_argument("--double", action="store_true")
    p.add_argument("--x11-silent", action="store_true")
    add_shot_opts(p)


def main():
    ensure_session_env()
    ap = argparse.ArgumentParser(
        description="High-level UI screenshot, click, scroll, drag and move helper.")
    ap.add_argument("--session", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("shot")
    add_session(p)
    p.add_argument("--window", default=None)
    p.add_argument("--full", action="store_true")
    p.add_argument("--max-width", type=int, default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser("click-pixel")
    add_session(p)
    p.add_argument("px", type=float)
    p.add_argument("py", type=float)
    add_click_opts(p)
    p.set_defaults(func=cmd_click_pixel)

    p = sub.add_parser("click-at")
    add_session(p)
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    add_click_opts(p)
    p.set_defaults(func=cmd_click_at)

    p = sub.add_parser("scroll-pixel")
    add_session(p)
    p.add_argument("px", type=float)
    p.add_argument("py", type=float)
    p.add_argument("--dy", type=float, required=True)
    p.add_argument("--dx", type=float, default=0.0)
    add_shot_opts(p)
    p.set_defaults(func=cmd_scroll_pixel)

    p = sub.add_parser("scroll-at")
    add_session(p)
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("--dy", type=float, required=True)
    p.add_argument("--dx", type=float, default=0.0)
    add_shot_opts(p)
    p.set_defaults(func=cmd_scroll_at)

    p = sub.add_parser("drag-pixel")
    add_session(p)
    p.add_argument("sx", type=float)
    p.add_argument("sy", type=float)
    p.add_argument("ex", type=float)
    p.add_argument("ey", type=float)
    p.add_argument("--ms", type=int, default=350)
    add_shot_opts(p)
    p.set_defaults(func=cmd_drag_pixel)

    p = sub.add_parser("drag-at")
    add_session(p)
    p.add_argument("x1", type=float)
    p.add_argument("y1", type=float)
    p.add_argument("x2", type=float)
    p.add_argument("y2", type=float)
    p.add_argument("--ms", type=int, default=350)
    add_shot_opts(p)
    p.set_defaults(func=cmd_drag_at)

    p = sub.add_parser("move-pixel")
    add_session(p)
    p.add_argument("px", type=float)
    p.add_argument("py", type=float)
    p.add_argument("--ms", type=int, default=350)
    add_shot_opts(p)
    p.set_defaults(func=cmd_move_pixel)

    p = sub.add_parser("move-at")
    add_session(p)
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("--ms", type=int, default=350)
    add_shot_opts(p)
    p.set_defaults(func=cmd_move_at)

    p = sub.add_parser("map")
    add_session(p)
    p.add_argument("--app", default=None)
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--cv-max", type=int, default=20)
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--no-ax", action="store_true")
    p.add_argument("--no-cv", action="store_true")
    p.add_argument("--out", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_map)

    p = sub.add_parser("click-map")
    add_session(p)
    p.add_argument("index", type=int)
    p.add_argument("--button", choices=("left", "right", "middle"),
                   default="left")
    p.add_argument("--double", action="store_true")
    add_shot_opts(p)
    p.set_defaults(func=cmd_click_map)


    p = sub.add_parser("highlight-at")
    add_session(p)
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("w", type=float)
    p.add_argument("h", type=float)
    p.add_argument("--padding", type=int, default=DEFAULT_HIGHLIGHT_PADDING,
                   help="base padding in px (0..%d); padded size max %dx%d"
                        % (MAX_HIGHLIGHT_PADDING, MAX_HIGHLIGHT_DIM,
                           MAX_HIGHLIGHT_DIM))
    p.add_argument("--grow-ms", dest="grow_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_GROW_MS)
    p.add_argument("--hold-ms", dest="hold_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_HOLD_MS)
    p.add_argument("--fade-ms", dest="fade_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_FADE_MS)
    p.set_defaults(func=cmd_highlight_at)

    p = sub.add_parser("highlight-pixel")
    add_session(p)
    p.add_argument("px", type=float)
    p.add_argument("py", type=float)
    p.add_argument("pw", type=float)
    p.add_argument("ph", type=float)
    p.add_argument("--padding", type=int, default=DEFAULT_HIGHLIGHT_PADDING,
                   help="base padding in px (0..%d); padded size max %dx%d"
                        % (MAX_HIGHLIGHT_PADDING, MAX_HIGHLIGHT_DIM,
                           MAX_HIGHLIGHT_DIM))
    p.add_argument("--grow-ms", dest="grow_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_GROW_MS)
    p.add_argument("--hold-ms", dest="hold_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_HOLD_MS)
    p.add_argument("--fade-ms", dest="fade_ms", type=int,
                   default=DEFAULT_HIGHLIGHT_FADE_MS)
    p.set_defaults(func=cmd_highlight_pixel)

    p = sub.add_parser("find")
    add_session(p)
    p.add_argument("text")
    p.add_argument("--app", default=None)
    p.add_argument("--role", default=None)
    p.add_argument("--index", type=int, default=None)
    p.add_argument("--contains", action="store_true")
    p.add_argument("--shot", action="store_true")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("windows")
    add_session(p)
    p.set_defaults(func=cmd_windows)

    p = sub.add_parser("active")
    add_session(p)
    p.set_defaults(func=cmd_active)

    args = ap.parse_args()
    session = (
        args.session
        or getattr(args, "session_sub", None)
        or os.environ.get("OPENCODE_SESSION_ID")
        or "default-session"
    )
    try:
        return args.func(args, session)
    except UIError as e:
        print("ui.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print("ui.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
