#!/usr/bin/env python3

import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import module_cli
import module_files
import module_git
import module_modal
import module_ui

TABSTOP = 8
SCROLLOFF = 8
CONFIG_DIR = module_cli.config_dir("deditor")
SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2, "hint": 3}
COMMANDS = ("dd", "yy", " e", " tg", " tf", " q", " gr", " gh", " h", " df", " dg")  # multi-key commands of normal mode


# ---- patterns and ":" lines (Python regex; \< \> are word edges, like Vim) ----
ADDRESS = r"(?:\d+|\.|\$)?(?:[+-]\d*)*"
EX_LINE = re.compile(rf"\s*(%|{ADDRESS}(?:\s*,\s*{ADDRESS})?)\s*([A-Za-z]+|!)?(!?)(.*)", re.S)


def compile_pattern(pattern, flags=""):
    """Smart case (a capital letter makes it exact), unless the flags `i` / `I` say. Raises re.error."""
    pattern = pattern.replace(r"\<", r"\b").replace(r"\>", r"\b")
    ignore = "i" in flags or ("I" not in flags and pattern == pattern.lower())
    return re.compile(pattern, re.IGNORECASE if ignore else 0)


def split_fields(text, count):
    """"/a/b/g" -> ["a", "b", "g"]: the first character separates; escaped with "\\" it is itself."""
    sep, parts, current, i = text[0], [], "", 1
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            current += text[i + 1] if text[i + 1] == sep else text[i : i + 2]
            i += 2
            continue
        if text[i] == sep and len(parts) < count - 1:
            parts.append(current)
            current = ""
        else:
            current += text[i]
        i += 1
    parts.append(current)
    return parts + [""] * (count - len(parts))


def expansion(template, match):
    """The replacement of `:s`: & or \\0 the whole match, \\1.. the groups, \\r or \\n a new line, \\t a tab."""
    def one(token):
        text = token.group(0)
        if text == "&":
            return match.group(0)
        c = text[1]
        if c.isdigit():
            return match.group(int(c)) or ""
        return {"r": "\n", "n": "\n", "t": "\t"}.get(c, c)

    return re.sub(r"\\.|&", one, template)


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
                            "tokenTypes": list(module_ui.LSP_TOKENS),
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
            pair = module_ui.lsp_role(kind)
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
        module_cli.die(f"config file not found: {explicit}")
    config = {"filetypes": {}, "formatters": {}, "lsps": {}}
    if path is None:
        return config
    try:
        data = module_cli.read_json(path)
        for key, kind in (("filetypes", str), ("formatters", str), ("lsps", list)):
            table = data.get(key, {})
            if not isinstance(table, dict) or not all(isinstance(v, kind) for v in table.values()):
                raise ValueError(f"'{key}' must map names to {'a list of arguments' if kind is list else 'a string'}")
            config[key] = table
    except (OSError, ValueError, AttributeError) as error:
        module_cli.die(f"invalid config {path}: {error}")
    return config


def filetype(table, path):
    """The filetype of a path: its file name or extension (no dot) in `filetypes`, else the extension itself."""
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    return table.get(os.path.basename(path)) or table.get(ext) or ext


def clip_set(text):
    module_cli.send(["wl-copy"], text)


def clip_get():
    code, out = module_cli.capture(["wl-paste", "--no-newline"])
    return out if code == 0 else None


def disp(line):
    return line.expandtabs(TABSTOP)


def disp_col(line, cx):
    return len(line[:cx].expandtabs(TABSTOP))


