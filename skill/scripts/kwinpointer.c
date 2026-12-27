#include <errno.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <X11/Xlib.h>
#include <wayland-client.h>
#include "fake-input-client-protocol.h"

/*
 * Axis units per wheel notch for org_kde_kwin_fake_input_axis. Calibrated
 * on KDE Plasma 6.8.4 with a Tk XWayland text view and a GTK3 native
 * Wayland scrolled view: 10 axis units produced one wheel notch (one X11
 * wheel button event / Wayland scroll delta 1.0), 30 produced three and
 * 120 produced twelve.
 */
#define AXIS_UNITS_PER_NOTCH 10.0

static struct wl_display *wdisplay;
static struct wl_registry *registry;
static struct org_kde_kwin_fake_input *fake_input;
static volatile sig_atomic_t interrupted = 0;

static void on_signal(int sig) {
    (void)sig;
    interrupted = 1;
}

static int parse_double(const char *text, double *out) {
    char *end = NULL;
    errno = 0;
    double value = strtod(text, &end);
    if (end == text || *end != '\0' || errno != 0 || !isfinite(value)) {
        return 0;
    }
    *out = value;
    return 1;
}

static int parse_nonneg_int(const char *text, int *out) {
    char *end = NULL;
    errno = 0;
    long value = strtol(text, &end, 10);
    if (end == text || *end != '\0' || errno != 0 || value < 0 ||
        value > 600000) {
        return 0;
    }
    *out = (int)value;
    return 1;
}

static void registry_global(void *data, struct wl_registry *reg, uint32_t name,
                            const char *interface, uint32_t version) {
    (void)data;
    if (strcmp(interface, org_kde_kwin_fake_input_interface.name) == 0) {
        uint32_t v = version < 6 ? version : 6;
        fake_input = wl_registry_bind(reg, name, &org_kde_kwin_fake_input_interface, v);
    }
}
static void registry_global_remove(void *data, struct wl_registry *reg, uint32_t name) {
    (void)data; (void)reg; (void)name;
}
static const struct wl_registry_listener reg_listener = {
    registry_global, registry_global_remove
};

static int connect_wayland(void) {
    wdisplay = wl_display_connect(NULL);
    if (!wdisplay) { fprintf(stderr, "kwinpointer: no WAYLAND_DISPLAY\n"); return 1; }
    registry = wl_display_get_registry(wdisplay);
    wl_registry_add_listener(registry, &reg_listener, NULL);
    wl_display_roundtrip(wdisplay);
    if (!fake_input) {
        fprintf(stderr, "kwinpointer: org_kde_kwin_fake_input not available\n");
        return 1;
    }
    org_kde_kwin_fake_input_authenticate(fake_input, "computer-use-skill", "agent GUI action");
    wl_display_roundtrip(wdisplay);
    return 0;
}

static int flush_display(void) {
    if (wl_display_flush(wdisplay) < 0 && errno != EAGAIN) {
        return -1;
    }
    return 0;
}

static int move_abs(double x, double y) {
    org_kde_kwin_fake_input_pointer_motion_absolute(
        fake_input, wl_fixed_from_double(x), wl_fixed_from_double(y));
    return flush_display();
}

static int virtual_session_active(void) {
    const char *marker = getenv("COMPUTER_USE_VIRTUAL_SESSION");
    return marker != NULL && marker[0] != '\0';
}

/*
 * Establish pointer focus in the action connection before sending button or
 * axis events. In a headless virtual KWin session there may be no other
 * pointer device, so disconnecting the previous kwinpointer process removes
 * the seat pointer capability and makes XWayland release its wl_pointer.
 * Re-adding the capability and sending a zero-delta motion lets the focused
 * client bind a new wl_pointer; the short settle matches drag's pre-press
 * delay so button/axis events are not dropped before that bind arrives.
 * Real-desktop actions keep their existing behavior and latency.
 */
static int prime_pointer_before_action(void) {
    if (!virtual_session_active()) return 0;
    org_kde_kwin_fake_input_pointer_motion(fake_input, 0, 0);
    if (flush_display() != 0) return 1;
    if (wl_display_roundtrip(wdisplay) < 0) return 1;
    usleep(30000);
    return 0;
}

static int axis_event(uint32_t axis, double value) {
    org_kde_kwin_fake_input_axis(
        fake_input, axis, wl_fixed_from_double(value));
    return flush_display();
}

