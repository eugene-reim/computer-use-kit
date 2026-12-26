import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
#define main cursor_daemon_main
#include "cursor-daemon.c"
#undef main

static int failures = 0;

#define CHECK(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL: %s\n", msg); \
        failures++; \
    } \
} while (0)

static GVariant *make_meta(gboolean with_format, GVariant *format_value,
                           int width, int height, int stride) {
    GVariantBuilder b;
    g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&b, "{sv}", "width", g_variant_new_int32(width));
    g_variant_builder_add(&b, "{sv}", "height", g_variant_new_int32(height));
    g_variant_builder_add(&b, "{sv}", "stride", g_variant_new_int32(stride));
    if (with_format) {
        g_variant_builder_add(&b, "{sv}", "format", format_value);
    }
    return g_variant_builder_end(&b);
}

static void expect_ok(const char *name, GVariant *meta,
                      int ew, int eh, int es, int ef) {
    int w = 0, h = 0, s = 0, f = 0;
    char *err = NULL;
    gboolean ok = parse_capture_metadata(meta, &w, &h, &s, &f, &err);
    if (!ok) {
        fprintf(stderr, "FAIL: %s rejected: %s\n", name, err ? err : "?");
        failures++;
    } else if (w != ew || h != eh || s != es || f != ef) {
        fprintf(stderr, "FAIL: %s wrong values %d %d %d %d\n",
                name, w, h, s, f);
        failures++;
    }
    g_variant_unref(meta);
    g_free(err);
}

static void expect_bad(const char *name, GVariant *meta,
                       const char *needle) {
    int w = 0, h = 0, s = 0, f = 0;
    char *err = NULL;
    gboolean ok = parse_capture_metadata(meta, &w, &h, &s, &f, &err);
    if (ok) {
        fprintf(stderr, "FAIL: %s accepted\n", name);
        failures++;
    } else if (!err || !strstr(err, needle)) {
        fprintf(stderr, "FAIL: %s error=%s\n", name, err ? err : "(null)");
        failures++;
    }
    g_variant_unref(meta);
    g_free(err);
}

static void test_metadata(void) {
    int formats[] = {4, 5, 14, 15, 16};
    for (size_t i = 0; i < sizeof(formats) / sizeof(formats[0]); i++) {
        char name[64];
        snprintf(name, sizeof(name), "valid format %d", formats[i]);
        expect_ok(name,
                  make_meta(TRUE, g_variant_new_int32(formats[i]),
                            100, 50, 400),
                  100, 50, 400, formats[i]);
    }
    expect_bad("missing format",
               make_meta(FALSE, NULL, 100, 50, 400), "missing format");
    expect_bad("double format",
               make_meta(TRUE, g_variant_new_double(16.0), 100, 50, 400),
               "bad format");
    expect_bad("string format",
               make_meta(TRUE, g_variant_new_string("16"), 100, 50, 400),
               "bad format");
    expect_bad("unsupported format",
               make_meta(TRUE, g_variant_new_int32(99), 100, 50, 400),
               "unsupported screenshot format: 99");
    expect_bad("zero width",
               make_meta(TRUE, g_variant_new_int32(16), 0, 50, 400),
               "bad width");
    expect_bad("huge width",
               make_meta(TRUE, g_variant_new_int32(16), 16385, 50, 400),
               "bad width");
    expect_bad("huge height",
               make_meta(TRUE, g_variant_new_int32(16), 100, 16385, 400),
               "bad height");
    expect_bad("small stride",
               make_meta(TRUE, g_variant_new_int32(16), 100, 50, 399),
               "bad stride");
    expect_bad("huge stride",
               make_meta(TRUE, g_variant_new_int32(16), 100, 50, 65537),
               "bad stride");
    expect_bad("payload too large",
               make_meta(TRUE, g_variant_new_int32(16),
                         16384, 16384, 65536),
               "too large");
    expect_ok("payload boundary",
              make_meta(TRUE, g_variant_new_int32(16),
                        16384, 8192, 65536),
              16384, 8192, 65536, 16);
}

static GMutex reply_mutex;
static GCond reply_cond;
static gboolean reply_started;
static gboolean reply_release;

static void test_reply(int fd) {
    g_mutex_lock(&reply_mutex);
    reply_started = TRUE;
    g_cond_broadcast(&reply_cond);
    while (!reply_release) {
        g_cond_wait(&reply_cond, &reply_mutex);
    }
    g_mutex_unlock(&reply_mutex);
    const char *msg = "ok test\n";
    ssize_t n = write(fd, msg, strlen(msg));
    (void)n;
}

