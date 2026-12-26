import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
#define _GNU_SOURCE
#include <gio/gio.h>

static gboolean test_fail_thread_create = FALSE;
static GThread *test_thread_try_new(const char *name, GThreadFunc func,
                                    gpointer data, GError **error) {
    if (test_fail_thread_create) {
        g_set_error(error, G_THREAD_ERROR, G_THREAD_ERROR_AGAIN,
                    "test thread failure");
        return NULL;
    }
    return g_thread_try_new(name, func, data, error);
}
#define g_thread_try_new test_thread_try_new
#define main cursor_daemon_main
#include "cursor-daemon.c"
#undef main
#undef g_thread_try_new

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

static GMutex many_mutex;
static GCond many_cond;
static int many_started;
static int many_release;

static void test_many_reply(int fd) {
    g_mutex_lock(&many_mutex);
    many_started++;
    g_cond_broadcast(&many_cond);
    while (!many_release) {
        g_cond_wait(&many_cond, &many_mutex);
    }
    g_mutex_unlock(&many_mutex);
    const char *msg = "ok many\n";
    ssize_t n = write(fd, msg, strlen(msg));
    (void)n;
}

static gboolean wait_all_jobs_done(int timeout_ms) {
    gint64 deadline = g_get_monotonic_time() +
                      (gint64)timeout_ms * G_TIME_SPAN_MILLISECOND;
    for (;;) {
        gboolean all = TRUE;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            struct capture_job *job = capture_jobs[i];
            if (job == NULL) continue;
            g_mutex_lock(&job->mutex);
            gboolean done = job->done;
            g_mutex_unlock(&job->mutex);
            if (!done) {
                all = FALSE;
                break;
            }
        }
        if (all) return TRUE;
        if (g_get_monotonic_time() >= deadline) return FALSE;
        g_usleep(1000);
    }
}

static void test_max_concurrent_capture_rejection(void) {
    if (setup_wake_pipe() < 0) {
        fprintf(stderr, "FAIL: wake pipe\n");
        failures++;
        return;
    }
    capture_reply_fn = test_many_reply;
    g_mutex_lock(&many_mutex);
    many_started = 0;
    many_release = 0;
    g_mutex_unlock(&many_mutex);
    int peers[MAX_CLIENTS];
    for (int i = 0; i < MAX_CLIENTS; i++) {
        int sv[2];
        peers[i] = -1;
        if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
            fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
            failures++;
            continue;
        }
        peers[i] = sv[1];
        CHECK(start_capture_job(sv[0]) == 1, "concurrent job accepted");
    }
    g_mutex_lock(&many_mutex);
    gint64 deadline = g_get_monotonic_time() + 2 * G_TIME_SPAN_SECOND;
    while (many_started < MAX_CLIENTS) {
        if (!g_cond_wait_until(&many_cond, &many_mutex, deadline)) break;
    }
    int started = many_started;
    g_mutex_unlock(&many_mutex);
    CHECK(started == MAX_CLIENTS, "all concurrent workers started");

    int extra[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, extra) == 0) {
        CHECK(start_capture_job(extra[0]) == 1,
              "overflow capture handled");
        char response[128];
        size_t total = 0;
        gboolean eof = FALSE;
        for (;;) {
            ssize_t n = read(extra[1], response + total,
                             sizeof(response) - 1 - total);
            if (n > 0) {
                total += (size_t)n;
                continue;
            }
            if (n < 0 && errno == EINTR) continue;
            if (n == 0) eof = TRUE;
            break;
        }
        response[total] = '\0';
        CHECK(strcmp(response,
                     "err capture too many concurrent captures\n") == 0,
              "overflow capture error sent");
        CHECK(eof, "overflow capture closes client fd");
        close(extra[1]);
    } else {
        fprintf(stderr, "FAIL: extra socketpair: %s\n", strerror(errno));
        failures++;
    }

    g_mutex_lock(&many_mutex);
    many_release = 1;
    g_cond_broadcast(&many_cond);
    g_mutex_unlock(&many_mutex);
    CHECK(wait_all_jobs_done(2000), "concurrent workers finished");
    reap_capture_jobs();
    for (int i = 0; i < MAX_CLIENTS; i++) {
        if (peers[i] < 0) continue;
        char response[64];
        size_t total = 0;
        for (;;) {
            ssize_t n = read(peers[i], response + total,
                             sizeof(response) - 1 - total);
            if (n > 0) {
                total += (size_t)n;
                continue;
            }
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        response[total] = '\0';
        CHECK(strcmp(response, "ok many\n") == 0,
              "concurrent worker reply received");
        close(peers[i]);
    }
    capture_reply_fn = handle_capture_command;
    close(wake_pipe[0]);
    wake_pipe[0] = -1;
    close(wake_pipe[1]);
    wake_pipe[1] = -1;
}

