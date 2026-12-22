"""Fernet-based token encryption backed by a mode-600 key file."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class KeyFileError(Exception):
    """Raised when a token key file is missing, insecure, or malformed."""


class TokenDecryptError(Exception):
    """Raised when ciphertext cannot be decrypted with the configured key."""


class TokenCipher:
    """Encrypts and decrypts short secrets using Fernet symmetric encryption."""

    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    @classmethod
    def from_key_file(cls, path: str | os.PathLike[str]) -> "TokenCipher":
        key_path = Path(path)
        try:
            fd = os.open(key_path, os.O_RDONLY)
        except FileNotFoundError:
            raise KeyFileError(f"{key_path}: key file does not exist") from None
        except OSError as exc:
            raise KeyFileError(f"{key_path}: cannot open key file ({exc.strerror})") from None

        # Check and read through one descriptor, so the file checked is the file read.
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise KeyFileError(f"{key_path}: key path is not a regular file")
            if st.st_uid != os.geteuid():
                raise KeyFileError(f"{key_path}: key file is not owned by the current user")
            mode = stat.S_IMODE(st.st_mode)
            if mode & 0o077 != 0:
                raise KeyFileError(
                    f"{key_path}: key file permissions {oct(mode)} are too open; "
                    "must not be readable by group or others"
                )
            try:
                raw = os.read(fd, 4096).strip()
            except OSError as exc:
                raise KeyFileError(f"{key_path}: cannot read key file ({exc.strerror})") from None
        finally:
            os.close(fd)

        try:
            return cls(raw)
        except (ValueError, TypeError):
            raise KeyFileError(f"{key_path}: invalid Fernet key") from None

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeEncodeError):
            raise TokenDecryptError("failed to decrypt token") from None

    def self_test(self) -> None:
        probe = secrets.token_urlsafe(24)
        ciphertext = self.encrypt(probe)
        if self.decrypt(ciphertext) != probe:
            raise TokenDecryptError("cipher self-test round-trip mismatch")

    def __repr__(self) -> str:
        return "TokenCipher(<redacted>)"


def generate_key_file(path: str | os.PathLike[str]) -> Path:
    """Generate a new Fernet key file with mode 0600, refusing to overwrite."""
    key_path = Path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(key_path, flags, 0o600)
    except FileExistsError:
        raise KeyFileError(f"{key_path}: key file already exists") from None
    except OSError as exc:
        raise KeyFileError(f"{key_path}: cannot create key file ({exc.strerror})") from None

    try:
        os.fchmod(fd, 0o600)
        key_bytes = Fernet.generate_key() + b"\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(key_bytes)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return key_path
