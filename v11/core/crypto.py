"""SL11 AES-256-GCM authenticated encryption with key rotation & FTS5 blind indexing.

Format:
  - SL11 binary: b"SL11" (4B) + key_id (4B ASCII hex) + nonce (12B) + tag (16B) + ciphertext
  - SL11 string: "enc11:" + base64(SL11 binary)
  - Backward compatible reader for v10 SL10 AES-256-CBC files/strings ("enc:")
    and plaintext PNG/WebP passthrough.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
from typing import Dict, Optional

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import unpad

logger = logging.getLogger(__name__)

SL11_MAGIC = b"SL11"
SL10_MAGIC = b"SL10"
STR_PREFIX_V11 = "enc11:"
STR_PREFIX_V10 = "enc:"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
NONCE_SIZE = 12
TAG_SIZE = 16
PBKDF2_ITERS = 600_000
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _compute_key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:4]


def _is_plaintext_image(payload: bytes) -> bool:
    if payload.startswith(PNG_MAGIC):
        return True
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return True
    return False


class EncryptionManager:
    """AES-256-GCM vault with persistent key ring rotation and legacy SL10 read support."""

    def __init__(self, config):
        self.config = config
        self.key: bytes = b""
        self.active_key_id: str = ""
        self._key_ring: Dict[str, bytes] = {}
        self.refresh_key()

    def refresh_key(self) -> None:
        """Load or derive active 256-bit key and retain prior key IDs in key_ring."""
        ring_cfg: Dict[str, str] = self.config.get("encryption.key_ring", {}) or {}
        loaded_ring: Dict[str, bytes] = {}
        for kid, b64_val in ring_cfg.items():
            try:
                raw = base64.b64decode(b64_val)
                if len(raw) in (16, 24, 32):
                    loaded_ring[str(kid)[:4]] = raw
            except Exception:
                continue

        # Import legacy v10 key if present in flat config
        legacy_key_b64 = (self.config.get("encryption_key") or "").strip()
        if legacy_key_b64:
            try:
                raw_legacy = base64.b64decode(legacy_key_b64)
                if len(raw_legacy) in (16, 24, 32):
                    loaded_ring.setdefault(_compute_key_id(raw_legacy), raw_legacy)
            except Exception:
                pass

        password = (self.config.get("encryption.password") or "").strip()
        salt_b64 = (self.config.get("encryption.salt") or "").strip()

        if password:
            salt = b""
            if salt_b64:
                try:
                    salt = base64.b64decode(salt_b64)
                except Exception:
                    salt = b""
            if len(salt) != 16:
                salt = get_random_bytes(16)
                salt_b64 = base64.b64encode(salt).decode("ascii")
                self.config.set("encryption.salt", salt_b64)
            derived = PBKDF2(
                password.encode("utf-8"),
                salt,
                dkLen=32,
                count=PBKDF2_ITERS,
                hmac_hash_module=SHA256,
            )
            kid = _compute_key_id(derived)
            loaded_ring[kid] = derived
            self.key = derived
            self.active_key_id = kid
        else:
            active_id = (self.config.get("encryption.active_key_id") or "").strip()[:4]
            if active_id and active_id in loaded_ring:
                self.key = loaded_ring[active_id]
                self.active_key_id = active_id
            elif loaded_ring:
                first_kid = next(iter(loaded_ring))
                self.key = loaded_ring[first_kid]
                self.active_key_id = first_kid
            else:
                fresh_key = get_random_bytes(32)
                kid = _compute_key_id(fresh_key)
                loaded_ring[kid] = fresh_key
                self.key = fresh_key
                self.active_key_id = kid
                logger.info("Generated and persisted new SL11 AES-256-GCM key (kid=%s).", kid)

        self._key_ring = loaded_ring
        serialized_ring = {
            kid: base64.b64encode(k).decode("ascii") for kid, k in loaded_ring.items()
        }
        self.config.update(
            {
                "encryption": {
                    "active_key_id": self.active_key_id,
                    "key_ring": serialized_ring,
                }
            }
        )

    def rotate_password(self, new_password: str) -> str:
        """Rotate active encryption password while keeping prior keys for decryption."""
        new_salt = get_random_bytes(16)
        self.config.update(
            {
                "encryption": {
                    "password": new_password,
                    "salt": base64.b64encode(new_salt).decode("ascii"),
                }
            }
        )
        self.refresh_key()
        return self.active_key_id

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("encryption.enabled", False))

    def encrypt_bytes(self, data: bytes, aad: bytes = b"") -> bytes:
        nonce = get_random_bytes(NONCE_SIZE)
        cipher = AES.new(self.key, AES.MODE_GCM, nonce=nonce)
        if aad:
            cipher.update(aad)
        ciphertext, tag = cipher.encrypt_and_digest(data)
        kid_bytes = self.active_key_id.encode("ascii").ljust(4, b"0")[:4]
        return SL11_MAGIC + kid_bytes + nonce + tag + ciphertext

    def decrypt_bytes(self, payload: bytes, aad: bytes = b"") -> bytes:
        if not payload:
            return b""
        if _is_plaintext_image(payload):
            return payload

        if payload.startswith(SL11_MAGIC):
            header_len = 4 + 4 + NONCE_SIZE + TAG_SIZE
            if len(payload) < header_len:
                raise ValueError("Truncated SL11 payload")
            kid = payload[4:8].decode("ascii", errors="ignore")
            nonce = payload[8 : 8 + NONCE_SIZE]
            tag = payload[8 + NONCE_SIZE : header_len]
            ciphertext = payload[header_len:]
            key = self._key_ring.get(kid, self.key)
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
            if aad:
                cipher.update(aad)
            return cipher.decrypt_and_verify(ciphertext, tag)

        if payload.startswith(SL10_MAGIC):
            iv = payload[4 : 4 + AES.block_size]
            ciphertext = payload[4 + AES.block_size :]
            last_err: Optional[Exception] = None
            for candidate_key in [self.key] + [
                k for kid, k in self._key_ring.items() if kid != self.active_key_id
            ]:
                try:
                    cipher = AES.new(candidate_key, AES.MODE_CBC, iv)
                    return unpad(cipher.decrypt(ciphertext), AES.block_size)
                except Exception as exc:
                    last_err = exc
            if last_err:
                raise last_err

        raise ValueError("Unrecognized or unsupported encrypted payload format")

    def encrypt_string(self, text: str, aad: bytes = b"") -> str:
        if not text:
            return ""
        if not self.enabled:
            return text
        enc = self.encrypt_bytes(text.encode("utf-8"), aad=aad)
        return STR_PREFIX_V11 + base64.b64encode(enc).decode("ascii")

    def decrypt_string(self, value: str, aad: bytes = b"") -> str:
        if not value:
            return ""
        if value.startswith(STR_PREFIX_V11):
            b64_part = value[len(STR_PREFIX_V11) :]
            try:
                raw = base64.b64decode(b64_part)
                return self.decrypt_bytes(raw, aad=aad).decode("utf-8")
            except Exception:
                return "(Decryption Failed)"
        if value.startswith(STR_PREFIX_V10):
            b64_part = value[len(STR_PREFIX_V10) :]
            try:
                raw = base64.b64decode(b64_part)
                return self.decrypt_bytes(raw).decode("utf-8")
            except Exception:
                return "(Decryption Failed)"
        return value

    def blind_index_tokens(self, text: str) -> str:
        """Convert plaintext into deterministic HMAC blind tokens for encrypted FTS5."""
        if not text:
            return ""
        subkey = hmac.new(self.key, b"sl11-fts-blind", hashlib.sha256).digest()
        seen = set()
        out = []
        for tok in _TOKEN_RE.findall(text.lower()):
            if len(tok) < 2:
                continue
            digest = hmac.new(subkey, tok.encode("utf-8"), hashlib.sha256).hexdigest()[:12]
            btok = f"bi_{digest}"
            if btok not in seen:
                seen.add(btok)
                out.append(btok)
        return " ".join(out)
