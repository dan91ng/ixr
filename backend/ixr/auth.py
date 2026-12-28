"""Signing in, sessions and their protection (spec 8.5). Administrators and users have separate cookies and sessions."""
import hashlib
import hmac
import ipaddress
import math
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ixr import audit, passwords, totp
from ixr.audit import Actor
from ixr.db.models import Admin, LoginSession, User
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store

ADMIN, USER = "admin", "user"
COOKIE = {ADMIN: "ixr_admin", USER: "ixr_user"}
OWNER = {ADMIN: LoginSession.admin_id, USER: LoginSession.user_id}
Person = Admin | User
router = APIRouter(prefix="/api/auth")


class Limiter:
    """Failed sign-ins per account and per address. In memory: the panel is one process, and nobody outside can restart it."""
    MOST = 20_000

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._failed: dict[tuple, list[float]] = {}
        self._locked: dict[tuple, float] = {}

    def wait(self, *keys: tuple) -> int:
        """Seconds until these may try again; 0: now."""
        with self._lock:
            now = self._clock()
            return math.ceil(max([0.0, *(self._locked.get(k, 0) - now for k in keys)]))

    def failed(self, key: tuple, limit: int, window: int, lock: int) -> None:
        with self._lock:
            now = self._clock()
            if len(self._failed) >= self.MOST:
                self._failed = {k: v for k, v in self._failed.items() if v[-1] > now - window}
                self._locked = {k: v for k, v in self._locked.items() if v > now}
            times = [t for t in self._failed.get(key, ()) if t > now - window] + [now]
            if len(times) >= limit:
                self._locked[key] = now + lock
                self._failed.pop(key, None)
            else:
                self._failed[key] = times

    def forget(self, key: tuple) -> None:
        with self._lock:
            self._failed.pop(key, None)


