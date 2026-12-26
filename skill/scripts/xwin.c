/* xwin: small X11/Xwayland helper for listing windows and sending direct
 * window-targeted input events. Compile with:
 *   cc -O2 -o xwin xwin.c -lXtst -lX11
 *
 * Modes:
 *   xwin list
 *   xwin info WIN
 *   xwin active
 *   xwin hittest X Y
 *   xwin activate WIN
 *   xwin click WIN X Y [button=1] [count=1]
 *   xwin type WIN TEXT
 *   xwin key WIN KEYSYM
 *   xwin selectall WIN
 *   xwin altkey WIN KEYSYM
 *
 * WIN accepts decimal or hex (0x...) window ids. click/type coordinates are
 * window-local; the helper translates them to root coordinates for events.
 * type supports ASCII lower/upper letters, digits, slash, backslash, colon,
 * minus, underscore, period and space.
 * hittest finds the topmost visible X11 InputOutput window at root X,Y while
 * filtering tiny helper windows and xwaylandvideobridge/recording bridge.
 */
#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <X11/keysym.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>

static void get_wmclass(Display *d, Window w, char *buf, size_t sz) {
    buf[0] = '\0';
    XClassHint ch;
    ch.res_name = NULL;
    ch.res_class = NULL;
    if (XGetClassHint(d, w, &ch)) {
        snprintf(buf, sz, "%s/%s",
                 ch.res_name ? ch.res_name : "",
                 ch.res_class ? ch.res_class : "");
        if (ch.res_name) XFree(ch.res_name);
        if (ch.res_class) XFree(ch.res_class);
    }
}

static void lower_copy(char *dst, const char *src, size_t sz) {
    size_t i = 0;
    for (; src && src[i] && i + 1 < sz; i++) {
        char c = src[i];
        if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
        dst[i] = c;
    }
    dst[i] = '\0';
}

static int window_ignored(Display *d, Window w) {
    char *name = NULL;
    char cls[256], lname[512], lcls[512];
    XFetchName(d, w, &name);
    get_wmclass(d, w, cls, sizeof(cls));
    lower_copy(lname, name ? name : "", sizeof(lname));
    lower_copy(lcls, cls, sizeof(lcls));
    if (name) XFree(name);
    if (strstr(lname, "xwaylandvideobridge") ||
        strstr(lcls, "xwaylandvideobridge") ||
        strstr(lname, "wayland to x recording bridge") ||
        strstr(lcls, "wayland to x recording bridge"))
        return 1;
    return 0;
}

static void walk(Display *d, Window w) {
    Window root, parent, *children;
    unsigned int n;
    if (XQueryTree(d, w, &root, &parent, &children, &n)) {
        for (unsigned i = 0; i < n; i++) {
            XWindowAttributes a;
            if (XGetWindowAttributes(d, children[i], &a)) {
                if (a.map_state == IsViewable) {
                    char *name = NULL;
                    char cls[256];
                    XFetchName(d, children[i], &name);
                    get_wmclass(d, children[i], cls, sizeof(cls));
                    printf("0x%lx class=%d geom=%d,%d %dx%d name=%s wmclass=%s\n",
                           children[i], a.class, a.x, a.y, a.width, a.height,
                           name ? name : "", cls);
                    if (name) XFree(name);
                }
            }
            walk(d, children[i]);
        }
        if (children) XFree(children);
    }
}

static int cmd_info(Display *d, Window root, Window w) {
    XWindowAttributes a;
    if (!XGetWindowAttributes(d, w, &a)) {
        fprintf(stderr, "bad window 0x%lx\n", w);
        return 1;
    }
    int rx = 0, ry = 0;
    Window child = None;
    XTranslateCoordinates(d, w, root, 0, 0, &rx, &ry, &child);
    char *name = NULL;
    char cls[256];
    XFetchName(d, w, &name);
    get_wmclass(d, w, cls, sizeof(cls));
    printf("0x%lx geom=%dx%d root=%d,%d name=%s wmclass=%s\n",
           w, a.width, a.height, rx, ry, name ? name : "", cls);
    if (name) XFree(name);
    return 0;
}

