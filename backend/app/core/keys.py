"""Purpose-specific keys.

Each subsystem gets its own key, derived with HKDF under a distinct label, so a
key leaked from one purpose (say, signing image URLs) can't forge tokens or
decrypt stored objects. An explicit `STORAGE_ENCRYPTION_KEY` takes precedence for
object encryption, so it can be rotated independently of `JWT_SECRET`.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import Settings


def derive_key(settings: Settings, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"workpulse.v1", info=purpose.encode()).derive(
        settings.jwt_secret.get_secret_value().encode()
    )


def storage_key(settings: Settings) -> bytes:
    if settings.storage_encryption_key is not None:
        raw = settings.storage_encryption_key.get_secret_value()
        try:
            key = base64.b64decode(raw, validate=True)
        except binascii.Error as exc:
            raise ValueError("STORAGE_ENCRYPTION_KEY must be base64 of 32 random bytes.") from exc
        if len(key) != 32:
            raise ValueError("STORAGE_ENCRYPTION_KEY must be base64 of 32 random bytes.")
        return key
    return derive_key(settings, "object-storage")


def url_signing_key(settings: Settings) -> bytes:
    return derive_key(settings, "screenshot-urls")


def mfa_key(settings: Settings) -> bytes:
    """Encrypts two-step verification secrets. Derived from the storage key: with `STORAGE_ENCRYPTION_KEY` set, rotating
    `JWT_SECRET` (e.g. to invalidate every session) doesn't lock everyone out of their authenticator app."""
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"workpulse.v1", info=b"mfa-secrets").derive(
        storage_key(settings)
    )




def dialync_key(settings: Settings) -> bytes:
    """Dedicated encryption key for stored Dialync API credentials."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"workpulse.v1",
        info=b"dialync-api-credentials",
    ).derive(storage_key(settings))


def _dialync_aad(company_id: object) -> bytes:
    # Binds the sealed key to its workspace: a value copied into another company's record won't decrypt.
    return b"workpulse:dialync:api-key:v2:" + str(company_id).encode("ascii")


def encrypt_dialync_api_key(settings: Settings, company_id: object, api_key: str) -> str:
    """Encrypt a workspace's Dialync API key using AES-256-GCM."""
    nonce = os.urandom(12)
    ciphertext = AESGCM(dialync_key(settings)).encrypt(nonce, api_key.encode("utf-8"), _dialync_aad(company_id))
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_dialync_api_key(settings: Settings, company_id: object, sealed: str) -> str:
    """Decrypt a workspace's stored Dialync API key. Raises ValueError if it can't be read (wrong workspace,
    changed STORAGE_ENCRYPTION_KEY, or a key saved before keys were bound to their workspace)."""
    try:
        payload = base64.urlsafe_b64decode(sealed.encode("ascii"))
        nonce, ciphertext = payload[:12], payload[12:]
        if len(nonce) != 12 or len(ciphertext) < 16:
            raise ValueError("Invalid encrypted Dialync API key.")
        plaintext = AESGCM(dialync_key(settings)).decrypt(nonce, ciphertext, _dialync_aad(company_id))
    except (ValueError, binascii.Error, InvalidTag) as exc:
        raise ValueError("Invalid encrypted Dialync API key.") from exc
    return plaintext.decode("utf-8")