import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from ixr import api, auth, errors, notify, portal, secret, subscription, system, tutorials
from ixr.backup import Backups
from ixr.config import ServerConfig
from ixr.db import lifecycle
from ixr.monitor import Monitor
from ixr.net import Gate
from ixr.xray.apply import Applier
from ixr.xray.runtime import Service

WEB = Path(__file__).resolve().parent / "web"  # built from frontend/, not part of the source
# Addresses of the old system that people have bookmarked.
OLD_PAGES = {"/admin.php": "/admin", "/users-admin.php": "/admin", "/ix-admin.php": "/admin", "/user.php": "/", "/index.php": "/"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
}


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def add(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message["headers"]}
                # The names of the static files change with their content.
                static = scope["path"].startswith("/static/") and message["status"] == 200
                extra = HEADERS | {"Cache-Control": "public, max-age=31536000, immutable" if static else "no-store"}
                message["headers"] = [*message["headers"], *((k.lower().encode(), v.encode()) for k, v in extra.items()
                                                             if k.lower().encode() not in have)]
            await send(message)
        await self.app(scope, receive, add if scope["type"] == "http" else send)


def create_app(cfg: ServerConfig, service: Service | None = None):
    """`service` replaces systemd in tests."""
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with lifecycle.exclusive(cfg):
            db = app.state.db = lifecycle.open_database(cfg)
            applier = app.state.applier = Applier(cfg, db, service)
            monitor = app.state.monitor = Monitor(db, applier)
            backups = app.state.backups = Backups(cfg, db)
            notifier = app.state.notifier = notify.Notifier(db, applier, backups, app.state.master_key)
            applier.start()
            monitor.start()
            backups.start()
            notifier.start()
            try:
                yield
            finally:
                notifier.close()
                backups.close()
                monitor.close()
                applier.close()
                db.close()

    app = FastAPI(title="IXR", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.sub_limit = subscription.RateLimit()
    app.state.limiter, app.state.login_lock = auth.Limiter(), threading.Lock()
    app.state.master_key = lambda: secret.load(cfg.storage.secret_key_file)
    app.state.totp_waiting = {}  # keys that were shown but not confirmed yet: session -> (key, until)
    errors.install(app)
    for r in (subscription.router, auth.router, api.router, system.router, notify.router, tutorials.router, portal.router):
        app.include_router(r)

    @app.get("/api/health")
    def health(request: Request):
        with request.app.state.db.read() as s:
            s.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/")
    def portal_page():
        return FileResponse(WEB / "portal.html", media_type="text/html; charset=utf-8")

    @app.get("/admin")
    def admin_page():
        return FileResponse(WEB / "admin.html", media_type="text/html; charset=utf-8")

    for old, new in OLD_PAGES.items():
        app.add_api_route(old, lambda new=new: RedirectResponse(new, 302), methods=["GET"], name=old)
    app.mount("/static", StaticFiles(directory=WEB / "static", check_dir=False))
    return Gate(SecurityHeaders(app), cfg.panel)
