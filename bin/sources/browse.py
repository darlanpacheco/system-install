"""Tree of every source, for any UI. Knows nothing about curses.

Virtual paths:  @sources                      the sources
                @sources/<source>             what was already downloaded (local, no network)
                @sources/<source>/@find-<q>   results of a search (network, only when asked)
                .../<result>                  the files of one result (network)
`search` and `children` of a result use the network: call them when the user asks, never from the draw loop.
"""
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from . import discover
from .base import slugify

ROOT = Path("@sources")
FOLDER, FILE, MORE, SAVED = "folder", "file", "more", "saved"
FIND = "@find-"


@dataclass
class Node:
    name: str
    path: Path
    kind: str
    label: str = ""
    info: str = ""


def is_virtual(path):
    return Path(path).parts[:1] == (ROOT.name,)


def source_of(path):
    """The source name a virtual path belongs to ("" for the root)."""
    parts = Path(path).parts
    return parts[1] if len(parts) > 1 else ""


class Browser:
    def __init__(self, library):
        self.library = Path(library)
        self.factories = discover()
        self.live = {}      # source name -> instance (one session each)
        self.queries = {}   # search path -> (source name, text)
        self.found = {}     # search path -> [Result]
        self.pages = {}     # search path -> pages loaded
        self.items = {}     # result path -> (source, Result)
        self.files = {}     # file path -> (source, Result, RemoteFile)

    def source(self, name):
        if name not in self.live:
            self.live[name] = self.factories[name]()
        return self.live[name]

    def can_search(self, name):
        return bool(name) and getattr(self.source(name), "searchable", False)

    def children(self, path):
        path = Path(path)
        if path in self.queries:
            return self.results(path)
        if path in self.items:
            return self.list_files(path)
        parts = path.parts
        if len(parts) == 1:
            return [Node(n, ROOT / n, FOLDER, self.source(n).description) for n in sorted(self.factories)]
        if len(parts) == 2:
            return self.saved(path, parts[1])
        return []

    def saved(self, path, name):
        """What is already on disk for a source: <library>/downloads/<source>/<item>/<file>."""
        base = self.library / "downloads" / name
        nodes = []
        for file in sorted(base.rglob("*")) if base.is_dir() else []:
            if file.is_file() and file.suffix != ".part":
                nodes.append(Node(file.parent.name if file.parent != base else file.stem,
                                  path / slugify(str(file.relative_to(base))), SAVED, file.suffix.lstrip("."), str(file)))
        return nodes

    def search(self, name, text):
        """Run a search now (network). Returns the virtual path of its results."""
        path = ROOT / name / (FIND + slugify(text))
        self.queries[path] = (name, text)
        self.found[path], self.pages[path] = [], 0
        try:
            self.more(path)
        except Exception:
            del self.queries[path]
            raise
        return path

    def more(self, path):
        """Next page of a search."""
        name, text = self.queries[Path(path)]
        page = self.pages[Path(path)] + 1
        found = self.source(name).search(text, page)
        known = {r.url for r in self.found[Path(path)]}
        self.found[Path(path)] += [r for r in found if r.url not in known]
        self.pages[Path(path)] = page

    def results(self, path):
        name, _ = self.queries[path]
        nodes = []
        for result in self.found[path]:
            parsed = urllib.parse.urlparse(result.url)
            node_path = path / slugify(parsed.netloc + parsed.path)
            self.items[node_path] = (self.source(name), result)
            nodes.append(Node(result.title, node_path, FOLDER, result.author, result.summary))
        if nodes:
            nodes.append(Node(f"… more (page {self.pages[path] + 1})", path / "@more", MORE))
        return nodes

    def list_files(self, path):
        source, result = self.items[path]
        result, files = source.files(result.url)
        nodes = []
        for file in files:
            node_path = path / file.id
            self.files[node_path] = (source, result, file)
            nodes.append(Node(file.name, node_path, FILE, ", ".join(sorted(file.platforms)), file.size))
        return nodes

    def download(self, path, progress=None, stage=None):
        source, result, file = self.files[Path(path)]
        return source.fetch(self.library, result, file, progress, stage)
