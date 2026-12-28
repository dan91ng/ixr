"""Temporary: one shared password in front of the whole site until real sign-in exists (spec section 10). Goes away in stage 4.

The password is random and 144 bits long, so a plain hash is enough and guessing is hopeless.
"""
import hashlib
import hmac
import os
import re
import secrets
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from ixr.config import ConfigError

COOKIE = "ixr_door"
CSRF_HEADER = "x-csrf-token"
# Client programs cannot type a password; the subscription is protected by its own 64-digit token.
OPEN_PATHS = {"/subscription.php"}

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>访问密码</title><link rel="stylesheet" href="/door.css"><body class="door"><form method="post" action="/enter">
<h1>访问密码</h1><p>{message}</p><input type="password" name="password" autocomplete="current-password" required autofocus>
<button>进入</button></form></body></html>"""


def create(path: Path) -> str:
    """Writes the hash and returns the password. It is shown once and stored nowhere."""
    password = secrets.token_urlsafe(18)
    tmp = path.with_name(path.name + ".new")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(hashlib.sha256(password.encode()).hexdigest() + "\n")
    os.replace(tmp, path)
    return password


def load(path: Path) -> bytes:
    try:
        text = path.read_text().strip()
    except OSError as e:
        raise ConfigError(f"无法读取访问密码文件 {path}：{e.strerror}") from None
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise ConfigError(f"访问密码文件 {path} 内容不对")
    return bytes.fromhex(text)


class Door:
    def __init__(self, app, key: bytes, css: Path):
        self.app, self.key, self.css = app, key, css.read_text(encoding="utf-8")
        self.cookie, self.csrf = self._derive("cookie"), self._derive("csrf")

    def _derive(self, purpose: str) -> str:
        return hmac.new(self.key, purpose.encode(), hashlib.sha256).hexdigest()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        if request.url.path == "/door.css":
            response = HTMLResponse(self.css, media_type="text/css")
        elif request.url.path == "/enter" and request.method == "POST":
            response = await self._enter(request)
        elif not hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), self.cookie.encode()):
            response = self._closed(request)
        elif request.method not in ("GET", "HEAD") and \
                not hmac.compare_digest(request.headers.get(CSRF_HEADER, "").encode(), self.csrf.encode()):
            response = JSONResponse({"error": {"code": "csrf", "message": "页面已过期，请刷新后重试", "field": None}}, 403)
        else:
            scope.setdefault("state", {})["csrf"] = self.csrf
            return await self.app(scope, receive, send)
        await response(scope, receive, send)

    @staticmethod
    def _closed(request: Request):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": {"code": "locked", "message": "请先输入访问密码", "field": None}}, 401)
        return HTMLResponse(PAGE.format(message="调试期间需要密码才能打开。"), 401)

    async def _enter(self, request: Request):
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 2000:
                return HTMLResponse(PAGE.format(message=escape("提交的内容太长。")), 413)
        given = (parse_qs(body.decode("utf-8", "replace")).get("password") or [""])[0].strip()
        if not hmac.compare_digest(hashlib.sha256(given.encode()).digest(), self.key):
            return HTMLResponse(PAGE.format(message=escape("密码不对，请重试。")), 401)
        response = RedirectResponse("/admin", 303)
        response.set_cookie(COOKIE, self.cookie, max_age=30 * 86400, httponly=True, samesite="lax",
                            secure=request.headers.get("x-forwarded-proto", "") == "https")
        return response
