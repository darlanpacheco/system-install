#!/usr/bin/env python3

import difflib
import os
import shlex
import subprocess
import sys

import ui

# Same settings as my nvim config (configs.lua)
TABSTOP = 8
SCROLLOFF = 8
IGNORE = (".git", "node_modules", "zig-out", ".zig-cache")
FORMATTERS = {
    "c": "clang-format",
    "cpp": "clang-format",
    "zig": "zig fmt --stdin",
    "sh": "shfmt",
    "py": "black --quiet -",
    "lua": "stylua -",
    "html": "prettier --stdin-filepath %:p",
    "css": "prettier --stdin-filepath %:p",
    "js": "prettier --stdin-filepath %:p",
    "ts": "prettier --stdin-filepath %:p",
    "jsx": "prettier --stdin-filepath %:p",
    "tsx": "prettier --stdin-filepath %:p",
    "json": "prettier --stdin-filepath %:p",
    "vs": "clang-format",
    "fs": "clang-format",
}

# ---------- util ----------
def run(cmd, text=None, cwd=None):
    try:
        p = subprocess.run(
            cmd, input=text, capture_output=True, text=True, cwd=cwd, timeout=20
        )
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def clip_set(text):
    try:
        subprocess.run(
            ["wl-copy"],
            input=text.encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def clip_get():
    code, out = run(["wl-paste", "--no-newline"])
    return out if code == 0 else None


def disp(line):
    return line.expandtabs(TABSTOP)


def disp_col(line, cx):
    return len(line[:cx].expandtabs(TABSTOP))


def list_files(hidden):
    files = []
    for root, dirs, names in os.walk("."):
        dirs[:] = [d for d in dirs if d not in IGNORE and (hidden or d[0] != ".")]
        for n in names:
            if hidden or n[0] != ".":
                files.append(os.path.join(root, n)[2:])
        if len(files) > 50000:
            break
    return sorted(files)


def git_status_files():
    code, root = run(["git", "rev-parse", "--show-toplevel"])
    if code != 0:
        return {}
    root = root.strip()
    code, out = run(["git", "status", "--porcelain", "-uall"], cwd=root)
    items = {}
    for line in out.splitlines():
        path = line[3:].split(" -> ")[-1].strip('"')
        items[line] = os.path.join(root, path)
    return items


# ---------- buffer ----------
class Buffer:
    def __init__(self, path=None):
        self.path = path
        self.lines = [""]
        self.cy = self.cx = self.want = self.top = 0
        self.undo, self.redo = [], []
        self.base = None
        self.signs, self.sign_lines = {}, None
        if path and os.path.isfile(path):
            with open(path, errors="replace") as f:
                self.lines = f.read().splitlines() or [""]
        self.saved = list(self.lines)
        self.load_git_base()

    @property
    def modified(self):
        return self.lines != self.saved

    @property
    def name(self):
        return os.path.relpath(self.path) if self.path else "[No Name]"

    def load_git_base(self):
        self.base = None
        self.sign_lines = None
        if not self.path or not os.path.isfile(self.path):
            return
        full = os.path.abspath(self.path)
        code, out = run(
            ["git", "show", f"HEAD:./{os.path.basename(full)}"],
            cwd=os.path.dirname(full),
        )
        if code == 0:
            self.base = out.splitlines()

    def update_signs(self):
        if self.base is None or self.sign_lines == self.lines:
            return
        self.sign_lines = list(self.lines)
        self.signs = {}
        if len(self.lines) > 4000:
            return
        sm = difflib.SequenceMatcher(None, self.base, self.lines, autojunk=False)
        for tag, _, _, j1, j2 in sm.get_opcodes():
            if tag == "insert":
                for j in range(j1, j2):
                    self.signs[j] = ("┃", ui.GREEN)
            elif tag == "replace":
                for j in range(j1, j2):
                    self.signs[j] = ("┃", ui.YELLOW)
            elif tag == "delete":
                self.signs[max(j1 - 1, 0)] = ("▁", ui.RED)

    def snapshot(self):
        self.undo.append((list(self.lines), self.cy, self.cx))
        self.redo.clear()

    def clamp(self, insert=False):
        self.cy = max(0, min(self.cy, len(self.lines) - 1))
        limit = len(self.lines[self.cy]) - (0 if insert else 1)
        self.cx = max(0, min(self.cx, limit))

    def save(self):
        if not self.path:
            return "E32: No file name"
        ext = self.path.rsplit(".", 1)[-1] if "." in os.path.basename(self.path) else ""
        fmt = FORMATTERS.get(os.path.basename(self.path)) or FORMATTERS.get(ext)
        if fmt:
            cmd = shlex.split(fmt.replace("%:p", os.path.abspath(self.path)))
            code, out = run(cmd, "\n".join(self.lines) + "\n")
            if code == 0 and out:
                self.lines = out.splitlines() or [""]
                self.clamp()
        with open(self.path, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.saved = list(self.lines)
        self.load_git_base()
        return f'"{self.name}" {len(self.lines)}L written'


# ---------- editor ----------
class Editor:
    def __init__(self, c):
        self.c = c
        self.buffers = []
        self.cur = 0
        self.mode = "normal"
        self.pending = ""
        self.msg = ""
        self.search = ""
        self.running = True
        self.reg = ""

    @property
    def buf(self):
        return self.buffers[self.cur]

    # --- buffers ---
    def open(self, path):
        path = os.path.abspath(path)
        for i, b in enumerate(self.buffers):
            if b.path == path:
                self.cur = i
                return
        only = self.buffers[0] if len(self.buffers) == 1 else None
        b = Buffer(path)
        if only and only.path is None and not only.modified:
            self.buffers[0] = b
            self.cur = 0
        else:
            self.buffers.append(b)
            self.cur = len(self.buffers) - 1

    def close_buffer(self, force=False):
        if self.buf.modified and not force:
            self.msg = "E89: No write since last change (add ! to override)"
            return
        del self.buffers[self.cur]
        if not self.buffers:
            self.buffers.append(Buffer())
        self.cur = min(self.cur, len(self.buffers) - 1)

    def switch(self, step):
        self.cur = (self.cur + step) % len(self.buffers)

    # --- drawing ---
    def draw(self):
        c, b = self.c, self.buf
        rows, cols = c.size()
        height = rows - 1
        b.update_signs()
        gutter = 2 if b.base is not None else 0
        width = max(cols - gutter, 1)

        def nrows(i):
            return max(1, -(-len(disp(b.lines[i])) // width))

        # scrolloff with wrap
        b.top = min(b.top, b.cy)
        b.top = min(b.top, max(0, b.cy - SCROLLOFF))
        last = min(len(b.lines) - 1, b.cy + SCROLLOFF)
        while b.top < b.cy and sum(nrows(i) for i in range(b.top, last + 1)) > height:
            b.top += 1

        c.clear()
        row, cursor = 0, (0, gutter)
        i = b.top
        while row < height and i < len(b.lines):
            text = disp(b.lines[i])
            chunks = [text[k : k + width] for k in range(0, max(len(text), 1), width)]
            attr = ui.style(ui.CURSORLINE) if i == b.cy else 0
            for n, chunk in enumerate(chunks):
                if row >= height:
                    break
                if i == b.cy:
                    c.put(row, 0, " " * cols, attr)
                if n == 0 and i in b.signs:
                    ch, cp = b.signs[i]
                    c.put(row, 0, ch, ui.style(cp))
                c.put(row, gutter, chunk, attr)
                row += 1
            if i == b.cy:
                col = disp_col(b.lines[i], b.cx)
                cursor = (row - len(chunks) + col // width, gutter + col % width)
            i += 1
        while row < height:
            c.put(row, 0, "~", ui.style(ui.BLUE))
            row += 1

        status = self.msg
        if self.mode == "insert" and not status:
            status = "-- INSERT --"
        c.put(height, 0, status[: cols - 1])
        c.cursor(min(cursor[0], height - 1), min(cursor[1], cols - 1))
        c.refresh()

    # --- input (ui.py) ---
    def read_line(self, prompt):
        return ui.prompt(self.c, prompt)

    def pick(self, title, items):
        return ui.pick(self.c, title, items)

    # --- high-level actions ---
    def find_files(self, hidden):
        path = self.pick("Find Files", list_files(hidden))
        if path:
            self.open(path)

    def git_status(self):
        items = git_status_files()
        if not items:
            self.msg = "Nothing in git status"
            return
        path = self.pick("Git Status", items)
        if path:
            self.open(path)

    def terminal(self):
        with self.c.suspend():
            subprocess.run([os.environ.get("SHELL", "/bin/sh")])

    def command(self):
        cmd = self.read_line(":")
        self.msg = ""
        if cmd is None:
            return
        cmd = cmd.strip()
        name, _, arg = cmd.partition(" ")
        force = name.endswith("!")
        name = name.rstrip("!")
        b = self.buf
        if name == "w":
            if arg:
                b.path = os.path.abspath(arg)
            self.msg = b.save()
        elif name in ("wq", "x"):
            self.msg = b.save()
            self.try_quit(force)
        elif name == "q":
            self.try_quit(force)
        elif name == "qa":
            self.try_quit(force)
        elif name == "bd":
            self.close_buffer(force)
        elif name == "bn":
            self.switch(1)
        elif name == "bp":
            self.switch(-1)
        elif name == "e" and arg:
            self.open(arg)
        elif name.isdigit():
            b.cy, b.cx = int(name) - 1, 0
            b.clamp()
        elif name:
            self.msg = f"E492: Not an editor command: {cmd}"

    def try_quit(self, force):
        if not force and any(x.modified for x in self.buffers):
            self.msg = "E37: No write since last change (add ! to override)"
        else:
            self.running = False

    def find(self, pattern, step=1):
        b = self.buf
        if not pattern:
            return
        n = len(b.lines)
        for off in range(0, n + 1):
            y = (b.cy + step * off) % n
            line = b.lines[y]
            if off == 0:
                if step == 1:
                    x = line.find(pattern, b.cx + 1)
                else:
                    x = line.rfind(pattern, 0, b.cx)
            else:
                x = line.find(pattern) if step == 1 else line.rfind(pattern)
            if x >= 0:
                b.cy, b.cx, b.want = y, x, x
                return
        self.msg = f"E486: Pattern not found: {pattern}"

    # --- registers ---
    def yank(self, text):
        self.reg = text
        clip_set(text)

    def paste(self, before):
        b = self.buf
        text = clip_get()
        if text is None or text == "":
            text = self.reg
        if not text:
            return
        b.snapshot()
        if text.endswith("\n"):
            new = text[:-1].split("\n")
            at = b.cy if before else b.cy + 1
            b.lines[at:at] = new
            b.cy, b.cx = at, 0
        else:
            line = b.lines[b.cy]
            at = b.cx if before or not line else b.cx + 1
            parts = text.split("\n")
            tail = line[at:]
            if len(parts) == 1:
                b.lines[b.cy] = line[:at] + text + tail
                b.cx = at + len(text) - 1
            else:
                b.lines[b.cy] = line[:at] + parts[0]
                b.lines[b.cy + 1 : b.cy + 1] = parts[1:-1] + [parts[-1] + tail]
                b.cy += len(parts) - 1
                b.cx = len(parts[-1]) - 1
        b.clamp()

    # --- normal mode ---
    def normal(self, k):
        b = self.buf
        self.msg = ""
        if k == "esc":
            self.pending = ""
            return
        if len(k) == 1 and k.isprintable():
            seq = self.pending + k
        else:
            seq, self.pending = k, ""
        line = b.lines[b.cy]

        prefixes = ("g", "d", "y", " ", " t", " g")
        if seq in prefixes:
            self.pending = seq
            return
        self.pending = ""

        vertical = False
        action = ui.Navigator.lookup(seq)
        if action == "left":
            b.cx -= 1
            b.clamp()
            b.want = b.cx
        elif action == "right":
            b.cx += 1
            b.clamp()
            b.want = b.cx
        elif action in ("down", "up", "page_down", "page_up"):
            page = max(self.c.size()[0] - 2, 1)
            b.cy += {"down": 1, "up": -1, "page_down": page, "page_up": -page}[action]
            vertical = True
        elif action == "home":
            b.cx = b.want = 0
        elif seq == "^":
            b.cx = len(line) - len(line.lstrip())
            b.want = b.cx
        elif action == "end":
            b.cx, b.want = len(line), 10**9
            b.clamp()
        elif action == "top":
            b.cy, b.cx, vertical = 0, 0, True
        elif action == "bottom":
            b.cy, vertical = len(b.lines) - 1, True
        elif action == "word_next":
            self.word_forward()
        elif action == "word_back":
            self.word_back()
        elif action == "tab_next":
            self.switch(1)
        elif action == "tab_prev":
            self.switch(-1)
        elif seq == "x":
            if line:
                b.snapshot()
                self.yank(line[b.cx])
                b.lines[b.cy] = line[: b.cx] + line[b.cx + 1 :]
                b.clamp()
        elif seq == "dd":
            b.snapshot()
            self.yank(line + "\n")
            del b.lines[b.cy]
            if not b.lines:
                b.lines = [""]
            b.clamp()
        elif seq == "yy":
            self.yank(line + "\n")
        elif seq == "p":
            self.paste(False)
        elif seq == "P":
            self.paste(True)
        elif seq == "u":
            if b.undo:
                b.redo.append((list(b.lines), b.cy, b.cx))
                b.lines, b.cy, b.cx = b.undo.pop()
                b.clamp()
        elif seq == "ctrl-r":
            if b.redo:
                b.undo.append((list(b.lines), b.cy, b.cx))
                b.lines, b.cy, b.cx = b.redo.pop()
                b.clamp()
        elif seq == "/":
            pattern = self.read_line("/")
            self.msg = ""
            if pattern:
                self.search = pattern
                self.find(pattern, 1)
        elif seq == "n":
            self.find(self.search, 1)
        elif seq == "N":
            self.find(self.search, -1)
        elif seq == ":":
            self.command()
        # leader (keymaps.lua)
        elif seq == " f":
            self.find_files(True)
        elif seq == " e":
            self.find_files(False)
        elif seq == " tg":
            self.git_status()
        elif seq == " tf":
            self.terminal()
        elif seq == " q":
            self.close_buffer()
        elif seq == " gr":
            self.reset_hunk()

        if vertical:
            b.cy = max(0, min(b.cy, len(b.lines) - 1))
            b.cx = b.want
            b.clamp()

    def reset_hunk(self):
        b = self.buf
        if b.base is None or b.cy not in b.signs:
            return
        sm = difflib.SequenceMatcher(None, b.base, b.lines, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            if j1 <= b.cy < max(j2, j1 + 1) or (tag == "delete" and b.cy == j1 - 1):
                b.snapshot()
                b.lines[j1:j2] = b.base[i1:i2]
                if not b.lines:
                    b.lines = [""]
                b.cy = min(j1, len(b.lines) - 1)
                b.clamp()
                return

    def word_forward(self):
        b = self.buf
        line, x = b.lines[b.cy], b.cx
        while x < len(line) and not line[x].isspace():
            x += 1
        while x < len(line) and line[x].isspace():
            x += 1
        if x >= len(line) and b.cy < len(b.lines) - 1:
            b.cy += 1
            line = b.lines[b.cy]
            x = len(line) - len(line.lstrip())
        b.cx = b.want = x
        b.clamp()

    def word_back(self):
        b = self.buf
        x = b.cx
        if x == 0 and b.cy > 0:
            b.cy -= 1
            x = len(b.lines[b.cy])
        line = b.lines[b.cy]
        while x > 0 and line[x - 1].isspace():
            x -= 1
        while x > 0 and not line[x - 1].isspace():
            x -= 1
        b.cx = b.want = x
        b.clamp()

    # --- insert mode ---
    def start_insert(self):
        self.buf.snapshot()
        self.mode = "insert"

    def insert(self, k):
        b = self.buf
        line = b.lines[b.cy]
        if k == "ctrl-v":  # insert the next key literally
            k = self.c.key()
            if len(k) == 1:
                b.lines[b.cy] = line[: b.cx] + k + line[b.cx :]
                b.cx += 1
                b.want = b.cx
            return
        if k == "esc":
            self.mode = "normal"
            if b.undo and b.undo[-1][0] == b.lines:
                b.undo.pop()
            b.cx -= 1
            b.clamp()
            b.want = b.cx
            return
        if k == "enter":
            indent = line[: len(line) - len(line.lstrip())][: b.cx]
            b.lines[b.cy] = line[: b.cx]
            b.lines.insert(b.cy + 1, indent + line[b.cx :])
            b.cy, b.cx = b.cy + 1, len(indent)
        elif k == "backspace":
            if b.cx > 0:
                b.lines[b.cy] = line[: b.cx - 1] + line[b.cx :]
                b.cx -= 1
            elif b.cy > 0:
                prev = b.lines[b.cy - 1]
                b.lines[b.cy - 1 : b.cy + 1] = [prev + line]
                b.cy, b.cx = b.cy - 1, len(prev)
        elif k == "delete":
            if b.cx < len(line):
                b.lines[b.cy] = line[: b.cx] + line[b.cx + 1 :]
            elif b.cy < len(b.lines) - 1:
                b.lines[b.cy : b.cy + 2] = [line + b.lines[b.cy + 1]]
        elif k == "tab":
            b.lines[b.cy] = line[: b.cx] + " " * TABSTOP + line[b.cx :]
            b.cx += TABSTOP
        elif k == "left":
            b.cx = max(0, b.cx - 1)
        elif k == "right":
            b.cx = min(len(line), b.cx + 1)
        elif k == "up" and b.cy > 0:
            b.cy -= 1
            b.cx = min(b.cx, len(b.lines[b.cy]))
        elif k == "down" and b.cy < len(b.lines) - 1:
            b.cy += 1
            b.cx = min(b.cx, len(b.lines[b.cy]))
        elif len(k) == 1 and k.isprintable():
            b.lines[b.cy] = line[: b.cx] + k + line[b.cx :]
            b.cx += 1
        b.want = b.cx

    # --- loop ---
    def loop(self):
        while self.running:
            self.draw()
            waiting = self.mode == "normal" and self.pending.startswith(" ")
            k = self.c.key(400 if waiting else None)
            if k is None:  # timeout: a lone space enters insert
                if self.pending == " ":
                    self.start_insert()
                self.pending = ""
                continue
            if k == "resize":
                continue
            if self.mode == "insert":
                self.insert(k)
            else:
                self.normal(k)


def main(c):
    ed = Editor(c)
    paths = sys.argv[1:]
    for p in paths:
        ed.open(p)
    if not paths:
        ed.buffers.append(Buffer())
        ed.find_files(True)  # VimEnter -> Telescope find_files hidden=true
    else:
        ed.cur = 0
    ed.loop()


if __name__ == "__main__":
    ui.run(main, raw=True)
