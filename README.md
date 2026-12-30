# Rocksmith PC / Mac Converter for Linux

Converts Rocksmith 2014 songs between PC (`*_p.psarc`) and Mac (`*_m.psarc`), both ways.
Your original files are never changed.

Based on [rocksmithconvert](https://github.com/glebb/rocksmithconvert) by [glebb](https://github.com/glebb).

![The window with a folder of songs added, ready to convert to Mac](docs/songs-loaded.png)

## Start it

### AppImage

One file with everything inside, nothing to install. Download
[rocksmithlinuxconvert-x86_64.AppImage](https://github.com/G1tGUB69/rocksmithlinuxconvert/raw/main/dist/rocksmithlinuxconvert-x86_64.AppImage),
allow it to run, then open it:

```bash
chmod +x rocksmithlinuxconvert-x86_64.AppImage
./rocksmithlinuxconvert-x86_64.AppImage
```

It needs a 64-bit PC with a recent Linux (glibc 2.38 or later), such as Ubuntu 24.04, Pop!_OS 24.04, Debian 13 or
Fedora 40. To make the file yourself, see [Build the AppImage](#build-the-appimage).

### From the source

From this folder:

```bash
python3 rocksmithlinuxconvert.py
```

To add it to your applications menu:

```bash
sh install-menu-entry.sh
```

It needs Python 3.8 or later, GTK 3 and `cryptography`. Most desktops already have them. If not, on
Debian, Ubuntu or Pop!_OS:

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 python3-cryptography
```

## Use it

1. Pick **PC to Mac** or **Mac to PC**.
2. Click **Add folder…** (subfolders are included) or **Add files…**, or drop them on the window.
3. Click **Convert**. It asks for the export folder if you have not chosen one.

![The same songs after converting, with the result shown next to each one](docs/converted.png)

- Files already in the target format are listed but left alone.
- **Keep subfolders** recreates the subfolders of an added folder. Untick it to put every song directly in the
  export folder.
- Songs already in the export folder are skipped, unless you tick **Replace files already in the export folder**.
- In a folder, only names ending in `_p.psarc` or `_m.psarc` are picked up, so the game's own archives are ignored.

## Command line

```bash
python3 rocksmithlinuxconvert.py --to mac ~/Songs -o ~/Songs-Mac
```

The AppImage takes the same options. Use `--to pc` for the other direction. Without `-o` it asks for the export folder. `--flat` drops the subfolders and
`--overwrite` replaces existing files.

## Differences from the original

This is a Linux rewrite of [glebb/rocksmithconvert](https://github.com/glebb/rocksmithconvert) 3.1.0. RS Extended
Range packages (`_rsxr`) are supported as in the original. Renaming songs, changing the app ID and watching a folder
are not included.

## Tests

```bash
python3 -m unittest discover -s tests
```

## Build the AppImage

On Debian, Ubuntu or Pop!_OS, download `appimagetool-x86_64.AppImage` from
[AppImage/appimagetool](https://github.com/AppImage/appimagetool/releases) and `runtime-x86_64` from
[AppImage/type2-runtime](https://github.com/AppImage/type2-runtime/releases), then:

```bash
/usr/bin/python3 packaging/build-appimage.py --appimagetool appimagetool-x86_64.AppImage --runtime runtime-x86_64
```

The result goes to `dist/`. It carries Python, GTK and `cryptography`, taken from the system that builds it.

## Credits

- **[glebb](https://github.com/glebb)** made the original app,
  [rocksmithconvert](https://github.com/glebb/rocksmithconvert). The conversion code here is ported from it.
- **[0x0L](https://github.com/0x0L)** made [rocksmith](https://github.com/0x0L/rocksmith) (pyrocksmith), which the
  original is based on.

## License

GPL-3.0, like the original (`LICENSE`). pyrocksmith is under the MIT license (`Pyrocksmith-LICENSE`).
