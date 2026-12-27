import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
SCRATCH_ROOT = Path("/tmp/opencode")

FLUSH_HARNESS = r'''
#include <errno.h>
#include <stdio.h>
#include <wayland-client.h>

static int test_flush_result;
static int test_flush_errno;
static int test_wl_display_flush(struct wl_display *display);

#define wl_display_flush test_wl_display_flush
#define main kwinpointer_main
#include "kwinpointer.c"
#undef main
#undef wl_display_flush

static int failures = 0;

#define CHECK(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL: %s\n", msg); \
        failures++; \
    } \
} while (0)

static int test_wl_display_flush(struct wl_display *display) {
    (void)display;
    errno = test_flush_errno;
    return test_flush_result;
}

int main(void) {
    test_flush_result = 0;
    test_flush_errno = 0;
    CHECK(flush_display() == 0, "successful flush is accepted");

    test_flush_result = -1;
    test_flush_errno = EAGAIN;
    CHECK(flush_display() == 0, "EAGAIN is non-fatal");

    test_flush_result = -1;
    test_flush_errno = EPIPE;
    CHECK(flush_display() == -1, "permanent flush error is fatal");

    if (failures) {
        fprintf(stderr, "kwinpointer_c_tests: %d failures\n", failures);
        return 1;
    }
    printf("kwinpointer_c_tests: OK\n");
    return 0;
}
'''


READY_HARNESS = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>
#include "fake-input-client-protocol.h"

static char events[128];

static void record(const char *text) {
    size_t len = strlen(events);
    if (len + strlen(text) < sizeof(events)) {
        strcpy(events + len, text);
    }
}

static int test_roundtrip(struct wl_display *display) {
    (void)display;
    record("R");
    return 0;
}

static int test_flush(struct wl_display *display) {
    (void)display;
    record("F");
    return 0;
}

static void test_motion(struct org_kde_kwin_fake_input *fake_input,
                        wl_fixed_t x, wl_fixed_t y) {
    (void)fake_input;
    (void)x;
    (void)y;
    record("M");
}

static void test_button(struct org_kde_kwin_fake_input *fake_input,
                        uint32_t button, uint32_t state) {
    (void)fake_input;
    (void)button;
    record(state ? "P" : "U");
}

static int test_usleep(useconds_t usec) {
    (void)usec;
    return 0;
}

#define wl_display_roundtrip test_roundtrip
#define wl_display_flush test_flush
#define org_kde_kwin_fake_input_pointer_motion_absolute test_motion
#define org_kde_kwin_fake_input_button test_button
#define usleep test_usleep
#define main kwinpointer_main
#include "kwinpointer.c"
#undef main
#undef usleep
#undef org_kde_kwin_fake_input_button
#undef org_kde_kwin_fake_input_pointer_motion_absolute
#undef wl_display_flush
#undef wl_display_roundtrip

