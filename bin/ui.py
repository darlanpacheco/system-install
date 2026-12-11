#!/usr/bin/env python3

# Shared UI library for the bin/ scripts (dtop, dmenu, dranger, deditor, dbar...).
# Any script that draws to the screen uses this instead of talking to curses directly.
#
# Minimal usage:
#
#     import ui
#
#     def main(c):                       # c is a ui.Canvas
#         while True:
#             c.clear()
#             c.box(0, 0, *c.size(), title="example")
#             c.put(1, 2, "hello", ui.style(ui.GREEN, ui.BOLD))
#             c.refresh()
#             if c.key() in ("q", "esc"):
#                 return
#
#     ui.run(main)
#
# Keys arrive already normalized (see Canvas.key). install.sh copies this file
# as /usr/bin/ui.py, next to the other commands.

import contextlib
import curses
import os
import sys
import time

# ---------- theme ----------
GREEN, YELLOW, RED, CYAN, BLUE, MAGENTA, GRAY, SELECTED, CURSORLINE = 1, 2, 3, 4, 5, 6, 7, 8, 9
ACCENT = CYAN  # default color for borders and highlights

BOLD = curses.A_BOLD
DIM = curses.A_DIM
REVERSE = curses.A_REVERSE
UNDERLINE = curses.A_UNDERLINE

BAR_FULL, BAR_EMPTY = "█", "░"
SPARK = " ▁▂▃▄▅▆▇█"
BORDER = ("┌", "┐", "└", "┘", "─", "│")

CTRL_RIGHT, CTRL_LEFT = 1001, 1002

_NAMED = {
    curses.KEY_UP: "up",
    curses.KEY_DOWN: "down",
    curses.KEY_LEFT: "left",
    curses.KEY_RIGHT: "right",
    curses.KEY_HOME: "home",
    curses.KEY_END: "end",
    curses.KEY_PPAGE: "pgup",
    curses.KEY_NPAGE: "pgdn",
    curses.KEY_DC: "delete",
    curses.KEY_BACKSPACE: "backspace",
    curses.KEY_ENTER: "enter",
    curses.KEY_RESIZE: "resize",
    curses.KEY_BTAB: "shift-tab",
    CTRL_RIGHT: "ctrl-right",
    CTRL_LEFT: "ctrl-left",
}


def style(pair=0, *flags):
    """style(GREEN, BOLD) -> ready-made attribute for Canvas.put."""
    attr = curses.color_pair(pair)
    for f in flags:
        attr |= f
    return attr


def usage_color(pct):
    """Traffic-light color for a percentage."""
    return GREEN if pct < 50 else YELLOW if pct < 80 else RED


def temp_color(t):
    return GREEN if t < 60 else YELLOW if t < 80 else RED


# ---------- formatting ----------
def human(n, rate=False):
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    n = float(n)
    for u in units:
        if n < 1024 or u == units[-1]:
            text = f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}" if n < 100 else f"{n:.0f}{u}"
            return text + ("/s" if rate else "")
        n /= 1024


def spark(values, width, top):
    vals = list(values)[-width:]
    vals = [0] * (width - len(vals)) + vals
    top = max(top, 1)
    return "".join(SPARK[min(8, int(v / top * 8 + 0.5))] for v in vals)


def clip(text, width):
    return text if len(text) <= width else text[: max(width - 1, 0)] + "…" if width > 0 else ""


def fuzzy(entries, query):
    """Filter and rank entries (list of str) by subsequence match. Returns indexes."""
    if not query:
        return list(range(min(len(entries), 300)))
    q = query.lower()
    scored = []
    for idx, item in enumerate(entries):
        low = item.lower()
        pos = low.find(q[0])
        if pos < 0:
            continue
        end, ok = pos, True
        for ch in q:
            end = low.find(ch, end)
            if end < 0:
                ok = False
                break
            end += 1
        if ok:
            scored.append((end - pos, len(item), idx))
    scored.sort()
    return [s[2] for s in scored[:300]]


