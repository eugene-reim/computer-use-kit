/* cursor-daemon.c: click-through overlay cursor for the computer-use skill.
 *
 * Built as scripts/xwaylandvideobridge. That basename makes KWin report the
 * surface resourceClass as xwaylandvideobridge, which Snowhush's window filter
 * treats as invisible.
 *
 * Creates a transparent ARGB8888 wlr-layer-shell overlay surface with a
 * colored arrow, a compact dark label pill showing agent and session title,
 * and a click pulse. It never moves the shared system pointer. Controlled over
 * a Unix socket with newline commands:
 *   move X Y [ms]   animate arrow tip to root coordinates (default 140 ms)
 *   click           play a short expanding ring pulse
 *   hide / show     hide or show the overlay
 *   label TEXT      change the human label and redraw
 *   label           print current label
 *   state           print hidden/idle/position/idle_seconds
 *   pos             print current arrow tip coordinates
 *   ping            reply pong
 *   quit            stop daemon and remove socket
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
#include "wlr-layer-shell-unstable-v1-client-protocol.h"

/* The generated layer-shell protocol references xdg_popup_interface for the
 * unused get_popup request; provide a stub so the linker is satisfied. */
const struct wl_interface xdg_popup_interface = {
    "xdg_popup", 1, 0, NULL, 0, NULL
};

#define OVERLAY_W 264
#define OVERLAY_H 58
#define BUFFER_SCALE 2
#define BUFFER_W (OVERLAY_W * BUFFER_SCALE)
#define BUFFER_H (OVERLAY_H * BUFFER_SCALE)
#define ARROW_TIP_X 30
#define ARROW_TIP_Y 28
#define PULSE_MS 150
#define DEFAULT_MOVE_MS 140
#define DEFAULT_IDLE_SECONDS 15.0
#define MAX_CLIENTS 16

static struct wl_display *display;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct zwlr_layer_shell_v1 *layer_shell;
static struct wl_surface *surface;
static struct zwlr_layer_surface_v1 *layer_surface;

static int configured;
static int hidden;
static volatile sig_atomic_t running = 1;
static int listen_fd = -1;
static char socket_path[256];
static char pid_path[264];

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

static int pulse_active;
static uint64_t pulse_start_ms;
static int pending_draw;

struct shm_buffer {
    struct wl_buffer *buffer;
    void *data;
    size_t size;
    int busy;
};
static struct shm_buffer bufs[2];
static struct shm_buffer hide_buf;

struct client {
    int fd;
    char buf[512];
    size_t len;
};
static struct client clients[MAX_CLIENTS];

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
}

