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


KEY_HARNESS = r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>
#include "fake-input-client-protocol.h"

static char events[512];

static void recordf(const char *fmt, ...) {
    size_t len = strlen(events);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(events + len, sizeof(events) - len, fmt, ap);
    va_end(ap);
}

static struct wl_display *test_connect(const char *name) {
    (void)name;
    return (struct wl_display *)1;
}

static struct wl_registry *test_get_registry(struct wl_display *display) {
    (void)display;
    return (struct wl_registry *)1;
}

static int test_add_listener(struct wl_registry *reg,
                             const struct wl_registry_listener *listener,
                             void *data) {
    listener->global(data, reg, 1,
                     org_kde_kwin_fake_input_interface.name, 1);
    return 0;
}

static void *test_bind(struct wl_registry *reg, uint32_t name,
                       const struct wl_interface *interface,
                       uint32_t version) {
    (void)reg;
    (void)name;
    (void)interface;
    (void)version;
    return (void *)1;
}

static void test_authenticate(struct org_kde_kwin_fake_input *fake_input,
                              const char *app_id, const char *reason) {
    (void)fake_input;
    (void)app_id;
    (void)reason;
}

static void test_keyboard_key(struct org_kde_kwin_fake_input *fake_input,
                              uint32_t code, uint32_t state) {
    (void)fake_input;
    recordf("K%u%s;", code, state ? "D" : "U");
}

static int test_roundtrip(struct wl_display *display) {
    (void)display;
    recordf("R;");
    return 0;
}

static int test_flush(struct wl_display *display) {
    (void)display;
    recordf("F;");
    return 0;
}

static int test_usleep(useconds_t usec) {
    recordf("U%u;", (unsigned)usec);
    return 0;
}

#define wl_display_connect test_connect
#define wl_display_get_registry test_get_registry
#define wl_registry_add_listener test_add_listener
#define wl_registry_bind test_bind
#define wl_display_roundtrip test_roundtrip
#define wl_display_flush test_flush
#define org_kde_kwin_fake_input_authenticate test_authenticate
#define org_kde_kwin_fake_input_keyboard_key test_keyboard_key
#define usleep test_usleep
#define main kwinpointer_main
#include "kwinpointer.c"
#undef main
#undef usleep
#undef org_kde_kwin_fake_input_keyboard_key
#undef org_kde_kwin_fake_input_authenticate
#undef wl_display_flush
#undef wl_display_roundtrip
#undef wl_registry_bind
#undef wl_registry_add_listener
#undef wl_display_get_registry
#undef wl_display_connect

