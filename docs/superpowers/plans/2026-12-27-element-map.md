# Element Map Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `ui.py map` (hybrid AT-SPI + OCR + simple CV element map from the
last shot state) and `ui.py click-map N`, so the model can act on numbered
elements from one annotated screenshot instead of repeated screenshots.

**Architecture:** A new pure module `skill/scripts/element_map.py` parses AX
lines, OCR JSON lines, runs a Pillow-only CV pass, merges/sorts elements,
draws the numbered overlay and formats text/JSON. `ui.py` keeps CLI parsing,
session state, subprocess calls to `ax.py`/`ocr.py`, file writes and
`click-map` validation, delegating the click to the existing click-pixel
pipeline.

**Tech Stack:** Python 3 standard library, Pillow (already required), the
existing bundled Tesseract via `ocr.py`, AT-SPI via `ax.py`.

**Spec:** `docs/superpowers/specs/2026-12-27-element-map-design.md`

Historical note: the shipped CV implementation differs from the historical
Task 2 values below. The final implementation uses full-resolution edge
detection (`CV_DOWNSCALE = 1`), `Image.BOX` downscaling for non-1 factors, and
overlapping-candidate dedupe via `_dedupe_boxes`. See the spec's CV pass
section and `skill/scripts/element_map.py` for the shipped behavior and
builder-owned constants.

## Global Constraints

- Pillow and standard library only; no numpy, OpenCV, onnxruntime, models or
  network access.
- Tracked files ASCII only; docs in English. Runtime labels may be Unicode.
- Map artifacts live under `/tmp/opencode/computer-use/maps/` keyed by
  `sha256(session)[:16]`; default overlay `map-<hash>.png`, JSON
  `last-map-<hash>.json`; `--out PATH` overrides only the overlay PNG.
- `ui.py map` never takes a screenshot and never modifies the shot state.
- Errors are `UIError` (stderr message, exit code 1); argparse usage errors
  stay exit code 2.
- Summary status values are `on`, `off`, `unavailable`.
- Canonical check: `python3 scripts/check.py` (unittest discover, ASCII scan,
  `git diff --check`). Scratch files under `/tmp/opencode/<task dir>/`.

## Review Focus

- A state pointing to a missing/deleted screenshot file: `ui.py map` raises
  `UIError` with the path, no traceback (Task 4 test).
- Labels containing quotes, backslashes or newlines: text lines stay one line
  per element and JSON stays valid (Task 1 and Task 3 tests).
- `ax.py` or `ocr.py` exiting non-zero, raising, or timing out: `ui.py map`
  marks that source `unavailable` and returns the other sources (Task 4 test).
- AX extents partially off-screen, negative or fully outside the view: boxes
  are clamped inside the view; fully outside elements are dropped (Task 1
  test).
- CLI edge values `--limit 0`/negative, `--cv-max 0`, and `--out` under a
  missing directory: `limit < 1` is a `UIError`, `cv_max 0` yields no CV
  elements, `--out` creates its parent directory (Task 2 and Task 4 tests).

---

### Task 1: Element parsing and view-box normalization (`element_map.py`)

**Files:**
- Create: `skill/scripts/element_map.py`
- Test: `tests/test_element_map.py`

**Interfaces:**
- Consumes: nothing (new module).
- Produces (later tasks rely on these exact names):
  - `view_to_root(state, px, py) -> tuple[int, int]`
  - `parse_ax_listing(text) -> list[dict]` with keys `app`, `role`, `name`,
    `extents` (`(x, y, w, h)` or `None`), `actions` (`list[str]`)
  - `ax_elements(text, state) -> tuple[list[dict], int, int]` returning
    `(elements, skipped, unlocated)`
  - `ocr_elements(data, state) -> list[dict]` taking the parsed
    `ocr.py image --json` object
  - Element dict shape used everywhere before indexing:
    `{"source": "ax"|"ocr"|"cv", "kind": str, "label": str, "actions": str,
    "box": {"x": int, "y": int, "w": int, "h": int},
    "center": {"px": int, "py": int}, "root": {"x": int, "y": int}}`
  - Box values are view pixels, clamped to `[0, view_w] x [0, view_h]`.
  - `kind` is the AT-SPI role for `ax`, `"text"` for `ocr`.

- [ ] **Step 1: Create the failing test file**

