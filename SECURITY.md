# Security & Ethical Use Policy

## ⚠️ Critical Ethical Warning

**This software is designed strictly for:**

1. **Self-Monitoring**: Tracking your own productivity and habits.
2. **Consensual Parental Supervision**: Monitoring minors with legal authority and (where appropriate) their knowledge.
3. **Research**: Analysis of usage patterns in controlled, consenting environments.

**PROHIBITED USES:**

- Spyware or covert surveillance of adults.
- Monitoring employees without written consent and legal compliance.
- Deployment on systems you do not own or have explicit authorization to administer.

**Consent is not optional. It is a legal and ethical requirement.**

## 🔒 Data Privacy & Encryption

> [!NOTE]
> Starting in **v10**, storage encryption is **configurable**:
> - **Default Mode (`encryption_enabled: false`)**: Stores screenshots as `.png` files and activity metadata in a local `logger.db` SQLite database with FTS5 full-text indexing for fast search and MP4 replay export.
> - **Encrypted Mode (`encryption_enabled: true`)**: Encrypts screenshots (`.enc`) and sensitive database fields at rest using **AES-256-CBC** (with PBKDF2-derived or persisted 256-bit keys).

**Recommendation**: Even when app-level encryption is enabled, use Full Disk Encryption (e.g., BitLocker, VeraCrypt) on the host machine and restrict physical/network access to the storage directory.

## 🛡️ Vulnerability Reporting

This project is open-source and maintained by the community.
If you discover a security vulnerability (e.g., remote code execution in the WebUI, privilege escalation), please report it responsibly:

1. Do **NOT** open a public GitHub issue.
2. Email the maintainers directly or create a draft security advisory.
3. Allow 90 days for a fix before public disclosure.

## Disclaimer of Liability

This software is provided "as is" under the Apache 2.0 License. The authors/maintainers assume **NO LIABILITY** for misuse, legal violations, or damages arising from the deployment of this tool. You are solely responsible for ensuring your usage complies with all applicable local, state, and federal laws.
