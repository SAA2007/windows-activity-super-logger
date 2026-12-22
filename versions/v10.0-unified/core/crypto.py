import base64
import logging
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import pad, unpad

logger = logging.getLogger(__name__)

MAGIC_HEADER = b"SL10"
STR_PREFIX = "enc:"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class EncryptionManager:
    """
    Handles AES-256-CBC encryption for screenshots and database strings.
    Fixes v9's ephemeral key bug by immediately persisting any generated key/salt to config.json,
    and supports seamless reading of both encrypted and plaintext records.
    """

    def __init__(self, config):
        self.config = config
        self.key: bytes = b""
        self.refresh_key()

    def refresh_key(self) -> None:
        """Initializes or refreshes the 32-byte AES-256 key from password or persisted key."""
        password = (self.config.get("encryption_password") or "").strip()
        if password:
            salt_b64 = (self.config.get("encryption_salt") or "").strip()
            salt = b""
            if salt_b64:
                try:
                    salt = base64.b64decode(salt_b64)
                except Exception:
                    salt = b""
            if len(salt) != 16:
                salt = get_random_bytes(16)
                self.config.set("encryption_salt", base64.b64encode(salt).decode("utf-8"))
            self.key = PBKDF2(password.encode("utf-8"), salt, dkLen=32, count=100_000, hmac_hash_module=SHA256)
            return

        key_b64 = (self.config.get("encryption_key") or "").strip()
        if key_b64:
            try:
                decoded = base64.b64decode(key_b64)
                if len(decoded) in (16, 24, 32):
                    self.key = decoded
                    return
            except Exception as e:
                logger.warning(f"Invalid encryption_key in config ({e}); generating a new persisted 256-bit key.")

        # Generate and immediately persist to config.json so it is NEVER lost on restart
        raw_key = get_random_bytes(32)
        new_key_b64 = base64.b64encode(raw_key).decode("utf-8")
        self.config.set("encryption_key", new_key_b64)
        self.key = raw_key
        logger.info("Generated and saved new AES-256 encryption key to config.json.")

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("encryption_enabled", False))

    def encrypt_bytes(self, data: bytes) -> bytes:
        iv = get_random_bytes(AES.block_size)
        cipher = AES.new(self.key, AES.MODE_CBC, iv)
        ciphertext = cipher.encrypt(pad(data, AES.block_size))
        return MAGIC_HEADER + iv + ciphertext

    def decrypt_bytes(self, payload: bytes) -> bytes:
        if not payload:
            return b""
        # Plaintext PNG passthrough
        if payload.startswith(PNG_MAGIC):
            return payload
        # v10 header format: b"SL10" + 16-byte IV + ciphertext
        if payload.startswith(MAGIC_HEADER):
            iv = payload[4 : 4 + AES.block_size]
            ciphertext = payload[4 + AES.block_size :]
            cipher = AES.new(self.key, AES.MODE_CBC, iv)
            return unpad(cipher.decrypt(ciphertext), AES.block_size)
        # Legacy v9 format fallback: 16-byte IV + ciphertext
        if len(payload) > AES.block_size:
            iv = payload[: AES.block_size]
            ciphertext = payload[AES.block_size :]
            cipher = AES.new(self.key, AES.MODE_CBC, iv)
            return unpad(cipher.decrypt(ciphertext), AES.block_size)
        return payload

    def encrypt_string(self, text: str) -> str:
        if not text:
            return ""
        if not self.enabled:
            return text
        enc = self.encrypt_bytes(text.encode("utf-8"))
        return STR_PREFIX + base64.b64encode(enc).decode("utf-8")

    def decrypt_string(self, value: str) -> str:
        if not value:
            return ""
        if not value.startswith(STR_PREFIX):
            return value
        b64_part = value[len(STR_PREFIX) :]
        try:
            raw = base64.b64decode(b64_part)
            return self.decrypt_bytes(raw).decode("utf-8")
        except Exception:
            return "(Decryption Failed)"