static int cmd_activate(Display *d, Window root, Window w) {
    XRaiseWindow(d, w);
    XEvent ev;
    memset(&ev, 0, sizeof(ev));
    ev.xclient.type = ClientMessage;
    ev.xclient.window = w;
    ev.xclient.message_type = XInternAtom(d, "_NET_ACTIVE_WINDOW", False);
    ev.xclient.format = 32;
    ev.xclient.data.l[0] = 1;
    ev.xclient.data.l[1] = CurrentTime;
    ev.xclient.data.l[2] = 0;
    XSendEvent(d, root, False,
               SubstructureRedirectMask | SubstructureNotifyMask, &ev);
    XSetInputFocus(d, w, RevertToParent, CurrentTime);
    XSync(d, False);
    usleep(300000);
    Window active = 0;
    Atom a = XInternAtom(d, "_NET_ACTIVE_WINDOW", False);
    Atom t;
    int f;
    unsigned long n, b;
    unsigned char *p = NULL;
    if (XGetWindowProperty(d, root, a, 0, 1, False, XA_WINDOW,
                           &t, &f, &n, &b, &p) == Success && p) {
        active = *(Window *)p;
        XFree(p);
    }
    printf("requested 0x%lx active 0x%lx\n", w, active);
    return 0;
}

static unsigned int button_state_mask(int button) {
    if (button == 2) return Button2Mask;
    if (button == 3) return Button3Mask;
    if (button == 4) return Button4Mask;
    if (button == 5) return Button5Mask;
    return Button1Mask;
}

static void find_child_at(Display *d, Window root, Window w, int X, int Y,
                          Window *found, int *fx, int *fy) {
    if (*found) return;
    Window rr, parent, *children = NULL;
    unsigned int n = 0;
    if (!XQueryTree(d, w, &rr, &parent, &children, &n)) return;
    for (int i = (int)n - 1; i >= 0 && !*found; i--) {
        Window c = children[i];
        XWindowAttributes a;
        if (!XGetWindowAttributes(d, c, &a)) continue;
        if (a.map_state != IsViewable) continue;
        int rx = 0, ry = 0;
        Window child = None;
        if (!XTranslateCoordinates(d, c, root, 0, 0, &rx, &ry, &child))
            continue;
        if (X < rx || Y < ry || X >= rx + a.width || Y >= ry + a.height)
            continue;
        find_child_at(d, root, c, X, Y, found, fx, fy);
        if (*found) break;
        if (a.class == InputOutput && a.width >= 2 && a.height >= 2) {
            *found = c;
            *fx = X - rx;
            *fy = Y - ry;
            break;
        }
    }
    if (children) XFree(children);
}

static int cmd_click(Display *d, Window root, Window w, int x, int y,
                     int button, int count) {
    if (button < 1 || button > 5) button = 1;
    if (count < 1) count = 1;
    if (count > 10) count = 10;
    int rx = 0, ry = 0;
    Window child = None;
    XTranslateCoordinates(d, w, root, 0, 0, &rx, &ry, &child);
    int root_x = rx + x;
    int root_y = ry + y;
    Window target = None;
    int tx = x, ty = y;
    find_child_at(d, root, w, root_x, root_y, &target, &tx, &ty);
    if (target == None) {
        target = w;
        tx = x;
        ty = y;
    } else {
        int trx = 0, try_ = 0;
        Window tc = None;
        XTranslateCoordinates(d, target, root, 0, 0, &trx, &try_, &tc);
        tx = root_x - trx;
        ty = root_y - try_;
    }
    for (int i = 0; i < count; i++) {
        XEvent ev;
        memset(&ev, 0, sizeof(ev));
        ev.xbutton.type = ButtonPress;
        ev.xbutton.display = d;
        ev.xbutton.window = target;
        ev.xbutton.root = root;
        ev.xbutton.subwindow = None;
        ev.xbutton.time = CurrentTime;
        ev.xbutton.x = tx;
        ev.xbutton.y = ty;
        ev.xbutton.x_root = root_x;
        ev.xbutton.y_root = root_y;
        ev.xbutton.state = 0;
        ev.xbutton.button = (unsigned int)button;
        ev.xbutton.same_screen = True;
        XSendEvent(d, target, False, 0, &ev);
        XSync(d, False);
        usleep(80000);
        ev.xbutton.type = ButtonRelease;
        ev.xbutton.state = button_state_mask(button);
        XSendEvent(d, target, False, 0, &ev);
        XSync(d, False);
        if (i + 1 < count)
            usleep(80000);
        else
            usleep(300000);
    }
    if (button == 1 && count == 1)
        printf("clickwin 0x%lx %d %d root %d %d\n", w, x, y, root_x, root_y);
    else
        printf("clickwin 0x%lx %d %d root %d %d button %d count %d\n",
               w, x, y, root_x, root_y, button, count);
    return 0;
}

