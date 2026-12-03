#!/usr/bin/env bash
# SnapMint installer (per-user, no sudo needed)
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
APPDIR="$HOME/.local/share/snapmint"
BINDIR="$HOME/.local/bin"
CFGDIR="${XDG_CONFIG_HOME:-$HOME/.config}/snapmint"
BACKUP="$CFGDIR/cinnamon-keys-backup.txt"
SCHEMA="org.cinnamon.desktop.keybindings.media-keys"
KEYS="screenshot screenshot-clip window-screenshot window-screenshot-clip area-screenshot area-screenshot-clip"

mkdir -p "$APPDIR" "$BINDIR" "$CFGDIR" "$HOME/.local/share/applications" "$HOME/.config/autostart"
install -m 755 "$SRC/snapmint.py" "$APPDIR/snapmint.py"
ln -sf "$APPDIR/snapmint.py" "$BINDIR/snapmint"

ICON=applets-screenshooter
cat > "$HOME/.local/share/applications/snapmint.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=SnapMint
Comment=Take and annotate screenshots
Exec=$APPDIR/snapmint.py
Icon=$ICON
Categories=Utility;Graphics;
Actions=Region;Window;Full;

[Desktop Action Region]
Name=Capture region
Exec=$APPDIR/snapmint.py --region

[Desktop Action Window]
Name=Capture active window
Exec=$APPDIR/snapmint.py --window

[Desktop Action Full]
Name=Capture full screen
Exec=$APPDIR/snapmint.py --fullscreen
DESK

cat > "$HOME/.config/autostart/snapmint.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=SnapMint
Exec=$APPDIR/snapmint.py
Icon=$ICON
X-GNOME-Autostart-enabled=true
DESK
echo "Installed SnapMint to $APPDIR (starts automatically at login)."

# Cinnamon's own screenshot tool owns the Print Screen keys. SnapMint can only
# use them if Cinnamon lets go.
if gsettings list-schemas 2>/dev/null | grep -x "$SCHEMA" >/dev/null; then
  echo
  echo "Cinnamon's built-in screenshot tool currently uses Print, Shift+Print, Alt+Print and Ctrl+Print."
  read -r -p "Hand those keys over to SnapMint? (uninstall.sh restores them) [Y/n] " ans
  if [[ ! "$ans" =~ ^[Nn] ]]; then
    if [[ ! -f "$BACKUP" ]]; then
      for k in $KEYS; do echo "$k=$(gsettings get $SCHEMA $k)"; done > "$BACKUP"
      echo "Saved Cinnamon's original bindings to $BACKUP"
    fi
    for k in $KEYS; do gsettings set $SCHEMA $k "[]"; done
    echo "Print Screen keys freed for SnapMint."
  else
    echo "Left Cinnamon's keys alone - pick other hotkeys in SnapMint > Preferences."
  fi
fi

# (re)start
"$APPDIR/snapmint.py" --quit >/dev/null 2>&1 || true
sleep 0.5
nohup "$APPDIR/snapmint.py" >/dev/null 2>&1 &
echo "SnapMint is running - look for its icon in the system tray."
