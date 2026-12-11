## TermV-GUI

_termv-gui - graphical IPTV channel browser (iptv-org) using mpv._

<a href="https://github.com/sofijacom/TermV-GUI">
  <img width="1366" height="768" alt="split" src="https://github.com/sofijacom/TermV-GUI/blob/main/img.png" />
<a/>
  
<hr>

<a href="https://github.com/sofijacom/TermV-GUI">
  <img width="1366" height="768" alt="split" src="https://github.com/sofijacom/TermV-GUI/blob/main/img-mauve.png" />
<a/>
  
### Dependencies:

```
# Ubuntu/Debian 13 (Trixie)
sudo apt install mpv python3 \
  python3-pyside6.qtgui python3-pyside6.qtwidgets python3-pyside6.qtnetwork python3-pyside6.qtsvg
```

```
# Void-linux
sudo xbps-install -Su mpv python3 \
  python3-pyside6 python3-pyside6-gui python3-pyside6-widgets python3-pyside6-network python3-pyside6-svg
```

```
# Arch-linux
sudo pacman -Syu mpv python pyside6
```

### Install:

```
git clone https://github.com/sofijacom/TermV-GUI.git
cd Termv-GUI
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/48x48/apps
cp termv-gui.py ~/.local/bin/ && chmod +x ~/.local/bin/termv-gui.py
cp termv-gui.png ~/.local/share/icons/hicolor/48x48/apps/
sed "s|^Exec=.*|Exec=python3 $HOME/.local/bin/termv-gui.py|" termv-gui.desktop > ~/.local/share/applications/termv-gui.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null
```
