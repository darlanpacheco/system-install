#!/usr/bin/env python3

import os
import shlex

import module_cli
import module_files
import module_modal
import module_ui


LISTED = None  # `ls | dexplorer -i -`: names given on the pipe (relative to the current folder) instead of a folder


def list_items(path):
    if LISTED is not None:
        return [] if path == ".." else LISTED
    return module_files.list_dir(path)


def get_path(item, base="."):
    return os.path.abspath(os.path.join(base, item))


def read_preview(path, height):
    """A folder is a list of names (drawn like a column); a file is colored lines."""
    if os.path.isdir(path):
        return list_items(path)
    return tuple(module_ui.file_preview(path, limit=height))


def paint_items(base, marked, active, sizes=None):
    def paint(c, y, x, w, item, selected):
        full = get_path(item, base)
        is_dir = os.path.isdir(full)
        role = "folder" if is_dir else "executable" if module_files.is_program(full) else 0
        attr = module_ui.highlight(role) if full in marked or (selected and active) else module_ui.style(role)
        name = f"{item}/" if is_dir else item
        size = module_ui.human(sizes[item]) if sizes and item in sizes else ""
        room = w - len(size) - 3 if size else w
        c.put(y, x, module_ui.clip(f"  {name}", room).ljust(room), attr)
        if size:  # the weight, on the right
            c.put(y, x + room, f" {size} ".rjust(w - room), attr)

    return paint


def draw_column(c, y, x, h, w, content, view=None, base=".", marked=(), active=False, vim=None, title="", right="", sizes=None):
    start = c.box(y, x, h, w, title, right=right)
    if vim:
        vim.draw(c, y + h - 1, start)
    if isinstance(content, tuple):  # file preview lines
        module_ui.draw_lines(c, y + 1, x + 2, h - 2, w - 4, content)
    else:
        view = view or module_ui.ListView()
        view.draw(c, y + 1, x + 1, h - 2, w - 2, content, paint_items(base, marked, active, sizes))


def where(path, width):
    """The folder for the window title; a long path loses its start, since the end is what matters."""
    room = max(width - 12, 4)
    return path if len(path) <= room else "…" + path[-(room - 1) :]


def main(c):
    view = module_ui.ListView()
    vim = module_modal.Modal(insert_keys=())  # no text entry here: normal mode only
    marked = set()
    while True:
        h, w = c.size()
        col1, col2 = int(w * 0.20), int(w * 0.40)
        col3 = w - col1 - col2
        items, parent = list_items("."), list_items("..")
        view.cursor = max(0, min(view.cursor, len(items) - 1))
        selected = items[view.cursor] if items else None
        preview = read_preview(get_path(selected), h - 2) if selected else []
        sizes = module_files.sizes(".", items)
        where_am_i = f"{view.cursor + 1}/{len(items)}  {module_ui.human(sum(sizes.values()))}" if items else "0/0"
        if selected:  # the permissions of what is selected, like ls -l
            where_am_i = f"{module_files.mode(get_path(selected))}  {where_am_i}"

        c.clear()
        draw_column(c, 0, 0, h, col1, parent, base="..")
        draw_column(c, 0, col1, h, col2, items, view, ".", marked, True, vim,
                    title=where(os.getcwd(), col2), right=where_am_i, sizes=sizes)
        draw_column(c, 0, col1 + col2, h, col3, preview, base=selected or ".")
        c.refresh()

        event = vim.feed(c.key())
        if event is None:
            continue
        if event.kind == "move":
            if view.apply(event.value, len(items), event.count):
                continue
            if LISTED is not None:
                continue  # a list has no folders to walk
            if event.value == "left":
                os.chdir("..")
                view.cursor = 0
            elif event.value == "right" and selected and os.path.isdir(get_path(selected)):
                os.chdir(selected)
                view.cursor = 0
        elif event.kind == "command":
            if event.value in module_modal.QUIT:
                return [] if LISTED is not None else [os.getcwd()]
        elif event.value == " " and selected:
            marked ^= {get_path(selected)}
        elif event.value == "enter":
            if not marked and selected:
                marked.add(get_path(selected))
            return list(marked)


if __name__ == "__main__":
    args = module_cli.parse("3-column file browser. Prints the chosen paths. With -i -, browses a list of paths from a pipe.", "input", required=("input",))
    if args.input == "-":
        LISTED = [name for name in module_cli.stdin_lines() if os.path.lexists(name) or module_cli.warn(f"'{name}' does not exist, skipped")]
        if not LISTED:
            module_cli.die("the list is empty")
    else:
        os.chdir(module_cli.path(args.input, "dir"))
    try:
        result = module_ui.run(main, tty=True)
    except Exception as error:
        module_cli.die(str(error))
    if result:
        print(" ".join(shlex.quote(item) for item in result))
