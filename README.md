# SnapMint

**Fast screenshots and annotation for Linux Mint.** Press Print Screen, drag a box, then mark up the capture: arrows, boxes, text, numbered steps, a highlighter, and pixelation to hide private details. Save it or copy it to the clipboard.

SnapMint is a single Python file built on the GTK libraries Linux Mint already ships with. It needs no build step and has no dependencies to chase.

![The SnapMint editor](docs/images/editor.png)

Project page: **https://va3mw.github.io/snapmint/**

---

## Install

### Linux Mint (Cinnamon), recommended

```bash
git clone https://github.com/va3mw/snapmint.git
cd snapmint
./install.sh
```

That's it. The installer:

1. copies SnapMint to `~/.local/share/snapmint`, with no `sudo` needed
2. adds **SnapMint** to your application menu and starts it at login
3. asks whether to take over the **Print Screen** keys from Cinnamon's built-in screenshot tool, saving Cinnamon's original key settings first so `uninstall.sh` can put them back
4. starts SnapMint. Look for its icon in the system tray.

No git? Download the ZIP from the green **Code** button on GitHub, extract it, and run `./install.sh` from that folder.

### Other Ubuntu-based desktops (X11)

Install the GTK libraries first (Mint already has them all):

```bash
sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0 gir1.2-keybinder-3.0 gir1.2-wnck-3.0 gir1.2-notify-0.7 gir1.2-xapp-1.0
```

Then run `./install.sh` as above. `gir1.2-xapp-1.0` is optional; without it SnapMint falls back to a standard tray icon.

### Uninstall

```bash
./uninstall.sh
```

Removes SnapMint and gives the Print Screen keys back to Cinnamon. Your settings in `~/.config/snapmint` are kept; delete that folder too if you want a clean slate.

### Update

```bash
cd snapmint && git pull && ./install.sh
```

---

## Use

| Action | Hotkey | Also |
|---|---|---|
| Capture region | `Print` | left-click the tray icon |
| Capture last region again | `Shift+Print` | tray menu |
| Capture active window | `Alt+Print` | tray menu |
| Capture full screen (all monitors) | `Ctrl+Print` | tray menu |

![Selecting a region](docs/images/select.png)

**Selecting a region:** the screen freezes. Drag a box, and only a thin border and its pixel size are drawn over it.
Click without dragging to grab the window under the cursor. Enter captures the whole screen, and Esc or right-click cancels.

**After capturing**, a small menu offers: open in the editor, save, save as, or copy to the clipboard.
In **Preferences** you can skip the menu and always do one of these.

### Editor

| Key | Tool |
|---|---|
| `Esc` | Select: move shapes, resize with the handles, nudge with the arrow keys (Shift = 10 px) |
| `R` / `E` | Rectangle / ellipse (hold Shift for a square / circle) |
| `L` / `A` | Line / arrow (hold Shift to snap to 45°) |
| `F` | Freehand |
| `T` | Text (double-click a text box to edit it) |
| `H` | Highlighter |
| `O` | Pixelate: hides passwords, emails, keys |
| `I` | Numbered step counter (renumbers itself when you delete one) |
| `C` | Crop |

`Ctrl+S` save · `Ctrl+Shift+S` save as · `Ctrl+C` copy · `Ctrl+Z` / `Ctrl+Y` undo / redo · `Del` delete · `Ctrl`+scroll to zoom

Color, fill, line width, font size, pixel size, and drop shadow are in the bar at the top. Each tool remembers its own color, and changing a setting while a shape is selected applies it to that shape.

### Command line

```
snapmint                 start in the tray
snapmint --region        capture a region
snapmint --last-region   repeat the last region
snapmint --window        capture the active window
snapmint --fullscreen    capture all monitors
snapmint --open FILE     open an image in the editor
snapmint --preferences   open Preferences
snapmint --quit          quit
```

If SnapMint is already running, these commands go to it. That makes them handy for custom keyboard shortcuts.

### Settings

Right-click the tray icon and choose **Preferences** to set the save folder, the file name pattern (strftime, e.g. `Screenshot_%Y-%m-%d_%H-%M-%S`), PNG / JPG / BMP, JPEG quality, the after-capture action, hotkeys, the magnifier, and start at login.
Settings are stored in `~/.config/snapmint/config.json`.

---

## Troubleshooting

**"Some hotkeys are unavailable"**: another program owns those keys, usually Cinnamon's own screenshot tool. Run `./install.sh` again and answer **Y** to free them. You can also pick other keys in Preferences, e.g. `<Control><Alt>s`.

**No tray icon**: make sure the *XApp Status Applet* or *System Tray* applet is on your panel (right-click the panel → Applets).

**Wayland**: SnapMint needs an X11 session, which is Linux Mint's default.

## Requirements

- Linux Mint 21 / 22 (Cinnamon, X11), or another X11 desktop with the packages above
- Python 3.8+

## License

[MIT](LICENSE). SnapMint was inspired by the workflow of Windows screenshot tools such as Greenshot. It is an independent project written from scratch and is not affiliated with Greenshot.
