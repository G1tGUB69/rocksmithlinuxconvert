#!/usr/bin/python3
"""Builds the AppImage, with Python, GTK and cryptography taken from this system.

    /usr/bin/python3 packaging/build-appimage.py --appimagetool FILE --runtime FILE

Both files come from https://github.com/AppImage (see README.md). Runs on Debian,
Ubuntu and Pop!_OS. The result needs a system at least as recent as this one.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
NAME = "rocksmithlinuxconvert"
LIBRARIES = Path("/usr/lib/x86_64-linux-gnu")
VERSION = f"{sys.version_info.major}.{sys.version_info.minor}"

# Left to the system that runs the AppImage: they are tied to its drivers, display
# server or fonts. Based on the AppImage project's excludelist.
FROM_HOST = re.compile(
    r"(ld-linux.*|lib(c|m|dl|rt|pthread|util|resolv|anl|nsl|BrokenLocale)|lib(GL|EGL|GLX|OpenGL|GLdispatch|gbm|drm)"
    r"|libstdc\+\+|libgcc_s|libX11|libX11-xcb|libxcb|libfontconfig|libfreetype|libharfbuzz|libfribidi|libexpat|libz)\.so.*")
UNUSED_STDLIB = shutil.ignore_patterns(
    "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "config-*",
    "dist-packages", "EXTERNALLY-MANAGED", "_ctypes_test*", "_test*", "_xxtest*")

APPRUN = f"""#!/bin/sh
# Starts the bundled Python. Only variables the bundle needs are set; the program
# removes them again (RSCONVERT_BUNDLE_ENV) for other programs it opens.
here=$(dirname "$(readlink -f "$0")")
lib="$here/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$lib"
export GI_TYPELIB_PATH="$lib/girepository-1.0"
export GDK_PIXBUF_MODULE_FILE="$lib/loaders.cache"
export GSETTINGS_SCHEMA_DIR="$here/usr/share/glib-2.0/schemas"
export CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1
export RSCONVERT_BUNDLE_ENV="LD_LIBRARY_PATH GI_TYPELIB_PATH GDK_PIXBUF_MODULE_FILE GSETTINGS_SCHEMA_DIR CRYPTOGRAPHY_OPENSSL_NO_LEGACY RSCONVERT_BUNDLE_ENV"
exec "$here/usr/bin/python{VERSION}" -I -c 'import sys; from rsconvert.cli import main; sys.exit(main())' "$@"
"""

DESKTOP = f"""[Desktop Entry]
Type=Application
Name=Rocksmith PC / Mac Converter
Comment=Convert Rocksmith 2014 songs between PC and Mac
Exec={NAME} %F
Icon={NAME}
Terminal=false
Categories=AudioVideo;Audio;
"""


def output_of(*command) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def used_typelibs() -> tuple:
    """(typelib files, library names) that the window loads."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import rsconvert.gui\n"
            "from gi.repository import GIRepository as R\n"
            "r = R.Repository.get_default()\n"
            "for n in r.get_loaded_namespaces():\n"
            "    if n != 'GIRepository': print(r.get_typelib_path(n), r.get_shared_library(n) or '')")
    files, names = set(), set()
    for line in output_of("/usr/bin/python3", "-B", "-c", code, str(PROJECT)).splitlines():
        path, _, libraries = line.partition(" ")
        files.add(Path(path))
        names.update(filter(None, libraries.split(",")))
    return files, names


def dependencies(binaries) -> set:
    """Every library the binaries need, except those left to the host."""
    found = set()
    for binary in binaries:
        for name, path in re.findall(r"^\s*(\S+) => (/\S+)", output_of("ldd", str(binary)), re.M):
            if not FROM_HOST.fullmatch(name):
                found.add((name, Path(path)))
    return found


def copy_licenses(sources, target: Path) -> None:
    """Copies the license notices of the Debian packages the files came from."""
    packages = set()
    for source in sources:
        # Libraries may be registered under /lib or /usr/lib.
        real = os.path.realpath(source)
        for path in (real, real.replace("/usr/lib/", "/lib/", 1), str(source)):
            result = subprocess.run(["dpkg", "-S", path], capture_output=True, text=True,
                                    env={**os.environ, "LC_ALL": "C"})
            owners = [line for line in result.stdout.splitlines() if not line.startswith("diversion by ")]
            if owners:
                packages.add(re.split("[:,]", owners[0])[0])
                break
        else:
            sys.exit(f"No license notice found for {source}")
    for package in sorted(packages):
        folder = target / package
        folder.mkdir(parents=True)
        shutil.copy(f"/usr/share/doc/{package}/copyright", folder)


