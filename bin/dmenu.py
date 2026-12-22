#!/usr/bin/env python3

import os
import subprocess

import module_cli
import module_files
import module_ui

APP_DIRS = [
    "/usr/share/applications",
    "/usr/local/share/applications",
    os.path.expanduser("~/.local/share/applications"),
    "/var/lib/flatpak/exports/share/applications",
    os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
]


def parse_desktop_file(path):
    try:
        with open(path, errors="ignore") as f:
            content = f.read()
    except OSError:
        return None
    if "NoDisplay=true" in content:
        return None
    name = cmd = None
    for line in content.splitlines():
        if line.startswith("Name=") and name is None:
            name = line.split("=", 1)[1]
        if line.startswith("Exec=") and cmd is None:
            cmd = line.split("=", 1)[1].split(" %")[0]
        if name and cmd:
            return {"name": name, "exec": cmd}
    return None


def list_applications():
    apps, seen = [], set()
    for directory in APP_DIRS:
        if not os.path.exists(directory):
            continue
        for entry in module_files.in_folder(directory, {".desktop"}):
            app = parse_desktop_file(str(entry))
            if app and app["exec"] not in seen:
                apps.append(app)
                seen.add(app["exec"])
    return sorted(apps, key=lambda a: a["name"].lower())


def main(c):
    entries = [(a["name"], a["exec"], f"{a['name']} {a['exec']}") for a in list_applications()]
    cmd = module_ui.pick(c, "apps", entries, full=True, fuzzy_match=False)
    if cmd:
        subprocess.Popen(
            cmd.split(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            preexec_fn=os.setsid,
        )


if __name__ == "__main__":
    module_cli.parse("App launcher.")
    module_ui.run(main, tty=True)