# ---------- screen ----------
class Canvas:
    """Wraps the curses screen: clipped drawing, boxes, bars and key reading."""

    def __init__(self, scr):
        self.scr = scr
        self.toast_text, self.toast_until = "", 0

    # --- basics ---
    def size(self):
        return self.scr.getmaxyx()

    def clear(self):
        self.scr.erase()

    def refresh(self):
        self.scr.refresh()

    def put(self, y, x, text, attr=0):
        h, w = self.size()
        if y < 0 or y >= h or x < 0 or x >= w:
            return
        try:
            self.scr.addstr(y, x, text[: w - x], attr)
        except curses.error:
            pass

    def fill(self, y, x, h, w, attr=0):
        for r in range(h):
            self.put(y + r, x, " " * w, attr)

    def cursor(self, y=None, x=None):
        """With no arguments hides the cursor; with y, x shows and positions it."""
        try:
            curses.curs_set(0 if y is None else 1)
        except curses.error:
            pass
        if y is not None:
            h, w = self.size()
            self.scr.move(max(0, min(y, h - 1)), max(0, min(x, w - 1)))

    # --- keyboard ---
    def key(self, timeout=None):
        """Read one normalized key.

        Returns: the character itself ("a", " ", "ç"), or a name: "up" "down" "left" "right"
        "home" "end" "pgup" "pgdn" "delete" "backspace" "enter" "esc" "tab" "shift-tab"
        "ctrl-left" "ctrl-right" "ctrl-a".."ctrl-z" "resize". None if the timeout (ms) expired.
        """
        self.scr.timeout(-1 if timeout is None else timeout)
        try:
            k = self.scr.get_wch()
        except curses.error:
            return None
        if isinstance(k, int):
            if k in _NAMED:
                return _NAMED[k]
            try:
                name = curses.keyname(k)
            except curses.error:
                return None
            return {b"kRIT5": "ctrl-right", b"kLFT5": "ctrl-left"}.get(name)
        if k in ("\n", "\r"):
            return "enter"
        if k == "\x1b":
            return "esc"
        if k in ("\x7f", "\b"):
            return "backspace"
        if k == "\t":
            return "tab"
        if ord(k) < 32:
            return "ctrl-" + chr(ord(k) + 96)
        return k

    # --- components ---
    def box(self, y, x, h, w, title="", pair=ACCENT, right="", footer=""):
        """Box with optional title (left), right-hand text and footer."""
        if h < 3 or w < 8:
            return
        tl, tr, bl, br, hz, vt = BORDER
        a = style(pair)
        self.put(y, x, tl + hz * (w - 2) + tr, a)
        for r in range(1, h - 1):
            self.put(y + r, x, vt, a)
            self.put(y + r, x + w - 1, vt, a)
        self.put(y + h - 1, x, bl + hz * (w - 2) + br, a)
        if title:
            title = clip(title, w - 8)
            self.put(y, x + 2, "┤", a)
            self.put(y, x + 3, title, style(ACCENT, BOLD))
            self.put(y, x + 3 + len(title), "├", a)
        if right:
            right = clip(right, w - 8)
            self.put(y, x + w - 3 - len(right), "┤", a)
            self.put(y, x + w - 2 - len(right), right)
            self.put(y, x + w - 2, "├", a)
        if footer:
            self.put(y + h - 1, x + 2, clip(footer, w - 4), style(GRAY, BOLD))

    def bar(self, y, x, width, pct):
        """Progress bar with a green→yellow→red gradient."""
        if width < 2:
            return
        pct = max(0, min(100, pct))
        filled = int(width * pct / 100 + 0.5)
        for i in range(width):
            if i < filled:
                frac = i / width
                pair = GREEN if frac < 0.5 else YELLOW if frac < 0.8 else RED
                self.put(y, x + i, BAR_FULL, style(pair))
            else:
                self.put(y, x + i, BAR_EMPTY, style(GRAY))

    def gauge(self, y, x, w, label, pct, suffix="", label_w=4, pct_text=None):
        """Standard metric line:  RAM ████░░░░  35%  5.5GiB"""
        pt = pct_text if pct_text is not None else f"{pct:3.0f}%"
        tail = len(pt) + 1 + (len(suffix) + 1 if suffix else 0)
        self.put(y, x, label.ljust(label_w), BOLD)
        self.bar(y, x + label_w, w - label_w - tail, pct)
        cx = x + w - tail + 1
        self.put(y, cx, pt, style(usage_color(pct)))
        if suffix:
            self.put(y, cx + len(pt) + 1, suffix)

    def header(self, y, left="", center="", right="", attr=0, x=0, w=None):
        """Line with three zones (left, center, right) within x..x+w — the dbar pattern."""
        w = self.size()[1] - x if w is None else w
        self.put(y, x, " " * w, attr)
        self.put(y, x, left, attr)
        self.put(y, x + max((w - len(center)) // 2, len(left) + 1), center, attr)
        self.put(y, x + max(w - len(right), 0), right, attr)

    @contextlib.contextmanager
    def suspend(self):
        """Hand the terminal back to the shell (e.g. run an interactive command), then return to curses."""
        curses.def_prog_mode()
        curses.endwin()
        try:
            yield
        finally:
            curses.reset_prog_mode()
            self.scr.refresh()

    def toast(self, text, secs=3):
        self.toast_text, self.toast_until = text, time.time() + secs

    def toast_active(self):
        return self.toast_text if time.time() < self.toast_until else ""

    def status(self, text, attr=0):
        """Write on the last line of the screen."""
        h, w = self.size()
        self.put(h - 1, 0, " " * (w - 1))
        self.put(h - 1, 0, text[: w - 1], attr)


# ---------- standard navigation ----------
# The single navigation key table for every program. Change it here, it changes everywhere.
NAV = {
    "up": ("up", "i"),
    "down": ("down", "k"),
    "left": ("left", "j"),
    "right": ("right", "l"),
    "page_up": ("pgup",),
    "page_down": ("pgdn",),
    "home": ("home", "0"),  # start of line / first item
    "end": ("end", "$"),  # end of line / last item
    "top": ("gg",),
    "bottom": ("G",),
    "word_next": ("w",),
    "word_back": ("b",),
    "tab_next": ("ctrl-right",),
    "tab_prev": ("ctrl-left",),
}
_NAV_LOOKUP = {key: action for action, keys in NAV.items() for key in keys}
_BIG = 10**9
_STEPS = {
    "up": -1,
    "down": 1,
    "page_up": "-page",
    "page_down": "page",
    "top": -_BIG,
    "home": -_BIG,
    "bottom": _BIG,
    "end": _BIG,
}


class Navigator:
    """Translates keys into navigation actions ("up", "page_down", "top"...).

    chars=False ignores keys that are characters (use it while a text field is active,
    so i/j/k/l keep typing). Handles the "gg" prefix with internal state.
    """

    def __init__(self, chars=True):
        self.chars = chars
        self.pending = ""

    @staticmethod
    def lookup(seq):
        """Stateless: an already assembled sequence -> action or None."""
        return _NAV_LOOKUP.get(seq)

    def action(self, k):
        if len(k) == 1 and not self.chars:
            return None
        seq = self.pending + k
        self.pending = ""
        if seq == "g":
            self.pending = "g"
            return None
        return _NAV_LOOKUP.get(seq)

    @staticmethod
    def step(action, page=10):
        """Action -> offset in items (for lists). None if not vertical."""
        v = _STEPS.get(action)
        return page if v == "page" else -page if v == "-page" else v


# ---------- widgets ----------
class Input:
    """Simple one-line text field (no inner cursor): type, erase, ctrl-u."""

    def __init__(self, text=""):
        self.text = text

    def handle(self, k):
        if k == "backspace":
            self.text = self.text[:-1]
        elif k == "ctrl-u":
            self.text = ""
        elif len(k) == 1 and k.isprintable():
            self.text += k
        else:
            return False
        return True

    def draw(self, c, y, x, w, prompt="", attr=0):
        c.put(y, x, (prompt + self.text + "_")[-w:], attr)


class ListView:
    """Scrollable list with a cursor. The caller decides how to paint each row.

    chars=False: only arrows/pgup/pgdn/home/end navigate (use with an active search field).
    """

    def __init__(self, chars=True):
        self.cursor = 0
        self.offset = 0
        self.nav = Navigator(chars)

    def move(self, delta, count):
        self.cursor = max(0, min(count - 1, self.cursor + delta))

    def draw(self, c, y, x, h, w, items, paint=None):
        """paint(c, y, x, w, item, selected). Without paint: plain text, reversed when selected."""
        self.cursor = max(0, min(self.cursor, len(items) - 1))
        if self.cursor < self.offset:
            self.offset = self.cursor
        elif self.cursor >= self.offset + h:
            self.offset = self.cursor - h + 1
        self.offset = max(0, min(self.offset, max(len(items) - h, 0)))
        for i, item in enumerate(items[self.offset : self.offset + h]):
            selected = self.offset + i == self.cursor
            if paint:
                paint(c, y + i, x, w, item, selected)
            else:
                c.put(y + i, x, clip(str(item), w).ljust(w), REVERSE if selected else 0)

    def handle(self, k, count, page=10):
        """Apply a navigation key. True if consumed."""
        action = self.nav.action(k)
        delta = Navigator.step(action, page)
        if delta is None:
            return self.nav.pending != ""
        self.move(delta, count)
        return True


def pick(c, title, items, full=False, fuzzy_match=True, footer=""):
    """Modal picker with search (telescope/dmenu).

    items: list of str, or list of (label, value) or (label, value, search_text),
    or dict {label: value}. Returns the chosen value (or the str) or None if cancelled.
    fuzzy_match=False filters by substring, keeping the original order.
    """
    if isinstance(items, dict):
        items = list(items.items())
    entries = []
    for it in items:
        if isinstance(it, str):
            entries.append((it, it, it))
        else:
            entries.append((it[0], it[1], it[2] if len(it) > 2 else it[0]))
    haystack = [e[2] for e in entries]
    inp, view = Input(), ListView(chars=False)
    c.cursor()
    while True:
        if fuzzy_match:
            idx = fuzzy(haystack, inp.text)
        else:
            q = inp.text.lower()
            idx = [i for i, h in enumerate(haystack) if q in h.lower()][:2000]
        shown = [entries[i] for i in idx]
        H, W = c.size()
        h, w = (H, W) if full else (max(H * 3 // 4, 6), max(W * 3 // 4, 20))
        y, x = (H - h) // 2, (W - w) // 2
        c.fill(y, x, h, w)
        c.box(y, x, h, w, title, footer=footer)
        inp.draw(c, y + 1, x + 2, w - 4, "> ")
        c.put(y + 2, x + 1, "─" * (w - 2), style(ACCENT))
        view.draw(c, y + 3, x + 2, h - 4, w - 4, shown, lambda c_, yy, xx, ww, e, sel: c_.put(yy, xx, clip(e[0], ww).ljust(ww), REVERSE if sel else 0))
        c.refresh()
        k = c.key()
        if k == "esc":
            return None
        if k == "enter":
            return shown[view.cursor][1] if shown else None
        if k in ("ctrl-n", "ctrl-p"):
            k = "down" if k == "ctrl-n" else "up"
        if view.handle(k, len(shown), h - 4):
            continue
        if inp.handle(k):
            view.cursor = 0


def prompt(c, label, initial=""):
    """Input line on the last screen row. Returns the text, or None (esc / backspace on empty)."""
    inp = Input(initial)
    c.cursor()
    while True:
        h, w = c.size()
        c.status("")
        inp.draw(c, h - 1, 0, w - 1, label)
        c.refresh()
        k = c.key()
        if k == "esc":
            return None
        if k == "enter":
            return inp.text
        if k == "backspace" and not inp.text:
            return None
        inp.handle(k)


def confirm(c, text):
    """Yes/no question on the last row. y confirms; any other key cancels."""
    c.status(text + " [y/N]", style(YELLOW, BOLD))
    c.refresh()
    return c.key() in ("y", "Y")


# ---------- running ----------
def _init_colors(raw):
    curses.start_color()
    curses.use_default_colors()
    gray = 8 if curses.COLORS >= 16 else curses.COLOR_WHITE
    for pair, fg, bg in (
        (GREEN, curses.COLOR_GREEN, -1),
        (YELLOW, curses.COLOR_YELLOW, -1),
        (RED, curses.COLOR_RED, -1),
        (CYAN, curses.COLOR_CYAN, -1),
        (BLUE, curses.COLOR_BLUE, -1),
        (MAGENTA, curses.COLOR_MAGENTA, -1),
        (GRAY, gray, -1),
        (SELECTED, curses.COLOR_BLACK, curses.COLOR_WHITE),
        (CURSORLINE, -1, 236 if curses.COLORS >= 256 else -1),
    ):
        curses.init_pair(pair, fg, bg)


def run(main, raw=False, tty=False):
    """Start curses and call main(canvas). Returns main's return value.

    raw=True  delivers ctrl-c/ctrl-s/ctrl-z as keys (editors).
    tty=True  reads the keyboard from /dev/tty (for when output is captured by $(...)).
    """
    if tty:
        sys.stdin = open("/dev/tty", "r")
    os.environ.setdefault("ESCDELAY", "25")

    def wrapped(scr):
        _init_colors(raw)
        scr.keypad(True)
        if raw:
            curses.raw()
        if hasattr(curses, "define_key"):
            curses.define_key("\x1b[1;5C", CTRL_RIGHT)
            curses.define_key("\x1b[1;5D", CTRL_LEFT)
        c = Canvas(scr)
        c.cursor()
        return main(c)

    try:
        return curses.wrapper(wrapped)
    except KeyboardInterrupt:
        return None
