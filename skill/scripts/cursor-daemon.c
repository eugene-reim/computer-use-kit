/* cursor-daemon.c: click-through overlay indicator for the computer-use skill.
 *
 * Built as scripts/xwaylandvideobridge. That basename makes KWin report the
 * surface resourceClass as xwaylandvideobridge, which Snowhush's window filter
 * treats as invisible.
 *
 * Creates a transparent ARGB8888 wlr-layer-shell overlay surface (320x88
 * logical pixels at buffer scale 2) with the pointer tip/center at (44,44).
 * It draws a soft radial halo and a thin colored ownership ring around the
 * shared pointer/indicator point, plus a compact dark label pill showing agent
 * and session title. Transient dynamics show agent actions: a fading tapered
 * movement trail, per-button click rings (left=session color, right=amber,
 * middle=cyan), directional scroll chevrons and a dashed/bracketed drag state
 * with a stronger trail and a final pulse. It never draws a second pointer
 * arrow and never moves the shared system pointer. It starts hidden with no
 * surface buffer until an explicit show or action, and move animations use
 * smoothstep easing to match kwinpointer drag motion.
 *
 * A separate transparent click-through layer surface (namespace
 * "computer-use-highlight", empty input region, buffer scale 1) draws the
 * visual-only animated selection highlight: thin rounded session-color border,
 * soft outer glow, low-alpha translucent fill and corner accents that grow
 * from the top-left, hold with a subtle pulse and fade before destroy. It uses
 * the compositor configure size (clipping content at screen edges) and is
 * independent of the main indicator surface and never moves the pointer.
 * Controlled over a Unix
 * socket with newline commands:
 *   move X Y [ms]    animate indicator to root coordinates (default 140 ms);
 *                    the first move on an unpositioned daemon snaps to target;
 *                    after an idle hide, a positioned indicator animates from
 *                    its last point
 *   move-cancel      stop the current move animation at its current animated
 *                    point without jumping to the target
 *   click [left|right|middle]
 *                    play a button-specific expanding ring pulse (default left)
 *   scroll DY DX     play directional chevrons (notches, positive down/right)
 *   drag-start       enter the dashed/bracketed drag indicator state
 *   drag-end         leave drag state and play a final pulse
 *   drag-cancel      clear drag state and trail without a pulse
 *   highlight X Y W H grow_ms hold_ms fade_ms
 *                    show a separate visual-only animated selection
 *                    highlight over root rectangle X,Y,W,H; a new highlight
 *                    replaces an active one without moving the indicator
 *   highlight-cancel cancel the active highlight immediately
 *   hide / show      hide or show the overlay (explicit hide also cancels the
 *                    highlight; idle auto-hide leaves it running)
 *   label TEXT       change the human label and redraw
 *   label            print current label
 *   state            print hidden/idle/position/positioned/highlight/
 *                    idle_seconds; during an active move animation x/y report
 *                    the target
 *   pos              print current indicator ring coordinates
 *   capture          capture desktop via KWin ScreenShot2 excluding this
 *                    overlay; reply ok capture width=W height=H stride=S
 *                    format=F followed by stride*height raw bytes, or
 *                    err capture MESSAGE
 *   ping             reply pong
 *   quit             stop daemon and remove socket
 *
 * Usage:
 *   xwaylandvideobridge --socket PATH --session ID --agent NAME --label TEXT
 *                       --color #RRGGBB [--idle SECONDS] [--x X] [--y Y]
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <time.h>
#include <math.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <poll.h>
#include <wayland-client.h>
#include <cairo/cairo.h>
#include <pango/pangocairo.h>
#include <gio/gio.h>
#include "wlr-layer-shell-unstable-v1-client-protocol.h"

/* The generated layer-shell protocol references xdg_popup_interface for the
 * unused get_popup request; provide a stub so the linker is satisfied. */
const struct wl_interface xdg_popup_interface = {
    "xdg_popup", 1, 0, NULL, 0, NULL
};

#define OVERLAY_W 320
#define OVERLAY_H 88
#define BUFFER_SCALE 2
#define BUFFER_W (OVERLAY_W * BUFFER_SCALE)
#define BUFFER_H (OVERLAY_H * BUFFER_SCALE)
#define INDICATOR_X 44
#define INDICATOR_Y 44
#define RING_RADIUS 16.5
#define HALO_RADIUS 26.0
#define CLICK_MS 260
#define SCROLL_MS 420
#define TRAIL_MS 380
#define TRAIL_DRAG_MS 450
#define TRAIL_MAX 64
#define DEFAULT_MOVE_MS 140
#define DEFAULT_IDLE_SECONDS 15.0
#define MAX_CLIENTS 16
#define MAX_CAPTURE_DIM 16384
#define MAX_CAPTURE_STRIDE (MAX_CAPTURE_DIM * 4)
#define MAX_CAPTURE_PAYLOAD (512ULL * 1024ULL * 1024ULL)
#define HIGHLIGHT_NAMESPACE "computer-use-highlight"
#define HIGHLIGHT_MAX_DIM 8192
#define HIGHLIGHT_MAX_MS 600000

static struct wl_display *display;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct zwlr_layer_shell_v1 *layer_shell;
static struct wl_surface *surface;
static struct zwlr_layer_surface_v1 *layer_surface;

static int configured;
/* Start hidden so nothing is drawn at the default 500,300 point before
 * the first explicit show or action targets the real pointer. positioned
 * records whether a move has ever placed the indicator on a known point. */
static int hidden = 1;
static int positioned;
static gint shutdown_flag = 0;
static int listen_fd = -1;
static char socket_path[256];
static char pid_path[264];
static dev_t socket_dev;
static ino_t socket_ino;
static gboolean socket_owned;
static dev_t pid_dev;
static ino_t pid_ino;
static gboolean pid_owned;
static char pid_owner_content[32];
static GMutex active_cancellables_mutex;
static GList *active_cancellables = NULL;

static char session_id[256] = "default-session";
static char agent_name[128] = "agent";
static char label_text[256] = "";
static double color_r = 1.0, color_g = 0.55, color_b = 0.1;
static double idle_seconds = DEFAULT_IDLE_SECONDS;
static uint64_t last_action_ms;
static int idle_hidden;

static double cur_x = 500.0, cur_y = 300.0;
static int anim_active;
static double anim_from_x, anim_from_y, anim_to_x, anim_to_y;
static uint64_t anim_start_ms;
static int anim_duration_ms;

static int click_active;
static int click_kind;
static uint64_t click_start_ms;
static int scroll_active;
static uint64_t scroll_start_ms;
static double scroll_dir_x, scroll_dir_y;
static int drag_active;
struct trail_point {
    double x;
    double y;
    uint64_t t;
};
static struct trail_point trail[TRAIL_MAX];
static int trail_count;
static int pending_draw;

struct shm_buffer {
    struct wl_buffer *buffer;
    void *data;
    size_t size;
    int width;
    int height;
    int busy;
    int destroy_pending;
};
static struct shm_buffer bufs[2];
static struct shm_buffer hide_buf;

/* Separate transparent click-through layer surface for visual highlight. */
static struct wl_surface *hl_surface;
static struct zwlr_layer_surface_v1 *hl_layer_surface;
static struct shm_buffer hl_bufs[2];
static int hl_configured;
static int hl_active;
static int hl_x, hl_y, hl_w, hl_h;
static int hl_conf_w, hl_conf_h;
static uint64_t hl_start_ms;
static uint64_t hl_last_draw_ms;
static int hl_grow_ms, hl_hold_ms, hl_fade_ms;

struct highlight_state {
    double grow;
    double pulse;
    double alpha;
    int done;
};

struct client {
    int fd;
    char buf[512];
    size_t len;
};
static struct client clients[MAX_CLIENTS];

struct capture_job {
    int fd;
    GThread *thread;
    gboolean done;
    GMutex mutex;
};
static struct capture_job *capture_jobs[MAX_CLIENTS];
static int wake_pipe[2] = {-1, -1};
static void handle_capture_command(int fd);
static void (*capture_reply_fn)(int fd) = handle_capture_command;

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
}

static gboolean shutdown_requested(void) {
    return g_atomic_int_get(&shutdown_flag) != 0;
}

static void request_shutdown(void) {
    g_atomic_int_set(&shutdown_flag, 1);
    if (wake_pipe[1] >= 0) {
        char byte = 1;
        ssize_t ignored = write(wake_pipe[1], &byte, 1);
        (void)ignored;
    }
}

static void register_cancellable(GCancellable *cancellable) {
    g_mutex_lock(&active_cancellables_mutex);
    active_cancellables = g_list_prepend(active_cancellables, cancellable);
    if (shutdown_requested()) {
        g_cancellable_cancel(cancellable);
    }
    g_mutex_unlock(&active_cancellables_mutex);
}

static void unregister_cancellable(GCancellable *cancellable) {
    g_mutex_lock(&active_cancellables_mutex);
    active_cancellables = g_list_remove(active_cancellables, cancellable);
    g_mutex_unlock(&active_cancellables_mutex);
}

static void cancel_active_captures(void) {
    g_mutex_lock(&active_cancellables_mutex);
    for (GList *item = active_cancellables; item != NULL; item = item->next) {
        g_cancellable_cancel(item->data);
    }
    g_mutex_unlock(&active_cancellables_mutex);
}

static void on_signal(int sig) {
    (void)sig;
    request_shutdown();
}

static size_t utf8_len(unsigned char c) {
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0) return 2;
    if ((c & 0xF0) == 0xE0) return 3;
    if ((c & 0xF8) == 0xF0) return 4;
    return 1;
}

static void set_text_sanitized(char *dst, size_t dstsz, const char *src) {
    size_t o = 0;
    const unsigned char *p = (const unsigned char *)(src ? src : "");
    while (*p) {
        size_t n = utf8_len(*p);
        if (o + n >= dstsz) break;
        if (n == 1 && (*p == '\n' || *p == '\r' || *p == '\t')) {
            dst[o++] = ' ';
        } else {
            for (size_t i = 0; i < n; i++) dst[o++] = (char)p[i];
        }
        p += n;
    }
    dst[o] = '\0';
}

static void reset_idle(void) {
    last_action_ms = now_ms();
}

static void parse_color(const char *s) {
    unsigned int r = 255, g = 140, b = 26;
    if (s && *s == '#') s++;
    if (s && sscanf(s, "%2x%2x%2x", &r, &g, &b) == 3) {
        color_r = r / 255.0;
        color_g = g / 255.0;
        color_b = b / 255.0;
    }
}

static void destroy_shm_buffer_now(struct shm_buffer *b);

static void buffer_release(void *data, struct wl_buffer *buffer) {
    (void)buffer;
    struct shm_buffer *b = data;
    b->busy = 0;
    if (b->destroy_pending) destroy_shm_buffer_now(b);
}

