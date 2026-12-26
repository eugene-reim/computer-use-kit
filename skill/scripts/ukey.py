#!/usr/bin/env python3
"""Send a key or key combo through a short-lived /dev/uinput virtual keyboard.

Usage:
    python3 ukey.py COMBO

COMBO is one or more key names joined by '-' (for example 'enter',
'leftshift-tab', 'leftalt-o', 'leftctrl-a'). Keys are pressed in the given
order and released in reverse order. Requires write access to /dev/uinput.
The script creates the virtual keyboard, sends the combo, then destroys it.
"""
import os, ctypes, fcntl, struct, time, sys

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
EV_SYN = 0; EV_KEY = 1; SYN_REPORT = 0
KEYS = {
 'leftshift':42,'esc':1,'tab':15,'enter':28,'space':57,'leftalt':56,'leftctrl':29,'backspace':14,
 'o':24,'a':30,'s':31,'d':32,'f':33,'g':34,'h':35,'j':36,'k':37,'l':38,'z':44,'x':45,'c':46,'v':47,'b':48,'n':49,'m':50,
 '1':2,'2':3,'3':4,'4':5,'5':6,'6':7,'7':8,'8':9,'9':10,'0':11,
}

if len(sys.argv) != 2:
    sys.exit('usage: ukey.py COMBO (keys joined by -, e.g. enter or leftshift-tab)')
combo = sys.argv[1]
parts = combo.split('-')
try:
    codes = [KEYS[p] for p in parts]
except KeyError as e:
    sys.exit('unknown key: %s' % e.args[0])

fd = os.open('/dev/uinput', os.O_WRONLY | os.O_NONBLOCK)
for ev in (EV_KEY, EV_SYN):
    fcntl.ioctl(fd, UI_SET_EVBIT, ev)
for code in set(KEYS.values()):
    fcntl.ioctl(fd, UI_SET_KEYBIT, code)
name = b'opencode-ukey'
# struct uinput_user_dev: name[80], input_id(bustype,vendor,product,version),
# ff_effects_max, absmax[64], absmin[64], absfuzz[64], absflat[64]
udev = struct.pack('<80sHHHHI64i64i64i64i', name, 0x03, 0x1234, 0x5678, 1, 0,
                   *([0]*64), *([0]*64), *([0]*64), *([0]*64))
os.write(fd, udev)
fcntl.ioctl(fd, UI_DEV_CREATE)
time.sleep(0.3)

def emit(code, val):
    # struct input_event: timeval(q,q), type(H), code(H), value(i)
    os.write(fd, struct.pack('<qqHHi', 0, 0, EV_KEY, code, val))
    os.write(fd, struct.pack('<qqHHi', 0, 0, EV_SYN, SYN_REPORT, 0))

try:
    for c in codes:
        emit(c, 1); time.sleep(0.05)
    for c in reversed(codes):
        emit(c, 0); time.sleep(0.05)
    time.sleep(0.3)
finally:
    fcntl.ioctl(fd, UI_DEV_DESTROY)
    os.close(fd)
print('sent', combo, codes)
