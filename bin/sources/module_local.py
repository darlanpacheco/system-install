"""A source that is a folder already on a disk (a dump): nothing is downloaded, the file is copied.

Declared in sources/sites/<name>.json with a "local" block (see sites/minerva.json):
    "local": {"root": "...", "cores": "...",   (relative paths start at the library)
              "platforms": {"<platform>": {"folder": "<under root>", "as": ".ext", "extract": "ext", "sets": true}}}

  as       extension the frontend runs; for a zip kept as it is, the zip is only renamed to it
  extract  the zip holds a rom with this extension: unpack it (pipeline) instead of renaming
  sets     arcade romsets: list a zip only if <cores>/<platform>/sets.zig knows it and every rom of the
           set (size and crc) is inside that one zip (cores do not merge a clone with its parent)
  needs    with sets: kinds of rom (the core's own numbers) a set must list; a set that lists only what
           differs from its parent has no code or sprites of its own and the core cannot load it
"""
import re
import threading
import urllib.parse
import zipfile
import zlib
from pathlib import Path

import module_cli

from .module_base import RemoteFile, Result, Source, slugify
from .module_net import Session

PAGE = 50


def core_sets(cores, platform):
    """{set name: [(size, crc, kind)]} of what a core knows (its sets.zig is the one list)."""
    text = (Path(cores) / platform / "sets.zig").read_text()
    head, tail = text.split("pub const sets", 1)
    roms = [(int(size, 16), int(crc, 16), int(kind)) for size, crc, kind in
            re.findall(r"\.size = (0x[0-9a-fA-F]+), \.crc = (0x[0-9a-fA-F]+), \.kind = (\d+)", head)]
    return {name: roms[int(first):int(first) + int(count)]
            for name, first, count in re.findall(r'\.name = "([^"]+)", \.first = (\d+), \.count = (\d+)', tail)}


def complete(path, wanted):
    try:
        with zipfile.ZipFile(path) as archive:
            have = {(i.file_size, i.CRC) for i in archive.infolist()}
    except (OSError, zipfile.BadZipFile):
        return False
    return all(rom[:2] in have for rom in wanted)


class LocalSource(Source):
    searchable = True

    def __init__(self, spec, library=None):
        self.name = spec["name"]
        self.description = spec.get("description", "")
        local = spec["local"]
        base = Path(library or ".")
        self.root = base / Path(local["root"]).expanduser()  # an absolute path stays as it is
        self.cores = base / Path(local.get("cores", "")).expanduser()
        self.platforms = local["platforms"]
        self.session = Session()  # the copy is a file:// read, which Session.download handles like any url
        self.index = {}
        self.lock = threading.Lock()  # the background warm-up and a search never index the same platform at once
        self.warming = False
        self.cache = module_cli.cache_dir("arcadia") / f"{self.name}-checked.json"
        self.checked, self.dirty = module_cli.load_json(self.cache), False

    def warm(self):
        """Index every platform now (run it in a thread when the program starts): the first search is the slow
        one, because it opens the arcade zips, and by then it is already done."""
        self.warming = True
        try:
            for platform in self.platforms:
                self.names(platform)
        except (OSError, RuntimeError, ValueError):
            pass  # the same error comes out of the search, where it can be shown
        finally:
            self.warming = False

    def names(self, platform):
        with self.lock:
            return self.names_locked(platform)

    def names_locked(self, platform):
        if platform not in self.index:
            rule = self.platforms[platform]
            folder = self.root / rule["folder"]
            if not folder.is_dir():
                raise RuntimeError(f"{self.name}: {folder} not found")
            found = sorted(p.name for p in folder.iterdir() if p.suffix.lower() == ".zip")
            if rule.get("sets"):
                known = core_sets(self.cores, platform)
                needs = set(rule.get("needs", []))
                found = [n for n in found if n[:-4] in known and needs <= {r[2] for r in known[n[:-4]]}
                         and self.is_complete(platform, folder / n, known[n[:-4]])]
                self.save_checked()
            self.index[platform] = found
        return self.index[platform]

    def is_complete(self, platform, path, wanted):
        """`complete`, remembered on disk by file name, size and date: opening the zips is the slow part
        (a cold disk takes about half a minute), so a zip that did not change is never opened twice."""
        stat = path.stat()
        key = f"{platform}/{path.name}"
        stamp = [stat.st_size, int(stat.st_mtime), zlib.crc32(repr(wanted).encode())]  # a new core build with other sets invalidates it
        known = self.checked.get(key)
        if known and known[0] == stamp:
            return known[1]
        ok = complete(path, wanted)
        self.checked[key] = [stamp, ok]
        self.dirty = True
        return ok

    def save_checked(self):
        if self.dirty:
            module_cli.save_json(self.cache, self.checked)
            self.dirty = False

    def search(self, query, page=1):
        words = query.lower().split()
        found = [(platform, name) for platform in self.platforms for name in self.names(platform)
                 if all(w in name.lower() for w in words)]
        found.sort(key=lambda item: (item[1].lower(), item[0]))
        return [Result(self.name, name[:-4], f"{self.name}://{platform}/{urllib.parse.quote(name)}", platform)
                for platform, name in found[(page - 1) * PAGE:page * PAGE]]

    def files(self, url):
        parsed = urllib.parse.urlparse(url)
        platform, name = parsed.netloc, urllib.parse.unquote(parsed.path.lstrip("/"))
        path = self.root / self.platforms[platform]["folder"] / name
        size = f"{path.stat().st_size / 1048576:.1f} MB"
        return Result(self.name, name[:-4], url, platform), [RemoteFile(str(path), name, size, {platform})]

    def resolve(self, result, file):
        return "file://" + urllib.parse.quote(file.id), {}

    def rule(self, result):
        return self.platforms[result.author or urllib.parse.urlparse(result.url).netloc]

    def destination(self, root, result, file):
        rule = self.rule(result)
        extract = rule.get("extract")
        slug = slugify(result.title) if extract else result.title  # arcade: the set name is what some cores look at
        return Path(root) / self.name / slug / f"{slug}{'.zip' if extract else rule['as']}"

    def steps(self, result):
        extension = self.rule(result).get("extract")
        return [{"extract": True}, {"pick": [extension]}, {"rename": "{slug}" + self.rule(result)["as"]}] if extension else []
