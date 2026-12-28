"""The master key for secrets that must be readable again (spec 5.2). Kept outside the database and the backups."""
import base64
import binascii
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ixr.config import ConfigError


def create(path: Path) -> bool:
    """Returns False when the file already exists; it is never replaced."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as f:
        f.write(base64.b64encode(secrets.token_bytes(32)) + b"\n")
    return True


def load(path: Path) -> bytes:
    try:
        if path.stat().st_mode & 0o077:
            raise ConfigError(f"主密钥 {path} 的权限太宽，应为 0600")
        key = base64.b64decode(path.read_bytes().strip(), validate=True)
    except OSError as e:
        raise ConfigError(f"无法读取主密钥 {path}：{e.strerror}") from None
    except binascii.Error:
        key = b""
    if len(key) != 32:
        raise ConfigError(f"主密钥 {path} 内容不对")
    return key


def seal(master: bytes, purpose: bytes, data: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(master).encrypt(nonce, data, purpose)


def unseal(master: bytes, purpose: bytes, sealed: bytes) -> bytes | None:
    """None: it was sealed with another key, for example on another server."""
    try:
        return AESGCM(master).decrypt(sealed[:12], sealed[12:], purpose)
    except (InvalidTag, ValueError):
        return None
