#!/usr/bin/env python3
"""Canonical local checks for computer-use-kit.

Runs Python compilation, unit tests, ASCII scan of tracked/untracked text
files, git diff whitespace check, and optional helper build or GUI doctor.
"""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR_KEEP = {
    "skill/vendor/tesseract/README",
    "skill/vendor/tesseract/LICENSE",
}


def _git_files():
    out = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others",
         "--exclude-standard"], cwd=ROOT)
    names = sorted({p.decode("utf-8") for p in out.split(b"\0") if p})
    return [n for n in names if (ROOT / n).is_file()]


def tracked_text_targets():
    targets = []
    for rel in _git_files():
        if rel.startswith("skill/vendor/tesseract/") and \
                rel not in VENDOR_KEEP:
            continue
        data = (ROOT / rel).read_bytes()
        if b"\0" in data:
            continue
        targets.append(ROOT / rel)
    return targets


def non_ascii_violations(paths):
    violations = []
    for path in paths:
        p = Path(path)
        try:
            text = p.read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for col_no, ch in enumerate(line, 1):
                if ord(ch) > 127:
                    violations.append(
                        (str(p), line_no, col_no, ord(ch)))
                    break
    return violations


def _run(label, cmd):
    print("== %s ==" % label, flush=True)
    subprocess.run([str(c) for c in cmd], cwd=ROOT, check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--build", action="store_true",
                    help="rebuild native helpers first")
    ap.add_argument("--gui", action="store_true",
                    help="run doctor.py GUI environment self-check")
    args = ap.parse_args(argv)

    try:
        if args.build:
            _run("build helpers", [ROOT / "skill/scripts/build.sh"])
            print("build=OK")

        py_files = sorted((ROOT / "skill/scripts").glob("*.py"))
        _run("python compile",
             [sys.executable, "-m", "py_compile"] +
             [str(p) for p in py_files])
        shutil.rmtree(ROOT / "skill/scripts/__pycache__",
                      ignore_errors=True)
        print("py_compile=OK")

        _run("unit tests",
             [sys.executable, "-m", "unittest", "discover",
              "-s", "tests", "-v"])
        shutil.rmtree(ROOT / "tests/__pycache__", ignore_errors=True)

        print("== ascii scan ==", flush=True)
        targets = tracked_text_targets()
        violations = non_ascii_violations(targets)
        if violations:
            for path, line, col, code in violations:
                print("%s:%d:%d: non-ASCII U+%04X"
                      % (path, line, col, code))
            print("ascii_scan=FAILED (%d violations)" % len(violations))
            return 1
        print("ascii_scan=OK (%d files)" % len(targets))

        print("== git diff check ==", flush=True)
        res = subprocess.run(
            ["git", "diff", "--check"], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if res.stdout.strip():
            print(res.stdout.rstrip())
        if res.returncode != 0:
            print("diff_check=FAILED")
            return 1
        print("diff_check=OK")

        if args.gui:
            _run("gui doctor", [ROOT / "skill/scripts/doctor.py"])
            print("gui_doctor=OK")
    except subprocess.CalledProcessError as e:
        print("check=FAILED command=%s rc=%d" % (e.cmd, e.returncode))
        return e.returncode or 1

    print("check=PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
