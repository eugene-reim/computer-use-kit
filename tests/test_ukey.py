import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import ukey  # noqa: E402

US_LAYOUTS = [
    ("us", "EN", "English (US)"),
    ("ru", "RU", "Russian"),
]


class KeymapTests(unittest.TestCase):
    def test_combo_supports_meta_and_common_modifiers(self):
        self.assertEqual(
            ukey.resolve_combo("leftmeta-leftalt-k"),
            [125, 56, 37],
        )
        self.assertEqual(
            ukey.resolve_combo("meta-shift-tab"),
            [125, 42, 15],
        )
        self.assertEqual(
            ukey.resolve_combo("leftshift-tab"),
            [42, 15],
        )

    def test_text_combos_for_unshifted_ascii(self):
        combos = ukey.text_to_combos("kwin scripts")
        self.assertEqual(
            combos,
            [
                [37], [17], [23], [49], [57], [31], [46], [19], [23],
                [25], [20], [31],
            ],
        )

    def test_text_combos_use_shift_for_uppercase_and_symbols(self):
        combos = ukey.text_to_combos("Hello, World!")
        self.assertEqual(combos[0], [42, 35])
        self.assertEqual(combos[5], [51])
        self.assertEqual(combos[7], [42, 17])
        self.assertEqual(combos[-1], [42, 2])
        self.assertEqual(len(combos), len("Hello, World!"))

    def test_shifted_punctuation_map(self):
        expected = {
            "~": 41, "!": 2, "@": 3, "#": 4, "$": 5, "%": 6, "^": 7,
            "&": 8, "*": 9, "(": 10, ")": 11, "_": 12, "+": 13,
            "{": 26, "}": 27, "|": 43, ":": 39, '"': 40, "<": 51,
            ">": 52, "?": 53,
        }
        for ch, base in expected.items():
            with self.subTest(ch=ch):
                self.assertEqual(ukey.text_to_combos(ch), [[42, base]])

    def test_newline_and_tab(self):
        self.assertEqual(ukey.text_to_combos("\n\t"), [[28], [15]])

    def test_non_ascii_text_is_rejected(self):
        with self.assertRaises(ukey.UKeyError):
            ukey.text_to_combos("caf\u00e9")
        with self.assertRaises(ukey.UKeyError):
            ukey.text_to_combos("kwin \u0441\u043a\u0440\u0438\u043f\u0442\u044b")

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(ukey.UKeyError):
            ukey.resolve_combo("leftmeta-not-a-key")


class LayoutTests(unittest.TestCase):
    def _fake_layout_env(self, initial_active, calls):
        state = {"active": initial_active}

        def fake_get():
            return state["active"], list(US_LAYOUTS)

        def fake_set(index):
            calls.append(index)
            state["active"] = index
            return True

        return state, fake_get, fake_set

    def test_switches_non_us_layout_and_leaves_us_by_default(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None):
            with ukey.ensure_us_layout(switch_layout=True) as info:
                self.assertTrue(info["switched"])
                self.assertFalse(info["restored"])
                self.assertEqual(state["active"], 0)
        self.assertEqual(state["active"], 0)
        self.assertEqual(calls, [0])

    def test_restore_layout_option_restores_previous(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None):
            with ukey.ensure_us_layout(
                    switch_layout=True, restore_layout=True) as info:
                self.assertTrue(info["switched"])
                self.assertFalse(info["restored"])
                self.assertEqual(state["active"], 0)
        self.assertTrue(info["restored"])
        self.assertEqual(state["active"], 1)
        self.assertEqual(calls, [0, 1])

    def test_already_us_layout_does_not_switch(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(0, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set):
            with ukey.ensure_us_layout(switch_layout=True) as info:
                self.assertFalse(info["switched"])
        self.assertEqual(calls, [])
        self.assertEqual(state["active"], 0)

    def test_no_layout_switch_refuses_non_us_layout(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set):
            with self.assertRaises(ukey.UKeyError):
                with ukey.ensure_us_layout(switch_layout=False):
                    pass
        self.assertEqual(calls, [])
        self.assertEqual(state["active"], 1)

    def test_layout_restored_when_typing_fails_with_restore_option(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None), \
                mock.patch.object(ukey, "send_combos",
                                  side_effect=RuntimeError("boom")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                ukey.type_text("abc", switch_layout=True, restore_layout=True)
        self.assertEqual(state["active"], 1)
        self.assertEqual(calls, [0, 1])

    def test_typing_failure_leaves_us_layout_by_default(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None), \
                mock.patch.object(ukey, "send_combos",
                                  side_effect=RuntimeError("boom")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                ukey.type_text("abc", switch_layout=True)
        self.assertEqual(state["active"], 0)
        self.assertEqual(calls, [0])

    def test_type_text_reports_restored_false_by_default(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        out = io.StringIO()
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None), \
                mock.patch.object(ukey, "send_combos"), \
                contextlib.redirect_stdout(out):
            ukey.type_text("abc")
        self.assertIn(
            "typed 3 chars layout=us switched-from=ru restored=False",
            out.getvalue())
        self.assertEqual(state["active"], 0)
        self.assertEqual(calls, [0])

    def test_type_text_reports_restored_true_with_option(self):
        calls = []
        state, fake_get, fake_set = self._fake_layout_env(1, calls)
        out = io.StringIO()
        with mock.patch.object(ukey, "get_layout_info", side_effect=fake_get), \
                mock.patch.object(ukey, "set_layout", side_effect=fake_set), \
                mock.patch.object(ukey.time, "sleep", return_value=None), \
                mock.patch.object(ukey, "send_combos"), \
                contextlib.redirect_stdout(out):
            ukey.type_text("abc", restore_layout=True)
        self.assertIn(
            "typed 3 chars layout=us switched-from=ru restored=True",
            out.getvalue())
        self.assertEqual(state["active"], 1)
        self.assertEqual(calls, [0, 1])

    def test_type_cli_restore_layout_option(self):
        with mock.patch.object(ukey, "ensure_session_env"), \
                mock.patch.object(ukey, "type_text") as type_mock:
            rc = ukey.main(["type", "--restore-layout", "abc"])
        self.assertEqual(rc, 0)
        type_mock.assert_called_once_with(
            "abc", delay=0.03, switch_layout=True, restore_layout=True)

    def test_missing_layout_info_warns_and_assumes_us(self):
        err = io.StringIO()
        with mock.patch.object(ukey, "get_layout_info", return_value=None), \
                mock.patch("sys.stderr", err):
            with ukey.ensure_us_layout(switch_layout=True) as info:
                self.assertEqual(info["short"], "unknown")
        self.assertIn("assuming US keycodes", err.getvalue())

    def test_no_us_layout_configured_is_rejected(self):
        layouts = [("ru", "RU", "Russian")]
        with mock.patch.object(ukey, "get_layout_info",
                               return_value=(0, layouts)):
            with self.assertRaises(ukey.UKeyError):
                with ukey.ensure_us_layout(switch_layout=True):
                    pass


if __name__ == "__main__":
    unittest.main()
