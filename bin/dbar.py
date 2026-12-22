#!/usr/bin/env python3

import os
import time

import module_cli
import module_modal
import module_system
import module_ui


def read_volume():
    out = module_cli.capture(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=1)[1].split()
    try:
        return int(float(out[1]) * 100)
    except (ValueError, IndexError):
        return None


def stats(gpu):
    """volume, temperatures and memory in one line; the readers come from module_system.py."""
    volume = read_volume()
    cpu_temp = module_system.read_temp(module_system.find_hwmon("k10temp", "coretemp", "zenpower"))
    gpu_temp = gpu.data["temp"] if gpu.data else None
    mem, root = module_system.meminfo(), os.statvfs("/")
    return " ".join(
        [
            f"VOLUME {volume if volume is not None else '-'}",
            f"CPU {cpu_temp:.0f}" if cpu_temp is not None else "CPU -",
            f"GPU {gpu_temp:.0f}" if gpu_temp is not None else "GPU -",
            f"MEMV {(mem['MemTotal'] - mem['MemAvailable']) / 2**30:.1f}",
            f"MEMNV {(root.f_blocks - root.f_bfree) * root.f_frsize / 2**30:.1f}",
        ]
    )


def main(c):
    gpu = module_system.Gpu()
    right, last = "", 0
    vim = module_modal.Modal(insert_keys=(), allow=())
    while True:
        if time.time() - last >= 1:
            right, last = stats(gpu), time.time()
        rows, _ = c.size()
        c.clear()
        c.header(rows // 2, "", time.strftime("%H:%M %a %m-%d"), right)
        vim.draw(c, rows - 1, c.size()[1])
        c.refresh()
        key = c.key(100)
        if key is None or key == "resize":
            continue
        event = vim.feed(key)
        if key == "ctrl-c" or (event and event.kind == "command" and event.value in module_modal.QUIT):
            return


if __name__ == "__main__":
    module_cli.parse("Status bar: clock, volume, temperatures and memory.")
    module_ui.run(main)
