#!/usr/bin/env python3

import argparse
import shutil
import subprocess
import sys
import os

packages = {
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

parser = argparse.ArgumentParser(
    prog="dpackage.py",
    description="universal package manager wrapper",
)
parser.add_argument("manager", choices=[*packages, "all"])
parser.add_argument(
    "action",
    choices=["install", "uninstall", "search", "list", "upgrade", "update"],
)
parser.add_argument("packages", nargs="*")
args = parser.parse_args()

if args.manager == "all" and args.action not in ("upgrade", "update"):
    parser.error("'all' only works with the 'upgrade' and 'update' actions")

if args.action not in ("list", "upgrade", "update") and not args.packages:
    parser.error(f"the '{args.action}' action requires a package or search term")


def build(manager):
    command = list(packages[manager][args.action]) + args.packages
    if args.action in ("install", "uninstall", "upgrade", "update"):
        if manager != "nix" and os.geteuid() != 0:
            command.insert(0, "sudo")
    return command


def run(manager):
    return subprocess.run(build(manager)).returncode


try:
    if args.manager != "all":
        if shutil.which(packages[args.manager][args.action][0]) is None:
            sys.exit(f"error: '{packages[args.manager][args.action][0]}' is not installed")
        sys.exit(run(args.manager))

    failed = []
    for manager in packages:
        if shutil.which(packages[manager][args.action][0]) is None:
            print(f"== {manager}: not installed, skipping")
            continue
        print(f"== {manager} {args.action}")
        if run(manager) != 0:
            failed.append(manager)
    if failed:
        sys.exit(f"error: failed: {', '.join(failed)}")
except KeyboardInterrupt:
    sys.exit(130)
