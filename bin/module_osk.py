"""On-screen keyboard: type a text with a controller (d-pad + buttons) or with the keyboard.

It is a widget, not a loop: the program feeds it actions and draws it, so controllers keep working in the
program's own loop (a blocking prompt would not read them).

    box = module_osk.Osk("search itch")
    done = box.handle("select")        # "select" presses the highlighted key; returns None, "submit" or "cancel"
    box.draw(c)                        # on top of whatever is drawn
    box.text                           # what was typed

Actions: up down left right select backspace space submit cancel, or one printable character to type it.
"""

import module_ui

ROWS = ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm.-_"]
COMMANDS = [("space", "space"), ("⌫", "backspace"), ("clear", "clear"), ("cancel", "cancel"), ("OK", "submit")]
HINT = "A press  B del  Y space  Start ok"


class Osk:
    def __init__(self, label, text=""):
        self.label = label
        self.text = text
        self.row = 1
        self.col = 0

    def width(self, row):
        return len(COMMANDS) if row == len(ROWS) else len(ROWS[row])

    def move(self, dy, dx):
        self.row = (self.row + dy) % (len(ROWS) + 1)
        self.col = max(0, min(self.col, self.width(self.row) - 1))
        if dx:
            self.col = (self.col + dx) % self.width(self.row)

    def press(self, command):
        if command == "space":
            self.text += " "
        elif command == "backspace":
            if not self.text:
                return "cancel"
            self.text = self.text[:-1]
        elif command == "clear":
            self.text = ""
        else:
            return command  # submit / cancel
        return None

    def handle(self, action):
        """Returns "submit", "cancel" or None."""
        if action in ("up", "down", "left", "right"):
            self.move({"up": -1, "down": 1}.get(action, 0), {"left": -1, "right": 1}.get(action, 0))
        elif action == "select":
            if self.row == len(ROWS):
                return self.press(COMMANDS[self.col][1])
            self.text += ROWS[self.row][self.col]
        elif action in ("space", "backspace", "submit", "cancel"):
            return self.press(action)
        elif len(action) == 1 and action.isprintable():
            self.text += action
        return None

    def draw(self, c):
        """Two windows, like dmenu: the text on top (titled with the label), the keys below."""
        H, W = c.size()
        w = min(W - 2, 40)
        h = 3 + len(ROWS) + 3
        y, x = max(0, (H - h) // 2), max(0, (W - w) // 2)
        c.fill(y, x, h, w)
        c.box(y, x, 3, w, self.label)
        c.put(y + 1, x + 2, module_ui.clip("> " + self.text + "▏", w - 4).ljust(w - 4), module_ui.style("bold", bold=True))
        c.box(y + 3, x, h - 3, w, "", footer=HINT)
        for r, keys in enumerate(ROWS):
            cx = x + (w - len(keys) * 3) // 2
            for i, ch in enumerate(keys):
                on = (r, i) == (self.row, self.col)
                c.put(y + 4 + r, cx + i * 3, f" {ch} ", module_ui.highlight() if on else 0)
        labels = [f" {name} " for name, _ in COMMANDS]
        cx = x + max(1, (w - sum(len(t) for t in labels) - len(labels) + 1) // 2)
        for i, label in enumerate(labels):
            on = (len(ROWS), i) == (self.row, self.col)
            c.put(y + 4 + len(ROWS), cx, label, module_ui.highlight() if on else module_ui.style("dim"))
            cx += len(label) + 1
