#!/usr/bin/env python3
"""Modal input for any program: a normal mode that navigates and an insert mode that types.

    import modal

    vim = modal.Modal(allow=("up", "down"), commands=("dd", " f"))
    event = vim.feed(key)                       # key comes from ui.Canvas.key()

    if event is None:                           # waiting for the rest of a command (" " of " f")
        ...
    elif event.kind == "move":                  # event.value: "up", "down", "left" or "right"; event.count: times (55k = 55)
    elif event.kind == "mode":                  # event.value: "normal" or "insert" (already switched)
    elif event.kind == "text":                  # insert mode, a printable character to type
    elif event.kind == "key":                   # anything else: "q", "enter", "esc", or a whole command ("dd", " f")

Navigation is not defined here: it comes from `ui.NAV`, through `ui.Navigator`, so every program that
uses this module moves with the same keys as the rest of the project.

Normal mode: letters navigate (and are never typed). Digits before a move or command are a count:
              `55` then `k` is a "down" event with count 55 (`counts=False` turns this off, for a program
              that uses the digits for something else). `insert_keys` enter insert mode. `commands` are
              the multi-key commands of the program: the module waits for the whole sequence and returns it as a
              single "key" event. `tap_insert` is a key that enters insert mode when it is tapped alone, but still
              starts commands ("space" in the editor): ask `wait` for the timeout and call `timeout()` when it expires.
              `vim.draw(c, y, x_end)` shows the count being typed ("55") by itself, wherever the program
              says: at the end of the bottom border of its window (`c.box()` returns that column).
Insert mode:  letters type; only the arrow keys still navigate; Esc goes back to normal.
"""

from collections import namedtuple

import ui

NORMAL, INSERT = "normal", "insert"

Event = namedtuple("Event", "kind value count", defaults=(1,))


class Modal:
    def __init__(self, mode=NORMAL, insert_keys=("a",), allow=None, commands=(), tap_insert=None, tap_wait=400, counts=True):
        """
        mode:        starting mode.
        insert_keys: keys that enter insert mode from normal mode (the default avoids the navigation keys).
        allow:       names of the moves this program has (None = every one in ui.NAV). A move that is
                     not allowed is not swallowed: it reaches the program as a plain "key" event.
        commands:    multi-key commands of the program ("dd", " f").
        tap_insert:  a key that enters insert mode if nothing follows it within `tap_wait` ms.
        counts:      digits typed in normal mode are a repeat count for the next move or command.
        """
        self.mode = mode
        self.insert_keys = tuple(insert_keys)
        self.allow = None if allow is None else frozenset(allow)
        self.tap_insert, self.tap_wait = tap_insert, tap_wait
        self.pending = ""
        self.counts = counts
        self.digits = ""  # the count being typed
        self.prefixes = {c[:i] for c in commands for i in range(1, len(c))}
        if tap_insert:
            self.prefixes.add(tap_insert)

    @property
    def label(self):
        """Mode text for a status line: "-- INSERT --" in insert mode, nothing in normal."""
        return "-- INSERT --" if self.mode == INSERT else ""

    @property
    def wait(self):
        """Timeout (ms) to give ui.Canvas.key() right now: None means wait forever."""
        waiting = self.mode == NORMAL and self.tap_insert and self.pending.startswith(self.tap_insert)
        return self.tap_wait if waiting else None

    @property
    def width(self):
        """Columns `draw` takes (0 when there is no count): give it to `c.box(reserve=...)`."""
        return len(self.digits) + 3 if self.digits else 0

    def draw(self, c, y, x_end):
        """Show the count being typed ("55"), ending just before column `x_end` on row `y`.
        Returns the column it starts at (`x_end` itself when there is no count)."""
        if not self.digits:
            return x_end
        text = f" {self.digits} "
        x = x_end - len(text) - 1
        c.put(y, x, text, ui.style("window_text"))
        return x

    def set_mode(self, mode):
        self.mode = mode
        self.pending = ""
        self.digits = ""

    def timeout(self):
        """Call when ui.Canvas.key(self.wait) returned None."""
        tapped = self.tap_insert and self.pending == self.tap_insert
        self.pending = ""
        self.digits = ""
        if tapped:
            self.set_mode(INSERT)
            return Event("mode", INSERT)
        return None

    def feed(self, key):
        return self.feed_insert(key) if self.mode == INSERT else self.feed_normal(key)

    def moves(self, action):
        return action is not None and (self.allow is None or action in self.allow)

    def feed_normal(self, key):
        if not self.pending and key in self.insert_keys:
            self.set_mode(INSERT)
            return Event("mode", INSERT)
        if self.counts and not self.pending and key.isdigit() and len(key) == 1 and (key != "0" or self.digits):
            self.digits = (self.digits + key)[:6]
            return None
        seq = self.pending + key
        if seq in self.prefixes:
            self.pending = seq
            return None
        self.pending = ""
        count, self.digits = int(self.digits or 1), ""
        action = ui.Navigator.lookup(seq)
        if self.moves(action):
            return Event("move", action, count)
        return Event("key", seq, count)

    def feed_insert(self, key):
        if key == "esc":
            self.set_mode(NORMAL)
            return Event("mode", NORMAL)
        action = ui.Navigator.lookup(key) if len(key) > 1 else None
        if self.moves(action):
            return Event("move", action)
        if len(key) == 1 and key.isprintable():
            return Event("text", key)
        return Event("key", key)


def demo(c):
    """Try it: `python3 modal.py`. Move with i k j l, press a to type, Esc to go back, q to quit."""
    vim = Modal(allow=("up", "down", "left", "right"))
    y = x = 0
    typed, last = "", None
    while True:
        h, w = c.size()
        c.clear()
        c.put(0, 0, f"{vim.mode.upper()}  last: {last}  typed: {typed}", ui.style("bold"))
        c.put(2 + y, 2 + x, "█")
        c.put(h - 1, 0, "a insert  Esc normal  i k j l move  q quit", ui.style("dim"))
        c.refresh()
        event = vim.feed(c.key())
        last = event
        if event is None:
            continue
        if event.kind == "move":
            dy, dx = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}.get(event.value, (0, 0))
            y, x = max(0, min(y + dy, 10)), max(0, min(x + dx, 30))
        elif event.kind == "text":
            typed += event.value
        elif event.kind == "key" and event.value == "backspace":
            typed = typed[:-1]
        elif event.kind == "key" and event.value == "q" and vim.mode == NORMAL:
            return


if __name__ == "__main__":
    ui.run(demo)
