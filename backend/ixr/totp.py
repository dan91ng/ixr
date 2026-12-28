"""The second step of the administrator's sign-in (N-08): codes from an app (RFC 6238) and recovery codes."""
import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from urllib.parse import quote, urlencode

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ixr import secret
from ixr.db.models import Admin, AdminRecoveryCode
from ixr.db.types import utcnow

log = logging.getLogger("ixr")
STEP = 30
RECOVERY_CODES = 10
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # nothing that looks like something else
PURPOSE = b"totp"


def new_key() -> bytes:
    return secrets.token_bytes(20)


def typed_form(key: bytes) -> str:
    return base64.b32encode(key).decode()


def uri(key: bytes, issuer: str, account: str) -> str:
    """What the QR code says."""
    issuer = issuer.replace(":", " ")
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?" + urlencode(
        {"secret": typed_form(key), "issuer": issuer, "algorithm": "SHA1", "digits": 6, "period": STEP}, quote_via=quote)


def code_at(key: bytes, step: int) -> str:
    h = hmac.digest(key, step.to_bytes(8), "sha1")
    at = h[-1] & 15
    return f"{(int.from_bytes(h[at:at + 4]) & 0x7FFFFFFF) % 10**6:06d}"


def matching_step(key: bytes, code: str, after: int | None) -> int | None:
    """Clocks may be half a minute off. A step counts once: whoever looks over a shoulder cannot use the code again."""
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    now = int(time.time()) // STEP
    return next((n for n in (now, now - 1, now + 1) if n > (after or 0) and hmac.compare_digest(code_at(key, n), code)), None)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()  # they are random and long, so a slow hash would gain nothing


def new_recovery_codes(s: Session, admin: Admin) -> list[str]:
    """Replaces all earlier ones."""
    codes = ["".join(secrets.choice(LETTERS) for _ in range(12)) for _ in range(RECOVERY_CODES)]
    s.execute(delete(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin.id))
    s.add_all(AdminRecoveryCode(admin_id=admin.id, code_hash=_hash(c)) for c in codes)
    return ["-".join((c[:4], c[4:8], c[8:])) for c in codes]


def recovery_codes_left(s: Session, admin: Admin) -> int:
    return s.scalar(select(func.count()).select_from(AdminRecoveryCode).where(
        AdminRecoveryCode.admin_id == admin.id, AdminRecoveryCode.used_at.is_(None)))


def switch_on(s: Session, master: bytes, admin: Admin, key: bytes, step: int) -> list[str]:
    admin.totp_secret_enc, admin.totp_enabled, admin.totp_last_step = secret.seal(master, PURPOSE, key), True, step
    return new_recovery_codes(s, admin)


def switch_off(s: Session, admin: Admin) -> None:
    admin.totp_secret_enc, admin.totp_enabled, admin.totp_last_step = None, False, None
    s.execute(delete(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin.id))


def readable(master: bytes, admin: Admin) -> bool:
    return admin.totp_secret_enc is None or secret.unseal(master, PURPOSE, admin.totp_secret_enc) is not None


def use(s: Session, master: bytes, admin: Admin, typed: str) -> str | None:
    """Uses up a code. Returns what it was, "code" or "recovery"; None: it is wrong or was used before."""
    typed = re.sub(r"[\s-]", "", typed).lower()
    key = secret.unseal(master, PURPOSE, admin.totp_secret_enc or b"")
    if key is None:
        log.error("两步验证的密钥无法用这台服务器的主密钥解开，只能用恢复码登录，或执行 ixr admin-totp-off")
    elif step := matching_step(key, typed, admin.totp_last_step):
        admin.totp_last_step = step
        return "code"
    row = s.scalar(select(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin.id, AdminRecoveryCode.used_at.is_(None),
                                                   AdminRecoveryCode.code_hash == _hash(typed)))
    if row is None:
        return None
    row.used_at = utcnow()
    return "recovery"
