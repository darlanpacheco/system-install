#!/usr/bin/env python3
"""Run a game in a firejail sandbox.

    dfirejail -i shadow            # finds a folder in ~/Downloads matching "shadow"
    dfirejail -i ~/Games/foo       # or a path (folder or executable)
    dfirejail -i shadow --net      # allow network
    dfirejail -i shadow -n         # print the command only

Default: no network, no root, no D-Bus, game folder read-only, the rest of
$HOME hidden (only ~/.renpy stays visible, for Ren'Py saves).
"""

import os
import sys
from pathlib import Path

import module_cli

HOME = Path.home()
SEARCH = HOME / "Downloads"
WINE_PREFIX = HOME / ".sandbox" / "wine"


def find_target(name):
    path = module_cli.path(name)
    if path.exists():
        return path.resolve()
    matches = sorted(p for p in SEARCH.iterdir() if name.lower() in p.name.lower() and p.is_dir())
    if len(matches) == 1:
        return matches[0]
    module_cli.die(("Several matches: " + ", ".join(p.name for p in matches)) if matches else f"Nothing found for '{name}'.")


def find_launcher(path):
    """Returns (game_dir, command)."""
    if path.is_file():
        return path.parent, wrap(path)
    top = sorted(p for p in path.iterdir() if p.is_file())
    for p in top:
        if p.suffix == ".sh" and os.access(p, os.X_OK):
            return path, [str(p)]
    for p in top:
        if p.suffix in ("", ".x86_64", ".AppImage") and os.access(p, os.X_OK):
            return path, [str(p)]
    for p in top:
        if p.suffix.lower() == ".exe":
            return path, wrap(p)
    module_cli.die(f"No launcher found in {path}.")


def wrap(p):
    return ["wine", str(p)] if p.suffix.lower() == ".exe" else [str(p)]


def main():
    parser = module_cli.Parser(
        "Run a game in a firejail sandbox.", "input", "dry-run", "verbose", required=("input",)
    )
    parser.add("--net", action="store_true", help="allow network")
    parser.add("--writable", action="store_true", help="game folder writable")
    parser.add("--keep", action="append", default=[], metavar="PATH", help="extra path to keep visible (saves)")
    parser.add("args", nargs="*", help="arguments for the game (after --)")
    opts = parser.parse()
    module_cli.need("firejail")

    game_dir, command = find_launcher(find_target(opts.input))
    keep = [HOME / ".renpy"] + [module_cli.path(k) for k in opts.keep]
    cmd = ["firejail", "--noprofile", "--noroot", "--nonewprivs", "--caps.drop=all", "--seccomp", "--nogroups", "--private-tmp", "--nodbus", f"--whitelist={game_dir}"]
    if not opts.net:
        cmd.append("--net=none")
    if not opts.writable:
        cmd.append(f"--read-only={game_dir}")
    if command[0] == "wine":
        keep.append(WINE_PREFIX)
        cmd.append(f"--env=WINEPREFIX={WINE_PREFIX}")
    for k in keep:
        if not opts.dry_run:
            k.mkdir(parents=True, exist_ok=True)
        cmd.append(f"--whitelist={k}")
    cmd += command + opts.args

    sys.exit(module_cli.run(cmd, opts.dry_run, cwd=game_dir))


if __name__ == "__main__":
    module_cli.entry(main)
