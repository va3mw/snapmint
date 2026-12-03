#!/usr/bin/env bash
# Removes SnapMint and gives the Print Screen keys back to Cinnamon.
set -uo pipefail
APPDIR="$HOME/.local/share/snapmint"
CFGDIR="${XDG_CONFIG_HOME:-$HOME/.config}/snapmint"
BACKUP="$CFGDIR/cinnamon-keys-backup.txt"
SCHEMA="org.cinnamon.desktop.keybindings.media-keys"

[[ -x "$APPDIR/snapmint.py" ]] && "$APPDIR/snapmint.py" --quit >/dev/null 2>&1
if [[ -f "$BACKUP" ]]; then
  while IFS='=' read -r k v; do gsettings set "$SCHEMA" "$k" "$v"; done < "$BACKUP"
  rm -f "$BACKUP"
  echo "Restored Cinnamon's screenshot keys."
fi
rm -rf "$APPDIR"
rm -f "$HOME/.local/bin/snapmint" "$HOME/.local/share/applications/snapmint.desktop" "$HOME/.config/autostart/snapmint.desktop"
echo "SnapMint removed. (Settings kept in $CFGDIR - delete that folder too if you like.)"
