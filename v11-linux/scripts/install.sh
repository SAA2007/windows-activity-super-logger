#!/usr/bin/env bash
set -euo pipefail

# Super Logger v11 (Linux / Ubuntu) — Easy One-Command Installer
# Root is OPTIONAL:
#   - Default (no sudo): installs to ~/.local/share/super-logger-v11 & enables systemd --user service.
#   - Optional --system (with sudo): installs boot-level root systemd service (pre-login + root shell).
#
# Usage:
#   bash install.sh --join "sl11-join://..."
#   bash install.sh --join "sl11-join://..." --node-name "ubuntu-laptop"
#   sudo bash install.sh --join "sl11-join://..." --system

REPO_URL="${SL11_REPO_URL:-https://github.com/SAA2007/windows-activity-super-logger.git}"
INSTALL_BASE="${XDG_DATA_HOME:-$HOME/.local/share}/super-logger-v11"
JOIN_TOKEN=""
NODE_NAME="$(hostname 2>/dev/null || echo ubuntu-node)"
SYSTEM_MODE=0
NO_CAPTURE=0
ENABLE_INPUT=1
DRY_RUN=0
INSTALL_DEPS=1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --join) JOIN_TOKEN="${2:-}"; shift 2 ;;
        --node-name) NODE_NAME="${2:-}"; shift 2 ;;
        --install-dir) INSTALL_BASE="${2:-}"; shift 2 ;;
        --system) SYSTEM_MODE=1; shift ;;
        --no-capture) NO_CAPTURE=1; shift ;;
        --disable-input) ENABLE_INPUT=0; shift ;;
        --no-apt) INSTALL_DEPS=0; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help)
            echo "Usage: install.sh [--join sl11-join://...] [--node-name NAME] [--system] [--no-capture] [--disable-input] [--dry-run]"
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

REPO_DIR="$INSTALL_BASE/repo"
APP_DIR="$REPO_DIR/v11-linux"
VENV_DIR="$INSTALL_BASE/venv"

echo "=== Super Logger v11 Linux Installer (Ubuntu-First) ==="
echo "NODE_NAME=$NODE_NAME"
echo "INSTALL_BASE=$INSTALL_BASE"
echo "MODE=$([[ $SYSTEM_MODE -eq 1 ]] && echo 'system-root' || echo 'user-no-root')"
echo "ROLE=managed_agent (NO local hub/UI exposed)"
echo "CAPTURE=$([[ $NO_CAPTURE -eq 1 ]] && echo 'off' || echo 'on')"
echo "INPUT_TELEMETRY=$([[ $ENABLE_INPUT -eq 1 ]] && echo 'on' || echo 'off')"
echo "JOIN_TOKEN_SET=$([[ -n "$JOIN_TOKEN" ]] && echo 'yes' || echo 'no')"

if [[ $DRY_RUN -eq 1 ]]; then
    echo "DRY_RUN=OK (no system changes made)"
    exit 0
fi

# 1. Optional OS helper packages (only auto-installs if already root or passwordless sudo exists)
if [[ $INSTALL_DEPS -eq 1 ]] && command -v apt-get >/dev/null 2>&1; then
    PKGS=(python3 python3-venv python3-pip git tesseract-ocr)
    if [[ $NO_CAPTURE -eq 0 ]]; then
        PKGS+=(xdotool xprintidle x11-utils)
    fi
    if [[ "$(id -u)" -eq 0 ]]; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq || true
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${PKGS[@]}" || true
    elif command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
        sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq || true
        sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${PKGS[@]}" || true
    else
        echo "INFO: Skipping apt package install (no sudo). Missing optional tools (tesseract-ocr/xdotool/xprintidle) can be installed later with: sudo apt install ${PKGS[*]}"
    fi
fi

# 2. Verify Python 3.10+ & git
command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 is required (sudo apt install python3 python3-venv)" >&2; exit 1; }
command -v git >/dev/null 2>&1 || { echo "ERROR: git is required (sudo apt install git)" >&2; exit 1; }

# 3. Clone or update repo (enables atomic Git OTA updates + 30s rollback)
mkdir -p "$INSTALL_BASE"
SCRIPT_PARENT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd || true)"
if [[ -d "$REPO_DIR/.git" ]]; then
    echo "Updating existing repo in $REPO_DIR..."
    git -C "$REPO_DIR" fetch --all --tags --prune || true
    git -C "$REPO_DIR" pull --ff-only || true
