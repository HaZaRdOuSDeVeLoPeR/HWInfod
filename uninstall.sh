#!/usr/bin/env bash
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run as root: sudo $0" >&2; exit 1; }

UNIT_FILE=/etc/systemd/system/HWInfod.service
INSTALL_DIR=/usr/lib/HWInfod
CONFIG_DIR=/etc/HWInfod
RUNTIME_DIR=/run/HWInfod
DOC_DIR=/usr/share/doc/HWInfod

systemctl disable --now HWInfod.service 2>/dev/null || true
rm -f -- "$UNIT_FILE"
systemctl daemon-reload

rm -rf -- "$INSTALL_DIR" "$RUNTIME_DIR" "$DOC_DIR"

# Configuration is intentionally preserved for reinstall or manual removal.
echo "HWInfod service removed: $UNIT_FILE"
echo "Application removed: $INSTALL_DIR"
echo "Runtime cache removed: $RUNTIME_DIR"
echo "Documentation removed: $DOC_DIR"
echo "Configuration preserved: $CONFIG_DIR"
echo
echo "To remove configuration files as well, run: sudo rm -rf '$CONFIG_DIR'"
