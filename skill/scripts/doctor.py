#!/usr/bin/env python3
"""Environment self-check for the global computer-use skill.

Prints one PASS/WARN/FAIL line per check and exits nonzero only when a FAIL
is present. Uses only the Python standard library; gi/Atspi and gdbus are
used when available.

Usage:
  doctor.py
"""
import hashlib
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import vsession_lib
from session_env import ensure_session_env

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
VENDOR_DIR = SKILL_DIR / "vendor" / "tesseract"
LOOK_OUT = Path("/tmp/opencode/computer-use/doctor-look.jpg")
REQUIRED = [
    "xwin",
    "kwinpointer",
    "xwaylandvideobridge",
    "shot.py",
    "look.py",
    "cursorctl.py",
    "vsession.py",
    "ukey.py",
    "ocr.py",
]
OPTIONAL = ["ui.py", "ax.py"]

counts = {"PASS": 0, "WARN": 0, "FAIL": 0}


def report(status, name, detail):
    counts[status] += 1
    text = str(detail).replace("\n", " ").strip()
    if len(text) > 240:
        text = text[:237] + "..."
    print("%s %s: %s" % (status, name, text), flush=True)


def proc_args():
    procs = []
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return procs
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            data = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not data:
            continue
        args = [
            part.decode("utf-8", "replace") for part in data.split(b"\0") if part
        ]
        if args:
            procs.append((int(entry.name), args))
    return procs


