#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <X11/Xlib.h>
#include <wayland-client.h>
#include "fake-input-client-protocol.h"

static struct wl_display *wdisplay;
static struct wl_registry *registry;
static struct org_kde_kwin_fake_input *fake_input;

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

static void move_abs(double x, double y) {
    org_kde_kwin_fake_input_pointer_motion_absolute(
        fake_input, wl_fixed_from_double(x), wl_fixed_from_double(y));
    wl_display_flush(wdisplay);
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
    wl_display_flush(wdisplay);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr,
            "usage: kwinpointer pos | move X Y [ms] | click [button] | double [button] | down [button] | up [button]\n");
        return 2;
    }
    if (strcmp(argv[1], "pos") == 0) {
        double x, y;
        if (!query_pointer(&x, &y)) return 1;
        printf("%.0f %.0f\n", x, y);
        return 0;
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
        press_button(argc >= 3 ? atoi(argv[2]) : 272, 1);
        wl_display_roundtrip(wdisplay);
    } else if (strcmp(argv[1], "up") == 0) {
        press_button(argc >= 3 ? atoi(argv[2]) : 272, 0);
        wl_display_roundtrip(wdisplay);
    } else {
        fprintf(stderr, "kwinpointer: bad arguments\n");
        return 2;
    }
    wl_display_roundtrip(wdisplay);
    return 0;
}
