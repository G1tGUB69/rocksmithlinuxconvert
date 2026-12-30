#!/bin/sh
# Adds the converter to your applications menu. Run again if you move this folder.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
cat > "$apps/rocksmithlinuxconvert.desktop" <<END
[Desktop Entry]
Type=Application
Name=Rocksmith PC / Mac Converter
Comment=Convert Rocksmith 2014 songs between PC and Mac
Exec=python3 "$here/rocksmithlinuxconvert.py" %F
Icon=$here/rsconvert/icon.png
Terminal=false
Categories=AudioVideo;Audio;
END
echo "Added: $apps/rocksmithlinuxconvert.desktop"
