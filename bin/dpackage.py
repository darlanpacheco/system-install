#!/usr/bin/env python3
"""One command for every package manager.

    dpackage apt|pacman|nix|flatpak|all install|uninstall|search|list|upgrade|update [PACKAGE...] [-n]
"""

import os
import shutil
import sys

import module_cli

ACTIONS = ["install", "uninstall", "search", "list", "upgrade", "update"]
NEEDS_ROOT = ("install", "uninstall", "upgrade", "update")
NEEDS_PACKAGE = ("install", "uninstall", "search")

PACKAGES = {
    "apt": {
        "install": ["apt", "install"],
        "uninstall": ["apt", "remove"],
        "search": ["apt-cache", "search"],
        "list": ["apt", "list", "--installed"],
        "upgrade": ["apt", "upgrade"],
        "update": ["apt", "update"],
    },
    "pacman": {
        "install": ["pacman", "-S"],
        "uninstall": ["pacman", "-R"],
        "search": ["pacman", "-Ss"],
        "list": ["pacman", "-Q"],
        "upgrade": ["pacman", "-Syu"],
        "update": ["pacman", "-Sy"],
    },
    "nix": {
        "install": ["nix-env", "-iA"],
        "uninstall": ["nix-env", "-e"],
        "search": ["nix-env", "-qaP"],
        "list": ["nix-env", "-q"],
        "upgrade": ["nix-env", "-u", "*"],
        "update": ["nix-channel", "--update"],
    },
    "flatpak": {
        "install": ["flatpak", "install", "-y"],
        "uninstall": ["flatpak", "uninstall"],
        "search": ["flatpak", "search"],
        "list": ["flatpak", "list", "--app"],
        "upgrade": ["flatpak", "update"],
        "update": ["flatpak", "update", "--appstream"],
    },
}


def build(manager, args):
    command = PACKAGES[manager][args.action] + args.packages
    if args.action in NEEDS_ROOT and manager != "nix" and os.geteuid() != 0:
        command.insert(0, "sudo")
    return command


def installed(manager, action):
    return shutil.which(PACKAGES[manager][action][0]) is not None


def main():
    parser = module_cli.Parser("Universal package manager wrapper.", "dry-run", "verbose")
    parser.add("manager", choices=[*PACKAGES, "all"])
    parser.add("action", choices=ACTIONS)
    parser.add("packages", nargs="*")
    args = parser.parse()

    if args.manager == "all" and args.action not in ("upgrade", "update"):
        parser.error("'all' only works with the 'upgrade' and 'update' actions")
    if args.action in NEEDS_PACKAGE and not args.packages:
        parser.error(f"the '{args.action}' action requires a package or search term")

    if args.manager != "all":
        if not installed(args.manager, args.action):
            module_cli.die(f"'{PACKAGES[args.manager][args.action][0]}' is not installed")
        sys.exit(module_cli.run(build(args.manager, args), args.dry_run))

    failed = []
    for manager in PACKAGES:
        if not installed(manager, args.action):
            module_cli.info(f"== {manager}: not installed, skipping")
            continue
        module_cli.info(f"== {manager} {args.action}")
        if module_cli.run(build(manager, args), args.dry_run) != 0:
            failed.append(manager)
    if failed:
        module_cli.die(f"failed: {', '.join(failed)}")


if __name__ == "__main__":
    module_cli.entry(main)
