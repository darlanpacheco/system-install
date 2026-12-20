#!/usr/bin/env python3

import difflib
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import cli
import files
import git
import modal
import ui

TABSTOP = 8
SCROLLOFF = 8
CONFIG_DIR = cli.config_dir("deditor")
SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2, "hint": 3}
COMMANDS = ("dd", "yy", " e", " tg", " tf", " q", " gr", " gh", " h", " df", " dg")  # multi-key commands of normal mode


# ---- Language Server Protocol client (stdio): diagnostics, hover and go-to-definition ----
# Columns are Python characters; they are converted to and from the UTF-16 units the protocol uses.
# Servers start lazily, one process per command, only if installed; messages are read on a background thread.

SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
DEBOUNCE = 0.15
TIMEOUT = 5.0


@dataclass
class Diagnostic:
    line: int
    col: int  # UTF-16 units, as sent by the server
    severity: str
    message: str
    source: str = ""


def path_to_uri(path):
    return Path(os.path.abspath(path)).as_uri()


def uri_to_path(uri):
    return urllib.parse.unquote(urllib.parse.urlparse(uri).path)


def to_utf16(line, x):
    """Python character index -> UTF-16 code units."""
    return len(line[:x].encode("utf-16-le", "surrogatepass")) // 2


def from_utf16(line, col):
    """UTF-16 code units -> Python character index."""
    units = 0
    for i, ch in enumerate(line):
        if units >= col:
            return i
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