static void test_thread_failure_closes_fd(void) {
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
        fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
        failures++;
        return;
    }
    test_fail_thread_create = TRUE;
    CHECK(start_capture_job(sv[0]) == 1, "thread failure handled");
    test_fail_thread_create = FALSE;
    char response[256];
    size_t total = 0;
    gboolean eof = FALSE;
    for (;;) {
        ssize_t n = read(sv[1], response + total,
                         sizeof(response) - 1 - total);
        if (n > 0) {
            total += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n == 0) eof = TRUE;
        break;
    }
    response[total] = '\0';
    CHECK(strstr(response, "err capture failed to start worker") != NULL,
          "thread failure error sent");
    CHECK(strstr(response, "test thread failure") != NULL,
          "thread failure message included");
    CHECK(eof, "thread failure closes client fd");
    gboolean any = FALSE;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        if (capture_jobs[i] != NULL) any = TRUE;
    }
    CHECK(!any, "thread failure leaves no job slot");
    close(sv[1]);
}

static GMutex blocked_mutex;
static GCond blocked_cond;
static gboolean blocked_started;
static gboolean blocked_done;
static gboolean blocked_saw_socket_gone;
static gboolean blocked_saw_pid_gone;

static void test_blocked_send_reply(int fd) {
    int sndbuf = 4096;
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &sndbuf, sizeof(sndbuf));
    g_mutex_lock(&blocked_mutex);
    blocked_started = TRUE;
    g_cond_broadcast(&blocked_cond);
    g_mutex_unlock(&blocked_mutex);
    size_t len = 1 << 20;
    char *buf = g_malloc(len);
    memset(buf, 'x', len);
    send_all_timeout(fd, buf, len, 10000);
    g_free(buf);
    g_mutex_lock(&blocked_mutex);
    blocked_saw_socket_gone = (access(socket_path, F_OK) != 0);
    blocked_saw_pid_gone = (access(pid_path, F_OK) != 0);
    blocked_done = TRUE;
    g_cond_broadcast(&blocked_cond);
    g_mutex_unlock(&blocked_mutex);
}

static char test_dir[256];

static gboolean make_test_dir(void) {
    snprintf(test_dir, sizeof(test_dir), "/tmp/opencode/daemon-c-XXXXXX");
    if (mkdtemp(test_dir) == NULL) {
        fprintf(stderr, "FAIL: mkdtemp: %s\n", strerror(errno));
        failures++;
        return FALSE;
    }
    return TRUE;
}

static void test_cleanup_prompt_with_blocked_reply(void) {
    if (!make_test_dir()) return;
    snprintf(socket_path, sizeof(socket_path), "%s/sock", test_dir);
    if (setup_socket() < 0) {
        fprintf(stderr, "FAIL: setup_socket\n");
        failures++;
        rmdir(test_dir);
        return;
    }
    if (setup_wake_pipe() < 0) {
        fprintf(stderr, "FAIL: wake pipe\n");
        failures++;
        cleanup();
        rmdir(test_dir);
        return;
    }
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC,
                   0, sv) < 0) {
        fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
        failures++;
        cleanup();
        rmdir(test_dir);
        return;
    }
    capture_reply_fn = test_blocked_send_reply;
    g_mutex_lock(&blocked_mutex);
    blocked_started = FALSE;
    blocked_done = FALSE;
    blocked_saw_socket_gone = FALSE;
    blocked_saw_pid_gone = FALSE;
    g_mutex_unlock(&blocked_mutex);
    CHECK(start_capture_job(sv[0]) == 1, "blocked job started");
    g_mutex_lock(&blocked_mutex);
    gint64 deadline = g_get_monotonic_time() + 2 * G_TIME_SPAN_SECOND;
    while (!blocked_started) {
        if (!g_cond_wait_until(&blocked_cond, &blocked_mutex, deadline)) break;
    }
    gboolean started = blocked_started;
    g_mutex_unlock(&blocked_mutex);
    CHECK(started, "blocked reply started");
    g_usleep(20000);
    g_mutex_lock(&blocked_mutex);
    gboolean done_before = blocked_done;
    g_mutex_unlock(&blocked_mutex);
    CHECK(!done_before, "reply blocked before cleanup");
    gint64 t0 = g_get_monotonic_time();
    cleanup();
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(elapsed_ms < 500, "cleanup joins blocked worker promptly");
    CHECK(access(socket_path, F_OK) != 0, "cleanup unlinks socket");
    CHECK(access(pid_path, F_OK) != 0, "cleanup unlinks pid");
    g_mutex_lock(&blocked_mutex);
    gboolean saw_sock = blocked_saw_socket_gone;
    gboolean saw_pid = blocked_saw_pid_gone;
    gboolean done_after = blocked_done;
    g_mutex_unlock(&blocked_mutex);
    CHECK(done_after, "blocked worker finished");
    CHECK(saw_sock, "socket unlinked before worker join");
    CHECK(saw_pid, "pid unlinked before worker join");
    close(sv[1]);
    capture_reply_fn = handle_capture_command;
    rmdir(test_dir);
}