static const struct wl_buffer_listener buffer_listener = {
    buffer_release
};

static int create_buffer_dims(struct shm_buffer *b, int width, int height,
                              const char *name) {
    if (width <= 0 || height <= 0) return -1;
    int stride = width * 4;
    size_t size = (size_t)stride * (size_t)height;
    int fd = memfd_create(name, MFD_CLOEXEC);
    if (fd < 0) {
        fprintf(stderr, "cursor-daemon: memfd_create failed: %s\n", strerror(errno));
        return -1;
    }
    if (ftruncate(fd, (off_t)size) < 0) {
        fprintf(stderr, "cursor-daemon: ftruncate failed: %s\n", strerror(errno));
        close(fd);
        return -1;
    }
    void *data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (data == MAP_FAILED) {
        fprintf(stderr, "cursor-daemon: mmap failed: %s\n", strerror(errno));
        close(fd);
        return -1;
    }
    memset(data, 0, size);
    struct wl_shm_pool *pool = wl_shm_create_pool(shm, fd, (int32_t)size);
    b->buffer = wl_shm_pool_create_buffer(pool, 0, width, height,
                                          stride, WL_SHM_FORMAT_ARGB8888);
    wl_shm_pool_destroy(pool);
    close(fd);
    if (!b->buffer) {
        munmap(data, size);
        return -1;
    }
    b->data = data;
    b->size = size;
    b->width = width;
    b->height = height;
    b->busy = 0;
    wl_buffer_add_listener(b->buffer, &buffer_listener, b);
    return 0;
}

static int create_buffer(struct shm_buffer *b) {
    return create_buffer_dims(b, BUFFER_W, BUFFER_H, "cursor-daemon");
}

static void rounded_rect(cairo_t *cr, double x, double y, double w, double h,
                         double r) {
    cairo_new_sub_path(cr);
    cairo_arc(cr, x + w - r, y + r, r, -M_PI / 2.0, 0);
    cairo_arc(cr, x + w - r, y + h - r, r, 0, M_PI / 2.0);
    cairo_arc(cr, x + r, y + h - r, r, M_PI / 2.0, M_PI);
    cairo_arc(cr, x + r, y + r, r, M_PI, 3.0 * M_PI / 2.0);
    cairo_close_path(cr);
}

static void apply_font_options(cairo_t *cr, PangoLayout *layout) {
    cairo_font_options_t *opts = cairo_font_options_create();
    cairo_font_options_set_antialias(opts, CAIRO_ANTIALIAS_GRAY);
    cairo_font_options_set_hint_style(opts, CAIRO_HINT_STYLE_SLIGHT);
    cairo_font_options_set_hint_metrics(opts, CAIRO_HINT_METRICS_OFF);
    cairo_set_font_options(cr, opts);
    pango_cairo_context_set_font_options(pango_layout_get_context(layout), opts);
    cairo_font_options_destroy(opts);
}

static void click_effect_color(int kind, double *r, double *g, double *b) {
    if (kind == 1) {
        *r = 1.0;
        *g = 0.72;
        *b = 0.26;
    } else if (kind == 2) {
        *r = 0.35;
        *g = 0.86;
        *b = 1.0;
    } else {
        *r = color_r;
        *g = color_g;
        *b = color_b;
    }
}

static void trail_reset(void) {
    trail_count = 0;
}

static void trail_push(double x, double y, uint64_t t) {
    if (trail_count > 0) {
        struct trail_point *last = &trail[trail_count - 1];
        if (t == last->t && fabs(x - last->x) < 0.5 &&
            fabs(y - last->y) < 0.5) {
            return;
        }
    }
    if (trail_count == TRAIL_MAX) {
        memmove(&trail[0], &trail[1],
                sizeof(trail[0]) * (size_t)(TRAIL_MAX - 1));
        trail_count--;
    }
    trail[trail_count].x = x;
    trail[trail_count].y = y;
    trail[trail_count].t = t;
    trail_count++;
}

static int trail_prune(uint64_t now) {
    uint64_t ttl = drag_active ? TRAIL_DRAG_MS : TRAIL_MS;
    int keep = 0;
    for (int i = 0; i < trail_count; i++) {
        uint64_t age = now >= trail[i].t ? now - trail[i].t : 0;
        if (age < ttl) {
            if (keep != i) trail[keep] = trail[i];
            keep++;
        }
    }
    trail_count = keep;
    return keep;
}

static void draw_trail(cairo_t *cr, uint64_t now) {
    if (trail_count < 2) return;
    cairo_new_path(cr);
    uint64_t ttl = drag_active ? TRAIL_DRAG_MS : TRAIL_MS;
    double base_alpha = drag_active ? 0.55 : 0.34;
    double width_scale = drag_active ? 1.45 : 1.0;
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    for (int i = 1; i < trail_count; i++) {
        const struct trail_point *a = &trail[i - 1];
        const struct trail_point *b = &trail[i];
        uint64_t age = now >= b->t ? now - b->t : 0;
        if (age >= ttl) continue;
        double f = 1.0 - (double)age / (double)ttl;
        double ax = INDICATOR_X + (a->x - cur_x);
        double ay = INDICATOR_Y + (a->y - cur_y);
        double bx = INDICATOR_X + (b->x - cur_x);
        double by = INDICATOR_Y + (b->y - cur_y);
        double width = (0.6 + 3.2 * f) * width_scale;
        double alpha = base_alpha * f * (0.25 + 0.75 * f);
        cairo_set_source_rgba(cr, color_r, color_g, color_b, alpha);
        cairo_set_line_width(cr, width);
        cairo_move_to(cr, ax, ay);
        cairo_line_to(cr, bx, by);
        cairo_stroke(cr);
    }
}

static void draw_halo(cairo_t *cr) {
    cairo_new_path(cr);
    cairo_pattern_t *halo = cairo_pattern_create_radial(
        INDICATOR_X, INDICATOR_Y, 0.0,
        INDICATOR_X, INDICATOR_Y, HALO_RADIUS);
    cairo_pattern_add_color_stop_rgba(halo, 0.0,
                                      color_r, color_g, color_b, 0.24);
    cairo_pattern_add_color_stop_rgba(halo, 0.45,
                                      color_r, color_g, color_b, 0.10);
    cairo_pattern_add_color_stop_rgba(halo, 1.0,
                                      color_r, color_g, color_b, 0.0);
    cairo_set_source(cr, halo);
    cairo_arc(cr, INDICATOR_X, INDICATOR_Y, HALO_RADIUS, 0, 2.0 * M_PI);
    cairo_fill(cr);
    cairo_pattern_destroy(halo);
}

static void draw_ring(cairo_t *cr) {
    cairo_new_path(cr);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    if (drag_active) {
        cairo_arc(cr, INDICATOR_X, INDICATOR_Y, RING_RADIUS, 0, 2.0 * M_PI);
        cairo_set_source_rgba(cr, 0.02, 0.025, 0.04, 0.26);
        cairo_set_line_width(cr, 2.4);
        cairo_stroke(cr);

        double dash[] = {3.5, 3.0};
        cairo_set_dash(cr, dash, 2, 0.0);
        cairo_arc(cr, INDICATOR_X, INDICATOR_Y, RING_RADIUS, 0, 2.0 * M_PI);
        cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.98);
        cairo_set_line_width(cr, 1.5);
        cairo_stroke(cr);
        cairo_set_dash(cr, NULL, 0, 0.0);

        for (int i = 0; i < 4; i++) {
            double a = M_PI / 4.0 + (double)i * M_PI / 2.0;
            cairo_arc(cr, INDICATOR_X, INDICATOR_Y, RING_RADIUS + 5.5,
                      a - 0.26, a + 0.26);
            cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.72);
            cairo_set_line_width(cr, 1.3);
            cairo_stroke(cr);
        }
    } else {
        cairo_arc(cr, INDICATOR_X, INDICATOR_Y, RING_RADIUS, 0, 2.0 * M_PI);
        cairo_set_source_rgba(cr, 0.02, 0.025, 0.04, 0.22);
        cairo_set_line_width(cr, 2.2);
        cairo_stroke(cr);

        cairo_arc(cr, INDICATOR_X, INDICATOR_Y, RING_RADIUS, 0, 2.0 * M_PI);
        cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.96);
        cairo_set_line_width(cr, 1.4);
        cairo_stroke(cr);
    }
}

static void draw_label_pill(cairo_t *cr) {
    double px = 84, py = 32, pw = 218, ph = 42;
    rounded_rect(cr, px, py, pw, ph, 10);
    cairo_set_source_rgba(cr, 0.055, 0.065, 0.09, 0.90);
    cairo_fill_preserve(cr);
    cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.85);
    cairo_set_line_width(cr, 1.2);
    cairo_stroke(cr);

    PangoLayout *layout = pango_cairo_create_layout(cr);
    apply_font_options(cr, layout);
    pango_layout_set_width(layout, 202 * PANGO_SCALE);
    pango_layout_set_ellipsize(layout, PANGO_ELLIPSIZE_END);
    PangoFontDescription *fd = pango_font_description_new();
    pango_font_description_set_family(fd, "Noto Sans");
    pango_font_description_set_weight(fd, PANGO_WEIGHT_BOLD);
    pango_font_description_set_absolute_size(fd, 9.5 * PANGO_SCALE);
    pango_layout_set_font_description(layout, fd);
    pango_layout_set_text(layout, agent_name, -1);
    cairo_set_source_rgba(cr, 0.96, 0.97, 0.98, 1.0);
    cairo_move_to(cr, 92, py + 3);
    pango_cairo_show_layout(cr, layout);
    pango_font_description_free(fd);

    apply_font_options(cr, layout);
    fd = pango_font_description_new();
    pango_font_description_set_family(fd, "Noto Sans");
    pango_font_description_set_weight(fd, PANGO_WEIGHT_NORMAL);
    pango_font_description_set_absolute_size(fd, 10.0 * PANGO_SCALE);
    pango_layout_set_font_description(layout, fd);
    pango_layout_set_text(layout, label_text[0] ? label_text : session_id, -1);
    cairo_set_source_rgba(cr, 0.82, 0.86, 0.92, 1.0);
    cairo_move_to(cr, 92, py + 15);
    pango_cairo_show_layout(cr, layout);
    pango_font_description_free(fd);
    g_object_unref(layout);
    /* Pango can leave a current point; clear it before stroking effects. */
    cairo_new_path(cr);
}

