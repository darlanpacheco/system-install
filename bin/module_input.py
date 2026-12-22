"""Game controllers (evdev): finds the pads, reads their buttons and sticks and turns them into actions
("up", "confirm", "page_down"...). `module_ui.Canvas.key()` uses it to turn them into keys, so every program that
draws through `ui` answers to a controller. Needs read access to /dev/input (the `input` group)."""

import fcntl
import os
import struct
from pathlib import Path

INPUT_EVENT = struct.Struct("llHHi")
ABSINFO = struct.Struct("6i")
EV_KEY, EV_ABS = 0x01, 0x03

ABS_X, ABS_Y, ABS_Z, ABS_RZ = 0x00, 0x01, 0x02, 0x05
ABS_HAT0X, ABS_HAT0Y = 0x10, 0x11

BTN_JOYSTICK = 0x120
BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2 = 0x136, 0x137, 0x138, 0x139
BTN_SELECT, BTN_START, BTN_MODE = 0x13A, 0x13B, 0x13C
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223
DPAD_BUTTONS = {BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT}

STANDARD_MAPPING = {
    "confirm": [BTN_SOUTH],
    "back": [BTN_EAST],
    "close": [BTN_NORTH, BTN_WEST],
    "prev_sub": [BTN_TL],
    "next_sub": [BTN_TR],
    "page_up": [BTN_TL2],
    "page_down": [BTN_TR2],
    "select": [BTN_SELECT],
    "start": [BTN_START],
    "home": [BTN_MODE],
}

GENERIC_MAPPING = {
    "confirm": [BTN_JOYSTICK + 2],
    "back": [BTN_JOYSTICK + 1],
    "close": [BTN_JOYSTICK + 0, BTN_JOYSTICK + 3],
    "prev_sub": [BTN_JOYSTICK + 6],
    "next_sub": [BTN_JOYSTICK + 7],
    "page_up": [BTN_JOYSTICK + 4],
    "page_down": [BTN_JOYSTICK + 5],
    "select": [BTN_JOYSTICK + 8],
    "start": [BTN_JOYSTICK + 9],
}


REPEAT_DELAY = 0.35
REPEAT_RATE = 0.075
COMBO_HOLD = 1.0
SCAN_INTERVAL = 2.0


def eviocgabs(axis):
    return (2 << 30) | (ABSINFO.size << 16) | (ord("E") << 8) | (0x40 + axis)


def parse_bitmap(text):
    mask = 0
    for i, word in enumerate(reversed(text.split())):
        mask |= int(word, 16) << (64 * i)
    return mask


def find_controllers():
    try:
        text = Path("/proc/bus/input/devices").read_text()
    except OSError:
        return
    for block in text.split("\n\n"):
        name, ident, handlers, keys = "", "", "", 0
        for line in block.splitlines():
            tag, _, rest = line.partition(": ")
            if tag == "I":
                ids = dict(part.split("=", 1) for part in rest.split() if "=" in part)
                ident = f"{ids.get('Vendor', '0000')}:{ids.get('Product', '0000')}"
            elif tag == "N":
                name = rest.partition("=")[2].strip().strip('"').strip()
            elif tag == "H":
                handlers = rest.partition("=")[2]
            elif tag == "B" and rest.startswith("KEY="):
                try:
                    keys = parse_bitmap(rest[4:])
                except ValueError:
                    keys = 0
        event = next((h for h in handlers.split() if h.startswith("event")), None)
        buttons = (keys >> BTN_JOYSTICK) & 0xFFFFFFFF
        if event is None or not buttons:
            continue
        kind = "gamepad" if keys >> BTN_SOUTH & 1 else "joystick"
        yield f"/dev/input/{event}", name or "Controller", ident, kind


class Pad:
    def __init__(self, path, name, ident, kind, mapping):
        self.path, self.name, self.ident, self.kind = path, name, ident, kind
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.mapping = {}
        self.set_mapping(mapping)
        self.ranges = {}
        for axis in (ABS_X, ABS_Y, ABS_Z, ABS_RZ, ABS_HAT0X, ABS_HAT0Y):
            try:
                info = fcntl.ioctl(self.fd, eviocgabs(axis), bytes(ABSINFO.size))
            except OSError:
                continue
            _, lo, hi, *_ = ABSINFO.unpack(info)
            if hi > lo:
                self.ranges[axis] = (lo, hi)
        self.axes = {}
        self.dpad = set()
        self.held = set()
        self.dir = (0, 0)
        self.combo_since = None
        self.combo_fired = False

    def set_mapping(self, mapping):
        self.mapping = {code: action for action, codes in mapping.items() for code in codes}

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def events(self):
        data = b""
        while True:
            try:
                chunk = os.read(self.fd, INPUT_EVENT.size * 64)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
        for offset in range(0, len(data) - INPUT_EVENT.size + 1, INPUT_EVENT.size):
            yield INPUT_EVENT.unpack_from(data, offset)[2:]

    def normalize(self, axis, value):
        lo, hi = self.ranges[axis]
        pos = (value - (lo + hi) / 2) / ((hi - lo) / 2)
        return -1 if pos < -0.5 else 1 if pos > 0.5 else 0

    def direction(self):
        def pick(neg, pos, hat, stick):
            if neg in self.dpad or pos in self.dpad:
                return -1 if neg in self.dpad else 1
            return self.axes.get(hat, 0) or self.axes.get(stick, 0)
        return (pick(BTN_DPAD_LEFT, BTN_DPAD_RIGHT, ABS_HAT0X, ABS_X),
                pick(BTN_DPAD_UP, BTN_DPAD_DOWN, ABS_HAT0Y, ABS_Y))

    def held_actions(self):
        return {self.mapping.get(code) for code in self.held}