static void hittest_walk(Display *d, Window root, Window w, int X, int Y,
                         Window *found) {
    if (*found) return;
    Window rr, parent, *children = NULL;
    unsigned int n = 0;
    if (!XQueryTree(d, w, &rr, &parent, &children, &n)) return;
    for (int i = (int)n - 1; i >= 0 && !*found; i--) {
        Window c = children[i];
        XWindowAttributes a;
        if (!XGetWindowAttributes(d, c, &a)) continue;
        if (a.map_state != IsViewable) continue;
        int rx = 0, ry = 0;
        Window child = None;
        if (!XTranslateCoordinates(d, c, root, 0, 0, &rx, &ry, &child))
            continue;
        if (X < rx || Y < ry || X >= rx + a.width || Y >= ry + a.height)
            continue;
        hittest_walk(d, root, c, X, Y, found);
        if (*found) break;
        if (a.class == InputOutput && a.width >= 10 && a.height >= 10 &&
            !window_ignored(d, c)) {
            *found = c;
            break;
        }
    }
    if (children) XFree(children);
}

static int cmd_hittest(Display *d, Window root, int X, int Y) {
    Window found = None;
    hittest_walk(d, root, root, X, Y, &found);
    if (!found) {
        printf("none\n");
        return 0;
    }
    XWindowAttributes a;
    if (!XGetWindowAttributes(d, found, &a)) {
        printf("none\n");
        return 0;
    }
    int rx = 0, ry = 0;
    Window child = None;
    XTranslateCoordinates(d, found, root, 0, 0, &rx, &ry, &child);
    char *name = NULL;
    char cls[256];
    XFetchName(d, found, &name);
    get_wmclass(d, found, cls, sizeof(cls));
    printf("0x%lx root=%d,%d local=%d,%d geom=%dx%d name=%s wmclass=%s\n",
           found, rx, ry, X - rx, Y - ry, a.width, a.height,
           name ? name : "", cls);
    if (name) XFree(name);
    return 0;
}

static Window get_active_window(Display *d, Window root) {
    Atom a = XInternAtom(d, "_NET_ACTIVE_WINDOW", False);
    Atom t = None;
    int f = 0;
    unsigned long n = 0, b = 0;
    unsigned char *p = NULL;
    Window active = None;
    if (XGetWindowProperty(d, root, a, 0, 1, False, XA_WINDOW,
                           &t, &f, &n, &b, &p) == Success && p) {
        active = *(Window *)p;
        XFree(p);
    }
    return active;
}

static int cmd_active(Display *d, Window root) {
    Window w = get_active_window(d, root);
    if (!w) {
        printf("none\n");
        return 0;
    }
    XWindowAttributes a;
    if (!XGetWindowAttributes(d, w, &a) || a.map_state != IsViewable ||
        a.class != InputOutput || a.width <= 10 || a.height <= 10 ||
        window_ignored(d, w)) {
        printf("none\n");
        return 0;
    }
    printf("0x%lx\n", w);
    return 0;
}

