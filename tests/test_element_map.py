import sys
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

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

    def _icon_row_image(self, count, pitch=34, side=30,
                        width=1280, height=720):
        im = Image.new("RGB", (width, height), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        rects = []
        for i in range(count):
            x = 20 + i * pitch
            rects.append((x, 60, x + side, 60 + side))
            draw.rectangle([x, 60, x + side, 60 + side], fill=(40, 40, 40))
        return im, rects

    def _assert_row_matches_controls(self, boxes, rects, side=30):
        self.assertEqual(len(boxes), len(rects))
        for x0, y0, x1, y1 in rects:
            self.assertTrue(any(
                element_map._overlap_area(
                    b, {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}) > 0
                for b in boxes))
        for b in boxes:
            cx = b["x"] + b["w"] // 2
            cy = b["y"] + b["h"] // 2
            self.assertEqual(sum(
                1 for x0, y0, x1, y1 in rects
                if x0 <= cx <= x1 and y0 <= cy <= y1), 1)
        self.assertLessEqual(max(b["w"] for b in boxes), 2 * side)
        self.assertLessEqual(max(b["h"] for b in boxes), 2 * side)

    def test_cv_adjacent_icon_buttons_stay_separate(self):
        for width, height in ((1280, 720), (1920, 1080)):
            im, rects = self._icon_row_image(
                8, pitch=34, width=width, height=height)
            boxes = element_map.cv_candidates(im)
            self._assert_row_matches_controls(boxes, rects)

    def test_cv_eight_px_spaced_icon_row_has_no_duplicates(self):
        for width, height in ((1280, 720), (1920, 1080)):
            im, rects = self._icon_row_image(
                8, pitch=38, width=width, height=height)
            boxes = element_map.cv_candidates(im)
            self._assert_row_matches_controls(boxes, rects)
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    self.assertLess(element_map._overlap_ratio(a, b), 0.5)

    def _rounded_row_image(self, pitch=34, radius=5, frag=None,
                           width=1280, height=720, aa=False, square=False):
        scale = 4 if aa else 1
        im = Image.new(
            "RGB", (width * scale, height * scale), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        rects = []
        for i in range(2):
            x = 20 + i * pitch
            rects.append((x, 60, x + 30, 90))
            if square:
                draw.rectangle(
                    [x * scale, 60 * scale,
                     (x + 30) * scale, (60 + 30) * scale],
                    fill=(40, 40, 40))
            else:
                draw.rounded_rectangle(
                    [x * scale, 60 * scale,
                     (x + 30) * scale, (60 + 30) * scale],
                    radius=radius * scale, fill=(40, 40, 40))
        if frag is not None:
            fx, fy, side = frag
            draw.rectangle(
                [fx * scale, fy * scale,
                 (fx + side - 1) * scale, (fy + side - 1) * scale],
                fill=(40, 40, 40))
        if aa:
            im = im.resize((width, height), Image.LANCZOS)
        return im, rects

    def test_cv_rounded_bridge_fragments_stay_separate(self):
        cases = (
            (3, 34, (52, 75, 1)),
            (3, 38, (53, 74, 3)),
            (5, 34, (52, 75, 1)),
            (5, 38, (53, 74, 3)),
            (8, 34, (52, 74, 3)),
            (8, 38, (53, 75, 1)),
            (10, 34, (52, 75, 1)),
            (10, 38, (53, 74, 3)),
            (15, 34, (52, 74, 3)),
            (15, 38, (53, 75, 1)),
        )
        for radius, pitch, frag in cases:
            with self.subTest(radius=radius, pitch=pitch, frag=frag):
                im, rects = self._rounded_row_image(
                    pitch=pitch, radius=radius, frag=frag)
                boxes = element_map.cv_candidates(im)
                self._assert_row_matches_controls(boxes, rects)

    def test_cv_in_gap_fragment_sweep_stays_separate(self):
        for pitch in (34, 38):
            for square in (True, False):
                for aa in (False, True):
                    for side in (1, 3):
                        for fx in range(51, 20 + pitch):
                            with self.subTest(
                                    pitch=pitch, square=square, aa=aa,
                                    side=side, fx=fx):
                                im, rects = self._rounded_row_image(
                                    pitch=pitch, radius=5,
                                    frag=(fx, 74, side), aa=aa,
                                    square=square)
                                boxes = element_map.cv_candidates(im)
                                self._assert_row_matches_controls(boxes, rects)

    def test_cv_antialiased_rounded_bridge_fragments_stay_separate(self):
        cases = (
            (3, 38, (54, 74, 3)),
            (5, 34, (52, 74, 3)),
            (5, 38, (51, 74, 3)),
            (5, 38, (53, 74, 3)),
            (8, 34, (52, 75, 1)),
            (8, 38, (53, 75, 1)),
        )
        for radius, pitch, frag in cases:
            with self.subTest(radius=radius, pitch=pitch, frag=frag):
                im, rects = self._rounded_row_image(
                    pitch=pitch, radius=radius, frag=frag, aa=True)
                boxes = element_map.cv_candidates(im)
                self._assert_row_matches_controls(boxes, rects)

    def test_cv_rounded_controls_without_fragments_stay_separate(self):
        cases = (
            (5, 34, False),
            (15, 34, False),
            (8, 38, False),
            (15, 38, False),
            (5, 34, True),
            (8, 38, True),
        )
        for radius, pitch, aa in cases:
            with self.subTest(radius=radius, pitch=pitch, aa=aa):
                im, rects = self._rounded_row_image(
                    pitch=pitch, radius=radius, aa=aa)
                boxes = element_map.cv_candidates(im)
                self._assert_row_matches_controls(boxes, rects)

    def test_cv_long_row_of_controls_still_yields_boxes(self):
        im, rects = self._icon_row_image(24)
        boxes = element_map.cv_candidates(im)
        self._assert_row_matches_controls(boxes, rects)

    def test_cv_concentric_rings_collapse_to_one_candidate(self):
        im = Image.new("RGB", (1280, 720), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        draw.rectangle([100, 100, 180, 160], outline=(40, 40, 40), width=3)
        draw.rectangle([107, 107, 173, 153], fill=(40, 40, 40))
        boxes = element_map.cv_candidates(im)
        self.assertEqual(len(boxes), 1)
        self.assertLessEqual(boxes[0]["w"], 80)

    def test_cv_large_inner_block_dedupes_enclosing_container(self):
        im = Image.new("RGB", (1280, 720), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        draw.rectangle([200, 150, 320, 210], outline=(40, 40, 40), width=3)
        draw.rectangle([230, 160, 290, 200], fill=(40, 40, 40))
        boxes = element_map.cv_candidates(im)
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertLessEqual(box["w"], 70)
        self.assertLessEqual(box["h"], 50)
        self.assertTrue(box["x"] > 200 and box["y"] > 150)
        self.assertTrue(box["x"] + box["w"] < 320)
        self.assertTrue(box["y"] + box["h"] < 210)

    def test_cv_dedupe_keeps_distinct_boxes(self):
        boxes = [
            {"x": 100, "y": 100, "w": 300, "h": 200, "edges": 200},
            {"x": 180, "y": 180, "w": 20, "h": 20, "edges": 20},
            {"x": 500, "y": 100, "w": 30, "h": 30, "edges": 30},
            {"x": 101, "y": 101, "w": 296, "h": 196, "edges": 150},
        ]
        kept = element_map._dedupe_boxes(boxes)
        self.assertEqual(len(kept), 3)
        self.assertTrue(any(b["w"] == 296 for b in kept))
        self.assertFalse(any(b["w"] == 300 for b in kept))

    def test_cv_merge_does_not_chain_valid_candidates(self):
        boxes = [
            {"x": 10, "y": 10, "w": 30, "h": 30, "edges": 10},
            {"x": 44, "y": 10, "w": 30, "h": 30, "edges": 10},
            {"x": 78, "y": 10, "w": 30, "h": 30, "edges": 10},
        ]
        merged = element_map._merge_boxes(
            boxes, element_map.CV_MERGE_GAP, 400, 200)
        self.assertEqual(len(merged), 3)
        fragments = [
            {"x": 10, "y": 10, "w": 5, "h": 5, "edges": 2},
            {"x": 17, "y": 10, "w": 5, "h": 5, "edges": 2},
        ]
        merged = element_map._merge_boxes(
            fragments, element_map.CV_MERGE_GAP, 400, 200)
        self.assertEqual(len(merged), 1)

    def test_cv_merge_bridge_fragment_keeps_valid_controls_apart(self):
        boxes = [
            {"x": 10, "y": 10, "w": 30, "h": 30, "edges": 10},
            {"x": 45, "y": 10, "w": 2, "h": 2, "edges": 2},
            {"x": 52, "y": 10, "w": 30, "h": 30, "edges": 10},
        ]
        merged = element_map._merge_boxes(
            boxes, element_map.CV_MERGE_GAP, 400, 200)
        self.assertEqual(len(merged), 2)
        self.assertTrue(any(
            b["x"] <= 10 and b["x"] + b["w"] >= 40 for b in merged))
        self.assertTrue(any(
            b["x"] <= 52 and b["x"] + b["w"] >= 82 for b in merged))
        self.assertFalse(any(
            b["x"] <= 10 and b["x"] + b["w"] >= 82 for b in merged))

    def test_cv_bridge_fragment_does_not_merge_valid_controls(self):
        cases = (
            (38, 54, 75, 1),
            (38, 53, 74, 3),
            (34, 52, 75, 1),
            (34, 52, 74, 3),
        )
        for pitch, fx, fy, side in cases:
            with self.subTest(pitch=pitch, fx=fx, fy=fy, side=side):
                im = Image.new("RGB", (1280, 720), (240, 240, 240))
                draw = ImageDraw.Draw(im)
                rects = []
                for i in range(2):
                    x = 20 + i * pitch
                    rects.append((x, 60, x + 30, 90))
                    draw.rectangle(
                        [x, 60, x + 30, 90], fill=(40, 40, 40))
                draw.rectangle(
                    [fx, fy, fx + side - 1, fy + side - 1],
                    fill=(40, 40, 40))
                boxes = element_map.cv_candidates(im)
                self._assert_row_matches_controls(boxes, rects)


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

    def test_state_matches_requires_complete_snapshot(self):
        st = _state()
        full = element_map.state_snapshot(st)
        self.assertTrue(element_map.state_matches(full, st))
        self.assertFalse(element_map.state_matches(None, st))
        self.assertFalse(element_map.state_matches({}, st))
        self.assertFalse(element_map.state_matches(
            {"updated": full["updated"]}, st))
        self.assertFalse(element_map.state_matches(
            dict(full, extra=1), st))
        self.assertFalse(element_map.state_matches(
            [("updated", full["updated"])], st))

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
