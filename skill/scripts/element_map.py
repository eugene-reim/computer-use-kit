"""Parse AT-SPI and OCR elements and normalize boxes to a screenshot view."""

import re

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
