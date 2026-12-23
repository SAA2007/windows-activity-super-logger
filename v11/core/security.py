"""Asymmetric Ed25519 command signing, PBKDF2 owner auth, TOTP 2FA, and join tokens."""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

PASSWORD_ITERATIONS = 600_000
JOIN_PREFIX = "sl11-join://"


# ---------------------------------------------------------------------------
# Ed25519 Owner <-> Managed Agent Asymmetric Signing
# ---------------------------------------------------------------------------
def generate_ed25519_keypair() -> Tuple[str, str]:
    """Generate an Ed25519 keypair encoded as Base64 DER strings (priv_b64, pub_b64)."""
    key = ECC.generate(curve="Ed25519")
    priv_der = key.export_key(format="DER")
    pub_der = key.public_key().export_key(format="DER")
    return (
        base64.b64encode(priv_der).decode("ascii"),
        base64.b64encode(pub_der).decode("ascii"),
    )


def _canonical_envelope_bytes(
    node_id: str, action: str, timestamp: float, nonce: str, body: bytes
) -> bytes:
    body_hash = hashlib.sha256(body or b"").hexdigest()
    return f"{node_id}|{action}|{timestamp:.3f}|{nonce}|{body_hash}".encode("utf-8")


def sign_owner_command(
    owner_priv_b64: str,
    node_id: str,
    action: str,
    body: bytes = b"",
    ts: Optional[float] = None,
    nonce: Optional[str] = None,
) -> Dict[str, Any]:
    """Sign a privileged command envelope with the Owner Ed25519 private key."""
    timestamp = float(ts if ts is not None else time.time())
    cmd_nonce = nonce or secrets.token_hex(16)
    priv_key = ECC.import_key(base64.b64decode(owner_priv_b64))
    signer = eddsa.new(priv_key, "rfc8032")
    msg = _canonical_envelope_bytes(node_id, action, timestamp, cmd_nonce, body)
    sig = signer.sign(msg)
    return {
        "node_id": node_id,
        "action": action,
        "timestamp": round(timestamp, 3),
        "nonce": cmd_nonce,
        "body_sha256": hashlib.sha256(body or b"").hexdigest(),
        "signature": base64.b64encode(sig).decode("ascii"),
    }


class CommandVerifier:
    """Verifies Ed25519-signed Owner commands with skew & replay-nonce protection."""

    def __init__(
        self,
        owner_pub_b64: str,
        max_skew_sec: int = 90,
        cache_size: int = 4096,
    ):
        self.owner_pub_b64 = owner_pub_b64
        self.max_skew_sec = max_skew_sec
        self.cache_size = cache_size
        self._lock = threading.Lock()
        self._seen_nonces: set[str] = set()
        self._nonce_order: Deque[str] = collections.deque()
        self._pub_key = (
            ECC.import_key(base64.b64decode(owner_pub_b64)) if owner_pub_b64 else None
        )

    def verify(
        self,
        envelope: Dict[str, Any],
        expected_node_id: str,
        body: bytes = b"",
        now_ts: Optional[float] = None,
    ) -> Tuple[bool, str]:
        if self._pub_key is None:
            return False, "Owner public key not configured"

        try:
            node_id = str(envelope["node_id"])
            action = str(envelope["action"])
            ts = float(envelope["timestamp"])
            nonce = str(envelope["nonce"])
            sig_b64 = str(envelope["signature"])
        except (KeyError, TypeError, ValueError):
            return False, "Malformed signature envelope"

        if not nonce or len(nonce) < 8:
            return False, "Invalid nonce"

        if node_id not in (expected_node_id, "*"):
            return False, f"Node mismatch: envelope={node_id}, expected={expected_node_id}"

        now = float(now_ts if now_ts is not None else time.time())
        if abs(now - ts) > self.max_skew_sec:
            return False, "Command timestamp expired or clock skew too large"

        expected_hash = hashlib.sha256(body or b"").hexdigest()
        if "body_sha256" in envelope and not hmac.compare_digest(
            str(envelope["body_sha256"]), expected_hash
        ):
            return False, "Payload hash mismatch"

        try:
            sig = base64.b64decode(sig_b64)
            msg = _canonical_envelope_bytes(node_id, action, ts, nonce, body)
            eddsa.new(self._pub_key, "rfc8032").verify(msg, sig)
        except Exception:
            return False, "Invalid Ed25519 signature"

        with self._lock:
            if nonce in self._seen_nonces:
                return False, "Replayed nonce rejected"
            self._seen_nonces.add(nonce)
            self._nonce_order.append(nonce)
            while len(self._nonce_order) > self.cache_size:
                oldest = self._nonce_order.popleft()
                self._seen_nonces.discard(oldest)

        return True, "ok"


# ---------------------------------------------------------------------------
# Owner Master Password Hashing (PBKDF2-HMAC-SHA256)
# ---------------------------------------------------------------------------
def hash_password(password: str, salt_b64: str = "") -> Tuple[str, str]:
    """Return (hash_b64, salt_b64) using PBKDF2-HMAC-SHA256 (600k iterations)."""
    if salt_b64:
        salt = base64.b64decode(salt_b64)
    else:
        salt = secrets.token_bytes(16)
        salt_b64 = base64.b64encode(salt).decode("ascii")
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_ITERATIONS,
        dklen=32,
    )
    return base64.b64encode(dk).decode("ascii"), salt_b64