elif [[ -n "$SCRIPT_PARENT" && -d "$SCRIPT_PARENT/../.git" ]]; then
    echo "Using local git checkout..."
    REPO_DIR="$(cd "$SCRIPT_PARENT/.." && pwd)"
    APP_DIR="$REPO_DIR/v11-linux"
else
    echo "Cloning $REPO_URL into $REPO_DIR..."
    git clone "$REPO_URL" "$REPO_DIR"
fi

# 4. Isolated Python virtual environment
if [[ ! -d "$VENV_DIR" ]]; then
    python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python" -m pip install --upgrade pip -q
"$VENV_DIR/bin/python" -m pip install -r "$APP_DIR/requirements.txt" --disable-pip-version-check --no-input -q

# 5. Write locked-down client-only config.json (chmod 600, zero owner private key)
"$VENV_DIR/bin/python" - "$APP_DIR" "$NODE_NAME" "$JOIN_TOKEN" "$ENABLE_INPUT" <<'PYEOF'
import sys
from pathlib import Path

app_dir = Path(sys.argv[1]).resolve()
node_name = sys.argv[2].strip()
join_token = sys.argv[3].strip()
enable_input = sys.argv[4] == "1"

sys.path.insert(0, str(app_dir))
from core.config import ConfigManager
from core.security import parse_join_token

cfg = ConfigManager(app_dir / "config.json")
updates = {
    "node": {
        "role": "managed_agent",
        "node_name": node_name,
        "expose_local_ui": False,
        "base_folder": str(app_dir / "data"),
    },
    "network": {
        "listen_host": "127.0.0.1",
        "lan_discovery_enabled": False,
    },
    "telemetry": {
        "log_keys": enable_input,
        "log_mouse": enable_input,
    },
    "ocr": {
        "preferred_engine": "tesseract",
    },
}
if join_token:
    parsed = parse_join_token(join_token)
    if parsed.get("hub_wss_url"):
        updates["network"]["hub_wss_urls"] = [parsed["hub_wss_url"]]
    if parsed.get("locator_url"):
        updates["network"]["locator_url"] = parsed["locator_url"]
    if parsed.get("locator_read_token"):
        updates["network"]["locator_read_token"] = parsed["locator_read_token"]
    updates["auth"] = {
        "enrollment_token": parsed["enrollment_token"],
        "owner_public_key_b64": parsed["owner_public_key_b64"],
        "owner_private_key_b64": "",
    }
cfg.update(updates)
print(f"CONFIG_OK={app_dir / 'config.json'}")
PYEOF

# 6. Persistence: systemd (system root OR user no-root) with XDG autostart fallback
if [[ $SYSTEM_MODE -eq 1 ]]; then
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "ERROR: --system requires sudo/root. Re-run with sudo, or omit --system for no-root user install." >&2
        exit 1
    fi
    UNIT_PATH="/etc/systemd/system/super-logger-v11.service"
    sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__PYTHON_BIN__|$VENV_DIR/bin/python|g" \
        "$APP_DIR/systemd/super-logger-v11.service" > "$UNIT_PATH"
    systemctl daemon-reload
    systemctl enable --now super-logger-v11.service
    echo "Installed & started root systemd service: super-logger-v11.service"
elif command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
    USER_UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$USER_UNIT_DIR"
    cat > "$USER_UNIT_DIR/super-logger-v11-agent.service" <<EOF
[Unit]
Description=Super Logger v11 Linux Managed Agent (No Root)
After=graphical-session.target network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
ExecStart=$VENV_DIR/bin/python $APP_DIR/supervisor.py
Restart=always
RestartSec=5
Nice=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now super-logger-v11-agent.service
    echo "Installed & started user systemd service: super-logger-v11-agent.service (NO ROOT USED)"
else
    AUTOSTART_DIR="$HOME/.config/autostart"
    mkdir -p "$AUTOSTART_DIR"
    cat > "$AUTOSTART_DIR/super-logger-v11.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Super Logger v11 Agent
Exec=$VENV_DIR/bin/python $APP_DIR/supervisor.py
Hidden=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
EOF
    nohup "$VENV_DIR/bin/python" "$APP_DIR/supervisor.py" >/dev/null 2>&1 &
    echo "Installed XDG autostart fallback & launched background supervisor."
fi

echo ""
echo "=== Super Logger v11 Linux Install Complete ==="
echo "  Uninstall : bash $APP_DIR/scripts/uninstall.sh --purge"
echo "  Logs      : $APP_DIR/logs/agent.log | $APP_DIR/logs/supervisor.log"
