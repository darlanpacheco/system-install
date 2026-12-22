"""Folders and files: listing, walking and sorting, the same for every program."""

import os
import re
import stat
from pathlib import Path

IGNORE = (
    ".git",
    "__pycache__",
    "node_modules",
    "zig-out",
    ".zig-cache",
    ".ruff_cache",
)  # for walk(ignore=IGNORE)


def natural_key(text):
    """Sort key where numbers count by value: file2 before file10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def list_dir(path, hidden=True):
    """Names in a folder: folders first, then by extension, then by name. Empty if it cannot be read."""
    try:
        names = os.listdir(path)
    except OSError:
        return []
    return sorted(
        (n for n in names if hidden or not n.startswith(".")),
        key=lambda n: (
            not os.path.isdir(os.path.join(path, n)),
            os.path.splitext(n)[1].lower(),
            n.lower(),
        ),
    )


def children(path, hidden=False):
    """Paths directly inside a folder (unsorted)."""
    try:
        return [p for p in Path(path).iterdir() if hidden or not p.name.startswith(".")]
    except OSError:
        return []


def walk(path, hidden=False, ignore=(), limit=None):
    """Every file under a folder, as Paths. ignore: folder names to skip. limit: stop after this many."""
    count = 0
    for folder, dirs, names in os.walk(path):
        dirs[:] = [
            d for d in dirs if d not in ignore and (hidden or not d.startswith("."))
        ]
        for name in names:
            if hidden or not name.startswith("."):
                yield Path(folder) / name
                count += 1
        if limit and count > limit:
            return


def in_folder(path, extensions=None):
    """Files directly inside a folder (sorted), only those with one of the extensions (".mkv"...) if given."""
    return sorted(
        p
        for p in children(path, hidden=True)
        if p.is_file() and (not extensions or p.suffix.lower() in extensions)
    )


def sizes(folder, names):
    """Bytes of each regular file among `names` in a folder: {name: size}. Folders and unreadable names are left out."""
    found = {}
    for name in names:
        try:
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                found[name] = os.stat(full).st_size
        except OSError:
            pass
    return found


def mode(path):
    """The permissions as ls -l shows them ("drwxr-xr-x", "-rwxr-xr-x"); "" if it cannot be read."""
    try:
        return stat.filemode(os.lstat(path).st_mode)
    except OSError:
        return ""


def is_program(path):
    """A regular file the user may run."""
    return os.path.isfile(path) and os.access(path, os.X_OK)


def tree_size(path):
    """Bytes of a file, or of everything under a folder (links count as themselves, not as what they point to)."""
    try:
        if not os.path.isdir(path) or os.path.islink(path):
            return os.lstat(path).st_size
    except OSError:
        return 0
    total = 0
    for folder, dirs, names in os.walk(path):
        for name in names + dirs:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total
