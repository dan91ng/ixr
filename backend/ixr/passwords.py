"""Password hashes: argon2id for new ones, bcrypt (also PHP's $2y$) is still recognised (spec 8.5)."""
import secrets
import threading

import argon2
import bcrypt

# 19 MiB, about 40 ms on the development machine. One at a time, so that many sign-ins together cannot use up 1 GB of memory.
_hasher = argon2.PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_one_at_a_time = threading.Lock()


def generate() -> str:
    """16 letters and digits (about 92 bits), without the ones that look alike."""
    return "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789") for _ in range(16))


def hash_password(password: str) -> str:
    with _one_at_a_time:
        return _hasher.hash(password)


# Compared with when there is no such account, so that the answer takes equally long.
_NOBODY = hash_password(generate())


def verify(stored: str | None, password: str) -> bool:
    with _one_at_a_time:
        if stored and stored.startswith("$2"):
            # PHP silently cuts at 72 bytes, Python's bcrypt raises an error instead.
            try:
                return bcrypt.checkpw(password.encode()[:72], stored.replace("$2y$", "$2b$", 1).encode())
            except ValueError:
                return False
        try:
            return _hasher.verify(stored or _NOBODY, password) and stored is not None
        except (argon2.exceptions.VerificationError, argon2.exceptions.InvalidHashError):
            return False


def outdated(stored: str) -> bool:
    return stored.startswith("$2") or _hasher.check_needs_rehash(stored)