static void on_signal(int sig) {
    (void)sig;
    running = 0;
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

static void buffer_release(void *data, struct wl_buffer *buffer) {
    (void)buffer;
    struct shm_buffer *b = data;
    b->busy = 0;
}

static const struct wl_buffer_listener buffer_listener = {
    buffer_release
};

static int create_buffer(struct shm_buffer *b) {
    int stride = BUFFER_W * 4;
    size_t size = (size_t)stride * BUFFER_H;
    int fd = memfd_create("cursor-daemon", MFD_CLOEXEC);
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
    b->buffer = wl_shm_pool_create_buffer(pool, 0, BUFFER_W, BUFFER_H,
                                          stride, WL_SHM_FORMAT_ARGB8888);
    wl_shm_pool_destroy(pool);
    close(fd);
    if (!b->buffer) {
        munmap(data, size);
        return -1;
    }
    b->data = data;
    b->size = size;
    b->busy = 0;
    wl_buffer_add_listener(b->buffer, &buffer_listener, b);
    return 0;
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

static void quad_to(cairo_t *cr, double cx, double cy, double x, double y) {
    double x0 = 0.0, y0 = 0.0;
    cairo_get_current_point(cr, &x0, &y0);
    cairo_curve_to(cr,
                   x0 + (2.0 / 3.0) * (cx - x0),
                   y0 + (2.0 / 3.0) * (cy - y0),
                   x + (2.0 / 3.0) * (cx - x),
                   y + (2.0 / 3.0) * (cy - y),
                   x, y);
}

/* Classic mouse-pointer arrow with a sharp tip at (ox, oy) and rounded
 * corners on the head, notch and tail. Local size is about 12.5 x 20.5 px. */
static void cursor_arrow_path(cairo_t *cr, double ox, double oy) {
    static const struct { double x, y, r; } p[] = {
        {0.0, 0.0, 0.0},
        {0.0, 18.0, 1.8},
        {4.2, 13.6, 1.0},
        {7.6, 20.5, 0.8},
        {10.8, 19.1, 0.8},
        {7.4, 12.6, 0.8},
        {12.5, 12.6, 1.5}
    };
    int n = (int)(sizeof(p) / sizeof(p[0]));
    cairo_new_path(cr);
    cairo_move_to(cr, ox + p[0].x, oy + p[0].y);
    for (int i = 1; i < n; i++) {
        double ax = p[i].x - p[i - 1].x;
        double ay = p[i].y - p[i - 1].y;
        double bx = p[(i + 1) % n].x - p[i].x;
        double by = p[(i + 1) % n].y - p[i].y;
        double al = hypot(ax, ay);
        double bl = hypot(bx, by);
        if (al < 1e-6 || bl < 1e-6 || p[i].r <= 0.0) {
            cairo_line_to(cr, ox + p[i].x, oy + p[i].y);
            continue;
        }
        ax /= al;
        ay /= al;
        bx /= bl;
        by /= bl;
        double rr = p[i].r;
        if (rr > al * 0.45) rr = al * 0.45;
        if (rr > bl * 0.45) rr = bl * 0.45;
        cairo_line_to(cr, ox + p[i].x - ax * rr, oy + p[i].y - ay * rr);
        quad_to(cr,
                ox + p[i].x, oy + p[i].y,
                ox + p[i].x + bx * rr, oy + p[i].y + by * rr);
    }
    cairo_line_to(cr, ox + p[0].x, oy + p[0].y);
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

    /* Classic mouse-pointer arrow with dark outline and light inner edge. */
    cursor_arrow_path(cr, ARROW_TIP_X, ARROW_TIP_Y);
    cairo_set_source_rgba(cr, 0.025, 0.03, 0.045, 1.0);
    cairo_set_line_width(cr, 2.8);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_stroke(cr);

    cursor_arrow_path(cr, ARROW_TIP_X, ARROW_TIP_Y);
    cairo_set_source_rgba(cr, color_r, color_g, color_b, 1.0);
    cairo_fill_preserve(cr);
    cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, 0.38);
    cairo_set_line_width(cr, 0.8);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    cairo_stroke(cr);

    /* Compact label pill beside the arrow, without a dot. */
    double px = 52, py = 11, pw = 202, ph = 34;
    rounded_rect(cr, px, py, pw, ph, 7);
    cairo_set_source_rgba(cr, 0.065, 0.075, 0.10, 0.94);
    cairo_fill_preserve(cr);
    cairo_set_source_rgba(cr, color_r, color_g, color_b, 1.0);
    cairo_set_line_width(cr, 1.4);
    cairo_stroke(cr);

    /* Two compact text lines: bold agent and session title. */
    PangoLayout *layout = pango_cairo_create_layout(cr);
    apply_font_options(cr, layout);
    pango_layout_set_width(layout, 192 * PANGO_SCALE);
    pango_layout_set_ellipsize(layout, PANGO_ELLIPSIZE_END);
    PangoFontDescription *fd = pango_font_description_new();
    pango_font_description_set_family(fd, "Noto Sans");
    pango_font_description_set_weight(fd, PANGO_WEIGHT_BOLD);
    pango_font_description_set_absolute_size(fd, 9.5 * PANGO_SCALE);
    pango_layout_set_font_description(layout, fd);
    pango_layout_set_text(layout, agent_name, -1);
    cairo_set_source_rgba(cr, 0.96, 0.97, 0.98, 1.0);
    cairo_move_to(cr, 57, 14);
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
    cairo_move_to(cr, 57, 26);
    pango_cairo_show_layout(cr, layout);
    pango_font_description_free(fd);
    g_object_unref(layout);

    /* Click pulse ring centered on the arrow tip. */
    if (pulse_active) {
        uint64_t now = now_ms();
        double t = (double)(now - pulse_start_ms) / (double)PULSE_MS;
        if (t >= 1.0) {
            pulse_active = 0;
        } else {
            double rad = 4.0 + 12.0 * t;
            double alpha = 1.0 - t;
            cairo_set_source_rgba(cr, color_r, color_g, color_b, alpha);
            cairo_set_line_width(cr, 2.0);
            cairo_arc(cr, ARROW_TIP_X, ARROW_TIP_Y, rad, 0, 2.0 * M_PI);
            cairo_stroke(cr);
            cairo_arc(cr, ARROW_TIP_X, ARROW_TIP_Y, 2.5 * (1.0 - t) + 0.6,
                      0, 2.0 * M_PI);
            cairo_fill(cr);
        }
    }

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
    int mx = (int)llround(cur_x) - ARROW_TIP_X;
    int my = (int)llround(cur_y) - ARROW_TIP_Y;
    if (mx < 0) mx = 0;
    if (my < 0) my = 0;
    zwlr_layer_surface_v1_set_margin(layer_surface, my, 0, 0, mx);
    wl_surface_commit(surface);
    wl_display_flush(display);
}

static void start_move(double x, double y, int ms) {
    if (ms <= 0) {
        anim_active = 0;
        cur_x = x;
        cur_y = y;
        apply_margins();
        return;
    }
    anim_active = 1;
    anim_from_x = cur_x;
    anim_from_y = cur_y;
    anim_to_x = x;
    anim_to_y = y;
    anim_start_ms = now_ms();
    anim_duration_ms = ms;
}

static void tick_animation(void) {
    if (!anim_active) return;
    uint64_t now = now_ms();
    double t = (double)(now - anim_start_ms) / (double)anim_duration_ms;
    if (t >= 1.0) t = 1.0;
    double e = 1.0 - (1.0 - t) * (1.0 - t);
    cur_x = anim_from_x + (anim_to_x - anim_from_x) * e;
    cur_y = anim_from_y + (anim_to_y - anim_from_y) * e;
    apply_margins();
    if (t >= 1.0) anim_active = 0;
}

static void set_empty_input_region(void) {
    struct wl_region *region = wl_compositor_create_region(compositor);
    wl_surface_set_input_region(surface, region);
    wl_region_destroy(region);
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
    running = 0;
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
    if (hidden) return;
    hidden = 1;
    idle_hidden = by_idle ? 1 : 0;
    pulse_active = 0;
    pending_draw = 0;
    wl_surface_attach(surface, hide_buf.buffer, 0, 0);
    wl_surface_damage_buffer(surface, 0, 0, BUFFER_W, BUFFER_H);
    wl_surface_commit(surface);
    wl_display_flush(display);
}

static void do_show(void) {
    hidden = 0;
    idle_hidden = 0;
    reset_idle();
    apply_margins();
    pending_draw = 1;
    draw_frame();
}

static void ensure_visible(void) {
    int was_hidden = hidden;
    hidden = 0;
    idle_hidden = 0;
    if (was_hidden) {
        apply_margins();
        pending_draw = 1;
        draw_frame();
    }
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

static void handle_command(int fd, char *line) {
    while (*line == ' ' || *line == '\t') line++;
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n' ||
                       line[len - 1] == ' ' || line[len - 1] == '\t')) {
        line[--len] = '\0';
    }
    if (strcmp(line, "ping") == 0) {
        send_line(fd, "pong\n");
    } else if (strcmp(line, "click") == 0) {
        reset_idle();
        hidden = 0;
        idle_hidden = 0;
        apply_margins();
        pulse_active = 1;
        pulse_start_ms = now_ms();
        draw_frame();
        send_line(fd, "ok click\n");
    } else if (strcmp(line, "hide") == 0) {
        do_hide(0);
        send_line(fd, "ok hide\n");
    } else if (strcmp(line, "show") == 0) {
        do_show();
        send_line(fd, "ok show\n");
    } else if (strcmp(line, "quit") == 0) {
        send_line(fd, "ok quit\n");
        running = 0;
    } else if (strcmp(line, "pos") == 0) {
        char out[128];
        snprintf(out, sizeof(out), "pos %.0f %.0f\n", cur_x, cur_y);
        send_line(fd, out);
    } else if (strcmp(line, "state") == 0) {
        char out[160];
        snprintf(out, sizeof(out),
                 "state hidden=%d idle=%d x=%.0f y=%.0f idle_seconds=%.1f\n",
                 hidden, idle_hidden, cur_x, cur_y, idle_seconds);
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
            ensure_visible();
            start_move(x, y, ms);
            send_line(fd, "ok move\n");
        } else {
            send_line(fd, "err usage: move X Y [ms]\n");
        }
    } else {
        send_line(fd, "err unknown\n");
    }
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
        handle_command(c->fd, line);
        if (c->fd < 0) break;
    }
}

