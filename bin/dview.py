#!/usr/bin/env python3
"""Open files, folders or a list of paths in the frontend, each one in the core that reads it.

    dview -i book.cbz                      # one file
    dview -i ~/Comics                      # a folder (every readable file below it, in natural order)
    find . -name '*nanny*' | dview -i -    # a list of paths on stdin
    dview -i ~/Comics -n                   # show the commands, run nothing
    dview -i ~/Comics -j                   # the list as JSON, run nothing

The core of a file is found by its extension: every core declares the ones it reads (`core_get_info`).
A core that reads many files at once (the image viewer) gets all of its files in one run, and the arrows move
between them. The frontend starts once and gets every run: Ctrl+L is the next content and Ctrl+J the previous one; at the end of a run they change run in the same window
(full screen and options stay). Nothing starts over.
"""

import ctypes
import json
import sys
import tempfile
from pathlib import Path

import cli
import files

BUILD = Path(__file__).resolve().parents[2] / "frontend" / "builds" / "linux"
EMULATOR = BUILD / "frontend"
CORES = BUILD / "cores"


class Info(ctypes.Structure):
    """Same layout as `Info` in the cores (core_get_info)."""

    _fields_ = [
        ("name", ctypes.c_char_p),
        ("extension", ctypes.c_char_p),
        ("video_mode", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("aspect", ctypes.c_float),
        ("frames_per_second", ctypes.c_double),
        ("sample_rate", ctypes.c_uint32),
    ]


def core_extensions(library):
    """(extensions, many) of a core: the extensions it declares without the dot ("png jpg" -> {"png", "jpg"}), and whether
    it reads a whole list at once (exports core_load_many). None if it is not one of ours."""
    try:
        lib = ctypes.CDLL(str(library))
        get_info = lib.core_get_info
    except (OSError, AttributeError):
        return None
    info = Info()
    get_info.argtypes = [ctypes.POINTER(Info)]
    get_info(ctypes.byref(info))
    text = (info.extension or b"").decode()
    extensions = {e.lower() for e in text.replace("|", " ").replace(",", " ").split() if e}
    return extensions, hasattr(lib, "core_load_many")


def read_cores():
    """{core name: (set of extensions, reads many files)}. Loading a core runs its start-up code, so the answer is
    kept in the cache and only asked again when the .so changes (size or date)."""
    cache_file = cli.cache_dir("dview") / "cores.json"
    cache = cli.load_json(cache_file)
    found, changed = {}, False
    for library in sorted(CORES.glob("*.so")):
        stat = library.stat()
        key = f"{stat.st_size}:{stat.st_mtime_ns}"
        saved = cache.get(library.stem)
        if saved and saved.get("key") == key and "many" in saved:
            extensions, many = set(saved["extensions"]), saved["many"]
        else:
            extensions, many = core_extensions(library) or (set(), False)
            cache[library.stem] = {"key": key, "extensions": sorted(extensions), "many": many}
            changed = True
            cli.debug(f"asked {library.name}: {sorted(extensions)} many={many}")
        if extensions:
            found[library.stem] = (extensions, many)
    if changed:
        cli.save_json(cache_file, cache)
    return found


def inputs(values):
    """The paths given with -i: files, folders (walked) and `-` (a list of paths on stdin)."""
    for value in values:
        if value == "-":
            for line in sys.stdin.read().splitlines():
                if line.strip():
                    yield from inputs([line.strip()])
            continue
        path = cli.path(value)
        if path.is_dir():
            yield from files.walk(path)
        elif path.is_file():
            yield path
        else:
            cli.warn(f"'{value}' does not exist, skipped")


def playlist(values, cores, only_core):
    """[(file, core)] in natural order: only the files some core reads (or the chosen core reads)."""
    by_extension = {}
    for name, (extensions, _) in cores.items():
        if only_core and name != only_core:
            continue
        for extension in extensions:
            by_extension.setdefault(extension, name)
    items, seen = [], set()
    for path in inputs(values):
        core = by_extension.get(path.suffix.lower().lstrip("."))
        resolved = str(path.resolve())
        if core and resolved not in seen:
            seen.add(resolved)
            items.append((resolved, core))
    return sorted(items, key=lambda item: files.natural_key(item[0]))


def runs(items, cores):
    """[(core, [files])]: a core that reads many files gets every consecutive file of its own at once (one frontend,
    one window); any other core gets one file per run."""
    found = []
    for path, core in items:
        if found and found[-1][0] == core and cores[core][1]:
            found[-1][1].append(path)
        else:
            found.append((core, [path]))
    return found


def runs_text(groups):
    """The file the frontend reads (--runs): one block per run, separated by an empty line; the first line of a block
    is the core, the others are the paths of that run."""
    return "\n\n".join(str(CORES / f"{core}.so") + "\n" + "\n".join(paths) for core, paths in groups) + "\n"


def main():
    parser = cli.Parser(
        "Open files in the frontend, each one in the core that reads it.",
        "input", "dry-run", "verbose", "quiet", "json", many=("input",), required=("input",),
    )
    parser.add("--core", metavar="NAME", help="only use this core (a name in the cores folder, e.g. file-cbz)")
    args = parser.parse()

    if not EMULATOR.is_file():
        cli.die(f"frontend not built: {EMULATOR}")
    cores = read_cores()
    if args.core and args.core not in cores:
        cli.die(f"no core named '{args.core}' (known: {', '.join(sorted(cores)) or 'none'})")

    items = playlist(args.input, cores, args.core)
    if not items:
        cli.die("no file here is read by any core")

    if args.json:
        print(json.dumps([{"path": path, "core": core} for path, core in items], indent=2))
        return

    groups = runs(items, cores)
    for index, (core, paths) in enumerate(groups, 1):
        what = paths[0] if len(paths) == 1 else f"{len(paths)} files, from {paths[0]}"
        cli.info(f"[{index}/{len(groups)}] {core}: {what}")

    if args.dry_run:
        cli.run([EMULATOR, "--runs", "<file with the runs above>"], dry_run=True)
        return
    with tempfile.NamedTemporaryFile("w", suffix=".runs", delete=True) as handle:
        handle.write(runs_text(groups))
        handle.flush()
        sys.exit(cli.run([EMULATOR, "--runs", handle.name]))


if __name__ == "__main__":
    cli.entry(main)
