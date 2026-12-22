"""What dview and the frontend share to open files in the cores: which core reads which extension, and the
`--runs` file the frontend reads (one block per run, a core and its files).

The frontend starts once and gets every run: Ctrl+L is the next content and Ctrl+J the previous one.
"""
import ctypes
from pathlib import Path

import module_cli


class Info(ctypes.Structure):
    """Same layout as `Info` in the cores (core_get_info)."""

    _fields_ = [
        ("name", ctypes.c_char_p),
        ("extension", ctypes.c_char_p),
        ("video_mode", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("aspect", ctypes.c_float),
        ("frames_per_second", ctypes.c_double),
        ("sample_rate", ctypes.c_uint32),
    ]


def core_extensions(library):
    """(extensions, many) of a core: the extensions it declares without the dot ("png jpg" -> {"png", "jpg"}), and whether
    it reads a whole list at once (exports core_load_many). None if it is not one of ours."""
    try:
        lib = ctypes.CDLL(str(library))
        get_info = lib.core_get_info
    except (OSError, AttributeError):
        return None
    info = Info()
    get_info.argtypes = [ctypes.POINTER(Info)]
    get_info(ctypes.byref(info))
    text = (info.extension or b"").decode()
    extensions = {e.lower() for e in text.replace("|", " ").replace(",", " ").split() if e}
    return extensions, hasattr(lib, "core_load_many")


def read_cores(cores):
    """{core name: (set of extensions, reads many files)}. Loading a core runs its start-up code, so the answer is
    kept in the cache and only asked again when the .so changes (size or date)."""
    cache_file = module_cli.cache_dir("viewer") / "cores.json"
    cache = module_cli.load_json(cache_file)
    found, changed = {}, False
    for library in sorted(Path(cores).glob("*.so")):
        stat = library.stat()
        key = f"{stat.st_size}:{stat.st_mtime_ns}"
        saved = cache.get(library.stem)
        if saved and saved.get("key") == key and "many" in saved:
            extensions, many = set(saved["extensions"]), saved["many"]
        else:
            extensions, many = core_extensions(library) or (set(), False)
            cache[library.stem] = {"key": key, "extensions": sorted(extensions), "many": many}
            changed = True
            module_cli.debug(f"asked {library.name}: {sorted(extensions)} many={many}")
        if extensions:
            found[library.stem] = (extensions, many)
    if changed:
        module_cli.save_json(cache_file, cache)
    return found


def runs(items, cores):
    """[(core, [files])]: a core that reads many files gets every consecutive file of its own at once (one frontend,
    one window); any other core gets one file per run."""
    found = []
    for path, core in items:
        if found and found[-1][0] == core and cores[core][1]:
            found[-1][1].append(path)
        else:
            found.append((core, [path]))
    return found


def runs_text(groups, cores):
    """The file the frontend reads (--runs): one block per run, separated by an empty line; the first line of a block
    is the core, the others are the paths of that run."""
    return "\n\n".join(str(Path(cores) / f"{core}.so") + "\n" + "\n".join(paths) for core, paths in groups) + "\n"
