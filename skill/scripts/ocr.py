#!/usr/bin/env python3
"""OCR helper for computer-use screenshots (bundled Tesseract, stdlib only).

Resolves the bundled Tesseract runtime in ../vendor/tesseract first, then
falls back to a system `tesseract` on PATH.

Usage:
  ocr.py image PATH [--lang LANG] [--psm N] [--min-conf 0..100] [--json]
  ocr.py find TEXT [--image PATH] [--lang LANG] [--psm N]
                   [--min-conf 0..100] [--contains] [--index N] [--json]
  ocr.py --version

Defaults: --lang eng+rus when both traineddata files are available (else the
available language), --psm 11 (sparse text), --min-conf 30.
Coordinates are in pixels of the source image; cx,cy are the box center.

Default image for find (when --image is omitted): COMPUTER_USE_IMAGE if set,
else the last ui.py shot recorded for OPENCODE_SESSION_ID (or default-session
when unset) in /tmp/opencode/computer-use/last-ui-<sha256[:16]>.json, else the
newest .jpg or .png directly under /tmp/opencode/computer-use/.

find semantics:
  Case-insensitive exact match first (word exact, or line exact for a multiword
  query). If --contains is given, or when there is no exact match, substring
  matches are searched (within words, or within a line's joined word text for
  multiword queries). Multiple matches print numbered candidates and require
  --index unless only one candidate exists.

Exit codes:
  0  success (image OCR completed, or find selected a unique/indexed match)
  1  find found no match, or multiple matches without --index
  2  usage, missing file/tesseract, or OCR failure
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from session_env import ensure_session_env, session_state_digest

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
VENDOR_DIR = SKILL_DIR / "vendor" / "tesseract"
VENDOR_BIN = VENDOR_DIR / "bin" / "tesseract"
VENDOR_LIB = VENDOR_DIR / "lib"
VENDOR_TESSDATA = VENDOR_DIR / "tessdata"
WORK_DIR = Path("/tmp/opencode/computer-use")
IMAGE_SUFFIXES = (".jpg", ".png")
VERSION = "1.0"


class OcrError(Exception):
    pass


def resolve_tesseract():
    """Return (binary_path, bundled_bool)."""
    if VENDOR_BIN.is_file() and os.access(VENDOR_BIN, os.X_OK):
        if not VENDOR_TESSDATA.is_dir():
            raise OcrError(
                "bundled tesseract present but tessdata directory is missing: %s"
                % VENDOR_TESSDATA
            )
        if not (VENDOR_LIB / "libtesseract.so.5.5").exists():
            raise OcrError(
                "bundled tesseract present but library is missing: %s"
                % (VENDOR_LIB / "libtesseract.so.5.5")
            )
        return VENDOR_BIN, True
    found = shutil.which("tesseract")
    if found:
        return Path(found), False
    raise OcrError(
        "tesseract not found: expected bundled %s or `tesseract` on PATH"
        % VENDOR_BIN
    )


def tesseract_env(bundled):
    env = os.environ.copy()
    if bundled:
        lib = str(VENDOR_LIB)
        existing = [p for p in env.get("LD_LIBRARY_PATH", "").split(":") if p]
        if lib not in existing:
            existing.insert(0, lib)
        env["LD_LIBRARY_PATH"] = ":".join(existing)
        env["TESSDATA_PREFIX"] = str(VENDOR_TESSDATA)
    return env


def available_langs(tess, bundled):
    if bundled:
        langs = sorted(p.stem for p in VENDOR_TESSDATA.glob("*.traineddata"))
        if langs:
            return langs
    env = tesseract_env(bundled)
    try:
        proc = subprocess.run(
            [str(tess), "--list-langs"],
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    langs = []
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Za-z0-9_]+", line) and line not in langs:
            langs.append(line)
    return langs


def default_lang(avail):
    have = set(avail)
    if "eng" in have and "rus" in have:
        return "eng+rus"
    if "eng" in have:
        return "eng"
    if "rus" in have:
        return "rus"
    if avail:
        return avail[0]
    raise OcrError(
        "no tesseract language data found (need eng/rus traineddata in %s)"
        % VENDOR_TESSDATA
    )


def validate_lang(lang, avail):
    parts = [p for p in str(lang).split("+") if p]
    if not parts:
        raise OcrError("empty --lang value")
    if avail:
        missing = [p for p in parts if p not in set(avail)]
        if missing:
            raise OcrError(
                "language data not available: %s (available: %s)"
                % (",".join(missing), ",".join(avail))
            )
    return "+".join(parts)


def image_size(path):
    """Best-effort image dimensions using stdlib readers, then PIL if present."""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
                w = int.from_bytes(head[16:20], "big")
                h = int.from_bytes(head[20:24], "big")
                if w > 0 and h > 0:
                    return w, h
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    byte = f.read(1)
                    if not byte:
                        break
                    if byte != b"\xff":
                        continue
                    marker = f.read(1)
                    while marker == b"\xff":
                        marker = f.read(1)
                    if not marker:
                        break
                    code = marker[0]
                    if code in (0xD8, 0xD9, 0x01) or 0xD0 <= code <= 0xD7:
                        continue
                    seg_len = f.read(2)
                    if len(seg_len) < 2:
                        break
                    length = int.from_bytes(seg_len, "big")
                    if length < 2:
                        break
                    if code in (
                        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                    ):
                        data = f.read(5)
                        if len(data) >= 5:
                            h = int.from_bytes(data[1:3], "big")
                            w = int.from_bytes(data[3:5], "big")
                            if w > 0 and h > 0:
                                return w, h
                        break
                    f.seek(length - 2, 1)
    except OSError:
        pass
    try:
        from PIL import Image  # optional fallback
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        return None


def parse_ocr_tsv(tsv_text, min_conf):
    lines = tsv_text.splitlines()
    if not lines:
        raise OcrError("tesseract returned empty output")
    header = lines[0].split("\t")
    expected = [
        "level", "page_num", "block_num", "par_num", "line_num", "word_num",
        "left", "top", "width", "height", "conf", "text",
    ]
    if header[:12] != expected:
        raise OcrError(
            "tesseract did not return TSV output (missing tsv config?): %r"
            % (header[:12],)
        )
    words = []
    for raw in lines[1:]:
        if not raw.strip():
            continue
        row = raw.split("\t")
        if len(row) < 12:
            continue
        try:
            level = int(row[0])
            if level != 5:
                continue
            page = int(row[1])
            block = int(row[2])
            par = int(row[3])
            line_no = int(row[4])
            x = int(row[6])
            y = int(row[7])
            w = int(row[8])
            h = int(row[9])
            conf = float(row[10])
        except ValueError:
            continue
        text = row[11]
        if len(row) > 12:
            text = "\t".join(row[11:])
        text = text.strip()
        if not text:
            continue
        if conf < min_conf:
            continue
        words.append({
            "text": text,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "cx": x + w // 2,
            "cy": y + h // 2,
            "conf": round(conf, 1),
            "_key": (page, block, par, line_no),
        })
    return group_lines(words)


def group_lines(words):
    lines = []
    by_key = {}
    for word in words:
        key = word.pop("_key")
        if key not in by_key:
            by_key[key] = len(lines) + 1
            lines.append({
                "index": len(lines) + 1,
                "words": [],
            })
        line = lines[by_key[key] - 1]
        word["line"] = line["index"]
        line["words"].append(word)
    result = []
    for line in lines:
        ws = line["words"]
        x0 = min(w["x"] for w in ws)
        y0 = min(w["y"] for w in ws)
        x1 = max(w["x"] + w["w"] for w in ws)
        y1 = max(w["y"] + w["h"] for w in ws)
        confs = [w["conf"] for w in ws]
        result.append({
            "index": line["index"],
            "text": " ".join(w["text"] for w in ws),
            "x": x0,
            "y": y0,
            "w": x1 - x0,
            "h": y1 - y0,
            "cx": x0 + (x1 - x0) // 2,
            "cy": y0 + (y1 - y0) // 2,
            "conf": round(sum(confs) / len(confs), 1),
            "words": ws,
        })
    return result


def run_ocr(image_path, lang=None, psm=11, min_conf=30.0, timeout=60):
    path = Path(image_path)
    if not path.is_file():
        raise OcrError("image not found: %s" % path)
    tess, bundled = resolve_tesseract()
    avail = available_langs(tess, bundled)
    chosen_lang = validate_lang(lang or default_lang(avail), avail)
    env = tesseract_env(bundled)
    cmd = [
        str(tess), str(path), "stdout",
        "--psm", str(psm),
        "-l", chosen_lang,
    ]
    if bundled:
        cmd += ["--tessdata-dir", str(VENDOR_TESSDATA)]
    cmd.append("tsv")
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
        raise OcrError("tesseract timed out after %ss" % timeout)
    except OSError as exc:
        raise OcrError("failed to run tesseract %s: %s" % (tess, exc))
    if proc.returncode != 0:
        err_lines = [
            ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()
        ]
        tail = " | ".join(err_lines[-3:]) if err_lines else "no stderr"
        raise OcrError("tesseract failed (exit %d): %s" % (proc.returncode, tail))
    lines = parse_ocr_tsv(proc.stdout, min_conf)
    words = [w for ln in lines for w in ln["words"]]
    dims = image_size(path)
    meta = {
        "path": str(path),
        "width": dims[0] if dims else None,
        "height": dims[1] if dims else None,
        "lang": chosen_lang,
        "psm": psm,
        "min_conf": min_conf,
        "tesseract": str(tess),
        "bundled": bundled,
    }
    return words, lines, meta


def dims_text(meta):
    if meta["width"] and meta["height"]:
        return "%dx%d" % (meta["width"], meta["height"])
    return "unknown"


def quote(text):
    return json.dumps(text, ensure_ascii=False)


def cmd_image(args):
    min_conf = validate_min_conf(args.min_conf)
    words, lines, meta = run_ocr(args.path, args.lang, args.psm, min_conf)
    if args.json:
        payload = {
            "path": meta["path"],
            "width": meta["width"],
            "height": meta["height"],
            "lang": meta["lang"],
            "psm": meta["psm"],
            "min_conf": min_conf,
            "word_count": len(words),
            "line_count": len(lines),
            "words": [
                {
                    "text": w["text"], "x": w["x"], "y": w["y"],
                    "w": w["w"], "h": w["h"], "cx": w["cx"], "cy": w["cy"],
                    "conf": w["conf"], "line": w["line"],
                }
                for w in words
            ],
            "lines": [
                {
                    "index": ln["index"], "text": ln["text"],
                    "x": ln["x"], "y": ln["y"], "w": ln["w"], "h": ln["h"],
                    "cx": ln["cx"], "cy": ln["cy"], "conf": ln["conf"],
                }
                for ln in lines
            ],
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print(
        "path=%s image=%s lang=%s psm=%d min_conf=%g words=%d lines=%d"
        % (
            meta["path"], dims_text(meta), meta["lang"], meta["psm"],
            min_conf, len(words), len(lines),
        )
    )
    for ln in lines:
        print(
            "line %d x=%d y=%d w=%d h=%d cx=%d cy=%d conf=%.1f text=%s"
            % (
                ln["index"], ln["x"], ln["y"], ln["w"], ln["h"],
                ln["cx"], ln["cy"], ln["conf"], quote(ln["text"]),
            )
        )
        for w in ln["words"]:
            print(
                "word text=%s x=%d y=%d w=%d h=%d cx=%d cy=%d conf=%.1f line=%d"
                % (
                    quote(w["text"]), w["x"], w["y"], w["w"], w["h"],
                    w["cx"], w["cy"], w["conf"], w["line"],
                )
            )
    return 0


def candidate_from_word(word, mode):
    return {
        "text": word["text"],
        "x": word["x"],
        "y": word["y"],
        "w": word["w"],
        "h": word["h"],
        "cx": word["cx"],
        "cy": word["cy"],
        "conf": word["conf"],
        "line": word["line"],
        "kind": "word",
        "mode": mode,
    }


def line_candidate(line, x0, y0, x1, y1, text, conf, mode):
    w = x1 - x0
    h = y1 - y0
    return {
        "text": text,
        "x": x0,
        "y": y0,
        "w": w,
        "h": h,
        "cx": x0 + w // 2,
        "cy": y0 + h // 2,
        "conf": round(conf, 1),
        "line": line["index"],
        "kind": "line",
        "mode": mode,
    }


def find_exact(query, words, lines, has_space):
    q_low = query.lower()
    out = []
    if has_space:
        for ln in lines:
            if ln["text"].lower() == q_low:
                out.append(line_candidate(
                    ln, ln["x"], ln["y"], ln["x"] + ln["w"], ln["y"] + ln["h"],
                    ln["text"], ln["conf"], "exact",
                ))
    else:
        for w in words:
            if w["text"].lower() == q_low:
                out.append(candidate_from_word(w, "exact"))
    return out


def find_contains(query, words, lines, has_space):
    q_low = query.lower()
    out = []
    if not has_space:
        for w in words:
            text_low = w["text"].lower()
            pos = text_low.find(q_low)
            if pos >= 0:
                out.append(candidate_from_word(w, "contains"))
        return out
    for ln in lines:
        line_text = ln["text"]
        low = line_text.lower()
        spans = []
        pos = 0
        for w in ln["words"]:
            wl = w["text"].lower()
            spans.append((pos, pos + len(wl), w))
            pos += len(wl) + 1
        start = 0
        while True:
            hit = low.find(q_low, start)
            if hit < 0:
                break
            end = hit + len(q_low)
            matched = [w for (a, b, w) in spans if a < end and b > hit]
            if matched:
                x0 = min(w["x"] for w in matched)
                y0 = min(w["y"] for w in matched)
                x1 = max(w["x"] + w["w"] for w in matched)
                y1 = max(w["y"] + w["h"] for w in matched)
                conf = min(w["conf"] for w in matched)
            else:
                x0, y0 = ln["x"], ln["y"]
                x1, y1 = ln["x"] + ln["w"], ln["y"] + ln["h"]
                conf = ln["conf"]
            out.append(line_candidate(
                ln, x0, y0, x1, y1, line_text[hit:end], conf, "contains",
            ))
            start = hit + max(1, len(q_low))
    return out


def dedupe_candidates(cands):
    seen = set()
    out = []
    for c in cands:
        key = (c["kind"], c["text"], c["x"], c["y"], c["w"], c["h"])
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def candidate_line_text(c):
    return (
        "match=%s x=%d y=%d w=%d h=%d cx=%d cy=%d conf=%.1f line=%d kind=%s mode=%s"
        % (
            quote(c["text"]), c["x"], c["y"], c["w"], c["h"],
            c["cx"], c["cy"], c["conf"], c["line"], c["kind"], c["mode"],
        )
    )


def session_state_path(session):
    digest = session_state_digest(session)
    return WORK_DIR / ("last-ui-%s.json" % digest)


def newest_image():
    candidates = []
    try:
        entries = list(WORK_DIR.iterdir())
    except OSError:
        return None
    for path in entries:
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        try:
            if path.is_file():
                candidates.append((path.stat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1]))[2]


def resolve_find_image(args):
    """Return (image_path, source_label); image_path is None when none found."""
    if args.image:
        return Path(args.image), "--image"
    env_image = os.environ.get("COMPUTER_USE_IMAGE")
    if env_image:
        return Path(env_image), "COMPUTER_USE_IMAGE"
    session = (
        os.environ.get("OPENCODE_SESSION_ID") or "default-session")
    state = session_state_path(session)
    try:
        data = json.loads(state.read_text())
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        value = data.get("path")
        if isinstance(value, str) and value:
            candidate = Path(value)
            if candidate.is_file():
                return candidate, "session last-ui state"
    newest = newest_image()
    if newest is not None:
        return newest, "newest image in %s" % WORK_DIR
    return None, None


def cmd_find(args):
    min_conf = validate_min_conf(args.min_conf)
    query_raw = args.text
    query = re.sub(r"\s+", " ", query_raw).strip()
    if not query:
        raise OcrError("empty search text")
    image_path, image_source = resolve_find_image(args)
    if image_path is None:
        raise OcrError(
            "no default image found under %s: pass --image PATH, set "
            "COMPUTER_USE_IMAGE, or run ui.py shot first" % WORK_DIR
        )
    if not image_path.is_file():
        if image_source == "--image":
            raise OcrError("image not found: %s" % image_path)
        raise OcrError(
            "image not found: %s (resolved from %s; pass --image PATH, set "
            "COMPUTER_USE_IMAGE, or run ui.py shot first)"
            % (image_path, image_source)
        )
    words, lines, meta = run_ocr(
        image_path, args.lang, args.psm, min_conf
    )
    has_space = " " in query
    exact = []
    if not args.contains:
        exact = find_exact(query, words, lines, has_space)
    if args.contains:
        cands = find_contains(query, words, lines, has_space)
    elif exact:
        cands = exact
    else:
        cands = find_contains(query, words, lines, has_space)
    cands = dedupe_candidates(cands)
    for i, c in enumerate(cands):
        c["index"] = i

    base = {
        "query": query,
        "path": meta["path"],
        "width": meta["width"],
        "height": meta["height"],
        "lang": meta["lang"],
        "psm": meta["psm"],
        "min_conf": min_conf,
        "count": len(cands),
    }
    if not cands:
        if args.json:
            payload = dict(base)
            payload.update({"found": False, "ambiguous": False, "candidates": []})
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                "no_match query=%s path=%s image=%s"
                % (quote(query), meta["path"], dims_text(meta))
            )
        return 1
    if args.index is None and len(cands) > 1:
        if args.json:
            payload = dict(base)
            payload.update({
                "found": False,
                "ambiguous": True,
                "candidates": cands,
                "error": "multiple matches; pass --index 0..%d"
                % (len(cands) - 1),
            })
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                "ambiguous: %d matches for %s in %s (%s); pass --index 0..%d"
                % (
                    len(cands), quote(query), meta["path"], dims_text(meta),
                    len(cands) - 1,
                )
            )
            for c in cands:
                print(
                    "candidate %d: %s"
                    % (c["index"], candidate_line_text(c))
                )
        return 1
    if args.index is None:
        index = 0
    else:
        index = args.index
    if index < 0 or index >= len(cands):
        raise OcrError(
            "--index %d out of range (0..%d)" % (index, len(cands) - 1)
        )
    chosen = cands[index]
    if args.json:
        payload = dict(base)
        payload.update({
            "found": True,
            "ambiguous": False,
            "index": index,
            "match": chosen,
            "candidates": cands,
        })
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(
            "%s index=%d count=%d image=%s path=%s"
            % (
                candidate_line_text(chosen), index, len(cands),
                dims_text(meta), meta["path"],
            )
        )
    return 0


def validate_min_conf(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise OcrError("--min-conf must be a number 0..100")
    if not (0.0 <= v <= 100.0):
        raise OcrError("--min-conf must be between 0 and 100")
    return v


def cmd_version():
    try:
        tess, bundled = resolve_tesseract()
    except OcrError as exc:
        print("ocr.py %s tesseract=missing (%s)" % (VERSION, exc))
        return 1
    env = tesseract_env(bundled)
    try:
        proc = subprocess.run(
            [str(tess), "--version"],
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("ocr.py %s tesseract=error (%s)" % (VERSION, exc))
        return 1
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    first = output.splitlines()[0].strip() if output else ""
    match = re.search(r"(\d+\.\d+(?:\.\d+)?)", first)
    version = match.group(1) if match else "unknown"
    source = "bundled" if bundled else "system"
    print(
        "ocr.py %s tesseract=%s source=%s path=%s"
        % (VERSION, version, source, tess)
    )
    if proc.returncode != 0:
        return 1
    if not match:
        return 1
    return 0


def add_ocr_options(parser):
    parser.add_argument(
        "--lang", default=None,
        help="tesseract language(s), e.g. eng+rus, eng, rus "
             "(default: eng+rus if available, else available language)",
    )
    parser.add_argument(
        "--psm", type=int, default=11,
        help="tesseract page segmentation mode (default: 11 sparse text)",
    )
    parser.add_argument(
        "--min-conf", type=float, default=30.0,
        help="minimum word confidence 0..100 (default: 30)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="emit JSON instead of text lines",
    )


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv in (["--version"], ["-V"]):
        return cmd_version()
    ensure_session_env()
    ap = argparse.ArgumentParser(
        prog="ocr.py",
        description="OCR screenshots with bundled Tesseract (use --version to check runtime)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("image", help="OCR an image and print word/line boxes")
    p.add_argument("path", help="image path")
    add_ocr_options(p)
    p = sub.add_parser("find", help="find text in an image and print click center")
    p.add_argument("text", help="text to find (case-insensitive)")
    p.add_argument(
        "--image", default=None,
        help=(
            "source image path (default: COMPUTER_USE_IMAGE, then the "
            "OPENCODE_SESSION_ID last ui.py shot, then the newest .jpg/.png "
            "under %s)" % WORK_DIR
        ),
    )
    p.add_argument(
        "--contains", action="store_true",
        help="force substring matching (skip exact-first phase)",
    )
    p.add_argument(
        "--index", type=int, default=None,
        help="select candidate index when multiple matches exist",
    )
    add_ocr_options(p)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "image":
            return cmd_image(args)
        return cmd_find(args)
    except OcrError as exc:
        print("ocr.py: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