static int query_pointer(double *x, double *y) {
    Display *d = XOpenDisplay(NULL);
    if (!d) return 0;
    Window root = DefaultRootWindow(d);
    Window r, c; int rx = 0, ry = 0, wx, wy; unsigned int m;
    int ok = XQueryPointer(d, root, &r, &c, &rx, &ry, &wx, &wy, &m);
    XCloseDisplay(d);
    if (!ok) return 0;
    *x = rx; *y = ry; return 1;
}

static void press_button(int button, int state) {
    org_kde_kwin_fake_input_button(fake_input, button, state);
    flush_display();
}

static int do_scroll(double vertical, double horizontal) {
    if (vertical != 0.0) {
        if (axis_event(0, vertical * AXIS_UNITS_PER_NOTCH) != 0) return 1;
    }
    if (horizontal != 0.0) {
        if (axis_event(1, horizontal * AXIS_UNITS_PER_NOTCH) != 0) return 1;
    }
    return wl_display_roundtrip(wdisplay) < 0 ? 1 : 0;
}

static int do_drag(double x1, double y1, double x2, double y2, int ms,
                   int ready) {
    int rc = 0;
    int pressed = 0;
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    if (move_abs(x1, y1) != 0 || wl_display_roundtrip(wdisplay) < 0) {
        return 1;
    }
    usleep(30000);
    if (interrupted) return 130;
    press_button(272, 1);
    pressed = 1;
    if (wl_display_roundtrip(wdisplay) < 0) {
        rc = 1;
        goto cleanup;
    }
    int steps = 1;
    if (ms > 0) {
        steps = (ms + 15) / 16;
        if (steps < 2) steps = 2;
        if (steps > 250) steps = 250;
    }
    if (ready) {
        printf("ready\n");
        fflush(stdout);
    }
    for (int i = 1; i <= steps; i++) {
        if (interrupted) {
            rc = 130;
            goto cleanup;
        }
        double t = (double)i / (double)steps;
        double e = t * t * (3.0 - 2.0 * t);
        if (move_abs(x1 + (x2 - x1) * e, y1 + (y2 - y1) * e) != 0) {
            rc = 1;
            goto cleanup;
        }
        if (ms > 0) usleep((useconds_t)(ms * 1000 / steps));
    }
    if (move_abs(x2, y2) != 0) {
        rc = 1;
        goto cleanup;
    }
    if (wl_display_roundtrip(wdisplay) < 0) {
        rc = 1;
        goto cleanup;
    }
    usleep(30000);
cleanup:
    if (pressed) {
        press_button(272, 0);
        if (wl_display_roundtrip(wdisplay) < 0 && rc == 0) rc = 1;
    }
    return rc;
}

static int do_move_path(double x1, double y1, double x2, double y2, int ms,
                        int ready) {
    int rc = 0;
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    if (move_abs(x1, y1) != 0 || wl_display_roundtrip(wdisplay) < 0) {
        return 1;
    }
    if (interrupted) return 130;
    if (ready) {
        printf("ready\n");
        fflush(stdout);
    }
    int steps = 1;
    if (ms > 0) {
        steps = (ms + 15) / 16;
        if (steps < 2) steps = 2;
        if (steps > 250) steps = 250;
    }
    for (int i = 1; i <= steps; i++) {
        if (interrupted) {
            rc = 130;
            goto cleanup;
        }
        double t = (double)i / (double)steps;
        double e = t * t * (3.0 - 2.0 * t);
        if (move_abs(x1 + (x2 - x1) * e, y1 + (y2 - y1) * e) != 0) {
            rc = 1;
            goto cleanup;
        }
        if (ms > 0) usleep((useconds_t)(ms * 1000 / steps));
    }
    if (move_abs(x2, y2) != 0) {
        rc = 1;
        goto cleanup;
    }
    if (wl_display_roundtrip(wdisplay) < 0) {
        rc = 1;
        goto cleanup;
    }
cleanup:
    return rc;
}

typedef struct {
    uint32_t *codes;
    int count;
} KeyCombo;

static void free_key_combos(KeyCombo *combos, int count) {
    if (!combos) return;
    for (int i = 0; i < count; i++) free(combos[i].codes);
    free(combos);
}