static int setup_socket(void) {
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(socket_path) >= sizeof(addr.sun_path)) {
        fprintf(stderr, "cursor-daemon: socket path too long\n");
        return -1;
    }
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
    chmod(socket_path, 0600);
    if (listen(listen_fd, 8) < 0) {
        fprintf(stderr, "cursor-daemon: listen failed: %s\n", strerror(errno));
        close(listen_fd);
        listen_fd = -1;
        unlink(socket_path);
        return -1;
    }
    snprintf(pid_path, sizeof(pid_path), "%s.pid", socket_path);
    FILE *f = fopen(pid_path, "w");
    if (f) {
        fprintf(f, "%ld\n", (long)getpid());
        fclose(f);
        chmod(pid_path, 0600);
    }
    return 0;
}

static void cleanup(void) {
    for (int i = 0; i < MAX_CLIENTS; i++) close_client(&clients[i].fd);
    if (listen_fd >= 0) {
        close(listen_fd);
        listen_fd = -1;
    }
    if (socket_path[0]) unlink(socket_path);
    if (pid_path[0]) unlink(pid_path);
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
    int mx = (int)llround(cur_x) - ARROW_TIP_X;
    int my = (int)llround(cur_y) - ARROW_TIP_Y;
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
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);
    reset_idle();

    while (running) {
        if (!hidden && !anim_active && !pulse_active && idle_seconds > 0.0 &&
            (double)(now_ms() - last_action_ms) >= idle_seconds * 1000.0) {
            do_hide(1);
        }
        tick_animation();
        if (pulse_active || (pending_draw && configured && !hidden)) draw_frame();
        wl_display_dispatch_pending(display);
        wl_display_flush(display);

        int timeout = -1;
        if (anim_active) {
            uint64_t elapsed = now_ms() - anim_start_ms;
            int rem = anim_duration_ms - (int)elapsed;
            timeout = rem > 16 ? 16 : (rem < 0 ? 0 : rem);
        }
        if (pulse_active) {
            uint64_t elapsed = now_ms() - pulse_start_ms;
            int rem = PULSE_MS - (int)elapsed;
            int t2 = rem > 16 ? 16 : (rem < 0 ? 0 : rem);
            if (timeout < 0 || t2 < timeout) timeout = t2;
        }
        if (!hidden && idle_seconds > 0.0) {
            double left = idle_seconds * 1000.0 -
                          (double)(now_ms() - last_action_ms);
            int t3 = left > 0.0 ? (int)left + 1 : 0;
            if (timeout < 0 || t3 < timeout) timeout = t3;
        }

        struct pollfd pfds[2 + MAX_CLIENTS];
        int nfds = 0;
        pfds[nfds].fd = wl_display_get_fd(display);
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        int wl_idx = nfds++;
        pfds[nfds].fd = listen_fd;
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        int listen_idx = nfds++;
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