```python
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import element_map


def _state(**over):
    st = {
        "path": "/tmp/opencode/computer-use/look-x.jpg",
        "root_x": 0, "root_y": 0,
        "full_w": 2560, "full_h": 1440,
        "crop_x": 0, "crop_y": 0, "crop_w": 2560, "crop_h": 1440,
        "view_w": 1280, "view_h": 720, "scale": 0.5,
        "source": "desktop", "xid": None,
        "session": "s1", "updated": 1700000000,
    }
    st.update(over)
    return st


class ElementParseTests(unittest.TestCase):
    def test_view_to_root_matches_click_pixel_formula(self):
        self.assertEqual(element_map.view_to_root(_state(), 100, 50), (200, 100))
        st = _state(root_x=30, root_y=40, crop_x=10, crop_y=20)
        self.assertEqual(element_map.view_to_root(st, 100, 50), (240, 160))

    def test_parse_ax_listing_keeps_spaces_and_actions(self):
        text = (
            'app=demo role=push button name=Save As extents=10,20,30,40 '
            'actions=click,press\n'
            'app=demo role=label name=Static extents=1,2,3,4 actions=-\n'
            'elements=2\n'
        )
        items = element_map.parse_ax_listing(text)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["name"], "Save As")
        self.assertEqual(items[0]["extents"], (10, 20, 30, 40))
        self.assertEqual(items[0]["actions"], ["click", "press"])
        self.assertEqual(items[1]["actions"], [])

    def test_ax_elements_filters_converts_and_dedupes(self):
        text = (
            'app=demo role=button name=OK extents=100,200,300,40 '
            'actions=click\n'
            'app=demo role=button name=OK extents=100,200,300,40 '
            'actions=click\n'
            'app=demo role=button name=gone extents=-1,-1,0,0 actions=click\n'
            'app=demo role=label name=Static extents=10,10,50,20 actions=-\n'
            'elements=4\n'
        )
        elems, skipped, unlocated = element_map.ax_elements(text, _state())
        self.assertEqual((skipped, unlocated), (1, 1))
        self.assertEqual(len(elems), 1)
        el = elems[0]
        self.assertEqual(el["source"], "ax")
        self.assertEqual(el["kind"], "button")
        self.assertEqual(el["label"], "OK")
        self.assertEqual(el["actions"], "click")
        self.assertEqual(el["box"], {"x": 50, "y": 100, "w": 150, "h": 20})
        self.assertEqual(el["center"], {"px": 125, "py": 110})
        self.assertEqual(el["root"], {"x": 250, "y": 220})

    def test_ax_elements_clamps_and_drops_outside_view(self):
        text = (
            'app=demo role=button name=edge extents=2500,1400,200,100 '
            'actions=click\n'
            'app=demo role=button name=away extents=5000,5000,100,100 '
            'actions=click\n'
            'elements=2\n'
        )
        elems, _, _ = element_map.ax_elements(text, _state())
        self.assertEqual(len(elems), 1)
        self.assertEqual(elems[0]["label"], "edge")
        self.assertEqual(
            elems[0]["box"], {"x": 1250, "y": 700, "w": 30, "h": 20})

    def test_ocr_elements_one_per_line_and_skips_empty(self):
        data = {"lines": [
            {"index": 1, "text": "Save", "x": 10, "y": 20, "w": 40, "h": 14},
            {"index": 2, "text": "   ", "x": 0, "y": 0, "w": 10, "h": 10},
            {"index": 3, "text": "Cancel", "x": 100, "y": 20, "w": 50, "h": 14},
        ]}
        elems = element_map.ocr_elements(data, _state())
        self.assertEqual([e["label"] for e in elems], ["Save", "Cancel"])
        self.assertEqual(elems[0]["kind"], "text")
        self.assertEqual(elems[0]["box"], {"x": 10, "y": 20, "w": 40, "h": 14})
        self.assertEqual(elems[0]["root"], {"x": 60, "y": 54})

    def test_labels_with_quotes_and_newlines_are_preserved(self):
        data = {"lines": [
            {"index": 1, "text": 'He said "hi"\nnext', "x": 1, "y": 2,
             "w": 30, "h": 10},
        ]}
        elems = element_map.ocr_elements(data, _state())
        self.assertEqual(elems[0]["label"], 'He said "hi"\nnext')
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'element_map'`).

- [ ] **Step 3: Implement Task 1 functions in `skill/scripts/element_map.py`**

