"""Parse AT-SPI and OCR elements and normalize boxes to a screenshot view."""

import re

from PIL import Image, ImageFilter

_AX_RE = re.compile(
    r"app=(.*) role=(.*) name=(.*) "
    r"extents=(-?\d+),(-?\d+),(-?\d+),(-?\d+) actions=(.*)"
)


def _scale(state):
    scale = float(state.get("scale") or 1.0)
    if scale <= 0:
        raise ValueError("invalid state scale")
    return scale


def view_to_root(state, px, py):
    scale = _scale(state)
    root_x = float(state.get("root_x") or 0)
    root_y = float(state.get("root_y") or 0)
    crop_x = float(state.get("crop_x") or 0)
    crop_y = float(state.get("crop_y") or 0)
    x = int(round(root_x + crop_x + px / scale))
    y = int(round(root_y + crop_y + py / scale))
    return x, y


def _clamp_box(x, y, w, h, view_w, view_h):
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(view_w, x + w)
    y1 = min(view_h, y + h)
    if x1 <= x0 or y1 <= y0:
        return None
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


def _element(source, kind, label, actions, box, state):
    px = box["x"] + box["w"] // 2
    py = box["y"] + box["h"] // 2
    rx, ry = view_to_root(state, px, py)
    return {
        "source": source,
        "kind": kind,
        "label": label,
        "actions": actions,
        "box": {"x": box["x"], "y": box["y"], "w": box["w"], "h": box["h"]},
        "center": {"px": px, "py": py},
        "root": {"x": rx, "y": ry},
    }


def parse_ax_listing(text):
    items = []
    for line in (text or "").splitlines():
        m = _AX_RE.match(line)
        if not m:
            continue
        app, role, name, ex, ey, ew, eh, actions_raw = m.groups()
        ex, ey, ew, eh = int(ex), int(ey), int(ew), int(eh)
        if ew > 0 and eh > 0 and (ex > 0 or ey > 0):
            extents = (ex, ey, ew, eh)
        else:
            extents = None
        if actions_raw == "-":
            actions = []
        else:
            actions = [a for a in actions_raw.split(",") if a]
        items.append({
            "app": app,
            "role": role,
            "name": name,
            "extents": extents,
            "actions": actions,
        })
    return items


def ax_elements(text, state):
    scale = _scale(state)
    root_x = int(state.get("root_x") or 0)
    root_y = int(state.get("root_y") or 0)
    crop_x = int(state.get("crop_x") or 0)
    crop_y = int(state.get("crop_y") or 0)
    view_w = int(state.get("view_w") or 0)
    view_h = int(state.get("view_h") or 0)
    elements = []
    skipped = 0
    unlocated = 0
    seen = set()
    for item in parse_ax_listing(text):
        if not item["actions"]:
            skipped += 1
            continue
        extents = item["extents"]
        if extents is None:
            unlocated += 1
            continue
        ex, ey, ew, eh = extents
        x = int(round((ex - root_x - crop_x) * scale))
        y = int(round((ey - root_y - crop_y) * scale))
        w = int(round(ew * scale))
        h = int(round(eh * scale))
        box = _clamp_box(x, y, w, h, view_w, view_h)
        if box is None:
            continue
        key = (
            item["role"],
            item["name"],
            (box["x"], box["y"], box["w"], box["h"]),
        )
        if key in seen:
            continue
        seen.add(key)
        elements.append(_element(
            "ax", item["role"], item["name"],
            ",".join(item["actions"]), box, state))
    return elements, skipped, unlocated


def ocr_elements(data, state):
    view_w = int(state.get("view_w") or 0)
    view_h = int(state.get("view_h") or 0)
    elements = []
    for line in (data or {}).get("lines", []):
        text = line.get("text", "")
        if not text.strip():
            continue
        x = int(round(float(line.get("x", 0))))
        y = int(round(float(line.get("y", 0))))
        w = int(round(float(line.get("w", 0))))
        h = int(round(float(line.get("h", 0))))
        box = _clamp_box(x, y, w, h, view_w, view_h)
        if box is None:
            continue
        elements.append(_element("ocr", "text", text, "", box, state))
    return elements


# --- Pillow-only CV candidate pass -----------------------------------------
# Constants tuned so that a uniform image yields no candidates, a single
# speckle pixel is ignored, and drawn shapes produce conservative boxes.
CV_DOWNSCALE = 4          # grayscale downscale factor before edge detection
CV_EDGE_THRESHOLD = 32    # minimum edge magnitude kept in the binary mask
CV_MERGE_GAP = 6          # merge component boxes within this gap (image px)
CV_MIN_SIDE = 14          # drop candidates narrower or shorter than this
CV_MAX_AREA_RATIO = 0.15  # drop candidates covering more of the image area
CV_MAX_SPAN_RATIO = 0.60  # drop candidates wider/taller than this ratio


