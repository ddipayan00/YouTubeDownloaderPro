#!/bin/sh
# Add YouTube Downloader Pro to your applications menu, with its icon.
#
#   ./install.sh              install for the current user (no root needed)
#   ./install.sh --uninstall  remove the menu entry and icon again
#
# Run it from the extracted folder; it points the menu entry at the
# youtube-downloader-pro program next to this script, so keep the folder where
# it is (or run the script again after moving it).
set -eu

APP_ID=youtube-downloader-pro
HERE=$(cd "$(dirname "$0")" && pwd)
DATA=${XDG_DATA_HOME:-$HOME/.local/share}
DESKTOP_FILE="$DATA/applications/$APP_ID.desktop"
ICON_DIR="$DATA/icons/hicolor/512x512/apps"

refresh() {
    command -v update-desktop-database >/dev/null 2>&1 &&
        update-desktop-database "$DATA/applications" >/dev/null 2>&1 || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 &&
        gtk-update-icon-cache -f -t "$DATA/icons/hicolor" >/dev/null 2>&1 || true
}

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$DESKTOP_FILE" "$ICON_DIR/$APP_ID.png"
    refresh
    echo "Removed YouTube Downloader Pro from the applications menu."
    exit 0
fi

if [ ! -x "$HERE/$APP_ID" ]; then
    echo "Could not find $HERE/$APP_ID - run this from the extracted folder." >&2
    exit 1
fi

mkdir -p "$DATA/applications" "$ICON_DIR"
cp "$HERE/$APP_ID.png" "$ICON_DIR/$APP_ID.png"

# Desktop-entry Exec values are quoted, with \, ", ` and $ escaped inside.
exec_path=$(printf '%s' "$HERE/$APP_ID" | sed 's/[\\"`$]/\\\\&/g')
cat > "$DESKTOP_FILE" <<ENTRY
[Desktop Entry]
Type=Application
Name=YouTube Downloader Pro
GenericName=Video Downloader
Comment=Download videos, playlists and audio
Exec="$exec_path"
Icon=$APP_ID
Terminal=false
Categories=AudioVideo;Video;
Keywords=youtube;video;download;playlist;mp3;
StartupWMClass=$APP_ID
StartupNotify=true
ENTRY
chmod 644 "$DESKTOP_FILE"
refresh
echo "Added YouTube Downloader Pro to your applications menu."
