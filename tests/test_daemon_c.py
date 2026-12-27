import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
#define _GNU_SOURCE
#include <stdint.h>
#include <gio/gio.h>
#include <wayland-client.h>
#include <cairo/cairo.h>
#include "wlr-layer-shell-unstable-v1-client-protocol.h"

static int test_surface_destroy_calls;
static int test_layer_destroy_calls;
static int test_buffer_destroy_calls;
static int test_pool_destroy_calls;
static int test_surface_commit_calls;
static int test_surface_attach_calls;
static int test_surface_damage_calls;
static int test_last_damage_w;
static int test_last_damage_h;
static int test_layer_set_size_calls;
static int test_layer_size_w;
static int test_layer_size_h;
static int test_layer_set_margin_calls;
static int test_layer_margin_top;
static int test_layer_margin_left;
static int test_input_region_calls;
static int test_ack_configure_calls;
static int test_buffer_creates;
static int test_pool_creates;
static struct wl_surface *test_last_attached_surface;
static struct wl_buffer *test_last_attached_buffer;

struct test_buffer_binding {
    struct wl_buffer *buffer;
    const struct wl_buffer_listener *listener;
    void *data;
};
static struct test_buffer_binding test_buffer_bindings[64];
static int test_buffer_binding_count;

static int test_release_buffer(struct wl_buffer *buffer) {
    for (int i = 0; i < test_buffer_binding_count; i++) {
        struct test_buffer_binding *binding = &test_buffer_bindings[i];
        if (binding->buffer == buffer && binding->listener != NULL &&
            binding->listener->release != NULL) {
            binding->listener->release(binding->data, buffer);
            return 1;
        }
    }
    return 0;
}

static void test_reset_wayland_stubs(void) {
    test_buffer_binding_count = 0;
    test_surface_destroy_calls = 0;
    test_layer_destroy_calls = 0;
    test_buffer_destroy_calls = 0;
    test_pool_destroy_calls = 0;
    test_surface_commit_calls = 0;
    test_surface_attach_calls = 0;
    test_surface_damage_calls = 0;
    test_last_damage_w = 0;
    test_last_damage_h = 0;
    test_layer_set_size_calls = 0;
    test_layer_size_w = 0;
    test_layer_size_h = 0;
    test_layer_set_margin_calls = 0;
    test_layer_margin_top = 0;
    test_layer_margin_left = 0;
    test_input_region_calls = 0;
    test_ack_configure_calls = 0;
    test_buffer_creates = 0;
    test_pool_creates = 0;
    test_last_attached_surface = NULL;
    test_last_attached_buffer = NULL;
}

static struct wl_surface *test_wl_compositor_create_surface(
        struct wl_compositor *compositor) {
    (void)compositor;
    return (struct wl_surface *)(uintptr_t)0x101;
}

static void test_wl_surface_set_buffer_scale(struct wl_surface *surface,
                                             int32_t scale) {
    (void)surface;
    (void)scale;
}

static struct wl_region *test_wl_compositor_create_region(
        struct wl_compositor *compositor) {
    (void)compositor;
    return (struct wl_region *)(uintptr_t)0x102;
}

static void test_wl_region_destroy(struct wl_region *region) {
    (void)region;
}

static void test_wl_surface_set_input_region(struct wl_surface *surface,
                                             struct wl_region *region) {
    if (surface != NULL && region != NULL) test_input_region_calls++;
}

static void test_wl_surface_commit(struct wl_surface *surface) {
    (void)surface;
    test_surface_commit_calls++;
}

static void test_wl_surface_destroy(struct wl_surface *surface) {
    (void)surface;
    test_surface_destroy_calls++;
}

static void test_wl_surface_attach(struct wl_surface *surface,
                                   struct wl_buffer *buffer,
                                   int32_t x, int32_t y) {
    (void)x;
    (void)y;
    test_surface_attach_calls++;
    test_last_attached_surface = surface;
    test_last_attached_buffer = buffer;
}

static void test_wl_surface_damage_buffer(struct wl_surface *surface,
                                          int32_t x, int32_t y,
                                          int32_t width, int32_t height) {
    (void)surface;
    (void)x;
    (void)y;
    test_surface_damage_calls++;
    test_last_damage_w = width;
    test_last_damage_h = height;
}

static struct wl_shm_pool *test_wl_shm_create_pool(struct wl_shm *shm,
                                                   int32_t fd,
                                                   int32_t size) {
    (void)shm;
    (void)fd;
    (void)size;
    test_pool_creates++;
    return (struct wl_shm_pool *)(uintptr_t)(0x200 + test_pool_creates);
}

static struct wl_buffer *test_wl_shm_pool_create_buffer(
        struct wl_shm_pool *pool, int32_t offset, int32_t width,
        int32_t height, int32_t stride, uint32_t format) {
    (void)pool;
    (void)offset;
    (void)width;
    (void)height;
    (void)stride;
    (void)format;
    test_buffer_creates++;
    return (struct wl_buffer *)(uintptr_t)(0x300 + test_buffer_creates);
}

static void test_wl_shm_pool_destroy(struct wl_shm_pool *pool) {
    (void)pool;
    test_pool_destroy_calls++;
}

static int test_wl_buffer_add_listener(
        struct wl_buffer *buffer, const struct wl_buffer_listener *listener,
        void *data) {
    if (test_buffer_binding_count <
        (int)(sizeof(test_buffer_bindings) /
              sizeof(test_buffer_bindings[0]))) {
        struct test_buffer_binding *binding =
            &test_buffer_bindings[test_buffer_binding_count++];
        binding->buffer = buffer;
        binding->listener = listener;
        binding->data = data;
    }
    return 0;
}

static void test_wl_buffer_destroy(struct wl_buffer *buffer) {
    for (int i = 0; i < test_buffer_binding_count; i++) {
        if (test_buffer_bindings[i].buffer == buffer) {
            test_buffer_bindings[i].listener = NULL;
            test_buffer_bindings[i].data = NULL;
        }
    }
    test_buffer_destroy_calls++;
}

static struct zwlr_layer_surface_v1 *test_zwlr_get_layer_surface(
        struct zwlr_layer_shell_v1 *shell, struct wl_surface *surface,
        struct wl_output *output, uint32_t layer, const char *namespace) {
    (void)shell;
    (void)surface;
    (void)output;
    (void)layer;
    (void)namespace;
    return (struct zwlr_layer_surface_v1 *)(uintptr_t)0x401;
}

static int test_zwlr_layer_surface_add_listener(
        struct zwlr_layer_surface_v1 *layer_surface,
        const struct zwlr_layer_surface_v1_listener *listener, void *data) {
    (void)layer_surface;
    (void)listener;
    (void)data;
    return 0;
}

static void test_zwlr_layer_surface_set_size(
        struct zwlr_layer_surface_v1 *layer_surface,
        uint32_t width, uint32_t height) {
    (void)layer_surface;
    test_layer_set_size_calls++;
    test_layer_size_w = (int)width;
    test_layer_size_h = (int)height;
}

static void test_zwlr_layer_surface_set_anchor(
        struct zwlr_layer_surface_v1 *layer_surface, uint32_t anchor) {
    (void)layer_surface;
    (void)anchor;
}

static void test_zwlr_layer_surface_set_exclusive_zone(
        struct zwlr_layer_surface_v1 *layer_surface, int32_t zone) {
    (void)layer_surface;
    (void)zone;
}

static void test_zwlr_layer_surface_set_keyboard_interactivity(
        struct zwlr_layer_surface_v1 *layer_surface,
        uint32_t keyboard_interactivity) {
    (void)layer_surface;
    (void)keyboard_interactivity;
}

static void test_zwlr_layer_surface_set_margin(
        struct zwlr_layer_surface_v1 *layer_surface,
        int32_t top, int32_t right, int32_t bottom, int32_t left) {
    (void)layer_surface;
    (void)right;
    (void)bottom;
    test_layer_set_margin_calls++;
    test_layer_margin_top = top;
    test_layer_margin_left = left;
}

static void test_zwlr_layer_surface_destroy(
        struct zwlr_layer_surface_v1 *layer_surface) {
    (void)layer_surface;
    test_layer_destroy_calls++;
}

static void test_zwlr_layer_surface_ack_configure(
        struct zwlr_layer_surface_v1 *layer_surface, uint32_t serial) {
    (void)layer_surface;
    (void)serial;
    test_ack_configure_calls++;
}

#define wl_compositor_create_surface test_wl_compositor_create_surface
#define wl_surface_set_buffer_scale test_wl_surface_set_buffer_scale
#define wl_compositor_create_region test_wl_compositor_create_region
#define wl_region_destroy test_wl_region_destroy
#define wl_surface_set_input_region test_wl_surface_set_input_region
#define wl_surface_commit test_wl_surface_commit
#define wl_surface_destroy test_wl_surface_destroy
#define wl_surface_attach test_wl_surface_attach
#define wl_surface_damage_buffer test_wl_surface_damage_buffer
#define wl_shm_create_pool test_wl_shm_create_pool
#define wl_shm_pool_create_buffer test_wl_shm_pool_create_buffer
#define wl_shm_pool_destroy test_wl_shm_pool_destroy
#define wl_buffer_add_listener test_wl_buffer_add_listener
#define wl_buffer_destroy test_wl_buffer_destroy
#define zwlr_layer_shell_v1_get_layer_surface test_zwlr_get_layer_surface
#define zwlr_layer_surface_v1_add_listener test_zwlr_layer_surface_add_listener
#define zwlr_layer_surface_v1_set_size test_zwlr_layer_surface_set_size
#define zwlr_layer_surface_v1_set_anchor test_zwlr_layer_surface_set_anchor
#define zwlr_layer_surface_v1_set_exclusive_zone \
    test_zwlr_layer_surface_set_exclusive_zone
#define zwlr_layer_surface_v1_set_keyboard_interactivity \
    test_zwlr_layer_surface_set_keyboard_interactivity
#define zwlr_layer_surface_v1_set_margin test_zwlr_layer_surface_set_margin
#define zwlr_layer_surface_v1_destroy test_zwlr_layer_surface_destroy
#define zwlr_layer_surface_v1_ack_configure \
    test_zwlr_layer_surface_ack_configure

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

