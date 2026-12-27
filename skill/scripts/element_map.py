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
# also the maximum sparse neck width cut between dense candidate sides
CV_MIN_SIDE = 14          # drop candidates narrower or shorter than this
CV_BRIDGE_SIDE_DIV = 5    # a dense mask space vertical/horizontal side spans
# at least 1/5 of the region's thickest profile; narrow sparse necks (up to
# CV_MERGE_GAP columns/rows) between such sides are split into separate pieces
CV_MAX_AREA_RATIO = 0.15  # drop candidates covering more of the image area
CV_MAX_SPAN_RATIO = 0.60  # drop candidates wider/taller than this ratio
CV_DEDUPE_OVERLAP = 0.80  # drop duplicate candidates covering this much of
# the smaller box when the two boxes are comparable in size
CV_DEDUPE_AREA_RATIO = 0.25  # minimum smaller/larger area ratio for duplicates


def _find_enclosed_regions(mask, sw, sh):
    """Find enclosed non-mask regions via scanline runs and union-find.

    The mask has its one-pixel image frame cleared, so the background touches
    the border while control interiors and other holes do not. Returns a list
    of ``(ox, oy, bw, bh, count, runs)`` where ``runs`` are global
    ``(start_x, end_x, y)`` half-open ranges belonging to the region.
    """
    parent = []
    meta = []
    runs_by_row = []

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for y in range(sh):
        row = mask[y * sw:(y + 1) * sw]
        cur = []
        pos = row.find(b"\x00")
        while pos != -1:
            end = row.find(b"\x01", pos)
            if end == -1:
                end = sw
            idx = len(parent)
            parent.append(idx)
            border = (pos == 0 or end == sw or y == 0 or y == sh - 1)
            meta.append((pos, end, y, border))
            cur.append((pos, end, idx))
            pos = row.find(b"\x00", end)
        if y > 0:
            prev = runs_by_row[y - 1]
            for a, b, idx in cur:
                for pa, pb, pidx in prev:
                    if a < pb and pa < b:
                        ri, rj = find(idx), find(pidx)
                        if ri != rj:
                            if ri < rj:
                                parent[rj] = ri
                            else:
                                parent[ri] = rj
        runs_by_row.append(cur)

    groups = {}
    for i in range(len(parent)):
        root = find(i)
        a, b, y, border = meta[i]
        group = groups.get(root)
        if group is None:
            group = [border, a, b, y, y, b - a, []]
            groups[root] = group
        else:
            group[0] = group[0] or border
            if a < group[1]:
                group[1] = a
            if b > group[2]:
                group[2] = b
            if y < group[3]:
                group[3] = y
            if y > group[4]:
                group[4] = y
            group[5] += b - a
        if not border:
            group[6].append((a, b, y))

    regions = []
    for group in groups.values():
        border, a, b, y0, y1, count, runs = group
        if border:
            continue
        regions.append((a, y0, b - a, y1 - y0 + 1, count, runs))
    return regions


def _counts_from_runs(runs, ox, oy, bw, bh):
    """Return column and row pixel counts for a region from its runs."""
    diff = [0] * (bw + 1)
    rows = [0] * bh
    for a, b, y in runs:
        la = a - ox
        lb = b - ox
        ly = y - oy
        diff[la] += 1
        diff[lb] -= 1
        rows[ly] += lb - la
    cols = []
    running = 0
    for x in range(bw):
        running += diff[x]
        cols.append(running)
    return cols, rows


def _extract_region(runs, ox, oy, bw, bh):
    """Materialize a region into a local mask-space byte array."""
    region = bytearray(bw * bh)
    for a, b, y in runs:
        start = (y - oy) * bw + (a - ox)
        end = (y - oy) * bw + (b - ox)
        region[start:end] = b"\x01" * (end - start)
    return region


