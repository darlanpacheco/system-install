"""What happens to a file after it is downloaded: extract, convert, rename. Steps come from the site definition.

    {"extract": true}                     unpack the archive next to it (7zz) and delete the archive
    {"pick": ["cue", "iso"]}              the biggest file of the first extension that exists becomes the current file
    {"rename": "{slug}{suffix}"}          rename the current file ({suffix} is its extension, dot included)
    {"run": ["chdman", "createcd", "-i", "{input}", "-o", "{output}"], "output": "{slug}.chd"}
                                          run a command; the output becomes the current file

When the steps end with a result (a file that is not the download), everything else in the item folder is
deleted: the result is all that stays.

Variables in templates: {input} (current file), {output}, {dir}, {slug}, {name}.
"""
import re
import shutil
import subprocess
import time
from pathlib import Path


def log(text):
    from . import LOG
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as file:
        file.write(f"{time.strftime('%F %T')}  {text}\n")


def _log_path():
    from . import LOG
    return LOG


def ccd_to_cue(ccd):
    """A CloneCD image (.ccd + .img) as a .cue chdman reads: one raw 2352-byte file, a TRACK per [TRACK n]."""
    image = ccd.with_suffix(".img")
    if not image.exists():
        raise RuntimeError(f"{ccd.name}: the .img next to it is missing")
    text = ccd.read_text(errors="replace")
    audio = {int(point, 16) for point, control in re.findall(r"Point=0x([0-9a-fA-F]+)\s+ADR=\S+\s+Control=0x([0-9a-fA-F]+)", text)
             if int(control, 16) & 4 == 0}
    lines = [f'FILE "{image.name}" BINARY']
    for number, body in re.findall(r"\[TRACK (\d+)\](.*?)(?=\n\[|\Z)", text, re.S):
        mode = int(re.search(r"MODE=(\d)", body).group(1)) if "MODE=" in body else 1
        lba = max(0, int(re.search(r"INDEX 1=(-?\d+)", body).group(1)))
        kind = "AUDIO" if int(number) in audio else f"MODE{1 if mode == 1 else 2}/2352"
        lines += [f"  TRACK {int(number):02d} {kind}",
                  f"    INDEX 01 {lba // 4500:02d}:{lba // 75 % 60:02d}:{lba % 75:02d}"]
    cue = ccd.with_suffix(".cue")
    cue.write_text("\n".join(lines) + "\n")
    log(f"ccd: {ccd.name} -> {cue.name}")
    return cue


def repair_cue(cue):
    """A .cue whose FILE lines name files that are not there (the archive renamed them): point them at the
    files of the same extension that no line matches, in name order."""
    text = cue.read_text(errors="replace")
    names = re.findall(r'^\s*FILE\s+"([^"]+)"', text, re.M)
    missing = [n for n in names if not (cue.parent / n).exists()]
    if not missing:
        return
    taken = {cue.parent / n for n in names}
    for name in missing:
        spare = sorted(p for p in cue.parent.iterdir() if p.is_file() and p not in taken
                       and p.suffix.lower() == Path(name).suffix.lower())
        if spare:
            text = text.replace(f'"{name}"', f'"{spare[0].name}"')
            taken.add(spare[0])
            log(f"cue: {name} -> {spare[0].name}")
    cue.write_text(text)


def run_steps(steps, saved, slug, stage=None):
    """Apply `steps` to the downloaded `saved` path. Returns the final path."""
    folder = saved.parent
    current = saved
    note = stage or (lambda text: None)
    for step in steps:
        context = {"input": current, "dir": folder, "slug": slug, "name": current.name}
        if step.get("extract"):
            note(f"extracting {current.name}")
            tool = shutil.which("7zz") or shutil.which("7z") or shutil.which("7za")
            if not tool:
                raise RuntimeError("7zz is needed to extract (install 7zip)")
            subprocess.run([tool, "x", "-y", f"-o{folder}", str(current)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            current.unlink()
            current = folder
        elif "pick" in step:
            base = current if current.is_dir() else current.parent
            everything = [p for p in base.rglob("*") if p.is_file()]
            found = []
            for extension in step["pick"]:  # the order is a preference: a .cue wins over a .iso
                found = [p for p in everything if p.suffix.lower() == "." + extension.lower().lstrip(".")]
                if found:
                    break
            if not found:
                raise RuntimeError(f"nothing like {'/'.join(step['pick'])} after extracting")
            current = max(found, key=lambda p: p.stat().st_size)
            if current.suffix.lower() == ".ccd":
                current = ccd_to_cue(current)
            if current.suffix.lower() == ".cue":
                repair_cue(current)
        elif "rename" in step:
            target = current.with_name(step["rename"].format_map({**context, "suffix": current.suffix}))
            if target != current:
                current.rename(target)
                current = target
        elif "run" in step:
            output = folder / step.get("output", "{name}").format_map(context)
            command = [part.format_map({**context, "output": output}) for part in step["run"]]
            note(f"{command[0]} {current.name}")
            if shutil.which(command[0]) is None:
                raise RuntimeError(f"{command[0]} not found")
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            log(f"{' '.join(command)}  ->  {result.returncode}")
            if result.returncode:
                output.unlink(missing_ok=True)
                log(result.stderr.strip()[-2000:])
                raise RuntimeError(f"{command[0]} failed (details in {_log_path()}): {result.stderr.strip()[-120:]}")
            current = output
    if current.is_file() and current != saved:
        for item in folder.iterdir():
            if item != current:
                log(f"cleanup: {item.name}")
                shutil.rmtree(item) if item.is_dir() else item.unlink()
    return current