Rules pinned by the spec and the tests:
- `parse_ax_listing` matches each line with the ordered field pattern
  `app=(.*) role=(.*) name=(.*) extents=(-?\d+),(-?\d+),(-?\d+),(-?\d+) actions=(.*)`
  and ignores `elements=...` and non-matching lines.
- `parse_ax_listing` sets `actions` to `[]` when the field is `-`, else the
  comma-split list. `extents` is `None` unless
  `ew > 0 and eh > 0 and (ex > 0 or ey > 0)` (mirrors `ui.py find`).
- `ax_elements` skips elements with empty `actions` (counts `skipped`),
  counts actionable elements with `extents is None` as `unlocated`, converts
  valid root extents with `x = (ex - root_x - crop_x) * scale` (same for y,
  w, h) rounding each value with `int(round(...))`, clamps to the view, drops
  zero-area boxes, dedupes identical `(role, name, box)` triples, and joins
  the element `actions` list with commas into the element string.
- `ocr_elements` uses `data.get("lines", [])`, skips lines with empty
  stripped text, clamps boxes to the view, and builds `box`/`center`/`root`
  through shared helpers (`view_to_root`).
- `center` is `px = x + w // 2`, `py = y + h // 2`.
- `view_to_root` returns
  `(round(root_x + crop_x + px / scale), round(root_y + crop_y + py / scale))`.
- Keep all helpers pure (no I/O, no subprocess, no globals mutated).

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -v`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/element_map.py tests/test_element_map.py
git commit -m "feat: add element map parsing and normalization"
```

---

### Task 2: Simple CV candidate pass (Pillow only)

**Files:**
- Modify: `skill/scripts/element_map.py`
- Test: `tests/test_element_map.py`

**Interfaces:**
- Consumes: element dict shape from Task 1.
- Produces:
  - `cv_candidates(image: PIL.Image.Image) -> list[dict]` returning boxes
    `{"x", "y", "w", "h"}` in image pixels.
  - `cv_elements(image, state, cv_max=20) -> list[dict]` producing `cv`
    elements (`source="cv"`, `kind="region"`, `label=""`, `actions=""`).

- [ ] **Step 1: Add the failing tests**

```python
from PIL import Image, ImageDraw


class ElementCvTests(unittest.TestCase):
    def _buttons_image(self, count=5):
        im = Image.new("RGB", (400, 300), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        for i in range(count):
            x = 20 + i * 70
            draw.rectangle([x, 60, x + 40, 90], fill=(40, 40, 40))
        return im

    def test_cv_finds_drawn_rectangle(self):
        im = Image.new("RGB", (300, 200), (245, 245, 245))
        ImageDraw.Draw(im).rectangle([80, 50, 140, 100], fill=(30, 30, 30))
        boxes = element_map.cv_candidates(im)
        self.assertTrue(any(
            b["x"] < 140 and b["x"] + b["w"] > 80
            and b["y"] < 100 and b["y"] + b["h"] > 50 for b in boxes))
        self.assertFalse(any(b["w"] > 250 and b["h"] > 150 for b in boxes))

    def test_cv_uniform_image_is_empty(self):
        im = Image.new("RGB", (300, 200), (250, 250, 250))
        self.assertEqual(element_map.cv_candidates(im), [])

    def test_cv_ignores_tiny_speckles(self):
        im = Image.new("RGB", (300, 200), (250, 250, 250))
        ImageDraw.Draw(im).point([(10, 10)], fill=(0, 0, 0))
        self.assertEqual(element_map.cv_candidates(im), [])

    def test_cv_elements_caps_and_shapes(self):
        elems = element_map.cv_elements(self._buttons_image(), _state(), cv_max=2)
        self.assertEqual(len(elems), 2)
        for el in elems:
            self.assertEqual(el["source"], "cv")
            self.assertEqual(el["kind"], "region")
            self.assertEqual(el["label"], "")
            x, y = el["box"]["x"], el["box"]["y"]
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + el["box"]["w"], 1280)
            self.assertLessEqual(y + el["box"]["h"], 720)

    def test_cv_elements_zero_cap_returns_empty(self):
        self.assertEqual(
            element_map.cv_elements(self._buttons_image(), _state(), cv_max=0),
            [])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -k cv -v`
Expected: FAIL (`AttributeError` for missing `cv_candidates`).

- [ ] **Step 3: Implement the CV pass**

