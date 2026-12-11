#!/bin/sh
# Installiert die Steuerung als Benutzerdienste (ohne root). Erwartet den Ordner unter ~/standpc-autopower.
set -e
cd "$(dirname "$0")"
[ "$(pwd)" = "$HOME/standpc-autopower" ] || { echo "Bitte nach ~/standpc-autopower klonen (oder Pfade in systemd/*.service anpassen)."; exit 1; }
mkdir -p ~/.local/bin ~/.config/systemd/user ~/.config/standpc
[ -e ~/.config/standpc/standpc.conf ] || { cp standpc.conf.beispiel ~/.config/standpc/standpc.conf; echo "Jetzt ~/.config/standpc/standpc.conf anpassen und install.sh erneut starten."; exit 0; }
ln -sf "$(pwd)/standpc.py" ~/.local/bin/standpc
cp systemd/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now standpc-pruefen.timer
for a in "$@"; do
  [ "$a" = "--ollama" ] && systemctl --user enable --now standpc-weckvermittler.service
  [ "$a" = "--web" ] && systemctl --user enable --now standpc-webvermittler.service
done
echo "Installiert. Test: standpc status"