typedef GDBusConnection *(*TestBusGetFn)(GBusType, GCancellable *,
                                         GError **);
typedef GVariant *(*TestDBusCallFn)(GDBusConnection *, const gchar *,
    const gchar *, const gchar *, const gchar *, GVariant *,
    const GVariantType *, GDBusCallFlags, gint, GUnixFDList *,
    GUnixFDList **, GCancellable *, GError **);
typedef GCancellable *(*TestCancellableNewFn)(void);
static TestBusGetFn test_bus_get_impl = NULL;
static TestDBusCallFn test_dbus_call_impl = NULL;
static TestCancellableNewFn test_cancellable_new_impl = NULL;
static GDBusConnection *test_g_bus_get_sync(GBusType bus_type,
                                            GCancellable *cancellable,
                                            GError **error);
static GVariant *test_g_dbus_call(GDBusConnection *connection,
    const gchar *bus_name, const gchar *object_path,
    const gchar *interface_name, const gchar *method_name,
    GVariant *parameters, const GVariantType *reply_type,
    GDBusCallFlags flags, gint timeout_msec, GUnixFDList *fd_list,
    GUnixFDList **out_fd_list, GCancellable *cancellable, GError **error);
static GCancellable *test_g_cancellable_new(void);

#define g_bus_get_sync test_g_bus_get_sync
#define g_dbus_connection_call_with_unix_fd_list_sync test_g_dbus_call
#define g_cancellable_new test_g_cancellable_new
#define g_thread_try_new test_thread_try_new
#define main cursor_daemon_main
#include "cursor-daemon.c"
#undef main
#undef g_thread_try_new
#undef g_cancellable_new
#undef g_dbus_connection_call_with_unix_fd_list_sync
#undef g_bus_get_sync

static GDBusConnection *test_g_bus_get_sync(GBusType bus_type,
                                            GCancellable *cancellable,
                                            GError **error) {
    if (test_bus_get_impl != NULL)
        return test_bus_get_impl(bus_type, cancellable, error);
    return g_bus_get_sync(bus_type, cancellable, error);
}

static GVariant *test_g_dbus_call(GDBusConnection *connection,
    const gchar *bus_name, const gchar *object_path,
    const gchar *interface_name, const gchar *method_name,
    GVariant *parameters, const GVariantType *reply_type,
    GDBusCallFlags flags, gint timeout_msec, GUnixFDList *fd_list,
    GUnixFDList **out_fd_list, GCancellable *cancellable, GError **error) {
    if (test_dbus_call_impl != NULL)
        return test_dbus_call_impl(connection, bus_name, object_path,
            interface_name, method_name, parameters, reply_type, flags,
            timeout_msec, fd_list, out_fd_list, cancellable, error);
    return g_dbus_connection_call_with_unix_fd_list_sync(connection,
        bus_name, object_path, interface_name, method_name, parameters,
        reply_type, flags, timeout_msec, fd_list, out_fd_list,
        cancellable, error);
}

static GCancellable *test_g_cancellable_new(void) {
    if (test_cancellable_new_impl != NULL)
        return test_cancellable_new_impl();
    return g_cancellable_new();
}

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

static GMutex fake_mutex;
static GCond fake_cond;
static int fake_bus_mode;
static gboolean fake_bus_called;
static gboolean fake_bus_started;
static gboolean fake_bus_saw_cancel;
static gboolean fake_bus_timed_out;
static int fake_call_mode;
static gboolean fake_call_called;
static gboolean fake_call_done;
static int fake_width = 4;
static int fake_height = 2;
static int fake_stride = 16;
static int fake_format = 16;
static unsigned char fake_payload[4096];
static size_t fake_payload_len;
static size_t fake_payload_write;
static gboolean fake_hold_writer;
static int fake_saved_writer_fd = -1;
static gboolean test_shutdown_on_new_cancellable;
static gboolean test_track_cancellable;
static GCancellable *test_created_cancellable;

static void reset_fake_dbus(void) {
    g_mutex_lock(&fake_mutex);
    fake_bus_mode = 0;
    fake_bus_called = FALSE;
    fake_bus_started = FALSE;
    fake_bus_saw_cancel = FALSE;
    fake_bus_timed_out = FALSE;
    fake_call_mode = 0;
    fake_call_called = FALSE;
    fake_call_done = FALSE;
    fake_width = 4;
    fake_height = 2;
    fake_stride = 16;
    fake_format = 16;
    fake_payload_len = 0;
    fake_payload_write = 0;
    fake_hold_writer = FALSE;
    if (fake_saved_writer_fd >= 0) {
        close(fake_saved_writer_fd);
        fake_saved_writer_fd = -1;
    }
    g_mutex_unlock(&fake_mutex);
    test_bus_get_impl = NULL;
    test_dbus_call_impl = NULL;
    test_cancellable_new_impl = NULL;
    test_shutdown_on_new_cancellable = FALSE;
    test_track_cancellable = FALSE;
    if (test_created_cancellable != NULL) {
        g_object_unref(test_created_cancellable);
        test_created_cancellable = NULL;
    }
}

static GDBusConnection *fake_bus_get_sync(GBusType bus_type,
                                          GCancellable *cancellable,
                                          GError **error) {
    (void)bus_type;
    g_mutex_lock(&fake_mutex);
    int mode = fake_bus_mode;
    fake_bus_called = TRUE;
    fake_bus_started = TRUE;
    g_cond_broadcast(&fake_cond);
    g_mutex_unlock(&fake_mutex);
    if (mode == 2) {
        return (GDBusConnection *)g_object_new(G_TYPE_OBJECT, NULL);
    }
    gboolean cancelled = FALSE;
    gint64 deadline = g_get_monotonic_time() + 1500 * G_TIME_SPAN_MILLISECOND;
    while (g_get_monotonic_time() < deadline) {
        if (cancellable != NULL && g_cancellable_is_cancelled(cancellable)) {
            cancelled = TRUE;
            break;
        }
        g_usleep(1000);
    }
    g_mutex_lock(&fake_mutex);
    fake_bus_saw_cancel = cancelled;
    fake_bus_timed_out = !cancelled;
    g_mutex_unlock(&fake_mutex);
    if (cancelled) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_CANCELLED,
                            "stub D-Bus cancelled");
    } else {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT,
                            "stub D-Bus timed out");
    }
    return NULL;
}

static gboolean fake_write_all(int fd, const unsigned char *data, size_t len) {
    while (len > 0) {
        ssize_t n = write(fd, data, len);
        if (n > 0) {
            data += n;
            len -= (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        return FALSE;
    }
    return TRUE;
}

static GVariant *fake_dbus_call(GDBusConnection *connection,
    const gchar *bus_name, const gchar *object_path,
    const gchar *interface_name, const gchar *method_name,
    GVariant *parameters, const GVariantType *reply_type,
    GDBusCallFlags flags, gint timeout_msec, GUnixFDList *fd_list,
    GUnixFDList **out_fd_list, GCancellable *cancellable, GError **error) {
    (void)connection;
    (void)bus_name;
    (void)object_path;
    (void)interface_name;
    (void)method_name;
    (void)parameters;
    (void)reply_type;
    (void)flags;
    (void)timeout_msec;
    (void)out_fd_list;
    g_mutex_lock(&fake_mutex);
    fake_call_called = TRUE;
    int mode = fake_call_mode;
    int w = fake_width;
    int h = fake_height;
    int s = fake_stride;
    int f = fake_format;
    size_t write_len = fake_payload_write;
    gboolean hold = fake_hold_writer;
    g_mutex_unlock(&fake_mutex);
    if (mode == 0) {
        return g_dbus_connection_call_with_unix_fd_list_sync(connection,
            bus_name, object_path, interface_name, method_name, parameters,
            reply_type, flags, timeout_msec, fd_list, out_fd_list,
            cancellable, error);
    }
    if (fd_list != NULL) {
        GError *list_err = NULL;
        int wfd = g_unix_fd_list_get(fd_list, 0, &list_err);
        if (list_err != NULL) g_error_free(list_err);
        if (wfd >= 0) {
            if (write_len > fake_payload_len)
                write_len = fake_payload_len;
            if (write_len > 0)
                fake_write_all(wfd, fake_payload, write_len);
            if (hold) {
                g_mutex_lock(&fake_mutex);
                fake_saved_writer_fd = wfd;
                g_mutex_unlock(&fake_mutex);
                wfd = -1;
            }
            if (wfd >= 0) close(wfd);
        }
    }
    g_mutex_lock(&fake_mutex);
    fake_call_done = TRUE;
    g_cond_broadcast(&fake_cond);
    g_mutex_unlock(&fake_mutex);
    if (cancellable != NULL && g_cancellable_is_cancelled(cancellable)) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_CANCELLED,
                            "stub call cancelled");
        return NULL;
    }
    GVariantBuilder outer;
    g_variant_builder_init(&outer, G_VARIANT_TYPE("(a{sv})"));
    g_variant_builder_add_value(
        &outer, make_meta(TRUE, g_variant_new_int32(f), w, h, s));
    return g_variant_builder_end(&outer);
}

static GCancellable *fake_cancellable_new(void) {
    GCancellable *c = g_cancellable_new();
    if (test_track_cancellable) {
        test_created_cancellable = g_object_ref(c);
        test_track_cancellable = FALSE;
    }
    if (test_shutdown_on_new_cancellable) {
        test_shutdown_on_new_cancellable = FALSE;
        request_shutdown();
    }
    return c;
}

struct capture_call_result {
    gboolean ok;
    char *err;
    struct capture_frame frame;
    gboolean finished;
};

static gpointer capture_call_thread(gpointer arg) {
    struct capture_call_result *r = arg;
    char *err = NULL;
    r->ok = capture_workspace_frame(&r->frame, &err);
    r->err = err;
    g_mutex_lock(&fake_mutex);
    r->finished = TRUE;
    g_cond_broadcast(&fake_cond);
    g_mutex_unlock(&fake_mutex);
    return NULL;
}