static void test_worker_nonblocking(void) {
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
        fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
        failures++;
        return;
    }
    if (setup_wake_pipe() < 0) {
        fprintf(stderr, "FAIL: wake pipe\n");
        failures++;
        close(sv[0]);
        close(sv[1]);
        return;
    }
    capture_reply_fn = test_reply;
    g_mutex_lock(&reply_mutex);
    reply_started = FALSE;
    reply_release = FALSE;
    g_mutex_unlock(&reply_mutex);

    CHECK(start_capture_job(sv[0]) == 1, "start_capture_job transfers fd");

    g_mutex_lock(&reply_mutex);
    gint64 deadline = g_get_monotonic_time() + 2 * G_TIME_SPAN_SECOND;
    while (!reply_started) {
        if (!g_cond_wait_until(&reply_cond, &reply_mutex, deadline)) {
            break;
        }
    }
    gboolean started = reply_started;
    gboolean released = reply_release;
    g_mutex_unlock(&reply_mutex);
    CHECK(started && !released, "capture worker runs without blocking caller");
    CHECK(capture_jobs[0] != NULL, "capture job tracked");

    g_mutex_lock(&reply_mutex);
    reply_release = TRUE;
    g_cond_broadcast(&reply_cond);
    g_mutex_unlock(&reply_mutex);

    struct pollfd pfd;
    pfd.fd = wake_pipe[0];
    pfd.events = POLLIN;
    pfd.revents = 0;
    int pr = poll(&pfd, 1, 2000);
    CHECK(pr > 0 && (pfd.revents & POLLIN), "wake pipe notified");
    char drain[64];
    while (read(wake_pipe[0], drain, sizeof(drain)) > 0) {
    }
    reap_capture_jobs();
    CHECK(capture_jobs[0] == NULL, "reap clears finished job");

    char response[64];
    size_t total = 0;
    for (;;) {
        ssize_t n = read(sv[1], response + total,
                         sizeof(response) - 1 - total);
        if (n > 0) {
            total += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        break;
    }
    response[total] = '\0';
    CHECK(strcmp(response, "ok test\n") == 0,
          "worker sent payload and closed client fd");
    close(sv[1]);
    close(wake_pipe[0]);
    wake_pipe[0] = -1;
    close(wake_pipe[1]);
    wake_pipe[1] = -1;
}

int main(void) {
    g_mutex_init(&reply_mutex);
    g_cond_init(&reply_cond);
    test_metadata();
    test_worker_nonblocking();
    g_mutex_clear(&reply_mutex);
    g_cond_clear(&reply_cond);
    if (failures) {
        fprintf(stderr, "daemon_c_tests: %d failures\n", failures);
        return 1;
    }
    printf("daemon_c_tests: OK\n");
    return 0;
}
'''


class DaemonCHarnessTests(unittest.TestCase):
    def test_capture_metadata_and_worker(self):
        cc = shutil.which("cc")
        pkg_config = shutil.which("pkg-config")
        if not cc or not pkg_config:
            self.skipTest("cc or pkg-config unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            source = tmp_path / "daemon_c_test.c"
            binary = tmp_path / "daemon_c_test"
            source.write_text(HARNESS, encoding="ascii")
            try:
                flags = subprocess.check_output(
                    [
                        pkg_config, "--cflags", "--libs",
                        "wayland-client", "cairo", "pangocairo",
                        "x11", "gio-2.0",
                    ],
                    text=True,
                ).split()
            except subprocess.CalledProcessError as exc:
                self.skipTest("pkg-config failed: %s" % exc)
            cmd = [
                cc, "-O2", "-I", str(ROOT / "skill" / "scripts"),
                "-o", str(binary), str(source),
                str(ROOT / "skill/scripts/"
                    "wlr-layer-shell-unstable-v1-protocol.c"),
            ] + flags + ["-lm"]
            built = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120
            )
            self.assertEqual(
                built.returncode, 0,
                "compile failed: %s" % (built.stderr or built.stdout),
            )
            run = subprocess.run(
                [str(binary)], capture_output=True, text=True, timeout=15
            )
            self.assertEqual(
                run.returncode, 0,
                "harness failed: %s%s" % (run.stdout, run.stderr),
            )
            self.assertIn("daemon_c_tests: OK", run.stdout)


if __name__ == "__main__":
    unittest.main()