static void draw_click_effect(cairo_t *cr, uint64_t now) {
    if (!click_active) return;
    cairo_new_path(cr);
    double t = (double)(now - click_start_ms) / (double)CLICK_MS;
    if (t < 0.0) t = 0.0;
    if (t >= 1.0) {
        click_active = 0;
        return;
    }
    double r, g, b;
    click_effect_color(click_kind, &r, &g, &b);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    double ease = 1.0 - (1.0 - t) * (1.0 - t);
    if (click_kind == 1) {
        for (int ring = 0; ring < 2; ring++) {
            double delay = ring == 0 ? 0.0 : 0.18;
            double spread = 1.0 - delay;
            double rt = (t - delay) / spread;
            if (rt <= 0.0 || rt >= 1.0) continue;
            double re = 1.0 - (1.0 - rt) * (1.0 - rt);
            double rad = 8.0 + (ring == 0 ? 19.0 : 13.0) * re;
            double alpha = (1.0 - rt) * (ring == 0 ? 0.95 : 0.72);
            cairo_set_source_rgba(cr, r, g, b, alpha);
            cairo_set_line_width(cr, ring == 0 ? 1.8 : 1.3);
            cairo_arc(cr, INDICATOR_X, INDICATOR_Y, rad, 0, 2.0 * M_PI);
            cairo_stroke(cr);
        }
        return;
    }
    double rad = 8.0 + 19.0 * ease;
    double alpha = 1.0 - t;
    cairo_set_source_rgba(cr, r, g, b, alpha * 0.95);
    cairo_set_line_width(cr, 1.7);
    cairo_arc(cr, INDICATOR_X, INDICATOR_Y, rad, 0, 2.0 * M_PI);
    cairo_stroke(cr);
    double dot = (click_kind == 2 ? 2.7 : 2.0) * (1.0 - t) + 0.4;
    cairo_set_source_rgba(cr, r, g, b, 0.75 * (1.0 - t));
    cairo_arc(cr, INDICATOR_X, INDICATOR_Y, dot, 0, 2.0 * M_PI);
    cairo_fill(cr);
}

static void draw_scroll_effect(cairo_t *cr, uint64_t now) {
    if (!scroll_active) return;
    cairo_new_path(cr);
    double t = (double)(now - scroll_start_ms) / (double)SCROLL_MS;
    if (t < 0.0) t = 0.0;
    if (t >= 1.0) {
        scroll_active = 0;
        return;
    }
    double dx = scroll_dir_x, dy = scroll_dir_y;
    double px = -dy, py = dx;
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    for (int i = 0; i < 3; i++) {
        double p = t * 1.55 - (double)i * 0.18;
        if (p < 0.0 || p >= 1.0) continue;
        double dist = 14.0 + (double)i * 8.0 + 7.0 * p;
        double cx = INDICATOR_X + dx * dist;
        double cy = INDICATOR_Y + dy * dist;
        double back = 4.5, half = 4.5;
        double bx = cx - dx * back;
        double by = cy - dy * back;
        double x1 = bx + px * half, y1 = by + py * half;
        double x2 = bx - px * half, y2 = by - py * half;
        double alpha = (1.0 - p) * 0.9;
        cairo_set_source_rgba(cr, color_r, color_g, color_b, alpha);
        cairo_set_line_width(cr, 1.6);
        cairo_move_to(cr, x1, y1);
        cairo_line_to(cr, cx, cy);
        cairo_line_to(cr, x2, y2);
        cairo_stroke(cr);
    }
}

static void draw_frame(void) {
    if (!configured || hidden) return;
    struct shm_buffer *b = NULL;
    for (int i = 0; i < 2; i++) {
        if (!bufs[i].busy) {
            b = &bufs[i];
            break;
        }
    }
    if (!b) {
        pending_draw = 1;
        return;
    }
    pending_draw = 0;
    b->busy = 1;

    cairo_surface_t *cs = cairo_image_surface_create_for_data(
        b->data, CAIRO_FORMAT_ARGB32, BUFFER_W, BUFFER_H, BUFFER_W * 4);
    cairo_t *cr = cairo_create(cs);
    cairo_set_operator(cr, CAIRO_OPERATOR_CLEAR);
    cairo_paint(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    cairo_scale(cr, BUFFER_SCALE, BUFFER_SCALE);

    uint64_t now = now_ms();
    cairo_save(cr);
    cairo_rectangle(cr, 0, 0, OVERLAY_W, OVERLAY_H);
    cairo_clip(cr);

    trail_prune(now);
    draw_trail(cr, now);
    draw_halo(cr);
    draw_ring(cr);
    draw_label_pill(cr);
    draw_click_effect(cr, now);
    draw_scroll_effect(cr, now);

    cairo_restore(cr);
    cairo_destroy(cr);
    cairo_surface_flush(cs);
    cairo_surface_destroy(cs);

    wl_surface_attach(surface, b->buffer, 0, 0);
    wl_surface_damage_buffer(surface, 0, 0, BUFFER_W, BUFFER_H);
    wl_surface_commit(surface);
    wl_display_flush(display);
}

static void apply_margins(void) {
    if (!configured) return;
    int mx = (int)llround(cur_x) - INDICATOR_X;
    int my = (int)llround(cur_y) - INDICATOR_Y;
    if (mx < 0) mx = 0;
    if (my < 0) my = 0;
    zwlr_layer_surface_v1_set_margin(layer_surface, my, 0, 0, mx);
    wl_surface_commit(surface);
    wl_display_flush(display);
}

static double move_ease(double t) {
    if (t < 0.0) t = 0.0;
    if (t > 1.0) t = 1.0;
    return t * t * (3.0 - 2.0 * t);
}

static void start_move(double x, double y, int ms) {
    if (ms <= 0) {
        anim_active = 0;
        trail_reset();
        cur_x = x;
        cur_y = y;
        apply_margins();
        pending_draw = 1;
        return;
    }
    anim_active = 1;
    anim_from_x = cur_x;
    anim_from_y = cur_y;
    anim_to_x = x;
    anim_to_y = y;
    anim_start_ms = now_ms();
    anim_duration_ms = ms;
    trail_push(cur_x, cur_y, anim_start_ms);
}

static void move_indicator(double x, double y, int ms) {
    int was_hidden = hidden;
    if (!positioned || ms <= 0) ms = 0;
    hidden = 0;
    idle_hidden = 0;
    positioned = 1;
    start_move(x, y, ms);
    pending_draw = 1;
    if (configured && (was_hidden || ms <= 0)) draw_frame();
}

static void tick_animation(void) {
    if (!anim_active) return;
    uint64_t now = now_ms();
    double t = (double)(now - anim_start_ms) / (double)anim_duration_ms;
    if (t >= 1.0) t = 1.0;
    double e = move_ease(t);
    cur_x = anim_from_x + (anim_to_x - anim_from_x) * e;
    cur_y = anim_from_y + (anim_to_y - anim_from_y) * e;
    apply_margins();
    if (!hidden) trail_push(cur_x, cur_y, now);
    if (t >= 1.0) anim_active = 0;
}

static void set_empty_input_region_for(struct wl_surface *s) {
    struct wl_region *region = wl_compositor_create_region(compositor);
    wl_surface_set_input_region(s, region);
    wl_region_destroy(region);
}

static void set_empty_input_region(void) {
    set_empty_input_region_for(surface);
}

static void destroy_shm_buffer_now(struct shm_buffer *b) {
    if (b->buffer) {
        wl_buffer_destroy(b->buffer);
        b->buffer = NULL;
    }
    if (b->data) {
        munmap(b->data, b->size);
        b->data = NULL;
    }
    b->size = 0;
    b->width = 0;
    b->height = 0;
    b->busy = 0;
    b->destroy_pending = 0;
}

static void destroy_shm_buffer(struct shm_buffer *b) {
    if (b->buffer && b->busy) {
        b->destroy_pending = 1;
        return;
    }
    destroy_shm_buffer_now(b);
}

static void destroy_highlight_buffers(void) {
    for (int i = 0; i < 2; i++) destroy_shm_buffer(&hl_bufs[i]);
}

static void destroy_highlight_buffers_now(void) {
    for (int i = 0; i < 2; i++) destroy_shm_buffer_now(&hl_bufs[i]);
}

static void destroy_highlight_surface(void) {
    if (hl_layer_surface) {
        zwlr_layer_surface_v1_destroy(hl_layer_surface);
        hl_layer_surface = NULL;
    }
    if (hl_surface) {
        wl_surface_destroy(hl_surface);
        hl_surface = NULL;
    }
    destroy_highlight_buffers();
    hl_configured = 0;
}

static void highlight_configured_dims(int req_w, int req_h,
                                      uint32_t cfg_w, uint32_t cfg_h,
                                      int *out_w, int *out_h) {
    uint32_t max_dim = (uint32_t)HIGHLIGHT_MAX_DIM;
    int w = cfg_w > 0 ? (int)(cfg_w > max_dim ? max_dim : cfg_w) : req_w;
    int h = cfg_h > 0 ? (int)(cfg_h > max_dim ? max_dim : cfg_h) : req_h;
    *out_w = w;
    *out_h = h;
}

static void highlight_apply_configure(uint32_t cfg_w, uint32_t cfg_h) {
    int w = 0, h = 0;
    highlight_configured_dims(hl_w, hl_h, cfg_w, cfg_h, &w, &h);
    if (w != hl_conf_w || h != hl_conf_h) {
        destroy_highlight_buffers();
        hl_conf_w = w;
        hl_conf_h = h;
        hl_last_draw_ms = 0;
    }
    hl_configured = 1;
}

static void highlight_cancel(void) {
    int had_surface = hl_surface != NULL || hl_layer_surface != NULL;
    destroy_highlight_surface();
    hl_active = 0;
    hl_x = hl_y = hl_w = hl_h = 0;
    hl_conf_w = hl_conf_h = 0;
    hl_start_ms = 0;
    hl_last_draw_ms = 0;
    hl_grow_ms = hl_hold_ms = hl_fade_ms = 0;
    if (had_surface && display && !shutdown_requested()) {
        wl_display_flush(display);
    }
}

static double highlight_ease(double t) {
    if (t < 0.0) t = 0.0;
    if (t > 1.0) t = 1.0;
    return t * t * (3.0 - 2.0 * t);
}

static struct highlight_state highlight_state_at(uint64_t elapsed_ms,
                                                 int grow_ms, int hold_ms,
                                                 int fade_ms) {
    struct highlight_state st;
    st.grow = 1.0;
    st.pulse = 0.0;
    st.alpha = 1.0;
    st.done = 0;
    uint64_t t = elapsed_ms;
    if (grow_ms > 0) {
        if (t < (uint64_t)grow_ms) {
            st.grow = (double)t / (double)grow_ms;
            st.pulse = 0.0;
            st.alpha = 1.0;
            return st;
        }
        t -= (uint64_t)grow_ms;
    }
    st.grow = 1.0;
    if (hold_ms > 0) {
        if (t < (uint64_t)hold_ms) {
            double f = (double)t / (double)hold_ms;
            st.pulse = 0.5 - 0.5 * cos(2.0 * M_PI * f);
            st.alpha = 1.0;
            return st;
        }
        t -= (uint64_t)hold_ms;
    }
    if (fade_ms > 0) {
        if (t < (uint64_t)fade_ms) {
            double f = (double)t / (double)fade_ms;
            st.alpha = 1.0 - highlight_ease(f);
            st.pulse = 0.0;
            return st;
        }
    }
    st.alpha = 0.0;
    st.done = 1;
    return st;
}

static void draw_highlight_content(cairo_t *cr, int width, int height,
                                   double grow, double pulse, double alpha) {
    if (width <= 0 || height <= 0 || alpha <= 0.0) return;
    if (grow < 0.0) grow = 0.0;
    if (grow > 1.0) grow = 1.0;
    double progress = highlight_ease(grow);
    double cw = (double)width * progress;
    double ch = (double)height * progress;
    if (cw < 2.0 || ch < 2.0) return;
    double inset = 3.0;
    if (cw < 2.0 * inset + 2.0 || ch < 2.0 * inset + 2.0) inset = 1.0;
    double rw = cw - 2.0 * inset;
    double rh = ch - 2.0 * inset;
    if (rw <= 0.0 || rh <= 0.0) return;
    double radius = fmin(8.0, fmin(rw, rh) * 0.22);
    double glow = 0.72 + 0.40 * pulse;

    cairo_save(cr);
    cairo_new_path(cr);
    cairo_rectangle(cr, 0.0, 0.0, cw, ch);
    cairo_clip(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);

    rounded_rect(cr, inset, inset, rw, rh, radius);
    cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.10 * alpha);
    cairo_fill(cr);

    static const double glow_widths[3] = {10.0, 6.0, 3.5};
    static const double glow_alphas[3] = {0.05, 0.09, 0.15};
    for (int i = 0; i < 3; i++) {
        cairo_new_path(cr);
        rounded_rect(cr, inset, inset, rw, rh, radius);
        cairo_set_source_rgba(cr, color_r, color_g, color_b,
                              glow_alphas[i] * glow * alpha);
        cairo_set_line_width(cr, glow_widths[i]);
        cairo_stroke(cr);
    }

    cairo_new_path(cr);
    rounded_rect(cr, inset, inset, rw, rh, radius);
    cairo_set_source_rgba(cr, 0.02, 0.025, 0.04, 0.35 * alpha);
    cairo_set_line_width(cr, 2.8);
    cairo_stroke(cr);

    cairo_new_path(cr);
    rounded_rect(cr, inset, inset, rw, rh, radius);
    cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.96 * alpha);
    cairo_set_line_width(cr, 2.0);
    cairo_stroke(cr);

    double len = fmin(18.0, fmin(rw, rh) * 0.28);
    if (len > 2.0) {
        double x0 = inset, y0 = inset;
        double x1 = inset + rw, y1 = inset + rh;
        cairo_set_source_rgba(cr, color_r, color_g, color_b, 0.98 * alpha);
        cairo_set_line_width(cr, 3.0);
        cairo_new_path(cr);
        cairo_move_to(cr, x0, y0 + len);
        cairo_line_to(cr, x0, y0);
        cairo_line_to(cr, x0 + len, y0);
        cairo_move_to(cr, x1 - len, y0);
        cairo_line_to(cr, x1, y0);
        cairo_line_to(cr, x1, y0 + len);
        cairo_move_to(cr, x1, y1 - len);
        cairo_line_to(cr, x1, y1);
        cairo_line_to(cr, x1 - len, y1);
        cairo_move_to(cr, x0 + len, y1);
        cairo_line_to(cr, x0, y1);
        cairo_line_to(cr, x0, y1 - len);
        cairo_stroke(cr);
    }
    cairo_restore(cr);
}

