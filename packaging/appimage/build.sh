#!/usr/bin/env bash
# AppImage-Build fuer mediathek-capture (x86_64).
#
# Buendelt eine eigenstaendige CPython-Runtime (uv-managed,
# python-build-standalone), das Projekt-Wheel mit allen Python-Abhaengigkeiten
# (PySide6-Essentials statt des vollen pyside6-Metapakets), libmpv samt
# Abhaengigkeitsbaum (ldd-Closure minus AppImage-Excludelist) sowie statische
# ffmpeg/ffprobe-Binaries.
#
# Voraussetzungen: uv, wget, ldd; libmpv systemweit ODER unter
# ~/.local/share/mediathek-capture/libmpv/ (uebersteuerbar via LIBMPV_DIR).
# Ergebnis: dist/mediathek-capture-<version>-x86_64.AppImage
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="$(grep -m1 '^version' "$ROOT/pyproject.toml" | cut -d'"' -f2)"
ARCH=x86_64
BUILD="$ROOT/build/appimage"
CACHE="$BUILD/cache"
APPDIR="$BUILD/AppDir"
OUT="$ROOT/dist/mediathek-capture-$VERSION-$ARCH.AppImage"

mkdir -p "$CACHE" "$ROOT/dist"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib"

fetch() { # URL herunterladen (mit Cache), Pfad ausgeben
    local file="$CACHE/$(basename "$1")"
    [ -f "$file" ] || wget -qO "$file" "$1"
    echo "$file"
}

echo '== Wheel bauen =='
(cd "$ROOT" && uv build --wheel -q)
WHEEL="$ROOT/dist/mediathek_capture-$VERSION-py3-none-any.whl"

echo '== Python-Runtime kopieren =='
uv python install 3.12 -q
PYBIN="$(cd /tmp && uv python find 3.12)" # ausserhalb des Projekts: managed Python, nicht .venv
PYROOT="$(dirname "$(dirname "$(readlink -f "$PYBIN")")")"
cp -a "$PYROOT" "$APPDIR/usr/python"
# Ballast entfernen: Test-Suite, Tk/IDLE, statische Bibliothek
rm -rf "$APPDIR"/usr/python/lib/python3.12/{test,idlelib,turtledemo,tkinter} \
    "$APPDIR"/usr/python/lib/libpython*.a
PY="$APPDIR/usr/python/bin/python3"

echo '== Python-Pakete installieren =='
# Exakte Versionen aus uv.lock; pyside6-Metapaket und -Addons weglassen
# (die GUI braucht nur QtCore/QtGui/QtWidgets aus pyside6-essentials).
(cd "$ROOT" && uv export --frozen --no-dev --no-hashes --no-emit-project \
    -o "$BUILD/requirements.txt" -q)
grep -vE '^pyside6(-addons)?==' "$BUILD/requirements.txt" >"$BUILD/requirements-appimage.txt"
uv pip install --python "$PY" --break-system-packages --no-deps -q \
    -r "$BUILD/requirements-appimage.txt" "$WHEEL"

echo '== libmpv buendeln =='
LIBMPV_DIR="${LIBMPV_DIR:-}"
if [ -z "$LIBMPV_DIR" ]; then
    if ldconfig -p | grep -q 'libmpv\.so\.2'; then
        LIBMPV_DIR="$(dirname "$(ldconfig -p | awk '/libmpv\.so\.2 /{print $NF; exit}')")"
    else
        LIBMPV_DIR="$HOME/.local/share/mediathek-capture/libmpv"
    fi
fi
[ -e "$LIBMPV_DIR/libmpv.so.2" ] || {
    echo "libmpv.so.2 nicht gefunden (LIBMPV_DIR=$LIBMPV_DIR)" >&2
    exit 1
}
cp -aL "$LIBMPV_DIR"/libmpv.so.2 "$APPDIR/usr/lib/"
# libxcb-cursor braucht das Qt-xcb-Plugin; kommt vom System oder aus LIBMPV_DIR
for src in /usr/lib/x86_64-linux-gnu/libxcb-cursor.so.0 "$LIBMPV_DIR/libxcb-cursor.so.0"; do
    [ -e "$src" ] && cp -aL "$src" "$APPDIR/usr/lib/" && break
done

# Abhaengigkeits-Closure: alles ausser der offiziellen Excludelist
# (glibc, GL-Stack, X11-Basisbibliotheken bleiben Sache des Zielsystems)
EXCLUDELIST="$(fetch https://raw.githubusercontent.com/AppImageCommunity/pkg2appimage/master/excludelist)"
sed 's/#.*//; s/[[:space:]]*$//' "$EXCLUDELIST" | grep -v '^$' | sort -u >"$BUILD/excludes.txt"
for entry in "$APPDIR"/usr/lib/*.so.*; do
    ldd "$entry" | awk '$3 ~ /^\// {print $3}' | while read -r dep; do
        base="$(basename "$dep")"
        grep -qxF "$base" "$BUILD/excludes.txt" && continue
        [ -e "$APPDIR/usr/lib/$base" ] || cp -L "$dep" "$APPDIR/usr/lib/$base"
    done
done
echo "   $(ls "$APPDIR/usr/lib" | wc -l) Bibliotheken gebuendelt"

echo '== ffmpeg/ffprobe (statisch) =='
FFTAR="$(fetch https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz)"
tar -xJf "$FFTAR" -C "$BUILD"
cp "$BUILD"/ffmpeg-*-amd64-static/ffmpeg "$BUILD"/ffmpeg-*-amd64-static/ffprobe "$APPDIR/usr/bin/"
rm -rf "$BUILD"/ffmpeg-*-amd64-static

echo '== Desktop-Eintrag, Icon, AppRun =='
mkdir -p "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cat >"$APPDIR/mediathek-capture.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Mediathek Capture
Comment=Aufzeichnen und Herunterladen aus den Mediatheken der oeffentlich-rechtlichen Sender
Exec=mediathek-capture
Icon=mediathek-capture
Terminal=false
Categories=AudioVideo;Video;Recorder;
EOF
cp "$APPDIR/mediathek-capture.desktop" "$APPDIR/usr/share/applications/"
QT_QPA_PLATFORM=offscreen ICON_OUT="$APPDIR/mediathek-capture.png" "$PY" - <<'EOF'
import os

from PySide6.QtGui import QGuiApplication

from mediathek_capture.gui.icon import app_icon

app = QGuiApplication([])
app_icon().pixmap(256, 256).save(os.environ['ICON_OUT'])
EOF
cp "$APPDIR/mediathek-capture.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/"
cp "$APPDIR/mediathek-capture.png" "$APPDIR/.DirIcon"

cat >"$APPDIR/usr/bin/mcap" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/../python/bin/python3" -sE -c \
    'import sys; sys.argv[0] = "mcap"; from mediathek_capture.cli import main; main()' "$@"
EOF
chmod +x "$APPDIR/usr/bin/mcap"

cat >"$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PATH="$HERE/usr/bin:$PATH"
export MEDIATHEK_CAPTURE_LIBMPV="$HERE/usr/lib"
unset PYTHONHOME PYTHONPATH
[ $# -eq 0 ] && set -- gui
exec "$HERE/usr/bin/mcap" "$@"
EOF
chmod +x "$APPDIR/AppRun"

echo '== AppImage packen =='
AIT="$(fetch https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage)"
chmod +x "$AIT"
ARCH="$ARCH" "$AIT" --appimage-extract-and-run "$APPDIR" "$OUT" 2>&1 | tail -2
ls -lh "$OUT"
