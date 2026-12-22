#!/usr/bin/env python3
import argparse
import array
import json
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
import wave
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path

import module_cli
import module_files
import module_input
import module_modal
import module_osk
import module_system
import module_trash
import module_ui
import module_viewer
from sources import discover as source_names, folder as sources_folder
from sources.module_browse import ROOT as SOURCES_TAB, Browser, is_virtual, source_of

TAB_ORDER = ["roms", "musics", "animes", "movies"]
IGNORED_FOLDERS = {"projects", "sources"}  # "sources" is the tab of the download sources

EMULATOR = Path("projects/frontend/builds/linux/frontend")
CORES = Path("projects/frontend/builds/linux/cores")

CORE = "core"
NATIVE = "native"
MINECRAFT = "minecraft"
MUSIC = "music"
VIDEO = "video"
SOURCE = "source"      # a folder of the sources tab
DOWNLOAD = "download"  # a remote file: Enter downloads it
MORE = "more"          # next page of a search
SAVED = "saved"        # something already downloaded
MISSING = "missing"    # on the -F list but not in the library: shown with ☆, so what is lacking can be seen
EVERYTHING = "all"     # the folder that lists every file of the tab at once
ALL = "*"              # its name inside a path, which no real folder uses


RULES = {
    ".cps1": (CORE, "capcom-cps1"),
    ".cps2": (CORE, "capcom-cps2"),
    ".cps3": (CORE, "capcom-cps3"),
    ".neo": (CORE, "snk-neogeo"),
    ".iso": (CORE, "microsoft-360"),
    ".z64": (CORE, "nintendo-64"),
    ".gba": (CORE, "nintendo-gba"),
    ".sfc": (CORE, "nintendo-super"),
    ".nes": (CORE, "nintendo-nes"),
    ".sms": (CORE, "sega-master-system"),
    ".gen": (CORE, "sega-mega-drive"),
    ".nsp": (CORE, "nintendo-switch"),
    ".nup": (CORE, "nintendo-switch-2"),
    ".ps1": (CORE, "sony-ps1"),
    ".ps2": (CORE, "sony-ps2"),
    ".tar": (CORE, "sony-ps4"),
    ".cbz": (CORE, "file-cbz"),
    ".jpg": (CORE, "file-jpg"),
    ".jpeg": (CORE, "file-jpg"),
    ".png": (CORE, "file-png"),
    ".webp": (CORE, "file-webp"),
    ".gif": (VIDEO, None),
    ".pc": (NATIVE, None),
    ".minecraft": (MINECRAFT, "install"),
    ".modpack": (MINECRAFT, "modpack"),
    ".fabric": (MINECRAFT, "fabric"),
    ".mcconfig": (MINECRAFT, "settings"),
    ".ogg": (MUSIC, None),
    ".mp3": (MUSIC, None),
    ".flac": (MUSIC, None),
    ".opus": (MUSIC, None),
    ".m4a": (MUSIC, None),
    ".mkv": (CORE, "file-mkv"),
    ".webm": (CORE, "file-webm"),
    ".mp4": (CORE, "file-mp4"),
    ".m4v": (CORE, "file-mp4"),
    ".avi": (VIDEO, None),
    ".mov": (VIDEO, None),
}

GAMES_DIR = Path("~/Games").expanduser()
MINECRAFT_DIR = Path("~/.minecraft").expanduser()
MINECRAFT_KEEP = ["saves"]
PLAYER_NAME = "Darlan"
LANGUAGE = "english"
NATIVE_SCRIPT = r"""
rom_path="$1" runtime_dir="$2" name="$3" language="$4"

if [[ ! -d "$runtime_dir" ]]; then
    mkdir -p "$runtime_dir"
    7zz x "$rom_path" -o"$runtime_dir" || { rm -rf "$runtime_dir"; exit 1; }
fi

find "$runtime_dir" -type d -name steam_settings -print0 |
while IFS= read -r -d '' steam_settings_dir; do
    echo "$language" > "$steam_settings_dir/force_language.txt"
    echo "$name" > "$steam_settings_dir/force_account_name.txt"
done

cat > "$runtime_dir/CODEPUNKS.ini" <<EOF
[Settings]
AccountId=c0d3c0d3-c0d3-c0d3-c0d3-c0d3c0d3c0d3
UserName=$name
Language=$language
Offline=1
EOF

cd "$runtime_dir" || exit 1
rom_file="$(basename "$rom_path")"
exe_path="$(readlink -f "./${rom_file%.*}.exe")"
exec gamescope -f -W 1920 -H 1080 -- mangohud umu-run "$exe_path"
"""

MINECRAFT_SCRIPT = r"""
mode="$1" archive="$2" dir="$3" user="$4"
shift 4
keep=("$@")
marker="$dir/.arcadia"

version() {
    local jar
    jar="$(ls "$dir"/vanilla-*.jar 2>/dev/null | head -n1)"
    [[ -n "$jar" ]] || return 1
    jar="$(basename "$jar")"
    jar="${jar#vanilla-}"
    echo "${jar%.jar}"
}

launch() {
    local ver index libs cp main extra
    ver="$(version)" || { echo "No Minecraft installed in $dir"; exit 1; }
    index="$(basename "$(ls "$dir"/assets/indexes/*.json | head -n1)" .json)"
    libs="$(find "$dir/libraries" -name '*.jar' | tr '\n' ':')"
    cp="$dir/vanilla-$ver.jar:$libs"
    main="net.minecraft.client.main.Main"
    extra=(--version "$ver")
    if [[ "$mode" == modpack ]]; then
        main="net.fabricmc.loader.impl.launch.knot.KnotClient"
        extra=()
    fi
    cd "$dir" || exit 1
    exec java -Xmx2G -Xms2G -cp "$cp" "$main" --username "$user" --gameDir "$dir" \
        --assetsDir "$dir/assets" --assetIndex "$index" --uuid 0 --accessToken 0 \
        --userType legacy --fullscreen "${extra[@]}"
}

install_minecraft() {
    case "$dir" in "$HOME"/?*) ;; *) echo "Refusing to touch $dir"; exit 1;; esac
    mkdir -p "$dir"
    local args=() k
    for k in "${keep[@]}"; do args+=(! -name "$k"); done
    find "$dir" -mindepth 1 -maxdepth 1 "${args[@]}" -exec rm -rf {} + || exit 1
    7zz x -y "$archive" -o"$dir" >/dev/null || exit 1
    echo "$archive" > "$marker"
    local s
    for s in "$(dirname "$archive")"/*.mcconfig; do
        [[ -e "$s" ]] && apply_settings "$s"
    done
    echo "Installed $(basename "$archive"). Run it again to play."
}

apply_settings() {
    7zz x -y "$1" -o"$dir" >/dev/null || exit 1
    echo "Applied $(basename "$1")"
}

install_modpack() {
    local ver tmp root
    ver="$(version)" || { echo "Install a .minecraft first"; exit 1; }
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    7zz x -y "$archive" -o"$tmp" >/dev/null || exit 1
    rm -rf "$tmp/.git"
    root="$tmp"
    if [[ ! -d "$tmp/mods" && ! -d "$tmp/config" ]]; then
        root="$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -n1)"
        if [[ "$(basename "$root")" != "$ver" ]]; then
            echo "Modpack is for $(basename "$root"), installed Minecraft is $ver"; exit 1
        fi
    fi
    cp -a "$root"/. "$dir"/
    echo "$archive" >> "$marker"
    echo "Installed $(basename "$archive"). Run it again to play."
}

install_fabric() {
    local ver want
    ver="$(version)" || { echo "Install a .minecraft first"; exit 1; }
    want="$(basename "$archive" .fabric)"
    want="${want#fabric-}"
    if [[ "$want" != "$ver" ]]; then
        echo "This Fabric is for Minecraft $want, installed is $ver"; exit 1
    fi
    java -jar "$archive" client -dir "$dir" -mcversion "$ver" -noprofile || exit 1
    echo "Fabric installed on Minecraft $ver."
}

if [[ "$mode" == fabric ]]; then
    install_fabric
elif [[ "$mode" == settings ]]; then
    mkdir -p "$dir"
    apply_settings "$archive"
elif [[ -f "$marker" ]] && grep -qxF "$archive" "$marker"; then
    launch
elif [[ "$mode" == modpack ]]; then
    install_modpack
else
    install_minecraft
fi
"""