class Gamepads:

    def __init__(self, config, save=None):
        """config: a dict holding the custom button maps; save(config) stores it (optional)."""
        self.config = config
        self.save = save
        self.pads = {}
        self.denied = set()
        self.next_scan = 0.0
        self.repeat = None
        self.notices = []

    def mapping_for(self, ident, kind):
        custom = self.config.get("controllers", {}).get(ident)
        if custom:
            return custom
        return STANDARD_MAPPING if kind == "gamepad" else GENERIC_MAPPING

    def save_mapping(self, ident, mapping):
        self.config.setdefault("controllers", {})[ident] = mapping
        if self.save:
            self.save(self.config)
        for pad in self.pads.values():
            if pad.ident == ident:
                pad.set_mapping(mapping)

    def fds(self):
        return [pad.fd for pad in self.pads.values()]

    def scan(self, now):
        if now < self.next_scan:
            return
        self.next_scan = now + SCAN_INTERVAL
        found = {}
        for path, name, ident, kind in find_controllers():
            found[path] = path
            if path in self.pads or path in self.denied:
                continue
            try:
                self.pads[path] = Pad(path, name, ident, kind, self.mapping_for(ident, kind))
                self.notices.append((f"Controller connected: {name}", "connect"))
            except PermissionError:
                self.denied.add(path)
                self.notices.append((f"No permission to read {name} ({path}); "
                                     "add yourself to the 'input' group", "error"))
            except OSError:
                pass
        for path in list(self.pads):
            if path not in found:
                self.drop(path)
        self.denied &= set(found)

    def drop(self, path):
        pad = self.pads.pop(path)
        pad.close()
        if self.repeat and self.repeat[0] is pad:
            self.repeat = None
        self.notices.append((f"Controller disconnected: {pad.name}", "disconnect"))

    def read(self, now):
        out = []
        for path, pad in list(self.pads.items()):
            try:
                events = list(pad.events())
            except OSError:
                self.drop(path)
                continue
            for etype, code, value in events:
                if etype == EV_KEY and code in DPAD_BUTTONS:
                    (pad.dpad.add if value else pad.dpad.discard)(code)
                    self.update_direction(pad, out, now)
                elif etype == EV_KEY:
                    if value == 1:
                        pad.held.add(code)
                        out.append((pad, code, pad.mapping.get(code)))
                    elif value == 0:
                        pad.held.discard(code)
                elif etype == EV_ABS and code in pad.ranges:
                    state = pad.normalize(code, value)
                    if code in (ABS_Z, ABS_RZ):
                        if pad.kind == "gamepad":
                            pressed = state > 0
                            if pressed and not pad.axes.get(code):
                                out.append((pad, None, "page_up" if code == ABS_Z else "page_down"))
                            pad.axes[code] = pressed
                    else:
                        pad.axes[code] = state
                        self.update_direction(pad, out, now)
        return out

    def update_direction(self, pad, out, now):
        old_h, old_v = pad.dir
        pad.dir = h, v = pad.direction()
        if v != old_v:
            if self.repeat and self.repeat[0] is pad:
                self.repeat = None
            if v:
                action = "up" if v < 0 else "down"
                out.append((pad, None, action))
                self.repeat = (pad, action, now + REPEAT_DELAY)
        if h != old_h and h:
            out.append((pad, None, "prev_tab" if h < 0 else "next_tab"))

    def tick(self, now):
        out = []
        if self.repeat and now >= self.repeat[2]:
            pad, action, _ = self.repeat
            out.append((pad, None, action))
            self.repeat = (pad, action, now + REPEAT_RATE)
        for pad in self.pads.values():
            if {"select", "start"} <= pad.held_actions():
                if pad.combo_since is None:
                    pad.combo_since = now
                elif not pad.combo_fired and now - pad.combo_since >= COMBO_HOLD:
                    pad.combo_fired = True
                    out.append((pad, None, "close_all"))
            else:
                pad.combo_since, pad.combo_fired = None, False
        return out

    def timeout(self, now, longest):
        deadlines = [self.next_scan]
        if self.repeat:
            deadlines.append(self.repeat[2])
        for pad in self.pads.values():
            if pad.combo_since is not None and not pad.combo_fired:
                deadlines.append(pad.combo_since + COMBO_HOLD)
        return max(0.0, min(longest, min(deadlines) - now))


KEYS = {  # action -> the key name `module_ui.Canvas.key()` returns for it
    "up": "up",
    "down": "down",
    "prev_tab": "left",
    "next_tab": "right",
    "confirm": "enter",
    "start": "enter",
    "back": "esc",
    "page_up": "pgup",
    "page_down": "pgdn",
}


def to_key(action):
    return KEYS.get(action)