static void draw_highlight_buffer(void *data, int buf_w, int buf_h,
                                  int content_w, int content_h,
                                  double grow, double pulse, double alpha) {
    if (!data || buf_w <= 0 || buf_h <= 0) return;
    cairo_surface_t *cs = cairo_image_surface_create_for_data(
        data, CAIRO_FORMAT_ARGB32, buf_w, buf_h, buf_w * 4);
    cairo_t *cr = cairo_create(cs);
    cairo_set_operator(cr, CAIRO_OPERATOR_CLEAR);
    cairo_paint(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    cairo_save(cr);
    cairo_new_path(cr);
    cairo_rectangle(cr, 0.0, 0.0, (double)buf_w, (double)buf_h);
    cairo_clip(cr);
    draw_highlight_content(cr, content_w, content_h, grow, pulse, alpha);
    cairo_restore(cr);
    cairo_destroy(cr);
    cairo_surface_flush(cs);
    cairo_surface_destroy(cs);
}

static int draw_highlight_frame(uint64_t now) {
    if (!hl_active || !hl_configured || !hl_surface ||
        hl_w <= 0 || hl_h <= 0) {
        return 0;
    }
    uint64_t elapsed = now >= hl_start_ms ? now - hl_start_ms : 0;
    struct highlight_state st = highlight_state_at(
        elapsed, hl_grow_ms, hl_hold_ms, hl_fade_ms);
    if (st.done) return 1;
    if (hl_last_draw_ms != 0 && now < hl_last_draw_ms + 16) return 0;
    int surf_w = hl_conf_w > 0 ? hl_conf_w : hl_w;
    int surf_h = hl_conf_h > 0 ? hl_conf_h : hl_h;
    if (surf_w <= 0 || surf_h <= 0 ||
        surf_w > HIGHLIGHT_MAX_DIM || surf_h > HIGHLIGHT_MAX_DIM) {
        return 1;
    }
    struct shm_buffer *b = NULL;
    for (int i = 0; i < 2; i++) {
        if (!hl_bufs[i].busy) {
            b = &hl_bufs[i];
            break;
        }
    }
    if (!b) return 0;
    if (b->buffer && (b->width != surf_w || b->height != surf_h)) {
        destroy_shm_buffer(b);
    }
    if (!b->buffer) {
        if (create_buffer_dims(b, surf_w, surf_h,
                               "cursor-highlight") < 0) {
            return 1;
        }
    }
    b->busy = 1;
    draw_highlight_buffer(b->data, surf_w, surf_h, hl_w, hl_h,
                          st.grow, st.pulse, st.alpha);
    wl_surface_attach(hl_surface, b->buffer, 0, 0);
    wl_surface_damage_buffer(hl_surface, 0, 0, surf_w, surf_h);
    wl_surface_commit(hl_surface);
    hl_last_draw_ms = now;
    if (display) wl_display_flush(display);
    return 0;
}

static void hl_layer_surface_configure(void *data,
                                       struct zwlr_layer_surface_v1 *ls,
                                       uint32_t serial, uint32_t width,
                                       uint32_t height) {
    (void)data;
    zwlr_layer_surface_v1_ack_configure(ls, serial);
    highlight_apply_configure(width, height);
}

static void hl_layer_surface_closed(void *data,
                                    struct zwlr_layer_surface_v1 *ls) {
    (void)data;
    (void)ls;
    highlight_cancel();
}

static const struct zwlr_layer_surface_v1_listener hl_layer_surface_listener = {
    hl_layer_surface_configure,
    hl_layer_surface_closed
};

static int highlight_start(int x, int y, int w, int h, int grow_ms,
                           int hold_ms, int fade_ms) {
    highlight_cancel();
    if (!compositor || !shm || !layer_shell) return -1;
    hl_surface = wl_compositor_create_surface(compositor);
    if (!hl_surface) {
        highlight_cancel();
        return -1;
    }
    wl_surface_set_buffer_scale(hl_surface, 1);
    hl_layer_surface = zwlr_layer_shell_v1_get_layer_surface(
        layer_shell, hl_surface, NULL, ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY,
        HIGHLIGHT_NAMESPACE);
    if (!hl_layer_surface) {
        highlight_cancel();
        return -1;
    }
    zwlr_layer_surface_v1_add_listener(hl_layer_surface,
                                       &hl_layer_surface_listener, NULL);
    zwlr_layer_surface_v1_set_size(hl_layer_surface, (uint32_t)w,
                                   (uint32_t)h);
    zwlr_layer_surface_v1_set_anchor(
        hl_layer_surface,
        ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP | ZWLR_LAYER_SURFACE_V1_ANCHOR_LEFT);
    zwlr_layer_surface_v1_set_exclusive_zone(hl_layer_surface, -1);
    zwlr_layer_surface_v1_set_keyboard_interactivity(
        hl_layer_surface,
        ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE);
    zwlr_layer_surface_v1_set_margin(hl_layer_surface, y, 0, 0, x);
    set_empty_input_region_for(hl_surface);
    hl_x = x;
    hl_y = y;
    hl_w = w;
    hl_h = h;
    hl_conf_w = w;
    hl_conf_h = h;
    hl_grow_ms = grow_ms;
    hl_hold_ms = hold_ms;
    hl_fade_ms = fade_ms;
    hl_start_ms = now_ms();
    hl_configured = 0;
    hl_active = 1;
    wl_surface_commit(hl_surface);
    if (display) wl_display_flush(display);
    return 0;
}

static void layer_surface_configure(void *data,
                                    struct zwlr_layer_surface_v1 *ls,
                                    uint32_t serial, uint32_t width,
                                    uint32_t height) {
    (void)data;
    (void)width;
    (void)height;
    zwlr_layer_surface_v1_ack_configure(ls, serial);
    configured = 1;
    if (!hidden) draw_frame();
}

static void layer_surface_closed(void *data, struct zwlr_layer_surface_v1 *ls) {
    (void)data;
    (void)ls;
    request_shutdown();
}

static const struct zwlr_layer_surface_v1_listener layer_surface_listener = {
    layer_surface_configure,
    layer_surface_closed
};

static void registry_global(void *data, struct wl_registry *reg, uint32_t name,
                            const char *interface, uint32_t version) {
    (void)data;
    if (strcmp(interface, wl_compositor_interface.name) == 0) {
        uint32_t v = version < 4 ? version : 4;
        compositor = wl_registry_bind(reg, name, &wl_compositor_interface, v);
    } else if (strcmp(interface, wl_shm_interface.name) == 0) {
        shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
    } else if (strcmp(interface, zwlr_layer_shell_v1_interface.name) == 0) {
        uint32_t v = version < 4 ? version : 4;
        layer_shell = wl_registry_bind(reg, name,
                                       &zwlr_layer_shell_v1_interface, v);
    }
}

static void registry_global_remove(void *data, struct wl_registry *reg,
                                   uint32_t name) {
    (void)data;
    (void)reg;
    (void)name;
}

static const struct wl_registry_listener registry_listener = {
    registry_global,
    registry_global_remove
};

static void do_hide(int by_idle) {
    if (!by_idle) highlight_cancel();
    if (hidden) return;
    hidden = 1;
    idle_hidden = by_idle ? 1 : 0;
    click_active = 0;
    scroll_active = 0;
    drag_active = 0;
    trail_reset();
    pending_draw = 0;
    if (surface && hide_buf.buffer) {
        wl_surface_attach(surface, hide_buf.buffer, 0, 0);
        wl_surface_damage_buffer(surface, 0, 0, BUFFER_W, BUFFER_H);
        wl_surface_commit(surface);
        wl_display_flush(display);
    }
}

static void do_show(void) {
    hidden = 0;
    idle_hidden = 0;
    reset_idle();
    apply_margins();
    pending_draw = 1;
    draw_frame();
}

static void send_line(int fd, const char *s) {
    size_t len = strlen(s);
    while (len > 0) {
        ssize_t n = send(fd, s, len, MSG_NOSIGNAL);
        if (n <= 0) break;
        s += n;
        len -= (size_t)n;
    }
}

static int send_all_timeout(int fd, const void *data, size_t len,
                            int timeout_ms) {
    const unsigned char *p = data;
    size_t remaining = len;
    uint64_t deadline = now_ms() + (uint64_t)timeout_ms;
    while (remaining > 0) {
        if (shutdown_requested()) return -1;
        ssize_t n = send(fd, p, remaining, MSG_NOSIGNAL);
        if (n > 0) {
            p += n;
            remaining -= (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            uint64_t now = now_ms();
            if (now >= deadline) return -1;
            uint64_t left = deadline - now;
            int wait_ms = left > 50 ? 50 : (int)left;
            struct pollfd pfd;
            pfd.fd = fd;
            pfd.events = POLLOUT;
            pfd.revents = 0;
            int pr = poll(&pfd, 1, wait_ms);
            if (pr < 0) {
                if (errno == EINTR) continue;
                return -1;
            }
            if (pr == 0) continue;
            if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

struct capture_reader {
    int fd;
    GByteArray *data;
    GMutex mutex;
    GCond cond;
    gboolean done;
    gboolean stop;
    gboolean overflow;
    gsize max_bytes;
};

struct capture_frame {
    int width;
    int height;
    int stride;
    int format;
    GByteArray *data;
};

static gpointer capture_reader_thread(gpointer arg) {
    struct capture_reader *r = arg;
    unsigned char buf[65536];
    for (;;) {
        g_mutex_lock(&r->mutex);
        gboolean stop = r->stop || shutdown_requested();
        g_mutex_unlock(&r->mutex);
        if (stop) break;
        struct pollfd pfd;
        pfd.fd = r->fd;
        pfd.events = POLLIN;
        pfd.revents = 0;
        int pr = poll(&pfd, 1, 50);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        if (pfd.revents & (POLLIN | POLLHUP | POLLERR)) {
            ssize_t n = read(r->fd, buf, sizeof(buf));
            if (n > 0) {
                g_mutex_lock(&r->mutex);
                if (r->data->len + (gsize)n > r->max_bytes) {
                    r->overflow = TRUE;
                    r->done = TRUE;
                    g_cond_broadcast(&r->cond);
                    g_mutex_unlock(&r->mutex);
                    break;
                }
                g_byte_array_append(r->data, buf, (guint)n);
                g_cond_broadcast(&r->cond);
                g_mutex_unlock(&r->mutex);
                continue;
            }
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) continue;
        }
        break;
    }
    g_mutex_lock(&r->mutex);
    r->done = TRUE;
    g_cond_broadcast(&r->cond);
    g_mutex_unlock(&r->mutex);
    return NULL;
}

static gboolean variant_get_int64_impl(GVariant *dict, const char *key,
                                       gboolean allow_double, gint64 *out) {
    GVariant *value = g_variant_lookup_value(dict, key, NULL);
    if (value == NULL) return FALSE;
    gboolean ok = TRUE;
    if (g_variant_is_of_type(value, G_VARIANT_TYPE_INT32)) {
        *out = g_variant_get_int32(value);
    } else if (g_variant_is_of_type(value, G_VARIANT_TYPE_UINT32)) {
        *out = (gint64)g_variant_get_uint32(value);
    } else if (g_variant_is_of_type(value, G_VARIANT_TYPE_INT64)) {
        *out = g_variant_get_int64(value);
    } else if (g_variant_is_of_type(value, G_VARIANT_TYPE_UINT64)) {
        guint64 u = g_variant_get_uint64(value);
        if (u > (guint64)G_MAXINT64) ok = FALSE;
        else *out = (gint64)u;
    } else if (allow_double &&
               g_variant_is_of_type(value, G_VARIANT_TYPE_DOUBLE)) {
        *out = (gint64)g_variant_get_double(value);
    } else {
        ok = FALSE;
    }
    g_variant_unref(value);
    return ok;
}

static gboolean variant_get_int64(GVariant *dict, const char *key,
                                  gint64 *out) {
    return variant_get_int64_impl(dict, key, TRUE, out);
}

static gboolean variant_get_int64_strict(GVariant *dict, const char *key,
                                         gint64 *out) {
    return variant_get_int64_impl(dict, key, FALSE, out);
}

static gboolean variant_is_integer_type(GVariant *value) {
    return g_variant_is_of_type(value, G_VARIANT_TYPE_INT32) ||
           g_variant_is_of_type(value, G_VARIANT_TYPE_UINT32) ||
           g_variant_is_of_type(value, G_VARIANT_TYPE_INT64) ||
           g_variant_is_of_type(value, G_VARIANT_TYPE_UINT64);
}

static gboolean parse_capture_metadata(GVariant *meta, int *width_out,
                                       int *height_out, int *stride_out,
                                       int *format_out, char **err_out) {
    *err_out = NULL;
    gint64 value = 0;
    if (!variant_get_int64(meta, "width", &value) || value <= 0 ||
        value > MAX_CAPTURE_DIM) {
        *err_out = g_strdup_printf(
            "invalid screenshot metadata: bad width (limit %d)",
            MAX_CAPTURE_DIM);
        return FALSE;
    }
    int width = (int)value;
    if (!variant_get_int64(meta, "height", &value) || value <= 0 ||
        value > MAX_CAPTURE_DIM) {
        *err_out = g_strdup_printf(
            "invalid screenshot metadata: bad height (limit %d)",
            MAX_CAPTURE_DIM);
        return FALSE;
    }
    int height = (int)value;
    if (!variant_get_int64(meta, "stride", &value) ||
        value < (gint64)width * 4 || value > MAX_CAPTURE_STRIDE) {
        *err_out = g_strdup_printf(
            "invalid screenshot metadata: bad stride (limit %d)",
            MAX_CAPTURE_STRIDE);
        return FALSE;
    }
    int stride = (int)value;
    GVariant *format_value = g_variant_lookup_value(meta, "format", NULL);
    if (format_value == NULL) {
        *err_out = g_strdup("invalid screenshot metadata: missing format");
        return FALSE;
    }
    if (!variant_is_integer_type(format_value)) {
        g_variant_unref(format_value);
        *err_out = g_strdup("invalid screenshot metadata: bad format");
        return FALSE;
    }
    g_variant_unref(format_value);
    if (!variant_get_int64_strict(meta, "format", &value) ||
        value < 0 || value > G_MAXINT) {
        *err_out = g_strdup("invalid screenshot metadata: bad format");
        return FALSE;
    }
    int format = (int)value;
    if (format != 4 && format != 5 && format != 14 &&
        format != 15 && format != 16) {
        *err_out = g_strdup_printf(
            "unsupported screenshot format: %d", format);
        return FALSE;
    }
    guint64 expected64 = (guint64)stride * (guint64)height;
    if (expected64 > (guint64)MAX_CAPTURE_PAYLOAD) {
        *err_out = g_strdup_printf(
            "screenshot payload too large: %" G_GUINT64_FORMAT
            " bytes (limit %" G_GUINT64_FORMAT ")",
            expected64, (guint64)MAX_CAPTURE_PAYLOAD);
        return FALSE;
    }
    *width_out = width;
    *height_out = height;
    *stride_out = stride;
    *format_out = format;
    return TRUE;
}

static gboolean capture_workspace_frame(struct capture_frame *frame,
                                        char **err_out) {
    memset(frame, 0, sizeof(*frame));
    *err_out = NULL;
    if (shutdown_requested()) {
        *err_out = g_strdup("shutdown requested");
        return FALSE;
    }
    int pfd[2] = {-1, -1};
    if (pipe(pfd) < 0) {
        *err_out = g_strdup_printf("pipe failed: %s", strerror(errno));
        return FALSE;
    }
    GByteArray *data = g_byte_array_new();
    struct capture_reader rd;
    memset(&rd, 0, sizeof(rd));
    rd.fd = pfd[0];
    rd.data = data;
    rd.max_bytes = (gsize)MAX_CAPTURE_PAYLOAD;
    g_mutex_init(&rd.mutex);
    g_cond_init(&rd.cond);
    GThread *thread = g_thread_new("capture-reader",
                                   capture_reader_thread, &rd);

    GError *error = NULL;
    GDBusConnection *conn = NULL;
    GUnixFDList *fdlist = NULL;
    GVariant *res = NULL;
    GVariant *meta = NULL;
    GCancellable *cancellable = g_cancellable_new();
    gboolean ok = FALSE;
    register_cancellable(cancellable);
    if (shutdown_requested()) {
        *err_out = g_strdup("shutdown requested");
        goto done;
    }
    int width = 0, height = 0, stride = 0, format = 0;

    conn = g_bus_get_sync(G_BUS_TYPE_SESSION, cancellable, &error);
    if (!conn) {
        *err_out = g_strdup_printf("session bus unavailable: %s",
                                   error ? error->message : "unknown error");
        goto done;
    }
    fdlist = g_unix_fd_list_new();
    gint fd_index = g_unix_fd_list_append(fdlist, pfd[1], &error);
    if (fd_index < 0) {
        *err_out = g_strdup_printf("fd list append failed: %s",
                                   error ? error->message : "unknown error");
        goto done;
    }
    if (shutdown_requested()) {
        *err_out = g_strdup("shutdown requested");
        goto done;
    }
    {
        GVariantBuilder opts_builder;
        g_variant_builder_init(&opts_builder, G_VARIANT_TYPE("a{sv}"));
        g_variant_builder_add(&opts_builder, "{sv}", "include-cursor",
                              g_variant_new_boolean(FALSE));
        g_variant_builder_add(&opts_builder, "{sv}", "native-resolution",
                              g_variant_new_boolean(FALSE));
        g_variant_builder_add(&opts_builder, "{sv}", "hide-caller-windows",
                              g_variant_new_boolean(TRUE));
        GVariant *opts = g_variant_builder_end(&opts_builder);
        GVariant *params = g_variant_new("(@a{sv}h)", opts,
                                         (gint32)fd_index);
        res = g_dbus_connection_call_with_unix_fd_list_sync(
            conn,
            "org.kde.KWin",
            "/org/kde/KWin/ScreenShot2",
            "org.kde.KWin.ScreenShot2",
            "CaptureWorkspace",
            params,
            G_VARIANT_TYPE("(a{sv})"),
            G_DBUS_CALL_FLAGS_NONE,
            5000,
            fdlist,
            NULL,
            cancellable,
            &error);
    }
    if (pfd[1] >= 0) {
        close(pfd[1]);
        pfd[1] = -1;
    }
    if (!res) {
        *err_out = g_strdup_printf("KWin CaptureWorkspace failed: %s",
                                   error ? error->message : "unknown error");
        goto done;
    }
    meta = g_variant_get_child_value(res, 0);
    if (!parse_capture_metadata(meta, &width, &height, &stride, &format,
                                err_out)) {
        goto done;
    }

    {
        guint64 expected64 = (guint64)stride * (guint64)height;
        if (expected64 > (guint64)G_MAXSIZE) {
            *err_out = g_strdup("screenshot payload too large");
            goto done;
        }
        gsize expected = (gsize)expected64;
        g_mutex_lock(&rd.mutex);
        gint64 deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;
        while (!rd.done && rd.data->len < expected) {
            if (shutdown_requested()) break;
            gint64 now = g_get_monotonic_time();
            if (now >= deadline) break;
            gint64 slice = now + 50 * G_TIME_SPAN_MILLISECOND;
            if (slice > deadline) slice = deadline;
            g_cond_wait_until(&rd.cond, &rd.mutex, slice);
        }
        g_mutex_unlock(&rd.mutex);
        g_mutex_lock(&rd.mutex);
        rd.stop = TRUE;
        g_mutex_unlock(&rd.mutex);
        g_thread_join(thread);
        thread = NULL;
        if (shutdown_requested()) {
            *err_out = g_strdup("shutdown requested");
            goto done;
        }
        if (rd.overflow) {
            *err_out = g_strdup("screenshot payload too large");
            goto done;
        }
        if (rd.data->len < expected) {
            *err_out = g_strdup_printf(
                "short screenshot payload: got=%u expected=%" G_GSIZE_FORMAT,
                rd.data->len, expected);
            goto done;
        }
    }
    frame->width = width;
    frame->height = height;
    frame->stride = stride;
    frame->format = format;
    frame->data = data;
    data = NULL;
    ok = TRUE;

done:
    if (pfd[1] >= 0) close(pfd[1]);
    if (thread != NULL) {
        g_mutex_lock(&rd.mutex);
        rd.stop = TRUE;
        g_mutex_unlock(&rd.mutex);
        g_thread_join(thread);
    }
    if (pfd[0] >= 0) close(pfd[0]);
    g_mutex_clear(&rd.mutex);
    g_cond_clear(&rd.cond);
    if (data != NULL) g_byte_array_unref(data);
    if (meta != NULL) g_variant_unref(meta);
    if (res != NULL) g_variant_unref(res);
    if (fdlist != NULL) g_object_unref(fdlist);
    if (conn != NULL) g_object_unref(conn);
    if (error != NULL) g_error_free(error);
    if (cancellable != NULL) {
        unregister_cancellable(cancellable);
        g_object_unref(cancellable);
    }
    if (!ok && shutdown_requested()) {
        g_free(*err_out);
        *err_out = g_strdup("shutdown requested");
    }
    return ok;
}

static void handle_capture_command(int fd) {
    struct capture_frame frame;
    char *err = NULL;
    if (!capture_workspace_frame(&frame, &err)) {
        char *clean = g_strdup(err ? err : "failed");
        for (char *p = clean; *p; p++) {
            if (*p == '\r' || *p == '\n') *p = ' ';
        }
        char *line = g_strdup_printf("err capture %s\n", clean);
        send_all_timeout(fd, line, strlen(line), 5000);
        g_free(line);
        g_free(clean);
        g_free(err);
        return;
    }
    char header[160];
    int n = snprintf(header, sizeof(header),
                     "ok capture width=%d height=%d stride=%d format=%d\n",
                     frame.width, frame.height, frame.stride, frame.format);
    if (n <= 0 || (size_t)n >= sizeof(header)) {
        const char *msg = "err capture header overflow\n";
        send_all_timeout(fd, msg, strlen(msg), 5000);
    } else if (send_all_timeout(fd, header, (size_t)n, 5000) == 0) {
        gsize expected = (gsize)frame.stride * (gsize)frame.height;
        send_all_timeout(fd, frame.data->data, expected, 10000);
    }
    g_byte_array_unref(frame.data);
}

static int setup_wake_pipe(void) {
    if (pipe2(wake_pipe, O_NONBLOCK | O_CLOEXEC) < 0) {
        fprintf(stderr, "cursor-daemon: wake pipe failed: %s\n",
                strerror(errno));
        return -1;
    }
    return 0;
}

static gpointer capture_job_thread(gpointer arg) {
    struct capture_job *job = arg;
    if (capture_reply_fn != NULL) {
        capture_reply_fn(job->fd);
    }
    close(job->fd);
    job->fd = -1;
    g_mutex_lock(&job->mutex);
    job->done = TRUE;
    g_mutex_unlock(&job->mutex);
    if (wake_pipe[1] >= 0) {
        char byte = 1;
        ssize_t ignored = write(wake_pipe[1], &byte, 1);
        (void)ignored;
    }
    return NULL;
}

static int start_capture_job(int fd) {
    int slot = -1;
    for (int i = 0; i < MAX_CLIENTS; i++) {
        if (capture_jobs[i] == NULL) {
            slot = i;
            break;
        }
    }
    if (slot < 0) {
        send_line(fd, "err capture too many concurrent captures\n");
        close(fd);
        return 1;
    }
    struct capture_job *job = g_new0(struct capture_job, 1);
    job->fd = fd;
    job->done = FALSE;
    g_mutex_init(&job->mutex);
    GError *error = NULL;
    job->thread = g_thread_try_new("capture", capture_job_thread, job,
                                   &error);
    if (job->thread == NULL) {
        char *clean = g_strdup(error ? error->message : "unknown error");
        for (char *p = clean; *p; p++) {
            if (*p == '\r' || *p == '\n') *p = ' ';
        }
        char *line = g_strdup_printf(
            "err capture failed to start worker: %s\n", clean);
        send_line(fd, line);
        g_free(line);
        g_free(clean);
        if (error != NULL) g_error_free(error);
        g_mutex_clear(&job->mutex);
        g_free(job);
        close(fd);
        return 1;
    }
    capture_jobs[slot] = job;
    return 1;
}

static void reap_capture_jobs(void) {
    for (int i = 0; i < MAX_CLIENTS; i++) {
        struct capture_job *job = capture_jobs[i];
        if (job == NULL) continue;
        g_mutex_lock(&job->mutex);
        gboolean done = job->done;
        g_mutex_unlock(&job->mutex);
        if (!done) continue;
        g_thread_join(job->thread);
        g_mutex_clear(&job->mutex);
        g_free(job);
        capture_jobs[i] = NULL;
    }
}

static void cleanup_capture_jobs(void) {
    for (int i = 0; i < MAX_CLIENTS; i++) {
        struct capture_job *job = capture_jobs[i];
        if (job == NULL) continue;
        g_thread_join(job->thread);
        g_mutex_clear(&job->mutex);
        g_free(job);
        capture_jobs[i] = NULL;
    }
}

static int parse_scroll_number(const char **cursor, double *out) {
    const char *p = *cursor;
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '\0') return 0;
    errno = 0;
    char *end = NULL;
    double value = strtod(p, &end);
    if (end == p) return 0;
    if (errno == ERANGE) return 0;
    if (!isfinite(value)) return 0;
    *out = value;
    *cursor = end;
    return 1;
}

static int parse_scroll_command(const char *line, double *dy_out,
                                double *dx_out, double *len_out) {
    if (strncmp(line, "scroll", 6) != 0) return 0;
    const char *p = line + 6;
    if (*p != ' ' && *p != '\t') return 0;
    double dy = 0.0, dx = 0.0;
    if (!parse_scroll_number(&p, &dy)) return 0;
    if (!parse_scroll_number(&p, &dx)) return 0;
    while (*p == ' ' || *p == '\t') p++;
    if (*p != '\0') return 0;
    double len = hypot(dy, dx);
    if (!isfinite(len) || len <= 0.0) return 0;
    *dy_out = dy;
    *dx_out = dx;
    *len_out = len;
    return 1;
}

static int parse_highlight_int(const char **cursor, int *out, int minval,
                               int maxval) {
    const char *p = *cursor;
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '\0') return 0;
    errno = 0;
    char *end = NULL;
    long value = strtol(p, &end, 10);
    if (end == p || errno == ERANGE || value < (long)minval ||
        value > (long)maxval) {
        return 0;
    }
    *out = (int)value;
    *cursor = end;
    return 1;
}

static int parse_highlight_command(const char *line, int *x, int *y, int *w,
                                   int *h, int *grow, int *hold, int *fade) {
    if (strncmp(line, "highlight", 9) != 0) return 0;
    const char *p = line + 9;
    if (*p != ' ' && *p != '\t') return 0;
    int vx, vy, vw, vh, vgrow, vhold, vfade;
    if (!parse_highlight_int(&p, &vx, 0, 1000000)) return 0;
    if (!parse_highlight_int(&p, &vy, 0, 1000000)) return 0;
    if (!parse_highlight_int(&p, &vw, 1, HIGHLIGHT_MAX_DIM)) return 0;
    if (!parse_highlight_int(&p, &vh, 1, HIGHLIGHT_MAX_DIM)) return 0;
    if (!parse_highlight_int(&p, &vgrow, 0, HIGHLIGHT_MAX_MS)) return 0;
    if (!parse_highlight_int(&p, &vhold, 0, HIGHLIGHT_MAX_MS)) return 0;
    if (!parse_highlight_int(&p, &vfade, 0, HIGHLIGHT_MAX_MS)) return 0;
    while (*p == ' ' || *p == '\t') p++;
    if (*p != '\0') return 0;
    *x = vx;
    *y = vy;
    *w = vw;
    *h = vh;
    *grow = vgrow;
    *hold = vhold;
    *fade = vfade;
    return 1;
}

static int handle_command(int fd, char *line) {
    while (*line == ' ' || *line == '\t') line++;
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n' ||
                       line[len - 1] == ' ' || line[len - 1] == '\t')) {
        line[--len] = '\0';
    }
    if (strcmp(line, "ping") == 0) {
        send_line(fd, "pong\n");
    } else if (strcmp(line, "capture") == 0) {
        return start_capture_job(fd);
    } else if (strcmp(line, "click") == 0 ||
               strncmp(line, "click ", 6) == 0) {
        int kind = 0;
        const char *arg = line[5] == '\0' ? NULL : line + 6;
        while (arg != NULL && (*arg == ' ' || *arg == '\t')) arg++;
        if (arg != NULL && *arg != '\0') {
            if (strcmp(arg, "left") == 0) kind = 0;
            else if (strcmp(arg, "right") == 0) kind = 1;
            else if (strcmp(arg, "middle") == 0) kind = 2;
            else {
                send_line(fd, "err usage: click [left|right|middle]\n");
                return 0;
            }
        }
        reset_idle();
        hidden = 0;
        idle_hidden = 0;
        apply_margins();
        click_active = 1;
        click_kind = kind;
        click_start_ms = now_ms();
        draw_frame();
        send_line(fd, "ok click\n");
    } else if (strcmp(line, "scroll") == 0 ||
               strncmp(line, "scroll ", 7) == 0) {
        double dy = 0.0, dx = 0.0, len = 0.0;
        if (parse_scroll_command(line, &dy, &dx, &len)) {
            reset_idle();
            hidden = 0;
            idle_hidden = 0;
            apply_margins();
            scroll_active = 1;
            scroll_start_ms = now_ms();
            scroll_dir_x = dx / len;
            scroll_dir_y = dy / len;
            draw_frame();
            send_line(fd, "ok scroll\n");
        } else {
            send_line(fd, "err usage: scroll DY DX\n");
        }
    } else if (strcmp(line, "drag-start") == 0) {
        reset_idle();
        hidden = 0;
        idle_hidden = 0;
        apply_margins();
        drag_active = 1;
        pending_draw = 1;
        draw_frame();
        send_line(fd, "ok drag-start\n");
    } else if (strcmp(line, "drag-end") == 0) {
        reset_idle();
        hidden = 0;
        idle_hidden = 0;
        apply_margins();
        drag_active = 0;
        click_active = 1;
        click_kind = 0;
        click_start_ms = now_ms();
        draw_frame();
        send_line(fd, "ok drag-end\n");
    } else if (strcmp(line, "drag-cancel") == 0) {
        reset_idle();
        drag_active = 0;
        trail_reset();
        if (!hidden) {
            pending_draw = 1;
            draw_frame();
        }
        send_line(fd, "ok drag-cancel\n");
    } else if (strcmp(line, "hide") == 0) {
        do_hide(0);
        send_line(fd, "ok hide\n");
    } else if (strcmp(line, "highlight-cancel") == 0) {
        highlight_cancel();
        send_line(fd, "ok highlight-cancel\n");
    } else if (strncmp(line, "highlight", 9) == 0) {
        int hx, hy, hw, hh, hgrow, hhold, hfade;
        if (parse_highlight_command(line, &hx, &hy, &hw, &hh,
                                    &hgrow, &hhold, &hfade)) {
            if (highlight_start(hx, hy, hw, hh, hgrow, hhold, hfade) == 0) {
                send_line(fd, "ok highlight\n");
            } else {
                send_line(fd, "err highlight unavailable\n");
            }
        } else {
            send_line(fd,
                      "err usage: highlight X Y W H grow_ms hold_ms fade_ms\n");
        }
    } else if (strcmp(line, "show") == 0) {
        do_show();
        send_line(fd, "ok show\n");
    } else if (strcmp(line, "quit") == 0) {
        send_line(fd, "ok quit\n");
        highlight_cancel();
        request_shutdown();
    } else if (strcmp(line, "pos") == 0) {
        char out[128];
        snprintf(out, sizeof(out), "pos %.0f %.0f\n", cur_x, cur_y);
        send_line(fd, out);
    } else if (strcmp(line, "state") == 0) {
        char out[192];
        double state_x = anim_active ? anim_to_x : cur_x;
        double state_y = anim_active ? anim_to_y : cur_y;
        snprintf(out, sizeof(out),
                 "state hidden=%d idle=%d x=%.0f y=%.0f positioned=%d "
                 "highlight=%d idle_seconds=%.1f\n",
                 hidden, idle_hidden, state_x, state_y, positioned,
                 hl_active ? 1 : 0, idle_seconds);
        send_line(fd, out);
    } else if (strcmp(line, "label") == 0) {
        char out[320];
        snprintf(out, sizeof(out), "label %s\n",
                 label_text[0] ? label_text : session_id);
        send_line(fd, out);
    } else if (strcmp(line, "agent") == 0) {
        char out[192];
        snprintf(out, sizeof(out), "agent %s\n", agent_name);
        send_line(fd, out);
    } else if (strncmp(line, "label ", 6) == 0) {
        reset_idle();
        set_text_sanitized(label_text, sizeof(label_text), line + 6);
        if (!label_text[0])
            set_text_sanitized(label_text, sizeof(label_text), session_id);
        hidden = 0;
        idle_hidden = 0;
        apply_margins();
        pending_draw = 1;
        draw_frame();
        send_line(fd, "ok label\n");
    } else if (strncmp(line, "move ", 5) == 0) {
        double x, y;
        int ms = DEFAULT_MOVE_MS;
        int n = sscanf(line, "move %lf %lf %d", &x, &y, &ms);
        if (n >= 2) {
            reset_idle();
            move_indicator(x, y, ms);
            send_line(fd, "ok move\n");
        } else {
            send_line(fd, "err usage: move X Y [ms]\n");
        }
    } else if (strcmp(line, "move-cancel") == 0) {
        if (anim_active) tick_animation();
        anim_active = 0;
        if (!hidden) {
            pending_draw = 1;
            draw_frame();
        }
        send_line(fd, "ok move-cancel\n");
    } else {
        send_line(fd, "err unknown\n");
    }
    return 0;
}

