"""Run with: python3 -m unittest discover -s tests   (from the project folder)

The packages are built here. To also compare against official songs, set
ROCKSMITH_DLC to a dlc folder holding both the _p and _m version of some songs.
"""

import io
import os
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rsconvert import cli, psarc  # noqa: E402
from rsconvert.converter import Converter, Package, convert_all, find_packages, other  # noqa: E402

CHART = bytes(range(256)) * 300
SIGNATURE = b"S" * 56
AUDIO = os.urandom(150_000)  # does not compress and spans several blocks
DIRS = {"pc": ("generic", "windows", "dx9"), "mac": ("macos", "mac", "macos")}


def sng(platform, flags=3):
    plain = struct.pack("<I", len(CHART)) + zlib.compress(CHART)
    iv = bytes(range(16))
    body = plain if flags == 1 else psarc._sng_crypt(plain, platform, iv)
    return struct.pack("<II", 74, flags) + iv + body + SIGNATURE


def contents(platform, chart=None):
    binary, audio, tag = DIRS[platform]
    graph = f"\ufeff<x> <tag> \"{tag}\".\n<x> </songs/bin/{binary}/a.sng>.\n<x> </audio/{audio}/a.bnk>.\né"
    return {
        f"songs/bin/{binary}/a_lead.sng": sng(platform) if chart is None else chart,
        f"songs/bin/{binary}/empty.sng": b"",
        f"audio/{audio}/a.wem": AUDIO,
        "a_aggregategraph.nt": graph.encode(),
        "manifests/a.hsan": b"{}" * 50_000,
        "a.appid": b"221680",
    }


