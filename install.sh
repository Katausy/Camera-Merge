#!/usr/bin/env bash
# Debian/systemd installation. Does not start or enable the new service.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo bash install.sh" >&2; exit 1; }
cd -- "$(dirname -- "$0")"
app=/opt/camera-merge
conf=/etc/camera-merge
unit=/etc/systemd/system/camera-merge.service
if [[ -e "$app" || -e "$unit" ]]; then
    echo "Installation already exists; refusing to overwrite." >&2
    exit 1
fi
/usr/bin/python3 -c 'import tomllib; from PIL import Image, ImageDraw, ImageFont'
command -v systemctl >/dev/null
command -v systemd-analyze >/dev/null
if [[ ! -e "$conf/config.toml" ]]; then
    install -d -m 0700 "$conf"
    install -m 0600 config.example.toml "$conf/config.toml"
fi
/usr/bin/python3 camera_merge.py --config "$conf/config.toml" check
install -d -m 0755 "$app"
install -m 0644 camera_merge.py "$app/camera_merge.py"
install -m 0644 camera-merge.service "$unit"
systemd-analyze verify "$unit"
systemctl daemon-reload
echo "Installed (not started or enabled). Edit $conf/config.toml, then:"
echo "sudo systemctl enable --now camera-merge"