static void test_cleanup_preserves_replacement(void) {
    if (!make_test_dir()) return;
    snprintf(socket_path, sizeof(socket_path), "%s/sock", test_dir);
    if (setup_socket() < 0) {
        fprintf(stderr, "FAIL: setup_socket\n");
        failures++;
        rmdir(test_dir);
        return;
    }
    unlink(socket_path);
    unlink(pid_path);
    int newfd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (newfd < 0) {
        fprintf(stderr, "FAIL: replacement socket: %s\n", strerror(errno));
        failures++;
        cleanup();
        rmdir(test_dir);
        return;
    }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    strcpy(addr.sun_path, socket_path);
    if (bind(newfd, (struct sockaddr *)&addr, sizeof(addr)) < 0 ||
        listen(newfd, 1) < 0) {
        fprintf(stderr, "FAIL: replacement bind: %s\n", strerror(errno));
        failures++;
        close(newfd);
        cleanup();
        rmdir(test_dir);
        return;
    }
    FILE *f = fopen(pid_path, "w");
    if (f) {
        fprintf(f, "999999\n");
        fclose(f);
    }
    cleanup();
    CHECK(access(socket_path, F_OK) == 0,
          "cleanup keeps replacement socket");
    CHECK(access(pid_path, F_OK) == 0,
          "cleanup keeps replacement pid");
    char content[64] = "";
    FILE *rf = fopen(pid_path, "r");
    if (rf) {
        if (fgets(content, sizeof(content), rf) == NULL) content[0] = '\0';
        fclose(rf);
    }
    CHECK(strcmp(content, "999999\n") == 0,
          "replacement pid content intact");
    close(newfd);
    unlink(socket_path);
    unlink(pid_path);
    rmdir(test_dir);
}

static void test_capture_aborts_on_shutdown(void) {
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
        fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
        failures++;
        return;
    }
    CHECK(handle_command(sv[0], "quit") == 0, "quit handled");
    char response[64];
    ssize_t n = read(sv[1], response, sizeof(response) - 1);
    if (n > 0) response[n] = '\0';
    else response[0] = '\0';
    CHECK(strcmp(response, "ok quit\n") == 0, "quit replies ok");
    struct capture_frame frame;
    char *err = NULL;
    gint64 t0 = g_get_monotonic_time();
    gboolean ok = capture_workspace_frame(&frame, &err);
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(!ok, "capture aborts when shutting down");
    CHECK(err != NULL && strstr(err, "shutdown") != NULL,
          "capture reports shutdown");
    CHECK(elapsed_ms < 500, "capture shutdown is prompt");
    g_free(err);
    close(sv[0]);
    close(sv[1]);
}

int main(void) {
    setenv("DBUS_SESSION_BUS_ADDRESS",
           "unix:path=/tmp/opencode/no-such-session-bus", 1);
    g_mutex_init(&reply_mutex);
    g_cond_init(&reply_cond);
    g_mutex_init(&many_mutex);
    g_cond_init(&many_cond);
    g_mutex_init(&blocked_mutex);
    g_cond_init(&blocked_cond);
    test_metadata();
    test_worker_nonblocking();
    test_max_concurrent_capture_rejection();
    test_thread_failure_closes_fd();
    test_cleanup_prompt_with_blocked_reply();
    test_cleanup_preserves_replacement();
    test_capture_aborts_on_shutdown();
    g_mutex_clear(&blocked_mutex);
    g_cond_clear(&blocked_cond);
    g_mutex_clear(&many_mutex);
    g_cond_clear(&many_cond);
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
