# TermV-GUI

### _termv-gui - graphical IPTV channel browser (iptv-org) using mpv._

<img width="1920" height="1080" alt="img" src="img.png" />


- Dependencies Arch-linux: `mpv python pyside6`
- Dependencies Void-linux: `mpv python3 python3-pyside6 python3-pyside6-gui python3-pyside6-widgets`
- Dependencies Ubuntu/Debian linux: `mpv python3 python3-pyside6.qtgui python3-pyside6.qtwidgets`

## Install:

```
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/48x48/apps
cp termv-gui.py ~/.local/bin/ && chmod +x ~/.local/bin/termv-gui.py
cp termv-gui.png ~/.local/share/icons/hicolor/48x48/apps/
sed "s|^Exec=.*|Exec=python3 $HOME/.local/bin/termv-gui.py|" termv-gui.desktop > ~/.local/share/applications/termv-gui.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null
```