class Client:
    """One language server process."""

    def __init__(self, name, command, root):
        self.name = name
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=root
        )
        self.failed = False
        self.legend = []  # semantic token types, in the order the server numbers them
        self.ready = threading.Event()
        self.diagnostics = {}  # path -> raw diagnostics
        self.waiting = {}  # request id -> [event, result, callback]
        self.queue = []  # notifications sent before the server was ready
        self.next_id = 0
        self.write_lock = threading.Lock()
        self.state_lock = threading.Lock()
        threading.Thread(target=self.read_loop, daemon=True).start()
        self.send_request(
            "initialize",
            {
                "processId": os.getpid(),
                "clientInfo": {"name": "deditor"},
                "rootUri": path_to_uri(root),
                "workspaceFolders": [{"uri": path_to_uri(root), "name": os.path.basename(root) or "root"}],
                "capabilities": {
                    "general": {"positionEncodings": ["utf-16"]},
                    "textDocument": {
                        "synchronization": {"didSave": True},
                        "publishDiagnostics": {},
                        "hover": {"contentFormat": ["plaintext", "markdown"]},
                        "definition": {"linkSupport": True},
                        "semanticTokens": {
                            "requests": {"full": True},
                            "tokenTypes": list(ui.LSP_TOKENS),
                            "tokenModifiers": ["declaration", "readonly", "deprecated"],
                            "formats": ["relative"],
                        },
                    },
                    "workspace": {"configuration": True, "workspaceFolders": True},
                },
            },
            callback=self.initialized,
        )

    @property
    def alive(self):
        return not self.failed and self.proc.poll() is None

    # --- wire ---

    def write(self, message):
        data = json.dumps(message).encode()
        try:
            with self.write_lock:
                self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            self.failed = True

    def read_loop(self):
        out = self.proc.stdout
        while True:
            length = None
            while True:
                line = out.readline()
                if not line:
                    self.failed = True
                    for slot in list(self.waiting.values()):
                        slot[0].set()
                    return
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            if length is None:
                continue
            try:
                self.dispatch(json.loads(out.read(length)))
            except ValueError:
                continue

    def dispatch(self, message):
        method = message.get("method")
        if method and "id" in message:  # the server asks us something
            params = message.get("params") or {}
            result = [None] * len(params.get("items", [])) if method == "workspace/configuration" else None
            self.write({"jsonrpc": "2.0", "id": message["id"], "result": result})
        elif method == "textDocument/publishDiagnostics":
            params = message["params"]
            self.diagnostics[uri_to_path(params["uri"])] = params.get("diagnostics", [])
        elif "id" in message:
            slot = self.waiting.pop(message["id"], None)
            if slot:
                slot[1] = message.get("result")
                slot[0].set()
                if slot[2]:
                    slot[2](slot[1])

    def send_request(self, method, params, callback=None):
        self.next_id += 1
        slot = [threading.Event(), None, callback]
        self.waiting[self.next_id] = slot
        self.write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.next_id, slot

    def initialized(self, result):
        provider = ((result or {}).get("capabilities") or {}).get("semanticTokensProvider") or {}
        self.legend = (provider.get("legend") or {}).get("tokenTypes", [])
        with self.state_lock:
            self.write({"jsonrpc": "2.0", "method": "initialized", "params": {}})
            self.ready.set()
            queued, self.queue = self.queue, []
            for message in queued:
                self.write(message)

    def notify(self, method, params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        with self.state_lock:
            if self.ready.is_set():
                self.write(message)
            else:
                self.queue.append(message)

    def call(self, method, params, timeout=TIMEOUT):
        """Blocking request. None if the server is not ready, died, or took too long."""
        if not self.alive or not self.ready.is_set():
            return None
        request_id, slot = self.send_request(method, params)
        slot[0].wait(timeout)
        self.waiting.pop(request_id, None)
        return slot[1]

    def stop(self):
        if self.alive and self.ready.is_set():
            self.call("shutdown", None, timeout=1)
            self.write({"jsonrpc": "2.0", "method": "exit"})
        try:
            self.proc.terminate()
            self.proc.wait(timeout=1)
        except (OSError, subprocess.SubprocessError):
            self.proc.kill()


@dataclass
class Document:
    client: Client
    language: str
    lines: list
    version: int = 1
    since: float = None  # when the unsent edit started
    tokens: dict = None  # line -> [(start, end, type)] in UTF-16 units, from the last answer of the server
    tokens_version: int = 0  # document version the tokens were asked for


class Lsp:
    """All the language servers of an editor session, one per language, started on demand."""

    def __init__(self, root, servers, filetypes):
        self.root = root
        self.servers = servers  # filetype -> command
        self.filetypes = filetypes  # file name or extension (no dot) -> filetype
        self.clients = {}  # command -> Client, or None if it could not start (one process per command)
        self.docs = {}  # path -> Document

    # --- documents ---

    def attach(self, path, lines):
        """Open the file on its language server. Returns the server name, or None if there is none."""
        if not path or path in self.docs:
            return None
        language = filetype(self.filetypes, path)
        command = self.servers.get(language)
        if not command:
            return None
        key = tuple(command)
        if key not in self.clients:
            self.clients[key] = self.start(command)
        client = self.clients[key]
        if client is None:
            return None
        self.docs[path] = Document(client, language, list(lines))
        client.notify(
            "textDocument/didOpen",
            {"textDocument": {"uri": path_to_uri(path), "languageId": language, "version": 1, "text": text_of(lines)}},
        )
        return client.name

    def start(self, command):
        if shutil.which(command[0]) is None:
            return None
        try:
            return Client(command[0], command, self.root)
        except OSError:
            return None

    def detach(self, path):
        doc = self.docs.pop(path, None)
        if doc:
            doc.client.notify("textDocument/didClose", {"textDocument": {"uri": path_to_uri(path)}})

    def sync(self, path, lines, force=False):
        """Send pending edits, after a short pause in typing (or right away with force)."""
        doc = self.docs.get(path)
        if not doc:
            return
        if lines == doc.lines:
            doc.since = None
            return
        now = time.time()
        doc.since = doc.since or now
        if force or now - doc.since >= DEBOUNCE:
            doc.version += 1
            doc.lines = list(lines)
            doc.since = None
            doc.client.notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": path_to_uri(path), "version": doc.version},
                    "contentChanges": [{"text": text_of(lines)}],
                },
            )

    def saved(self, path, lines):
        doc = self.docs.get(path)
        if doc:
            self.sync(path, lines, force=True)
            doc.client.notify("textDocument/didSave", {"textDocument": {"uri": path_to_uri(path)}})

    # --- state ---

    def server_name(self, path):
        doc = self.docs.get(path)
        return doc.client.name if doc else None

    def starting(self, path):
        doc = self.docs.get(path)
        return bool(doc) and doc.client.alive and not doc.client.ready.is_set()

    @property
    def active(self):
        """True while something may still change on its own (servers starting, edits waiting)."""
        return any(c and c.alive for c in self.clients.values())

    def diagnostics(self, path):
        doc = self.docs.get(path)
        if not doc:
            return []
        found = []
        for d in list(doc.client.diagnostics.get(path, [])):
            start = d.get("range", {}).get("start", {})
            found.append(
                Diagnostic(
                    start.get("line", 0),
                    start.get("character", 0),
                    SEVERITY.get(d.get("severity", 1), "error"),
                    d.get("message", "").strip(),
                    d.get("source", ""),
                )
            )
        return sorted(found, key=lambda d: (d.line, d.col))

    # --- semantic tokens ---

    def refresh_tokens(self, path):
        """Ask for the colors of the current version, without waiting for the answer."""
        doc = self.docs.get(path)
        if not doc or doc.tokens_version == doc.version or not doc.client.legend or not doc.client.ready.is_set():
            return
        if doc.since is not None:  # an edit is still waiting to be sent
            return
        doc.tokens_version = version = doc.version

        def done(result):
            if doc.version == version and result:
                doc.tokens = decode_tokens(result.get("data", []), doc.client.legend)

        doc.client.send_request(
            "textDocument/semanticTokens/full", {"textDocument": {"uri": path_to_uri(path)}}, callback=done
        )

    def colors(self, path, lines, y):
        """Colored spans of one line: [(start, end, pair)] in Python characters."""
        doc = self.docs.get(path)
        if not doc or not doc.tokens or len(doc.lines) != len(lines):
            return []
        spans = []
        for start, end, kind in doc.tokens.get(y, []):
            pair = ui.lsp_role(kind)
            if pair:
                spans.append((from_utf16(lines[y], start), from_utf16(lines[y], end), pair))
        return spans

    # --- requests ---

    def request(self, path, lines, method, y, x):
        doc = self.docs.get(path)
        if not doc:
            return None
        self.sync(path, lines, force=True)
        params = {
            "textDocument": {"uri": path_to_uri(path)},
            "position": {"line": y, "character": to_utf16(lines[y], x)},
        }
        return doc.client.call(method, params)

    def hover(self, path, lines, y, x):
        return hover_text(self.request(path, lines, "textDocument/hover", y, x))

    def definition(self, path, lines, y, x):
        result = self.request(path, lines, "textDocument/definition", y, x)
        if not result:
            return []
        found = []
        for loc in result if isinstance(result, list) else [result]:
            uri = loc.get("targetUri") or loc.get("uri")
            where = loc.get("targetSelectionRange") or loc.get("range") or {}
            start = where.get("start", {})
            if uri:
                found.append((uri_to_path(uri), start.get("line", 0), start.get("character", 0)))
        return found

    def shutdown(self):
        for client in self.clients.values():
            if client:
                client.stop()