int main(void) {
    char arg0[] = "--delay";
    char arg1[] = "25";
    char arg2[] = "42+30";
    char arg3[] = "42";
    char *args[] = {arg0, arg1, arg2, arg3};
    int rc = do_keys(4, args);
    fprintf(stderr, "rc=%d events=%s\n", rc, events);
    return rc;
}
'''


ACTION_HARNESS = r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>
#include "fake-input-client-protocol.h"

static char events[512];

static void recordf(const char *fmt, ...) {
    size_t len = strlen(events);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(events + len, sizeof(events) - len, fmt, ap);
    va_end(ap);
}

static struct wl_display *test_connect(const char *name) {
    (void)name;
    return (struct wl_display *)1;
}

static struct wl_registry *test_get_registry(struct wl_display *display) {
    (void)display;
    return (struct wl_registry *)1;
}

static int test_add_listener(struct wl_registry *reg,
                             const struct wl_registry_listener *listener,
                             void *data) {
    listener->global(data, reg, 1,
                     org_kde_kwin_fake_input_interface.name, 1);
    return 0;
}

static void *test_bind(struct wl_registry *reg, uint32_t name,
                       const struct wl_interface *interface,
                       uint32_t version) {
    (void)reg;
    (void)name;
    (void)interface;
    (void)version;
    return (void *)1;
}

static void test_authenticate(struct org_kde_kwin_fake_input *fake_input,
                              const char *app_id, const char *reason) {
    (void)fake_input;
    (void)app_id;
    (void)reason;
}

static void test_motion(struct org_kde_kwin_fake_input *fake_input,
                        wl_fixed_t dx, wl_fixed_t dy) {
    (void)fake_input;
    recordf("M%g,%g;", wl_fixed_to_double(dx), wl_fixed_to_double(dy));
}

static void test_button(struct org_kde_kwin_fake_input *fake_input,
                        uint32_t button, uint32_t state) {
    (void)fake_input;
    recordf("B%u%s;", button, state ? "D" : "U");
}

static void test_axis(struct org_kde_kwin_fake_input *fake_input,
                      uint32_t axis, wl_fixed_t value) {
    (void)fake_input;
    recordf("A%u=%.1f;", axis, wl_fixed_to_double(value));
}

static int test_roundtrip(struct wl_display *display) {
    (void)display;
    recordf("R;");
    return 0;
}

static int test_flush(struct wl_display *display) {
    (void)display;
    recordf("F;");
    return 0;
}

static int test_usleep(useconds_t usec) {
    recordf("U%u;", (unsigned)usec);
    return 0;
}

#define wl_display_connect test_connect
#define wl_display_get_registry test_get_registry
#define wl_registry_add_listener test_add_listener
#define wl_registry_bind test_bind
#define wl_display_roundtrip test_roundtrip
#define wl_display_flush test_flush
#define org_kde_kwin_fake_input_authenticate test_authenticate
#define org_kde_kwin_fake_input_pointer_motion test_motion
#define org_kde_kwin_fake_input_button test_button
#define org_kde_kwin_fake_input_axis test_axis
#define usleep test_usleep
#define main kwinpointer_main
#include "kwinpointer.c"
#undef main
#undef usleep
#undef org_kde_kwin_fake_input_axis
#undef org_kde_kwin_fake_input_button
#undef org_kde_kwin_fake_input_pointer_motion
#undef org_kde_kwin_fake_input_authenticate
#undef wl_display_flush
#undef wl_display_roundtrip
#undef wl_registry_bind
#undef wl_registry_add_listener
#undef wl_display_get_registry
#undef wl_display_connect

int main(int argc, char **argv) {
    int rc = kwinpointer_main(argc, argv);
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

        keys_source = tmp_path / "kwinpointer_keys_test.c"
        cls.keys_harness = tmp_path / "kwinpointer_keys_test"
        keys_source.write_text(KEY_HARNESS, encoding="ascii")
        cmd = [
            cc, "-O2", "-I", str(SCRIPTS), "-o", str(cls.keys_harness),
            str(keys_source),
            str(SCRIPTS / "fake-input-protocol.c"),
        ] + flags
        built = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=120)
        if built.returncode != 0:
            raise AssertionError(
                "keys harness compile failed: %s"
                % (built.stderr or built.stdout))

        action_source = tmp_path / "kwinpointer_action_test.c"
        cls.action_harness = tmp_path / "kwinpointer_action_test"
        action_source.write_text(ACTION_HARNESS, encoding="ascii")
        cmd = [
            cc, "-O2", "-I", str(SCRIPTS), "-o", str(cls.action_harness),
            str(action_source),
            str(SCRIPTS / "fake-input-protocol.c"),
        ] + flags
        built = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=120)
        if built.returncode != 0:
            raise AssertionError(
                "action harness compile failed: %s"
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

    def test_keys_rejects_bad_arguments_before_wayland(self):
        for args in (
            ("keys",),
            ("keys", "42+"),
            ("keys", "abc"),
            ("keys", "0"),
            ("keys", "--delay", "-1", "42"),
            ("keys", "--delay", "600001", "42"),
            ("keys", "42", "--delay"),
            ("keys", "--delay"),
            ("keys", "--delay", "--delay", "42"),
            ("keys", "42", "junk"),
        ):
            with self.subTest(args=args):
                res = self._run(*args)
                self.assertEqual(
                    res.returncode, 2,
                    "args=%r stderr=%r" % (args, res.stderr),
                )
                self.assertIn("bad arguments", res.stderr)
                self.assertNotIn("WAYLAND_DISPLAY", res.stderr)

    def test_keys_without_wayland_fails_with_wayland_error(self):
        res = self._run("keys", "42")
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("no WAYLAND_DISPLAY", res.stderr)

    def test_keys_harness_emits_press_release_and_delay(self):
        events = (
            "R;R;"
            "K42D;F;R;K30D;F;R;K30U;F;R;K42U;F;R;"
            "U25000;"
            "K42D;F;R;K42U;F;R;"
        )
        run = subprocess.run(
            [str(self.keys_harness)], capture_output=True, text=True,
            timeout=15)
        self.assertEqual(
            run.returncode, 0,
            "keys harness failed: %s%s" % (run.stdout, run.stderr))
        self.assertIn("rc=0 events=" + events, run.stderr)

    def _action_env(self, virtual):
        env = os.environ.copy()
        if virtual:
            env["COMPUTER_USE_VIRTUAL_SESSION"] = "test-session"
        else:
            env.pop("COMPUTER_USE_VIRTUAL_SESSION", None)
        return env

    def test_click_primes_pointer_before_button(self):
        expected_events = (
            "R;R;M0,0;F;R;U30000;"
            "B272D;F;R;U60000;B272U;F;R;U90000;R;"
        )
        run = subprocess.run(
            [str(self.action_harness), "click", "272"],
            capture_output=True, text=True, timeout=15,
            env=self._action_env(True))
        self.assertEqual(
            run.returncode, 0,
            "click action harness failed: %s%s"
            % (run.stdout, run.stderr))
        self.assertIn("rc=0 events=" + expected_events, run.stderr)

    def test_scroll_primes_pointer_before_axis(self):
        expected_events = (
            "R;R;M0,0;F;R;U30000;"
            "A0=30.0;F;R;"
        )
        run = subprocess.run(
            [str(self.action_harness), "scroll", "3", "0"],
            capture_output=True, text=True, timeout=15,
            env=self._action_env(True))
        self.assertEqual(
            run.returncode, 0,
            "scroll action harness failed: %s%s"
            % (run.stdout, run.stderr))
        self.assertIn("rc=0 events=" + expected_events, run.stderr)

    def test_click_and_scroll_do_not_prime_pointer_in_real_mode(self):
        cases = (
            (("click", "272"),
             "R;R;B272D;F;R;U60000;B272U;F;R;U90000;R;"),
            (("scroll", "3", "0"), "R;R;A0=30.0;F;R;"),
        )
        for args, expected_events in cases:
            with self.subTest(args=args):
                run = subprocess.run(
                    [str(self.action_harness)] + list(args),
                    capture_output=True, text=True, timeout=15,
                    env=self._action_env(False))
                self.assertEqual(
                    run.returncode, 0,
                    "action harness failed: %s%s"
                    % (run.stdout, run.stderr))
                self.assertIn(
                    "rc=0 events=" + expected_events, run.stderr)

    def test_down_and_up_prime_only_in_virtual_mode(self):
        cases = (
            (True, ("down", "272"),
             "R;R;M0,0;F;R;U30000;B272D;F;R;R;"),
            (True, ("up", "272"),
             "R;R;M0,0;F;R;U30000;B272U;F;R;R;"),
            (False, ("down", "272"),
             "R;R;B272D;F;R;R;"),
            (False, ("up", "272"),
             "R;R;B272U;F;R;R;"),
        )
        for virtual, args, expected_events in cases:
            with self.subTest(virtual=virtual, args=args):
                run = subprocess.run(
                    [str(self.action_harness)] + list(args),
                    capture_output=True, text=True, timeout=15,
                    env=self._action_env(virtual))
                self.assertEqual(
                    run.returncode, 0,
                    "action harness failed: %s%s"
                    % (run.stdout, run.stderr))
                self.assertIn(
                    "rc=0 events=" + expected_events, run.stderr)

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