def _edge_components(mask, sw, sh):
    """Label 8-connected components of a binary mask (one byte per pixel)."""
    visited = bytearray(sw * sh)
    comps = []
    for start in range(sw * sh):
        if not mask[start] or visited[start]:
            continue
        visited[start] = 1
        stack = [start]
        min_x = max_x = start % sw
        min_y = max_y = start // sw
        count = 0
        while stack:
            idx = stack.pop()
            count += 1
            cx = idx % sw
            cy = idx // sw
            if cx < min_x:
                min_x = cx
            elif cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            elif cy > max_y:
                max_y = cy
            y0 = cy - 1 if cy > 0 else 0
            y1 = cy + 1 if cy + 1 < sh else sh - 1
            x0 = cx - 1 if cx > 0 else 0
            x1 = cx + 1 if cx + 1 < sw else sw - 1
            for ny in range(y0, y1 + 1):
                row = ny * sw
                for nx in range(x0, x1 + 1):
                    nidx = row + nx
                    if mask[nidx] and not visited[nidx]:
                        visited[nidx] = 1
                        stack.append(nidx)
        comps.append((min_x, min_y, max_x, max_y, count))
    return comps


def _gap_between(a, b):
    gap_x = max(a["x"] - (b["x"] + b["w"]), b["x"] - (a["x"] + a["w"]), 0)
    gap_y = max(a["y"] - (b["y"] + b["h"]), b["y"] - (a["y"] + a["h"]), 0)
    return gap_x, gap_y


def _merge_boxes(boxes, gap):
    """Merge boxes whose horizontal and vertical gaps are within ``gap``."""
    if len(boxes) < 2:
        return [dict(b) for b in boxes]
    parent = list(range(len(boxes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(boxes)), key=lambda i: (boxes[i]["x"], boxes[i]["y"]))
    active = []
    for i in order:
        bx = boxes[i]
        keep = []
        for j in active:
            ax = boxes[j]
            if ax["x"] + ax["w"] + gap < bx["x"]:
                continue
            keep.append(j)
            gap_x, gap_y = _gap_between(bx, ax)
            if gap_x <= gap and gap_y <= gap:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
        keep.append(i)
        active = keep
    groups = {}
    for i, box in enumerate(boxes):
        groups.setdefault(find(i), []).append(box)
    merged = []
    for root in sorted(groups):
        members = groups[root]
        x0 = min(m["x"] for m in members)
        y0 = min(m["y"] for m in members)
        x1 = max(m["x"] + m["w"] for m in members)
        y1 = max(m["y"] + m["h"] for m in members)
        merged.append({
            "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0,
            "edges": sum(m["edges"] for m in members),
        })
    return merged


def _too_large(box, width, height):
    if box["w"] > width * CV_MAX_SPAN_RATIO:
        return True
    if box["h"] > height * CV_MAX_SPAN_RATIO:
        return True
    return box["w"] * box["h"] > width * height * CV_MAX_AREA_RATIO


def _keep_box(box, width, height):
    if box["w"] < CV_MIN_SIDE or box["h"] < CV_MIN_SIDE:
        return False
    return not _too_large(box, width, height)


def cv_candidates(image):
    """Return edge-box candidates in image pixels as {"x", "y", "w", "h"}."""
    width, height = image.size
    if width <= 0 or height <= 0:
        return []
    sw = max(1, width // CV_DOWNSCALE)
    sh = max(1, height // CV_DOWNSCALE)
    gray = image.convert("L").resize((sw, sh), Image.BILINEAR)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    table = [255 if v >= CV_EDGE_THRESHOLD else 0 for v in range(256)]
    mask = edges.point(table).tobytes()
    boxes = []
    for min_x, min_y, max_x, max_y, count in _edge_components(mask, sw, sh):
        x = min_x * CV_DOWNSCALE
        y = min_y * CV_DOWNSCALE
        x2 = min(width, (max_x + 1) * CV_DOWNSCALE)
        y2 = min(height, (max_y + 1) * CV_DOWNSCALE)
        if x2 <= x or y2 <= y:
            continue
        boxes.append({"x": x, "y": y, "w": x2 - x, "h": y2 - y,
                      "edges": count})
    # Over-limit components (such as the full-frame edge ring a uniform
    # image produces) are dropped before merging so they cannot act as a
    # merge hub for unrelated components.
    boxes = [b for b in boxes if not _too_large(b, width, height)]
    while True:
        merged = _merge_boxes(boxes, CV_MERGE_GAP)
        if len(merged) == len(boxes):
            boxes = merged
            break
        boxes = merged
    boxes = [b for b in boxes if _keep_box(b, width, height)]
    boxes.sort(key=lambda b: (-b["edges"], -(b["w"] * b["h"]),
                              b["y"], b["x"]))
    return [{"x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"]}
            for b in boxes]


def cv_elements(image, state, cv_max=20):
    """Build cv region elements from CV candidates, capped at ``cv_max``."""
    if cv_max <= 0:
        return []
    view_w = int(state.get("view_w") or 0)
    view_h = int(state.get("view_h") or 0)
    elements = []
    for box in cv_candidates(image):
        if len(elements) >= cv_max:
            break
        clamped = _clamp_box(
            box["x"], box["y"], box["w"], box["h"], view_w, view_h)
        if clamped is None:
            continue
        elements.append(_element("cv", "region", "", "", clamped, state))
    return elements
