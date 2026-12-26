"""Password hashing using Python's built-in `hashlib.scrypt`.

Why scrypt (stdlib) instead of plaintext or SHA-256?
- SHA-256 is too fast, making brute-force guessing cheap if the DB leaks.
- scrypt is memory-hard (OWASP-recommended) and adds a random 16-byte salt per user.
- Using stdlib keeps installs lightweight with zero C-compiler headaches on Windows.
- `hmac.compare_digest` prevents timing side-channel leaks.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_DKLEN = 64


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    # Eval accounts store password_hash = NULL so they can never log in via password.
    if not stored_hash:
        return False
    try:
        scheme, n_str, r_str, p_str, salt_hex, expected_hex = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=len(bytes.fromhex(expected_hex)),
        )
        return hmac.compare_digest(derived.hex(), expected_hex)
    except (ValueError, TypeError):
        return False
