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
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import cli
import files
import system
import ui

UID = os.getuid()
HOME_TRASH = Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "Trash"
DATE = "%Y-%m-%dT%H:%M:%S"


@dataclass
class Item:
    trash: Path  # the trash it is in
    top: Path  # the top folder of its disk, None for the home trash
    name: str  # its name inside trash/files
    original: Path  # where it came from
    date: str
    size: int

    @property
    def stored(self):
        return self.trash / "files" / self.name

    @property
    def info(self):
        return self.trash / "info" / f"{self.name}.trashinfo"


# ---- where things are ----


def top_of(path):
    """The mount point of the disk holding `path`."""
    path = Path(os.path.abspath(path))
    while not os.path.ismount(path):
        path = path.parent
    return path


def trash_for(path):
    """(trash folder, top of its disk or None) for a file: the home trash if it is on the same disk."""
    if os.lstat(path).st_dev == os.stat(HOME_TRASH.parent).st_dev:
        return HOME_TRASH, None
    top = top_of(path)
    return top / f".Trash-{UID}", top


def all_trashes():
    """(trash, top) of the home disk and of every mounted disk that has a trash of this user."""
    found = [(HOME_TRASH, None)]
    for mount in system.mount_points():
        trash = Path(mount) / f".Trash-{UID}"
        if trash.is_dir():
            found.append((trash, Path(mount)))
    return found


def items():
    """Everything in every trash, oldest first."""
    found = []
    for trash, top in all_trashes():
        for info in sorted((trash / "info").glob("*.trashinfo")):
            fields = dict(line.split("=", 1) for line in info.read_text(errors="replace").splitlines() if "=" in line)
            if "Path" not in fields:
                continue
            original = Path(urllib.parse.unquote(fields["Path"]))
            if top and not original.is_absolute():  # the trash of a disk writes paths relative to the disk
                original = top / original
            item = Item(trash, top, info.name[: -len(".trashinfo")], original, fields.get("DeletionDate", ""), 0)
            if os.path.lexists(item.stored):
                item.size = files.tree_size(item.stored)
                found.append(item)
    return sorted(found, key=lambda i: i.date)


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


# ---- commands ----


def put(sources, dry_run):
    for source in sources:
        path = Path(os.path.abspath(source))
        if not os.path.lexists(path):
            cli.die(f"'{source}' does not exist")
        if os.path.ismount(path) or path == Path(path.anchor):
            cli.die(f"'{source}' is a mount point, not something to trash")
        trash, top = trash_for(path)
        if dry_run:
            cli.info(f"would trash {path}  ->  {trash}")
            continue
        for part in ("files", "info"):
            (trash / part).mkdir(parents=True, exist_ok=True, mode=0o700)
        name, count = path.name, 0
        while os.path.lexists(trash / "files" / name) or os.path.lexists(trash / "info" / f"{name}.trashinfo"):
            count += 1
            name = f"{path.name}_{count}"
        recorded = path.relative_to(top) if top else path
        text = f"[Trash Info]\nPath={urllib.parse.quote(str(recorded))}\nDeletionDate={time.strftime(DATE)}\n"
        info = trash / "info" / f"{name}.trashinfo"
        info.write_text(text)
        try:
            shutil.move(str(path), str(trash / "files" / name))
        except OSError as error:
            info.unlink(missing_ok=True)
            cli.die(f"could not trash '{source}': {error}")
        cli.debug(f"{path} -> {trash / 'files' / name}")


def label(item):
    return f"{item.date.replace('T', ' '):<19}  {cli.human(item.size):>9}  {item.original}"


def status():
    found = items()
    if not found:
        cli.info("The trash is empty")
        return
    for item in found:
        cli.info(label(item))
    cli.info(f"{len(found)} item(s), {cli.human(sum(i.size for i in found))}")


def restore(args):
    found = items()
    if not found:
        cli.die("The trash is empty")
    choices = [(label(item), index) for index, item in enumerate(found)]
    index = ui.run(lambda c: ui.pick(c, "Restore", choices, full=True, preview=lambda i: ui.file_preview(found[i].stored)),
                   tty=True, pads=True)
    if index is None:
        return
    item = found[index]
    if os.path.lexists(item.original):
        if not args.force:
            cli.die(f"'{item.original}' already exists (use -f to replace it)")
        if not args.dry_run:
            remove(item.original)
    if args.dry_run:
        cli.info(f"would restore {item.original}")
        return
    item.original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(item.stored), str(item.original))
    item.info.unlink(missing_ok=True)
    cli.info(f"restored {item.original}")


def empty(dry_run):
    found = items()
    if dry_run:
        cli.info(f"would delete {len(found)} item(s), {cli.human(sum(i.size for i in found))}")
        return
    for trash, _top in all_trashes():
        for part in ("files", "info", "expunged"):
            folder = trash / part
            for child in folder.iterdir() if folder.is_dir() else ():
                remove(child)
        (trash / "directorysizes").unlink(missing_ok=True)
    cli.info(f"deleted {len(found)} item(s), {cli.human(sum(i.size for i in found))}")


def main():
    parser = cli.Parser("Trash helper.", "input", "dry-run", "verbose", "force", many=("input",))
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
    cli.entry(main)
