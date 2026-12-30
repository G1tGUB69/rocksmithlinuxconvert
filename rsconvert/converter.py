"""Finding packages and converting them between the PC and Mac layouts."""

import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Set

from .psarc import Archive, PsarcError, rekey_sng, write_archive

NAMES = {"mac": "Mac", "pc": "PC"}
SUFFIXES = {"mac": "_m.psarc", "pc": "_p.psarc"}
SNG_DIRS = {"mac": "songs/bin/macos/", "pc": "songs/bin/generic/"}
NATIVE_TAG = "_rsxr"

# (PC text, Mac text) pairs that differ between the two layouts.
PATHS = (("audio/windows", "audio/mac"), ("bin/generic", "bin/macos"))
GRAPHICS_TAG = ("dx9", "macos")


@dataclass(frozen=True)
class Package:
    """A package to convert, and the subfolder it goes to under the export folder."""

    path: Path
    subfolder: Path = Path()

    @property
    def platform(self) -> Optional[str]:
        return platform_of_name(self.path.name)


@dataclass(frozen=True)
class Result:
    """What happened to one package. ``status`` is done, skipped, failed or cancelled."""

    package: Package
    status: str
    message: str
    output: Optional[Path] = None


def other(platform: str) -> str:
    return "pc" if platform == "mac" else "mac"


def platform_of_name(name: str) -> Optional[str]:
    """"pc" for ``*_p.psarc``, "mac" for ``*_m.psarc``, else None."""
    for platform, suffix in SUFFIXES.items():
        if name.lower().endswith(suffix):
            return platform
    return None


def find_packages(paths: Iterable[os.PathLike]) -> List[Package]:
    """Expands files and folders (with their subfolders) into packages.

    Folders only contribute ``*_p.psarc`` and ``*_m.psarc`` files, which leaves
    out the game's own archives. Hidden files, such as the ``._*`` ones macOS
    writes on external drives, are ignored.
    """
    found = []
    seen: Set[str] = set()

    def add(path: Path, subfolder: Path = Path()) -> None:
        key = os.path.realpath(path)
        if key not in seen:
            seen.add(key)
            found.append(Package(path, subfolder))

    for given in paths:
        root = Path(os.path.abspath(given))
        if not root.is_dir():
            add(root)
            continue
        for folder, subfolders, files in os.walk(root):
            subfolders[:] = sorted(d for d in subfolders if not d.startswith("."))
            for name in sorted(files):
                if not name.startswith(".") and platform_of_name(name):
                    add(Path(folder, name), Path(folder).relative_to(root))
    return found


def detect_platform(names: Iterable[str]) -> Optional[str]:
    """Tells the platform from the paths inside a package."""
    names = list(names)
    mac = any("bin/macos/" in n or "audio/mac/" in n for n in names)
    pc = any("bin/generic/" in n or "audio/windows/" in n for n in names)
    if mac == pc:
        return None
    return "mac" if mac else "pc"


def _translate(data: bytes, target: str, pairs) -> bytes:
    for pc, mac in pairs:
        old, new = (pc, mac) if target == "mac" else (mac, pc)
        data = data.replace(old.encode(), new.encode())
    return data


def _converted_items(archive: Archive, source: str, target: str) -> list:
    items = []
    for entry in archive.entries:
        payload = entry
        if entry.name.endswith(".sng") and SNG_DIRS[source] in entry.name:
            try:
                payload = rekey_sng(archive.read(entry), source, target)
            except PsarcError as error:
                raise PsarcError(f"{entry.name.rsplit('/', 1)[-1]}: {error}") from None
        elif entry.name.endswith("aggregategraph.nt"):
            payload = _translate(archive.read(entry), target, PATHS + (GRAPHICS_TAG,))
        items.append((_translate(entry.name.encode(), target, PATHS).decode(), payload))
    return items


class Converter:
    """Converts packages to ``target`` ("mac" or "pc") inside ``export_folder``.

    Source files are only ever read. Safe to call from several threads.
    """

    def __init__(self, target: str, export_folder: os.PathLike, overwrite: bool = False,
                 keep_subfolders: bool = True) -> None:
        self.target = target
        self.export_folder = Path(export_folder)
        self.overwrite = overwrite
        self.keep_subfolders = keep_subfolders
        self._claimed: Set[str] = set()
        self._lock = threading.Lock()

    def convert(self, package: Package) -> Result:
        """Converts one package. Problems are reported in the result, not raised."""
        try:
            return self._convert(package)
        except PsarcError as error:
            return Result(package, "failed", str(error)[:1].upper() + str(error)[1:])
        except OSError as error:
            return Result(package, "failed", error.strerror or str(error))

    def _convert(self, package: Package) -> Result:
        name = package.path.name
        if package.platform is None:
            return Result(package, "failed", "File name must end with _p.psarc or _m.psarc")
        if package.platform == self.target:
            return Result(package, "skipped", f"Already a {NAMES[self.target]} file")

        with open(package.path, "rb") as stream:
            archive = Archive(stream)
            source = detect_platform(entry.name for entry in archive.entries)
            if source is None:
                raise PsarcError("cannot tell whether the contents are for PC or Mac")

            stem = name[: -len(SUFFIXES[self.target])]
            if archive.is_native and not stem.lower().endswith(NATIVE_TAG):
                stem += NATIVE_TAG
            folder = self.export_folder / package.subfolder if self.keep_subfolders else self.export_folder
            output = folder / (stem + SUFFIXES[self.target])

            with self._lock:
                # Two sources may share a name; the second must never replace the first.
                key = str(output).casefold()
                if key in self._claimed:
                    return Result(package, "failed", f"Another file in this batch is also exported as {output.name}")
                self._claimed.add(key)
            if output.exists() and not self.overwrite:
                return Result(package, "skipped", "Already in the export folder", output)

            folder.mkdir(parents=True, exist_ok=True)
            if source == self.target:
                def write(out):
                    stream.seek(0)
                    shutil.copyfileobj(stream, out, 1 << 20)
                message = f"Contents were already for {NAMES[self.target]}; copied with the right name"
            else:
                def write(out):
                    write_archive(archive, _converted_items(archive, source, self.target), out)
                message = f"Converted to {NAMES[self.target]}"
            _write_then_rename(output, write)
        return Result(package, "done", message, output)


def _write_then_rename(output: Path, write: Callable) -> None:
    """Writes to a hidden temporary file first, so a half-written package never shows up."""
    handle, temporary = tempfile.mkstemp(prefix=".rsconvert-", suffix=".tmp", dir=output.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            write(out)
            out.flush()
            os.fsync(out.fileno())
        umask = os.umask(0)
        os.umask(umask)
        try:
            os.chmod(temporary, 0o666 & ~umask)
        except OSError:
            pass  # some external-drive file systems have no permissions
        os.replace(temporary, output)
    except BaseException:
        os.unlink(temporary)
        raise


def convert_all(converter: Converter, packages: List[Package], on_result: Callable[[Result], None],
                cancelled: Optional[threading.Event] = None, workers: int = 4) -> None:
    """Converts ``packages`` in parallel, calling ``on_result`` from worker threads."""
    from concurrent.futures import ThreadPoolExecutor

    def job(package: Package) -> None:
        if cancelled is not None and cancelled.is_set():
            on_result(Result(package, "cancelled", "Cancelled"))
            return
        try:
            result = converter.convert(package)
        except Exception as error:  # one bad file must not stop the batch
            result = Result(package, "failed", f"Unexpected error: {error!r}")
        on_result(result)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(job, packages))