Pinned algorithm properties:
- Convert to grayscale, downscale by 4 (`max(1, w // 4)`), `ImageFilter.FIND_EDGES`
  then threshold to a binary mask.
- 8-connected components on the mask; component boxes scaled back by 4 to
  image pixels; merge components whose gaps are within a small gap constant.
- Drop components/candidates with width or height under 14 image pixels,
  candidates with area over 15 percent of the image, or boxes larger than
  60 percent of the width or height.
- Sort candidates by descending edge count/area (deterministic tie-break by
  `y, x`), keep at most `cv_max`.
- Thresholds are module constants tuned so the Task 2 tests pass and no
  uniform image produces candidates; record chosen constants at the top of
  the CV section.
- `cv_elements` builds the standard element dict via Task 1 helpers.

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -v`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/element_map.py tests/test_element_map.py
git commit -m "feat: add Pillow CV candidate pass"
```

---

### Task 3: Merge, annotate, map document and text formatting

**Files:**
- Modify: `skill/scripts/element_map.py`
- Test: `tests/test_element_map.py`

**Interfaces:**
- Consumes: element dicts from Tasks 1-2.
- Produces:
  - `combine_elements(ax_elems, ocr_elems, cv_elems, limit=60) -> tuple[list[dict], int]`
    returning `(elements, truncated)`; each element gains `index` (1-based)
    in reading order.
  - `annotate_image(image, elements) -> PIL.Image.Image` (new RGB image, same
    size).
  - `state_snapshot(state) -> dict` with keys `path`, `root_x`, `root_y`,
    `full_w`, `full_h`, `crop_x`, `crop_y`, `crop_w`, `crop_h`, `view_w`,
    `view_h`, `scale`, `source`, `xid`, `updated`.
  - `build_map_document(state, session, created, overlay_path, elements, counters) -> dict`
    with keys `version` (1), `session`, `created`, `overlay`, `state`,
    `counters`, `elements`.
  - `state_matches(snapshot, state) -> bool` comparing every snapshot key.
  - `text_label(label) -> str` escaping for one-line text output.
  - `format_map_text(doc, map_path) -> str`.

- [ ] **Step 1: Add the failing tests**

