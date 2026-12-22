#!/usr/bin/env python3
"""Media toolbox (ffmpeg): inspect, shrink and tidy videos and music.

Nothing runs without an explicit command and its arguments:

    dmedia probe  -i FILE [-j]
    dmedia video  -i FILE|DIR -o OUT [--from EXT,..] [--to EXT] [-V N] [-A N] [-S N] [--video-enc ..] ..
    dmedia rename -i DIR --name NAME
    dmedia audio  -i FILE|DIR [--from EXT,..] [--to EXT] [--keep]
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import module_cli
import module_files

# Media defaults. Everything here can be overridden by a flag, never by omission.
CRF_BY_HEIGHT = ((480, 18), (720, 20), (None, 24))  # height <= limit -> crf; None = anything bigger
VIDEO_ENC = "libx265"
AUDIO_ENC = "libopus"
AUDIO_BITRATE = "64k"
SUB_ENC = "copy"
PRESET = "ultrafast"
PIX_FMT = "yuv420p"

# Formats. `from` is what a folder is scanned for, `to` is what is written. Both are flags.
VIDEO_FROM = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".flv", ".wmv")
VIDEO_TO = ".mkv"
MUSIC_FROM = (".mp3", ".flac", ".wav", ".m4a", ".aac", ".wma", ".opus", ".aiff")
MUSIC_TO = ".ogg"
MUSIC_ENCODERS = {  # output format -> ffmpeg encoder
    ".ogg": "libvorbis",
    ".opus": "libopus",
    ".mp3": "libmp3lame",
    ".flac": "flac",
    ".m4a": "aac",
    ".wav": "pcm_s16le",
}
RENAME_EXT = ".mkv"  # mkvpropedit only edits matroska
QUIET = ("-hide_banner", "-loglevel", "error", "-stats")
EPISODE = re.compile(r" - (\d+)")


# --- helpers ---------------------------------------------------------------------


def extensions(text):
    """'flac, .WAV' -> ('.flac', '.wav')"""
    return tuple("." + e.strip().lstrip(".").lower() for e in text.split(",") if e.strip())


def add_formats(parser, default_from, default_to, to_choices=None):
    parser.add("--from", dest="src_ext", default=",".join(default_from), metavar="EXT[,EXT]",
               help="extensions to look for in a folder (default: %(default)s)")
    parser.add("--to", dest="dst_ext", default=default_to, metavar="EXT",
               help="extension to write (default: %(default)s" + (f"; one of {' '.join(to_choices)})" if to_choices else ")"))


def check_formats(args, to_choices=None):
    args.src_ext = extensions(args.src_ext)
    args.dst_ext = extensions(args.dst_ext)[0] if args.dst_ext.strip(". ") else ""
    if not args.src_ext or not args.dst_ext:
        module_cli.die("--from and --to cannot be empty")
    if to_choices and args.dst_ext not in to_choices:
        module_cli.die(f"--to {args.dst_ext} is not supported; use one of: {' '.join(to_choices)}")


def files_in(path, exts):
    """A single file (any format), or every file with one of these extensions directly inside a folder."""
    path = module_cli.path(path, "any")
    if path.is_file():
        return [path]
    found = module_files.in_folder(path, exts)
    if not found:
        module_cli.die(f"no {' '.join(exts)} files in '{path}'")
    return found


def ffprobe(path, entries, *extra):
    result = subprocess.run(
        ["ffprobe", "-v", "error", *extra, "-show_entries", entries, str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        module_cli.die(f"ffprobe failed on '{path}': {result.stderr.strip()}")
    return result.stdout


def video_height(path):
    out = ffprobe(path, "stream=height", "-select_streams", "v:0", "-of", "default=noprint_wrappers=1:nokey=1")
    try:
        return int(out.strip())
    except ValueError:
        return None


def crf_for(height):
    if height is None:
        return CRF_BY_HEIGHT[-1][1]
    for limit, crf in CRF_BY_HEIGHT:
        if limit is None or height <= limit:
            return crf


# --- probe -----------------------------------------------------------------------


def cmd_probe(argv):
    args = module_cli.parse("List the streams of a file with the index to use in `video`.", "input", "json",
                     required=("input",), argv=argv)
    module_cli.need("ffprobe")
    path = Path(args.input)
    if not path.is_file():
        module_cli.die(f"'{path}' is not a file")

    out = ffprobe(
        path,
        "stream=index,codec_type,codec_name,height,width:stream_tags=language,title",
        "-of",
        "json",
    )
    if args.json:
        print(out)
        return

    counters = {"video": 0, "audio": 0, "subtitle": 0}
    flags = {"video": "-V", "audio": "-A", "subtitle": "-S"}
    print(f"\n{path.name}\n" + "-" * 50)
    for stream in json.loads(out).get("streams", []):
        kind = stream.get("codec_type", "other")
        label = kind.upper()
        if kind in counters:
            label += f" ({flags[kind]} {counters[kind]})"
            counters[kind] += 1
        tags = stream.get("tags", {})
        line = f"[{stream.get('index')}] {label} | {stream.get('codec_name', '?')}"
        if kind == "video" and stream.get("width") and stream.get("height"):
            line += f" | {stream['width']}x{stream['height']}"
        line += f" | lang: {tags.get('language', 'und')}"
        if tags.get("title"):
            line += f" | title: {tags['title']}"
        print(line)
    print("-" * 50)


# --- video -----------------------------------------------------------------------


def video_command(src, dst, args):
    command = ["ffmpeg", *QUIET, "-i", str(src), "-map_metadata", "-1", "-map_chapters", "-1"]
    tracks = (args.video_track, args.audio_track, args.sub_track)
    if all(t is None for t in tracks):
        command += ["-map", "0", "-c", "copy"]  # no track chosen: plain remux
    if args.video_track is not None:
        crf = args.crf if args.crf is not None else crf_for(video_height(src))
        command += [
            *("-map", f"0:v:{args.video_track}?"),
            *("-c:v", args.video_enc),
            *("-preset", PRESET),
            *("-pix_fmt", PIX_FMT),
            *("-crf", str(crf)),
        ]
        if args.video_enc == "libx265":
            command += ["-x265-params", "log-level=error"]
    if args.audio_track is not None:
        command += [*("-map", f"0:a:{args.audio_track}?"), *("-c:a", args.audio_enc), *("-b:a", args.audio_bitrate)]
    if args.sub_track is not None:
        command += [*("-map", f"0:s:{args.sub_track}?"), *("-c:s", args.sub_enc)]
    command += ["-y" if args.force else "-n", str(dst)]
    return command


def cmd_video(argv):
    parser = module_cli.Parser("Re-encode a video, or every .mkv in a folder, keeping only the chosen tracks.",
                        "input", "output", "dry-run", "verbose", "force", required=("input", "output"))
    add_formats(parser, VIDEO_FROM, VIDEO_TO)
    parser.add("-V", "--video-track", type=int, metavar="N", help="video track to keep (re-encoded)")
    parser.add("-A", "--audio-track", type=int, metavar="N", help="audio track to keep (re-encoded)")
    parser.add("-S", "--sub-track", type=int, metavar="N", help="subtitle track to keep")
    parser.add("--video-enc", default=VIDEO_ENC, metavar="CODEC", help=f"video codec (default {VIDEO_ENC})")
    parser.add("--audio-enc", default=AUDIO_ENC, metavar="CODEC", help=f"audio codec (default {AUDIO_ENC})")
    parser.add("--audio-bitrate", default=AUDIO_BITRATE, metavar="RATE", help=f"audio bitrate (default {AUDIO_BITRATE})")
    parser.add("--sub-enc", default=SUB_ENC, metavar="CODEC", help=f"subtitle codec (default {SUB_ENC})")
    parser.add("--crf", type=int, metavar="N", help="fixed quality instead of the one picked from the height")
    args = parser.parse(argv)
    module_cli.need("ffmpeg")
    module_cli.need("ffprobe")

    check_formats(args)
    sources = files_in(args.input, args.src_ext)
    out = Path(args.output)
    batch = len(sources) > 1 or Path(args.input).is_dir()
    if batch:
        out.mkdir(parents=True, exist_ok=True) if not args.dry_run else None
    failed = 0
    for src in sources:
        dst = out / (src.stem + args.dst_ext) if batch or out.is_dir() else out
        if dst.resolve() == src.resolve():
            module_cli.die(f"output would overwrite the input: {src}")
        module_cli.info(f"{src.name} -> {dst}")
        if module_cli.run(video_command(src, dst, args), args.dry_run) != 0:
            module_cli.warn(f"ffmpeg failed on {src.name}")
            failed += 1
    if failed:
        module_cli.die(f"{failed} of {len(sources)} failed")


# --- rename ----------------------------------------------------------------------


def cmd_rename(argv):
    parser = module_cli.Parser("Rename episodes 'Show - 5.mkv' to 'NAME-005.mkv' and set the mkv title to match.",
                        "input", "dry-run", required=("input",))
    parser.add("--name", required=True, help="base name of the series")
    args = parser.parse(argv)
    module_cli.need("mkvpropedit")

    folder = Path(args.input)
    if not folder.is_dir():
        module_cli.die(f"'{folder}' is not a folder")
    for src in files_in(folder, (RENAME_EXT,)):
        match = EPISODE.search(src.name)
        if not match:
            module_cli.warn(f"no episode number in '{src.name}', skipped")
            continue
        dst = folder / f"{args.name}-{int(match.group(1)):03d}{RENAME_EXT}"
        if dst.exists() and dst != src:
            module_cli.warn(f"'{dst.name}' already exists, '{src.name}' skipped")
            continue
        module_cli.info(f"{src.name} -> {dst.name}")
        if args.dry_run:
            module_cli.show(["mv", "-n", src, dst])
            module_cli.show(["mkvpropedit", dst, "--edit", "info", "--set", f"title={dst.name}"])
            continue
        src.rename(dst)
        module_cli.run(["mkvpropedit", dst, "--edit", "info", "--set", f"title={dst.name}"])


# --- audio -----------------------------------------------------------------------


def cmd_audio(argv):
    parser = module_cli.Parser("Convert music between formats. The original is deleted only after a successful conversion.",
                        "input", "dry-run", "verbose", "force", required=("input",))
    add_formats(parser, MUSIC_FROM, MUSIC_TO, tuple(MUSIC_ENCODERS))
    parser.add("--keep", action="store_true", help="keep the original files")
    args = parser.parse(argv)
    check_formats(args, tuple(MUSIC_ENCODERS))
    module_cli.need("ffmpeg")

    failed = 0
    for src in files_in(args.input, tuple(e for e in args.src_ext if e != args.dst_ext)):
        dst = src.with_suffix(args.dst_ext)
        if dst == src:
            module_cli.warn(f"'{src.name}' is already {args.dst_ext}, skipped")
            continue
        module_cli.info(f"{src.name} -> {dst.name}")
        command = ["ffmpeg", *QUIET, "-i", str(src), "-c:a", MUSIC_ENCODERS[args.dst_ext], "-y" if args.force else "-n", str(dst)]
        if module_cli.run(command, args.dry_run) != 0:
            module_cli.warn(f"ffmpeg failed on {src.name}")
            failed += 1
        elif not args.keep:
            if args.dry_run:
                module_cli.show(["rm", src])
            else:
                src.unlink()
    if failed:
        module_cli.die(f"{failed} failed")


# --- entry -----------------------------------------------------------------------

COMMANDS = {
    "probe": (cmd_probe, "list the streams of a file"),
    "video": (cmd_video, "re-encode a video or a folder of .mkv"),
    "rename": (cmd_rename, "rename episodes and set the mkv title"),
    "audio": (cmd_audio, "convert music between formats"),
}


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] not in COMMANDS:
        print("usage: dmedia <command> [options]   (each command needs its arguments)\n", file=sys.stderr)
        for name, (_, help_text) in COMMANDS.items():
            print(f"  {name:<8}{help_text}", file=sys.stderr)
        print("\nRun `dmedia <command> -h` for the options of a command.", file=sys.stderr)
        sys.exit(2)
    try:
        COMMANDS[argv[0]][0](argv[1:])
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
