#!/usr/bin/env python3
"""Standard command line for every tool: same flags, same meaning, everywhere.

    import module_cli

    args = module_cli.parse("Convert a thing.", "input", "output", "dry-run", "verbose")
    module_cli.info(f"reading {args.input}")
    module_cli.die("nope")
    module_cli.run(["ls", "-l"], dry_run=args.dry_run)

A flag can be made required (`required=("input",)`): the program refuses to start without it, so nothing
runs on an implicit default. To work on the current folder, say so: `-i .`

Standard flags are picked by name; each one always has the same short and long form.
Anything else is a custom flag added through `module_cli.Parser.add`, and it may not reuse
a standard short flag.
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

STANDARD = {
    "input": ("-i", "--input", {"metavar": "PATH", "help": "input file or folder"}),
    "output": ("-o", "--output", {"metavar": "PATH", "help": "output file or folder"}),
    "config": ("-c", "--config", {"metavar": "FILE", "help": "config file"}),
    "verbose": ("-v", "--verbose", {"action": "store_true", "help": "print more"}),
    "quiet": ("-q", "--quiet", {"action": "store_true", "help": "print only errors"}),
    "dry-run": ("-n", "--dry-run", {"action": "store_true", "help": "show what would be done, change nothing"}),
    "force": ("-f", "--force", {"action": "store_true", "help": "overwrite / skip confirmations"}),
    "yes": ("-y", "--yes", {"action": "store_true", "help": "answer yes to every question"}),
    "json": ("-j", "--json", {"action": "store_true", "help": "machine readable output"}),
    "favorites": ("-F", "--favorites", {"metavar": "FILE", "help": "list of favorite games (starred)"}),
    "compare": ("-C", "--compare", {"metavar": "FILE", "help": "compare against this list"}),
}
RESERVED = {short for short, _, _ in STANDARD.values()} | {"-h"}

_state = {"verbose": False, "quiet": False}


class Parser(argparse.ArgumentParser):
    def __init__(self, description=None, *flags, many=(), required=(), **kwargs):
        """flags: names from STANDARD. many: names that may repeat (collected into a list).
        required: names the user must always give: a program never guesses (no "current folder" by default)."""
        super().__init__(description=description, **kwargs)
        for name in flags:
            if name not in STANDARD:
                raise ValueError(f"unknown standard flag {name!r}; known: {', '.join(STANDARD)}")
            short, long, opts = STANDARD[name]
            opts = dict(opts)
            if name in many:
                opts.update(action="append", default=[])
            if name in required:
                opts["required"] = True
            self.add_argument(short, long, **opts)

    def add(self, *names, **kwargs):
        clash = RESERVED.intersection(names)
        if clash:
            raise ValueError(f"{', '.join(sorted(clash))} is reserved by the standard cli")
        return self.add_argument(*names, **kwargs)

    def parse(self, argv=None):
        args = super().parse_args(argv)
        if getattr(args, "quiet", False) and getattr(args, "verbose", False):
            self.error("--quiet and --verbose cannot be used together")
        _state["verbose"] = getattr(args, "verbose", False)
        _state["quiet"] = getattr(args, "quiet", False)
        return args


def parse(description=None, *flags, many=(), required=(), argv=None):
    return Parser(description, *flags, many=many, required=required).parse(argv)


def path(value, kind=None):
    """A path given on the command line: ~ expanded, and checked when `kind` says what it must be:
    "dir", "file" or "any" (just has to exist). Stops with a clear message if the check fails."""
    found = Path(value).expanduser()
    if kind == "dir" and not found.is_dir():
        die(f"'{value}' is not a folder")
    if kind == "file" and not found.is_file():
        die(f"'{value}' is not a file")
    if kind == "any" and not found.exists():
        die(f"'{value}' does not exist")
    return found


def stdin_lines():
    """The non-empty lines of a pipe (`ls | tool -i -`). Stops with a clear message if stdin is a terminal."""
    if sys.stdin.isatty():
        die("'-i -' reads a list of paths from a pipe, e.g.: ls | " + Path(sys.argv[0]).stem + " -i -")
    return [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]


def entry(main):
    """Run a program's main(); Ctrl-C ends it quietly with the usual code (130). Use it under `__main__`."""
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)


def info(message):
    if not _state["quiet"]:
        print(message)


def debug(message):
    if _state["verbose"] and not _state["quiet"]:
        print(message, file=sys.stderr)


def warn(message):
    print(f"[ WARNING ] {message}", file=sys.stderr)


def die(message, code=1):
    print(f"[ ERROR ] {message}", file=sys.stderr)
    sys.exit(code)


def show(command):
    """Print a command the way dry-run should show it."""
    print(shlex.join(str(c) for c in command))


def capture(command, text=None, cwd=None, timeout=20):
    """Run a command quietly. Returns (exit code, stdout); (1, "") if it cannot run."""
    try:
        done = subprocess.run(
            [str(c) for c in command], input=text, capture_output=True, text=True, cwd=cwd, timeout=timeout
        )
        return done.returncode, done.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def send(command, text, timeout=2):
    """Feed text to a command and ignore what it prints, without waiting for helpers it leaves running
    in the background (wl-copy). Returns True if it worked."""
    try:
        subprocess.run(
            [str(c) for c in command], input=text, text=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def need(tool):
    """Stop with a clear message if an external program is missing."""
    if shutil.which(tool) is None:
        die(f"'{tool}' is not installed")


def run(command, dry_run=False, **kwargs):
    """Run a command, or only show it with --dry-run. Returns the exit code (0 when only shown)."""
    command = [str(c) for c in command]
    if dry_run:
        show(command)
        return 0
    debug("running: " + shlex.join(command))
    try:
        return subprocess.run(command, **kwargs).returncode
    except FileNotFoundError:
        die(f"'{command[0]}' is not installed")


# ---- config and cache (one folder per program, XDG) ----


def config_dir(app):
    return Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / app


def data_dir(app):
    return Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / app


def cache_dir(app):
    return Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser() / app


def read_json(path):
    """A JSON file. Raises OSError / ValueError, for who wants to report the problem."""
    return json.loads(Path(path).expanduser().read_text())


def load_json(path, default=None):
    """A JSON object from a file; `default` (a new dict) when it is missing or not valid."""
    try:
        data = read_json(path)
        return data if isinstance(data, dict) else ({} if default is None else default)
    except (OSError, ValueError):
        return {} if default is None else default


def save_json(path, data):
    """Write a JSON file (and its folder) without leaving it half written. False if it could not."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        tmp.replace(path)
        return True
    except OSError:
        return False


# ---- text for people ----


def human(n, rate=False):
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    n = float(n)
    for u in units:
        if n < 1024 or u == units[-1]:
            text = f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}" if n < 100 else f"{n:.0f}{u}"
            return text + ("/s" if rate else "")
        n /= 1024