```python
class ElementCombineTests(unittest.TestCase):
    def _el(self, source, x, y, w=20, h=12, label="", kind="text"):
        return {
            "source": source, "kind": kind, "label": label, "actions": "",
            "box": {"x": x, "y": y, "w": w, "h": h},
            "center": {"px": x + w // 2, "py": y + h // 2},
            "root": {"x": 0, "y": 0},
        }

    def test_ocr_inside_ax_box_is_dropped_and_can_fill_empty_ax_label(self):
        ax = [self._el("ax", 10, 10, 100, 30, label="", kind="button")]
        ocr = [self._el("ocr", 20, 15, 40, 14, label="Go")]
        elems, truncated = element_map.combine_elements(ax, ocr, [], limit=60)
        self.assertEqual(truncated, 0)
        self.assertEqual(len(elems), 1)
        self.assertEqual(elems[0]["source"], "ax")
        self.assertEqual(elems[0]["label"], "Go")

    def test_cv_overlapping_ax_or_ocr_is_dropped(self):
        ax = [self._el("ax", 10, 10, 100, 30, label="OK", kind="button")]
        cv = [self._el("cv", 15, 12, 40, 30), self._el("cv", 200, 200, 20, 20)]
        elems, _ = element_map.combine_elements(ax, [], cv, limit=60)
        self.assertEqual([e["source"] for e in elems], ["ax", "cv"])

    def test_reading_order_and_limit_priority(self):
        ax = [self._el("ax", 400, 200, label="B", kind="button")]
        ocr = [self._el("ocr", 20, 10, label="A"),
               self._el("ocr", 300, 10, label="C")]
        cv = [self._el("cv", 500, 400)]
        elems, truncated = element_map.combine_elements(ax, ocr, cv, limit=2)
        self.assertEqual(truncated, 2)
        self.assertEqual([e["source"] for e in elems], ["ocr", "ax"])
        self.assertEqual([e["label"] for e in elems], ["A", "B"])
        self.assertEqual([e["index"] for e in elems], [1, 2])

    def test_annotate_image_same_size_and_modified(self):
        im = Image.new("RGB", (200, 120), (255, 255, 255))
        elems, _ = element_map.combine_elements(
            [self._el("ax", 20, 10, 60, 24, label="OK", kind="button")], [], [])
        out = element_map.annotate_image(im, elems)
        self.assertEqual(out.size, im.size)
        self.assertNotEqual(out.tobytes(), im.tobytes())

    def test_map_document_keys_and_state_snapshot(self):
        st = _state()
        doc = element_map.build_map_document(
            st, "s1", 1700000001, "/tmp/overlay.png", [], {
                "elements": 0, "truncated": 0, "ax": "on", "ax_skipped": 0,
                "ax_unlocated": 0, "ocr": "on", "cv": "on"})
        self.assertEqual(doc["version"], 1)
        self.assertEqual(set(doc["state"]), set(element_map.state_snapshot(st)))
        self.assertEqual(doc["overlay"], "/tmp/overlay.png")
        self.assertTrue(element_map.state_matches(doc["state"], st))
        changed = dict(st, updated=st["updated"] + 1)
        self.assertFalse(element_map.state_matches(doc["state"], changed))
        self.assertEqual(element_map.text_label('a "b"\nc\\d'),
                         'a \\"b\\" c\\\\d')

    def test_format_map_text_lines(self):
        st = _state()
        elems, _ = element_map.combine_elements(
            [self._el("ax", 50, 100, 150, 20, label='Save "A"', kind="button")],
            [self._el("ocr", 10, 10, label="line1\nline2")], [], limit=60)
        doc = element_map.build_map_document(
            st, "s1", 1700000001, "/tmp/overlay.png", elems, {
                "elements": 2, "truncated": 0, "ax": "on", "ax_skipped": 0,
                "ax_unlocated": 0, "ocr": "on", "cv": "on"})
        text = element_map.format_map_text(doc, "/tmp/last-map.json")
        lines = text.splitlines()
        self.assertEqual(lines[0],
            "overlay=/tmp/overlay.png map=/tmp/last-map.json elements=2 "
            "truncated=0 ax=on ax_skipped=0 ax_unlocated=0 ocr=on cv=on")
        self.assertEqual(lines[1],
            '[1] src=ocr kind=text label="line1 line2" '
            'px=20,16 root=40,32 box=10,10,20,12')
        self.assertEqual(lines[2],
            '[2] src=ax kind=button label="Save \\"A\\"" '
            'px=125,110 root=250,220 box=50,100,150,20')
        self.assertEqual(lines[3],
            "mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -v`
Expected: FAIL on missing `combine_elements` and friends.

- [ ] **Step 3: Implement merge, overlay, document and formatting**

Pinned rules:
- `combine_elements`: drop OCR when its center is inside an AX box or its
  overlap with the AX box exceeds 0.5 of the smaller area (fill an empty AX
  label with the OCR text); drop CV when overlap with any kept AX/OCR box
  exceeds 0.4 of the smaller box area.
- Truncation priority: all AX (in input order), then OCR (input order), then
  CV (input order); keep the first `limit` in that priority, `truncated` is
  the number dropped. Then sort kept elements in reading order by
  `(center["py"] // 16, center["px"])` and assign `index` 1..N.
- `annotate_image`: RGB copy; outline colors `ax` `(0, 170, 0)`, `ocr`
  `(30, 110, 240)`, `cv` `(230, 150, 0)`; filled badge rectangle plus the
  1-based index via `ImageDraw` default font at the box's top-left corner.
- `text_label(label)`: replace `\` with `\\`, `"` with `\"`, and newline /
  carriage-return / tab with one space.
- `format_map_text(doc, map_path)`:
  - line 1: `overlay=%s map=%s elements=%d truncated=%d ax=%s ax_skipped=%d
    ax_unlocated=%d ocr=%s cv=%s`
  - element lines: `[%d] src=%s kind=%s label="%s" px=%d,%d root=%d,%d
    box=%d,%d,%d,%d` with `text_label`
  - last line: `mapping=root_x+crop_x+px/scale,root_y+crop_y+py/scale`.
