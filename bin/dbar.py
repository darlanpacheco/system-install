#!/usr/bin/env python3

import subprocess
import time

import ui


def stats():
    volume = subprocess.getoutput("wpctl get-volume @DEFAULT_AUDIO_SINK@").split()
    volume = int(float(volume[1]) * 100) if len(volume) > 1 else "-"
    cpu = subprocess.getoutput("sensors | grep -i tctl | grep -oP '\\d+(?=\\.)'")
    gpu = subprocess.getoutput("nvidia-smi | grep -Po '\\d+(?=C )'")
    memv = subprocess.getoutput("free -m | awk '/Mem:/ {printf \"%.1f\", $3/1024}'")
    memnv = subprocess.getoutput("df -m | awk 'NR==2 {printf \"%.1f\", $3/1024}'")
    return f"VOLUME {volume} CPU {cpu} GPU {gpu} MEMV {memv} MEMNV {memnv}"


def main(c):
    right, last = "", 0
    while True:
        if time.time() - last >= 1:
            right, last = stats(), time.time()
        rows, _ = c.size()
        c.clear()
        c.header(rows // 2, "", time.strftime("%H:%M %a %m-%d"), right)
        c.refresh()
        if c.key(100) in ("q", "esc", "ctrl-c"):
            return


if __name__ == "__main__":
    ui.run(main)
