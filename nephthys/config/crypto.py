# Encryption for secrets at rest (keyed by SECRET_KEY) and for credentials in
# export files (keyed by a passphrase).
import base64
import os

from cryptography.fernet import Fernet
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


class DecryptionError(Exception):
    """The value could not be decrypted: wrong key or passphrase, or damaged data."""


def _fernet_from_secret(secret_key: str, purpose: bytes) -> Fernet:
    derived = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=purpose
    ).derive(secret_key.encode())
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt(plaintext: str, secret_key: str) -> str:
    return (
        _fernet_from_secret(secret_key, b"nephthys-settings")
        .encrypt(plaintext.encode())
        .decode()
    )


def decrypt(token: str, secret_key: str) -> str:
    try:
        return (
            _fernet_from_secret(secret_key, b"nephthys-settings")
            .decrypt(token.encode())
            .decode()
        )
    except (InvalidToken, ValueError) as e:
        raise DecryptionError("Could not decrypt a stored secret") from e


def session_secret(secret_key: str) -> str:
    """A key for signing session cookies, separate from the encryption key."""
    derived = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"nephthys-sessions"
    ).derive(secret_key.encode())
    return base64.urlsafe_b64encode(derived).decode()


def _fernet_from_passphrase(passphrase: str, salt: bytes) -> Fernet:
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_with_passphrase(plaintext: str, passphrase: str) -> dict[str, str]:
    salt = os.urandom(16)
    token = _fernet_from_passphrase(passphrase, salt).encrypt(plaintext.encode())
    return {"salt": base64.b64encode(salt).decode(), "data": token.decode()}


def decrypt_with_passphrase(blob: dict[str, str], passphrase: str) -> str:
    try:
        salt = base64.b64decode(blob["salt"])
        return (
            _fernet_from_passphrase(passphrase, salt)
            .decrypt(blob["data"].encode())
            .decode()
        )
    except (InvalidToken, ValueError, KeyError, TypeError) as e:
        raise DecryptionError("Wrong passphrase, or the file is damaged") from e
