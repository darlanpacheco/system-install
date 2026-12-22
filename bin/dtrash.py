#!/usr/bin/env python3
"""The trash, as the freedesktop.org spec describes it (what file managers and trash-cli also use).

    dtrash put -i FILE [-i FILE...]     move files to the trash (what `rm` is for)
    dtrash status                       what is in the trash: date, size, where it came from
    dtrash restore                      pick an item and put it back where it was
    dtrash empty                        delete everything in every trash

Files on the home disk go to ~/.local/share/Trash; files on another disk go to that disk's `.Trash-<uid>`
(so nothing is copied across disks). Old items from trash-cli are read and restored the same way.
"""

import os
import shutil
from pathlib import Path

import module_cli
import module_ui
from module_trash import all_trashes, items, remove, send, trash_for

# ---- commands ----


def put(sources, dry_run):
    for source in sources:
        path = Path(os.path.abspath(source))
        if dry_run and os.path.lexists(path):
            module_cli.info(f"would trash {path}  ->  {trash_for(path)[0]}")
            continue
        try:
            module_cli.debug(f"{path} -> {send(path)}")
        except (OSError, ValueError) as error:
            module_cli.die(f"could not trash '{source}': {error}")


def label(item):
    return f"{item.date.replace('T', ' '):<19}  {module_cli.human(item.size):>9}  {item.original}"


def status():
    found = items()
    if not found:
        module_cli.info("The trash is empty")
        return
    for item in found:
        module_cli.info(label(item))
    module_cli.info(f"{len(found)} item(s), {module_cli.human(sum(i.size for i in found))}")


def restore(args):
    found = items()
    if not found:
        module_cli.die("The trash is empty")
    choices = [(label(item), index) for index, item in enumerate(found)]
    index = module_ui.run(lambda c: module_ui.pick(c, "Restore", choices, full=True, preview=lambda i: module_ui.file_preview(found[i].stored)),
                   tty=True, pads=True)
    if index is None:
        return
    item = found[index]
    if os.path.lexists(item.original):
        if not args.force:
            module_cli.die(f"'{item.original}' already exists (use -f to replace it)")
        if not args.dry_run:
            remove(item.original)
    if args.dry_run:
        module_cli.info(f"would restore {item.original}")
        return
    item.original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(item.stored), str(item.original))
    item.info.unlink(missing_ok=True)
    module_cli.info(f"restored {item.original}")


def empty(dry_run):
    found = items()
    if dry_run:
        module_cli.info(f"would delete {len(found)} item(s), {module_cli.human(sum(i.size for i in found))}")
        return
    for trash, _top in all_trashes():
        for part in ("files", "info", "expunged"):
            folder = trash / part
            for child in folder.iterdir() if folder.is_dir() else ():
                remove(child)
        (trash / "directorysizes").unlink(missing_ok=True)
    module_cli.info(f"deleted {len(found)} item(s), {module_cli.human(sum(i.size for i in found))}")


def main():
    parser = module_cli.Parser("Trash helper.", "input", "dry-run", "verbose", "force", many=("input",))
    parser.add("command", choices=["put", "status", "restore", "empty"])
    args = parser.parse()
    if args.command == "put":
        if not args.input:
            parser.error("put needs -i FILE")
        put(args.input, args.dry_run)
    elif args.command == "status":
        status()
    elif args.command == "restore":
        restore(args)
    else:
        empty(args.dry_run)


if __name__ == "__main__":
    module_cli.entry(main)
