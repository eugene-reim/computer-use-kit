#!/usr/bin/env python3
"""Send keys or text through a short-lived /dev/uinput virtual keyboard.

Usage:
    python3 ukey.py COMBO
    python3 ukey.py type [--no-layout-switch] [--restore-layout]
                         [--delay SECONDS] TEXT

COMBO is one or more key names joined by '-' (for example 'enter',
'leftshift-tab', 'leftalt-o', 'leftmeta-leftalt-k'). Keys are pressed in the
given order and released in reverse order.

'type' sends literal US-ASCII text in one virtual keyboard session,
using Shift for uppercase letters and shifted punctuation. On KDE Plasma it
detects the active keyboard layout through org.kde.keyboard and switches to
the configured English (US) layout when needed. By default it leaves the US
layout active; pass --restore-layout to restore the previous layout in a
finally block. Use --no-layout-switch to refuse non-US layouts instead.
Non-ASCII characters are rejected. Requires write access to /dev/uinput.

The script creates the virtual keyboard, sends the keys, then destroys it.
In a virtual session (COMPUTER_USE_VIRTUAL_SESSION set after
ensure_session_env) keys are sent through `kwinpointer keys` instead of
/dev/uinput or the real keyboard-layout D-Bus service.
"""
import argparse
import contextlib
import fcntl
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

from session_env import ensure_session_env
from vsession_lib import MARKER

SCRIPT_DIR = Path(__file__).resolve().parent
KWINPOINTER = SCRIPT_DIR / "kwinpointer"

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
EV_SYN = 0
EV_KEY = 1
SYN_REPORT = 0

KEYCODES = {
    'esc': 1,
    '1': 2, '2': 3, '3': 4, '4': 5, '5': 6,
    '6': 7, '7': 8, '8': 9, '9': 10, '0': 11,
    'minus': 12, 'equal': 13, 'backspace': 14, 'tab': 15,
    'q': 16, 'w': 17, 'e': 18, 'r': 19, 't': 20, 'y': 21,
    'u': 22, 'i': 23, 'o': 24, 'p': 25,
    'leftbrace': 26, 'rightbrace': 27, 'enter': 28, 'leftctrl': 29,
    'a': 30, 's': 31, 'd': 32, 'f': 33, 'g': 34, 'h': 35,
    'j': 36, 'k': 37, 'l': 38, 'semicolon': 39, 'apostrophe': 40,
    'grave': 41, 'leftshift': 42, 'backslash': 43,
    'z': 44, 'x': 45, 'c': 46, 'v': 47, 'b': 48, 'n': 49, 'm': 50,
    'comma': 51, 'dot': 52, 'slash': 53, 'rightshift': 54,
    'kpasterisk': 55, 'leftalt': 56, 'space': 57, 'capslock': 58,
    'f1': 59, 'f2': 60, 'f3': 61, 'f4': 62, 'f5': 63,
    'f6': 64, 'f7': 65, 'f8': 66, 'f9': 67, 'f10': 68,
    'f11': 87, 'f12': 88,
    'rightctrl': 97, 'rightalt': 100,
    'home': 102, 'up': 103, 'pageup': 104, 'left': 105,
    'right': 106, 'end': 107, 'down': 108, 'pagedown': 109,
    'insert': 110, 'delete': 111,
    'leftmeta': 125, 'rightmeta': 126,
}

ALIASES = {
    'return': 'enter',
    'period': 'dot',
    'del': 'delete',
    'meta': 'leftmeta',
    'super': 'leftmeta',
    'win': 'leftmeta',
    'cmd': 'leftmeta',
    'control': 'leftctrl',
    'ctrl': 'leftctrl',
    'shift': 'leftshift',
    'alt': 'leftalt',
}

PLAIN_CHARS = {
    ' ': 'space',
    '\n': 'enter',
    '\t': 'tab',
    '-': 'minus',
    '=': 'equal',
    '[': 'leftbrace',
    ']': 'rightbrace',
    '\\': 'backslash',
    ';': 'semicolon',
    "'": 'apostrophe',
    '`': 'grave',
    ',': 'comma',
    '.': 'dot',
    '/': 'slash',
}
for _ch in 'abcdefghijklmnopqrstuvwxyz0123456789':
    PLAIN_CHARS[_ch] = _ch