VIDEO_COMMAND = ["gamescope", "-f", "-W", "1920", "-H", "1080", "--", "mpv", "--vo=gpu"]
MUSIC_COMMAND = ["mpv", "--no-video"]
CACHE_DIR = module_cli.cache_dir("arcadia")
CONFIG_DIR = module_cli.config_dir("arcadia")
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_DIR = CACHE_DIR
KILL_TIMEOUT = 3.0

HELP = "ik move  j back  l folder  Tab tab  Enter open  x close  X close all  M move  d delete  D folder  / search  s online  o options  :q quit"
OPTIONS_HELP = "i k option  j l value  Enter or Esc close"
PAD_PAUSED_HELP = "Home or Select+Start closes the game"


def load_config():
    return module_cli.load_json(CONFIG_FILE)


def save_config(config):
    module_cli.save_json(CONFIG_FILE, config)


def set_frontend_option(root, key, value):
    try:
        done = subprocess.run([str(root / EMULATOR), "--set", f"{key}={value}"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return not (done.stdout + done.stderr).startswith("error")


def read_frontend_options(root):
    try:
        done = subprocess.run([str(root / EMULATOR), "--options"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    options = []
    for line in (done.stdout + done.stderr).splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and parts[3]:
            options.append({"key": parts[0], "current": parts[1], "default": parts[2], "values": parts[3].split("|")})
    return options


@dataclass
class Entry:
    name: str
    path: Path
    is_dir: bool
    label: str = ""
    color: str = ""  # theme role
    target: str = ""
    command: list = None
    needs: Path = None
    kind: str = ""
    favorite: bool = False


@dataclass
class Running:
    entry: Entry
    category: str
    proc: subprocess.Popen
    log: Path
    deadline: float = 0.0
    targets: set = field(default_factory=set)


def send(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


SOUND_RATE = 44100
SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"

SOUNDS = {
    "move": (0.14, [(1480, 1320, 0.028, "sine")]),
    "tab": (0.20, [(880, 880, 0.035, "tri"), (1320, 1320, 0.06, "tri")]),
    "enter": (0.20, [(660, 660, 0.04, "tri"), (990, 990, 0.07, "tri")]),
    "back": (0.20, [(784, 784, 0.045, "tri"), (523, 523, 0.09, "tri")]),
    "launch": (0.20, [(523, 523, 0.05, "square"), (659, 659, 0.05, "square"),
                      (784, 784, 0.05, "square"), (1047, 1047, 0.20, "square")]),
    "close": (0.18, [(700, 160, 0.24, "square")]),
    "error": (0.20, [(165, 165, 0.08, "square"), (0, 0, 0.035, "sine"),
                     (165, 165, 0.12, "square")]),
    "start": (0.22, [(392, 392, 0.07, "tri"), (523, 523, 0.07, "tri"),
                     (659, 659, 0.07, "tri"), (784, 784, 0.07, "tri"),
                     (1047, 1047, 0.35, "tri")]),
    "connect": (0.20, [(660, 660, 0.05, "sine"), (990, 990, 0.10, "sine")]),
    "disconnect": (0.20, [(990, 990, 0.05, "sine"), (660, 660, 0.10, "sine")]),
    "bind": (0.20, [(1175, 1175, 0.06, "tri")]),
}


def oscillator(shape, phase):
    if shape == "tri":
        return 2 / math.pi * math.asin(math.sin(phase))
    if shape == "square":
        return math.sin(phase) + math.sin(3 * phase) / 3 + math.sin(5 * phase) / 5
    return math.sin(phase)


def render_sound(volume, segments):
    out, phase = [], 0.0
    attack = int(0.003 * SOUND_RATE)
    for f0, f1, seconds, shape in segments:
        n = max(1, int(seconds * SOUND_RATE))
        for i in range(n):
            if not f0:
                out.append(0.0)
                continue
            t = i / n
            phase += 2 * math.pi * f0 * (f1 / f0) ** t / SOUND_RATE
            envelope = min(1.0, i / attack) * (1 - t) ** 1.5
            out.append(oscillator(shape, phase) * envelope)
    peak = max(1e-9, max(abs(s) for s in out))
    return array.array("h", (int(s / peak * volume * 32767) for s in out))


class Sounds:

    def __init__(self, enabled):
        self.enabled = enabled
        self.player = shutil.which("pw-play") or shutil.which("paplay")
        self.dir = SOUNDS_DIR
        self.procs = []
        self.last_move = 0.0
        if self.player:
            self.generate()

    @property
    def available(self):
        return self.player is not None

    def generate(self):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            for name, (volume, segments) in SOUNDS.items():
                path = self.dir / f"{name}.wav"
                if path.exists():
                    continue
                tmp = path.with_suffix(".tmp")
                with wave.open(str(tmp), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(SOUND_RATE)
                    wav.writeframes(render_sound(volume, segments).tobytes())
                tmp.replace(path)
        except OSError:
            self.player = None

    def play(self, name):
        if not (self.enabled and self.player):
            return
        if name == "move":
            now = time.monotonic()
            if now - self.last_move < 0.04:
                return
            self.last_move = now
        custom = CONFIG_DIR / "sounds" / f"{name}.wav"
        path = custom if custom.exists() else self.dir / f"{name}.wav"
        self.reap()
        try:
            self.procs.append(subprocess.Popen(
                [self.player, str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ))
        except OSError:
            pass

    def reap(self):
        self.procs = [p for p in self.procs if p.poll() is None]


BIND_STEPS = [
    ("confirm", "Confirm / open  (A / ✕)"),
    ("back", "Back  (B / ○)"),
    ("close", "Close selected  (X / □)"),
    ("prev_sub", "Previous tab  (LB / L1)"),
    ("next_sub", "Next tab  (RB / R1)"),
    ("page_up", "Page up  (LT / L2)"),
    ("page_down", "Page down  (RT / R2)"),
    ("select", "Select / Back / Share"),
    ("start", "Start / Menu / Options"),
    ("home", "Home / Guide"),
]


@dataclass
class Binder:
    pad: module_input.Pad = None
    step: int = 0
    codes: dict = field(default_factory=dict)


def platform_color(label):
    if not label:
        return 0
    return module_ui.label_role(label)


FAVORITES = set()  # {(platform folder, file name without extension)}, from the -F list


def favorite_key(root, path):
    """(platform, game) of a file in <library>/roms/<platform>/..., the way the list names it."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:  # not in the library (a source's own folder)
        return None
    return (parts[1], path.stem) if len(parts) > 2 and parts[0] == "roms" else None


def load_favorites(list_file):
    try:
        data = json.loads(Path(list_file).expanduser().read_text())
        return {(platform, name) for platform, names in data["platforms"].items() for name in names}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        module_cli.die(f"Invalid list {list_file}: {error}")


def file_entry(root, tab, path):
    rule = RULES.get(path.suffix.lower())
    if rule is None:
        return None
    kind, core_name = rule
    folder = path.parent.relative_to(tab).as_posix()
    label = "" if folder == "." else folder
    name, needs = path.stem, None
    if kind == CORE:
        needs = root / CORES / f"{core_name}.so"
        command = ["mangohud", str(root / EMULATOR), "--core", str(needs), str(path)]
        label = label or core_name
    elif kind == NATIVE:
        command = ["bash", "-c", NATIVE_SCRIPT, "arcadia-native",
                   str(path), str(GAMES_DIR / path.stem), PLAYER_NAME, LANGUAGE]
    elif kind == MINECRAFT:
        command = ["bash", "-c", MINECRAFT_SCRIPT, "arcadia-minecraft", core_name,
                   str(path), str(MINECRAFT_DIR), PLAYER_NAME, *MINECRAFT_KEEP]
    elif kind == MUSIC:
        command = [*MUSIC_COMMAND, str(path)]
    else:
        command = [*VIDEO_COMMAND, str(path)]
    label = label or kind
    return Entry(name, path, False, label, platform_color(label), str(path), command, needs, kind,
                 favorite_key(root, path) in FAVORITES)


def missing_entries(root, tab, entries):
    """The games of the -F list that are not in this folder (only the roms folder has them), as ☆ rows."""
    if tab != root / "roms":
        return []
    have = {favorite_key(root, e.path) for e in entries}
    return [Entry(name, tab / platform / name, False, platform, "dim", "", None, None, MISSING, True)
            for platform, name in sorted(FAVORITES - have)]


def other_entry(path):
    """A file arcadia has no way to open (an archive, a torrent, a partial download): listed all the same."""
    label = "partial" if path.suffix == ".part" else path.suffix.lstrip(".")
    return Entry(path.name, path, False, label, 0, str(path), kind=SAVED)


def load_entries(root, tab):
    """Every file below a folder, in every tab: the ones that open and the ones that do not."""
    games, others = [], []
    for path in module_files.walk(tab):
        entry = file_entry(root, tab, path)
        if entry:
            games.append(entry)
        else:
            others.append(other_entry(path))
    entries = games + others + missing_entries(root, tab, games)  # only what opens counts as having a game
    entries.sort(key=lambda e: (module_files.natural_key(e.name), e.label))
    return entries


def load_tabs(root):
    order = {name: i for i, name in enumerate(TAB_ORDER)}
    tabs = {}
    for folder in module_files.children(root):
        if folder.is_dir() and folder.name not in IGNORED_FOLDERS:
            tabs[folder] = load_entries(root, folder)  # an empty folder is still a tab
    folders = sorted(tabs, key=lambda d: (order.get(d.name, len(order)), module_files.natural_key(d.name)))
    return [*(Entry(d.name, d, True) for d in folders), Entry("sources", SOURCES_TAB, True, kind=SOURCE)], tabs


def source_entry(node):
    """A sources.module_browse Node as a list row."""
    kinds = {"folder": SOURCE, "file": DOWNLOAD, "more": MORE, "saved": SAVED}
    remote = node.kind == "file"  # on the site, not on disk: Enter downloads it
    label = f"↓ {node.info}".strip() if remote else node.label
    return Entry(("↓ " if remote else "") + node.name, node.path, node.kind == "folder", label,
                 platform_color(node.label), node.info, None, None, kinds[node.kind])


# Navigation comes from module_ui.NAV (through module_ui.Navigator); this table only has what is specific to the launcher.
# left / right (j l, the d-pad) walk the tree: "prev_tab" / "next_tab" are the names module_input.py gives the d-pad.
# "prev_sub" / "next_sub" (Tab, LB / RB) change the tab.
NAV_ACTIONS = {"up": "up", "down": "down", "left": "prev_tab", "right": "next_tab"}
KEYS = {
    "tab": "next_sub", "shift-tab": "prev_sub",
    "[": "prev_sub", "H": "prev_sub",
    "]": "next_sub", "L": "next_sub",
    "enter": "confirm",
    "x": "close",
    "X": "close_all",
    "esc": "back", "backspace": "back",
    "r": "reload",
    "s": "find",
    "m": "sound",
    "M": "relocate",
    "d": "delete",
    "D": "delete_group",
    "c": "setup",
    "o": "options",
    "O": "options_global",
}


def key_action(key):
    return NAV_ACTIONS.get(module_ui.Navigator.lookup(key)) or KEYS.get(key)


class App:
    def __init__(self, c, root):
        self.c = c
        self.root = root
        self.sources = sources_folder(root)
        self.lists = {}
        self.running_attr = module_ui.style("success")
        self.tabs = module_ui.ListView(horizontal=True)  # the categories
        self.list_top, self.list_rows = 4, 10  # first row and height of the list, set when drawing
        self.trees = {}  # folder -> (the flat list it came from, its rows)
        self.source_names = list(source_names())  # the folders of the sources tab
        self.stack = []
        self.cat = 0
        self.vim = module_modal.Modal(insert_keys=("/",))  # insert mode = the search field
        self.query = ""
        self.confirm_quit = False
        self.confirm_delete = None  # (path, text) waiting for y
        self.binder = None
        self.options_view = None
        self.mover = None  # the folder picker of `M`: {"source": Path, "folder": Path, "row": int}
        self.message = ""
        self.running = []
        self.config = load_config()
        self.sounds = Sounds(self.config.get("sound", True))
        self.pads = module_input.Gamepads(self.config, save_config)
        self.categories, self.cache = load_tabs(root)
        self.browser = Browser(self.sources)
        for name in self.browser.factories:  # a source that keeps an index on disk (local) builds it in the background now
            warm = getattr(self.browser.source(name), "warm", None)
            if warm:
                threading.Thread(target=warm, daemon=True).start()
        self.downloads = []
        self.osk = None  # the search keyboard while it is open
        self.osk_source = ""

    @property
    def searching(self):
        return self.vim.mode == module_modal.INSERT

    @searching.setter
    def searching(self, on):
        self.vim.set_mode(module_modal.INSERT if on else module_modal.NORMAL)

    @property
    def cwd(self):
        if self.stack:
            return self.stack[-1]
        if self.categories:
            return self.categories[self.cat].path
        return self.root

    @property
    def category(self):
        return self.categories[self.cat].name if self.categories else ""

    def entries(self, path=None):
        path = path or self.cwd
        if is_virtual(path):  # sources: the network is never touched while drawing, only local lists are built here
            local = len(path.parts) <= 2 or (self.browser is not None and path in self.browser.queries)
            if path not in self.cache and local:
                self.load_virtual(path, quiet=True)
            return self.cache.get(path, [])
        if path not in self.cache:
            self.cache[path] = load_entries(self.root, path)
        return self.cache[path]

    def source_folder(self, name):
        """The folder of a source, read like a library folder (created when missing)."""
        folder = self.sources / name
        folder.mkdir(parents=True, exist_ok=True)
        return load_entries(self.root, folder)

    def load_virtual(self, path, quiet=False):
        """Fill the rows of a sources folder. False, with a message, if it fails."""
        if len(path.parts) == 1:  # the tab: everything saved, each source a group like the folders of the other tabs
            self.cache[path] = [e for name in sorted(self.source_names) for e in self.source_folder(name)]
            return True
        if len(path.parts) == 2:  # <source>: the real folder on disk
            self.cache[path] = self.source_folder(path.parts[1])
            return True
        try:
            if self.browser is None:
                self.browser = Browser(self.sources)
            nodes = self.browser.children(path)
        except Exception as error:
            if not quiet:
                self.fail(f"{path.name}: {error}")
            return False
        self.cache[path] = [source_entry(n) for n in nodes]
        return True

    # --- the tree: every tab is a folder, walked like in dexplorer ------------------------------------------

    def tree(self, folder, flat):
        """The rows of `folder`: every subfolder on disk (empty ones too), then its files, out of the flat list of
        everything below it."""
        known = self.trees.get(folder)
        if known and known[0] is flat:
            return known[1]
        folders, found = {p.name for p in module_files.children(folder) if p.is_dir()}, []
        for entry, rest in self.below(folder, flat):
            name, deeper, _ = rest.partition(os.sep)
            if deeper:
                folders.add(name)
            else:
                found.append(entry)
        rows = [Entry(name, folder / name, True) for name in sorted(folders, key=module_files.natural_key)] + found
        self.trees[folder] = (flat, rows)
        return rows

    @staticmethod
    def below(folder, flat):
        """(entry, its path inside `folder`) of the entries under a folder. By text: a tab may have 30 thousand
        files, and Path.parents is far too slow for that."""
        prefix = os.path.join(str(folder), "")
        for entry in flat:
            path = str(entry.path)
            if path.startswith(prefix):
                yield entry, path[len(prefix):]

    def everything(self, folder):
        return Entry("all", folder / ALL, True, kind=EVERYTHING)

    def rows(self, path=None):
        """What a folder shows. The path is a library folder, or a virtual one of the sources tab."""
        path = path or self.cwd
        if path.name == ALL:
            return self.entries(path.parent)
        if path == SOURCES_TAB:  # every source is a folder, also the ones with nothing saved yet
            return [self.everything(path), *(Entry(name, path / name, True, kind=SOURCE)
                                             for name in sorted(self.source_names))]
        if is_virtual(path):
            if len(path.parts) == 2:  # <source>: what was saved from it, a folder on disk
                return self.tree(self.sources / path.parts[1], self.entries(path))
            return self.entries(path)  # search results and what is inside them
        if self.sources in path.parents:  # deeper inside what a source saved
            name = path.relative_to(self.sources).parts[0]
            return self.tree(path, self.entries(SOURCES_TAB / name))
        if not self.categories:
            return []
        tab = self.categories[self.cat].path
        rows = self.tree(path, self.entries(tab))
        return [self.everything(tab), *rows] if path == tab and any(e.is_dir for e in rows) else rows

    def flat(self, path):
        """Every file below a folder, however deep: what the search looks in."""
        if path.name == ALL or path == SOURCES_TAB:
            return self.entries(path.parent if path.name == ALL else path)
        if is_virtual(path):
            return self.entries(path)
        if self.sources in path.parents:
            flat = self.entries(SOURCES_TAB / path.relative_to(self.sources).parts[0])
        else:
            flat = self.entries(self.categories[self.cat].path) if self.categories else []
        return [e for e, _ in self.below(path, flat)]

    def source_name(self):
        """The source the current folder belongs to, or ""."""
        path = self.cwd
        if is_virtual(path):
            name = source_of(path)
            return "" if name == ALL else name
        return path.relative_to(self.sources).parts[0] if self.sources in path.parents else ""

    def crumb(self):
        """Where we are, in words: roms/nintendo-64."""
        path = self.cwd
        if is_virtual(path) and path != SOURCES_TAB and path.name != ALL and self.browser is not None:
            return self.browser.crumb(path)
        return "/".join([self.category, *("all" if p.name == ALL else p.name for p in self.stack)])

    def visible(self):
        words = self.query.lower().split()
        if not words:
            return self.rows()
        return [e for e in self.flat(self.cwd) if all(w in f"{e.name} {e.label}".lower() for w in words)]

    @property
    def listview(self):
        return self.lists.setdefault(self.cwd, module_ui.ListView())

    def selected(self, items):
        if not items:
            return None
        self.listview.move(0, len(items))
        return items[self.listview.cursor]

    def move(self, delta, items):
        if items:
            old = self.listview.cursor
            self.listview.move(delta, len(items))
            if self.listview.cursor != old:
                self.sounds.play("move")

    def switch_category(self, delta):
        if self.categories and (len(self.categories) > 1 or self.stack):
            self.cat = (self.cat + delta) % len(self.categories)
            self.stack.clear()
            self.clear_search()
            self.sounds.play("tab")

    def clear_search(self):
        self.query = ""
        self.searching = False

    def running_for(self, entry):
        for run in self.running:
            if run.entry.path == entry.path:
                return run
        return None

    def pad_paused(self):
        return any(not r.deadline and r.entry.kind != MUSIC for r in self.running)

    def fail(self, message):
        self.message = message
        self.sounds.play("error")


    def launch(self, entry):
        if self.running_for(entry):
            self.fail(f"{entry.name} is already running (x closes it)")
            return
        if entry.needs and not entry.needs.exists():
            self.fail(f"{entry.needs.name} isn't built yet, can't open {entry.name}")
            return

        for run in self.running:
            if run.category == self.category:
                self.close(run)

        command = self.folder_command(entry) or list(entry.command)
        if entry.kind == CORE:
            overrides = self.config.get("options", {}).get(entry.target, {})
            command += [f"--{key.lower()}={value}" for key, value in overrides.items()]

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log = LOG_DIR / f"{entry.label}-{entry.path.name}.log"
        try:
            with open(log, "wb") as out:
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as err:
            self.fail(f"Error opening {entry.name}: {err}")
            return

        self.running.append(Running(entry, self.category, proc, log))
        self.message = f"▶ {entry.name}"
        self.sounds.play("launch")

    def folder_command(self, entry):
        """A file viewer (file-*) opens the whole list on screen, not just the file: Ctrl+L is the next content and
        Ctrl+J the previous one, in the same window. It starts at this file; the files before it come after the end."""
        def reader(e):
            return e.kind == CORE and e.needs and e.needs.stem.startswith("file-")
        if not reader(entry):
            return None
        cores = module_viewer.read_cores(self.root / CORES)
        items = [(str(e.path), e.needs.stem) for e in self.visible() if reader(e) and e.needs.stem in cores]
        start = next((i for i, (path, _) in enumerate(items) if path == str(entry.path)), None)
        if start is None:
            return None
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        runs_file = LOG_DIR / f"{self.category}.runs"
        runs_file.write_text(module_viewer.runs_text(module_viewer.runs(items[start:] + items[:start], cores), self.root / CORES))
        return ["mangohud", str(self.root / EMULATOR), "--runs", str(runs_file)]

    def close(self, run):
        if run.deadline:
            return
        run.targets = module_system.process_tree(run.proc.pid)
        send(run.targets, signal.SIGTERM)
        run.deadline = time.monotonic() + KILL_TIMEOUT

    def close_all(self):
        for run in self.running:
            self.close(run)

    def poll(self):
        self.poll_downloads()
        now = time.monotonic()
        for run in list(self.running):
            code = run.proc.poll()

            if run.deadline:
                leftovers = {p for p in run.targets if module_system.alive(p)}
                if leftovers and now >= run.deadline:
                    send(leftovers, signal.SIGKILL)
                if code is None or leftovers:
                    continue
                self.running.remove(run)
                self.message = f"■ {run.entry.name} closed"
            elif code is not None:
                self.running.remove(run)
                if code:
                    self.fail(f"{run.entry.name} exited with code {code} (log: {run.log})")
                else:
                    self.message = f"■ {run.entry.name} finished"
        self.sounds.reap()

    def quit_and_close(self):
        self.close_all()
        self.message = "Closing everything..."
        self.draw()
        while self.running:
            self.poll()
            time.sleep(0.1)


    def status_text(self):
        pads = list(self.pads.pads.values())
        if not pads:
            pad = "no controller"
        elif len(pads) == 1:
            pad = f"◆ {pads[0].name}"
        else:
            pad = f"◆ {len(pads)} controllers"
        if not self.sounds.available:
            sound = ""
        else:
            sound = "  ♪ on" if self.sounds.enabled else "  ♪ off"
        return pad + sound

    def draw(self):
        c = self.c
        c.clear()
        h, w = c.size()
        if h < 14 or w < 40:
            c.put(0, 0, "Terminal too small")
            c.refresh()
            return

        # window 1: the tabs, named "arcadia" on its bottom border
        c.box(0, 0, 3, w, "arcadia", right=self.status_text())
        self.tabs.cursor = self.cat
        self.tabs.draw(c, 1, 2, 1, w - 4, [cat.name for cat in self.categories])

        # window 2: the current folder, named on its bottom border (roms/nintendo-64), position on the right
        self.list_top, self.list_rows = 4, h - 6
        items = self.visible()
        current = self.selected(items)
        if self.mover:
            c.box(3, 0, h - 3, w, "move to")
            self.draw_mover(h, w)
            c.refresh()
            return
        if self.options_view:
            c.box(3, 0, h - 3, w, "options")
            self.draw_options(h, w)
            c.refresh()
            return
        position = f"{self.listview.cursor + 1}/{len(items)}" if items else "0"
        if self.running:
            position = f"▶ {len(self.running)}  {position}"
        footer, footer_role = self.footer(current)
        self.vim.draw(c, h - 1, c.box(3, 0, h - 3, w, self.crumb(), right=position, footer=footer,
                                      footer_role=footer_role, reserve=self.vim.width))

        if current is None:
            c.put(self.list_top, 3, "No matches" if self.query else "Empty folder", module_ui.style("dim"))
        else:
            label_w = min(20, max(6, *(len(e.label) for e in items)))

            def paint(c_, y, x, w_, entry, is_sel):
                run = None if entry.is_dir else self.running_for(entry)
                mark = "▶" if run else ("›" if is_sel else " ")
                name = ("☆ " if entry.kind == MISSING else "★ " if entry.favorite else "") + entry.name + ("/" if entry.is_dir else "")
                name_w = w_ - label_w - 8
                line = f" {mark} {module_ui.clip(name, name_w):<{name_w}}"
                attr = self.running_attr if run else module_ui.style("folder") if entry.is_dir else 0
                c_.put(y, x, line, module_ui.highlight() if is_sel else attr)
                if entry.favorite and not is_sel:  # the star, in the accent color
                    c_.put(y, x + 3, "☆" if entry.kind == MISSING else "★", module_ui.style("accent"))
                label_attr = module_ui.style(entry.color or "dim", bold=True)
                c_.put(y, x + w_ - label_w - 2, f"{entry.label:>{label_w}}", label_attr)

            self.listview.draw(c, self.list_top, 1, self.list_rows, w - 2, items, paint)

        if self.osk:
            self.osk.draw(c)
        c.refresh()


    def footer(self, current):
        """What the bottom border of the list says: a message, a prompt, the search, or the short help."""
        if self.binder:
            step = self.binder.step
            return f"Controller {step + 1}/{len(BIND_STEPS)}: press {BIND_STEPS[step][1]}  Space skip  Esc cancel", "bold"
        if self.confirm_quit:
            return "Quit and close what is running?  y yes  n no  Esc cancel", "bold"
        if self.confirm_delete:
            return f"Move {self.confirm_delete[1]} to the trash?  y yes  n no  Esc cancel", "bold"
        if self.message:
            return self.message, "bold"
        if self.searching or self.query:
            return f"/ {self.query}{'▏' if self.searching else ''}  Enter open  Esc clear", "bold"
        if self.pads.pads and self.pad_paused():
            return PAD_PAUSED_HELP, None
        return HELP, None

    def option_rows(self):
        view = self.options_view
        overrides = self.config.get("options", {}).get(view["entry"].target, {}) if view["scope"] == "game" else {}
        rows = []
        for option in view["defs"]:
            choices = ([None] if view["scope"] == "game" else []) + option["values"]
            value = overrides.get(option["key"]) if view["scope"] == "game" else option["current"]
            rows.append((option, choices, value if value in choices else None))
        return rows

    def draw_options(self, h, w):
        view = self.options_view
        for i, (option, choices, value) in enumerate(self.option_rows()):
            shown = value if value else f"frontend ({option['current']})"
            line = f" {option['key']:<20} ‹ {shown} ›"
            self.c.put(self.list_top + i, 2, module_ui.clip(line, w - 4), module_ui.highlight() if i == view["row"] else 0)
        self.c.put(h - 1, 1, OPTIONS_HELP, module_ui.style("dim"))

    # --- delete: anything listed goes to the trash (dtrash restore brings it back) ------------------------------

    def ask_delete(self, entry):
        if entry is None:
            return
        if entry.is_dir and self.real_folder(entry.path):
            self.fail("D deletes a whole folder")
            return
        if entry.kind in (DOWNLOAD, MORE) or is_virtual(entry.path) or not entry.path.exists():
            self.fail("That is not on the disk, there is nothing to delete")
        elif self.running_for(entry):
            self.fail(f"{entry.name} is running: close it first (x)")
        else:
            self.confirm_delete = (entry.path, entry.name)

    def real_folder(self, path):
        """The folder on disk that a folder row stands for. None for a tab, "all" and search results."""
        if path.name == ALL or path == SOURCES_TAB:
            return None
        if is_virtual(path):
            return self.sources / path.parts[1] if len(path.parts) == 2 else None
        return None if any(path == tab.path for tab in self.categories) else path

    def ask_delete_folder(self, items):
        """`D`: the selected folder, or else the current one, with everything inside."""
        entry = self.selected(items)
        path = entry.path if entry and entry.is_dir else self.cwd
        folder = self.real_folder(path)
        if folder is None or not folder.is_dir():
            self.fail("There is no folder to delete here: d deletes the selected file")
            return
        count = sum(1 for e in self.flat(path) if e.path.exists())
        self.confirm_delete = (folder, f"the whole folder {folder.name} ({count} items)")

    def answer_delete(self, yes):
        path, _ = self.confirm_delete
        self.confirm_delete = None
        if not yes:
            return
        try:
            module_trash.send(path)
            item = path.parent  # <library>/sources/<source>/<item>: drop the item folder if it is empty now
            if item.parent.parent == self.sources and item.is_dir() and not any(item.iterdir()):
                item.rmdir()
        except (OSError, ValueError) as error:
            self.fail(f"delete failed: {error}")
            return
        self.reload()
        self.message = f"✓ {path.name} moved to the trash (dtrash restore)"
        self.sounds.play("back")

    # --- move a saved file to another library folder -------------------------------------------------------

    def open_mover(self, items):
        entry = self.selected(items)
        if entry is None or entry.is_dir or self.sources not in Path(entry.target or "/").parents:
            self.fail("Select a downloaded file (sources tab, a source) to move it")
            return
        self.mover = {"source": Path(entry.target), "folder": self.root, "row": 0}
        self.sounds.play("enter")

    def mover_rows(self):
        """(label, path, action) rows: move here, up, then the subfolders (empty ones too)."""
        folder = self.mover["folder"]
        rows = [(f"✓ move here  ({folder.relative_to(self.root) if folder != self.root else '.'})", folder, "here")]
        if folder != self.root:
            rows.append((".. up", folder.parent, "open"))
        rows += [(f"{d.name}/", d, "open") for d in sorted(module_files.children(folder), key=lambda d: module_files.natural_key(d.name))
                 if d.is_dir() and not d.name.startswith(".")]
        return rows

    def draw_mover(self, h, w):
        rows = self.mover_rows()
        view = self.mover
        view["row"] = min(view["row"], len(rows) - 1)
        self.c.put(self.list_top, 2, module_ui.clip(f"{view['source'].name}  →", w - 4), module_ui.style("dim"))
        room = max(1, h - self.list_top - 4)
        start = max(0, min(view["row"] - room // 2, len(rows) - room))
        for i, (label, _, _) in enumerate(rows[start:start + room], start):
            self.c.put(self.list_top + 1 + i - start, 2, module_ui.clip(f" {label}", w - 4), module_ui.highlight() if i == view["row"] else 0)
        self.c.put(h - 1, 1, "i k choose  j l up / into  Enter open/move here  Esc up/cancel", module_ui.style("dim"))

    def handle_mover_action(self, action):
        view = self.mover
        rows = self.mover_rows()
        if action == "up":
            view["row"] = (view["row"] - 1) % len(rows)
        elif action == "down":
            view["row"] = (view["row"] + 1) % len(rows)
        elif action == "confirm":
            _, path, kind = rows[min(view["row"], len(rows) - 1)]
            if kind == "open":
                view["folder"], view["row"] = path, 0
                self.sounds.play("enter")
            else:
                self.finish_move(path)
        elif action == "next_tab":  # l: into the folder
            _, path, kind = rows[min(view["row"], len(rows) - 1)]
            if kind == "open":
                view["folder"], view["row"] = path, 0
        elif action in ("back", "prev_tab"):
            if view["folder"] == self.root:
                self.mover = None
            else:
                view["folder"], view["row"] = view["folder"].parent, 0
            self.sounds.play("back")
        return False

    def finish_move(self, folder):
        source = self.mover["source"]
        self.mover = None
        target = folder / source.name
        try:
            if target.exists():
                raise FileExistsError(f"{target.name} already exists there")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            item = source.parent  # <library>/sources/<source>/<item>: drop the item folder if it is empty now
            if item.parent.parent == self.sources and not any(item.iterdir()):
                item.rmdir()
        except OSError as error:
            self.fail(f"move failed: {error}")
            return
        self.cache.pop(SOURCES_TAB / self.source_name(), None)
        self.cache.pop(SOURCES_TAB, None)
        self.categories, tabs = load_tabs(self.root)
        self.cache.update(tabs)
        self.message = f"✓ moved to {target}"
        self.sounds.play("connect")

    def open_options(self, scope, items):
        entry = self.selected(items) if scope == "game" else None
        if scope == "game" and (entry is None or entry.is_dir or entry.kind != CORE):
            self.fail("Select a game that runs on the frontend")
            return
        defs = read_frontend_options(self.root)
        if not defs:
            self.fail("Can't read the frontend options")
            return
        self.options_view = {"scope": scope, "entry": entry, "defs": defs, "row": 0}
        self.sounds.play("enter")

    def handle_options_action(self, action):
        view = self.options_view
        rows = self.option_rows()
        if action == "up":
            view["row"] = (view["row"] - 1) % len(rows)
        elif action == "down":
            view["row"] = (view["row"] + 1) % len(rows)
        elif action in ("prev_tab", "next_tab"):
            option, choices, value = rows[view["row"]]
            new = choices[(choices.index(value) + (1 if action == "next_tab" else -1)) % len(choices)]
            self.change_option(option, new)
        elif action in ("back", "confirm", "options", "options_global"):
            self.options_view = None
            self.sounds.play("back")
        return False

    def change_option(self, option, value):
        view = self.options_view
        if view["scope"] == "global":
            if set_frontend_option(self.root, option["key"], value):
                view["defs"] = read_frontend_options(self.root) or view["defs"]
            else:
                self.fail(f"The frontend refused {option['key']} = {value}")
                return
        else:
            overrides = self.config.setdefault("options", {}).setdefault(view["entry"].target, {})
            if value is None:
                overrides.pop(option["key"], None)
            else:
                overrides[option["key"]] = value
            if not overrides:
                self.config["options"].pop(view["entry"].target, None)
            save_config(self.config)
        self.sounds.play("move")

    def open(self, entry):
        if entry.kind == MISSING:
            self.message = f"Missing: {entry.label}/{entry.name} is on the list but not in the library (sources tab: s to search)"
        elif entry.kind == SAVED:
            self.message = entry.target
        elif entry.kind == DOWNLOAD:
            self.start_download(entry)
        elif entry.kind == MORE:
            self.more_results(entry)
        elif entry.is_dir and entry.kind != EVERYTHING and is_virtual(entry.path) and entry.path not in self.cache:
            self.message = f"Loading {entry.name}…"  # the files of a result: one request, because Enter asked for it
            self.draw()
            if self.load_virtual(entry.path):
                self.message = ""
                self.stack.append(entry.path)
                self.clear_search()
                self.sounds.play("enter")
        elif entry.is_dir:
            self.stack.append(entry.path)
            self.clear_search()
            self.sounds.play("enter")
        else:
            self.launch(entry)

    def find_online(self):
        """`s` in a source: ask for a text and search it now. Nothing is requested before this."""
        name = ""
        if self.category == "sources":
            name = self.source_name()
            current = self.selected(self.visible())
            if not name and current and current.kind == SOURCE:  # at the top: the selected source
                name = current.name
        if not name:
            self.fail("Pick a source first (sources tab, select its folder)")
            return
        if self.browser is None:
            self.browser = Browser(self.sources)
        if not self.browser.can_search(name):
            self.fail(f"{name} has no search")
            return
        self.osk, self.osk_source = module_osk.Osk(f"search {name}"), name

    def finish_search(self, text):
        name, text = self.osk_source, text.strip()
        if not text:
            return
        wait = " (indexing the first time, a moment)" if getattr(self.browser.source(name), "warming", False) else ""
        self.message = f"Searching {name} for “{text}”…{wait}"
        self.draw()
        try:
            path = self.browser.search(name, text)
        except Exception as error:
            self.fail(f"search failed: {error}")
            return
        if not self.load_virtual(path) or not self.cache[path]:
            self.fail(f"nothing found for “{text}”")
            return
        self.stack = [SOURCES_TAB / name, path]
        self.clear_search()
        self.message = ""
        self.sounds.play("enter")

    def feed_osk(self, action):
        """One action for the open keyboard (from the keyboard or a controller)."""
        done = self.osk.handle(action)
        if done == "submit":
            text, self.osk = self.osk.text, None
            self.finish_search(text)
        elif done == "cancel":
            self.osk = None
            self.sounds.play("back")
        elif action != "up" and action != "down":
            self.sounds.play("move")

    def more_results(self, entry):
        parent = entry.path.parent
        self.message = "Loading…"
        self.draw()
        try:
            self.browser.more(parent)
        except Exception as error:
            self.fail(f"{error}")
            return
        self.load_virtual(parent)
        self.message = ""
        self.sounds.play("enter")

    def start_download(self, entry):
        if any(d["path"] == entry.path and not d["done"] for d in self.downloads):
            self.fail(f"{entry.name} is already downloading")
            return
        job = {"path": entry.path, "name": entry.name, "got": 0, "total": 0, "done": False, "error": "", "target": None, "stage": ""}

        def progress(got, total):
            job["got"], job["total"] = got, total

        def stage(text):
            job["stage"] = text

        def work():
            try:
                job["target"] = self.browser.download(entry.path, progress, stage)
            except Exception as error:
                job["error"] = str(error)
            job["done"] = True

        self.downloads.append(job)
        threading.Thread(target=work, daemon=True).start()
        self.sounds.play("enter")

    def poll_downloads(self):
        for job in list(self.downloads):
            if job["done"]:
                self.downloads.remove(job)
                if job["error"]:
                    self.fail(f"download failed: {job['name']}: {job['error']}")
                else:
                    self.cache.pop(SOURCES_TAB / source_of(job["path"]), None)  # it shows up in the source's list now
                    self.cache.pop(SOURCES_TAB, None)
                    self.message = f"✓ saved {job['target']}"
                    self.sounds.play("connect")
            elif job["stage"]:
                self.message = f"⚙ {job['name']}: {job['stage']}…"
            else:
                pct = f" {job['got'] * 100 // job['total']}%" if job["total"] else f" {job['got'] >> 20} MB"
                self.message = f"↓ {job['name']}{pct}"

    def close_key(self, items):
        current = self.selected(items)
        run = self.running_for(current) if current and not current.is_dir else None
        if run is None:
            active = [r for r in self.running if not r.deadline]
            run = active[-1] if active else None
        if run is None:
            self.fail("Nothing running")
        else:
            self.close(run)
            self.message = f"Closing {run.entry.name}…"
            self.sounds.play("close")

    def back(self):
        if self.query or self.searching:
            self.clear_search()
            self.sounds.play("back")
        elif self.stack:
            self.stack.pop()
            self.sounds.play("back")

    def reload(self):
        self.categories, self.cache = load_tabs(self.root)
        self.cat = min(self.cat, max(0, len(self.categories) - 1))
        self.stack = [p for p in self.stack
                      if p.name == ALL or p.is_dir() or (is_virtual(p) and len(p.parts) == 2)]
        self.message = "Reloaded"
        self.sounds.play("tab")

    def toggle_sound(self):
        if not self.sounds.available:
            self.message = "No sound player found (install pipewire or pulseaudio-utils)"
            return
        self.sounds.enabled = not self.sounds.enabled
        self.config["sound"] = self.sounds.enabled
        save_config(self.config)
        self.message = "Sound on" if self.sounds.enabled else "Sound off"
        self.sounds.play("bind")

    def do(self, action, items):
        page = max(1, self.list_rows)
        if action == "up":
            self.move(-1, items)
        elif action == "down":
            self.move(1, items)
        elif action == "page_up":
            self.move(-page, items)
        elif action == "page_down":
            self.move(page, items)
        elif action == "prev_tab":
            self.back()
        elif action == "next_tab":
            current = self.selected(items)
            if current and current.is_dir:
                self.open(current)
        elif action == "prev_sub":
            self.switch_category(-1)
        elif action == "next_sub":
            self.switch_category(1)
        elif action == "confirm":
            current = self.selected(items)
            if current:
                self.searching = False
                self.open(current)
        elif action in ("close", "home"):
            self.close_key(items)
        elif action == "close_all":
            if self.running:
                self.close_all()
                self.message = "Closing everything…"
                self.sounds.play("close")
            else:
                self.fail("Nothing running")
        elif action == "back":
            self.back()
        elif action == "search":
            self.searching = True
        elif action == "find":
            self.find_online()
        elif action == "reload":
            self.reload()
        elif action == "sound":
            self.toggle_sound()
        elif action == "setup":
            self.start_binding()
        elif action == "relocate":
            self.open_mover(items)
        elif action == "delete":
            self.ask_delete(self.selected(items))
        elif action == "delete_group":
            self.ask_delete_folder(items)
        elif action == "options":
            self.open_options("game", items)
        elif action == "options_global":
            self.open_options("global", items)
        elif action == "quit":
            if not self.running:
                return True
            self.confirm_quit = True
        return False


    def start_binding(self):
        if not self.pads.pads:
            self.fail("No controller connected")
            return
        self.binder = Binder()
        self.sounds.play("enter")

    def bind_button(self, pad, code):
        binder = self.binder
        if binder.pad is None:
            binder.pad = pad
        elif pad is not binder.pad:
            return
        if code in binder.codes.values():
            self.fail("That button is already used, press another one")
            return
        binder.codes[BIND_STEPS[binder.step][0]] = code
        self.sounds.play("bind")
        self.next_bind_step()

    def next_bind_step(self):
        binder = self.binder
        binder.step += 1
        if binder.step < len(BIND_STEPS):
            return
        self.binder = None
        if binder.pad is None:
            self.fail("Setup cancelled: no controller button was pressed")
            return
        mapping = {action: [code] for action, code in binder.codes.items()}
        self.pads.save_mapping(binder.pad.ident, mapping)
        self.message = f"Saved buttons for {binder.pad.name} ({CONFIG_FILE})"
        self.sounds.play("launch")

    def handle_bind_key(self, key):
        if key == " ":
            self.next_bind_step()
        elif key == "esc":
            self.binder = None
            self.message = "Controller setup cancelled"
            self.sounds.play("back")


    def handle_search_event(self, event, items):
        if event.value == "enter":
            current = self.selected(items)
            if current:
                self.searching = False
                self.open(current)
            return
        field = module_ui.Input(self.query)
        if field.handle(event.value):
            self.query = field.text
            self.listview.cursor = 0

    def handle_quit_key(self, key):
        self.confirm_quit = False
        if key in ("y", "Y"):
            self.quit_and_close()
            return True
        return key in ("n", "N")

    def handle_key(self, key):
        self.message = ""
        items = self.visible()
        if self.osk:
            self.feed_osk({"enter": "submit", "esc": "cancel", "tab": "right", "shift-tab": "left",
                           "ctrl-p": "up", "ctrl-n": "down"}.get(key, key))
            return False
        if self.binder:
            self.handle_bind_key(key)
            return False
        if self.mover:
            return self.handle_mover_action(key_action(key))
        if self.options_view:
            return self.handle_options_action(key_action(key))
        if self.confirm_quit:
            return self.handle_quit_key(key)
        if self.confirm_delete:
            self.answer_delete(key in ("y", "Y"))
            return False
        event = self.vim.feed(key)
        if event is None:
            return False
        if event.kind == "mode":
            if event.value == module_modal.NORMAL:  # Esc while searching
                self.clear_search()
                self.sounds.play("back")
            return False
        if event.kind == "command":
            return event.value in module_modal.QUIT and self.do("quit", items)
        if self.searching and event.kind != "move":
            self.handle_search_event(event, items)
            return False
        if event.kind == "move":
            action = NAV_ACTIONS.get(event.value)
            if action in ("up", "down"):
                self.move(event.count if action == "down" else -event.count, items)
            else:
                return self.do(action, items)
            return False
        action = KEYS.get(event.value)
        return action is not None and self.do(action, items)

    def handle_pad(self, pad, code, action):
        if self.binder:
            if code is not None:
                self.bind_button(pad, code)
            return False
        if self.osk:
            mapped = {"prev_tab": "left", "next_tab": "right", "confirm": "select", "back": "backspace",
                      "close": "space", "start": "submit", "home": "cancel"}
            if action in ("up", "down", *mapped):
                self.feed_osk(mapped.get(action, action))
            return False
        if action == "start" and self.category == "sources" and not self.pad_paused():
            self.find_online()
            return False
        if action is None or action in ("select", "start"):
            return False
        if self.mover:
            return self.handle_mover_action(action)
        if self.options_view:
            return self.handle_options_action(action)
        if self.confirm_delete:
            if action in ("confirm", "back"):
                self.answer_delete(action == "confirm")
            return False
        if self.confirm_quit:
            if action == "confirm":
                return self.handle_quit_key("y")
            if action == "back":
                self.confirm_quit = False
            return False
        if self.pad_paused() and action not in ("home", "close_all"):
            return False
        self.message = ""
        return self.do(action, self.visible())

    def run(self):
        stdin = sys.stdin.fileno()
        self.pads.scan(time.monotonic())
        self.pads.notices.clear()
        self.sounds.play("start")

        while True:
            try:
                if self.step(stdin):
                    return
            except KeyboardInterrupt:
                if self.do("quit", self.visible()):
                    return

    def step(self, stdin):
        self.poll()
        self.draw()
        now = time.monotonic()
        timeout = self.pads.timeout(now, 0.25)
        select.select([stdin, *self.pads.fds()], [], [], timeout)

        now = time.monotonic()
        self.pads.scan(now)
        for text, sound in self.pads.notices:
            self.message = text
            self.sounds.play(sound)
        self.pads.notices.clear()

        for pad, code, action in self.pads.read(now) + self.pads.tick(now):
            if self.handle_pad(pad, code, action):
                return True

        while True:
            key = self.c.key(0)
            if key is None:
                return False
            if key != "resize" and self.handle_key(key):
                return True


def compare(root, list_file):
    try:
        data = json.loads(Path(list_file).expanduser().read_text())
        platforms = data["platforms"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        module_cli.die(f"Invalid list {list_file}: {error}")
    possible = set(data.get("possible", []))
    base = root / "roms"
    if not base.is_dir():
        module_cli.die(f"Folder not found: {base}")
    found = {}
    for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
        found[folder.name] = {f.stem for f in module_files.walk(folder)}
    listed = sum(len(v) for v in platforms.values())
    problems = 0
    print(f"Listed ROMs: {listed}")
    for platform in sorted(set(platforms) | set(found)):
        want, have = set(platforms.get(platform, [])), found.get(platform)
        if have is None:
            module_cli.warn(f"Directory not found: {platform}")
            have = set()
        if platform not in platforms:
            module_cli.warn(f"Platform not in list: {platform}")
        for name in sorted(want - have):
            print(f"[ MISSING ] {platform}/{name}")
        for name in sorted(have - want):
            tag = "WANTED" if name in possible else "EXTRA"
            print(f"[ {tag} ] {platform}/{name}")
        problems += len(want - have) + len(have - want)
    everything = {n for v in found.values() for n in v}
    print(f"Still on the possible list: {len(possible - everything)}")
    print("All good" if not problems else f"{problems} difference(s)")


def main():
    parser = module_cli.Parser("ROM launcher for a library folder.", "input", "compare", "favorites", required=("input",))
    parser.add("--sources", nargs=argparse.REMAINDER, metavar="ARGS",
               help="downloads, must come last: [name list|files|get [url]] (no name lists the sources)")
    args = parser.parse()
    root = module_cli.path(args.input, "dir").resolve()
    if args.sources is not None:
        from sources.module_commands import run
        return run(root, args.sources)
    if args.compare:
        return compare(root, args.compare)
    if args.favorites:
        FAVORITES.update(load_favorites(args.favorites))
    module_ui.run(lambda c: App(c, root).run(), pads=False)  # the App reads the controllers itself


if __name__ == "__main__":
    main()
