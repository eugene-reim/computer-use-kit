"""Parse AT-SPI and OCR elements and normalize boxes to a screenshot view."""

import re
from array import array

from PIL import Image, ImageDraw, ImageFilter, ImageFont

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
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("ocr payload is not an object")
    lines = data.get("lines", [])
    if not isinstance(lines, list):
        raise ValueError("ocr lines is not a list")
    view_w = int(state.get("view_w") or 0)
    view_h = int(state.get("view_h") or 0)
    elements = []
    for line in lines:
        if not isinstance(line, dict):
            raise ValueError("ocr line is not an object")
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
CV_DOWNSCALE = 1          # grayscale downscale factor before edge detection;
# 1 keeps narrow gaps between adjacent controls and avoids resampling halos
# (LANCZOS ringing) that bridge gaps or add inner edge rings
CV_EDGE_THRESHOLD = 32    # minimum edge magnitude kept in the binary mask
CV_MERGE_GAP = 6          # merge fragment boxes within this gap (image px);
# two merge groups that already contain valid standalone candidates are never
# merged so adjacent controls do not chain into one box; a valid control may
# still absorb nearby invalid fragments
CV_MIN_SIDE = 14          # drop candidates narrower or shorter than this
CV_BRIDGE_SIDE_DIV = 5    # a dense mask space vertical/horizontal side spans
# at least 1/5 of the component height/width; narrow sparse gaps (up to
# CV_MERGE_GAP columns/rows) between such sides are cut as bridge fragments
# even when rounded corners keep the control's edges from forming one long run
CV_MAX_AREA_RATIO = 0.15  # drop candidates covering more of the image area
CV_MAX_SPAN_RATIO = 0.60  # drop candidates wider/taller than this ratio
CV_DEDUPE_OVERLAP = 0.80  # drop duplicate candidates covering this much of
# the smaller box when the two boxes are comparable in size
CV_DEDUPE_AREA_RATIO = 0.25  # minimum smaller/larger area ratio for duplicates


def _label_components(mask, sw, sh, owners=None):
    """Label 8-connected components of a binary mask (one byte per pixel).

    Returns ``(labels, comps)`` where ``labels`` maps pixel index to component
    id and each comp is ``(min_x, min_y, max_x, max_y, count, owner)``.
    ``owner`` is ``owners[start]`` when provided, else None.
    """
    labels = array("i", [0]) * (sw * sh)
    comps = []
    next_label = 1
    for start in range(sw * sh):
        if not mask[start] or labels[start]:
            continue
        label = next_label
        next_label += 1
        labels[start] = label
        owner = owners[start] if owners is not None else None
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
                    if mask[nidx] and not labels[nidx]:
                        labels[nidx] = label
                        stack.append(nidx)
        comps.append((min_x, min_y, max_x, max_y, count, owner))
    return labels, comps


def _edge_components(mask, sw, sh):
    """Return 8-connected component boxes as 5-tuples."""
    _labels, comps = _label_components(mask, sw, sh)
    return [comp[:5] for comp in comps]


def _comp_to_box(comp, width, height):
    min_x, min_y, max_x, max_y, count = comp
    x = min_x * CV_DOWNSCALE
    y = min_y * CV_DOWNSCALE
    x2 = min(width, (max_x + 1) * CV_DOWNSCALE)
    y2 = min(height, (max_y + 1) * CV_DOWNSCALE)
    if x2 <= x or y2 <= y:
        return None
    return {"x": x, "y": y, "w": x2 - x, "h": y2 - y, "edges": count}


