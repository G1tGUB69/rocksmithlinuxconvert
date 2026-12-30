"""The GTK 3 window."""

import json
import os
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Iterable, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .cli import summary  # noqa: E402
from .converter import NAMES, Converter, Package, Result, convert_all, find_packages  # noqa: E402

APP_ID = "rocksmithlinuxconvert"
COLUMN_NAME, COLUMN_FOLDER, COLUMN_STATUS = range(3)


def _state_file() -> Path:
    return Path(GLib.get_user_config_dir(), APP_ID + ".json")


def _load_state() -> dict:
    """Folders used last time, where the file dialogs open."""
    try:
        state = json.loads(_state_file().read_text("utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


class Window(Gtk.Window):
    """Main window: choose a direction, add songs, choose the export folder, convert."""

    def __init__(self) -> None:
        super().__init__(title="Rocksmith PC / Mac Converter")
        self.set_default_size(860, 560)
        self.set_icon_from_file(str(Path(__file__).with_name("icon.png")))
        self._packages: List[Package] = []
        self._known = set()
        self._rows = {}
        self._export_folder: Optional[Path] = None
        self._state = _load_state()
        self._cancelled = threading.Event()
        self._converting = False
        self._scans = 0
        self._close_when_done = False
        self._counts: Counter = Counter()
        self._build()
        self.connect("delete-event", self._on_close)
        self._refresh()

    # ------------------------------------------------------------ layout

    def _build(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, border_width=16)
        self.add(page)

        # Everything that must not change during a conversion.
        self._inputs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.pack_start(self._inputs, True, True, 0)

        direction = Gtk.Box(spacing=16)
        self._to_mac = Gtk.RadioButton.new_with_mnemonic(None, "PC to _Mac  (__p → __m)")
        self._to_pc = Gtk.RadioButton.new_with_mnemonic_from_widget(self._to_mac, "Mac to _PC  (__m → __p)")
        self._to_mac.connect("toggled", lambda _: self._refresh(reset=True))
        direction.pack_start(Gtk.Label(label="Convert"), False, False, 0)
        direction.pack_start(self._to_mac, False, False, 0)
        direction.pack_start(self._to_pc, False, False, 0)
        self._inputs.pack_start(direction, False, False, 0)

        adding = Gtk.Box(spacing=8)
        for text, action in (("Add _folder…", self._on_add_folder), ("Add f_iles…", self._on_add_files)):
            button = Gtk.Button.new_with_mnemonic(text)
            button.connect("clicked", action)
            adding.pack_start(button, False, False, 0)
        self._clear = Gtk.Button.new_with_mnemonic("C_lear list")
        self._clear.connect("clicked", self._on_clear)
        adding.pack_end(self._clear, False, False, 0)
        self._inputs.pack_start(adding, False, False, 0)

        self._store = Gtk.ListStore(str, str, str)
        view = Gtk.TreeView(model=self._store)
        for title, column, width in (("Song file", COLUMN_NAME, 270), ("From", COLUMN_FOLDER, 220),
                                     ("Status", COLUMN_STATUS, 300)):
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.START if column == COLUMN_FOLDER
                                        else Pango.EllipsizeMode.END)
            header = Gtk.TreeViewColumn(title, cell, text=column)
            header.set_resizable(True)
            header.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            header.set_fixed_width(width)
            header.set_expand(column == COLUMN_STATUS)
            view.append_column(header)
        view.set_tooltip_column(COLUMN_STATUS)
        # Fixed height keeps lists of thousands of songs quick.
        view.set_fixed_height_mode(True)
        scroller = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        scroller.add(view)
        overlay = Gtk.Overlay()
        overlay.add(scroller)
        self._hint = Gtk.Label(label="Drop songs or folders here")
        self._hint.get_style_context().add_class("dim-label")
        overlay.add_overlay(self._hint)
        overlay.set_overlay_pass_through(self._hint, True)
        self._inputs.pack_start(overlay, True, True, 0)

        export = Gtk.Box(spacing=8)
        export.pack_start(Gtk.Label(label="Export folder:"), False, False, 0)
        self._export_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
        export.pack_start(self._export_label, True, True, 0)
        choose = Gtk.Button.new_with_mnemonic("Choose _export folder…")
        choose.connect("clicked", lambda _: self._choose_export_folder())
        export.pack_end(choose, False, False, 0)
        self._inputs.pack_start(export, False, False, 0)

        options = Gtk.Box(spacing=16)
        self._subfolders = Gtk.CheckButton.new_with_mnemonic("_Keep subfolders")
        self._subfolders.set_active(True)
        self._subfolders.set_tooltip_text("Recreate the subfolders of an added folder inside the export folder")
        self._overwrite = Gtk.CheckButton.new_with_mnemonic("_Replace files already in the export folder")
        options.pack_start(self._subfolders, False, False, 0)
        options.pack_start(self._overwrite, False, False, 0)
        self._inputs.pack_start(options, False, False, 0)

        self._progress = Gtk.ProgressBar(no_show_all=True)
        page.pack_start(self._progress, False, False, 0)

        bottom = Gtk.Box(spacing=8)
        self._message = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        bottom.pack_start(self._message, True, True, 0)
        self._convert = Gtk.Button()
        self._convert.get_style_context().add_class("suggested-action")
        self._convert.connect("clicked", self._on_convert)
        bottom.pack_end(self._convert, False, False, 0)
        self._open = Gtk.Button.new_with_mnemonic("_Open export folder")
        self._open.connect("clicked", self._on_open)
        bottom.pack_end(self._open, False, False, 0)
        page.pack_start(bottom, False, False, 0)

        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self._on_drop)

    @property
    def _target(self) -> str:
        return "mac" if self._to_mac.get_active() else "pc"

    def _planned_status(self, package: Package) -> str:
        if package.platform is None:
            return "Name must end with _p.psarc or _m.psarc"
        return f"Already a {NAMES[self._target]} file" if package.platform == self._target else "Ready"

    def _to_convert(self) -> List[Package]:
        return [p for p in self._packages if p.platform not in (None, self._target)]

    def _refresh(self, reset: bool = False) -> None:
        """Brings buttons and labels in line with the current state."""
        if reset:
            for package in self._packages:
                self._set_status(package, self._planned_status(package))
            self._message.set_text("")
        count = len(self._to_convert())
        songs = f"{count} song" + ("" if count == 1 else "s")
        self._inputs.set_sensitive(not self._converting)
        self._hint.set_visible(not self._packages)
        self._clear.set_sensitive(bool(self._packages))
        self._export_label.set_text(str(self._export_folder) if self._export_folder else "Not chosen yet")
        self._open.set_sensitive(self._export_folder is not None)
        self._progress.set_visible(self._converting)
        if self._converting:
            self._convert.set_label("Cancel")
            self._convert.set_sensitive(not self._cancelled.is_set())
        else:
            self._convert.set_label(f"Convert {songs} to {NAMES[self._target]}" if count else "Convert")
            self._convert.set_sensitive(count > 0 and self._scans == 0)

    def _set_status(self, package: Package, text: str) -> None:
        self._store.set_value(self._rows[package.path], COLUMN_STATUS, text)

    # ------------------------------------------------------------ choosing files

    def _choose(self, title: str, action: Gtk.FileChooserAction, key: str, multiple: bool) -> List[Path]:
        dialog = Gtk.FileChooserNative.new(title, self, action, "_Select", "_Cancel")
        dialog.set_select_multiple(multiple)
        if os.path.isdir(self._state.get(key) or ""):
            dialog.set_current_folder(self._state[key])
        if action == Gtk.FileChooserAction.OPEN:
            songs = Gtk.FileFilter()
            songs.set_name("Rocksmith songs (*.psarc)")
            songs.add_pattern("*.psarc")
            songs.add_pattern("*.PSARC")
            dialog.add_filter(songs)
        accepted = dialog.run() == Gtk.ResponseType.ACCEPT
        chosen = [Path(name) for name in dialog.get_filenames()] if accepted else []
        dialog.destroy()
        if chosen:
            self._state[key] = str(chosen[0].parent if action == Gtk.FileChooserAction.OPEN else chosen[0])
            try:
                _state_file().parent.mkdir(parents=True, exist_ok=True)
                _state_file().write_text(json.dumps(self._state), "utf-8")
            except OSError:
                pass  # only a convenience
        return chosen

    def _on_add_folder(self, _button) -> None:
        self.add_paths(self._choose("Add folders of songs", Gtk.FileChooserAction.SELECT_FOLDER, "folder", True))

    def _on_add_files(self, _button) -> None:
        self.add_paths(self._choose("Add songs", Gtk.FileChooserAction.OPEN, "files", True))

    def _choose_export_folder(self) -> bool:
        chosen = self._choose("Choose the export folder", Gtk.FileChooserAction.SELECT_FOLDER, "export", False)
        if chosen:
            self._export_folder = chosen[0]
            self._refresh()
        return bool(chosen)

    def _on_drop(self, _widget, context, _x, _y, data, _info, time) -> None:
        paths = [Gio.File.new_for_uri(uri).get_path() for uri in data.get_uris() or []]
        if not self._converting:
            self.add_paths(Path(path) for path in paths if path)

    def add_paths(self, paths: Iterable[Path]) -> None:
        """Searches files and folders in the background, then lists what was found."""
        paths = list(paths)
        if not paths:
            return
        self._scans += 1
        self._message.set_text("Looking for songs…")
        self._refresh()

        def scan() -> None:
            found, error = [], ""
            try:
                found = find_packages(paths)
            except Exception as problem:
                error = f"Could not read the folder: {problem}"
            GLib.idle_add(self._on_found, found, error)

        threading.Thread(target=scan, daemon=True).start()

    def _on_found(self, found: List[Package], error: str) -> None:
        added = 0
        for package in found:
            key = os.path.realpath(package.path)
            if key in self._known:
                continue
            self._known.add(key)
            self._packages.append(package)
            # Names that are not valid UTF-8 cannot be shown as they are.
            texts = [os.fsencode(text).decode("utf-8", "replace") for text in (package.path.name, package.path.parent)]
            self._rows[package.path] = self._store.append([*texts, self._planned_status(package)])
            added += 1
        self._scans -= 1
        self._message.set_text(error or (f"{added} added" if added else "No new songs found"))
        self._refresh()

    def _on_clear(self, _button) -> None:
        self._packages.clear()
        self._known.clear()
        self._rows.clear()
        self._store.clear()
        self._message.set_text("")
        self._refresh()

    # ------------------------------------------------------------ converting

    def _on_convert(self, _button) -> None:
        if self._converting:
            self._cancelled.set()
            self._message.set_text("Stopping…")
            self._refresh()
            return
        if self._export_folder is None and not self._choose_export_folder():
            return
        packages = self._to_convert()
        converter = Converter(self._target, self._export_folder, self._overwrite.get_active(),
                              self._subfolders.get_active())
        self._cancelled.clear()
        self._counts = Counter()
        self._converting = True
        self._progress.set_fraction(0)
        for package in packages:
            self._set_status(package, "Waiting")
        self._message.set_text(f"0 of {len(packages)}")
        self._refresh()

        def work() -> None:
            convert_all(converter, packages, lambda result: GLib.idle_add(self._on_result, result, len(packages)),
                        self._cancelled)
            GLib.idle_add(self._on_finished)

        # Not a daemon: a song being written is always finished or cleaned up.
        threading.Thread(target=work).start()

    def _on_result(self, result: Result, total: int) -> None:
        self._counts[result.status] += 1
        finished = sum(self._counts.values())
        self._set_status(result.package, f"Failed: {result.message}" if result.status == "failed" else result.message)
        self._progress.set_fraction(finished / total)
        if not self._cancelled.is_set():
            self._message.set_text(f"{finished} of {total}")

    def _on_finished(self) -> None:
        self._converting = False
        self._message.set_text(summary(self._counts))
        self._refresh()
        if self._close_when_done:
            self.destroy()

    def _on_open(self, _button) -> None:
        # The AppImage's own libraries must not reach the file manager.
        context = Gio.AppLaunchContext()
        for name in os.environ.get("RSCONVERT_BUNDLE_ENV", "").split():
            context.unsetenv(name)
        try:
            Gio.AppInfo.launch_default_for_uri(self._export_folder.as_uri(), context)
        except GLib.Error as error:
            self._message.set_text(f"Could not open the folder: {error.message}")

    def _on_close(self, *_args) -> bool:
        if not self._converting:
            return False
        self._close_when_done = True
        self._cancelled.set()
        self._message.set_text("Stopping…")
        self._refresh()
        return True


def run(paths: Iterable[Path] = ()) -> int:
    """Opens the window, with ``paths`` already added, until it is closed."""
    GLib.set_prgname(APP_ID)
    if not Gtk.init_check()[0]:
        print("No graphical session found. Use --to mac or --to pc instead.", file=sys.stderr)
        return 1
    window = Window()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    window._refresh()
    window.add_paths(paths)
    Gtk.main()
    return 0
