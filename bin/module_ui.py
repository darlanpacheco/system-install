#!/usr/bin/env python3


import contextlib
import curses
import locale
import os
import select
import sys
import textwrap
import time

import module_cli
import module_git
import module_input

# ---- Theme: the only place in the project that picks colors ----
# Other files ask for a role by name (module_ui.style("keyword")) and never for a color. To change the look, edit
# THEME (role -> palette color), LSP_TOKENS / SYNTAX (what is a keyword, a string...) or PALETTE.

# The palette is Ranger's four colors (green, blue, red, white) as Ranger renders them in this terminal (measured on
# screen; Ranger's default scheme uses ANSI names, not hex), plus yellow and magenta, in the same muted tones, for what
# needs more variety than four colors give: the kinds of words in code and the classes in a list.
# There is no faded or gray text: "dim" would make the terminal invent a shade that is not in this palette.
GREEN, RED, BLUE, TEXT, YELLOW, MAGENTA = 1, 2, 3, 4, 7, 8
_SELECTED, _CURSORLINE = 5, 6
_ONLINE = 20  # pair + _ONLINE is the cursor line's version of the pair
PALETTE = {
    GREEN: "#a4bd71",  # bright green: executables, strings, added, good
    RED: "#a53f40",  # red: errors, removed, the border of the windows
    BLUE: "#7eb2c1",  # bright blue: folders, functions, info
    TEXT: "#cfcfd0",  # white: plain text, the selection bar
    YELLOW: "#d4b872",  # yellow: types, numbers, constants; an "accent" class
    MAGENTA: "#b48ead",  # magenta: keywords, macros; a "special" class
}

THEME = {
    # interface
    "window": RED,  # the border of every window (Canvas.box)
    "window_title": (TEXT, "bold"),  # the name of a window, on its bottom border
    "bar_low": GREEN,  # the three thirds of a progress bar (Canvas.bar)
    "bar_mid": YELLOW,
    "bar_high": RED,
    "good": GREEN,
    "warn": TEXT,
    "bad": RED,
    "info": BLUE,
    "muted": TEXT,
    "window_text": 0,  # the plain text on a window's border (what is on the right, the count being typed)
    "bold": (0, "bold"),  # plain text, emphasized
    "dim": 0,  # plain text of less importance (no gray: the same color)
    "caption": TEXT,  # the small text under things: help, totals
    "alert": (TEXT, "bold"),  # what asks for attention: a message, a question
    "accent": YELLOW,  # a class that stands out (platform labels, ...)
    "special": MAGENTA,  # another class that stands out
    "success": (GREEN, "bold"),  # something running
    "folder": (BLUE, "bold"),  # bold, like Ranger
    "executable": (GREEN, "bold"),  # a file that can be run; bold, like Ranger
    "selected": _SELECTED,
    "cursorline": _CURSORLINE,
    # system monitor
    "down": GREEN,
    "up": RED,
    # diagnostics
    "error": RED,
    "warning": TEXT,
    "hint": BLUE,
    # git
    "diff_add": GREEN,
    "diff_change": BLUE,
    "diff_delete": RED,
    "diff_hunk": BLUE,
    "diff_meta": TEXT,
    # code
    "comment": TEXT,
    "keyword": MAGENTA,
    "string": GREEN,
    "number": YELLOW,
    "function": BLUE,
    "type": YELLOW,
    "constant": YELLOW,
    "operator": TEXT,
    "property": BLUE,
    "namespace": TEXT,
    "macro": MAGENTA,
}
LABELS = ["bad", "good", "info", "accent", "special", "warn"]  # roles cycled to color labels (like platforms)

# language server token type -> role (a type that is not here stays uncolored)
LSP_TOKENS = {
    "namespace": "namespace", "type": "type", "class": "type", "enum": "type", "interface": "type",
    "struct": "type", "typeParameter": "type", "function": "function", "method": "function",
    "macro": "macro", "decorator": "macro", "keyword": "keyword", "modifier": "keyword",
    "comment": "comment", "string": "string", "number": "number", "regexp": "string",
    "operator": "operator", "enumMember": "constant", "property": "property",
}
# pygments token type prefix -> role, first match wins
SYNTAX = (
    ("Comment.Preproc", "macro"), ("Comment", "comment"),
    ("Keyword.Constant", "constant"), ("Keyword.Type", "type"), ("Keyword", "keyword"),
    ("Operator.Word", "keyword"), ("Operator", "operator"),
    ("Literal.String", "string"), ("Literal.Number", "number"),
    ("Name.Function", "function"), ("Name.Class", "type"), ("Name.Exception", "type"),
    ("Name.Builtin.Pseudo", "special"),  # self, cls
    ("Name.Builtin", "function"), ("Name.Decorator", "macro"), ("Name.Constant", "constant"),
    ("Name.Tag", "keyword"), ("Name.Attribute", "property"), ("Name.Namespace", "namespace"),
)

