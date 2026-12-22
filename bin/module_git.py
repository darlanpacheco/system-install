"""Git, as data: the root of a repository, what changed, a file's diff and its committed text."""

import os

import module_cli


def root(path="."):
    """The top folder of the repository holding `path`, or None."""
    folder = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    code, out = module_cli.capture(["git", "-C", folder or ".", "rev-parse", "--show-toplevel"])
    return out.strip() if code == 0 else None


def status(path="."):
    """What changed: {"XY name": absolute path}. XY is git's two-letter state ("??" new, " M" modified...)."""
    top = root(path)
    if not top:
        return {}
    code, out = module_cli.capture(["git", "status", "--porcelain", "-uall"], cwd=top)
    items = {}
    for line in out.splitlines():
        items[line] = os.path.join(top, line[3:].split(" -> ")[-1].strip('"'))
    return items


def diff(path):
    """The diff of a file against HEAD ("" when it did not change or is not in a repository)."""
    top = root(path)
    if not top:
        return ""
    code, out = module_cli.capture(["git", "-C", top, "diff", "HEAD", "--", os.path.abspath(path)])
    return out if code == 0 else ""


def committed(path):
    """The lines of a file as of HEAD, or None if it is not committed."""
    full = os.path.abspath(path)
    code, out = module_cli.capture(["git", "show", f"HEAD:./{os.path.basename(full)}"], cwd=os.path.dirname(full))
    return out.splitlines() if code == 0 else None
