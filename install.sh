#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ $EUID -eq 0 ]] || { echo "Run as root: sudo $0" >&2; exit 1; }

INSTALL_DIR=/usr/lib/HWInfod
CONFIG_DIR=/etc/HWInfod
RUNTIME_DIR=/run/HWInfod
DOC_DIR=/usr/share/doc/HWInfod
UNIT_FILE=/etc/systemd/system/HWInfod.service
PYTHON=/usr/bin/python3

required_files=(
    "$ROOT/HWInfod.py"
    "$ROOT/README.md"
    "$ROOT/docs/DOCUMENTATION.md"
    "$ROOT/docs/SOURCE_SELECTION.md"
    "$ROOT/LICENSE"
    "$ROOT/systemd/HWInfod.service"
    "$ROOT/config/scheduler.json"
)
for required in "${required_files[@]}"; do
    [[ -f "$required" ]] || { echo "Missing required project file: $required" >&2; exit 1; }
done

for directory in core collectors collectors/readers config/devices systemd; do
    [[ -d "$ROOT/$directory" ]] || { echo "Missing required project directory: $directory" >&2; exit 1; }
done

shopt -s nullglob
DEVICE_CONFIGS=("$ROOT"/config/devices/*.json)
(( ${#DEVICE_CONFIGS[@]} > 0 )) || { echo "No device configuration files found." >&2; exit 1; }
[[ -x "$PYTHON" ]] || { echo "$PYTHON is required." >&2; exit 1; }
command -v systemctl >/dev/null 2>&1 || { echo "systemctl is required." >&2; exit 1; }

# Validate repository defaults before changing the installed application.
"$PYTHON" -m json.tool "$ROOT/config/scheduler.json" >/dev/null
for source in "${DEVICE_CONFIGS[@]}"; do
    "$PYTHON" -m json.tool "$source" >/dev/null
done
"$PYTHON" "$ROOT/HWInfod.py" --config-dir "$ROOT/config" --check-config

# Preserve user configuration. Copy repository defaults only when a file is absent.
install -d -m 0755 "$CONFIG_DIR/devices"
if [[ ! -e "$CONFIG_DIR/scheduler.json" ]]; then
    install -m 0644 "$ROOT/config/scheduler.json" "$CONFIG_DIR/scheduler.json"
fi
for source in "${DEVICE_CONFIGS[@]}"; do
    destination="$CONFIG_DIR/devices/$(basename "$source")"
    if [[ ! -e "$destination" ]]; then
        install -m 0644 "$source" "$destination"
    fi
done

# Validate the effective installed configuration before stopping the current service.
"$PYTHON" "$ROOT/HWInfod.py" --config-dir "$CONFIG_DIR" --check-config

if systemctl is-active --quiet HWInfod.service; then
    systemctl stop HWInfod.service
fi

# Replace application files while leaving /etc configuration and existing runtime data intact.
rm -rf -- "$INSTALL_DIR"
install -d -m 0755 \
    "$INSTALL_DIR/core" \
    "$INSTALL_DIR/collectors" \
    "$INSTALL_DIR/collectors/readers" \
    "$DOC_DIR" \
    "$(dirname "$UNIT_FILE")"

install -m 0755 "$ROOT/HWInfod.py" "$INSTALL_DIR/HWInfod.py"
install -m 0644 "$ROOT"/core/*.py "$INSTALL_DIR/core/"
install -m 0644 "$ROOT"/collectors/*.py "$INSTALL_DIR/collectors/"
install -m 0644 "$ROOT"/collectors/readers/*.py "$INSTALL_DIR/collectors/readers/"
install -m 0644 "$ROOT/README.md" "$DOC_DIR/README.md"
install -m 0644 "$ROOT/docs/DOCUMENTATION.md" "$DOC_DIR/DOCUMENTATION.md"
install -m 0644 "$ROOT/docs/SOURCE_SELECTION.md" "$DOC_DIR/SOURCE_SELECTION.md"
install -m 0644 "$ROOT/LICENSE" "$DOC_DIR/LICENSE"
install -m 0644 "$ROOT/systemd/HWInfod.service" "$UNIT_FILE"

systemctl daemon-reload
systemctl enable --now HWInfod.service

echo "HWInfod installed successfully."
echo "Application:     $INSTALL_DIR"
echo "Configuration:   $CONFIG_DIR"
echo "Runtime cache:   $RUNTIME_DIR"
echo "Documentation:   $DOC_DIR"
echo "Service:         HWInfod.service"
