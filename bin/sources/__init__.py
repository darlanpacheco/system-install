"""Download sources.

Two ways to add a site:
  - sources/sites/<name>.json  declarative definition run by sources.module_engine (preferred)
  - sources/<name>.py          a module exposing SOURCE (a Source subclass) when a site needs real code
"""
import importlib
import json
import pkgutil
from pathlib import Path

import module_cli

LOG = module_cli.cache_dir("arcadia") / "sources.log"  # what the pipeline ran and what it printed when it failed


def folder(library):
    """Where the sources save: <library>/sources/<source>/<item>/<file>."""
    return Path(library) / "sources"

_SKIP = {"module_base", "module_net", "module_cli", "module_engine", "module_browse", "module_local", "module_pipeline", "module_commands"}


def discover(library=None):
    """Returns {name: factory}; calling a factory builds the source. library: what a local source's relative
    paths start from."""
    from .module_engine import JsonSource
    from .module_local import LocalSource
    found = {}
    for info in pkgutil.iter_modules(__path__):
        if info.name in _SKIP or info.name.startswith("_"):
            continue
        cls = getattr(importlib.import_module(f"{__name__}.{info.name}"), "SOURCE", None)
        if cls:
            found[cls.name] = cls
    for file in sorted((Path(__file__).parent / "sites").glob("*.json")):
        spec = json.loads(file.read_text())
        if "local" in spec:
            found[spec["name"]] = lambda spec=spec: LocalSource(spec, library)
        else:
            found[spec["name"]] = lambda spec=spec: JsonSource(spec)
    return found
