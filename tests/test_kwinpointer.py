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

    def test_flush_treats_eagain_as_nonfatal(self):
        run = subprocess.run(
            [str(self.harness)], capture_output=True, text=True, timeout=15)
        self.assertEqual(
            run.returncode, 0,
            "harness failed: %s%s" % (run.stdout, run.stderr),
        )
        self.assertIn("kwinpointer_c_tests: OK", run.stdout)


if __name__ == "__main__":
    unittest.main()
