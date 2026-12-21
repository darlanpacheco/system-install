"""Download sources.

Two ways to add a site:
  - sources/sites/<name>.json  declarative definition run by sources.engine (preferred)
  - sources/<name>.py          a module exposing SOURCE (a Source subclass) when a site needs real code
"""
import importlib
import json
import pkgutil
from pathlib import Path

import cli

LOG = cli.cache_dir("arcadia") / "sources.log"  # what the pipeline ran and what it printed when it failed


def folder(library):
    """Where the sources save: <library>/sources/<source>/<item>/<file>."""
    return Path(library) / "sources"

_SKIP = {"base", "net", "cli", "engine", "browse", "local", "pipeline", "commands"}


def discover():
    """Returns {name: factory}; calling a factory builds the source."""
    from .engine import JsonSource
    from .local import LocalSource
    found = {}
    for info in pkgutil.iter_modules(__path__):
        if info.name in _SKIP or info.name.startswith("_"):
            continue
        cls = getattr(importlib.import_module(f"{__name__}.{info.name}"), "SOURCE", None)
        if cls:
            found[cls.name] = cls
    for file in sorted((Path(__file__).parent / "sites").glob("*.json")):
        spec = json.loads(file.read_text())
        kind = LocalSource if "local" in spec else JsonSource
        found[spec["name"]] = lambda spec=spec, kind=kind: kind(spec)
    return found