- `state_snapshot` picks the exact 15 keys from the state dict, defaulting
  missing numeric keys to 0 and `xid` to None like `format_meta` does.

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`python3 -m unittest discover -s tests -p test_element_map.py -v`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/element_map.py tests/test_element_map.py
git commit -m "feat: merge elements, draw overlay and format map output"
```

---

### Task 4: `ui.py map` command

**Files:**
- Modify: `skill/scripts/ui.py`
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `element_map` functions from Tasks 1-3.
- Produces:
  - `session_digest(session) -> str` (the existing hash in `state_path`
    becomes a call to it).
  - `map_paths(session) -> tuple[Path, Path]` returning `(overlay default,
    map json)` under `WORK_DIR / "maps"`.
  - `OCR = SCRIPT_DIR / "ocr.py"` alongside the existing `AX`.
  - `cmd_map(args, session) -> int`; subparser `map` with `--app`,
    `--limit` (default 60), `--cv-max` (default 20), `--no-ocr`, `--no-ax`,
    `--no-cv`, `--out`, `--json`, and `add_session(p)`.
  - `ui.py` imports `element_map` (like `cursorctl_lib`) and
    `from PIL import Image`.

- [ ] **Step 1: Add the failing tests to `tests/test_ui.py`**

Follow the existing `UiSharedPointerTests` fixtures (`_fake_run`,
`_make_state`, `self.session`, patched `ui.WORK_DIR`). Create a synthetic
white PIL image at `state["path"]` inside the patched work dir so CV yields
no candidates. Mock `ui.run` with a handler dispatching on command tokens:

```python
OCR_JSON = {
    "lines": [{"index": 1, "text": "Save", "x": 10, "y": 20, "w": 40,
               "h": 14, "cx": 30, "cy": 27, "conf": 90.0}]
}
AX_TEXT = (
    "app=demo role=button name=Open extents=100,200,300,40 actions=click\n"
    "elements=1\n"
)


def test_map_builds_overlay_table_and_json(self):
    # state: desktop, view 1280x720, scale 0.666667; white 1280x720 PNG
    # run handler: ocr image -> json.dumps(OCR_JSON); ax list -> AX_TEXT
    # args: app=None, limit=60, cv_max=20, no_ocr=False, no_ax=False,
    #       no_cv=False, out=None, json=False
    # rc = ui.cmd_map(args, self.session)
    # assert rc == 0; both ui.map_paths(self.session) files exist; state file
    # bytes unchanged; stdout line 1 contains
    #   "elements=2 truncated=0 ax=on ax_skipped=0 ax_unlocated=0 ocr=on cv=on"
    # and stdout contains "mapping=root_x+crop_x+px/scale"
    # assert no recorded command contains "kwinpointer" or ends with "look.py"
    # doc = json.loads(map_path.read_text()); assert keys
    #   version, session, created, overlay, state, counters, elements

def test_map_json_mode_prints_one_json_object(self):
    # same setup with args.json True; json.loads(stdout) has elements and
    # counters

def test_map_degrades_when_ocr_or_ax_unavailable(self):
    # ocr returns FakeResult(returncode=2, stderr="no tesseract");
    # ax handler raises ui.UIError("timeout after 30s")
    # cmd_map succeeds; stdout has ocr=unavailable ax=unavailable cv=on;
    # stderr (redirect_stderr) mentions ocr and ax

def test_map_ax_app_lookup_for_window_source(self):
    # state: source window xid=0x123; handler:
    #   ["xwin", "info", "291"] or ["xwin", "info", "0x123"] (use the same
    #     argument form active lookup uses; parse wmclass=demo)
    #     -> FakeResult(stdout="0x123 geom=800x600 root=10,20 name=Demo "
    #                          "wmclass=demo\n")
    #   ax.py apps -> "app=Demo\n"
    #   ax list -> AX_TEXT; ocr -> OCR_JSON
    # assert some recorded ax list command contains "--app" and "Demo"

def test_map_missing_image_file_errors(self):
    # state path points to a missing file; assertRaises(ui.UIError)

def test_map_rejects_limit_below_one(self):
    # args.limit = 0; assertRaises(ui.UIError)

def test_map_out_overrides_only_overlay(self):
    # args.out = tmp/"sub"/"custom.png"; overlay written there (parent
    # created); default map json still at ui.map_paths(self.session)[1]

def test_map_parser_defaults(self):
    # using the existing parser-test pattern (patch sys.argv and
    # ui.ensure_session_env; patch ui.cmd_map to capture args):
    # argv ["ui.py", "map"] -> limit 60, cv_max 20, app None, out None,
    # no_* False, json False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`python3 -m unittest discover -s tests -p test_ui.py -k map -v`
Expected: FAIL (no `map_paths`/`cmd_map`).

- [ ] **Step 3: Implement `ui.py map`**

