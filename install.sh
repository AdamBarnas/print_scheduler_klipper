#!/usr/bin/env bash
# Installs the Print Scheduler Moonraker component and Klipper macros.
#
# Override paths if your setup differs:
#   MOONRAKER_DIR=~/moonraker PRINTER_DATA=~/printer_data ./install.sh
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MOONRAKER_DIR="${MOONRAKER_DIR:-$HOME/moonraker}"
PRINTER_DATA="${PRINTER_DATA:-$HOME/printer_data}"
COMPONENTS_DIR="$MOONRAKER_DIR/moonraker/components"
CONFIG_DIR="$PRINTER_DATA/config"
MOONRAKER_CONF="$CONFIG_DIR/moonraker.conf"
PRINTER_CFG="$CONFIG_DIR/printer.cfg"

if [ ! -d "$COMPONENTS_DIR" ]; then
    echo "Moonraker components folder not found: $COMPONENTS_DIR" >&2
    echo "Set MOONRAKER_DIR to your Moonraker checkout." >&2
    exit 1
fi
if [ ! -d "$CONFIG_DIR" ]; then
    echo "Config folder not found: $CONFIG_DIR (set PRINTER_DATA)" >&2
    exit 1
fi

echo "Linking Moonraker component..."
ln -sf "$SRC_DIR/moonraker/print_scheduler.py" "$COMPONENTS_DIR/print_scheduler.py"

# Keep Moonraker's repo clean so its own updates are not flagged as dirty.
EXCLUDE="$MOONRAKER_DIR/.git/info/exclude"
if [ -d "$MOONRAKER_DIR/.git" ] && ! grep -qxF "moonraker/components/print_scheduler.py" "$EXCLUDE" 2>/dev/null; then
    echo "moonraker/components/print_scheduler.py" >> "$EXCLUDE"
fi

echo "Linking Klipper macros..."
ln -sf "$SRC_DIR/klipper/print_scheduler.cfg" "$CONFIG_DIR/print_scheduler.cfg"

if [ -f "$MOONRAKER_CONF" ] && ! grep -q "^\[print_scheduler\]" "$MOONRAKER_CONF"; then
    echo "Adding [print_scheduler] and update manager entry to moonraker.conf..."
    cat >> "$MOONRAKER_CONF" <<EOF

[print_scheduler]
# Minutes after the scheduled time during which the print may still start
# (e.g. if the printer was busy). After that the job is marked "missed".
start_window: 15

[update_manager print_scheduler]
type: git_repo
path: $SRC_DIR
origin: https://github.com/AdamBarnas/print_scheduler_klipper.git
primary_branch: main
managed_services: moonraker klipper
EOF
fi

echo
if [ -f "$PRINTER_CFG" ] && grep -q "^\[include print_scheduler.cfg\]" "$PRINTER_CFG"; then
    echo "printer.cfg already includes print_scheduler.cfg"
else
    echo "Add this line near the top of printer.cfg (above any SAVE_CONFIG block):"
    echo
    echo "    [include print_scheduler.cfg]"
fi
echo
echo "Then restart Moonraker and Klipper:"
echo "    sudo systemctl restart moonraker klipper"