# pygments calls int and print both Name.Builtin; these are types, the other builtins stay functions
BUILTIN_TYPES = {"int", "float", "str", "bool", "bytes", "list", "dict", "set", "frozenset", "tuple", "object", "type",
                 "complex", "bytearray", "range"}

BOLD = curses.A_BOLD
_WEIGHT = {"bold": BOLD}
UNDERLINE = curses.A_UNDERLINE

BAR_FULL, BAR_EMPTY = "▮", "-"  # every progress bar; the thirds are colored by BAR_ZONES
BAR_ZONES = ("bar_low", "bar_mid", "bar_high")
SPARK = " ▁▂▃▄▅▆▇█"
BORDER = ("┌", "┐", "└", "┘", "─", "│")  # every window; rounded: ("╭", "╮", "╰", "╯", "─", "│")

# The arrow keys are left out on purpose: no program uses them. "up", "down"... come from controllers (module_input.py).
_NAMED = {
    curses.KEY_HOME: "home",
    curses.KEY_END: "end",
    curses.KEY_PPAGE: "pgup",
    curses.KEY_NPAGE: "pgdn",
    curses.KEY_DC: "delete",
    curses.KEY_BACKSPACE: "backspace",
    curses.KEY_ENTER: "enter",
    curses.KEY_RESIZE: "resize",
    curses.KEY_BTAB: "shift-tab",
}


def style(role=0, *flags, online=False, selected=False, bold=False):
    """Curses attribute of a theme role (or 0 for none). A role is a color and maybe a weight ("bold").
    online: on the cursor line's background. bold: also bold. Programs never use BOLD themselves."""
    entry = THEME[role] if isinstance(role, str) else role
    pair, weight = entry if isinstance(entry, tuple) else (entry, None)
    if weight:
        flags += (_WEIGHT[weight],)
    if bold:
        flags += (BOLD,)
    if selected or pair == _SELECTED:
        pair = _SELECTED  # white bar, text in the terminal's background color (reverse video), whatever the role
        flags += (curses.A_REVERSE,)
    elif online and pair in PALETTE:
        pair += _ONLINE
    attr = curses.color_pair(pair)
    for f in flags:
        attr |= f
    return attr


def usage_color(pct):
    return "good" if pct < 50 else "warn" if pct < 80 else "bad"


def temp_color(t):
    return "good" if t < 60 else "warn" if t < 80 else "bad"


def highlight(role=0):
    """The one look of a selected row, in every list of every program: dark text on a light bar."""
    return style(role, selected=True)


def found():
    """The look of the text a search found."""
    return style("accent", curses.A_REVERSE)


def lsp_role(kind):
    return LSP_TOKENS.get(kind)


def syntax_role(kind):
    kind = str(kind)
    return next((role for prefix, role in SYNTAX if kind.startswith("Token." + prefix)), None)


def label_role(text):
    """A stable role for a label, so the same text always gets the same color."""
    import zlib

    return LABELS[zlib.crc32(text.encode()) % len(LABELS)]


human = module_cli.human  # sizes as text live in module_cli.py: programs without a screen use them too


def spark(values, width, top):
    vals = list(values)[-width:]
    vals = [0] * (width - len(vals)) + vals
    top = max(top, 1)
    return "".join(SPARK[min(8, int(v / top * 8 + 0.5))] for v in vals)


def clip(text, width):
    return text if len(text) <= width else text[: max(width - 1, 0)] + "…" if width > 0 else ""


def fuzzy(entries, query):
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


