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

import json
import sys
import tempfile
from pathlib import Path

import module_cli
import module_files
from module_viewer import read_cores, runs, runs_text

BUILD = Path(__file__).resolve().parents[2] / "frontend" / "builds" / "linux"
EMULATOR = BUILD / "frontend"
CORES = BUILD / "cores"


def inputs(values):
    """The paths given with -i: files, folders (walked) and `-` (a list of paths on stdin)."""
    for value in values:
        if value == "-":
            for line in sys.stdin.read().splitlines():
                if line.strip():
                    yield from inputs([line.strip()])
            continue
        path = module_cli.path(value)
        if path.is_dir():
            yield from module_files.walk(path)
        elif path.is_file():
            yield path
        else:
            module_cli.warn(f"'{value}' does not exist, skipped")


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
    return sorted(items, key=lambda item: module_files.natural_key(item[0]))


def main():
    parser = module_cli.Parser(
        "Open files in the frontend, each one in the core that reads it.",
        "input", "dry-run", "verbose", "quiet", "json", many=("input",), required=("input",),
    )
    parser.add("--core", metavar="NAME", help="only use this core (a name in the cores folder, e.g. file-cbz)")
    args = parser.parse()

    if not EMULATOR.is_file():
        module_cli.die(f"frontend not built: {EMULATOR}")
    cores = read_cores(CORES)
    if args.core and args.core not in cores:
        module_cli.die(f"no core named '{args.core}' (known: {', '.join(sorted(cores)) or 'none'})")

    items = playlist(args.input, cores, args.core)
    if not items:
        module_cli.die("no file here is read by any core")

    if args.json:
        print(json.dumps([{"path": path, "core": core} for path, core in items], indent=2))
        return

    groups = runs(items, cores)
    for index, (core, paths) in enumerate(groups, 1):
        what = paths[0] if len(paths) == 1 else f"{len(paths)} files, from {paths[0]}"
        module_cli.info(f"[{index}/{len(groups)}] {core}: {what}")

    if args.dry_run:
        module_cli.run([EMULATOR, "--runs", "<file with the runs above>"], dry_run=True)
        return
    with tempfile.NamedTemporaryFile("w", suffix=".runs", delete=True) as handle:
        handle.write(runs_text(groups, CORES))
        handle.flush()
        sys.exit(module_cli.run([EMULATOR, "--runs", handle.name]))


if __name__ == "__main__":
    module_cli.entry(main)