Pinned flow and exact strings:
- `session_digest`: `hashlib.sha256(session.encode("utf-8")).hexdigest()[:16]`.
  `map_paths` returns `(WORK_DIR / "maps" / ("map-%s.png" % d),
  WORK_DIR / "maps" / ("last-map-%s.json" % d))`.
- `cmd_map`:
  1. `state = load_state(session)`; if None raise
     `UIError("no previous shot for this session; run ui.py shot first")`.
  2. Validate `args.limit >= 1` (`UIError("--limit must be >= 1")`) and
     `args.cv_max >= 0` (`UIError("--cv-max must be >= 0")`).
  3. Open `state["path"]` with PIL; `OSError` -> `UIError("screenshot not
     found: %s" % state["path"])`.
  4. OCR unless `--no-ocr`: `run([OCR, "image", state["path"], "--json"],
     timeout=60, check=False)`; non-zero rc, JSON error or raised `UIError`
     -> stderr warning, counters `ocr="unavailable"`; else
     `ocr_elements(json.loads(stdout), state)`, `ocr="on"`. Disabled ->
     `"off"`.
  5. AX unless `--no-ax`: resolve app (`args.app`, else for a window state
     run `[XWIN, "info", str(xid)]` and parse `wmclass=(.*)`, then
     `[AX, "apps"]` and exact casefold match against `app=` names); run
     `[AX, "list", "--limit", "300"]` plus `["--app", app]` when resolved;
     non-zero rc, empty output or raised `UIError` -> stderr warning,
     `ax="unavailable"`; else `ax_elements(...)`, `ax="on"` with
     skipped/unlocated counters. Disabled -> `"off"`.
  6. CV unless `--no-cv`: `cv_elements(image, state, args.cv_max)`;
     exception -> stderr warning, `cv="unavailable"`; else `"on"`.
     Disabled -> `"off"`.
  7. `elements, truncated = combine_elements(ax_els, ocr_els, cv_els,
     args.limit)`; counters dict keys: `elements`, `truncated`, `ax`,
     `ax_skipped`, `ax_unlocated`, `ocr`, `cv`.
  8. Overlay path = `Path(args.out)` if given else `map_paths(session)[0]`;
     create parent dirs; `annotate_image(image, elements).save(overlay_path,
     "PNG")`.
  9. Build doc with `build_map_document(state, session, int(time.time()),
     str(overlay_path), elements, counters)`; write atomically (tmp +
     `os.replace`) to `map_paths(session)[1]` (create parent dirs).
  10. `--json` prints `json.dumps(doc, indent=2)`; otherwise
      `print(format_map_text(doc, str(map_path)))`; return 0.