class Canvas:

    def __init__(self, scr, pads=None):
        self.scr = scr
        self.toast_text, self.toast_until = "", 0
        self.pads = pads  # module_input.Gamepads: its buttons come out of key() as keys
        self.queued = []  # keys from the pads not returned yet

    def size(self):
        return self.scr.getmaxyx()

    def clear(self):
        self.scr.erase()

    def refresh(self):
        self.scr.refresh()

    def put(self, y, x, text, attr=0):
        """Draw clipped text. Returns the column right after it, so calls can be chained."""
        h, w = self.size()
        if y < 0 or y >= h or x < 0 or x >= w:
            return x
        text = text[: w - x]
        try:
            self.scr.addstr(y, x, text, attr)
        except curses.error:
            pass
        return x + len(text)

    def fill(self, y, x, h, w, attr=0):
        for r in range(h):
            self.put(y + r, x, " " * w, attr)

    def cursor(self, y=None, x=None):
        try:
            curses.curs_set(0 if y is None else 1)
        except curses.error:
            pass
        if y is not None:
            h, w = self.size()
            self.scr.move(max(0, min(y, h - 1)), max(0, min(x, w - 1)))

    def key(self, timeout=None):
        """The next key as a name ("a", "enter", "up", "ctrl-n"...), from the keyboard or a controller.
        None when `timeout` (ms) passes first; no timeout waits forever."""
        if self.pads is None:
            return self.keyboard(timeout)
        deadline = None if timeout is None else time.monotonic() + timeout / 1000
        while True:
            now = time.monotonic()
            self.pads.scan(now)
            for text, _sound in self.pads.notices:
                self.toast(text)
            self.pads.notices.clear()
            for _pad, _code, action in self.pads.read(now) + self.pads.tick(now):
                if module_input.to_key(action):
                    self.queued.append(module_input.to_key(action))
            if self.queued:
                return self.queued.pop(0)
            k = self.keyboard(0)
            if k is not None:
                return k
            wait = self.pads.timeout(now, 0.25)
            if deadline is not None:
                if deadline <= now:
                    return None
                wait = min(wait, deadline - now)
            select.select([sys.stdin.fileno(), *self.pads.fds()], [], [], wait)

    def keyboard(self, timeout=None):
        self.scr.timeout(-1 if timeout is None else timeout)
        try:
            k = self.scr.get_wch()
        except curses.error:
            return None
        if isinstance(k, int):
            if k in _NAMED:
                return _NAMED[k]
            return None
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

    def box(self, y, x, h, w, title="", right="", footer="", footer_role=None, reserve=0):
        """The window. The text sits on the bottom border: title, then footer (help; `footer_attr` for a message),
        and `right` at the far end.
        Returns the column where the right-hand text starts (the corner when there is none), so something
        else, like the navigator's count, can be drawn just before it."""
        if h < 3 or w < 8:
            return x + w - 1
        tl, tr, bl, br, hz, vt = BORDER
        a = style("window")
        self.put(y, x, tl + hz * (w - 2) + tr, a)
        for r in range(1, h - 1):
            self.put(y + r, x, vt, a)
            self.put(y + r, x + w - 1, vt, a)
        self.put(y + h - 1, x, bl + hz * (w - 2) + br, a)
        bottom = y + h - 1
        tail = f" {clip(right, w * 2 // 3 - 4)} " if right else ""
        limit = x + w - 3 - len(tail) - reserve  # the left texts may not go past here (`reserve`: room for the count)
        cx = x + 2
        for text, attr in ((title, style("window_title", bold=True)), (footer, style(footer_role or "caption"))):
            if text and limit - cx > 4:
                cx = self.put(bottom, cx, f" {clip(text, limit - cx - 2)} ", attr) + 1
        if tail:
            self.put(bottom, x + w - 2 - len(tail), tail, style("window_text"))
        return x + w - 2 - len(tail) if tail else x + w - 1

    def bar(self, y, x, width, pct, role=None):
        """A progress bar. Each third has its color, filled or not; `role` paints the whole bar one way (muted)."""
        if width < 2:
            return
        filled = int(width * max(0, min(100, pct)) / 100 + 0.5)
        for i in range(width):
            zone = BAR_ZONES[i * len(BAR_ZONES) // width]
            self.put(y, x + i, BAR_FULL if i < filled else BAR_EMPTY, style(role or zone))

    def gauge(self, y, x, w, label, pct, suffix="", label_w=4, pct_text=None):
        pt = pct_text if pct_text is not None else f"{pct:3.0f}%"
        tail = len(pt) + 1 + (len(suffix) + 1 if suffix else 0)
        self.put(y, x, label.ljust(label_w), style("bold"))
        self.bar(y, x + label_w, w - label_w - tail, pct)
        cx = x + w - tail + 1
        self.put(y, cx, pt, style(usage_color(pct)))
        if suffix:
            self.put(y, cx + len(pt) + 1, suffix)

    def header(self, y, left="", center="", right="", attr=0, x=0, w=None):
        w = self.size()[1] - x if w is None else w
        self.put(y, x, " " * w, attr)
        self.put(y, x, left, attr)
        self.put(y, x + max((w - len(center)) // 2, len(left) + 1), center, attr)
        self.put(y, x + max(w - len(right), 0), right, attr)

    @contextlib.contextmanager
    def suspend(self):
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
        h, w = self.size()
        self.put(h - 1, 0, " " * (w - 1))
        self.put(h - 1, 0, text[: w - 1], attr)


NAV = {
    "up": ("up", "i", "ctrl-p"),  # "up"... is the d-pad; ctrl-p / ctrl-n also work while letters are being typed
    "down": ("down", "k", "ctrl-n"),
    "left": ("left", "j"),
    "right": ("right", "l"),
}
_NAV_LOOKUP = {key: action for action, keys in NAV.items() for key in keys}
_STEPS = {"up": -1, "down": 1}


class Navigator:

    def __init__(self, chars=True):
        self.chars = chars

    @staticmethod
    def lookup(seq):
        return _NAV_LOOKUP.get(seq)

    def action(self, k):
        if len(k) == 1 and not self.chars:
            return None
        return _NAV_LOOKUP.get(k)

    @staticmethod
    def step(action):
        return _STEPS.get(action)


class Input:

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
    """A list with a cursor: vertical (one item per row) or horizontal (tabs on one row, scrolling sideways)."""

    def __init__(self, chars=True, horizontal=False):
        self.cursor = 0
        self.offset = 0
        self.horizontal = horizontal
        self.nav = Navigator(chars)

    def move(self, delta, count):
        self.cursor = max(0, min(count - 1, self.cursor + delta))

    def draw_row(self, c, y, x, w, items, paint=None):
        labels = [f" {item} " for item in items]
        self.cursor = max(0, min(self.cursor, len(items) - 1))
        self.offset = min(self.offset, self.cursor)
        while self.offset < self.cursor and sum(len(t) + 1 for t in labels[self.offset : self.cursor + 1]) > w - 2:
            self.offset += 1
        cx = c.put(y, x, "‹ ", style("dim")) if self.offset else x
        for i in range(self.offset, len(items)):
            if cx + len(labels[i]) > x + w - (1 if i == len(items) - 1 else 2):
                c.put(y, cx, "›", style("dim"))
                break
            selected = i == self.cursor
            if paint:
                paint(c, y, cx, len(labels[i]), items[i], selected)
            else:
                c.put(y, cx, labels[i], highlight() if selected else style("dim"))
            cx += len(labels[i]) + 1

    def draw(self, c, y, x, h, w, items, paint=None):
        if self.horizontal:
            return self.draw_row(c, y, x, w, items, paint)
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
                c.put(y + i, x, clip(str(item), w).ljust(w), highlight() if selected else 0)

    def apply(self, action, count, times=1):
        """Run a move by name, `times` times: up/down in a vertical list, left/right in a horizontal one.
        False if the action is not one of those."""
        delta = {"left": -1, "right": 1}.get(action) if self.horizontal else Navigator.step(action)
        if delta is None:
            return False
        self.move(delta * times, count)
        return True

    def handle(self, k, count):
        return self.apply(self.nav.action(k), count)


def pick(c, title, items, full=False, fuzzy_match=True, footer="", preview=None, background=None):
    """preview(value) -> lines (text, or (text, attr[, spans])) drawn in a pane on the right of the list."""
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
    size = None
    c.cursor()
    while True:
        if fuzzy_match:
            idx = fuzzy(haystack, inp.text)
        else:
            q = inp.text.lower()
            idx = [i for i, h in enumerate(haystack) if q in h.lower()][:2000]
        shown = [entries[i] for i in idx]
        H, W = c.size()
        if (H, W) != size:  # repaint what is behind, so nothing of an older size is left over
            if background:
                background()
            else:
                c.clear()
        size = (H, W)
        h, w = (H, W) if full else (max(H * 3 // 4, 6), max(W * 3 // 4, 20))
        y, x = (H - h) // 2, (W - w) // 2
        c.fill(y, x, h, w)
        c.box(y, x, 3, w, title)  # the name of the window sits under the input
        lw = w * 2 // 5 if preview else w
        c.box(y + 3, x, h - 3, lw, footer=footer)
        if preview:
            c.box(y + 3, x + lw, h - 3, w - lw)
            draw_lines(c, y + 4, x + lw + 2, h - 5, w - lw - 4, preview(shown[view.cursor][1]) if shown else [])
        inp.draw(c, y + 1, x + 2, w - 4, "> ")
        view.draw(c, y + 4, x + 2, h - 5, lw - 4, shown, lambda c_, yy, xx, ww, e, sel: c_.put(yy, xx, clip(e[0], ww).ljust(ww), highlight() if sel else 0))
        c.refresh()
        k = c.key()
        if k == "esc":
            return None
        if k == "enter":
            return shown[view.cursor][1] if shown else None
        if view.handle(k, len(shown)):
            continue
        if inp.handle(k):
            view.cursor = 0


def prompt(c, label, initial=""):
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
    c.status(text + " [y/N]", style("alert"))
    c.refresh()
    return c.key() in ("y", "Y")


def popup(c, title, text):
    """Centered box with scrollable text (up/down scroll, any other key closes it)."""
    top = 0
    while True:
        H, W = c.size()
        w = max(min(W - 4, 100), 20)
        lines = [part for para in text.splitlines() or [""] for part in textwrap.wrap(para, w - 4) or [""]]
        h = max(min(len(lines) + 2, H - 2), 3)
        y, x = (H - h) // 2, (W - w) // 2
        top = max(0, min(top, len(lines) - (h - 2)))
        c.fill(y, x, h, w)
        c.box(y, x, h, w, title)
        for i, line in enumerate(lines[top : top + h - 2]):
            c.put(y + 1 + i, x + 2, line)
        c.cursor()
        c.refresh()
        key = c.key()
        if key == "resize":
            continue
        step = Navigator.step(Navigator.lookup(key))
        if step is None:
            return
        top += step


syntax_cache = {}  # (path, text) -> {line: [(start, end, pair)]}


def syntax_spans(path, lines):
    """Basic syntax colors from pygments (if installed): {line: [(start, end, pair)]} in characters."""
    if not path or len(lines) > 5000:
        return {}
    text = "\n".join(lines) + "\n"
    key = (path, text)
    if key not in syntax_cache:
        syntax_cache.clear()
        found = {}
        try:
            from pygments.lexers import get_lexer_for_filename

            lexer = get_lexer_for_filename(path, text)
        except Exception:  # pygments missing or no lexer for this name
            syntax_cache[key] = found
            return found
        y = x = 0
        for kind, value in lexer.get_tokens(text):
            pair = syntax_role(kind)
            if pair == "function" and value in BUILTIN_TYPES:
                pair = "type"
            for n, part in enumerate(value.split("\n")):
                if n:
                    y, x = y + 1, 0
                if pair and part.strip():
                    found.setdefault(y, []).append((x, x + len(part), pair))
                x += len(part)
        syntax_cache[key] = found
    return syntax_cache[key]


def file_preview(path, limit=60):
    """First lines of a file, for the pickers. Folders, binaries and unreadable files say so."""
    if os.path.isdir(path):
        return ["[folder]"]
    try:
        with open(path, "rb") as f:
            data = f.read(16384)
    except OSError:
        return ["[cannot read]"]
    if b"\0" in data:
        return ["[binary file]"]
    lines = data.decode("utf-8", "replace").splitlines()[:limit]
    spans = syntax_spans(path, lines)
    return [(line.expandtabs(8), 0, shift(line, spans.get(y, []))) for y, line in enumerate(lines)]


def shift(line, spans):
    """Spans in characters -> spans in display columns (tabs expanded)."""
    col = lambda n: len(line[:n].expandtabs(8))
    return [(col(a), col(z), role) for a, z, role in spans]


def diff_preview(path, limit=200):
    """Colored git diff of a file; a file with no diff (new, unchanged) shows its beginning."""
    text = module_git.diff(path)
    if not text.strip():
        return file_preview(path)
    lines = []
    for line in text.splitlines()[:limit]:
        if line.startswith("@@"):
            lines.append((line, style("diff_hunk")))
        elif line.startswith(("+++", "---", "diff ", "index ")):
            lines.append((line, style("diff_meta")))
        elif line.startswith("+"):
            lines.append((line, style("diff_add")))
        elif line.startswith("-"):
            lines.append((line, style("diff_delete")))
        else:
            lines.append(line)
    return lines


def around(lines, y, height=40):
    """Lines of a file around line y, with that line highlighted."""
    top = max(0, y - height // 3)
    return [
        (f"{n + 1:>4} {lines[n]}", highlight() if n == y else 0) for n in range(top, min(len(lines), top + height))
    ]


def draw_lines(c, y, x, h, w, lines):
    """Preview lines (text, or (text, attr[, spans])) in a box of h rows and w columns."""
    for r, line in enumerate(lines[:h]):
        text, attr, spans = (line, 0, ()) if isinstance(line, str) else (*line, ())[:3]
        if not spans:  # with spans the caller already expanded the tabs
            text = text.expandtabs(8)
        text = text[:w].ljust(w) if attr else text[:w]
        c.put(y + r, x, text, attr)
        for a, z, role in spans:  # colored parts: (start, end, role), in characters
            if a < w:
                c.put(y + r, x + a, text[a:z][: w - a], attr | style(role))


def _hex(color):
    return tuple(int(color[i : i + 2], 16) for i in (1, 3, 5))


def _nearest_256(color):
    """The xterm-256 color closest to a #rrggbb color."""
    r, g, b = _hex(color)
    levels = (0, 95, 135, 175, 215, 255)
    cube = [min(range(6), key=lambda i: abs(levels[i] - v)) for v in (r, g, b)]
    cube_rgb = [levels[i] for i in cube]
    gray = min(range(24), key=lambda i: abs(8 + 10 * i - (r + g + b) // 3))
    gray_rgb = [8 + 10 * gray] * 3
    dist = lambda a: sum((x - y) ** 2 for x, y in zip(a, (r, g, b)))
    return 232 + gray if dist(gray_rgb) < dist(cube_rgb) else 16 + 36 * cube[0] + 6 * cube[1] + cube[2]


def _init_colors(raw):
    curses.start_color()
    curses.use_default_colors()
    if curses.COLORS < 256:  # no room for the real colors: the basic ones
        paint = {GREEN: 2, RED: 1, BLUE: 4, TEXT: 7, YELLOW: 3, MAGENTA: 5}
    elif curses.can_change_color():  # the terminal takes exact colors
        paint = {}
        for n, (pair, color) in enumerate(PALETTE.items()):
            r, g, b = (v * 1000 // 255 for v in _hex(color))
            curses.init_color(200 + n, r, g, b)
            paint[pair] = 200 + n
    else:
        paint = {pair: _nearest_256(color) for pair, color in PALETTE.items()}
    curses.assume_default_colors(paint[TEXT], -1)  # plain text (no role) is the palette's white too, not the terminal's own
    for pair, fg in paint.items():
        curses.init_pair(pair, fg, -1)
        curses.init_pair(pair + _ONLINE, fg, -1)
    curses.init_pair(_SELECTED, paint[TEXT], -1)  # shown in reverse (see style): white bar, dark text
    curses.init_pair(_CURSORLINE, -1, -1)


def run(main, raw=False, tty=False, pads=True):
    """Start curses and call main(canvas). pads: also read game controllers (off for a program that reads them itself)."""
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        locale.setlocale(locale.LC_ALL, "C.UTF-8")
    saved = []
    if tty:  # draw on and read from the terminal itself, so stdout can be captured: paths=$(dexplorer)
        tty_fd = os.open("/dev/tty", os.O_RDWR)
        for fd in (0, 1):
            saved.append((fd, os.dup(fd)))
            os.dup2(tty_fd, fd)
        os.close(tty_fd)
        sys.stdin = open(0, "r", closefd=False)
    os.environ.setdefault("ESCDELAY", "25")

    def wrapped(scr):
        _init_colors(raw)
        scr.keypad(True)
        if raw:
            curses.raw()
        c = Canvas(scr, module_input.Gamepads({}) if pads else None)
        c.cursor()
        return main(c)

    try:
        return curses.wrapper(wrapped)
    except KeyboardInterrupt:
        return None
    finally:
        sys.stdout.flush()
        for fd, copy in saved:
            os.dup2(copy, fd)
            os.close(copy)
