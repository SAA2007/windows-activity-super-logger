#!/usr/bin/env bash
set -euo pipefail

# Super Logger v11 (Linux) — Clean Uninstaller

INSTALL_BASE="${XDG_DATA_HOME:-$HOME/.local/share}/super-logger-v11"
PURGE=0
DRY_RUN=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --purge) PURGE=1; shift ;;
        --install-dir) INSTALL_BASE="${2:-}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

echo "Uninstalling Super Logger v11 (Linux)..."
if [[ $DRY_RUN -eq 1 ]]; then
    echo "DRY_RUN=OK (would stop/remove systemd services, autostart & purge=$PURGE at $INSTALL_BASE)"
    exit 0
fi

# Stop & remove user systemd service
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now super-logger-v11-agent.service 2>/dev/null || true
    rm -f "$HOME/.config/systemd/user/super-logger-v11-agent.service"
    systemctl --user daemon-reload 2>/dev/null || true

    # Stop & remove optional system root service
    if [[ "$(id -u)" -eq 0 ]]; then
        systemctl disable --now super-logger-v11.service 2>/dev/null || true
        rm -f /etc/systemd/system/super-logger-v11.service
        systemctl daemon-reload 2>/dev/null || true
    fi
fi

# Remove XDG autostart fallback
rm -f "$HOME/.config/autostart/super-logger-v11.desktop"

# Stop any remaining supervisor/agent processes for v11-linux
pkill -f "v11-linux/supervisor.py" 2>/dev/null || true
pkill -f "v11-linux/main.py" 2>/dev/null || true

if [[ $PURGE -eq 1 ]]; then
    if [[ -d "$INSTALL_BASE" ]]; then
        rm -rf "$INSTALL_BASE"
        echo "Removed $INSTALL_BASE"
    fi
fi

echo "Super Logger v11 (Linux) uninstall complete."
