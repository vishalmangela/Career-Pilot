"""Password hashing, opaque tokens, envelope encryption, TOTP and content hashing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import get_settings

_ph = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)
# Verified against when the account does not exist so that timing does not reveal valid e-mails.
_DUMMY_HASH = _ph.hash("careerpilot-timing-equaliser")

MIN_PASSWORD_LENGTH = 12


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    try:
        return _ph.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"must be at least {MIN_PASSWORD_LENGTH} characters")
    if password.lower() == password or password.upper() == password:
        problems.append("must mix upper and lower case")
    if not any(c.isdigit() for c in password):
        problems.append("must contain a digit")
    return problems


def new_token(nbytes: int = 32) -> tuple[str, str]:
    """Return ``(raw, sha256_hex)``. Only the hash is stored."""
    raw = secrets.token_urlsafe(nbytes)
    return raw, token_hash(raw)


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def constant_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def csrf_token(raw_session_token: str) -> str:
    """The CSRF token of a session, derived from the session token with a key only the server holds.

    Nothing is stored: the server recomputes it from the cookie on every request. A copy of the database (a dump,
    a backup) therefore holds neither a session token - only its hash - nor the CSRF token that goes with it."""
    mac = hmac.new(_subkey("csrf"), raw_session_token.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


# ----------------------------------------------------------------------------- encryption


def _subkey(purpose: str, context: str = "") -> bytes:
    hk = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"careerpilot.v1", info=f"{purpose}|{context}".encode())
    return hk.derive(get_settings().master_key_bytes())


def encrypt_bytes(data: bytes, *, purpose: str, context: str = "", aad: bytes = b"") -> bytes:
    nonce = os.urandom(12)
    return b"CP1" + nonce + AESGCM(_subkey(purpose, context)).encrypt(nonce, data, aad)


def decrypt_bytes(blob: bytes, *, purpose: str, context: str = "", aad: bytes = b"") -> bytes:
    if blob[:3] != b"CP1":
        raise ValueError("unknown ciphertext format")
    return AESGCM(_subkey(purpose, context)).decrypt(blob[3:15], blob[15:], aad)


def encrypt_str(value: str, *, purpose: str, context: str = "") -> str:
    return base64.b64encode(encrypt_bytes(value.encode(), purpose=purpose, context=context)).decode()


def decrypt_str(value: str, *, purpose: str, context: str = "") -> str:
    return decrypt_bytes(base64.b64decode(value), purpose=purpose, context=context).decode()


def encrypt_json(value: Any, *, purpose: str, context: str = "") -> str:
    return encrypt_str(json.dumps(value, separators=(",", ":"), sort_keys=True), purpose=purpose, context=context)


def decrypt_json(value: str, *, purpose: str, context: str = "") -> Any:
    return json.loads(decrypt_str(value, purpose=purpose, context=context))


# ----------------------------------------------------------------------------- hashing


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def content_hash(value: Any) -> str:
    """Stable SHA-256 over canonical JSON (or raw text / bytes)."""
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    if isinstance(value, str):
        return hashlib.sha256(value.encode()).hexdigest()
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


# ----------------------------------------------------------------------------- MFA


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="CareerPilot AI")


def totp_step(secret: str, code: str, *, at: float | None = None) -> int | None:
    """The 30-second time step a code belongs to, or ``None`` when it is not valid now.

    Only six ASCII digits are a code: other Unicode digit forms would compare equal after
    normalisation and so must not reach the comparison (or the replay marker) as a "different" string."""
    code = (code or "").replace(" ", "")
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    totp = pyotp.TOTP(secret)
    now = time.time() if at is None else at
    for offset in (0, -1, 1):
        if hmac.compare_digest(totp.at(now, counter_offset=offset), code):
            return int(now // totp.interval) + offset
    return None


def verify_totp(secret: str, code: str) -> bool:
    return totp_step(secret, code) is not None


def new_recovery_codes(n: int = 8) -> tuple[list[str], list[str]]:
    raw = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(n)]
    return raw, [token_hash(r) for r in raw]