SHIFT_CHARS = {
    '~': 'grave',
    '!': '1',
    '@': '2',
    '#': '3',
    '$': '4',
    '%': '5',
    '^': '6',
    '&': '7',
    '*': '8',
    '(': '9',
    ')': '0',
    '_': 'minus',
    '+': 'equal',
    '{': 'leftbrace',
    '}': 'rightbrace',
    '|': 'backslash',
    ':': 'semicolon',
    '"': 'apostrophe',
    '<': 'comma',
    '>': 'dot',
    '?': 'slash',
}


class UKeyError(Exception):
    pass


def using_virtual_session():
    return bool(os.environ.get(MARKER))


def resolve_combo(combo):
    if not combo:
        raise UKeyError('empty key combo')
    codes = []
    for raw in combo.split('-'):
        name = raw.strip().lower()
        if not name:
            raise UKeyError('empty key name in combo: %s' % combo)
        canon = ALIASES.get(name, name)
        if canon in KEYCODES:
            codes.append(KEYCODES[canon])
        elif len(canon) == 1 and 'a' <= canon <= 'z':
            codes.append(KEYCODES[canon])
        else:
            raise UKeyError('unknown key: %s' % raw)
    return codes


def text_to_combos(text):
    combos = []
    for ch in text:
        if ch in PLAIN_CHARS:
            keys = [PLAIN_CHARS[ch]]
        elif 'A' <= ch <= 'Z':
            keys = ['leftshift', ch.lower()]
        elif ch in SHIFT_CHARS:
            keys = ['leftshift', SHIFT_CHARS[ch]]
        else:
            raise UKeyError(
                'unsupported character %r; only US ASCII text is supported'
                % ch)
        combos.append([KEYCODES[k] for k in keys])
    return combos


class VirtualKeyboard:
    def __enter__(self):
        self.fd = os.open('/dev/uinput', os.O_WRONLY | os.O_NONBLOCK)
        for ev in (EV_KEY, EV_SYN):
            fcntl.ioctl(self.fd, UI_SET_EVBIT, ev)
        for code in set(KEYCODES.values()):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        name = b'opencode-ukey'
        # struct uinput_user_dev
        udev = struct.pack(
            '<80sHHHHI64i64i64i64i', name, 0x03, 0x1234, 0x5678, 1, 0,
            *([0] * 64), *([0] * 64), *([0] * 64), *([0] * 64))
        os.write(self.fd, udev)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.3)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)

    def emit(self, code, val):
        # struct input_event: timeval(q,q), type(H), code(H), value(i)
        os.write(self.fd, struct.pack('<qqHHi', 0, 0, EV_KEY, code, val))
        os.write(self.fd, struct.pack('<qqHHi', 0, 0, EV_SYN, SYN_REPORT, 0))

    def tap(self, codes, delay=0.03):
        for code in codes:
            self.emit(code, 1)
            time.sleep(0.01)
        time.sleep(max(0.0, delay))
        for code in reversed(codes):
            self.emit(code, 0)
            time.sleep(0.01)


def send_virtual_combos(combos, delay):
    if not combos:
        return
    delay_ms = max(0, int(round(delay * 1000)))
    argv = [str(KWINPOINTER), 'keys', '--delay', str(delay_ms)]
    argv.extend('+'.join(str(code) for code in combo) for combo in combos)
    try:
        res = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise UKeyError('kwinpointer keys failed: %s' % e)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or '').strip()
        if not msg:
            msg = 'exit %d' % res.returncode
        raise UKeyError('kwinpointer keys failed: %s' % msg)


def send_combos(combos, delay=0.03):
    if using_virtual_session():
        send_virtual_combos(combos, delay)
        return
    with VirtualKeyboard() as kb:
        for combo in combos:
            kb.tap(combo, delay)