def verify_password(password: str, hash_b64: str, salt_b64: str) -> bool:
    if not password or not hash_b64 or not salt_b64:
        return False
    try:
        computed, _ = hash_password(password, salt_b64=salt_b64)
        return hmac.compare_digest(computed, hash_b64)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# RFC 6238 TOTP 2FA (Zero External Dependency)
# ---------------------------------------------------------------------------
def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, for_time: Optional[float] = None, step: int = 30) -> str:
    padded = secret_b32.strip().upper()
    padded += "=" * ((8 - len(padded) % 8) % 8)
    key = base64.b32decode(padded)
    counter = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1_000_000:06d}"


def verify_totp(secret_b32: str, code: str, window: int = 1, for_time: Optional[float] = None) -> bool:
    clean = str(code or "").strip().replace(" ", "")
    if len(clean) != 6 or not clean.isdigit() or not secret_b32:
        return False
    now = for_time if for_time is not None else time.time()
    for delta in range(-window, window + 1):
        candidate = compute_totp(secret_b32, for_time=now + delta * 30)
        if hmac.compare_digest(candidate, clean):
            return True
    return False


# ---------------------------------------------------------------------------
# Signed Session & Step-Up Elevation Tokens
# ---------------------------------------------------------------------------
def issue_session_token(
    session_secret: str,
    role: str = "owner",
    scope: str = "session",
    ttl_sec: int = 86400 * 7,
) -> str:
    payload = {
        "role": role,
        "scope": scope,
        "iat": int(time.time()),
        "exp": int(time.time()) + int(ttl_sec),
        "jti": secrets.token_hex(8),
    }
    raw = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(
        session_secret.encode("utf-8"), raw.encode("ascii"), hashlib.sha256
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{raw}.{sig_b64}"


def issue_step_up_token(session_secret: str, ttl_sec: int = 900) -> str:
    """Issue a 15-minute privileged step-up token for Admin Shell & Live KVM."""
    return issue_session_token(session_secret, role="owner", scope="step_up", ttl_sec=ttl_sec)


def verify_token(
    session_secret: str,
    token: str,
    required_scope: Optional[str] = None,
    required_role: Optional[str] = None,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    if not token or "." not in token or not session_secret:
        return False, None
    try:
        raw, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            session_secret.encode("utf-8"), raw.encode("ascii"), hashlib.sha256
        ).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
        if not hmac.compare_digest(expected_b64, sig_b64):
            return False, None
        padded = raw + "=" * ((4 - len(raw) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return False, None
        if required_scope and payload.get("scope") != required_scope:
            return False, None
        if required_role and payload.get("role") != required_role:
            return False, None
        return True, payload
    except Exception:
        return False, None


# ---------------------------------------------------------------------------
# Login Brute-Force Rate Limiter & Enrollment Join Tokens
# ---------------------------------------------------------------------------
class LoginRateLimiter:
    """Sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_attempts: int = 5, window_sec: int = 60):
        self.max_attempts = max_attempts
        self.window_sec = window_sec
        self._lock = threading.Lock()
        self._attempts: Dict[str, Deque[float]] = {}

    def allow(self, key: str, now_ts: Optional[float] = None) -> bool:
        now = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            dq = self._attempts.setdefault(key, collections.deque())
            while dq and (now - dq[0]) > self.window_sec:
                dq.popleft()
            return len(dq) < self.max_attempts

    def record_failure(self, key: str, now_ts: Optional[float] = None) -> None:
        now = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            dq = self._attempts.setdefault(key, collections.deque())
            dq.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)


def create_join_token(
    hub_wss_url: str,
    enrollment_token: str,
    owner_pub_b64: str,
    locator_url: str = "",
    locator_read_token: str = "",
) -> str:
    payload: Dict[str, str] = {
        "hub": (hub_wss_url or "").strip(),
        "tok": enrollment_token.strip(),
        "pub": owner_pub_b64.strip(),
    }
    if locator_url:
        payload["loc"] = locator_url.strip().rstrip("/")
    if locator_read_token:
        payload["ltok"] = locator_read_token.strip()
    raw = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{JOIN_PREFIX}{raw}"


def parse_join_token(token: str) -> Dict[str, str]:
    clean = (token or "").strip()
    if not clean.startswith(JOIN_PREFIX):
        raise ValueError("Invalid join token prefix (expected sl11-join://)")
    raw = clean[len(JOIN_PREFIX) :]
    padded = raw + "=" * ((4 - len(raw) % 4) % 4)
    data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    for req in ("tok", "pub"):
        if not data.get(req):
            raise ValueError(f"Join token missing field: {req}")
    if not data.get("hub") and not data.get("loc"):
        raise ValueError("Join token missing both hub and locator URL")
    return {
        "hub_wss_url": str(data.get("hub") or ""),
        "enrollment_token": str(data["tok"]),
        "owner_public_key_b64": str(data["pub"]),
        "locator_url": str(data.get("loc") or "").rstrip("/"),
        "locator_read_token": str(data.get("ltok") or ""),
    }