def build(path, files, magic=psarc.STOCK_MAGIC, encrypted=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as out:
        psarc.write_archive(SimpleNamespace(magic=magic, toc_encrypted=encrypted), list(files.items()), out)
    return path


def unpack(path):
    with open(path, "rb") as stream:
        archive = psarc.Archive(stream)
        return {entry.name: archive.read(entry) for entry in archive.entries}


class ConverterTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "in"
        self.out = self.root / "out"

    def convert(self, path, target, **options):
        return Converter(target, self.out, **options).convert(Package(path))

    def test_both_directions_give_the_other_platforms_package(self):
        for source, suffix, wanted in (("pc", "_p", "a_m.psarc"), ("mac", "_m", "a_p.psarc")):
            with self.subTest(source=source):
                path = build(self.source / f"a{suffix}.psarc", contents(source))
                before = path.read_bytes()
                result = self.convert(path, other(source))
                self.assertEqual((result.status, result.output), ("done", self.out / wanted), result.message)
                self.assertEqual(unpack(result.output), contents(other(source)))
                self.assertEqual(path.read_bytes(), before)

    def test_extended_range_package_keeps_its_format_and_gets_its_tag(self):
        plain = sng("pc", flags=1)
        path = build(self.source / "a_p.psarc", contents("pc", plain), psarc.NATIVE_MAGIC, encrypted=False)
        result = self.convert(path, "mac")
        self.assertEqual(result.output.name, "a_rsxr_m.psarc")
        self.assertEqual(result.output.read_bytes()[:4], b"PSXR")
        self.assertEqual(unpack(result.output), contents("mac", plain))

    def test_wrongly_named_package_is_copied_with_the_right_name(self):
        path = build(self.source / "a_p.psarc", contents("mac"))
        result = self.convert(path, "mac")
        self.assertEqual(result.output.name, "a_m.psarc")
        self.assertEqual(result.output.read_bytes(), path.read_bytes())

    def test_damaged_packages_fail_and_leave_nothing_behind(self):
        good = build(self.source / "good_p.psarc", contents("pc")).read_bytes()
        cases = {"empty": b"", "text": b"hello" * 20, "cut": good[:-1000], "header": good[:40],
                 "chart": build(self.source / "x_p.psarc", contents("pc", b"\0" * 200)).read_bytes()}
        for name, data in cases.items():
            with self.subTest(name):
                path = self.source / f"{name}_p.psarc"
                path.write_bytes(data)
                self.assertEqual(self.convert(path, "mac").status, "failed")
                self.assertEqual(list(self.out.glob("*")) if self.out.exists() else [], [])

    def test_existing_file_is_replaced_only_when_asked(self):
        path = build(self.source / "a_p.psarc", contents("pc"))
        self.out.mkdir()
        existing = self.out / "a_m.psarc"
        existing.write_bytes(b"old")
        self.assertEqual(self.convert(path, "mac").status, "skipped")
        self.assertEqual(existing.read_bytes(), b"old")
        self.assertEqual(self.convert(path, "mac", overwrite=True).status, "done")
        self.assertEqual(unpack(existing), contents("mac"))

    def test_folder_search_and_subfolders(self):
        for name in ("a_p.psarc", "Rock/b_P.PSARC", "Rock/c_m.psarc", "songs.psarc", "._a_p.psarc", ".trash/d_p.psarc"):
            build(self.source / name, contents("pc"))
        found = find_packages([self.source, self.source / "a_p.psarc"])
        self.assertEqual([str(p.path.relative_to(self.source)) for p in found],
                         ["a_p.psarc", "Rock/b_P.PSARC", "Rock/c_m.psarc"])
        results = []
        convert_all(Converter("mac", self.out), found, results.append)
        self.assertEqual(sorted(r.status for r in results), ["done", "done", "skipped"])
        self.assertTrue((self.out / "Rock/b_m.psarc").is_file())

    def test_same_name_in_one_batch_never_replaces_the_first(self):
        for name in ("x/a_p.psarc", "y/a_p.psarc"):
            build(self.source / name, contents("pc"))
        results = []
        convert_all(Converter("mac", self.out, overwrite=True, keep_subfolders=False),
                    find_packages([self.source]), results.append)
        self.assertEqual(sorted(r.status for r in results), ["done", "failed"])

    def test_cancelled_batch_writes_nothing(self):
        path = build(self.source / "a_p.psarc", contents("pc"))
        cancelled = threading.Event()
        cancelled.set()
        results = []
        convert_all(Converter("mac", self.out), [Package(path)], results.append, cancelled)
        self.assertEqual(results[0].status, "cancelled")
        self.assertFalse(self.out.exists())

    def test_command_line_asks_for_the_export_folder(self):
        build(self.source / "a_m.psarc", contents("mac"))
        with mock.patch("builtins.input", return_value=f"'{self.out}'") as asked, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--to", "pc", str(self.source)]), 0)
        asked.assert_called_once()
        self.assertTrue((self.out / "a_p.psarc").is_file())
        with mock.patch("builtins.input", return_value=""), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["--to", "pc", str(self.source)]), 1)

    @unittest.skipUnless(os.environ.get("ROCKSMITH_DLC"), "ROCKSMITH_DLC is not set")
    def test_matches_official_packages(self):
        dlc = Path(os.environ["ROCKSMITH_DLC"])
        compared = 0
        for path in sorted(dlc.glob("*_[pm].psarc")):
            package = Package(path)
            target = other(package.platform)
            official = path.with_name(path.name[:-8] + {"mac": "_m", "pc": "_p"}[target] + ".psarc")
            if not official.exists():
                continue
            with self.subTest(path.name):
                result = Converter(target, self.out).convert(package)
                self.assertEqual(result.status, "done", result.message)
                ours, theirs = unpack(result.output), unpack(official)
                self.assertEqual(set(ours), set(theirs))
                for name, data in ours.items():
                    if name.endswith("aggregategraph.nt"):
                        continue  # its identifiers are random in every official package
                    if name.endswith(".sng") and data:
                        self.assertEqual(psarc.decrypt_sng(data, target), psarc.decrypt_sng(theirs[name], target), name)
                    else:
                        self.assertEqual(data, theirs[name], name)
                compared += 1
        self.assertGreater(compared, 0, "no song with both versions found")


if __name__ == "__main__":
    unittest.main()
