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

    def _icon_row_image(self, count, pitch=34, side=30):
        width = 20 + (count - 1) * pitch + side + 20
        im = Image.new("RGB", (max(400, width), 150), (240, 240, 240))
        draw = ImageDraw.Draw(im)
        rects = []
        for i in range(count):
            x = 20 + i * pitch
            rects.append((x, 40, x + side, 40 + side))
            draw.rectangle([x, 40, x + side, 40 + side], fill=(40, 40, 40))
        return im, rects

    def test_cv_adjacent_icon_buttons_stay_separate(self):
        im, rects = self._icon_row_image(8)
        boxes = element_map.cv_candidates(im)
        self.assertEqual(len(boxes), len(rects))
        for x0, y0, x1, y1 in rects:
            self.assertTrue(any(
                x0 <= b["x"] + b["w"] // 2 <= x1
                and y0 <= b["y"] + b["h"] // 2 <= y1
                and b["w"] <= 50 and b["h"] <= 50 for b in boxes))
        self.assertLessEqual(max(b["w"] for b in boxes), 50)

    def test_cv_long_row_of_controls_still_yields_boxes(self):
        im, rects = self._icon_row_image(24)
        boxes = element_map.cv_candidates(im)
        self.assertGreaterEqual(len(boxes), 16)
        self.assertLessEqual(len(boxes), len(rects))
        self.assertLessEqual(max(b["w"] for b in boxes), 50)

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