def build_appdir(appdir: Path) -> None:
    usr = appdir / "usr"
    lib = usr / "lib/x86_64-linux-gnu"
    packages = usr / "lib/python3/dist-packages"
    schemas = usr / "share/glib-2.0/schemas"
    for folder in (usr / "bin", lib / "girepository-1.0", packages, schemas):
        folder.mkdir(parents=True)

    python = Path(f"/usr/bin/python{VERSION}")
    shutil.copy2(python, usr / "bin")
    shutil.copytree(f"/usr/lib/python{VERSION}", usr / f"lib/python{VERSION}", ignore=UNUSED_STDLIB)
    system_packages = Path("/usr/lib/python3/dist-packages")
    for name in ("gi", "cryptography"):
        shutil.copytree(system_packages / name, packages / name)
    cffi = next(system_packages.glob("_cffi_backend*x86_64*.so"))
    shutil.copy2(cffi, packages)
    shutil.copytree(PROJECT / "rsconvert", packages / "rsconvert", ignore=shutil.ignore_patterns("__pycache__"))

    typelibs, names = used_typelibs()
    for typelib in typelibs:
        shutil.copy2(typelib, lib / "girepository-1.0")
    svg_loader = LIBRARIES / "gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so"
    shutil.copy2(svg_loader, lib)
    # Without a folder, the loader is searched for in LD_LIBRARY_PATH.
    cache = output_of(str(LIBRARIES / "gdk-pixbuf-2.0/gdk-pixbuf-query-loaders"), str(svg_loader))
    (lib / "loaders.cache").write_text(cache.replace(f"{svg_loader.parent}/", ""))

    direct = {(n, LIBRARIES / n) for n in names if not FROM_HOST.fullmatch(n)}
    binaries = [python, svg_loader, *(path for _, path in direct), *usr.rglob("*.so")]
    libraries = direct | dependencies(binaries)
    for name, path in libraries:
        shutil.copy2(path, lib / name)

    for schema in Path("/usr/share/glib-2.0/schemas").glob("org.gtk.Settings.*.xml"):
        shutil.copy2(schema, schemas)
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)

    licenses = usr / "share/doc"
    copy_licenses({python, svg_loader, cffi, system_packages / "gi/__init__.py",
                   system_packages / "cryptography/__init__.py", LIBRARIES / "girepository-1.0/Gtk-3.0.typelib",
                   *(path for _, path in libraries)}, licenses)
    (licenses / NAME).mkdir()
    for name in ("LICENSE", "Pyrocksmith-LICENSE", "README.md"):
        shutil.copyfile(PROJECT / name, licenses / NAME / name)

    (appdir / "AppRun").write_text(APPRUN)
    (appdir / f"{NAME}.desktop").write_text(DESKTOP)
    shutil.copyfile(PROJECT / "rsconvert/icon.png", appdir / f"{NAME}.png")
    for path in (appdir / "AppRun", usr / "bin" / python.name):
        path.chmod(0o755)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the AppImage.")
    parser.add_argument("--appimagetool", type=Path, help="appimagetool-x86_64.AppImage")
    parser.add_argument("--runtime", type=Path, help="runtime-x86_64")
    parser.add_argument("--appdir-only", type=Path, metavar="FOLDER", help="only prepare the contents, in a new folder")
    args = parser.parse_args()
    if args.appdir_only:
        build_appdir(args.appdir_only)
        return
    if not (args.appimagetool and args.runtime):
        parser.error("--appimagetool and --runtime are needed")

    output = PROJECT / "dist" / f"{NAME}-x86_64.AppImage"
    output.parent.mkdir(exist_ok=True)
    # Built outside the project, which may be on a drive without Linux permissions.
    with tempfile.TemporaryDirectory() as temporary:
        appdir = Path(temporary, "AppDir")
        build_appdir(appdir)
        subprocess.run([str(args.appimagetool.resolve()), "--no-appstream", "--runtime-file",
                        str(args.runtime.resolve()), str(appdir), str(output)],
                       check=True, env={**os.environ, "ARCH": "x86_64"})
    print(f"Built {output}")


if __name__ == "__main__":
    main()