def _busctl(*args):
    return subprocess.run(
        ['busctl', '--user', 'call', 'org.kde.keyboard', '/Layouts',
         'org.kde.KeyboardLayouts'] + list(args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        timeout=2)


def get_layout_info():
    try:
        res = _busctl('getLayout')
        if res.returncode != 0:
            return None
        m = re.search(r'(?:^|\s)u\s+(\d+)', res.stdout)
        if not m:
            return None
        active = int(m.group(1))
        res = _busctl('getLayoutsList')
        if res.returncode != 0:
            return None
        count_m = re.match(r'\s*a\(sss\)\s+(\d+)', res.stdout)
        quoted = re.findall(r'"((?:[^"\\]|\\.)*)"', res.stdout)
        if not count_m or not quoted or len(quoted) % 3 != 0:
            return None
        layouts = []
        for i in range(0, len(quoted), 3):
            short = quoted[i].replace('\\"', '"').replace('\\\\', '\\')
            name = quoted[i + 1].replace('\\"', '"').replace('\\\\', '\\')
            long_name = quoted[i + 2].replace('\\"', '"').replace('\\\\', '\\')
            layouts.append((short, name, long_name))
        if len(layouts) != int(count_m.group(1)):
            return None
        return active, layouts
    except (OSError, subprocess.SubprocessError):
        return None


def set_layout(index):
    try:
        res = _busctl('setLayout', 'u', str(int(index)))
    except (OSError, subprocess.SubprocessError) as e:
        raise UKeyError('cannot switch keyboard layout: %s' % e)
    if res.returncode != 0 or not res.stdout.strip().startswith('b true'):
        msg = res.stderr.strip() or res.stdout.strip() or 'no response'
        raise UKeyError('cannot switch keyboard layout: %s' % msg)
    return True


def find_us_layout(layouts):
    for i, item in enumerate(layouts):
        if item and str(item[0]).lower() == 'us':
            return i
    return None


@contextlib.contextmanager
def ensure_us_layout(switch_layout=True, restore_layout=False):
    info = {'short': 'unknown', 'switched': False, 'previous': None,
            'restored': False}
    layout_info = get_layout_info()
    if layout_info is None:
        print('ukey.py: warning: cannot detect KDE keyboard layout; '
              'assuming US keycodes', file=sys.stderr)
        yield info
        return
    active, layouts = layout_info
    if 0 <= active < len(layouts):
        short = layouts[active][0]
    else:
        short = '?'
    info['short'] = short
    if short.lower() == 'us':
        yield info
        return
    us_index = find_us_layout(layouts)
    if us_index is None:
        raise UKeyError(
            "active layout is '%s' and no English (US) layout is configured"
            % short)
    if not switch_layout:
        raise UKeyError(
            "active keyboard layout is '%s' (not US); switch to English (US) "
            'or omit --no-layout-switch' % short)
    set_layout(us_index)
    time.sleep(0.12)
    verify = get_layout_info()
    if verify is None or verify[0] != us_index:
        try:
            set_layout(active)
        except UKeyError:
            pass
        raise UKeyError('keyboard layout switch to US did not take effect')
    info['switched'] = True
    info['previous'] = short
    info['short'] = 'us'
    try:
        yield info
    finally:
        if restore_layout:
            try:
                current = get_layout_info()
                if current is None or current[0] == us_index:
                    set_layout(active)
                    info['restored'] = True
            except UKeyError as e:
                print('ukey.py: warning: could not restore keyboard layout: %s'
                      % e, file=sys.stderr)


def type_text(text, delay=0.03, switch_layout=True, restore_layout=False):
    combos = text_to_combos(text)
    if not combos:
        print('typed 0 chars')
        return
    if using_virtual_session():
        send_virtual_combos(combos, delay)
        print('typed %d chars layout=us restored=False' % len(text))
        return
    with ensure_us_layout(switch_layout=switch_layout,
                          restore_layout=restore_layout) as info:
        send_combos(combos, delay=delay)
    if info['switched']:
        print('typed %d chars layout=us switched-from=%s restored=%s'
              % (len(text), info['previous'], info['restored']))
    else:
        print('typed %d chars layout=%s restored=%s'
              % (len(text), info['short'], info['restored']))


def send_combo(combo):
    codes = resolve_combo(combo)
    if using_virtual_session():
        send_virtual_combos([codes], 0.05)
    else:
        with VirtualKeyboard() as kb:
            kb.tap(codes, delay=0.05)
    print('sent', combo, codes)


def main(argv=None):
    ensure_session_env()
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == 'type':
        ap = argparse.ArgumentParser(prog='ukey.py type')
        ap.add_argument('--no-layout-switch', action='store_true')
        ap.add_argument('--restore-layout', action='store_true')
        ap.add_argument('--delay', type=float, default=0.03)
        ap.add_argument('text')
        ns = ap.parse_args(argv[1:])
        try:
            type_text(ns.text, delay=max(0.0, ns.delay),
                      switch_layout=not ns.no_layout_switch,
                      restore_layout=ns.restore_layout)
        except UKeyError as e:
            print('ukey.py: %s' % e, file=sys.stderr)
            return 1
        return 0
    if len(argv) != 1:
        print('usage: ukey.py COMBO | ukey.py type [options] TEXT',
              file=sys.stderr)
        return 2
    try:
        send_combo(argv[0])
    except UKeyError as e:
        print('ukey.py: %s' % e, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
