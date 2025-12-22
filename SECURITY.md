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
>
> [!WARNING]
> This application currently stores data in **PLAINTEXT** or standard **SQLite** databases.

- **Screenshots**: Stored as standard image files on the local disk.
- **Keylogs/Mouse Data**: Stored in a local `logger.db` SQLite database.
- **Encryption**: **NOT IMPLEMENTED**. Anyone with physical access to the machine can read these logs.

**Recommendation**: Use Full Disk Encryption (e.g., BitLocker, Veracrypt) on the host machine to protect the stored data generally.

## 🛡️ Vulnerability Reporting

This project is open-source and maintained by the community.
If you discover a security vulnerability (e.g., remote code execution in the WebUI, privilege escalation), please report it responsibly:

1. Do **NOT** open a public GitHub issue.
2. Email the maintainers directly (insert contact if available) or create a draft security advisory.
3. Allow 90 days for a fix before public disclosure.

## Disclaimer of Liability

This software is provided "as is" under the Apache 2.0 License. The authors/maintainers assume **NO LIABILITY** for misuse, legal violations, or damages arising from the deployment of this tool. You are solely responsible for ensuring your usage complies with all applicable local, state, and federal laws.