static void close_client(int *fd) {
    if (*fd >= 0) {
        close(*fd);
        *fd = -1;
    }
}

static void accept_clients(void) {
    for (;;) {
        int fd = accept4(listen_fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        int slot = -1;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (clients[i].fd < 0) {
                slot = i;
                break;
            }
        }
        if (slot < 0) {
            close(fd);
            continue;
        }
        clients[slot].fd = fd;
        clients[slot].len = 0;
    }
}

static void read_client(struct client *c) {
    char tmp[256];
    ssize_t n = recv(c->fd, tmp, sizeof(tmp), 0);
    if (n <= 0) {
        close_client(&c->fd);
        return;
    }
    if (c->len + (size_t)n >= sizeof(c->buf)) {
        c->len = 0;
        send_line(c->fd, "err line too long\n");
        return;
    }
    memcpy(c->buf + c->len, tmp, (size_t)n);
    c->len += (size_t)n;
    for (;;) {
        char *nl = memchr(c->buf, '\n', c->len);
        if (!nl) break;
        size_t line_len = (size_t)(nl - c->buf);
        char line[512];
        if (line_len >= sizeof(line)) line_len = sizeof(line) - 1;
        memcpy(line, c->buf, line_len);
        line[line_len] = '\0';
        size_t consumed = (size_t)(nl - c->buf) + 1;
        memmove(c->buf, c->buf + consumed, c->len - consumed);
        c->len -= consumed;
        if (handle_command(c->fd, line)) {
            c->fd = -1;
            c->len = 0;
            break;
        }
        if (c->fd < 0) break;
    }
}