static int parse_combo_codes(const char *text, uint32_t **codes_out,
                             int *count_out) {
    if (!text || !*text) return 0;
    int count = 1;
    for (const char *p = text; *p; p++) {
        if (*p == '+') count++;
    }
    uint32_t *codes = calloc((size_t)count, sizeof(uint32_t));
    if (!codes) return 0;
    int index = 0;
    const char *p = text;
    while (1) {
        const char *start = p;
        while (*p && *p != '+') {
            if (*p < '0' || *p > '9') {
                free(codes);
                return 0;
            }
            p++;
        }
        if (p == start) {
            free(codes);
            return 0;
        }
        unsigned long value = 0;
        for (const char *q = start; q < p; q++) {
            value = value * 10 + (unsigned long)(*q - '0');
            if (value > 0x2ff) {
                free(codes);
                return 0;
            }
        }
        if (value == 0) {
            free(codes);
            return 0;
        }
        codes[index++] = (uint32_t)value;
        if (*p == '\0') break;
        p++;
    }
    *codes_out = codes;
    *count_out = index;
    return 1;
}

static int do_keys_send(KeyCombo *combos, int combo_count, int delay) {
    for (int i = 0; i < combo_count; i++) {
        KeyCombo *combo = &combos[i];
        for (int j = 0; j < combo->count; j++) {
            org_kde_kwin_fake_input_keyboard_key(
                fake_input, combo->codes[j], 1);
            if (flush_display() != 0 || wl_display_roundtrip(wdisplay) < 0) {
                return 1;
            }
        }
        for (int j = combo->count - 1; j >= 0; j--) {
            org_kde_kwin_fake_input_keyboard_key(
                fake_input, combo->codes[j], 0);
            if (flush_display() != 0 || wl_display_roundtrip(wdisplay) < 0) {
                return 1;
            }
        }
        if (delay > 0 && i + 1 < combo_count) {
            usleep((useconds_t)(delay * 1000));
        }
    }
    return 0;
}