def decode_tokens(data, legend):
    """The relative integer encoding of the protocol -> {line: [(start, end, type)]}."""
    found, line, col = {}, 0, 0
    for i in range(0, len(data) - 4, 5):
        dline, dcol, length, kind = data[i : i + 4]
        line += dline
        col = col + dcol if dline == 0 else dcol
        if kind < len(legend):
            found.setdefault(line, []).append((col, col + length, legend[kind]))
    return found


def text_of(lines):
    return "\n".join(lines) + "\n"


def hover_text(result):
    """Hover contents (string, MarkedString, list or MarkupContent) -> plain text."""
    if not result:
        return ""
    contents = result.get("contents")
    parts = contents if isinstance(contents, list) else [contents]
    texts = [p if isinstance(p, str) else (p or {}).get("value", "") for p in parts]
    lines = [line for line in "\n".join(texts).splitlines() if not line.strip().startswith("```")]
    return "\n".join(lines).strip()


# ---- editor ----


def load_config(explicit=None):
    """filetypes (file name or extension -> filetype), formatters (filetype -> command) and lsps (filetype -> command list).

    Looked up in: -c FILE, ~/.config/deditor/config.json, deditor.json next to this script. None found = empty.
    """
    candidates = [Path(explicit).expanduser()] if explicit else [CONFIG_DIR / "config.json", Path(__file__).resolve().with_name("deditor.json")]
    path = next((p for p in candidates if p.is_file()), None)
    if explicit and path is None:
        cli.die(f"config file not found: {explicit}")
    config = {"filetypes": {}, "formatters": {}, "lsps": {}}
    if path is None:
        return config
    try:
        data = cli.read_json(path)
        for key, kind in (("filetypes", str), ("formatters", str), ("lsps", list)):
            table = data.get(key, {})
            if not isinstance(table, dict) or not all(isinstance(v, kind) for v in table.values()):
                raise ValueError(f"'{key}' must map names to {'a list of arguments' if kind is list else 'a string'}")
            config[key] = table
    except (OSError, ValueError, AttributeError) as error:
        cli.die(f"invalid config {path}: {error}")
    return config