static int parse_int_arg(const char *s, const char *prefix) {
    if (prefix && strncmp(s, prefix, strlen(prefix)) == 0)
        s += strlen(prefix);
    return atoi(s);
}

static void send_key(Display *d, Window root, Window w, KeyCode kc,
                     unsigned int state) {
    XEvent ev;
    memset(&ev, 0, sizeof(ev));
    ev.xkey.type = KeyPress;
    ev.xkey.display = d;
    ev.xkey.window = w;
    ev.xkey.root = root;
    ev.xkey.subwindow = None;
    ev.xkey.time = CurrentTime;
    ev.xkey.x = 1;
    ev.xkey.y = 1;
    ev.xkey.x_root = 1;
    ev.xkey.y_root = 1;
    ev.xkey.state = state;
    ev.xkey.keycode = kc;
    ev.xkey.same_screen = True;
    XSendEvent(d, w, True, KeyPressMask, &ev);
    XSync(d, False);
    usleep(80000);
    ev.xkey.type = KeyRelease;
    XSendEvent(d, w, True, KeyReleaseMask, &ev);
    XSync(d, False);
    usleep(300000);
}

static int cmd_key(Display *d, Window root, Window w, const char *sym,
                   int alt) {
    KeySym ks = XStringToKeysym(sym);
    if (ks == NoSymbol) {
        fprintf(stderr, "unknown keysym: %s\n", sym);
        return 1;
    }
    KeyCode kc = XKeysymToKeycode(d, ks);
    if (!kc) {
        fprintf(stderr, "no keycode for keysym: %s\n", sym);
        return 1;
    }
    send_key(d, root, w, kc, alt ? Mod1Mask : 0);
    if (alt)
        printf("altkeywin 0x%lx %s code %u\n", w, sym, kc);
    else
        printf("keywin 0x%lx %s code %u\n", w, sym, kc);
    return 0;
}

static int cmd_selectall(Display *d, Window root, Window w) {
    KeyCode lctrl = XKeysymToKeycode(d, XStringToKeysym("Control_L"));
    KeyCode a = XKeysymToKeycode(d, XStringToKeysym("a"));
    XTestFakeKeyEvent(d, lctrl, True, 0);
    XSync(d, False);
    usleep(30000);
    XEvent ev;
    memset(&ev, 0, sizeof(ev));
    ev.xkey.type = KeyPress;
    ev.xkey.display = d;
    ev.xkey.window = w;
    ev.xkey.root = root;
    ev.xkey.time = CurrentTime;
    ev.xkey.keycode = a;
    ev.xkey.state = ControlMask;
    ev.xkey.same_screen = True;
    XSendEvent(d, w, True, KeyPressMask, &ev);
    XSync(d, False);
    usleep(30000);
    ev.xkey.type = KeyRelease;
    XSendEvent(d, w, True, KeyReleaseMask, &ev);
    XSync(d, False);
    usleep(30000);
    XTestFakeKeyEvent(d, lctrl, False, 0);
    XSync(d, False);
    usleep(30000);
    printf("selectall 0x%lx\n", w);
    return 0;
}

