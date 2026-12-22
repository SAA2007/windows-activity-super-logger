# Security & Ethical Use Policy

## ⚠️ Critical Ethical Warning

**This software is designed strictly for:**

1. **Self-Monitoring**: Tracking your own productivity and habits across personal devices.
2. **Consensual Parental Supervision**: Monitoring minors with legal authority and (where appropriate) their knowledge.
3. **Research**: Analysis of usage patterns in controlled, consenting environments.

**PROHIBITED USES:**

- Spyware or covert surveillance of adults.
- Monitoring employees or friends without explicit informed consent and legal compliance.
- Deployment on systems you do not own or have explicit authorization to administer.

**Consent is not optional. It is a legal and ethical requirement.**

---

## 🔒 Security Model in `v11.1`

- **Asymmetric Fleet Control (`Ed25519`)**: Only the **Owner Hub** holds the `Ed25519` private signing key. Managed agents verify signatures, target node IDs, timestamps, and replay nonces, rejecting forged or unsigned privileged commands (`403`).
- **Owner Authentication**: Master Password (`PBKDF2-HMAC-SHA256`), optional RFC 6238 `TOTP` 2FA, login rate limiting, `HttpOnly` / `SameSite=Strict` cookies, and 15-minute **Step-Up** elevation for shell/KVM/OTA actions.
- **Data at Rest (`SL11` `AES-256-GCM`)**:
  - **Default Mode (`encryption.enabled: false`)**: Stores screenshots as **WebP** (`q=80` + `320px` thumbnails) and metadata in local SQLite **WAL + `FTS5`** for sub-10ms search.
  - **Encrypted Mode (`encryption.enabled: true`)**: Encrypts screenshots (`.sl11`) and sensitive DB fields with authenticated `AES-256-GCM` (`AAD`) plus `HMAC` blind-index search tokens (with backward-compatible `SL10` CBC read fallback).
- **Transparent Execution & 1-Click Uninstall**:
  - Headless background mode hides the console/taskbar window only; the process remains visibly listed as `SuperLogger_v11.exe` (or `pythonw.exe`) in Task Manager, `SuperLoggerV11Desktop` in Task Scheduler, and (when installed as Admin) `SuperLoggerV11Svc` in Windows Services.
  - Re-open `SuperLogger_v11.exe` and click **`UNINSTALL / STOP`** (or run `SuperLogger_v11.exe --uninstall --purge` / `v11\scripts\uninstall.ps1 -PurgeData`) to remove all tasks, services, and local data.
  - Keyboard & mouse input telemetry is **unchecked by default** when joining a fleet via the 1-Click Quick Setup wizard so device users explicitly opt in.

**Recommendation**: Pair with Full Disk Encryption (BitLocker/VeraCrypt) and restrict access to `config.json` and `secrets/`.

## 🛡️ Vulnerability Reporting

If you discover a security vulnerability, do **NOT** open a public issue. Open a private GitHub Security Advisory on the repository and allow 90 days for remediation.

## Disclaimer of Liability

Provided "as is" under the Apache 2.0 License. Maintainers assume **NO LIABILITY** for misuse, legal violations, or damages arising from deployment.