int main(int argc, char **argv) {
    int ready = 0;
    int move_path = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--ready") == 0) ready = 1;
        else if (strcmp(argv[i], "move-path") == 0) move_path = 1;
    }
    int rc;
    if (move_path) {
        rc = do_move_path(0, 0, 10, 20, 0, ready);
    } else {
        rc = do_drag(0, 0, 10, 20, 0, ready);
    }
    fprintf(stderr, "rc=%d events=%s\n", rc, events);
    return rc;
}
'''


class KwinpointerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which("cc")
        pkg_config = shutil.which("pkg-config")
        if not cc or not pkg_config:
            raise unittest.SkipTest("cc or pkg-config unavailable")
        scratch = str(SCRATCH_ROOT) if SCRATCH_ROOT.is_dir() else None
        cls.tmp = tempfile.TemporaryDirectory(dir=scratch)
        cls.addClassCleanup(cls.tmp.cleanup)
        tmp_path = Path(cls.tmp.name)
        try:
            flags = subprocess.check_output(
                [pkg_config, "--cflags", "--libs", "wayland-client", "x11"],
                text=True,
            ).split()
        except subprocess.CalledProcessError as exc:
            raise unittest.SkipTest("pkg-config failed: %s" % exc)

        cls.binary = tmp_path / "kwinpointer"
        cmd = [
            cc, "-O2", "-I", str(SCRIPTS), "-o", str(cls.binary),
            str(SCRIPTS / "kwinpointer.c"),
            str(SCRIPTS / "fake-input-protocol.c"),
        ] + flags
        built = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=120)
        if built.returncode != 0:
            raise AssertionError(
                "compile failed: %s" % (built.stderr or built.stdout))

        harness_source = tmp_path / "kwinpointer_flush_test.c"
        cls.harness = tmp_path / "kwinpointer_flush_test"
        harness_source.write_text(FLUSH_HARNESS, encoding="ascii")
        cmd = [
            cc, "-O2", "-I", str(SCRIPTS), "-o", str(cls.harness),
            str(harness_source),
            str(SCRIPTS / "fake-input-protocol.c"),
        ] + flags
        built = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=120)
        if built.returncode != 0:
            raise AssertionError(
                "harness compile failed: %s"
                % (built.stderr or built.stdout))

        ready_source = tmp_path / "kwinpointer_ready_test.c"
        cls.ready_harness = tmp_path / "kwinpointer_ready_test"
        ready_source.write_text(READY_HARNESS, encoding="ascii")
        cmd = [
            cc, "-O2", "-I", str(SCRIPTS), "-o", str(cls.ready_harness),
            str(ready_source),
            str(SCRIPTS / "fake-input-protocol.c"),
        ] + flags
        built = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=120)
        if built.returncode != 0:
            raise AssertionError(
                "ready harness compile failed: %s"
                % (built.stderr or built.stdout))

    def _run(self, *args):
        env = os.environ.copy()
        env["WAYLAND_DISPLAY"] = "opencode-test-missing-wayland"
        env["XDG_RUNTIME_DIR"] = self.tmp.name
        return subprocess.run(
            [str(self.binary)] + list(args),
            capture_output=True, text=True, timeout=10, env=env,
        )

    def test_scroll_rejects_extra_arguments_without_connecting(self):
        for args in (
            ("scroll", "0", "0", "junk"),
            ("scroll", "1", "0", "junk"),
            ("scroll", "1", "2", "3"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 2,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertIn("bad arguments", res.stderr)
                self.assertNotIn("WAYLAND_DISPLAY", res.stderr)

    def test_scroll_accepts_optional_horizontal_argument(self):
        res = self._run("scroll", "0", "0")
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self._run("scroll", "1", "0")
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("no WAYLAND_DISPLAY", res.stderr)

    def test_drag_rejects_invalid_ms_and_extra_arguments(self):
        for args in (
            ("drag", "0", "0", "1", "1", "10", "junk"),
            ("drag", "0", "0", "1", "1", "10", "--ready", "junk"),
            ("drag", "0", "0", "1", "1", "--ready", "--ready"),
            ("drag", "0", "0", "1", "1", "600001"),
            ("drag", "0", "0", "1", "1", "-1"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 2,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertIn("bad arguments", res.stderr)
                self.assertNotIn("WAYLAND_DISPLAY", res.stderr)

    def test_drag_accepts_ready_flag_without_connecting(self):
        for args in (
            ("drag", "0", "0", "1", "1", "--ready"),
            ("drag", "0", "0", "1", "1", "10", "--ready"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 1,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertNotIn("bad arguments", res.stderr)
                self.assertIn("no WAYLAND_DISPLAY", res.stderr)

    def test_move_path_rejects_invalid_ms_and_extra_arguments(self):
        for args in (
            ("move-path", "0", "0", "1", "1", "10", "junk"),
            ("move-path", "0", "0", "1", "1", "10", "--ready", "junk"),
            ("move-path", "0", "0", "1", "1", "--ready", "--ready"),
            ("move-path", "0", "0", "1", "1", "600001"),
            ("move-path", "0", "0", "1", "1", "-1"),
            ("move-path", "0", "0", "1"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 2,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertIn("bad arguments", res.stderr)
                self.assertNotIn("WAYLAND_DISPLAY", res.stderr)

    def test_move_path_accepts_ready_flag_without_connecting(self):
        for args in (
            ("move-path", "0", "0", "1", "1"),
            ("move-path", "0", "0", "1", "1", "--ready"),
            ("move-path", "0", "0", "1", "1", "10", "--ready"),
            ("move-path", "0", "0", "1", "1", "--ready", "10"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 1,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertNotIn("bad arguments", res.stderr)
                self.assertIn("no WAYLAND_DISPLAY", res.stderr)

    def test_move_path_ready_prints_without_button_events(self):
        expected_events = "MFRMFMFR"
        ready = subprocess.run(
            [str(self.ready_harness), "move-path", "--ready"],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(
            ready.returncode, 0,
            "move-path ready harness failed: %s%s"
            % (ready.stdout, ready.stderr),
        )
        self.assertEqual(ready.stdout, "ready\n")
        self.assertIn("events=" + expected_events, ready.stderr)

        plain = subprocess.run(
            [str(self.ready_harness), "move-path"],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(
            plain.returncode, 0,
            "move-path plain harness failed: %s%s"
            % (plain.stdout, plain.stderr),
        )
        self.assertEqual(plain.stdout, "")
        self.assertIn("events=" + expected_events, plain.stderr)

    def test_flush_treats_eagain_as_nonfatal(self):
        run = subprocess.run(
            [str(self.harness)], capture_output=True, text=True, timeout=15)
        self.assertEqual(
            run.returncode, 0,
            "harness failed: %s%s" % (run.stdout, run.stderr),
        )
        self.assertIn("kwinpointer_c_tests: OK", run.stdout)

    def test_drag_ready_prints_after_press_roundtrip_only_with_flag(self):
        expected_events = "MFRPFRMFMFRUFR"
        ready = subprocess.run(
            [str(self.ready_harness), "--ready"],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(
            ready.returncode, 0,
            "ready harness failed: %s%s" % (ready.stdout, ready.stderr),
        )
        self.assertEqual(ready.stdout, "ready\n")
        self.assertIn("events=" + expected_events, ready.stderr)

        plain = subprocess.run(
            [str(self.ready_harness)],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(
            plain.returncode, 0,
            "plain harness failed: %s%s" % (plain.stdout, plain.stderr),
        )
        self.assertEqual(plain.stdout, "")
        self.assertIn("events=" + expected_events, plain.stderr)


if __name__ == "__main__":
    unittest.main()