static gboolean fd_contents_match(int fd, const char *expected) {
    char buf[64];
    size_t expected_len = strlen(expected);
    if (expected_len >= sizeof(buf)) return FALSE;
    size_t total = 0;
    while (total < sizeof(buf)) {
        ssize_t n = read(fd, buf + total, sizeof(buf) - total);
        if (n > 0) {
            total += (size_t)n;
            continue;
        }
        if (n == 0) break;
        if (errno == EINTR) continue;
        return FALSE;
    }
    return total == expected_len &&
           memcmp(buf, expected, expected_len) == 0;
}

static gboolean write_all_fd(int fd, const char *data, size_t len) {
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

static void unlink_if_owned(const char *path, dev_t dev, ino_t ino,
                            gboolean owned, const char *expected_content) {
    if (!owned || path[0] == '\0') return;
    struct stat st;
    if (lstat(path, &st) != 0 || st.st_dev != dev || st.st_ino != ino)
        return;
    if (expected_content != NULL) {
        int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0) return;
        struct stat fst;
        gboolean ok = fstat(fd, &fst) == 0 &&
                      fst.st_dev == dev && fst.st_ino == ino &&
                      fd_contents_match(fd, expected_content);
        close(fd);
        if (!ok) return;
    }
    unlink(path);
}