def _address(ip: str) -> str:
    """One household usually has a whole IPv6 /64, so that counts as one address."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    return str(ipaddress.ip_network((a, 64), strict=False)) if a.version == 6 else str(a)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_origin(request: Request) -> None:
    """Changes only from our own pages. Browsers say so themselves in Sec-Fetch-Site, whatever a proxy does to the host name."""
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site is not None:
        ok = site in ("same-origin", "none")
    else:
        ok = origin is None or urlsplit(origin).netloc in (request.headers.get("host"), request.headers.get("x-forwarded-host"))
    if not ok:
        raise ApiError(403, "wrong_origin", "请求来源不对，请从面板页面操作")


def _find(s: Session, role: str, name: str) -> Person | None:
    if role == ADMIN:
        return s.scalar(select(Admin).where(Admin.username == name))
    return s.scalar(select(User).where(User.username == name, User.deleted_at.is_(None), User.kind == "normal"))


@contextmanager
def _attempt(request: Request, *keys: tuple) -> Iterator[Callable[[], None]]:
    """For one try at a password or code. Call what it gives if the try was wrong. The first key is the account."""
    st = request.app.state

    def refuse_if_locked():
        if seconds := st.limiter.wait(*keys):
            raise ApiError(429, "too_many_attempts", f"尝试次数过多，请 {math.ceil(seconds / 60)} 分钟后再试")

    def wrong():
        with st.db.read() as s:
            conf = store.get_many(s, ["security.login_account_limit", "security.login_ip_limit", "security.login_window",
                                      "security.login_lock"])
        for key, most in zip(keys, (conf["security.login_account_limit"], conf["security.login_ip_limit"]), strict=True):
            st.limiter.failed(key, most, conf["security.login_window"], conf["security.login_lock"])
    refuse_if_locked()
    # One at a time: otherwise many tries sent together would all pass before the first failure is counted.
    if not st.login_lock.acquire(timeout=10):
        raise ApiError(503, "busy", "登录请求太多，请稍后再试")
    try:
        refuse_if_locked()
        yield wrong
    finally:
        st.login_lock.release()


def check_password(request: Request, role: str, name: str, password: str, *, wrong: ApiError, action: str) -> Person:
    """The person, if the password is right. Wrong ones are counted, here and when changing a password alike."""
    st, ip = request.app.state, request.state.client_ip
    account = role, name.casefold()
    with _attempt(request, account, ("ip", _address(ip))) as failed:
        with st.db.read() as s:
            person = _find(s, role, name)
        if passwords.verify(person.password_hash if person else None, password):
            st.limiter.forget(account)
            return person
        failed()
    with st.db.write() as s:
        # A name that does not exist is not written down: people type their password into the wrong field.
        who = Actor(role if person else "anonymous", person.username if person else "不存在的账号", None, ip)
        audit.record(s, who, action, person, success=False)
    raise wrong


def check_code(request: Request, admin: Admin, typed: str, *, wrong: ApiError, action: str) -> str:
    """The second step. Its failures are counted apart: a right password must not give back tries at the code."""
    st, ip = request.app.state, request.state.client_ip
    account = "code", admin.id
    with _attempt(request, account, ("ip", _address(ip))) as failed:
        with st.db.write() as s:
            kind = totp.use(s, st.master_key(), s.get_one(Admin, admin.id), typed)
        if kind:
            st.limiter.forget(account)
            return kind
        failed()
    with st.db.write() as s:
        audit.record(s, Actor(ADMIN, admin.username, None, ip), action, admin, success=False)
    raise wrong


def sign_in(request: Request, role: str, name: str, password: str, code: str = "") -> JSONResponse:
    check_origin(request)
    db = request.app.state.db
    wrong = ApiError(401, "wrong_login", "用户名或密码不正确")
    person = check_password(request, role, name.strip(), password, wrong=wrong, action=f"{role}_login_failed")
    second = None
    if role == ADMIN and person.totp_enabled:
        if not code.strip():
            raise ApiError(401, "code_needed", "请输入验证码", "code")
        second = check_code(request, person, code, wrong=ApiError(401, "wrong_code", "验证码不正确，或已经用过", "code"),
                            action="admin_code_refused")
    fresh = passwords.hash_password(password) if passwords.outdated(person.password_hash) else None
    token, now = secrets.token_urlsafe(32), utcnow()
    with db.write() as s:
        row = s.get(type(person), person.id)
        if row is None or row.password_version != person.password_version:
            raise wrong  # changed a moment ago
        if role == ADMIN and row.totp_enabled and second is None:
            raise wrong
        if fresh:
            row.password_hash = fresh
        if role == USER:
            row.last_login_at = now
        hours = store.get(s, f"security.{role}_session_hours")
        s.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
        s.add(LoginSession(token_hash=_hash(token), password_version=row.password_version, csrf_token=secrets.token_hex(16),
                           ip=request.state.client_ip, expires_at=now + timedelta(hours=hours), **{f"{role}_id": row.id}))
        audit.record(s, Actor(role, row.username, row.id, request.state.client_ip), f"{role}_login", row,
                     **({"with": second} if second else {}))
    response = JSONResponse({"ok": True})
    response.set_cookie(COOKIE[role], token, max_age=hours * 3600, httponly=True, samesite="lax",
                        secure=request.headers.get("x-forwarded-proto", "") == "https")
    return response


def _session(request: Request, role: str) -> tuple[LoginSession, Person]:
    model = Admin if role == ADMIN else User
    if token := request.cookies.get(COOKIE[role]):
        with request.app.state.db.read() as s:
            found = s.execute(select(LoginSession, model).join(model, model.id == OWNER[role]).where(
                LoginSession.token_hash == _hash(token), LoginSession.expires_at > utcnow(),
                LoginSession.password_version == model.password_version)).first()
        if found and getattr(found[1], "deleted_at", None) is None:
            return found[0], found[1]
    raise ApiError(401, "signed_out", "请先登录")


def _require(request: Request, role: str) -> None:
    session, person = _session(request, role)
    if request.method not in ("GET", "HEAD"):
        check_origin(request)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), session.csrf_token.encode()):
            raise ApiError(403, "csrf", "页面已过期，请刷新后重试")
    if utcnow() - session.last_seen_at > timedelta(minutes=5):
        with request.app.state.db.write() as s:
            s.execute(update(LoginSession).where(LoginSession.id == session.id).values(
                last_seen_at=utcnow(), ip=request.state.client_ip))
    request.state.session, request.state.person = session, person
    request.state.actor = Actor(role, person.username, person.id, request.state.client_ip)


def admin_only(request: Request) -> None:
    _require(request, ADMIN)


def user_only(request: Request) -> None:
    _require(request, USER)


# ---------- passwords ----------
def new_password(s: Session, field: str, password: str) -> str:
    """Checks the rules; returns the hash."""
    conf = store.get_many(s, ["security.password_min", "security.password_max"])
    least, most = conf["security.password_min"], conf["security.password_max"]
    if len(password) < least or len(password.encode()) > most:
        raise ApiError(422, "invalid_input", f"密码需要 {least} 到 {most} 位", field)
    return passwords.hash_password(password)


def set_password(s: Session, person: Person, hashed: str | None, *, keep: int | None = None) -> None:
    """Everybody who is signed in with the old password is signed out, except the session `keep`."""
    person.password_hash = hashed
    person.password_version = (person.password_version or 0) + 1
    s.flush()
    owner = LoginSession.admin_id if isinstance(person, Admin) else LoginSession.user_id
    s.execute(delete(LoginSession).where(owner == person.id, LoginSession.id != (keep or 0)))
    if keep:
        s.execute(update(LoginSession).where(LoginSession.id == keep).values(password_version=person.password_version))


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str = ""
    confirm_password: str = ""


def check_current(request: Request, body: PasswordIn) -> None:
    person, role = request.state.person, request.state.actor.type
    wrong = ApiError(422, "wrong_password", "当前密码不正确", "current_password")
    check_password(request, role, person.username, body.current_password, wrong=wrong, action=f"{role}_password_refused")
    if body.new_password != body.confirm_password:
        raise ApiError(422, "invalid_input", "两次输入的新密码不一致", "confirm_password")
    if body.new_password and body.new_password == body.current_password:
        raise ApiError(422, "invalid_input", "新密码不能与当前密码相同", "new_password")


# ---------- interface ----------
class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str


class AdminLoginIn(LoginIn):
    code: str = ""  # with two-step sign-in: from the app, or a recovery code


def _sign_out(request: Request, role: str) -> JSONResponse:
    check_origin(request)
    if token := request.cookies.get(COOKIE[role]):
        with request.app.state.db.write() as s:
            s.execute(delete(LoginSession).where(LoginSession.token_hash == _hash(token)))
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE[role], httponly=True, samesite="lax")
    return response


def _too_long(body: LoginIn) -> None:
    if len(body.username) > 200 or len(body.password) > 1000:
        raise ApiError(401, "wrong_login", "用户名或密码不正确")


@router.post("/admin/login")
def admin_login(request: Request, body: AdminLoginIn):
    _too_long(body)
    return sign_in(request, ADMIN, body.username, body.password, body.code[:100])


@router.post("/admin/logout")
def admin_logout(request: Request):
    return _sign_out(request, ADMIN)


@router.post("/login")
def user_login(request: Request, body: LoginIn):
    _too_long(body)
    return sign_in(request, USER, body.username, body.password)


@router.post("/logout")
def user_logout(request: Request):
    return _sign_out(request, USER)
