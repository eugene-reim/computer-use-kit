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
