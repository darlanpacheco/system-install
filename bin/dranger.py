#!/usr/bin/env python3

import os
import sys

import ui


def sort_key(name, path):
    full = os.path.join(path, name)
    return (not os.path.isdir(full), os.path.splitext(name)[1].lower(), name.lower())


def list_items(path):
    if not os.path.exists(path):
        return []
    try:
        return sorted(os.listdir(path), key=lambda n: sort_key(n, path))
    except PermissionError:
        return ["[Permission Denied]"]


def get_path(item, base="."):
    return os.path.abspath(os.path.join(base, item))


def read_preview(path):
    if os.path.isdir(path):
        return list_items(path)
    if os.path.getsize(path) > 1024 * 16:
        return "[File too large for preview]"
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return "[Error reading file]"


def paint_items(base, marked, active):
    def paint(c, y, x, w, item, selected):
        full = get_path(item, base)
        is_dir = os.path.isdir(full)
        attr = ui.style(ui.CYAN) if is_dir else 0
        if full in marked or (selected and active):
            attr |= ui.REVERSE
        name = f"{item}/" if is_dir else item
        c.put(y, x, ui.clip(f"  {name}", w).ljust(w), attr)

    return paint


def draw_column(c, y, x, h, w, content, view=None, base=".", marked=(), active=False):
    c.box(y, x, h, w)
    if isinstance(content, str):
        for i, line in enumerate(content.splitlines()[: h - 2]):
            c.put(y + 1 + i, x + 2, line[: w - 4])
    else:
        view = view or ui.ListView()
        view.draw(c, y + 1, x + 1, h - 2, w - 2, content, paint_items(base, marked, active))


def main(c):
    view = ui.ListView()
    marked = set()
    while True:
        h, w = c.size()
        col1, col2 = int(w * 0.20), int(w * 0.40)
        col3 = w - col1 - col2
        items, parent = list_items("."), list_items("..")
        view.cursor = max(0, min(view.cursor, len(items) - 1))
        selected = items[view.cursor] if items else None
        preview = read_preview(get_path(selected)) if selected else []

        c.clear()
        c.put(0, 1, f" {os.getcwd()} ")
        draw_column(c, 1, 0, h - 1, col1, parent, base="..")
        draw_column(c, 1, col1, h - 1, col2, items, view, ".", marked, True)
        draw_column(c, 1, col1 + col2, h - 1, col3, preview, base=selected or ".")
        c.refresh()

        k = c.key()
        if view.handle(k, len(items), h - 3):
            continue
        action = ui.Navigator.lookup(k)
        if action == "left":
            os.chdir("..")
            view.cursor = 0
        elif action == "right" and selected and os.path.isdir(get_path(selected)):
            os.chdir(selected)
            view.cursor = 0
        elif k == " " and selected:
            marked ^= {get_path(selected)}
        elif k == "enter":
            if not marked and selected:
                marked.add(get_path(selected))
            return list(marked)
        elif k == "q":
            return [os.getcwd()]


if __name__ == "__main__":
    try:
        result = ui.run(main, tty=True)
    except Exception:
        sys.exit(1)
    if result:
        print(" ".join(f"'{item}'" for item in result))