def _neck_cuts(counts):
    """Return sparse cut positions between dense sides of a profile."""
    peak = max(counts) if counts else 0
    threshold = max(3, peak // CV_BRIDGE_SIDE_DIV)
    dense = [i for i, n in enumerate(counts) if n >= threshold]
    cuts = []
    for a, b in zip(dense, dense[1:]):
        if 0 < b - a - 1 <= CV_MERGE_GAP:
            cuts.extend(range(a + 1, b))
    return cuts


def _label_region(region, bw, bh):
    """Label 4-connected components of a local binary region."""
    labels = [0] * (bw * bh)
    comps = []
    next_label = 1
    for start in range(bw * bh):
        if not region[start] or labels[start]:
            continue
        labels[start] = next_label
        stack = [start]
        min_x = max_x = start % bw
        min_y = max_y = start // bw
        count = 0
        while stack:
            idx = stack.pop()
            count += 1
            cx = idx % bw
            cy = idx // bw
            if cx < min_x:
                min_x = cx
            elif cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            elif cy > max_y:
                max_y = cy
            if cx > 0:
                nidx = idx - 1
                if region[nidx] and not labels[nidx]:
                    labels[nidx] = next_label
                    stack.append(nidx)
            if cx + 1 < bw:
                nidx = idx + 1
                if region[nidx] and not labels[nidx]:
                    labels[nidx] = next_label
                    stack.append(nidx)
            if cy > 0:
                nidx = idx - bw
                if region[nidx] and not labels[nidx]:
                    labels[nidx] = next_label
                    stack.append(nidx)
            if cy + 1 < bh:
                nidx = idx + bw
                if region[nidx] and not labels[nidx]:
                    labels[nidx] = next_label
                    stack.append(nidx)
        comps.append((min_x, min_y, max_x, max_y, count))
        next_label += 1
    return labels, comps


def _mask_box(x, y, w, h, width, height):
    """Map a mask-space box to image pixels."""
    x0 = x * CV_DOWNSCALE
    y0 = y * CV_DOWNSCALE
    x1 = min(width, (x + w) * CV_DOWNSCALE)
    y1 = min(height, (y + h) * CV_DOWNSCALE)
    if x1 <= x0 or y1 <= y0:
        return None
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


def _valid_piece(x0, y0, x1, y1, count, width, height):
    """Return a candidate box when the mask-space piece is valid."""
    box = _mask_box(
        x0, y0, x1 - x0 + 1, y1 - y0 + 1, width, height)
    if box is None:
        return None
    box["edges"] = count
    if not _keep_box(box, width, height):
        return None
    return box


def _split_region(region, bw, bh, ox, oy, width, height):
    """Split a region at narrow necks into valid pieces.

    A cut is accepted only when it yields at least two valid standalone
    pieces, so a single control with a thin corner or edge profile stays one
    piece while two controls joined by a narrow bridge separate.
    """
    for is_col in (True, False):
        if is_col:
            counts = [0] * bw
            for y in range(bh):
                row = y * bw
                for x in range(bw):
                    if region[row + x]:
                        counts[x] += 1
        else:
            counts = [0] * bh
            for y in range(bh):
                row = y * bw
                for x in range(bw):
                    if region[row + x]:
                        counts[y] += 1
        cuts = _neck_cuts(counts)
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
                if region[row + x]:
                    piece_mask[row + x] = 1
        labels, comps = _label_region(piece_mask, bw, bh)
        valid = []
        for comp_id, comp in enumerate(comps, 1):
            cx0, cy0, cx1, cy1, count = comp
            box = _valid_piece(
                ox + cx0, oy + cy0, ox + cx1, oy + cy1,
                count, width, height)
            if box is not None:
                valid.append((comp, comp_id))
        if len(valid) < 2:
            continue
        result = []
        for comp, comp_id in valid:
            cx0, cy0, cx1, cy1, _count = comp
            pw = cx1 - cx0 + 1
            ph = cy1 - cy0 + 1
            sub = bytearray(pw * ph)
            for yy in range(ph):
                srow = yy * pw
                prow = (cy0 + yy) * bw + cx0
                for xx in range(pw):
                    if labels[prow + xx] == comp_id:
                        sub[srow + xx] = 1
            result.extend(_split_region(
                sub, pw, ph, ox + cx0, oy + cy0, width, height))
        return result
    return [(ox, oy, bw, bh, region.count(1))]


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
    table = [1 if v >= CV_EDGE_THRESHOLD else 0 for v in range(256)]
    mask = bytearray(edges.point(table).tobytes())
    # Clear the one-pixel image frame so the outer background connects to
    # the border and only genuinely enclosed regions count as candidates.
    if sw > 0 and sh > 0:
        for x in range(sw):
            mask[x] = 0
            mask[(sh - 1) * sw + x] = 0
        for y in range(sh):
            mask[y * sw] = 0
            mask[y * sw + sw - 1] = 0
    mask = bytes(mask)
    min_mask_side = max(
        1, (CV_MIN_SIDE + CV_DOWNSCALE - 1) // CV_DOWNSCALE)
    boxes = []
    for ox, oy, bw, bh, count, runs in _find_enclosed_regions(
            mask, sw, sh):
        if bw < min_mask_side or bh < min_mask_side:
            continue
        cols, rows = _counts_from_runs(runs, ox, oy, bw, bh)
        if _neck_cuts(cols) or _neck_cuts(rows):
            region = _extract_region(runs, ox, oy, bw, bh)
            pieces = _split_region(
                region, bw, bh, ox, oy, width, height)
        else:
            pieces = [(ox, oy, bw, bh, count)]
        for x0, y0, pw, ph, pcount in pieces:
            box = _valid_piece(
                x0, y0, x0 + pw - 1, y0 + ph - 1,
                pcount, width, height)
            if box is not None:
                boxes.append(box)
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
