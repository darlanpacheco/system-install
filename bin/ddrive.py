#!/usr/bin/env python3
"""Sync the storage with a cloud remote (rclone) and lock/unlock the restricted folder.

    ddrive status|pull|push|lock|unlock REMOTE STORAGE [-n]
"""

import sys
from pathlib import Path

import module_cli

FILTERS = [
    "--filter=+ library/musics/**",
    "--filter=- library/**",
    "--filter=- Personal Vault/**",
    "--filter=- .Trash*/**",
]


def main():
    parser = module_cli.Parser("Cloud storage helper.", "dry-run", "verbose")
    parser.add("command", choices=["status", "pull", "push", "lock", "unlock"])
    parser.add("remote", help="rclone remote name")
    parser.add("storage", help="local storage folder")
    args = parser.parse()

    user = Path.home().name
    restricted = f"{args.storage}/restricted"
    remote = f"{args.remote}:"

    def run(*command):
        return module_cli.run(["sudo", *command], args.dry_run)

    if args.command == "status":
        run("rclone", "check", remote, args.storage, *FILTERS, "--progress")
        run("rclone", "about", remote)
    elif args.command == "pull":
        run("rclone", "sync", remote, args.storage, *FILTERS, "--progress")
    elif args.command == "push":
        run("rclone", "sync", args.storage, remote, *FILTERS, "--progress")
    elif args.command == "lock":
        run("chown", "-R", "root:root", restricted)
        run("chmod", "-R", "700", restricted)
    elif args.command == "unlock":
        run("chown", "-R", f"{user}:{user}", restricted)
        run("chmod", "-R", "755", restricted)


if __name__ == "__main__":
    module_cli.entry(main)