def run_cmd(cmd, timeout, env=None):
    """Run cmd, return (returncode, stdout, stderr, elapsed, maxrss_mb, error)."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, "", "", time.monotonic() - start, None, "timeout after %ss" % timeout
    except OSError as exc:
        return None, "", "", time.monotonic() - start, None, str(exc)
    elapsed = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    maxrss_mb = max(after, before) / 1024.0
    return proc.returncode, proc.stdout or "", proc.stderr or "", elapsed, maxrss_mb, None


def tail(text, n=2):
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return " | ".join(lines[-n:]) if lines else "no output"


def check_session_target():
    session = os.environ.get(vsession_lib.MARKER) or ""
    if session:
        state_dir = vsession_lib.session_dir(
            session, vsession_lib.STATE_ROOT)
        report(
            "PASS", "session_target",
            "target=virtual session=%s state_dir=%s" % (session, state_dir),
        )
    else:
        report("PASS", "session_target", "target=real")


def check_wayland_env():
    wd = os.environ.get("WAYLAND_DISPLAY", "")
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    issues = []
    if not wd:
        issues.append("WAYLAND_DISPLAY missing")
    if not xdg:
        issues.append("XDG_RUNTIME_DIR missing")
    sock = None
    if wd and xdg:
        sock = Path(wd) if os.path.isabs(wd) else Path(xdg) / wd
        if not sock.exists():
            issues.append("wayland socket missing: %s" % sock)
    if issues:
        report("FAIL", "wayland-env", "; ".join(issues))
    else:
        report(
            "PASS", "wayland-env",
            "WAYLAND_DISPLAY=%s XDG_RUNTIME_DIR=%s socket=ok" % (wd, xdg),
        )


def check_wayland_protocols():
    wayland_info = shutil.which("wayland-info")
    if not wayland_info:
        report("FAIL", "wayland-protocols", "wayland-info not found")
        return
    rc, out, err, elapsed, _, error = run_cmd([wayland_info], 5)
    if error:
        report("FAIL", "wayland-protocols", "wayland-info failed: %s" % error)
        return
    text = out + "\n" + err
    found = {}
    for match in re.finditer(
        r"interface:\s*'([^']+)'[^\n]*?version:\s*(\d+)", text
    ):
        found[match.group(1)] = match.group(2)
    want = ["org_kde_kwin_fake_input", "zwlr_layer_shell_v1"]
    missing = [name for name in want if name not in found]
    if missing:
        report(
            "FAIL", "wayland-protocols",
            "missing %s (rc=%s)" % (",".join(missing), rc),
        )
        return
    report(
        "PASS", "wayland-protocols",
        "org_kde_kwin_fake_input=v%s zwlr_layer_shell_v1=v%s (%.2fs)"
        % (found[want[0]], found[want[1]], elapsed),
    )


def check_kwin_screenshot2():
    reasons = []
    gdbus = shutil.which("gdbus")
    if gdbus:
        rc, out, err, elapsed, _, error = run_cmd(
            [
                gdbus, "introspect", "--session", "--dest", "org.kde.KWin",
                "--object-path", "/org/kde/KWin/ScreenShot2",
            ],
            5,
        )
        text = out + "\n" + err
        if (
            not error
            and rc == 0
            and "interface org.kde.KWin.ScreenShot2" in text
            and "CaptureWorkspace" in text
        ):
            ver = re.search(r"Version\s*=\s*(\d+)", text)
            report(
                "PASS", "kwin-screenshot2",
                "object=/org/kde/KWin/ScreenShot2 CaptureWorkspace=present Version=%s (gdbus %.2fs)"
                % (ver.group(1) if ver else "?", elapsed),
            )
            return
        reasons.append(
            "gdbus %s" % (error or "rc=%s missing interface/method" % rc)
        )
    else:
        reasons.append("gdbus missing")
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = conn.call_sync(
            "org.kde.KWin",
            "/org/kde/KWin/ScreenShot2",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.kde.KWin.ScreenShot2", "Version")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        version = res.unpack()[0]
        report(
            "PASS", "kwin-screenshot2",
            "object=/org/kde/KWin/ScreenShot2 Version=%s (gio property)" % version,
        )
        return
    except Exception as exc:
        reasons.append("gio %s: %s" % (type(exc).__name__, str(exc)[:80]))
    report("FAIL", "kwin-screenshot2", "; ".join(reasons))


def check_binaries():
    bad = []
    for name in REQUIRED:
        path = SCRIPT_DIR / name
        if not path.is_file():
            bad.append("%s=missing" % name)
        elif not os.access(path, os.X_OK):
            bad.append("%s=not-executable" % name)
    if bad:
        report("FAIL", "binaries", ", ".join(bad))
    else:
        report(
            "PASS", "binaries",
            "all %d required present and executable" % len(REQUIRED),
        )
    for name in OPTIONAL:
        path = SCRIPT_DIR / name
        if not path.is_file():
            report(
                "WARN", "optional-%s" % name,
                "%s missing (optional; another agent may still be adding it)" % name,
            )
        elif not os.access(path, os.X_OK):
            report(
                "WARN", "optional-%s" % name,
                "%s present but not executable" % name,
            )
        else:
            report(
                "PASS", "optional-%s" % name,
                "%s present and executable" % name,
            )


def check_overlay_binary_name():
    path = SCRIPT_DIR / "xwaylandvideobridge"
    if path.is_file() and path.name == "xwaylandvideobridge":
        report(
            "PASS", "overlay-binary-name",
            "basename=xwaylandvideobridge (Snowhush filter expects this)",
        )
    else:
        report(
            "FAIL", "overlay-binary-name",
            "expected %s" % path,
        )


def check_look_and_spectacle():
    look = SCRIPT_DIR / "look.py"
    shot = SCRIPT_DIR / "shot.py"
    missing = [
        path.name
        for path in (look, shot)
        if not path.is_file() or not os.access(path, os.X_OK)
    ]
    if missing:
        report(
            "FAIL", "look-desktop",
            "%s missing or not executable" % ", ".join(missing),
        )
        report("WARN", "spectacle-check", "skipped because look check unavailable")
        return
    LOOK_OUT.parent.mkdir(parents=True, exist_ok=True)
    try:
        LOOK_OUT.unlink()
    except FileNotFoundError:
        pass

    def spectacle_pids():
        pids = set()
        for pid, args in proc_args():
            if os.path.basename(args[0]).lower() == "spectacle":
                pids.add(pid)
        return pids

    before = spectacle_pids()
    rc, out, err, elapsed, mem_mb, error = run_cmd(
        [str(look), "desktop", "--out", str(LOOK_OUT)], 5
    )
    if error:
        report("FAIL", "look-desktop", "failed: %s" % error)
    elif rc != 0:
        report(
            "FAIL", "look-desktop",
            "exit %s after %.2fs: %s" % (rc, elapsed, tail(err or out)),
        )
    elif not LOOK_OUT.is_file() or LOOK_OUT.stat().st_size == 0:
        report(
            "FAIL", "look-desktop",
            "completed in %.2fs but output missing/empty: %s" % (elapsed, LOOK_OUT),
        )
    elif elapsed >= 5.0:
        report(
            "FAIL", "look-desktop",
            "too slow: %.2fs (limit 5s)" % elapsed,
        )
    else:
        meta = re.search(r"full=(\d+x\d+)", out)
        report(
            "PASS", "look-desktop",
            "elapsed=%.2fs child_maxrss=%.1fMB full=%s bytes=%d"
            % (
                elapsed, mem_mb if mem_mb is not None else -1.0,
                meta.group(1) if meta else "?",
                LOOK_OUT.stat().st_size,
            ),
        )

    after = spectacle_pids()
    spawned = sorted(after - before)
    if spawned:
        report(
            "FAIL", "spectacle-check",
            "new spectacle process(es) spawned during look: %s"
            % ",".join(str(p) for p in spawned),
        )
    elif after:
        report(
            "WARN", "spectacle-check",
            "pre-existing unrelated spectacle process(es) running: %s"
            % ",".join(str(p) for p in sorted(after)),
        )
    else:
        report("PASS", "spectacle-check", "no spectacle process spawned or running")


def session_socket_path(session):
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp/opencode") / "computer-use"
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:48] or "session"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return base / ("cursor-%s-%s.sock" % (safe, digest))


def pids_with_arg(needle):
    pids = set()
    for pid, args in proc_args():
        if any(needle in arg for arg in args):
            pids.add(pid)
    return pids


def check_cursor_daemon():
    session = "doctor-selfcheck"
    sock = session_socket_path(session)
    pid_path = Path(str(sock) + ".pid")
    log_path = Path(str(sock) + ".log")
    cursorctl = SCRIPT_DIR / "cursorctl.py"
    if not cursorctl.is_file() or not os.access(cursorctl, os.X_OK):
        report("FAIL", "cursor-daemon", "cursorctl.py missing or not executable")
        return
    status_ok = False
    status_detail = ""
    label = ""
    quit_detail = ""
    cleanup_ok = False
    try:
        rc, out, err, elapsed, _, error = run_cmd(
            [
                str(cursorctl), "--session", session, "--label", session,
                "status",
            ],
            8,
        )
        text = (out + "\n" + err).strip()
        if error:
            status_detail = "status failed: %s" % error
        elif rc != 0:
            status_detail = "status exit %s: %s" % (rc, tail(text))
        else:
            m_sock = re.search(r"\bsocket=(\S+)", out)
            m_label = re.search(r"(?:^| )label=(.*?)(?: color=|$)", out)
            m_daemon = "daemon=running" in out
            label = (m_label.group(1).strip() if m_label else "")
            if m_sock:
                sock = Path(m_sock.group(1))
                pid_path = Path(str(sock) + ".pid")
                log_path = Path(str(sock) + ".log")
            if not m_daemon:
                status_detail = "status output missing daemon=running: %s" % tail(out)
            elif not label or label.lower() in ("none", "null", "?", "unknown"):
                status_detail = "status label invalid: %r" % label
            else:
                status_ok = True
                status_detail = "started label=%s" % label
    finally:
        rc, out, err, elapsed, _, error = run_cmd(
            [str(cursorctl), "--session", session, "quit"], 5
        )
        quit_text = (out + "\n" + err).strip()
        if error:
            quit_detail = "quit error: %s" % error
        elif rc == 0 and "quit ok" in out:
            quit_detail = "quit ok"
        elif rc == 0 and "daemon=stopped" in out:
            quit_detail = "already stopped"
        else:
            quit_detail = "quit exit %s: %s" % (rc, tail(quit_text))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if not sock.exists() and not pid_path.exists() and not pids_with_arg(str(sock)):
                break
            time.sleep(0.05)
        if (sock.exists() or pid_path.exists() or pids_with_arg(str(sock))):
            if pid_path.is_file():
                try:
                    pid = int(pid_path.read_text().strip())
                    args = Path("/proc/%d/cmdline" % pid).read_bytes().split(b"\0")
                    decoded = [a.decode("utf-8", "replace") for a in args if a]
                    if str(sock) in " ".join(decoded):
                        os.kill(pid, signal.SIGTERM)
                        end = time.monotonic() + 1.5
                        while time.monotonic() < end:
                            if not Path("/proc/%d" % pid).exists():
                                break
                            time.sleep(0.05)
                except (OSError, ValueError):
                    pass
        cleanup_ok = (
            not sock.exists()
            and not pid_path.exists()
            and not pids_with_arg(str(sock))
        )
        if cleanup_ok:
            try:
                log_path.unlink()
            except OSError:
                pass
    if status_ok and cleanup_ok:
        report(
            "PASS", "cursor-daemon",
            "session=%s %s; %s; socket/process cleaned" % (
                session, status_detail, quit_detail),
        )
    else:
        parts = [status_detail or "status failed"]
        parts.append(quit_detail)
        if cleanup_ok:
            parts.append("socket/process cleaned")
        else:
            parts.append("cleanup incomplete (socket=%s pidfile=%s proc=%s)" % (
                sock.exists(), pid_path.exists(), bool(pids_with_arg(str(sock)))))
        report("FAIL", "cursor-daemon", "; ".join(parts))


def check_ocr(doctor_image):
    ocr = SCRIPT_DIR / "ocr.py"
    if not ocr.is_file() or not os.access(ocr, os.X_OK):
        report("FAIL", "ocr-version", "ocr.py missing or not executable")
        report("WARN", "ocr-smoke", "skipped because ocr.py unavailable")
        return
    rc, out, err, elapsed, _, error = run_cmd([str(ocr), "--version"], 10)
    text = (out + "\n" + err).strip()
    if error or rc != 0:
        report(
            "FAIL", "ocr-version",
            "exit %s: %s" % (rc, tail(text)),
        )
    else:
        m_ver = re.search(r"tesseract=(\S+)", out)
        m_src = re.search(r"source=(\S+)", out)
        ver = m_ver.group(1) if m_ver else "?"
        src = m_src.group(1) if m_src else "?"
        if ver in ("missing", "error", "unknown", "?"):
            report("FAIL", "ocr-version", tail(out))
        elif src != "bundled":
            report(
                "WARN", "ocr-version",
                "tesseract=%s source=%s (bundled runtime not selected)" % (ver, src),
            )
        else:
            report(
                "PASS", "ocr-version",
                "tesseract=%s source=bundled (%.2fs)" % (ver, elapsed),
            )
    if not doctor_image or not Path(doctor_image).is_file():
        report(
            "WARN", "ocr-smoke",
            "skipped: no doctor screenshot available for tiny OCR",
        )
        return
    rc, out, err, elapsed, _, error = run_cmd(
        [str(ocr), "image", str(doctor_image), "--json", "--min-conf", "0"], 15
    )
    if error or rc != 0:
        report("FAIL", "ocr-smoke", "exit %s: %s" % (rc, tail(out + err)))
        return
    try:
        data = json.loads(out)
        words = int(data.get("word_count", len(data.get("words", []))))
        lines = int(data.get("line_count", len(data.get("lines", []))))
    except Exception as exc:
        report("FAIL", "ocr-smoke", "invalid JSON: %s" % exc)
        return
    report(
        "PASS", "ocr-smoke",
        "elapsed=%.2fs words=%d lines=%d" % (elapsed, words, lines),
    )


def check_atspi():
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        desktop = Atspi.get_desktop(0)
        count = desktop.get_child_count() if desktop is not None else 0
        if count > 0:
            report("PASS", "atspi", "desktop applications=%d" % count)
        else:
            report("WARN", "atspi", "Atspi desktop has 0 applications")
    except Exception as exc:
        report(
            "WARN", "atspi",
            "unavailable: %s: %s" % (type(exc).__name__, str(exc)[:100]),
        )


def main():
    global counts
    ensure_session_env()
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    try:
        for name, func in [
            ("session-target", check_session_target),
            ("wayland-env", check_wayland_env),
            ("wayland-protocols", check_wayland_protocols),
            ("kwin-screenshot2", check_kwin_screenshot2),
            ("binaries", check_binaries),
            ("overlay-binary-name", check_overlay_binary_name),
            ("look-desktop", check_look_and_spectacle),
        ]:
            try:
                func()
            except Exception as exc:
                report("FAIL", name, "unexpected error: %s: %s" % (
                    type(exc).__name__, exc))
        try:
            check_cursor_daemon()
        except Exception as exc:
            report("FAIL", "cursor-daemon", "unexpected error: %s: %s" % (
                type(exc).__name__, exc))
        doctor_image = LOOK_OUT if LOOK_OUT.is_file() else None
        try:
            check_ocr(doctor_image)
        except Exception as exc:
            report("FAIL", "ocr", "unexpected error: %s: %s" % (
                type(exc).__name__, exc))
        try:
            check_atspi()
        except Exception as exc:
            report("WARN", "atspi", "unexpected error: %s: %s" % (
                type(exc).__name__, exc))
    finally:
        try:
            LOOK_OUT.unlink()
        except OSError:
            pass
    print(
        "SUMMARY pass=%d warn=%d fail=%d"
        % (counts["PASS"], counts["WARN"], counts["FAIL"])
    )
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