static gboolean wait_fake_flag(gboolean *flag, int timeout_ms) {
    gint64 deadline = g_get_monotonic_time() +
                      (gint64)timeout_ms * G_TIME_SPAN_MILLISECOND;
    g_mutex_lock(&fake_mutex);
    while (!*flag) {
        if (!g_cond_wait_until(&fake_cond, &fake_mutex, deadline)) break;
    }
    gboolean seen = *flag;
    g_mutex_unlock(&fake_mutex);
    return seen;
}

static void capture_result_clear(struct capture_call_result *r) {
    if (r->frame.data != NULL) {
        g_byte_array_unref(r->frame.data);
        r->frame.data = NULL;
    }
    g_free(r->err);
    r->err = NULL;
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
    struct stat pid_before;
    if (lstat(pid_path, &pid_before) != 0) {
        fprintf(stderr, "FAIL: replacement pid stat: %s\n", strerror(errno));
        failures++;
    }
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
    struct stat pid_after;
    if (lstat(pid_path, &pid_after) == 0) {
        CHECK(pid_before.st_dev == pid_after.st_dev &&
              pid_before.st_ino == pid_after.st_ino,
              "replacement pid overwrites existing inode");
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

static void test_setup_socket_replaces_stale_pid_inode(void) {
    if (!make_test_dir()) return;
    snprintf(socket_path, sizeof(socket_path), "%s/sock", test_dir);
    snprintf(pid_path, sizeof(pid_path), "%s.pid", socket_path);
    FILE *f = fopen(pid_path, "w");
    if (!f) {
        fprintf(stderr, "FAIL: stale pid create: %s\n", strerror(errno));
        failures++;
        rmdir(test_dir);
        return;
    }
    fprintf(f, "424242\n");
    fclose(f);
    struct stat stale_st;
    if (lstat(pid_path, &stale_st) != 0) {
        fprintf(stderr, "FAIL: stale pid stat: %s\n", strerror(errno));
        failures++;
        unlink(pid_path);
        rmdir(test_dir);
        return;
    }
    if (setup_socket() < 0) {
        fprintf(stderr, "FAIL: setup_socket\n");
        failures++;
        unlink(pid_path);
        rmdir(test_dir);
        return;
    }
    struct stat fresh_st;
    if (lstat(pid_path, &fresh_st) != 0) {
        fprintf(stderr, "FAIL: fresh pid stat: %s\n", strerror(errno));
        failures++;
    } else {
        CHECK(fresh_st.st_dev != stale_st.st_dev ||
              fresh_st.st_ino != stale_st.st_ino,
              "setup_socket creates fresh pid inode");
    }
    char content[64] = "";
    FILE *rf = fopen(pid_path, "r");
    if (rf) {
        if (fgets(content, sizeof(content), rf) == NULL) content[0] = '\0';
        fclose(rf);
    }
    char expected[32];
    snprintf(expected, sizeof(expected), "%ld\n", (long)getpid());
    CHECK(strcmp(content, expected) == 0, "setup_socket writes own pid");
    cleanup();
    CHECK(access(pid_path, F_OK) != 0, "cleanup removes owned pid");
    CHECK(access(socket_path, F_OK) != 0, "cleanup removes owned socket");
    rmdir(test_dir);
}

static void test_register_cancellable_cancels_on_shutdown(void) {
    g_atomic_int_set(&shutdown_flag, 0);
    GCancellable *c = g_cancellable_new();
    CHECK(!g_cancellable_is_cancelled(c), "fresh cancellable not cancelled");
    request_shutdown();
    register_cancellable(c);
    CHECK(g_cancellable_is_cancelled(c),
          "register_cancellable cancels when shutdown requested");
    unregister_cancellable(c);
    CHECK(active_cancellables == NULL, "unregister removes entry");
    g_object_unref(c);
    g_atomic_int_set(&shutdown_flag, 0);
}

static void test_capture_shutdown_between_check_and_registration(void) {
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
    fake_bus_mode = 1;
    fake_call_mode = 1;
    test_bus_get_impl = fake_bus_get_sync;
    test_dbus_call_impl = fake_dbus_call;
    test_cancellable_new_impl = fake_cancellable_new;
    test_track_cancellable = TRUE;
    test_shutdown_on_new_cancellable = TRUE;
    struct capture_frame frame;
    memset(&frame, 0, sizeof(frame));
    char *err = NULL;
    gint64 t0 = g_get_monotonic_time();
    gboolean ok = capture_workspace_frame(&frame, &err);
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(!ok, "capture aborts when shutdown preempts registration");
    CHECK(err != NULL && strstr(err, "shutdown") != NULL,
          "preempted capture reports shutdown");
    CHECK(elapsed_ms < 500, "preempted capture returns promptly");
    g_mutex_lock(&fake_mutex);
    gboolean bus_called = fake_bus_called;
    g_mutex_unlock(&fake_mutex);
    CHECK(!bus_called, "shutdown preempts D-Bus call");
    CHECK(test_created_cancellable != NULL &&
          g_cancellable_is_cancelled(test_created_cancellable),
          "registration cancels pre-shutdown cancellable");
    CHECK(active_cancellables == NULL, "preempted cancellable unregistered");
    if (frame.data != NULL) g_byte_array_unref(frame.data);
    g_free(err);
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
}

static void test_capture_cancels_slow_dbus(void) {
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
    fake_bus_mode = 1;
    test_bus_get_impl = fake_bus_get_sync;
    test_dbus_call_impl = fake_dbus_call;
    struct capture_call_result result;
    memset(&result, 0, sizeof(result));
    GThread *thread = g_thread_new("test-slow-bus", capture_call_thread,
                                   &result);
    CHECK(wait_fake_flag(&fake_bus_started, 2000), "slow D-Bus started");
    gint64 t0 = g_get_monotonic_time();
    request_shutdown();
    cancel_active_captures();
    g_thread_join(thread);
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(elapsed_ms < 500, "slow D-Bus cancels promptly");
    CHECK(!result.ok, "slow D-Bus capture fails on shutdown");
    CHECK(result.err != NULL && strstr(result.err, "shutdown") != NULL,
          "slow D-Bus reports shutdown");
    g_mutex_lock(&fake_mutex);
    gboolean saw_cancel = fake_bus_saw_cancel;
    gboolean timed_out = fake_bus_timed_out;
    g_mutex_unlock(&fake_mutex);
    CHECK(saw_cancel, "slow D-Bus observed cancellation");
    CHECK(!timed_out, "slow D-Bus did not time out");
    CHECK(active_cancellables == NULL, "slow D-Bus cancellable cleaned");
    capture_result_clear(&result);
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
}

static void test_capture_wait_loop_shutdown(void) {
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
    for (size_t i = 0; i < 100; i++)
        fake_payload[i] = (unsigned char)i;
    fake_payload_len = 100;
    fake_payload_write = 8;
    fake_width = 10;
    fake_height = 5;
    fake_stride = 40;
    fake_format = 16;
    fake_bus_mode = 2;
    fake_call_mode = 1;
    fake_hold_writer = TRUE;
    test_bus_get_impl = fake_bus_get_sync;
    test_dbus_call_impl = fake_dbus_call;
    struct capture_call_result result;
    memset(&result, 0, sizeof(result));
    GThread *thread = g_thread_new("test-wait-loop", capture_call_thread,
                                   &result);
    CHECK(wait_fake_flag(&fake_call_done, 2000), "fake D-Bus call completed");
    g_usleep(120000);
    g_mutex_lock(&fake_mutex);
    gboolean finished_before = result.finished;
    g_mutex_unlock(&fake_mutex);
    CHECK(!finished_before, "blocked payload capture still waiting");
    gint64 t0 = g_get_monotonic_time();
    request_shutdown();
    g_thread_join(thread);
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(elapsed_ms < 500, "wait loop notices shutdown promptly");
    CHECK(!result.ok, "blocked payload capture aborts on shutdown");
    CHECK(result.err != NULL && strstr(result.err, "shutdown") != NULL,
          "blocked payload reports shutdown");
    CHECK(active_cancellables == NULL, "cancellable cleaned after wait");
    capture_result_clear(&result);
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
}

static void test_capture_with_fake_dbus_success(void) {
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
    for (size_t i = 0; i < 32; i++)
        fake_payload[i] = (unsigned char)(i * 3 + 1);
    fake_payload_len = 32;
    fake_payload_write = 32;
    fake_width = 4;
    fake_height = 2;
    fake_stride = 16;
    fake_format = 16;
    fake_bus_mode = 2;
    fake_call_mode = 1;
    fake_hold_writer = FALSE;
    test_bus_get_impl = fake_bus_get_sync;
    test_dbus_call_impl = fake_dbus_call;
    struct capture_frame frame;
    memset(&frame, 0, sizeof(frame));
    char *err = NULL;
    gint64 t0 = g_get_monotonic_time();
    gboolean ok = capture_workspace_frame(&frame, &err);
    gint64 elapsed_ms = (g_get_monotonic_time() - t0) / 1000;
    CHECK(ok, "fake D-Bus capture succeeds");
    CHECK(elapsed_ms < 1000, "fake capture completes promptly");
    CHECK(frame.width == 4 && frame.height == 2 &&
          frame.stride == 16 && frame.format == 16,
          "fake capture metadata");
    CHECK(frame.data != NULL && frame.data->len == 32,
          "fake capture payload length");
    if (frame.data != NULL && frame.data->len == 32) {
        CHECK(memcmp(frame.data->data, fake_payload, 32) == 0,
              "fake capture payload bytes");
        g_byte_array_unref(frame.data);
    }
    g_free(err);
    g_mutex_lock(&fake_mutex);
    gboolean called = fake_call_called;
    g_mutex_unlock(&fake_mutex);
    CHECK(called, "fake D-Bus call invoked");
    CHECK(active_cancellables == NULL,
          "cancellable unregistered after success");
    reset_fake_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
}

static void test_capture_aborts_on_shutdown(void) {
    g_atomic_int_set(&shutdown_flag, 0);
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
        fprintf(stderr, "FAIL: socketpair: %s\n", strerror(errno));
        failures++;
        return;
    }
    CHECK(!shutdown_requested(), "shutdown flag clear before quit");
    CHECK(handle_command(sv[0], "quit") == 0, "quit handled");
    CHECK(shutdown_requested(), "quit sets shutdown flag");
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

static void command_reply(const char *cmd, char *out, size_t outsz) {
    int sv[2];
    out[0] = '\0';
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0) {
        fprintf(stderr, "FAIL: command socketpair: %s\n", strerror(errno));
        failures++;
        return;
    }
    char line[256];
    snprintf(line, sizeof(line), "%s", cmd);
    handle_command(sv[0], line);
    close(sv[0]);
    size_t total = 0;
    for (;;) {
        ssize_t n = read(sv[1], out + total, outsz - 1 - total);
        if (n > 0) {
            total += (size_t)n;
            if (total >= outsz - 1) break;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        break;
    }
    out[total] = '\0';
    close(sv[1]);
}

static cairo_surface_t *new_test_surface(void) {
    cairo_surface_t *s = cairo_image_surface_create(
        CAIRO_FORMAT_ARGB32, OVERLAY_W, OVERLAY_H);
    cairo_t *cr = cairo_create(s);
    cairo_set_operator(cr, CAIRO_OPERATOR_CLEAR);
    cairo_paint(cr);
    cairo_destroy(cr);
    return s;
}

static long test_count_alpha(cairo_surface_t *s, int x0, int y0,
                             int x1, int y1) {
    cairo_surface_flush(s);
    unsigned char *data = cairo_image_surface_get_data(s);
    int stride = cairo_image_surface_get_stride(s);
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 > OVERLAY_W) x1 = OVERLAY_W;
    if (y1 > OVERLAY_H) y1 = OVERLAY_H;
    long count = 0;
    for (int y = y0; y < y1; y++) {
        uint32_t *row = (uint32_t *)(data + (size_t)y * (size_t)stride);
        for (int x = x0; x < x1; x++) {
            if (((row[x] >> 24) & 0xff) != 0) count++;
        }
    }
    return count;
}

static int test_center_alpha(cairo_surface_t *s) {
    cairo_surface_flush(s);
    unsigned char *data = cairo_image_surface_get_data(s);
    int stride = cairo_image_surface_get_stride(s);
    uint32_t *row = (uint32_t *)(data +
        (size_t)INDICATOR_Y * (size_t)stride);
    return (int)((row[INDICATOR_X] >> 24) & 0xff);
}

static long render_click(int kind, uint64_t age_ms, int x0, int y0,
                         int x1, int y1, int *center_alpha) {
    uint64_t now = 5000 + age_ms;
    click_active = 1;
    click_kind = kind;
    click_start_ms = now - age_ms;
    cairo_surface_t *s = new_test_surface();
    cairo_t *cr = cairo_create(s);
    draw_click_effect(cr, now);
    cairo_destroy(cr);
    long count = test_count_alpha(s, x0, y0, x1, y1);
    if (center_alpha != NULL) *center_alpha = test_center_alpha(s);
    cairo_surface_destroy(s);
    return count;
}

static void test_rendered_effects(void) {
    int left_center_alpha = 0, mid_center_alpha = 0;
    long left_dot = render_click(0, 60, INDICATOR_X - 5,
                                 INDICATOR_Y - 5, INDICATOR_X + 6,
                                 INDICATOR_Y + 6, &left_center_alpha);
    long mid_dot = render_click(2, 60, INDICATOR_X - 5,
                                INDICATOR_Y - 5, INDICATOR_X + 6,
                                INDICATOR_Y + 6, &mid_center_alpha);
    CHECK(left_dot > 0, "left click renders center dot");
    CHECK(mid_dot > left_dot, "middle click dot covers larger radius");
    CHECK(left_center_alpha > 0 &&
          abs(left_center_alpha - mid_center_alpha) <= 1,
          "middle click dot uses same alpha");
    long right_ring = render_click(1, 40, 0, 0, OVERLAY_W, OVERLAY_H,
                                   NULL);
    CHECK(right_ring > 0, "right click renders rings");

    uint64_t now = 9000;
    click_active = 1;
    click_kind = 0;
    click_start_ms = now - CLICK_MS;
    cairo_surface_t *s = new_test_surface();
    cairo_t *cr = cairo_create(s);
    draw_click_effect(cr, now);
    cairo_destroy(cr);
    CHECK(click_active == 0, "expired click clears active");
    CHECK(test_count_alpha(s, 0, 0, OVERLAY_W, OVERLAY_H) == 0,
          "expired click draws nothing");
    cairo_surface_destroy(s);

    scroll_active = 1;
    scroll_dir_x = 0.0;
    scroll_dir_y = 1.0;
    scroll_start_ms = now - 100;
    s = new_test_surface();
    cr = cairo_create(s);
    draw_scroll_effect(cr, now);
    cairo_destroy(cr);
    CHECK(test_count_alpha(s, INDICATOR_X - 8, INDICATOR_Y + 10,
                           INDICATOR_X + 9, INDICATOR_Y + 40) > 0,
          "scroll renders direction chevrons");
    cairo_surface_destroy(s);
    scroll_active = 1;
    scroll_start_ms = now - SCROLL_MS;
    s = new_test_surface();
    cr = cairo_create(s);
    draw_scroll_effect(cr, now);
    cairo_destroy(cr);
    CHECK(scroll_active == 0, "expired scroll clears active");
    CHECK(test_count_alpha(s, 0, 0, OVERLAY_W, OVERLAY_H) == 0,
          "expired scroll draws nothing");
    cairo_surface_destroy(s);

    drag_active = 1;
    s = new_test_surface();
    cr = cairo_create(s);
    draw_ring(cr);
    cairo_destroy(cr);
    CHECK(test_count_alpha(s, 0, 0, OVERLAY_W, OVERLAY_H) > 0,
          "drag ring renders");
    cairo_surface_destroy(s);
    drag_active = 0;

    set_text_sanitized(agent_name, sizeof(agent_name), "agent");
    set_text_sanitized(label_text, sizeof(label_text), "session");
    s = new_test_surface();
    cr = cairo_create(s);
    draw_label_pill(cr);
    cairo_destroy(cr);
    CHECK(test_count_alpha(s, 84, 32, 84 + 218, 32 + 42) > 0,
          "label pill renders content");
    CHECK(test_count_alpha(s, 0, 0, 80, OVERLAY_H) == 0,
          "label pill stays inside pill area");
    cairo_surface_destroy(s);
    click_active = 0;
    scroll_active = 0;
}

static void test_state_positioned_and_move_cancel(void) {
    char resp[160];
    anim_active = 0;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "positioned=0") != NULL,
          "fresh state reports positioned=0");
    CHECK(strstr(resp, "x=500 y=300") != NULL,
          "state keeps x/y compatibility");
    anim_active = 1;
    positioned = 1;
    anim_from_x = 0.0;
    anim_from_y = 0.0;
    anim_to_x = 100.0;
    anim_to_y = 200.0;
    cur_x = 0.0;
    cur_y = 0.0;
    anim_start_ms = now_ms() - 500;
    anim_duration_ms = 1000;
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "positioned=1") != NULL,
          "positioned state reports positioned=1");
    CHECK(strstr(resp, "x=100 y=200") != NULL,
          "state reports animation target while animating");
    CHECK(strstr(resp, "x=0 y=0") == NULL,
          "state does not report intermediate animation cur");
    command_reply("move-cancel", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move-cancel\n") == 0,
          "move-cancel replies ok");
    CHECK(anim_active == 0, "move-cancel stops animation");
    CHECK(cur_x > 40.0 && cur_x < 60.0 &&
          cur_y > 80.0 && cur_y < 120.0,
          "move-cancel leaves cur at current animated point");
    CHECK(fabs(cur_x - 100.0) > 1e-6 && fabs(cur_y - 200.0) > 1e-6,
          "move-cancel does not jump to target");
    double stop_x = cur_x;
    double stop_y = cur_y;
    tick_animation();
    CHECK(cur_x == stop_x && cur_y == stop_y,
          "move-cancel prevents further animation motion");
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "x=") != NULL && strstr(resp, "x=100 y=200") == NULL,
          "state after move-cancel reports stopped point");
    command_reply("move-cancel", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move-cancel\n") == 0,
          "idle move-cancel replies ok");
    CHECK(cur_x == stop_x && cur_y == stop_y,
          "idle move-cancel leaves cur unchanged");
    anim_active = 0;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
    command_reply("show", resp, sizeof(resp));
    CHECK(hidden == 0, "fresh explicit show reveals daemon");
    command_reply("move 700 400 200", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move\n") == 0,
          "unpositioned move after show replies ok");
    CHECK(fabs(cur_x - 700.0) < 1e-9 && fabs(cur_y - 400.0) < 1e-9,
          "unpositioned move after explicit show snaps to target");
    CHECK(anim_active == 0,
          "unpositioned move after explicit show does not animate");
    CHECK(positioned == 1, "unpositioned move marks daemon positioned");
    anim_active = 0;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
}

