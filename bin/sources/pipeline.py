"""What happens to a file after it is downloaded: extract, convert, rename. Steps come from the site definition.

    {"extract": true}                     unpack the archive next to it (7zz) and delete the archive
    {"pick": ["cue", "iso"]}              the biggest file of the first extension that exists becomes the current file
    {"run": ["chdman", "createcd", "-i", "{input}", "-o", "{output}"], "output": "{slug}.chd"}
                                          run a command; the output becomes the current file
    {"keep": true}                        delete everything in the folder except the current file

Variables in templates: {input} (current file), {output}, {dir}, {slug}, {name}.
"""
import shutil
import subprocess
from pathlib import Path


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
        elif "run" in step:
            output = folder / step.get("output", "{name}").format_map(context)
            command = [part.format_map({**context, "output": output}) for part in step["run"]]
            note(f"{command[0]} {current.name}")
            if shutil.which(command[0]) is None:
                raise RuntimeError(f"{command[0]} not found")
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            if result.returncode:
                output.unlink(missing_ok=True)
                raise RuntimeError(f"{command[0]} failed: {result.stderr.strip()[-200:]}")
            current = output
        elif step.get("keep"):
            for item in folder.iterdir():
                if item != current:
                    shutil.rmtree(item) if item.is_dir() else item.unlink()
    return current