def list_files():
    """Every file under the current folder, hidden ones too; files.IGNORE (.git, node_modules...) stays out."""
    return sorted(str(p) for p in module_files.walk(".", True, module_files.IGNORE, limit=50000))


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
        self.base = module_git.committed(self.path)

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
            code, out = module_cli.capture(cmd, "\n".join(self.lines) + "\n")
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
        self.lsp = Lsp(module_git.root() or os.getcwd(), config["lsps"], self.filetypes)
        self.buffers = []
        self.cur = 0
        self.vim = module_modal.Modal(insert_keys=(), commands=COMMANDS, tap_insert=" ", lines=":/?")  # tap Space = insert
        self.msg = ""
        self.search, self.direction, self.hlsearch = "", 1, False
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
            matches = module_ui.shift(b.lines[i], [(m.start(), m.end(), None) for m in self.matches(b.lines[i])])
            chunks = [text[k : k + width] for k in range(0, max(len(text), 1), width)]
            attr = module_ui.style("cursorline") if i == b.cy else 0
            for n, chunk in enumerate(chunks):
                if row >= height:
                    break
                if i == b.cy:
                    c.put(row, 0, " " * cols, attr)
                if n == 0 and i in b.signs:
                    ch, cp = b.signs[i]
                    c.put(row, 0, ch, module_ui.style(cp))
                c.put(row, gutter, chunk, attr)
                for a, z, pair in spans:
                    a, z = max(a, n * width), min(z, n * width + len(chunk))
                    if a < z:
                        c.put(row, gutter + a - n * width, chunk[a - n * width : z - n * width], module_ui.style(pair, online=i == b.cy))
                for a, z, _ in matches:
                    a, z = max(a, n * width), min(z, n * width + len(chunk))
                    if a < z:
                        c.put(row, gutter + a - n * width, chunk[a - n * width : z - n * width], module_ui.found())
                if n == len(chunks) - 1 and i in diags:
                    d = diags[i]
                    free = cols - gutter - len(chunk) - 3
                    if free >= 8:
                        message = module_ui.clip(d.message.splitlines()[0], free)
                        c.put(row, gutter + len(chunk) + 2, message, module_ui.style(d.severity))
                row += 1
            if i == b.cy:
                col = disp_col(b.lines[i], b.cx)
                cursor = (row - len(chunks) + col // width, gutter + col % width)
            i += 1

        typed = self.vim.command_line  # here the ":" line is on the left, like Vim
        status = typed or self.msg or self.vim.label
        if typed:
            cursor = (height, len(typed))
        else:
            self.vim.draw(c, height, cols)  # the count being typed, at the end of the row
        c.put(height, 0, status[: cols - 1])
        c.cursor(min(cursor[0], height), min(cursor[1], cols - 1))
        c.refresh()

    def matches(self, line):
        """What the last search finds in a line, while it is being shown (`:noh` hides it)."""
        if not self.hlsearch or not self.search:
            return []
        try:
            return [m for m in compile_pattern(self.search).finditer(line) if m.end() > m.start()]
        except re.error:
            return []

    def token_spans(self, b, i):
        """Semantic colors of line i moved to display columns (tabs expanded)."""
        spans = module_ui.syntax_spans(b.path, b.lines).get(i, []) + self.lsp.colors(b.path, b.lines, i)  # LSP over syntax
        return module_ui.shift(b.lines[i], spans)

    def write(self, name=""):
        b = self.buf
        if name:
            self.lsp.detach(b.path)
            b.path = os.path.abspath(name)
        self.msg = b.save(self.formatters, self.filetypes)
        if b.path:
            self.lsp.attach(b.path, b.lines)
            self.lsp.saved(b.path, b.lines)

    def pick(self, title, items, preview=None):
        return module_ui.pick(self.c, title, items, preview=preview, background=self.draw)

    def find_files(self):
        path = self.pick("Find Files", list_files(), module_ui.file_preview)
        if path:
            self.open(path)

    def git_status(self):
        items = module_git.status()
        if not items:
            self.msg = "Nothing in git status"
            return
        path = self.pick("Git Status", items, module_ui.diff_preview)
        if path:
            self.open(path)

    def terminal(self):
        with self.c.suspend():
            module_cli.run([os.environ.get("SHELL", "/bin/sh")])

    def command(self, cmd):
        self.msg = ""
        span, name, bang, arg = EX_LINE.fullmatch(cmd).groups()
        try:
            self.run_command(cmd, span.replace(" ", ""), name or "", bool(bang), arg)
        except re.error as error:
            self.msg = f"E383: Invalid pattern: {error}"
        except (ValueError, IndexError, OSError) as error:
            self.msg = f"E: {error}"

    def address(self, text):
        """"12", ".", "$", ".+3", "$-1" -> a line index."""
        b = self.buf
        base = re.match(r"\d+|\.|\$", text)
        word = base.group(0) if base else "."
        line = b.cy if word == "." else len(b.lines) - 1 if word == "$" else int(word) - 1
        for sign, amount in re.findall(r"([+-])(\d*)", text[len(base.group(0)) if base else 0 :]):
            line += int(amount or 1) * (1 if sign == "+" else -1)
        return max(0, min(line, len(b.lines) - 1))

    def line_range(self, span, default=None):
        """(first, last) line indexes of "%", "3", "3,8", ".,$"; `default` or the cursor line when empty."""
        if span == "%":
            return 0, len(self.buf.lines) - 1
        if not span:
            return default or (self.buf.cy, self.buf.cy)
        first, comma, last = span.partition(",")
        first = self.address(first)
        last = self.address(last) if comma else first
        return min(first, last), max(first, last)

    def run_command(self, cmd, span, name, force, arg):
        b = self.buf
        word = arg.strip()
        whole = (0, len(b.lines) - 1)
        if not name:
            if span:  # ":42", ":$", ":.+5"
                b.cy, b.cx = self.line_range(span)[1], 0
                b.clamp()
            elif cmd:
                self.msg = f"E492: Not an editor command: {cmd}"
        elif name == "w":
            self.write(word)
        elif name in ("wa", "wqa", "xa"):
            current = self.cur
            for self.cur in range(len(self.buffers)):
                if self.buf.modified:
                    self.write()
            self.cur = current
            if name != "wa":
                self.try_quit(force)
        elif name in ("wq", "x"):
            self.write()
            self.try_quit(force)
        elif name in ("q", "qa"):
            self.try_quit(force)
        elif name == "bd":
            self.close_buffer(force)
        elif name == "bn":
            self.switch(1)
        elif name == "bp":
            self.switch(-1)
        elif name == "e" and word:
            self.open(word)
        elif name in ("noh", "nohlsearch"):
            self.hlsearch = False
        elif name == "s":
            self.substitute(*self.line_range(span), arg)
        elif name in ("g", "v"):
            self.global_command(*self.line_range(span, whole), arg, invert=force or name == "v")
        elif name in ("d", "y"):
            self.delete_lines(list(range(*self.bounds(span))), name == "y")
        elif name == "sort":
            self.sort_lines(*self.line_range(span, whole), reverse=force, flags=word)
        elif name == "!":
            self.shell(span, arg)
        else:
            self.msg = f"E492: Not an editor command: {cmd}"

    def bounds(self, span):
        first, last = self.line_range(span)
        return first, last + 1

    def delete_lines(self, rows, only_copy=False):
        """:d and :y (and :g/x/d): the lines go to the register and the clipboard."""
        b = self.buf
        if not rows:
            return
        self.yank("".join(b.lines[i] + "\n" for i in rows))
        if only_copy:
            self.msg = f"{len(rows)} lines yanked"
            return
        b.snapshot()
        gone = set(rows)
        b.lines = [line for i, line in enumerate(b.lines) if i not in gone] or [""]
        b.cy, b.cx = rows[0], 0
        b.clamp()
        self.msg = f"{len(rows)} fewer lines"

    def substitute(self, first, last, arg, only=None):
        """:[range]s/pattern/replacement/[g i I n]. An empty pattern is the last search. only: the lines of a :g."""
        b = self.buf
        if not arg or arg[0].isalnum() or arg[0].isspace():
            raise ValueError("use :s/pattern/replacement/flags")
        pattern, template, flags = split_fields(arg, 3)
        flags = flags.strip()
        if set(flags) - set("giIn"):
            raise ValueError(f"unknown flags: {flags} (there are g, i, I, n)")
        pattern = pattern or self.search
        if not pattern:
            raise ValueError("no previous pattern")
        rx = compile_pattern(pattern, flags)
        self.search, self.hlsearch = pattern, True
        total, changed, out = 0, 0, []
        for i, line in enumerate(b.lines):
            new, count = line, 0
            if first <= i <= last and (only is None or i in only):
                new, count = rx.subn(lambda m: expansion(template, m), line, count=0 if "g" in flags else 1)
            total += count
            changed += bool(count)
            out += new.split("\n") if count else [line]
            if count:
                where = len(out) - 1
        if not total:
            self.msg = f"E486: Pattern not found: {pattern}"
            return
        if "n" not in flags:  # n: only count them
            b.snapshot()
            b.lines, b.cy, b.cx = out, where, 0
            b.clamp()
        self.msg = f"{total} {'matches' if 'n' in flags else 'substitutions'} on {changed} lines"

    def global_command(self, first, last, arg, invert=False):
        """:g/pattern/cmd runs cmd (d, y or s) on the lines that match; :v (or :g!) on those that do not."""
        b = self.buf
        if not arg or arg[0].isalnum() or arg[0].isspace():
            raise ValueError("use :g/pattern/command")
        pattern, action = split_fields(arg, 2)
        pattern = pattern or self.search
        rx = compile_pattern(pattern)
        rows = [i for i in range(first, last + 1) if bool(rx.search(b.lines[i])) != invert]
        action = action.strip()
        if not rows:
            self.msg = f"E486: Pattern not found: {pattern}"
        elif action in ("d", "y"):
            self.search = pattern
            self.delete_lines(rows, action == "y")
        elif action.startswith("s"):
            self.search = pattern  # ":g/x/s//y/" replaces what :g found
            self.substitute(first, last, action[1:], only=set(rows))
        else:
            self.search, self.hlsearch = pattern, True
            b.cy, b.cx = rows[0], 0
            self.msg = f"{len(rows)} lines match (there are :g/.../d, y and s)"

    def sort_lines(self, first, last, reverse=False, flags=""):
        """:sort, :sort! (reversed), :sort u (no repeats), :sort n (by the first number)."""
        b = self.buf
        part = b.lines[first : last + 1]
        number = lambda line: int((re.search(r"-?\d+", line) or [0])[0])
        new = sorted(part, key=number if "n" in flags else None, reverse=reverse)
        if "u" in flags:
            new = list(dict.fromkeys(new))
        b.snapshot()
        b.lines[first : last + 1] = new
        b.clamp()

    def shell(self, span, command):
        """:!cmd shows what it prints; :[range]!cmd passes those lines through it (:%!sort, :%!jq .)."""
        b = self.buf
        if not command.strip():
            raise ValueError("use :!command")
        if not span:
            _, out = module_cli.capture(["sh", "-c", f"exec 2>&1\n{command}"])
            module_ui.popup(self.c, f"!{command.strip()}", out or "(no output)")
            return
        first, last = self.line_range(span)
        code, out = module_cli.capture(["sh", "-c", command], "\n".join(b.lines[first : last + 1]) + "\n")
        if code != 0:
            self.msg = f"E: '{command.strip()}' failed (code {code}), nothing changed"
            return
        b.snapshot()
        b.lines[first : last + 1] = out.splitlines()
        b.lines = b.lines or [""]
        b.cy, b.cx = first, 0
        b.clamp()

    def try_quit(self, force):
        if not force and any(x.modified for x in self.buffers):
            self.msg = "E37: No write since last change (add ! to override)"
        else:
            self.running = False

    def find(self, pattern, step=1):
        """Move to the next (step 1) or previous (-1) match, going around the file."""
        b = self.buf
        if not pattern:
            return
        try:
            rx = compile_pattern(pattern)
        except re.error as error:
            self.msg = f"E383: Invalid pattern: {error}"
            return
        self.hlsearch = True
        n = len(b.lines)
        for off in range(n + 1):
            y = (b.cy + step * off) % n
            found = [m.start() for m in rx.finditer(b.lines[y])]
            if off == 0:
                found = [x for x in found if (x > b.cx if step == 1 else x < b.cx)]
            if found:
                x = found[0] if step == 1 else found[-1]
                b.cy, b.cx, b.want = y, x, x
                b.clamp()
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
        insert = self.vim.mode == module_modal.INSERT
        if event.kind == "mode":
            self.start_insert() if event.value == module_modal.INSERT else self.leave_insert()
        elif event.kind == "move":
            self.move(event.value, event.count)
        elif event.kind == "text":
            self.insert_text(event.value)
        elif event.kind == "command":
            self.command(event.value)
        elif event.kind == "search":
            self.msg = ""
            self.search, self.direction = event.value, event.count
            self.find(self.search, self.direction)
        elif insert:
            self.insert_key(event.value)
        else:
            self.msg = ""
            self.command_key(event.value)

    def move(self, action, times=1):
        b = self.buf
        insert = self.vim.mode == module_modal.INSERT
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
        elif seq == "n":
            self.find(self.search, self.direction)
        elif seq == "N":
            self.find(self.search, -self.direction)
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
        module_ui.popup(self.c, "hunk", text)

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
            module_ui.popup(self.c, "hover", text)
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
                return module_ui.around(b.lines, y)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return module_ui.around(f.read().splitlines(), y)
        except OSError:
            return ["[cannot read]"]

    def diagnostic_list(self):
        b = self.buf
        found = self.lsp.diagnostics(b.path)
        if not found:
            self.msg = "No diagnostics"
            return
        choice = self.pick("Diagnostics", [(f"{d.line + 1}: [{d.severity}] {d.message.splitlines()[0]}", i) for i, d in enumerate(found)], lambda i: module_ui.around(b.lines, found[i].line))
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
    args = module_cli.parse("Modal editor modeled on my Neovim setup.", "input", "config", many=("input",), required=("input",))
    config = load_config(args.config)
    piped = "-" in args.input  # `ls | deditor -i -`: the paths come from the pipe, the keys from the terminal
    paths = []
    for value in args.input:
        paths += [module_cli.path(line, "any") for line in module_cli.stdin_lines()] if value == "-" else [module_cli.path(value)]
    module_ui.run(lambda c: main(c, paths, config), raw=True, tty=piped)
