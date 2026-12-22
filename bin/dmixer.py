#!/usr/bin/env python3
"""Volume mixer: every sound device and every program playing or recording (PipeWire / PulseAudio, through pactl).

    Output   the output devices, and the volume of each program that is playing
    Input    the microphones, and the volume of each program that is recording
"""

import json
from collections import namedtuple

import module_cli
import module_modal
import module_ui

STEP, BIG_STEP, TOP = 1, 10, 150  # percent per key press (plain, with Shift), and the loudest a volume goes
BIG = {"J": -BIG_STEP, "L": BIG_STEP}
REFRESH = 1000  # ms: programs start and stop playing on their own
# tab -> (name, (pactl list, pactl object) of the devices, the same of the programs)
TABS = (
    ("Output", ("sinks", "sink"), ("sink-inputs", "sink-input")),
    ("Input", ("sources", "source"), ("source-outputs", "source-output")),
)
HELP = "i k select  j l volume (J L: 10)  m mute  Enter default  Tab output/input  :q quit"

# kind: what pactl calls it in its commands; key: what set-* takes (a device name or a stream index)
Item = namedtuple("Item", "kind key name volumes muted default")


def pactl(*args):
    """The output of pactl, in English and with decimal points whatever the system language is."""
    code, out = module_cli.capture(["env", "LC_ALL=C.UTF-8", "pactl", *args], timeout=3)
    return out if code == 0 else None


def listing(what):
    try:
        return json.loads(pactl("--format=json", "list", what) or "[]")
    except ValueError:
        return []


def volumes(entry):
    return [int(channel["value_percent"].rstrip("%")) for channel in entry.get("volume", {}).values()]


def devices(what, kind):
    default = (pactl(f"get-default-{kind}") or "").strip()
    return [
        Item(kind, e["name"], e.get("description") or e["name"], volumes(e), e["mute"], e["name"] == default)
        for e in listing(what)
        if not (kind == "source" and e["name"].endswith(".monitor"))  # the copy of an output, not a microphone
    ]


def programs(what, kind):
    found = []
    for e in listing(what):
        props = e.get("properties", {})
        app = props.get("application.name") or props.get("node.name") or "?"
        media, pid = props.get("media.name", ""), props.get("application.process.id")
        name = f"{app}: {media}" if media and media != app else app
        if pid:
            name += f"  [{pid}]"
        found.append(Item(kind, e["index"], name, volumes(e), e["mute"], False))
    return found


def change_volume(item, delta):
    """Every channel moves by delta, so the left / right balance stays."""
    if item.volumes:
        levels = [f"{max(0, min(v + delta, max(TOP, v)))}%" for v in item.volumes]
        pactl(f"set-{item.kind}-volume", str(item.key), *levels)


def paint(c, y, x, w, item, selected):
    level = round(sum(item.volumes) / len(item.volumes)) if item.volumes else 0
    name_w = max(w * 45 // 100, 12)
    mark = "●" if item.default else " "
    attr = module_ui.highlight() if selected else 0
    c.put(y, x, module_ui.clip(f" {mark} {item.name}", name_w).ljust(name_w), attr)
    bar_w = w - name_w - 14
    if item.muted:
        c.put(y, x + name_w + 1, "░" * bar_w, module_ui.style("muted"))
    else:
        c.bar(y, x + name_w + 1, bar_w, level * 100 / TOP)
    c.put(y, x + name_w + bar_w + 2, f"{level:3}%", module_ui.style("muted" if item.muted else "bold"))
    if item.muted:
        c.put(y, x + name_w + bar_w + 7, "muted", module_ui.style("alert"))


def main(c):
    vim = module_modal.Modal(insert_keys=())  # no text entry here: normal mode only
    tabs = module_ui.ListView(horizontal=True)
    cursors = [0 for _ in TABS]
    views = [(module_ui.ListView(), module_ui.ListView()) for _ in TABS]
    while True:
        tab = tabs.cursor
        _, device_names, program_names = TABS[tab]
        upper, lower = devices(*device_names), programs(*program_names)
        items = upper + lower
        cursor = cursors[tab] = max(0, min(cursors[tab], len(items) - 1))

        h, w = c.size()
        c.clear()
        c.box(0, 0, 3, w, "dmixer")
        tabs.draw(c, 1, 2, 1, w - 4, [name for name, _, _ in TABS])
        top_h = max(3, min(len(upper) + 2, (h - 3) // 2))
        boxes = ((3, top_h, "devices", upper, 0), (3 + top_h, h - 3 - top_h, "programs", lower, len(upper)))
        for view, (y, box_h, title, rows, first) in zip(views[tab], boxes):
            last = title == "programs"
            end = c.box(y, 0, box_h, w, title, footer=HELP if last else "", reserve=vim.width if last else 0)
            if last:
                vim.draw(c, y + box_h - 1, end)
            selected = first <= cursor < first + len(rows)
            view.cursor = cursor - first if selected else 0
            view.draw(c, y + 1, 1, box_h - 2, w - 2, rows,
                      lambda c_, yy, xx, ww, item, sel: paint(c_, yy, xx, ww, item, sel and selected))
        c.refresh()

        key = c.key(REFRESH)
        if key is None or key == "resize":
            continue
        if key in ("tab", "shift-tab"):
            tabs.cursor = (tab + 1) % len(TABS)
            continue
        typed = bool(vim.digits)  # "25" then l is 25%; l alone is one STEP
        event = vim.feed(key)
        if event is None:
            continue
        item = items[cursor] if items else None
        if event.kind == "move":
            if event.value in ("up", "down"):
                cursors[tab] = max(0, min(cursor + module_ui.Navigator.step(event.value) * event.count, len(items) - 1))
            elif item:
                sign = 1 if event.value == "right" else -1
                change_volume(item, sign * (event.count if typed else STEP))
        elif event.kind == "command":
            if event.value in module_modal.QUIT:
                return
        elif event.value in BIG and item:
            change_volume(item, BIG[event.value])
        elif event.value == "m" and item:
            pactl(f"set-{item.kind}-mute", str(item.key), "toggle")
        elif event.value == "enter" and item and item.kind in ("sink", "source"):
            pactl(f"set-default-{item.kind}", item.key)


if __name__ == "__main__":
    module_cli.parse("Volume mixer: output devices and microphones, and each program playing or recording.")
    module_cli.need("pactl")
    module_ui.run(main)
