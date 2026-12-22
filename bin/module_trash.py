"""The trash, as the freedesktop.org spec describes it (what file managers and trash-cli also use).

Files on the home disk go to ~/.local/share/Trash; files on another disk go to that disk's `.Trash-<uid>`
(so nothing is copied across disks). Shared by dtrash and the frontend: both send things to the same trash.
"""
import os
import shutil
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import module_files
import module_system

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
    for mount in module_system.mount_points():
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
                item.size = module_files.tree_size(item.stored)
                found.append(item)
    return sorted(found, key=lambda i: i.date)


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def send(path):
    """Move a file or folder to the trash. Returns where it went. Raises OSError / ValueError, says why."""
    path = Path(os.path.abspath(path))
    if not os.path.lexists(path):
        raise ValueError(f"'{path}' does not exist")
    if os.path.ismount(path) or path == Path(path.anchor):
        raise ValueError(f"'{path}' is a mount point, not something to trash")
    trash, top = trash_for(path)
    for part in ("files", "info"):
        (trash / part).mkdir(parents=True, exist_ok=True, mode=0o700)
    name, count = path.name, 0
    while os.path.lexists(trash / "files" / name) or os.path.lexists(trash / "info" / f"{name}.trashinfo"):
        count += 1
        name = f"{path.name}_{count}"
    recorded = path.relative_to(top) if top else path
    info = trash / "info" / f"{name}.trashinfo"
    info.write_text(f"[Trash Info]\nPath={urllib.parse.quote(str(recorded))}\nDeletionDate={time.strftime(DATE)}\n")
    try:
        shutil.move(str(path), str(trash / "files" / name))
    except OSError:
        info.unlink(missing_ok=True)
        raise
    return trash / "files" / name