def _bridge_cuts(counts, span_len):
    """Return gap columns/rows between dense sides that are bridge cuts."""
    threshold = max(3, span_len // CV_BRIDGE_SIDE_DIV)
    dense = [i for i, n in enumerate(counts) if n >= threshold]
    cuts = []
    for a, b in zip(dense, dense[1:]):
        if 0 < b - a - 1 <= CV_MERGE_GAP:
            cuts.extend(range(a + 1, b))
    return cuts


def _split_bridge_component(mask, bw, bh, ox, oy, width, height):
    """Split one mask-space component at narrow dense-side connector gaps.

    Returns global mask-space component tuples ``(min_x, min_y, max_x, max_y,
    count)``. A cut is accepted only when it yields at least two valid
    standalone pieces, so plain rounded/curved controls without a bridge keep
    their single component.
    """
    col_counts = [0] * bw
    row_counts = [0] * bh
    min_x, min_y = bw, bh
    max_x = max_y = -1
    count = 0
    for y in range(bh):
        row = y * bw
        for x in range(bw):
            if not mask[row + x]:
                continue
            count += 1
            col_counts[x] += 1
            row_counts[y] += 1
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
    if count == 0:
        return []
    for is_col in (True, False):
        if is_col:
            cuts = _bridge_cuts(col_counts, bh)
        else:
            cuts = _bridge_cuts(row_counts, bw)
        if not cuts:
            continue
        cut_set = set(cuts)
        piece_mask = bytearray(bw * bh)
        for y in range(bh):
            if not is_col and y in cut_set:
                continue
            row = y * bw
            for x in range(bw):
                if is_col and x in cut_set:
                    continue
                if mask[row + x]:
                    piece_mask[row + x] = 1
        piece_labels, piece_comps = _label_components(
            bytes(piece_mask), bw, bh)
        valid = []
        for comp_id, comp in enumerate(piece_comps, 1):
            gcomp = (ox + comp[0], oy + comp[1],
                     ox + comp[2], oy + comp[3], comp[4])
            box = _comp_to_box(gcomp, width, height)
            if box is not None and _keep_box(box, width, height):
                valid.append((gcomp, comp, comp_id))
        if len(valid) < 2:
            continue
        result = []
        for gcomp, comp, comp_id in valid:
            lx0, ly0, lx1, ly1 = comp[0], comp[1], comp[2], comp[3]
            pw = lx1 - lx0 + 1
            ph = ly1 - ly0 + 1
            sub = bytearray(pw * ph)
            for yy in range(ph):
                srow = yy * pw
                prow = (ly0 + yy) * bw + lx0
                for xx in range(pw):
                    if piece_labels[prow + xx] == comp_id:
                        sub[srow + xx] = 1
            result.extend(_split_bridge_component(
                bytes(sub), pw, ph,
                ox + lx0, oy + ly0, width, height))
        return result
    return [(ox + min_x, oy + min_y, ox + max_x, oy + max_y, count)]


def _gap_between(a, b):
    gap_x = max(a["x"] - (b["x"] + b["w"]), b["x"] - (a["x"] + a["w"]), 0)
    gap_y = max(a["y"] - (b["y"] + b["h"]), b["y"] - (a["y"] + a["h"]), 0)
    return gap_x, gap_y


def _merge_boxes(boxes, gap, width=None, height=None):
    """Merge fragment boxes whose horizontal and vertical gaps fit ``gap``.

    When ``width`` and ``height`` are given, each merge group tracks whether
    it contains a box that was a valid standalone candidate before merging.
    Two groups that both contain one are never merged, so a row of closely
    spaced controls does not chain into one oversized box even through a tiny
    invalid bridge fragment; a valid control may still absorb nearby invalid
    fragments.
    """
    if len(boxes) < 2:
        return [dict(b) for b in boxes]
    parent = list(range(len(boxes)))
    if width is not None and height is not None:
        group_valid = [_keep_box(b, width, height) for b in boxes]
    else:
        group_valid = [False] * len(boxes)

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
                    if group_valid[ri] and group_valid[rj]:
                        continue
                    root, other = min(ri, rj), max(ri, rj)
                    parent[other] = root
                    group_valid[root] = (
                        group_valid[root] or group_valid[other])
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


def _dedupe_boxes(boxes):
    """Drop concentric/overlapping duplicate candidates, keeping tighter ones.

    Boxes are visited tightest-first so an outer ring or halo box is dropped
    in favor of the tighter box around the same control. Boxes that differ
    greatly in area (a container and a small child) are both kept.
    """
    ordered = sorted(
        boxes, key=lambda b: (b["w"] * b["h"], -b["edges"], b["y"], b["x"]))
    kept = []
    for cand in ordered:
        area = cand["w"] * cand["h"]
        duplicate = False
        for other in kept:
            other_area = other["w"] * other["h"]
            smaller = min(area, other_area)
            larger = max(area, other_area)
            if larger <= 0 or smaller < larger * CV_DEDUPE_AREA_RATIO:
                continue
            if _overlap_ratio(cand, other) >= CV_DEDUPE_OVERLAP:
                duplicate = True
                break
        if not duplicate:
            kept.append(cand)
    return kept


def cv_candidates(image):
    """Return edge-box candidates in image pixels as {"x", "y", "w", "h"}."""
    width, height = image.size
    if width <= 0 or height <= 0:
        return []
    sw = max(1, width // CV_DOWNSCALE)
    sh = max(1, height // CV_DOWNSCALE)
    gray = image.convert("L")
    if CV_DOWNSCALE != 1:
        gray = gray.resize((sw, sh), Image.BOX)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    table = [255 if v >= CV_EDGE_THRESHOLD else 0 for v in range(256)]
    mask = edges.point(table).tobytes()
    raw_labels, raw_comps = _label_components(mask, sw, sh)
    boxes = []
    for comp_id, comp in enumerate(raw_comps, 1):
        raw_box = _comp_to_box(comp[:5], width, height)
        if raw_box is None:
            continue
        if _too_large(raw_box, width, height):
            boxes.append(raw_box)
            continue
        x0, y0, x1, y1 = comp[0], comp[1], comp[2], comp[3]
        lw = x1 - x0 + 1
        lh = y1 - y0 + 1
        local = bytearray(lw * lh)
        for y in range(y0, y1 + 1):
            row = y * sw
            lrow = (y - y0) * lw
            for x in range(x0, x1 + 1):
                if raw_labels[row + x] == comp_id:
                    local[lrow + (x - x0)] = 1
        for piece in _split_bridge_component(
                bytes(local), lw, lh, x0, y0, width, height):
            box = _comp_to_box(piece, width, height)
            if box is not None:
                boxes.append(box)
    # Over-limit components (such as the full-frame edge ring a uniform
    # image produces) are dropped before merging so they cannot act as a
    # merge hub for unrelated components.
    boxes = [b for b in boxes if not _too_large(b, width, height)]
    while True:
        merged = _merge_boxes(boxes, CV_MERGE_GAP, width, height)
        if len(merged) == len(boxes):
            boxes = merged
            break
        boxes = merged
    boxes = [b for b in boxes if _keep_box(b, width, height)]
    boxes = _dedupe_boxes(boxes)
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


# --- Merge, annotate, document and text formatting --------------------------

SOURCE_COLORS = {
    "ax": (0, 170, 0),
    "ocr": (30, 110, 240),
    "cv": (230, 150, 0),
}

STATE_KEYS = (
    "path", "root_x", "root_y", "full_w", "full_h",
    "crop_x", "crop_y", "crop_w", "crop_h",
    "view_w", "view_h", "scale", "source", "xid", "updated",
)


def _box_area(box):
    return max(0, box["w"]) * max(0, box["h"])


def _overlap_area(a, b):
    x0 = max(a["x"], b["x"])
    y0 = max(a["y"], b["y"])
    x1 = min(a["x"] + a["w"], b["x"] + b["w"])
    y1 = min(a["y"] + a["h"], b["y"] + b["h"])
    if x1 <= x0 or y1 <= y0:
        return 0
    return (x1 - x0) * (y1 - y0)


def _overlap_ratio(a, b):
    smaller = min(_box_area(a), _box_area(b))
    if smaller <= 0:
        return 0.0
    return _overlap_area(a, b) / smaller


def _center_inside(center, box):
    px = center["px"]
    py = center["py"]
    return (box["x"] <= px < box["x"] + box["w"]
            and box["y"] <= py < box["y"] + box["h"])


def combine_elements(ax_elems, ocr_elems, cv_elems, limit=60):
    """Merge AX, OCR and CV elements, drop duplicates, sort and index."""
    kept_ax = [dict(el) for el in ax_elems]
    for ax_el in kept_ax:
        ax_el.setdefault("source", "ax")

    kept_ocr = []
    for ocr_el in ocr_elems:
        ocr_el = dict(ocr_el)
        ocr_el.setdefault("source", "ocr")
        matched_ax = None
        for ax_el in kept_ax:
            if (ax_el.get("source") == "ax"
                    and (_center_inside(ocr_el["center"], ax_el["box"])
                         or _overlap_ratio(ocr_el["box"], ax_el["box"]) > 0.5)):
                matched_ax = ax_el
                break
        if matched_ax is not None:
            if not str(matched_ax.get("label") or "").strip():
                matched_ax["label"] = ocr_el["label"]
            continue
        kept_ocr.append(ocr_el)

    blockers = kept_ax + kept_ocr

    kept_cv = []
    for cv_el in cv_elems:
        cv_el = dict(cv_el)
        cv_el.setdefault("source", "cv")
        if any(_overlap_ratio(cv_el["box"], other["box"]) > 0.4
               for other in blockers):
            continue
        kept_cv.append(cv_el)

    ordered = kept_ax + kept_ocr + kept_cv
    if limit is None:
        limit = max(0, len(ordered))
    limit = max(0, int(limit))
    kept = ordered[:limit]
    truncated = len(ordered) - len(kept)
    kept.sort(key=lambda el: (
        el["center"]["py"] // 16, el["center"]["px"]))
    result = []
    for index, el in enumerate(kept, 1):
        item = dict(el)
        item["index"] = index
        result.append(item)
    return result, truncated


def annotate_image(image, elements):
    """Return an RGB copy of ``image`` with boxes and index badges drawn."""
    out = image.convert("RGB").copy()
    draw = ImageDraw.Draw(out)
    font = ImageFont.load_default()
    width, height = out.size
    for position, el in enumerate(elements, 1):
        index = int(el.get("index", position))
        source = el.get("source", "")
        color = SOURCE_COLORS.get(source, (255, 0, 0))
        box = el["box"]
        x0 = int(box["x"])
        y0 = int(box["y"])
        x1 = x0 + int(box["w"]) - 1
        y1 = y0 + int(box["h"]) - 1
        if x1 >= x0 and y1 >= y0:
            draw.rectangle([x0, y0, x1, y1], outline=color, width=2)
        text = str(index)
        tb = draw.textbbox((0, 0), text, font=font)
        tw = tb[2] - tb[0]
        th = tb[3] - tb[1]
        bx0 = max(0, min(x0, width - 1))
        by0 = max(0, min(y0, height - 1))
        bx1 = min(width - 1, bx0 + tw + 4)
        by1 = min(height - 1, by0 + th + 4)
        draw.rectangle([bx0, by0, bx1, by1], fill=color)
        draw.text((bx0 + 2 - tb[0], by0 + 2 - tb[1]), text,
                  fill=(255, 255, 255), font=font)
    return out


def state_snapshot(state):
    """Return the stable 15-key view of a screenshot state dict."""
    state = state or {}
    return {
        "path": state.get("path", ""),
        "root_x": int(state.get("root_x", 0) or 0),
        "root_y": int(state.get("root_y", 0) or 0),
        "full_w": int(state.get("full_w", 0) or 0),
        "full_h": int(state.get("full_h", 0) or 0),
        "crop_x": int(state.get("crop_x", 0) or 0),
        "crop_y": int(state.get("crop_y", 0) or 0),
        "crop_w": int(state.get("crop_w", 0) or 0),
        "crop_h": int(state.get("crop_h", 0) or 0),
        "view_w": int(state.get("view_w", 0) or 0),
        "view_h": int(state.get("view_h", 0) or 0),
        "scale": float(state.get("scale", 1.0)),
        "source": state.get("source", ""),
        "xid": state.get("xid"),
        "updated": int(state.get("updated", 0) or 0),
    }


def build_map_document(state, session, created, overlay_path,
                       elements, counters):
    """Assemble the persisted map JSON document."""
    return {
        "version": 1,
        "session": session,
        "created": created,
        "overlay": overlay_path,
        "state": state_snapshot(state),
        "counters": counters,
        "elements": elements,
    }


def state_matches(snapshot, state):
    """Return True when snapshot has exactly the tracked keys and live values."""
    if not isinstance(snapshot, dict):
        return False
    if set(snapshot) != set(STATE_KEYS):
        return False
    live = state_snapshot(state)
    for key in STATE_KEYS:
        if snapshot[key] != live[key]:
            return False
    return True


def text_label(label):
    """Escape a label for single-line text output."""
    text = str(label or "")
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    return text.replace("\n", " ").replace("\r", " ").replace("\t", " ")


def format_map_text(doc, map_path):
    """Render the human-readable map output."""
    counters = doc.get("counters", {})
    lines = [
        "overlay=%s map=%s elements=%d truncated=%d ax=%s "
        "ax_skipped=%d ax_unlocated=%d ocr=%s cv=%s" % (
            doc.get("overlay", ""),
            map_path,
            int(counters.get("elements", 0)),
            int(counters.get("truncated", 0)),
            counters.get("ax", "off"),
            int(counters.get("ax_skipped", 0)),
            int(counters.get("ax_unlocated", 0)),
            counters.get("ocr", "off"),
            counters.get("cv", "off"),
        ),
    ]
    for position, el in enumerate(doc.get("elements", []), 1):
        index = int(el.get("index", position))
        center = el.get("center", {})
        box = el.get("box", {})
        px = int(center.get("px", 0))
        py = int(center.get("py", 0))
        rx, ry = view_to_root(doc.get("state") or {}, px, py)
        lines.append(
            '[%d] src=%s kind=%s label="%s" px=%d,%d root=%d,%d '
            'box=%d,%d,%d,%d' % (
                index,
                el.get("source", ""),
                el.get("kind", ""),
                text_label(el.get("label", "")),
                px,
                py,
                rx,
                ry,
                int(box.get("x", 0)),
                int(box.get("y", 0)),
                int(box.get("w", 0)),
                int(box.get("h", 0)),
            ),
        )
    lines.append(
        "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale")
    return "\n".join(lines)
