"""Command line, which also decides whether to open the window."""

import argparse
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import List, Optional

from .converter import NAMES, Converter, Result, convert_all, find_packages, other


def summary(counts: Counter) -> str:
    """"3 converted, 1 skipped", leaving out what did not happen."""
    words = (("done", "converted"), ("skipped", "skipped"), ("failed", "failed"), ("cancelled", "cancelled"))
    return ", ".join(f"{counts[status]} {word}" for status, word in words if counts[status]) or "Nothing to convert"


def _ask_export_folder() -> Optional[Path]:
    try:
        answer = input("Export folder: ").strip().strip("'\"")
    except EOFError:
        return None
    return Path(answer).expanduser() if answer else None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rocksmithlinuxconvert.py",
        description="Convert Rocksmith 2014 songs between PC (*_p.psarc) and Mac (*_m.psarc). "
                    "Without --to, opens the window.")
    parser.add_argument("paths", nargs="*", type=Path, metavar="FILE_OR_FOLDER",
                        help="songs, or folders to search with their subfolders")
    parser.add_argument("--to", choices=("mac", "pc"), help="convert to this platform on the command line")
    parser.add_argument("-o", "--output", type=Path, metavar="FOLDER", help="export folder (asked for if left out)")
    parser.add_argument("--overwrite", action="store_true", help="replace files already in the export folder")
    parser.add_argument("--flat", action="store_true", help="put every song directly in the export folder")
    args = parser.parse_args(argv)

    missing = [str(path) for path in args.paths if not path.exists()]
    if missing:
        parser.error("not found: " + ", ".join(missing))
    if args.to is None:
        if args.output or args.overwrite or args.flat:
            parser.error("--output, --overwrite and --flat need --to")
        try:
            from .gui import run
        except (ImportError, ValueError) as error:
            print(f"The window needs GTK 3 for Python ({error}).\n"
                  "Install it (Debian, Ubuntu, Pop!_OS: sudo apt install python3-gi gir1.2-gtk-3.0) "
                  "or use --to mac / --to pc.", file=sys.stderr)
            return 1
        return run(args.paths)

    if not args.paths:
        parser.error("give at least one file or folder")
    packages = [p for p in find_packages(args.paths) if p.platform != args.to]
    if not packages:
        print(f"No {NAMES[other(args.to)]} songs found.")
        return 1
    print(f"{len(packages)} song(s) to convert to {NAMES[args.to]}.")
    export_folder = args.output or _ask_export_folder()
    if export_folder is None:
        print("No export folder given.", file=sys.stderr)
        return 1
    try:
        export_folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"Cannot use {export_folder}: {error.strerror}", file=sys.stderr)
        return 1

    counts: Counter = Counter()
    lock = threading.Lock()
    cancelled = threading.Event()

    def report(result: Result) -> None:
        with lock:
            counts[result.status] += 1
            if result.status != "cancelled":
                print(f"[{sum(counts.values())}/{len(packages)}] {result.package.path.name}: {result.message}", flush=True)

    converter = Converter(args.to, export_folder, args.overwrite, keep_subfolders=not args.flat)
    try:
        convert_all(converter, packages, report, cancelled)
    except KeyboardInterrupt:
        cancelled.set()
        print("\nStopped.", file=sys.stderr)
        return 130
    print(summary(counts) + ".")
    return 1 if counts["failed"] else 0
