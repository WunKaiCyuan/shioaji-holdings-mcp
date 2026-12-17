"""Password hashing, TOTP, token signing, client IP checks and certificate info."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import secrets as pysecrets
import struct
import time
from datetime import datetime, timezone
from urllib.parse import quote

import jwt
from starlette.requests import Request

from . import state
from .config import config
from .secret_store import INITIAL_PASSWORD, PASSWORD_HASH, SIGNING_KEY, TOTP_SECRET, secrets

# ---------------------------------------------------------------- password --

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = pysecrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str) -> bool:
    """Check against the stored hash; before one exists, against MCP_INITIAL_PASSWORD."""
    stored = secrets.get(PASSWORD_HASH)
    if not stored:
        # The deployment template stores it in Key Vault; local development uses the env var.
        initial = config.initial_password or secrets.get(INITIAL_PASSWORD) or ""
        return bool(initial) and hmac.compare_digest(password.encode(), initial.encode())
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **_SCRYPT, dklen=32)
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))
    except ValueError:
        return False


# -------------------------------------------------------------------- TOTP --


def new_totp_secret() -> str:
    return base64.b32encode(pysecrets.token_bytes(20)).decode().rstrip("=")


def totp_uri(secret: str) -> str:
    label = quote("shioaji-holdings-mcp")
    return f"otpauth://totp/{label}?secret={secret}&issuer={label}&digits=6&period=30"


def _totp_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _now() -> float:
    """Clock for TOTP (separate so tests can move it forward)."""
    return time.time()


def verify_totp(code: str, secret: str | None = None, *, remember: bool = True) -> bool:
    """Accept the current 30-second step and one step either side; each code works once."""
    secret = secret or secrets.get(TOTP_SECRET)
    code = (code or "").strip().replace(" ", "")
    if not secret or len(code) != 6 or not code.isdigit():
        return False
    now_step = int(_now() // 30)
    last_used = int(state.kv_get("totp_last_step", "0") or 0)
    for step in (now_step - 1, now_step, now_step + 1):
        if step > last_used and hmac.compare_digest(_totp_at(secret, step), code):
            if remember:
                state.kv_set("totp_last_step", str(step))
            return True
    return False


def totp_bound() -> bool:
    return secrets.has(TOTP_SECRET)


# ---------------------------------------------------------- token signing --


def signing_key() -> str:
    key = secrets.get(SIGNING_KEY)
    if not key:
        key = pysecrets.token_urlsafe(48)
        secrets.set(SIGNING_KEY, key)
    return key


def sign(claims: dict, ttl: int) -> str:
    now = int(time.time())
    payload = {**claims, "iat": now, "exp": now + ttl, "iss": config.public_url, "ver": state.token_version()}
    return jwt.encode(payload, signing_key(), algorithm="HS256")


def verify(token: str, *, typ: str) -> dict | None:
    try:
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"], issuer=config.public_url,
                            options={"verify_aud": False})
    except jwt.PyJWTError:
        return None
    if claims.get("typ") != typ or claims.get("ver") != state.token_version():
        return None
    return claims


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def random_token(nbytes: int = 32) -> str:
    return pysecrets.token_urlsafe(nbytes)


# --------------------------------------------------------------- client IP --


def client_ip(scope_or_request) -> str | None:
    """App Service appends the real client address as the LAST X-Forwarded-For entry.

    Earlier entries can be forged by the caller, so only the last one is trusted.
    """
    headers = scope_or_request.headers if isinstance(scope_or_request, Request) else None
    if headers is None:
        raw = dict(scope_or_request.get("headers") or [])
        xff = raw.get(b"x-forwarded-for", b"").decode()
        client = scope_or_request.get("client")
    else:
        xff = headers.get("x-forwarded-for", "")
        client = (scope_or_request.client.host, 0) if scope_or_request.client else None
    if xff:
        last = xff.split(",")[-1].strip()
        if last.startswith("["):  # [IPv6]:port
            return last[1 : last.index("]")]
        if last.count(":") == 1:  # IPv4:port
            return last.split(":")[0]
        return last
    return client[0] if client else None


def ip_allowed(ip: str | None) -> bool:
    if not config.allowed_cidrs:
        return True
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(cidr, strict=False) for cidr in config.allowed_cidrs)


# ------------------------------------------------------------- certificate --


def certificate_expiry(pfx_b64: str | None, password: str | None) -> datetime | None:
    if not pfx_b64:
        return None
    from cryptography.hazmat.primitives.serialization import pkcs12

    try:
        _, cert, _ = pkcs12.load_key_and_certificates(
            base64.b64decode(pfx_b64), (password or "").encode() or None
        )
    except Exception:
        return None
    if cert is None:
        return None
    return cert.not_valid_after_utc.astimezone(timezone.utc)