static int setup_socket(void) {
    struct sockaddr_un addr;
    struct stat st;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(socket_path) >= sizeof(addr.sun_path)) {
        fprintf(stderr, "cursor-daemon: socket path too long\n");
        return -1;
    }
    socket_owned = FALSE;
    pid_owned = FALSE;
    pid_owner_content[0] = '\0';
    strcpy(addr.sun_path, socket_path);
    unlink(socket_path);
    listen_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (listen_fd < 0) {
        fprintf(stderr, "cursor-daemon: socket failed: %s\n", strerror(errno));
        return -1;
    }
    if (bind(listen_fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        fprintf(stderr, "cursor-daemon: bind %s failed: %s\n",
                socket_path, strerror(errno));
        close(listen_fd);
        listen_fd = -1;
        return -1;
    }
    if (lstat(socket_path, &st) == 0) {
        socket_dev = st.st_dev;
        socket_ino = st.st_ino;
        socket_owned = TRUE;
    }
    chmod(socket_path, 0600);
    if (listen(listen_fd, 8) < 0) {
        fprintf(stderr, "cursor-daemon: listen failed: %s\n", strerror(errno));
        close(listen_fd);
        listen_fd = -1;
        unlink_if_owned(socket_path, socket_dev, socket_ino, socket_owned,
                        NULL);
        socket_owned = FALSE;
        return -1;
    }
    snprintf(pid_path, sizeof(pid_path), "%s.pid", socket_path);
    snprintf(pid_owner_content, sizeof(pid_owner_content), "%ld\n",
             (long)getpid());
    unlink(pid_path);
    int pid_fd = open(pid_path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC,
                      0600);
    if (pid_fd >= 0) {
        struct stat pst;
        gboolean have_pst = (fstat(pid_fd, &pst) == 0);
        gboolean wrote = FALSE;
        if (have_pst && fchmod(pid_fd, 0600) == 0 &&
            write_all_fd(pid_fd, pid_owner_content,
                         strlen(pid_owner_content))) {
            pid_dev = pst.st_dev;
            pid_ino = pst.st_ino;
            pid_owned = TRUE;
            wrote = TRUE;
        }
        close(pid_fd);
        if (!wrote) {
            if (have_pst && lstat(pid_path, &st) == 0 &&
                st.st_dev == pst.st_dev && st.st_ino == pst.st_ino) {
                unlink(pid_path);
            }
            pid_owner_content[0] = '\0';
        }
    } else if (errno != EEXIST) {
        fprintf(stderr, "cursor-daemon: pid file %s failed: %s\n",
                pid_path, strerror(errno));
        pid_owner_content[0] = '\0';
    } else {
        pid_owner_content[0] = '\0';
    }
    return 0;
}