static void test_hidden_start_and_move_show(void) {
    CHECK(hidden == 1, "daemon starts hidden");
    CHECK(cur_x == 500.0 && cur_y == 300.0,
          "initial hidden position stays default");
    char resp[160];
    anim_active = 0;
    hidden = 1;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "positioned=0") != NULL,
          "fresh daemon state is unpositioned");
    command_reply("move 820 460 200", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move\n") == 0, "first move replies ok");
    CHECK(hidden == 0, "move reveals initially hidden daemon");
    CHECK(fabs(cur_x - 820.0) < 1e-9 && fabs(cur_y - 460.0) < 1e-9,
          "first move from hidden snaps directly to target");
    CHECK(anim_active == 0,
          "first move from hidden does not animate from default");
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "positioned=1") != NULL,
          "first move marks daemon state positioned");
    command_reply("move 900 520 200", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move\n") == 0, "visible move replies ok");
    CHECK(anim_active == 1, "visible move animates");
    CHECK(fabs(anim_from_x - 820.0) < 1e-9 &&
          fabs(anim_to_x - 900.0) < 1e-9,
          "visible move starts from current indicator position");
    hidden = 1;
    anim_active = 0;
    command_reply("show", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok show\n") == 0, "explicit show replies ok");
    CHECK(hidden == 0, "explicit show reveals daemon");
    hidden = 1;
    anim_active = 0;
    positioned = 0;
    trail_reset();
    cur_x = 500.0;
    cur_y = 300.0;
}

static void test_hidden_after_idle_move(void) {
    char resp[160];
    anim_active = 0;
    hidden = 1;
    idle_hidden = 1;
    positioned = 1;
    cur_x = 820.0;
    cur_y = 460.0;
    trail_reset();
    command_reply("move 1000 600 200", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move\n") == 0, "idle-hidden move replies ok");
    CHECK(hidden == 0, "idle-hidden move reveals daemon");
    CHECK(idle_hidden == 0, "idle-hidden move clears idle flag");
    CHECK(anim_active == 1, "idle-hidden move animates");
    CHECK(fabs(anim_from_x - 820.0) < 1e-9 &&
          fabs(anim_from_y - 460.0) < 1e-9,
          "idle-hidden move starts from last known position");
    CHECK(fabs(anim_to_x - 1000.0) < 1e-9 &&
          fabs(anim_to_y - 600.0) < 1e-9,
          "idle-hidden move targets new point");
    anim_active = 0;
    hidden = 1;
    idle_hidden = 1;
    cur_x = 820.0;
    cur_y = 460.0;
    trail_reset();
    command_reply("move 1000 600 0", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok move\n") == 0, "idle-hidden ms=0 reply ok");
    CHECK(fabs(cur_x - 1000.0) < 1e-9 && fabs(cur_y - 600.0) < 1e-9,
          "idle-hidden ms=0 move snaps to target");
    CHECK(anim_active == 0, "idle-hidden ms=0 move does not animate");
    positioned = 0;
    idle_hidden = 0;
    hidden = 1;
    trail_reset();
    cur_x = 500.0;
    cur_y = 300.0;
}

static void test_move_easing(void) {
    CHECK(fabs(move_ease(0.0)) < 1e-12, "ease starts at zero");
    CHECK(fabs(move_ease(0.25) - 0.15625) < 1e-12,
          "ease quarter is smoothstep");
    CHECK(fabs(move_ease(0.5) - 0.5) < 1e-12, "ease midpoint is half");
    CHECK(fabs(move_ease(1.0) - 1.0) < 1e-12, "ease ends at one");
    anim_active = 1;
    hidden = 1;
    anim_from_x = 0.0;
    anim_from_y = 0.0;
    anim_to_x = 100.0;
    anim_to_y = 0.0;
    anim_duration_ms = 100;
    anim_start_ms = now_ms() - 25;
    tick_animation();
    CHECK(cur_x > 5.0 && cur_x < 25.0,
          "move tick follows smoothstep not ease-out");
    anim_active = 0;
    hidden = 1;
    trail_reset();
    cur_x = 500.0;
    cur_y = 300.0;
}

static void test_overlay_dynamics(void) {
    CHECK(OVERLAY_W == 320, "overlay width 320");
    CHECK(OVERLAY_H == 88, "overlay height 88");
    CHECK(INDICATOR_X == 44, "indicator tip x 44");
    CHECK(INDICATOR_Y == 44, "indicator tip y 44");
    CHECK(BUFFER_SCALE == 2, "buffer scale 2");

    char resp[160];
    click_active = 0;
    click_kind = 0;
    hidden = 0;
    command_reply("click", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok click\n") == 0, "click no-arg replies ok");
    CHECK(click_active == 1 && click_kind == 0,
          "click no-arg defaults to left kind");

    click_active = 0;
    click_kind = 9;
    command_reply("click left", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok click\n") == 0, "click left replies ok");
    CHECK(click_active == 1 && click_kind == 0, "click left explicit kind");
    command_reply("click right", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok click\n") == 0, "click right replies ok");
    CHECK(click_active == 1 && click_kind == 1, "click right kind");
    command_reply("click middle", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok click\n") == 0, "click middle replies ok");
    CHECK(click_active == 1 && click_kind == 2, "click middle kind");

    click_active = 0;
    command_reply("click bogus", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "click bogus rejected");
    CHECK(click_active == 0, "click bogus has no effect");

    double lr = 0, lg = 0, lb = 0;
    double rr = 0, rg = 0, rb = 0;
    double mr = 0, mg = 0, mb = 0;
    click_effect_color(0, &lr, &lg, &lb);
    click_effect_color(1, &rr, &rg, &rb);
    click_effect_color(2, &mr, &mg, &mb);
    CHECK(fabs(lr - color_r) < 1e-9 && fabs(lg - color_g) < 1e-9 &&
          fabs(lb - color_b) < 1e-9, "left click uses session color");
    CHECK(rr > rg && rg > rb, "right click amber");
    CHECK(mb > mr && mg > mr, "middle click cyan");

    scroll_active = 0;
    command_reply("scroll 2 0", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok scroll\n") == 0, "scroll down replies ok");
    CHECK(scroll_active == 1, "scroll effect active");
    CHECK(fabs(scroll_dir_x) < 1e-9 && fabs(scroll_dir_y - 1.0) < 1e-9,
          "positive dy scrolls down");
    command_reply("scroll 0 3", resp, sizeof(resp));
    CHECK(fabs(scroll_dir_x - 1.0) < 1e-9 &&
          fabs(scroll_dir_y) < 1e-9, "positive dx scrolls right");
    command_reply("scroll 3 4", resp, sizeof(resp));
    CHECK(fabs(scroll_dir_x - 0.8) < 1e-9 &&
          fabs(scroll_dir_y - 0.6) < 1e-9, "diagonal scroll normalized");
    scroll_active = 0;
    command_reply("scroll 0 0", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "zero scroll rejected");
    CHECK(scroll_active == 0, "zero scroll has no effect");
    command_reply("scroll 2", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "scroll needs dx");
    scroll_active = 1;
    command_reply("scroll 1 0junk", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL,
          "scroll trailing junk rejected");
    CHECK(scroll_active == 1, "rejected scroll leaves effect unchanged");
    command_reply("scroll nan 0", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "nonfinite scroll rejected");
    command_reply("scroll inf 0", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "infinite scroll rejected");
    command_reply("scroll 1e999 0", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "overflow scroll rejected");
    command_reply("scroll 1e-400 0", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "underflow scroll rejected");
    command_reply("scroll 1 0 2", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage") != NULL, "extra scroll token rejected");
    scroll_active = 0;
    command_reply("scroll 1e308 1e308", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok scroll\n") == 0, "large finite scroll accepted");
    CHECK(isfinite(scroll_dir_x) && isfinite(scroll_dir_y) &&
          fabs(scroll_dir_x - scroll_dir_y) < 1e-9 &&
          fabs(scroll_dir_x - 0.7071067811865476) < 1e-9,
          "hypot normalizes large finite scroll");

    drag_active = 0;
    click_active = 0;
    command_reply("drag-start", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok drag-start\n") == 0, "drag-start replies ok");
    CHECK(drag_active == 1, "drag visual state active");
    trail_reset();
    trail_push(10, 10, 1000);
    trail_push(20, 10, 1016);
    click_active = 0;
    command_reply("drag-cancel", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok drag-cancel\n") == 0, "drag-cancel replies ok");
    CHECK(drag_active == 0, "drag-cancel clears drag state");
    CHECK(trail_count == 0, "drag-cancel clears trail");
    CHECK(click_active == 0, "drag-cancel has no final pulse");
    command_reply("drag-start", resp, sizeof(resp));
    CHECK(drag_active == 1, "drag-start active again");
    command_reply("drag-end", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok drag-end\n") == 0, "drag-end replies ok");
    CHECK(drag_active == 0, "drag visual state cleared");
    CHECK(click_active == 1 && click_kind == 0, "drag-end final pulse");

    drag_active = 0;
    click_active = 0;
    hidden = 0;
    command_reply("drag-start", resp, sizeof(resp));
    trail_push(30, 20, 1020);
    command_reply("hide", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok hide\n") == 0, "hide replies ok");
    CHECK(hidden == 1, "hide sets hidden");
    CHECK(drag_active == 0, "hide clears drag state");
    CHECK(trail_count == 0, "hide clears trail");
    CHECK(click_active == 0, "hide clears click state");
    hidden = 0;

    trail_reset();
    drag_active = 0;
    trail_push(10, 10, 1000);
    trail_push(20, 10, 1016);
    trail_push(30, 10, 1032);
    CHECK(trail_count == 3, "trail records recent points");
    CHECK(trail_prune(1040) == 3, "fresh trail points kept");
    CHECK(trail_prune(1032 + TRAIL_MS) == 0, "trail expires after ttl");
    trail_reset();
    for (int i = 0; i < TRAIL_MAX + 20; i++) {
        trail_push((double)i, 5.0, 2000 + (uint64_t)i * 10);
    }
    CHECK(trail_count == TRAIL_MAX, "trail bounded");
    CHECK(trail[trail_count - 1].x == (double)(TRAIL_MAX + 19),
          "trail keeps newest point");
    trail_reset();
}

static int highlight_test_alpha(cairo_surface_t *s, int x, int y) {
    cairo_surface_flush(s);
    unsigned char *data = cairo_image_surface_get_data(s);
    int stride = cairo_image_surface_get_stride(s);
    int w = cairo_image_surface_get_width(s);
    int h = cairo_image_surface_get_height(s);
    if (x < 0 || y < 0 || x >= w || y >= h) return 0;
    uint32_t *row = (uint32_t *)(data + (size_t)y * (size_t)stride);
    return (int)((row[x] >> 24) & 0xff);
}

static void highlight_test_clear(cairo_surface_t *s) {
    cairo_t *cr = cairo_create(s);
    cairo_set_operator(cr, CAIRO_OPERATOR_CLEAR);
    cairo_paint(cr);
    cairo_destroy(cr);
}

static void test_highlight_commands_and_render(void) {
    int x = 0, y = 0, w = 0, h = 0, grow = 0, hold = 0, fade = 0;
    CHECK(parse_highlight_command("highlight 10 20 300 200 500 1200 300",
                                  &x, &y, &w, &h, &grow, &hold, &fade),
          "valid highlight command parses");
    CHECK(x == 10 && y == 20 && w == 300 && h == 200 &&
          grow == 500 && hold == 1200 && fade == 300,
          "highlight command fields parsed");
    CHECK(!parse_highlight_command("highlight 10 20 300 200 500 1200",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects missing timing");
    CHECK(!parse_highlight_command("highlight -1 20 300 200 500 1200 300",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects negative x");
    CHECK(!parse_highlight_command("highlight 10 20 0 200 500 1200 300",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects zero width");
    CHECK(!parse_highlight_command("highlight 10 20 300 200 -1 1200 300",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects negative grow");
    CHECK(!parse_highlight_command(
              "highlight 10 20 300 200 500 1200 300 1",
              &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects extra token");
    CHECK(!parse_highlight_command("highlight 10 20 300 200 500 1200 junk",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects junk timing");
    CHECK(!parse_highlight_command("highlight 10 20 9000 200 500 1200 300",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects oversized width");
    CHECK(!parse_highlight_command("highlight 10 20 300.5 200 500 1200 300",
                                   &x, &y, &w, &h, &grow, &hold, &fade),
          "highlight rejects fractional numbers");

    char resp[256];
    hl_active = 0;
    hidden = 0;
    positioned = 1;
    cur_x = 123.0;
    cur_y = 45.0;
    command_reply("highlight 1 2 0 4 5 6 7", resp, sizeof(resp));
    CHECK(strstr(resp, "err usage: highlight") != NULL,
          "invalid highlight command returns usage error");
    CHECK(hl_active == 0, "rejected highlight stays inactive");
    CHECK(hidden == 0 && positioned == 1 &&
          fabs(cur_x - 123.0) < 1e-9 && fabs(cur_y - 45.0) < 1e-9,
          "rejected highlight leaves indicator state untouched");

    command_reply("highlight-cancel", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok highlight-cancel\n") == 0,
          "highlight-cancel replies ok");

    CHECK(highlight_start(10, 20, 100, 80, 500, 1200, 300) == -1,
          "highlight_start fails cleanly without Wayland globals");
    CHECK(hl_active == 0, "failed highlight_start stays inactive");
    CHECK(hidden == 0 && positioned == 1 &&
          fabs(cur_x - 123.0) < 1e-9 && fabs(cur_y - 45.0) < 1e-9,
          "highlight_start leaves indicator state untouched");
    highlight_cancel();

    hl_active = 1;
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "highlight=1") != NULL,
          "state reports active highlight flag");
    hl_active = 0;
    command_reply("state", resp, sizeof(resp));
    CHECK(strstr(resp, "highlight=0") != NULL,
          "state reports inactive highlight flag");

    hl_active = 1;
    hidden = 1;
    command_reply("hide", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok hide\n") == 0,
          "hide while already hidden still replies ok");
    CHECK(hl_active == 0, "hide cancels highlight even when main hidden");
    hidden = 0;

    struct highlight_state st = highlight_state_at(0, 500, 1200, 300);
    CHECK(!st.done && fabs(st.grow) < 1e-9 && fabs(st.alpha - 1.0) < 1e-9,
          "highlight starts growing at zero");
    st = highlight_state_at(250, 500, 1200, 300);
    CHECK(!st.done && fabs(st.grow - 0.5) < 1e-9 &&
          fabs(st.alpha - 1.0) < 1e-9,
          "highlight grows linearly through first half");
    st = highlight_state_at(500, 500, 1200, 300);
    CHECK(!st.done && fabs(st.grow - 1.0) < 1e-9 &&
          fabs(st.pulse) < 1e-9 && fabs(st.alpha - 1.0) < 1e-9,
          "highlight reaches full size at hold start");
    st = highlight_state_at(1100, 500, 1200, 300);
    CHECK(!st.done && fabs(st.grow - 1.0) < 1e-9 &&
          fabs(st.pulse - 1.0) < 1e-9 && fabs(st.alpha - 1.0) < 1e-9,
          "highlight pulses at mid hold");
    st = highlight_state_at(1850, 500, 1200, 300);
    CHECK(!st.done && fabs(st.grow - 1.0) < 1e-9 &&
          st.alpha > 0.0 && st.alpha < 1.0,
          "highlight fades smoothly after hold");
    st = highlight_state_at(2000, 500, 1200, 300);
    CHECK(st.done && fabs(st.alpha) < 1e-9,
          "highlight finishes and reports done");
    st = highlight_state_at(0, 0, 0, 0);
    CHECK(st.done, "zero-duration highlight finishes immediately");

    int hw = 120, hh = 80;
    cairo_surface_t *hs = cairo_image_surface_create(
        CAIRO_FORMAT_ARGB32, hw, hh);
    cairo_t *hcr = cairo_create(hs);
    cairo_set_operator(hcr, CAIRO_OPERATOR_CLEAR);
    cairo_paint(hcr);
    draw_highlight_content(hcr, hw, hh, 1.0, 0.0, 1.0);
    cairo_destroy(hcr);
    int border_alpha = highlight_test_alpha(hs, 3, hh / 2);
    int fill_alpha = highlight_test_alpha(hs, hw / 2, hh / 2);
    CHECK(border_alpha > 0, "highlight border renders alpha");
    CHECK(fill_alpha > 0 && fill_alpha < border_alpha,
          "highlight translucent fill is lighter than border");

    highlight_test_clear(hs);
    hcr = cairo_create(hs);
    draw_highlight_content(hcr, hw, hh, 0.5, 0.0, 1.0);
    cairo_destroy(hcr);
    CHECK(highlight_test_alpha(hs, hw / 4, hh / 4) > 0,
          "half-grown highlight renders inside grown area");
    CHECK(highlight_test_alpha(hs, hw - 2, hh / 2) == 0,
          "half-grown highlight clips ungrown right side");

    highlight_test_clear(hs);
    hcr = cairo_create(hs);
    draw_highlight_content(hcr, hw, hh, 1.0, 0.0, 0.25);
    cairo_destroy(hcr);
    int faded_alpha = highlight_test_alpha(hs, hw / 2, hh / 2);
    CHECK(faded_alpha > 0 && faded_alpha < fill_alpha,
          "faded highlight has lower alpha");

    highlight_test_clear(hs);
    hcr = cairo_create(hs);
    draw_highlight_content(hcr, hw, hh, 1.0, 0.0, 0.0);
    cairo_destroy(hcr);
    CHECK(highlight_test_alpha(hs, hw / 2, hh / 2) == 0,
          "fully faded highlight draws nothing");
    cairo_surface_destroy(hs);

    hl_active = 0;
    hidden = 1;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
}

static void test_highlight_idle_and_lifecycle(void) {
    char resp[256];
    g_atomic_int_set(&shutdown_flag, 0);
    hidden = 0;
    idle_hidden = 0;
    hl_active = 1;
    hl_x = 10;
    hl_y = 20;
    hl_w = 100;
    hl_h = 80;
    hl_conf_w = 100;
    hl_conf_h = 80;
    hl_grow_ms = 500;
    hl_hold_ms = 1200;
    hl_fade_ms = 300;
    do_hide(1);
    CHECK(hidden == 1, "idle hide hides main indicator");
    CHECK(idle_hidden == 1, "idle hide marks idle flag");
    CHECK(hl_active == 1, "idle hide leaves active highlight running");
    CHECK(hl_x == 10 && hl_y == 20 && hl_w == 100 && hl_h == 80 &&
          hl_conf_w == 100 && hl_conf_h == 80 &&
          hl_grow_ms == 500 && hl_hold_ms == 1200 && hl_fade_ms == 300,
          "idle hide preserves highlight state");

    hidden = 0;
    hl_active = 1;
    do_hide(0);
    CHECK(hidden == 1, "explicit hide hides main indicator");
    CHECK(idle_hidden == 0, "explicit hide clears idle flag");
    CHECK(hl_active == 0, "explicit hide cancels active highlight");
    CHECK(hl_x == 0 && hl_y == 0 && hl_w == 0 && hl_h == 0 &&
          hl_conf_w == 0 && hl_conf_h == 0,
          "explicit hide clears highlight box state");

    g_atomic_int_set(&shutdown_flag, 0);
    hidden = 1;
    hl_active = 1;
    command_reply("hide", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok hide\n") == 0,
          "hide replies ok while already hidden");
    CHECK(hl_active == 0,
          "explicit hide cancels highlight even when main indicator hidden");

    g_atomic_int_set(&shutdown_flag, 0);
    hidden = 1;
    hl_active = 1;
    command_reply("quit", resp, sizeof(resp));
    CHECK(strcmp(resp, "ok quit\n") == 0, "quit replies ok");
    CHECK(shutdown_requested(), "quit requests shutdown");
    CHECK(hl_active == 0, "quit cancels active highlight");
    g_atomic_int_set(&shutdown_flag, 0);

    hidden = 0;
    hl_active = 1;
    hl_x = 5;
    hl_y = 6;
    hl_w = 100;
    hl_h = 80;
    hl_conf_w = 100;
    hl_conf_h = 80;
    hl_configured = 1;
    CHECK(highlight_start(1, 2, 50, 40, 10, 20, 30) == -1,
          "highlight_start fails without Wayland globals");
    CHECK(hl_active == 0 && hl_x == 0 && hl_y == 0 &&
          hl_w == 0 && hl_h == 0 && hl_conf_w == 0 && hl_conf_h == 0 &&
          !hl_configured,
          "replacement failure clears previous highlight state");
    highlight_cancel();
    highlight_cancel();
    CHECK(hl_active == 0 && !hl_configured &&
          hl_x == 0 && hl_y == 0 && hl_w == 0 && hl_h == 0 &&
          hl_conf_w == 0 && hl_conf_h == 0,
          "repeated highlight_cancel is safe");

    command_reply("highlight 10 20 100 80 500 1200 300",
                  resp, sizeof(resp));
    CHECK(strcmp(resp, "err highlight unavailable\n") == 0,
          "valid highlight command without Wayland reports unavailable");

    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
}

static void test_highlight_configure_clip_and_fade(void) {
    int w = 0, h = 0;
    highlight_configured_dims(200, 100, 60, 80, &w, &h);
    CHECK(w == 60 && h == 80,
          "configure size honored when compositor clamps");
    highlight_configured_dims(200, 100, 0, 0, &w, &h);
    CHECK(w == 200 && h == 100,
          "zero configure size falls back to requested box");
    highlight_configured_dims(200, 100, 999999, 999999, &w, &h);
    CHECK(w == HIGHLIGHT_MAX_DIM && h == HIGHLIGHT_MAX_DIM,
          "configure size capped to highlight maximum");

    hl_w = 200;
    hl_h = 100;
    hl_conf_w = 0;
    hl_conf_h = 0;
    hl_last_draw_ms = 123;
    hl_configured = 0;
    highlight_apply_configure(60, 80);
    CHECK(hl_configured == 1, "highlight configure marks configured");
    CHECK(hl_conf_w == 60 && hl_conf_h == 80,
          "highlight configure records clamped surface size");
    CHECK(hl_last_draw_ms == 0,
          "highlight configure resets draw throttle for resized surface");
    hl_last_draw_ms = 456;
    highlight_apply_configure(60, 80);
    CHECK(hl_conf_w == 60 && hl_conf_h == 80 && hl_last_draw_ms == 456,
          "repeated configure with same size keeps draw throttle");
    highlight_apply_configure(0, 0);
    CHECK(hl_conf_w == 200 && hl_conf_h == 100,
          "zero configure returns to requested content size");

    enum { BUF_W = 40, BUF_H = 60 };
    size_t pixel_bytes = (size_t)BUF_W * (size_t)BUF_H * 4;
    unsigned char *raw = calloc(1, pixel_bytes + 32);
    if (!raw) {
        fprintf(stderr, "FAIL: highlight buffer alloc\\n");
        failures++;
        return;
    }
    memset(raw, 0xAA, 16);
    memset(raw + 16 + pixel_bytes, 0x55, 16);
    unsigned char *pixels = raw + 16;
    draw_highlight_buffer(pixels, BUF_W, BUF_H, 200, 100,
                          1.0, 0.0, 1.0);
    cairo_surface_t *cs = cairo_image_surface_create_for_data(
        pixels, CAIRO_FORMAT_ARGB32, BUF_W, BUF_H, BUF_W * 4);
    int border = highlight_test_alpha(cs, 3, BUF_H / 2);
    int fill = highlight_test_alpha(cs, BUF_W / 2, BUF_H / 2);
    int edge = highlight_test_alpha(cs, BUF_W - 1, BUF_H / 2);
    cairo_surface_destroy(cs);
    CHECK(border > 0, "edge-clipped highlight draws left border");
    CHECK(fill > 0 && fill < border,
          "edge-clipped highlight draws translucent fill");
    CHECK(edge > 0, "edge-clipped highlight reaches configured right edge");
    int guard_ok = 1;
    for (int i = 0; i < 16; i++) {
        if (raw[i] != 0xAA || raw[16 + pixel_bytes + (size_t)i] != 0x55) {
            guard_ok = 0;
        }
    }
    CHECK(guard_ok, "edge-clipped highlight writes only configured size");
    free(raw);

    hl_active = 1;
    hl_configured = 1;
    hl_surface = (struct wl_surface *)(uintptr_t)1;
    hl_w = 100;
    hl_h = 80;
    hl_conf_w = 100;
    hl_conf_h = 80;
    hl_grow_ms = 100;
    hl_hold_ms = 100;
    hl_fade_ms = 100;
    hl_start_ms = 1000;
    hl_last_draw_ms = 0;
    CHECK(draw_highlight_frame(2000) == 1,
          "faded highlight frame reports done before buffer allocation");
    CHECK(hl_surface == (struct wl_surface *)(uintptr_t)1,
          "done check does not touch Wayland surface");
    hl_surface = NULL;
    hl_active = 0;
    hl_configured = 0;
    hl_x = 0;
    hl_y = 0;
    hl_w = 0;
    hl_h = 0;
    hl_conf_w = 0;
    hl_conf_h = 0;
    hl_start_ms = 0;
    hl_last_draw_ms = 0;
    hl_grow_ms = 0;
    hl_hold_ms = 0;
    hl_fade_ms = 0;
}

static void test_highlight_wayland_green_lifecycle(void) {
    char resp[256];
    g_atomic_int_set(&shutdown_flag, 0);
    test_reset_wayland_stubs();
    compositor = (struct wl_compositor *)(uintptr_t)0x100;
    shm = (struct wl_shm *)(uintptr_t)0x200;
    layer_shell = (struct zwlr_layer_shell_v1 *)(uintptr_t)0x300;
    hl_active = 0;
    hl_configured = 0;
    hidden = 1;
    positioned = 0;

    CHECK(highlight_start(10, 20, 200, 100, 500, 1200, 300) == 0,
          "highlight_start succeeds with Wayland stubs");
    CHECK(hl_active == 1 && hl_surface != NULL && hl_layer_surface != NULL,
          "highlight start activates surface state");
    CHECK(!hl_configured, "highlight starts unconfigured before configure");
    CHECK(hl_x == 10 && hl_y == 20 && hl_w == 200 && hl_h == 100 &&
          hl_conf_w == 200 && hl_conf_h == 100,
          "highlight start records requested and initial surface box");
    CHECK(test_layer_set_size_calls == 1 &&
          test_layer_size_w == 200 && test_layer_size_h == 100,
          "highlight requests configured content size");
    CHECK(test_layer_set_margin_calls == 1 &&
          test_layer_margin_top == 20 && test_layer_margin_left == 10,
          "highlight sets position margin");
    CHECK(test_input_region_calls == 1,
          "highlight installs empty input region");
    CHECK(test_surface_commit_calls >= 1,
          "highlight commits initial surface");

    hl_layer_surface_configure(NULL, hl_layer_surface, 42, 60, 80);
    CHECK(test_ack_configure_calls == 1, "highlight acknowledges configure");
    CHECK(hl_configured == 1 &&
          hl_conf_w == 60 && hl_conf_h == 80,
          "highlight configure honors clamped compositor size");

    uint64_t start = hl_start_ms;
    CHECK(draw_highlight_frame(start + 500) == 0,
          "highlight draw succeeds at full hold");
    CHECK(hl_bufs[0].buffer != NULL && hl_bufs[0].busy == 1,
          "highlight frame allocates and marks buffer busy");
    CHECK(hl_bufs[0].width == 60 && hl_bufs[0].height == 80 &&
          hl_bufs[0].size == (size_t)60 * 80 * 4,
          "highlight buffer matches configured size");
    CHECK(test_surface_attach_calls == 1 &&
          test_last_attached_surface == hl_surface &&
          test_last_attached_buffer == hl_bufs[0].buffer,
          "highlight frame attaches configured buffer");
    CHECK(test_last_damage_w == 60 && test_last_damage_h == 80,
          "highlight frame damages configured buffer size");
    cairo_surface_t *bs = cairo_image_surface_create_for_data(
        hl_bufs[0].data, CAIRO_FORMAT_ARGB32, 60, 80, 60 * 4);
    int border_alpha = highlight_test_alpha(bs, 3, 40);
    int edge_alpha = highlight_test_alpha(bs, 59, 40);
    cairo_surface_destroy(bs);
    CHECK(border_alpha > 0, "highlight frame renders border content");
    CHECK(edge_alpha > 0, "highlight frame clips content at surface edge");

    CHECK(draw_highlight_frame(start + 505) == 0 &&
          test_surface_attach_calls == 1,
          "highlight draw applies frame throttle");
    CHECK(draw_highlight_frame(start + 530) == 0 &&
          hl_bufs[1].buffer != NULL &&
          test_surface_attach_calls == 2,
          "highlight draw uses second double buffer");

    struct wl_buffer *old_buf0 = hl_bufs[0].buffer;
    struct wl_buffer *old_buf1 = hl_bufs[1].buffer;
    int destroy_before_replace = test_buffer_destroy_calls;
    CHECK(old_buf0 != NULL && old_buf1 != NULL,
          "replacement test has busy buffers to retire");
    CHECK(highlight_start(30, 40, 120, 60, 10, 20, 30) == 0,
          "new highlight start replaces active highlight");
    CHECK(hl_active == 1 && hl_configured == 0 &&
          hl_x == 30 && hl_y == 40 && hl_w == 120 && hl_h == 60 &&
          hl_conf_w == 120 && hl_conf_h == 60,
          "replacement resets highlight state to new box");
    CHECK(test_surface_destroy_calls >= 1 &&
          test_layer_destroy_calls >= 1,
          "replacement destroys previous highlight surface");
    CHECK(hl_bufs[0].buffer == old_buf0 && hl_bufs[1].buffer == old_buf1 &&
          hl_bufs[0].busy == 1 && hl_bufs[1].busy == 1 &&
          hl_bufs[0].destroy_pending == 1 &&
          hl_bufs[1].destroy_pending == 1,
          "replacement retains busy highlight buffers pending release");
    CHECK(test_buffer_destroy_calls == destroy_before_replace,
          "replacement does not destroy busy buffers immediately");
    CHECK(test_release_buffer(old_buf0) && test_release_buffer(old_buf1),
          "replacement buffers have release handlers");
    CHECK(hl_bufs[0].buffer == NULL && hl_bufs[1].buffer == NULL &&
          hl_bufs[0].data == NULL && hl_bufs[1].data == NULL &&
          hl_bufs[0].busy == 0 && hl_bufs[1].busy == 0 &&
          hl_bufs[0].destroy_pending == 0 &&
          hl_bufs[1].destroy_pending == 0,
          "replacement release destroys previous highlight buffers");
    CHECK(test_buffer_destroy_calls == destroy_before_replace + 2,
          "replacement release destroys Wayland buffers once each");

    hl_layer_surface_configure(NULL, hl_layer_surface, 43, 0, 0);
    CHECK(hl_configured == 1 &&
          hl_conf_w == 120 && hl_conf_h == 60,
          "zero configure keeps requested highlight size");
    uint64_t second_start = hl_start_ms;
    CHECK(draw_highlight_frame(second_start + 1000) == 1,
          "expired highlight frame reports done");
    CHECK(draw_highlight_frame(second_start + 1000) == 1,
          "done highlight frame is idempotent before cancel");

    highlight_cancel();
    CHECK(hl_active == 0 && hl_surface == NULL &&
          hl_layer_surface == NULL && !hl_configured,
          "highlight cancel destroys surface state");
    CHECK(hl_bufs[0].buffer == NULL && hl_bufs[1].buffer == NULL &&
          hl_bufs[0].data == NULL && hl_bufs[1].data == NULL &&
          hl_conf_w == 0 && hl_conf_h == 0,
          "highlight cancel clears buffers and configured size");
    CHECK(test_surface_destroy_calls >= 2 &&
          test_layer_destroy_calls >= 2,
          "highlight cancel destroys final surface");

    command_reply("highlight 10 20 100 80 500 1200 300",
                  resp, sizeof(resp));
    CHECK(strcmp(resp, "ok highlight\n") == 0,
          "valid highlight command succeeds with Wayland stubs");
    CHECK(hl_active == 1, "highlight command activates highlight");
    highlight_cancel();
    CHECK(hl_active == 0, "highlight command result cancels cleanly");

    compositor = NULL;
    shm = NULL;
    layer_shell = NULL;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
}

static void test_highlight_deferred_buffer_destruction(void) {
    g_atomic_int_set(&shutdown_flag, 0);
    test_reset_wayland_stubs();
    compositor = (struct wl_compositor *)(uintptr_t)0x100;
    shm = (struct wl_shm *)(uintptr_t)0x200;
    layer_shell = (struct zwlr_layer_shell_v1 *)(uintptr_t)0x300;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    hl_active = 0;
    hl_configured = 0;
    highlight_cancel();

    CHECK(highlight_start(10, 20, 200, 100, 500, 1200, 300) == 0,
          "deferred buffer test highlight start");
    hl_layer_surface_configure(NULL, hl_layer_surface, 7, 60, 80);
    uint64_t start = hl_start_ms;
    CHECK(draw_highlight_frame(start + 100) == 0,
          "deferred buffer test draws first frame");
    struct wl_buffer *old_buf = hl_bufs[0].buffer;
    void *old_data = hl_bufs[0].data;
    CHECK(old_buf != NULL && old_data != NULL && hl_bufs[0].busy == 1,
          "deferred buffer test first frame buffer busy");
    int destroy_before = test_buffer_destroy_calls;
    int attach_before = test_surface_attach_calls;

    hl_layer_surface_configure(NULL, hl_layer_surface, 8, 40, 50);
    CHECK(hl_conf_w == 40 && hl_conf_h == 50,
          "configure resize updates highlight surface size");
    CHECK(hl_bufs[0].buffer == old_buf && hl_bufs[0].data == old_data &&
          hl_bufs[0].busy == 1 && hl_bufs[0].destroy_pending == 1,
          "configure resize retains busy buffer pending release");
    CHECK(hl_bufs[0].width == 60 && hl_bufs[0].height == 80,
          "retained busy buffer keeps old dimensions");
    CHECK(test_buffer_destroy_calls == destroy_before,
          "configure resize does not destroy busy wl_buffer immediately");

    CHECK(draw_highlight_frame(start + 120) == 0,
          "resized highlight draws into free slot");
    CHECK(hl_bufs[1].buffer != NULL && hl_bufs[1].busy == 1 &&
          hl_bufs[1].width == 40 && hl_bufs[1].height == 50,
          "resized highlight allocates new buffer at new size");
    CHECK(test_surface_attach_calls == attach_before + 1 &&
          test_last_attached_buffer == hl_bufs[1].buffer,
          "resized highlight attaches new buffer");
    CHECK(test_last_damage_w == 40 && test_last_damage_h == 50,
          "resized highlight damages new surface size");

    CHECK(test_release_buffer(old_buf),
          "retained busy buffer release handler registered");
    CHECK(hl_bufs[0].buffer == NULL && hl_bufs[0].data == NULL &&
          hl_bufs[0].size == 0 && hl_bufs[0].width == 0 &&
          hl_bufs[0].height == 0 && hl_bufs[0].busy == 0 &&
          hl_bufs[0].destroy_pending == 0,
          "release destroys and frees pending old buffer");
    CHECK(test_buffer_destroy_calls == destroy_before + 1,
          "release destroys old wl_buffer exactly once");
    CHECK(hl_bufs[1].buffer != NULL && hl_bufs[1].busy == 1 &&
          !hl_bufs[1].destroy_pending,
          "release leaves active new buffer alone");

    struct wl_buffer *live_buf = hl_bufs[1].buffer;
    destroy_before = test_buffer_destroy_calls;
    highlight_cancel();
    CHECK(hl_active == 0 && hl_surface == NULL && hl_layer_surface == NULL &&
          !hl_configured,
          "cancel during active buffer destroys highlight surface");
    CHECK(hl_bufs[1].buffer == live_buf && hl_bufs[1].busy == 1 &&
          hl_bufs[1].destroy_pending == 1,
          "cancel retains busy buffer pending release");
    CHECK(test_buffer_destroy_calls == destroy_before,
          "cancel does not destroy busy wl_buffer immediately");
    CHECK(test_release_buffer(live_buf),
          "canceled busy buffer release handler registered");
    CHECK(hl_bufs[1].buffer == NULL && hl_bufs[1].data == NULL &&
          hl_bufs[1].busy == 0 && hl_bufs[1].destroy_pending == 0,
          "release after cancel frees retained buffer");
    CHECK(test_buffer_destroy_calls == destroy_before + 1,
          "release after cancel destroys buffer once");

    CHECK(highlight_start(5, 6, 80, 60, 500, 1200, 300) == 0,
          "cleanup test highlight start");
    hl_layer_surface_configure(NULL, hl_layer_surface, 9, 80, 60);
    start = hl_start_ms;
    CHECK(draw_highlight_frame(start + 100) == 0 &&
          hl_bufs[0].busy == 1 && hl_bufs[0].buffer != NULL,
          "cleanup test allocates busy buffer");
    destroy_before = test_buffer_destroy_calls;
    for (int i = 0; i < MAX_CLIENTS; i++) clients[i].fd = -1;
    compositor = NULL;
    shm = NULL;
    layer_shell = NULL;
    cleanup();
    CHECK(hl_active == 0 && hl_surface == NULL && hl_layer_surface == NULL &&
          !hl_configured,
          "cleanup cancels highlight surface");
    CHECK(hl_bufs[0].buffer == NULL && hl_bufs[0].data == NULL &&
          hl_bufs[1].buffer == NULL && hl_bufs[1].data == NULL &&
          hl_bufs[0].size == 0 && hl_bufs[1].size == 0,
          "cleanup frees busy highlight buffers without release");
    CHECK(test_buffer_destroy_calls == destroy_before + 1,
          "cleanup destroys retained busy wl_buffer once");

    g_atomic_int_set(&shutdown_flag, 0);
    compositor = NULL;
    shm = NULL;
    layer_shell = NULL;
    hidden = 1;
    idle_hidden = 0;
    positioned = 0;
    cur_x = 500.0;
    cur_y = 300.0;
    trail_reset();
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
    g_mutex_init(&fake_mutex);
    g_cond_init(&fake_cond);
    g_atomic_int_set(&shutdown_flag, 0);
    test_state_positioned_and_move_cancel();
    g_atomic_int_set(&shutdown_flag, 0);
    test_hidden_start_and_move_show();
    g_atomic_int_set(&shutdown_flag, 0);
    test_hidden_after_idle_move();
    g_atomic_int_set(&shutdown_flag, 0);
    test_move_easing();
    g_atomic_int_set(&shutdown_flag, 0);
    test_metadata();
    g_atomic_int_set(&shutdown_flag, 0);
    test_overlay_dynamics();
    g_atomic_int_set(&shutdown_flag, 0);
    test_rendered_effects();
    g_atomic_int_set(&shutdown_flag, 0);
    test_worker_nonblocking();
    g_atomic_int_set(&shutdown_flag, 0);
    test_max_concurrent_capture_rejection();
    g_atomic_int_set(&shutdown_flag, 0);
    test_thread_failure_closes_fd();
    g_atomic_int_set(&shutdown_flag, 0);
    test_cleanup_prompt_with_blocked_reply();
    g_atomic_int_set(&shutdown_flag, 0);
    test_cleanup_preserves_replacement();
    g_atomic_int_set(&shutdown_flag, 0);
    test_setup_socket_replaces_stale_pid_inode();
    g_atomic_int_set(&shutdown_flag, 0);
    test_register_cancellable_cancels_on_shutdown();
    g_atomic_int_set(&shutdown_flag, 0);
    test_capture_shutdown_between_check_and_registration();
    g_atomic_int_set(&shutdown_flag, 0);
    test_capture_cancels_slow_dbus();
    g_atomic_int_set(&shutdown_flag, 0);
    test_capture_wait_loop_shutdown();
    g_atomic_int_set(&shutdown_flag, 0);
    test_capture_with_fake_dbus_success();
    g_atomic_int_set(&shutdown_flag, 0);
    test_capture_aborts_on_shutdown();
    g_atomic_int_set(&shutdown_flag, 0);
    test_highlight_commands_and_render();
    g_atomic_int_set(&shutdown_flag, 0);
    test_highlight_idle_and_lifecycle();
    g_atomic_int_set(&shutdown_flag, 0);
    test_highlight_configure_clip_and_fade();
    g_atomic_int_set(&shutdown_flag, 0);
    test_highlight_wayland_green_lifecycle();
    g_atomic_int_set(&shutdown_flag, 0);
    test_highlight_deferred_buffer_destruction();
    g_atomic_int_set(&shutdown_flag, 0);
    g_cond_clear(&fake_cond);
    g_mutex_clear(&fake_mutex);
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