def filetype(table, path):
    """The filetype of a path: its file name or extension (no dot) in `filetypes`, else the extension itself."""
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    return table.get(os.path.basename(path)) or table.get(ext) or ext


def clip_set(text):
    cli.send(["wl-copy"], text)


def clip_get():
    code, out = cli.capture(["wl-paste", "--no-newline"])
    return out if code == 0 else None


def disp(line):
    return line.expandtabs(TABSTOP)


def disp_col(line, cx):
    return len(line[:cx].expandtabs(TABSTOP))


def list_files():
    """Every file under the current folder, hidden ones too; files.IGNORE (.git, node_modules...) stays out."""
    return sorted(str(p) for p in files.walk(".", True, files.IGNORE, limit=50000))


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
        self.base = git.committed(self.path)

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
                    self.signs[j] = ("┃", "diff_add")
            elif tag == "replace":
                for j in range(j1, j2):
                    self.signs[j] = ("┃", "diff_change")
            elif tag == "delete":
                self.signs[max(j1 - 1, 0)] = ("▁", "diff_delete")

    def snapshot(self):
        self.undo.append((list(self.lines), self.cy, self.cx))
        self.redo.clear()

    def clamp(self, insert=False):
        self.cy = max(0, min(self.cy, len(self.lines) - 1))
        limit = len(self.lines[self.cy]) - (0 if insert else 1)
        self.cx = max(0, min(self.cx, limit))

    def save(self, formatters, filetypes):
        if not self.path:
            return "E32: No file name"
        fmt = formatters.get(filetype(filetypes, self.path))
        if fmt:
            cmd = shlex.split(fmt.replace("%:p", os.path.abspath(self.path)))
            code, out = cli.capture(cmd, "\n".join(self.lines) + "\n")
            if code == 0 and out:
                self.lines = out.splitlines() or [""]
                self.clamp()
        with open(self.path, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.saved = list(self.lines)
        self.load_git_base()
        return f'"{self.name}" {len(self.lines)}L written'


class Editor:
    def __init__(self, c, config):
        self.c = c
        self.formatters = config["formatters"]
        self.filetypes = config["filetypes"]
        self.lsp = Lsp(git.root() or os.getcwd(), config["lsps"], self.filetypes)
        self.buffers = []
        self.cur = 0
        self.vim = modal.Modal(insert_keys=(), commands=COMMANDS, tap_insert=" ")  # tap Space = insert, Esc = normal
        self.msg = ""
        self.search = ""
        self.running = True
        self.reg = ""

    @property
    def buf(self):
        return self.buffers[self.cur]

    def open(self, path):
        path = os.path.abspath(path)
        for i, b in enumerate(self.buffers):
            if b.path == path:
                self.cur = i
                return
        only = self.buffers[0] if len(self.buffers) == 1 else None
        b = Buffer(path)
        self.lsp.attach(b.path, b.lines)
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
        self.lsp.detach(self.buf.path)
        del self.buffers[self.cur]
        if not self.buffers:
            self.buffers.append(Buffer())
        self.cur = min(self.cur, len(self.buffers) - 1)

    def switch(self, step):
        self.cur = (self.cur + step) % len(self.buffers)

    def draw(self):
        c, b = self.c, self.buf
        rows, cols = c.size()
        height = rows - 1
        b.update_signs()
        gutter = 2 if b.base is not None else 0
        width = max(cols - gutter, 1)

        def nrows(i):
            return max(1, -(-len(disp(b.lines[i])) // width))

        b.top = min(b.top, b.cy)
        b.top = min(b.top, max(0, b.cy - SCROLLOFF))
        last = min(len(b.lines) - 1, b.cy + SCROLLOFF)
        while b.top < b.cy and sum(nrows(i) for i in range(b.top, last + 1)) > height:
            b.top += 1

        c.clear()
        diags = {}
        for d in sorted(self.lsp.diagnostics(b.path), key=lambda d: -SEVERITY_RANK[d.severity]):
            diags[d.line] = d
        row, cursor = 0, (0, gutter)
        i = b.top
        while row < height and i < len(b.lines):
            text = disp(b.lines[i])
            spans = self.token_spans(b, i)
            chunks = [text[k : k + width] for k in range(0, max(len(text), 1), width)]
            attr = ui.style("cursorline") if i == b.cy else 0
            for n, chunk in enumerate(chunks):
                if row >= height:
                    break
                if i == b.cy:
                    c.put(row, 0, " " * cols, attr)
                if n == 0 and i in b.signs:
                    ch, cp = b.signs[i]
                    c.put(row, 0, ch, ui.style(cp))
                c.put(row, gutter, chunk, attr)
                for a, z, pair in spans:
                    a, z = max(a, n * width), min(z, n * width + len(chunk))
                    if a < z:
                        c.put(row, gutter + a - n * width, chunk[a - n * width : z - n * width], ui.style(pair, online=i == b.cy))
                if n == len(chunks) - 1 and i in diags:
                    d = diags[i]
                    free = cols - gutter - len(chunk) - 3
                    if free >= 8:
                        message = ui.clip(d.message.splitlines()[0], free)
                        c.put(row, gutter + len(chunk) + 2, message, ui.style(d.severity))
                row += 1
            if i == b.cy:
                col = disp_col(b.lines[i], b.cx)
                cursor = (row - len(chunks) + col // width, gutter + col % width)
            i += 1
        while row < height:
            c.put(row, 0, "~", ui.style("filler"))
            row += 1

        status = self.msg or self.vim.label
        self.vim.draw(c, height, cols)  # the count being typed, at the end of the row
        c.put(height, 0, status[: cols - 1])
        c.cursor(min(cursor[0], height - 1), min(cursor[1], cols - 1))
        c.refresh()

    def token_spans(self, b, i):
        """Semantic colors of line i moved to display columns (tabs expanded)."""
        spans = ui.syntax_spans(b.path, b.lines).get(i, []) + self.lsp.colors(b.path, b.lines, i)  # LSP over syntax
        return ui.shift(b.lines[i], spans)

    def write(self, name=""):
        b = self.buf
        if name:
            self.lsp.detach(b.path)
            b.path = os.path.abspath(name)
        self.msg = b.save(self.formatters, self.filetypes)
        if b.path:
            self.lsp.attach(b.path, b.lines)
            self.lsp.saved(b.path, b.lines)

    def read_line(self, prompt):
        return ui.prompt(self.c, prompt)

    def pick(self, title, items, preview=None):
        return ui.pick(self.c, title, items, preview=preview, background=self.draw)

    def find_files(self):
        path = self.pick("Find Files", list_files(), ui.file_preview)
        if path:
            self.open(path)

    def git_status(self):
        items = git.status()
        if not items:
            self.msg = "Nothing in git status"
            return
        path = self.pick("Git Status", items, ui.diff_preview)
        if path:
            self.open(path)

    def terminal(self):
        with self.c.suspend():
            cli.run([os.environ.get("SHELL", "/bin/sh")])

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
            self.write(arg)
        elif name in ("wq", "x"):
            self.write()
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

    def handle(self, event):
        insert = self.vim.mode == modal.INSERT
        if event.kind == "mode":
            self.start_insert() if event.value == modal.INSERT else self.leave_insert()
        elif event.kind == "move":
            self.move(event.value, event.count)
        elif event.kind == "text":
            self.insert_text(event.value)
        elif insert:
            self.insert_key(event.value)
        else:
            self.msg = ""
            self.command_key(event.value)

    def move(self, action, times=1):
        b = self.buf
        insert = self.vim.mode == modal.INSERT
        if action in ("left", "right"):
            b.cx += times if action == "right" else -times
            b.clamp(insert)
            b.want = b.cx
        elif action in ("up", "down"):
            b.cy = max(0, min(b.cy + (times if action == "down" else -times), len(b.lines) - 1))
            b.cx = b.want
            b.clamp(insert)

    def command_key(self, seq):
        b = self.buf
        line = b.lines[b.cy]
        if seq == "^":
            b.cx = len(line) - len(line.lstrip())
            b.want = b.cx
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
        elif seq == " e":
            self.find_files()
        elif seq == " tg":
            self.git_status()
        elif seq == " tf":
            self.terminal()
        elif seq == " q":
            self.close_buffer()
        elif seq == " gr":
            self.reset_hunk()
        elif seq == " gh":
            self.preview_hunk()
        elif seq == " h":
            self.hover()
        elif seq == " df":
            self.definition()
        elif seq == " dg":
            self.diagnostic_list()

    def hunk_at_cursor(self):
        """(i1, i2, j1, j2): base lines i1:i2 became buffer lines j1:j2. None if the cursor is not on a change."""
        b = self.buf
        if b.base is None or b.cy not in b.signs:
            return None
        sm = difflib.SequenceMatcher(None, b.base, b.lines, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "equal" and (j1 <= b.cy < max(j2, j1 + 1) or (tag == "delete" and b.cy == j1 - 1)):
                return i1, i2, j1, j2
        return None

    def reset_hunk(self):
        b = self.buf
        hunk = self.hunk_at_cursor()
        if hunk:
            i1, i2, j1, j2 = hunk
            b.snapshot()
            b.lines[j1:j2] = b.base[i1:i2]
            if not b.lines:
                b.lines = [""]
            b.cy = min(j1, len(b.lines) - 1)
            b.clamp()

    def preview_hunk(self):
        hunk = self.hunk_at_cursor()
        if not hunk:
            self.msg = "No hunk under the cursor"
            return
        i1, i2, j1, j2 = hunk
        b = self.buf
        text = "\n".join([f"- {line}" for line in b.base[i1:i2]] + [f"+ {line}" for line in b.lines[j1:j2]])
        ui.popup(self.c, "hunk", text)

    # --- language server ---

    def lsp_ready(self):
        b = self.buf
        if self.lsp.server_name(b.path) is None:
            self.msg = "No language server for this file"
        elif self.lsp.starting(b.path):
            self.msg = f"{self.lsp.server_name(b.path)} is still starting"
        else:
            return True
        return False

    def goto(self, path, line, col):
        self.open(path)
        b = self.buf
        b.cy = max(0, min(line, len(b.lines) - 1))
        b.cx = b.want = from_utf16(b.lines[b.cy], col)
        b.clamp()

    def hover(self):
        b = self.buf
        if not self.lsp_ready():
            return
        text = self.lsp.hover(b.path, b.lines, b.cy, b.cx)
        if text:
            ui.popup(self.c, "hover", text)
        else:
            self.msg = "No hover information"

    def definition(self):
        b = self.buf
        if not self.lsp_ready():
            return
        found = self.lsp.definition(b.path, b.lines, b.cy, b.cx)
        if len(found) > 1:
            choice = self.pick("Definitions", [(f"{os.path.relpath(p)}:{y + 1}", i) for i, (p, y, _) in enumerate(found)], lambda i: self.location_preview(*found[i][:2]))
            found = [] if choice is None else [found[choice]]
        if found:
            self.goto(*found[0])
        elif not self.msg:
            self.msg = "No definition found"

    def location_preview(self, path, y):
        for b in self.buffers:
            if b.path == path:
                return ui.around(b.lines, y)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return ui.around(f.read().splitlines(), y)
        except OSError:
            return ["[cannot read]"]

    def diagnostic_list(self):
        b = self.buf
        found = self.lsp.diagnostics(b.path)
        if not found:
            self.msg = "No diagnostics"
            return
        choice = self.pick("Diagnostics", [(f"{d.line + 1}: [{d.severity}] {d.message.splitlines()[0]}", i) for i, d in enumerate(found)], lambda i: ui.around(b.lines, found[i].line))
        if choice is not None:
            self.goto(b.path, found[choice].line, found[choice].col)

    def start_insert(self):
        self.buf.snapshot()

    def leave_insert(self):
        b = self.buf
        if b.undo and b.undo[-1][0] == b.lines:
            b.undo.pop()
        b.cx -= 1
        b.clamp()
        b.want = b.cx

    def insert_text(self, ch):
        b = self.buf
        line = b.lines[b.cy]
        b.lines[b.cy] = line[: b.cx] + ch + line[b.cx :]
        b.cx += 1
        b.want = b.cx

    def insert_key(self, k):
        b = self.buf
        line = b.lines[b.cy]
        if k == "ctrl-v":
            k = self.c.key()
            if k and len(k) == 1:
                self.insert_text(k)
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
        b.want = b.cx

    def loop(self):
        while self.running:
            self.lsp.sync(self.buf.path, self.buf.lines)
            self.lsp.refresh_tokens(self.buf.path)
            self.draw()
            wait = self.vim.wait
            k = self.c.key(wait or (150 if self.lsp.active else None))
            if k == "resize":
                continue
            event = (self.vim.timeout() if wait else None) if k is None else self.vim.feed(k)
            if event:
                self.handle(event)


def main(c, paths, config):
    """paths: files to open, or one folder: the Find Files list of that folder."""
    ed = Editor(c, config)
    try:
        folder = next((p for p in paths if p.is_dir()), None)
        if folder:
            os.chdir(folder)
        for p in paths:
            if p is not folder:
                ed.open(str(p))
        if not ed.buffers:
            ed.buffers.append(Buffer())
            ed.find_files()
        ed.cur = 0
        ed.loop()
    finally:
        ed.lsp.shutdown()


if __name__ == "__main__":
    args = cli.parse("Modal editor modeled on my Neovim setup.", "input", "config", many=("input",), required=("input",))
    config = load_config(args.config)
    piped = "-" in args.input  # `ls | deditor -i -`: the paths come from the pipe, the keys from the terminal
    paths = []
    for value in args.input:
        paths += [cli.path(line, "any") for line in cli.stdin_lines()] if value == "-" else [cli.path(value)]
    ui.run(lambda c: main(c, paths, config), raw=True, tty=piped)
