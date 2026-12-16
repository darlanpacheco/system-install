#!/usr/bin/env python3
"""Standard command line for every tool: same flags, same meaning, everywhere.

    import cli

    args = cli.parse("Convert a thing.", "input", "output", "dry-run", "verbose")
    cli.info(f"reading {args.input}")
    cli.die("nope")

Standard flags are picked by name; each one always has the same short and long form.
Anything else is a custom flag added through `cli.Parser.add`, and it may not reuse
a standard short flag.
"""

import argparse
import shlex
import sys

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
    "compare": ("-C", "--compare", {"metavar": "FILE", "help": "compare against this list"}),
}
RESERVED = {short for short, _, _ in STANDARD.values()} | {"-h"}

_state = {"verbose": False, "quiet": False}


class Parser(argparse.ArgumentParser):
    def __init__(self, description=None, *flags, many=(), **kwargs):
        """flags: names from STANDARD. many: names that may repeat (collected into a list)."""
        super().__init__(description=description, **kwargs)
        for name in flags:
            if name not in STANDARD:
                raise ValueError(f"unknown standard flag {name!r}; known: {', '.join(STANDARD)}")
            short, long, opts = STANDARD[name]
            opts = dict(opts)
            if name in many:
                opts.update(action="append", default=[])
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


def parse(description=None, *flags, many=(), argv=None):
    return Parser(description, *flags, many=many).parse(argv)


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