static int cmd_type(Display *d, Window root, Window w, const char *s) {
    KeyCode shiftkc = XKeysymToKeycode(d, XStringToKeysym("Shift_L"));
    for (const char *p = s; *p; p++) {
        char name[16];
        int shift = 0;
        if (*p == '/') strcpy(name, "slash");
        else if (*p == '-') strcpy(name, "minus");
        else if (*p == '.') strcpy(name, "period");
        else if (*p == ' ') strcpy(name, "space");
        else if (*p == ':') { strcpy(name, "semicolon"); shift = 1; }
        else if (*p == '\\') strcpy(name, "backslash");
        else if (*p == '_') { strcpy(name, "minus"); shift = 1; }
        else if (*p >= 'A' && *p <= 'Z') {
            name[0] = *p - 'A' + 'a';
            name[1] = 0;
            shift = 1;
        } else {
            name[0] = *p;
            name[1] = 0;
        }
        KeySym ks = XStringToKeysym(name);
        KeyCode kc = XKeysymToKeycode(d, ks);
        if (!kc) continue;
        if (shift) {
            XTestFakeKeyEvent(d, shiftkc, True, 0);
            XSync(d, False);
            usleep(20000);
        }
        XEvent ev;
        memset(&ev, 0, sizeof(ev));
        ev.xkey.type = KeyPress;
        ev.xkey.display = d;
        ev.xkey.window = w;
        ev.xkey.root = root;
        ev.xkey.subwindow = None;
        ev.xkey.time = CurrentTime;
        ev.xkey.x = 1;
        ev.xkey.y = 1;
        ev.xkey.x_root = 1;
        ev.xkey.y_root = 1;
        ev.xkey.state = shift ? ShiftMask : 0;
        ev.xkey.keycode = kc;
        ev.xkey.same_screen = True;
        XSendEvent(d, w, True, KeyPressMask, &ev);
        XSync(d, False);
        usleep(30000);
        ev.xkey.type = KeyRelease;
        XSendEvent(d, w, True, KeyReleaseMask, &ev);
        XSync(d, False);
        usleep(30000);
        if (shift) {
            XTestFakeKeyEvent(d, shiftkc, False, 0);
            XSync(d, False);
            usleep(20000);
        }
    }
    printf("typed %s\n", s);
    return 0;
}

static void usage(const char *prog) {
    fprintf(stderr,
            "usage: %s list | info WIN | active | hittest X Y | activate WIN | "
            "click WIN X Y [button=1] [count=1] | "
            "type WIN TEXT | key WIN KEYSYM | selectall WIN | "
            "altkey WIN KEYSYM\n",
            prog);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        usage(argv[0]);
        return 2;
    }
    Display *d = XOpenDisplay(NULL);
    if (!d) {
        fprintf(stderr, "no display\n");
        return 1;
    }
    Window root = DefaultRootWindow(d);
    int rc;
    const char *cmd = argv[1];
    if (strcmp(cmd, "list") == 0) {
        walk(d, root);
        rc = 0;
    } else if (strcmp(cmd, "info") == 0 && argc >= 3) {
        rc = cmd_info(d, root, strtoul(argv[2], NULL, 0));
    } else if (strcmp(cmd, "active") == 0) {
        rc = cmd_active(d, root);
    } else if (strcmp(cmd, "hittest") == 0 && argc >= 4) {
        rc = cmd_hittest(d, root, atoi(argv[2]), atoi(argv[3]));
    } else if (strcmp(cmd, "activate") == 0 && argc >= 3) {
        rc = cmd_activate(d, root, strtoul(argv[2], NULL, 0));
    } else if (strcmp(cmd, "click") == 0 && argc >= 5) {
        int button = argc >= 6 ? parse_int_arg(argv[5], "button=") : 1;
        int count = argc >= 7 ? parse_int_arg(argv[6], "count=") : 1;
        rc = cmd_click(d, root, strtoul(argv[2], NULL, 0),
                       atoi(argv[3]), atoi(argv[4]), button, count);
    } else if (strcmp(cmd, "type") == 0 && argc >= 4) {
        rc = cmd_type(d, root, strtoul(argv[2], NULL, 0), argv[3]);
    } else if (strcmp(cmd, "key") == 0 && argc >= 4) {
        rc = cmd_key(d, root, strtoul(argv[2], NULL, 0), argv[3], 0);
    } else if (strcmp(cmd, "selectall") == 0 && argc >= 3) {
        rc = cmd_selectall(d, root, strtoul(argv[2], NULL, 0));
    } else if (strcmp(cmd, "altkey") == 0 && argc >= 4) {
        rc = cmd_key(d, root, strtoul(argv[2], NULL, 0), argv[3], 1);
    } else {
        usage(argv[0]);
        XCloseDisplay(d);
        return 2;
    }
    XCloseDisplay(d);
    return rc;
}
