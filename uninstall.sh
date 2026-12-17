#!/usr/bin/env bash
# Preserves /etc/camera-merge and any user data.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo bash uninstall.sh" >&2; exit 1; }
unit=/etc/systemd/system/camera-merge.service
# Do not remove the earlier private v0.01 installation.
if [[ ! -f "$unit" ]] || ! grep -Fxq 'LoadCredential=config.toml:/etc/camera-merge/config.toml' "$unit"; then
    echo "Managed public installation not found; no changes made." >&2
    exit 1
fi
systemctl disable --now camera-merge.service
rm -- "$unit" /opt/camera-merge/camera_merge.py
rmdir /opt/camera-merge || true
systemctl daemon-reload
echo "Removed service and program; /etc/camera-merge preserved."