static int do_keys(int argc, char **argv) {
    int delay = 0;
    int delay_set = 0;
    KeyCombo *combos = calloc((size_t)(argc > 0 ? argc : 1), sizeof(KeyCombo));
    if (!combos) {
        fprintf(stderr, "kwinpointer: bad arguments\n");
        return 2;
    }
    int combo_count = 0;
    int ok = 1;
    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--delay") == 0) {
            if (delay_set || i + 1 >= argc ||
                !parse_nonneg_int(argv[i + 1], &delay)) {
                ok = 0;
                break;
            }
            delay_set = 1;
            i++;
        } else {
            if (!parse_combo_codes(argv[i], &combos[combo_count].codes,
                                   &combos[combo_count].count)) {
                ok = 0;
                break;
            }
            combo_count++;
        }
    }
    if (!ok || combo_count == 0) {
        fprintf(stderr, "kwinpointer: bad arguments\n");
        free_key_combos(combos, combo_count);
        return 2;
    }
    if (connect_wayland() != 0) {
        free_key_combos(combos, combo_count);
        return 1;
    }
    int rc = do_keys_send(combos, combo_count, delay);
    free_key_combos(combos, combo_count);
    return rc;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr,
            "usage: kwinpointer pos | move X Y [ms] | click [button] | double [button] | down [button] | up [button]\n"
            "       kwinpointer scroll VERTICAL [HORIZONTAL]  (wheel notches, positive down/right)\n"
            "       kwinpointer drag X1 Y1 X2 Y2 [ms] [--ready]  (left-button drag)\n"
            "       kwinpointer move-path X1 Y1 X2 Y2 [ms] [--ready]  (smoothstep move)\n"
            "       kwinpointer keys [--delay MS] COMBO [COMBO ...]  (+-joined evdev key codes)\n");
        return 2;
    }
    if (strcmp(argv[1], "pos") == 0) {
        double x, y;
        if (!query_pointer(&x, &y)) return 1;
        printf("%.0f %.0f\n", x, y);
        return 0;
    }
    if (strcmp(argv[1], "scroll") == 0) {
        if (argc < 3 || argc > 4) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        double vertical = 0.0, horizontal = 0.0;
        if (!parse_double(argv[2], &vertical) ||
            (argc >= 4 && !parse_double(argv[3], &horizontal))) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        if (vertical == 0.0 && horizontal == 0.0) return 0;
        if (connect_wayland() != 0) return 1;
        if (prime_pointer_before_action() != 0) return 1;
        return do_scroll(vertical, horizontal) == 0 ? 0 : 1;
    }
    if (strcmp(argv[1], "drag") == 0) {
        if (argc < 6 || argc > 8) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        double x1, y1, x2, y2;
        int ms = 350;
        int ms_set = 0;
        int ready = 0;
        if (!parse_double(argv[2], &x1) || !parse_double(argv[3], &y1) ||
            !parse_double(argv[4], &x2) || !parse_double(argv[5], &y2)) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        for (int i = 6; i < argc; i++) {
            if (strcmp(argv[i], "--ready") == 0) {
                if (ready) {
                    fprintf(stderr, "kwinpointer: bad arguments\n");
                    return 2;
                }
                ready = 1;
            } else if (!ms_set && parse_nonneg_int(argv[i], &ms)) {
                ms_set = 1;
            } else {
                fprintf(stderr, "kwinpointer: bad arguments\n");
                return 2;
            }
        }
        if (connect_wayland() != 0) return 1;
        return do_drag(x1, y1, x2, y2, ms, ready);
    }
    if (strcmp(argv[1], "move-path") == 0) {
        if (argc < 6 || argc > 8) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        double x1, y1, x2, y2;
        int ms = 350;
        int ms_set = 0;
        int ready = 0;
        if (!parse_double(argv[2], &x1) || !parse_double(argv[3], &y1) ||
            !parse_double(argv[4], &x2) || !parse_double(argv[5], &y2)) {
            fprintf(stderr, "kwinpointer: bad arguments\n");
            return 2;
        }
        for (int i = 6; i < argc; i++) {
            if (strcmp(argv[i], "--ready") == 0) {
                if (ready) {
                    fprintf(stderr, "kwinpointer: bad arguments\n");
                    return 2;
                }
                ready = 1;
            } else if (!ms_set && parse_nonneg_int(argv[i], &ms)) {
                ms_set = 1;
            } else {
                fprintf(stderr, "kwinpointer: bad arguments\n");
                return 2;
            }
        }
        if (connect_wayland() != 0) return 1;
        return do_move_path(x1, y1, x2, y2, ms, ready);
    }
    if (strcmp(argv[1], "keys") == 0) {
        return do_keys(argc - 2, argv + 2);
    }
    if (connect_wayland() != 0) return 1;

    if (strcmp(argv[1], "move") == 0 && argc >= 4) {
        double tx = atof(argv[2]), ty = atof(argv[3]);
        int ms = argc >= 5 ? atoi(argv[4]) : 160;
        double sx = tx, sy = ty;
        query_pointer(&sx, &sy);
        if (ms <= 0) {
            move_abs(tx, ty);
            wl_display_roundtrip(wdisplay);
        } else {
            int steps = 10;
            for (int i = 1; i <= steps; i++) {
                double t = (double)i / steps;
                double e = 1.0 - (1.0 - t) * (1.0 - t);
                move_abs(sx + (tx - sx) * e, sy + (ty - sy) * e);
                usleep((useconds_t)(ms * 1000 / steps));
            }
            wl_display_roundtrip(wdisplay);
        }
    } else if ((strcmp(argv[1], "click") == 0) || (strcmp(argv[1], "double") == 0)) {
        if (prime_pointer_before_action() != 0) return 1;
        int button = argc >= 3 ? atoi(argv[2]) : 272;
        int count = strcmp(argv[1], "double") == 0 ? 2 : 1;
        for (int i = 0; i < count; i++) {
            press_button(button, 1);
            wl_display_roundtrip(wdisplay);
            usleep(60000);
            press_button(button, 0);
            wl_display_roundtrip(wdisplay);
            usleep(90000);
        }
    } else if (strcmp(argv[1], "down") == 0) {
        if (prime_pointer_before_action() != 0) return 1;
        press_button(argc >= 3 ? atoi(argv[2]) : 272, 1);
        wl_display_roundtrip(wdisplay);
    } else if (strcmp(argv[1], "up") == 0) {
        if (prime_pointer_before_action() != 0) return 1;
        press_button(argc >= 3 ? atoi(argv[2]) : 272, 0);
        wl_display_roundtrip(wdisplay);
    } else {
        fprintf(stderr, "kwinpointer: bad arguments\n");
        return 2;
    }
    wl_display_roundtrip(wdisplay);
    return 0;
}
