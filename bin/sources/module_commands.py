"""Command line of the sources (arcadia.py -i <library> --sources ...), built on the shared `cli` module."""
import argparse
import dataclasses
import json

import module_cli

from . import discover, folder
from .module_net import show


def pick(files, args):
    chosen = files
    if args.platform:
        chosen = [f for f in chosen if args.platform in f.platforms]
    if args.file is not None:
        chosen = [files[args.file - 1]] if 0 < args.file <= len(files) else []
    return chosen


def run(root, argv):
    sources = discover(root)
    parser = module_cli.Parser("Browse and download from a source.", "json", "dry-run", prog="arcadia.py -i <library> --sources")
    parser.add_argument("source", nargs="?", choices=sorted(sources))
    parser.add_argument("action", nargs="?", choices=["list", "files", "get"])
    parser.add_argument("url", nargs="?")
    parser.add("--platform")
    parser.add("--tag")
    parser.add("--genre")
    parser.add("--page", type=int, default=1)
    parser.add("--file", type=int, help="file number from `files`")
    args = parser.parse(argv)

    if not args.source:
        for name, factory in sorted(sources.items()):
            print(f"{name}\t{factory().description}")
        return
    source = sources[args.source]()
    try:
        execute(root, args, source)
    except OSError as error:  # URLError and HTTPError are OSErrors
        hint = " (rate limited, wait a bit and retry)" if getattr(error, "code", 0) == 429 else ""
        module_cli.die(f"{error}{hint}")
    except RuntimeError as error:
        module_cli.die(str(error))


def execute(root, args, source):
    if args.action == "list":
        results = source.list(platform=args.platform, tag=args.tag, genre=args.genre, page=args.page)
        if args.json:
            print(json.dumps([dataclasses.asdict(r) | {"context": None} for r in results], indent=2))
        for i, r in enumerate(results, 1):
            if not args.json:
                print(f"{i:3d}  {r.title}  [{r.author}]\n     {r.url}")
        return
    if not args.url:
        module_cli.die("a URL is required")
    result, files = source.files(args.url)
    if args.action == "files":
        if args.json:
            print(json.dumps([dataclasses.asdict(f) | {"platforms": sorted(f.platforms)} for f in files], indent=2))
            return
        print(result.title)
        for i, f in enumerate(files, 1):
            print(f"{i:3d}  {f.name}  {f.size}  {','.join(sorted(f.platforms))}")
        return
    chosen = pick(files, args)
    if len(chosen) != 1:
        module_cli.die(f"{len(chosen)} files match; narrow with --file N or --platform")
    file = chosen[0]
    target = source.destination(folder(root), result, file)
    module_cli.info(f"{file.name} -> {target}")
    if args.dry_run:
        return
    source.fetch(folder(root), result, file, show, lambda text: module_cli.info(f"\n{text}"))
    print()
    print(target)
