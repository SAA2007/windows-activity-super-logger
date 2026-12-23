# Super Logger v11 — Linux Managed Agent (`v11-linux/`)

Ubuntu-first, reliability-focused Linux agent built in a **separate folder** so the Windows mainline (`v11/`) stays completely untouched.

## Security & Role Model
- **Client-Only (NO Hub / NO Local UI):** Linux nodes strictly enforce `role = "managed_agent"` and `expose_local_ui = false`. No web dashboard, login screen, or fleet hub routes exist, and the loopback IPC listens **only on `127.0.0.1`** for local supervisor health checks.
- **Owner-Only Control:** Clients hold only the Hub's **`Ed25519` public key** and enrollment token. Any `owner_private_key_b64` is stripped automatically. Only your Owner Hub laptop can view data or issue signed remote commands (`bash`, OTA, power, KVM).
- **Same Protocol:** Connects outbound over TLS 1.3 `WSS` directly into your existing Windows `v11/` Owner Hub using the exact same `sl11-join://...` token.

## Easy 1-Line Ubuntu Install (No Root Needed by Default!)

### Option A — No Root (Recommended for Personal Ubuntu Desktop)
Installs into `~/.local/share/super-logger-v11/` and runs via **`systemd --user`**:
```bash
curl -fsSL https://raw.githubusercontent.com/SAA2007/windows-activity-super-logger/main/v11-linux/scripts/install.sh | bash -s -- --join "sl11-join://PASTE_TOKEN_HERE"
```

### Option B — Optional Root / Boot-Level Service (Ubuntu Server / Pre-Login / Root Shell)
Only needed if you want boot-before-login monitoring, automatic `apt` package installation, or root-level remote `bash` commands:
```bash
curl -fsSL https://raw.githubusercontent.com/SAA2007/windows-activity-super-logger/main/v11-linux/scripts/install.sh | sudo bash -s -- --join "sl11-join://PASTE_TOKEN_HERE" --system
```

### Clean Uninstall (1 Command)
```bash
bash ~/.local/share/super-logger-v11/repo/v11-linux/scripts/uninstall.sh --purge
```

## Reliability & Atomic OTA Updates
- **`supervisor.py` is 100% Python stdlib** (zero third-party `.so` dependencies).
- **8-Stage Atomic Git OTA** (`v11-linux/requirements.txt` SHA-256 sync, config backup keeping newest 5, graceful WAL checkpoint stop, `os.killpg` timeout kills, 30s health-check verification, and **automatic rollback** to the previous working commit on any failure).
- **Crash Backoff:** Exponential respawn backoff (`2s → 4s → 8s → 16s → 30s`) prevents CPU/log storms.
- **Zero-Lag Defaults:** Runs at `nice +10`, caches `nvidia-smi` for 60s (with AMD/Intel `/sys/class/drm` fallback), and uses pure-Pillow `dHash` deduplication.

## Ubuntu Display Server Notes
- **X11:** Full support out of the box (`mss`, `xdotool`, `xprintidle`, `pynput`, `tesseract-ocr`).
- **Wayland (Ubuntu default GNOME / Sway / Hyprland):** Graceful fallbacks for screenshots (`grim` / `gnome-screenshot` / `spectacle`), active window (`hyprctl` / `swaymsg`), idle (`org.gnome.Mutter.IdleMonitor`), and lock state (`loginctl LockedHint`). Global Wayland keylogging/KVM requires optional `evdev` + `input` group / `ydotool` (explicit consent).
- **Headless Ubuntu Server:** Pass `--no-capture` for zero-GUI fleet monitoring, `bash` shell, vitals, and Git OTA.