- Parser registration: add the `map` subparser before `find`; match existing
  style (no `help=` text, `add_session(p)`, `p.set_defaults(func=cmd_map)`).

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`python3 -m unittest discover -s tests -p test_ui.py -v`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/ui.py tests/test_ui.py
git commit -m "feat: add ui.py map command"
```

---

### Task 5: `ui.py click-map N` command

**Files:**
- Modify: `skill/scripts/ui.py`
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `map_paths`, `cmd_click_pixel`,
  `element_map.state_matches`, `element_map.text_label`,
  `element_map.state_snapshot` (tasks 3-4). Add `import element_map` to the
  top of `tests/test_ui.py` (it already has the scripts path on `sys.path`).
- Produces: `cmd_click_map(args, session) -> int`; subparser `click-map` with
  positional `index` (int), `--button`, `--double`, `add_shot_opts(p)` (no
  `--x11-silent`), `add_session(p)`.

- [ ] **Step 1: Add the failing tests to `tests/test_ui.py`**

```python
def _write_map(self, state, elements):
    doc = {
        "version": 1, "session": self.session, "created": 1,
        "overlay": "/tmp/map.png",
        "state": element_map.state_snapshot(state),
        "counters": {"elements": len(elements), "truncated": 0, "ax": "on",
                     "ax_skipped": 0, "ax_unlocated": 0, "ocr": "on",
                     "cv": "on"},
        "elements": elements,
    }
    _overlay, map_path = ui.map_paths(self.session)
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text(json.dumps(doc))
```

- `test_click_map_clicks_element_center`: state via `_make_state` (default
  view 1280x720, scale 0.666667, root 0,0); map with one element
  `{"index": 1, "source": "ocr", "kind": "text", "label": "Save",
  "actions": "", "box": {"x": 90, "y": 90, "w": 20, "h": 20},
  "center": {"px": 100, "py": 100}, "root": {"x": 150, "y": 150}}`; args
  `index=1, button="left", double=False, no_shot=True, shot=False`; call
  `ui.cmd_click_map`; expect rc 0, kwinpointer `["move", "150", "150", "0"]`
  and `["click", "272"]`, daemon commands `state`, `move 150 150 0`,
  `click left`; stdout includes
  `map-element index=1 src=ocr kind=text label="Save" px=100,100`.
- `test_click_map_missing_map_errors`: no map file ->
  `assertRaises(ui.UIError)`.
- `test_click_map_stale_map_errors`: write map, then save state with
  `updated` changed -> `UIError` whose message contains `stale`.
- `test_click_map_out_of_range_errors`: index 0 and len+1 -> `UIError`.
- `test_click_map_parser_defaults`: patch `sys.argv` to
  `["ui.py", "click-map", "3"]` and `ui.cmd_click_map` capture;
  assert `index == 3`, `button == "left"`, `double` False, `no_shot` False,
  `shot` False.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`python3 -m unittest discover -s tests -p test_ui.py -k click_map -v`
Expected: FAIL (no `cmd_click_map`).

- [ ] **Step 3: Implement `click-map`**

Pinned flow:
1. `state = load_state(session)`; None -> existing "no previous shot"
   `UIError`.
2. Read `map_paths(session)[1]`; missing or invalid JSON -> `UIError("no
   element map for this session; run ui.py map first")`.
3. `if not element_map.state_matches(doc.get("state"), state): raise
   UIError("element map is stale; run ui.py map first")`.
4. `elements = doc.get("elements") or []`; if `index < 1 or index >
   len(elements)`: `UIError("element %d out of range (1..%d)" % (index,
   len(elements)))`.
5. Print `map-element index=%d src=%s kind=%s label="%s" px=%d,%d` using
   `element_map.text_label`, then build click args
   (`px=float(center["px"])`, `py=float(center["py"])`, `button`, `double`,
   `x11_silent=False`, `no_shot`, `shot`) and
   `return cmd_click_pixel(click_args, session)`.
6. Register the `click-map` parser after `map` (reuse `--button`/`--double`
   options from `add_click_opts` semantics without `--x11-silent`, plus
   `add_shot_opts`).

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`python3 -m unittest discover -s tests -p test_ui.py -v`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add skill/scripts/ui.py tests/test_ui.py
git commit -m "feat: add ui.py click-map command"
```

---

### Task 6: Documentation and full check

**Files:**
- Modify: `skill/scripts/ui.py` (module docstring command list)
- Modify: `skill/SKILL.md` (primary workflow bullet, helper command block)
- Modify: `README.md` (features, quick start, architecture)
- Modify: `AGENTS.md` (architecture notes)
- Modify: `docs/README.md` (artifact map if it lists scripts/tests)

- [ ] **Step 1: Update `ui.py` docstring**

Add to the command list (two-space indent, ASCII):
```
  ui.py map [--app NAME] [--limit N] [--cv-max N] [--no-ocr] [--no-ax]
            [--no-cv] [--out PATH] [--json]
  ui.py click-map N [--button left|right|middle] [--double] [--no-shot]
            [--shot]
```

- [ ] **Step 2: Update docs**

- `skill/SKILL.md`: add a workflow bullet: after `ui.py shot`, run
  `ui.py map`, read the annotated PNG plus the numbered table, act with
  `ui.py click-map N` or `ui.py click-pixel PX PY`; note that `map` never
  screenshots and `click-map` refuses stale maps; add both commands to the
  helper command block.
- `README.md`: add the feature to the ui.py feature list, quick start
  example, and mention `element_map.py` in the architecture file map.
- `AGENTS.md`: extend the `ui.py` architecture note (map/click-map behavior)
  and add an `element_map.py` note (pure parsing/CV/merge/overlay module,
  Pillow only).
- `docs/README.md`: include `element_map.py` and `tests/test_element_map.py`
  if scripts/tests are listed.

- [ ] **Step 3: Run the canonical check**

Run: `python3 scripts/check.py`
Expected last lines: `Ran <N> tests ... OK`, `ascii_scan=OK (<M> files)`,
`diff_check=OK`, `check=PASS`.

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "docs: document element map commands"
```