static void cleanup(void) {
    if (listen_fd >= 0) {
        close(listen_fd);
        listen_fd = -1;
    }
    unlink_if_owned(socket_path, socket_dev, socket_ino, socket_owned, NULL);
    socket_owned = FALSE;
    unlink_if_owned(pid_path, pid_dev, pid_ino, pid_owned,
                    pid_owner_content);
    pid_owned = FALSE;
    pid_owner_content[0] = '\0';
    request_shutdown();
    cancel_active_captures();
    for (int i = 0; i < MAX_CLIENTS; i++) close_client(&clients[i].fd);
    cleanup_capture_jobs();
    highlight_cancel();
    destroy_highlight_buffers_now();
    for (int i = 0; i < 2; i++) {
        if (bufs[i].buffer) {
            wl_buffer_destroy(bufs[i].buffer);
            bufs[i].buffer = NULL;
        }
        if (bufs[i].data) {
            munmap(bufs[i].data, bufs[i].size);
            bufs[i].data = NULL;
        }
    }
    if (hide_buf.buffer) {
        wl_buffer_destroy(hide_buf.buffer);
        hide_buf.buffer = NULL;
    }
    if (hide_buf.data) {
        munmap(hide_buf.data, hide_buf.size);
        hide_buf.data = NULL;
    }
    if (layer_surface) {
        zwlr_layer_surface_v1_destroy(layer_surface);
        layer_surface = NULL;
    }
    if (surface) {
        wl_surface_destroy(surface);
        surface = NULL;
    }
    if (layer_shell) {
        zwlr_layer_shell_v1_destroy(layer_shell);
        layer_shell = NULL;
    }
    if (shm) {
        wl_shm_destroy(shm);
        shm = NULL;
    }
    if (compositor) {
        wl_compositor_destroy(compositor);
        compositor = NULL;
    }
    if (display) {
        wl_display_disconnect(display);
        display = NULL;
    }
    if (wake_pipe[0] >= 0) {
        close(wake_pipe[0]);
        wake_pipe[0] = -1;
    }
    if (wake_pipe[1] >= 0) {
        close(wake_pipe[1]);
        wake_pipe[1] = -1;
    }
}

int main(int argc, char **argv) {
    const char *color = "#ff8c1a";
    int idle_set = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc) {
            snprintf(socket_path, sizeof(socket_path), "%s", argv[++i]);
        } else if (strcmp(argv[i], "--session") == 0 && i + 1 < argc) {
            snprintf(session_id, sizeof(session_id), "%s", argv[++i]);
        } else if (strcmp(argv[i], "--agent") == 0 && i + 1 < argc) {
            snprintf(agent_name, sizeof(agent_name), "%s", argv[++i]);
        } else if (strcmp(argv[i], "--label") == 0 && i + 1 < argc) {
            set_text_sanitized(label_text, sizeof(label_text), argv[++i]);
        } else if (strcmp(argv[i], "--color") == 0 && i + 1 < argc) {
            color = argv[++i];
        } else if (strcmp(argv[i], "--idle") == 0 && i + 1 < argc) {
            idle_seconds = atof(argv[++i]);
            idle_set = 1;
        } else if (strcmp(argv[i], "--x") == 0 && i + 1 < argc) {
            cur_x = atof(argv[++i]);
        } else if (strcmp(argv[i], "--y") == 0 && i + 1 < argc) {
            cur_y = atof(argv[++i]);
        } else {
            fprintf(stderr, "cursor-daemon: unknown argument %s\n", argv[i]);
            return 2;
        }
    }
    if (!socket_path[0]) {
        fprintf(stderr, "cursor-daemon: --socket is required\n");
        return 2;
    }
    if (!label_text[0]) {
        const char *env_label = getenv("COMPUTER_USE_LABEL");
        if (env_label && *env_label)
            set_text_sanitized(label_text, sizeof(label_text), env_label);
        else
            set_text_sanitized(label_text, sizeof(label_text), session_id);
    }
    if (!idle_set) {
        const char *env_idle = getenv("CURSOR_IDLE_SECONDS");
        if (env_idle && *env_idle) idle_seconds = atof(env_idle);
    }
    parse_color(color);
    for (int i = 0; i < MAX_CLIENTS; i++) clients[i].fd = -1;

    display = wl_display_connect(NULL);
    if (!display) {
        fprintf(stderr, "cursor-daemon: no Wayland display (WAYLAND_DISPLAY)\n");
        return 1;
    }
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &registry_listener, NULL);
    wl_display_roundtrip(display);
    if (!compositor || !shm || !layer_shell) {
        fprintf(stderr, "cursor-daemon: missing compositor/shm/layer-shell global\n");
        wl_registry_destroy(registry);
        cleanup();
        return 1;
    }
    wl_registry_destroy(registry);

    if (create_buffer(&bufs[0]) < 0 || create_buffer(&bufs[1]) < 0 ||
        create_buffer(&hide_buf) < 0) {
        cleanup();
        return 1;
    }

    surface = wl_compositor_create_surface(compositor);
    wl_surface_set_buffer_scale(surface, BUFFER_SCALE);
    layer_surface = zwlr_layer_shell_v1_get_layer_surface(
        layer_shell, surface, NULL, ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY,
        "computer-use-cursor");
    zwlr_layer_surface_v1_add_listener(layer_surface, &layer_surface_listener,
                                       NULL);
    int mx = (int)llround(cur_x) - INDICATOR_X;
    int my = (int)llround(cur_y) - INDICATOR_Y;
    if (mx < 0) mx = 0;
    if (my < 0) my = 0;
    zwlr_layer_surface_v1_set_size(layer_surface, OVERLAY_W, OVERLAY_H);
    zwlr_layer_surface_v1_set_anchor(
        layer_surface,
        ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP | ZWLR_LAYER_SURFACE_V1_ANCHOR_LEFT);
    zwlr_layer_surface_v1_set_exclusive_zone(layer_surface, -1);
    zwlr_layer_surface_v1_set_keyboard_interactivity(
        layer_surface, ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE);
    zwlr_layer_surface_v1_set_margin(layer_surface, my, 0, 0, mx);
    set_empty_input_region();
    wl_surface_commit(surface);
    wl_display_flush(display);
    wl_display_roundtrip(display);

    if (setup_socket() < 0) {
        cleanup();
        return 1;
    }
    if (setup_wake_pipe() < 0) {
        cleanup();
        return 1;
    }
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);
    reset_idle();

    while (!shutdown_requested()) {
        uint64_t loop_now = now_ms();
        int busy = anim_active || click_active || scroll_active ||
                   (!hidden && trail_count > 0);
        if (!hidden && !busy && !drag_active && idle_seconds > 0.0 &&
            (double)(loop_now - last_action_ms) >= idle_seconds * 1000.0) {
            do_hide(1);
        }
        tick_animation();
        if (!hidden && (busy || (pending_draw && configured))) draw_frame();
        if (hl_active) {
            if (hl_configured) {
                if (draw_highlight_frame(loop_now)) highlight_cancel();
            }
        }
        wl_display_dispatch_pending(display);
        wl_display_flush(display);

        int timeout = -1;
        if (busy || hl_active) timeout = 16;
        if (anim_active) {
            uint64_t elapsed = loop_now - anim_start_ms;
            int rem = anim_duration_ms - (int)elapsed;
            int t1 = rem > 16 ? 16 : (rem < 0 ? 0 : rem);
            if (timeout < 0 || t1 < timeout) timeout = t1;
        }
        if (click_active) {
            uint64_t elapsed = loop_now - click_start_ms;
            int rem = CLICK_MS - (int)elapsed;
            int t2 = rem > 16 ? 16 : (rem < 0 ? 0 : rem);
            if (timeout < 0 || t2 < timeout) timeout = t2;
        }
        if (scroll_active) {
            uint64_t elapsed = loop_now - scroll_start_ms;
            int rem = SCROLL_MS - (int)elapsed;
            int t2 = rem > 16 ? 16 : (rem < 0 ? 0 : rem);
            if (timeout < 0 || t2 < timeout) timeout = t2;
        }
        if (!hidden && !busy && !drag_active && idle_seconds > 0.0) {
            double left = idle_seconds * 1000.0 -
                          (double)(loop_now - last_action_ms);
            int t3 = left > 0.0 ? (int)left + 1 : 0;
            if (timeout < 0 || t3 < timeout) timeout = t3;
        }

        struct pollfd pfds[3 + MAX_CLIENTS];
        int nfds = 0;
        pfds[nfds].fd = wl_display_get_fd(display);
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        int wl_idx = nfds++;
        pfds[nfds].fd = listen_fd;
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        int listen_idx = nfds++;
        pfds[nfds].fd = wake_pipe[0];
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        int wake_idx = nfds++;
        int client_idx[MAX_CLIENTS];
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_idx[i] = -1;
            if (clients[i].fd >= 0) {
                client_idx[i] = nfds;
                pfds[nfds].fd = clients[i].fd;
                pfds[nfds].events = POLLIN;
                pfds[nfds].revents = 0;
                nfds++;
            }
        }

        int ret = poll(pfds, (nfds_t)nfds, timeout);
        if (ret < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "cursor-daemon: poll failed: %s\n", strerror(errno));
            break;
        }
        if (ret == 0) continue;
        if (pfds[wl_idx].revents & POLLIN) {
            if (wl_display_dispatch(display) < 0) {
                fprintf(stderr, "cursor-daemon: wayland dispatch failed\n");
                break;
            }
        }
        if (pfds[wl_idx].revents & (POLLERR | POLLHUP)) break;
        if (pfds[wake_idx].revents & POLLIN) {
            char drain[64];
            while (read(wake_pipe[0], drain, sizeof(drain)) > 0) {}
            reap_capture_jobs();
        }
        if (pfds[listen_idx].revents & POLLIN) accept_clients();
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (client_idx[i] >= 0 && clients[i].fd >= 0 &&
                (pfds[client_idx[i]].revents & (POLLIN | POLLHUP | POLLERR))) {
                read_client(&clients[i]);
            }
        }
    }

    cleanup();
    return 0;
}
