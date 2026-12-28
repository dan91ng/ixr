from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import text

from ixr import api, door, errors, subscription
from ixr.config import ServerConfig
from ixr.db import lifecycle
from ixr.net import Gate
from ixr.xray.apply import Applier
from ixr.xray.runtime import Service

WEB = Path(__file__).resolve().parent / "web"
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
                extra = HEADERS | ({} if scope["path"].startswith("/static/") else {"Cache-Control": "no-store"})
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
            applier.start()
            try:
                yield
            finally:
                applier.close()
                db.close()

    app = FastAPI(title="IXR", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.sub_limit = subscription.RateLimit()
    errors.install(app)
    app.include_router(subscription.router)

    @app.get("/api/health")
    def health(request: Request):
        with request.app.state.db.read() as s:
            s.execute(text("SELECT 1"))
        return {"status": "ok"}

    inner = app
    # Without the door there is no admin page and no admin interface at all: nothing may be reachable unprotected.
    if cfg.panel.access_password_file:
        app.include_router(api.router)

        @app.get("/")
        def home():
            return RedirectResponse("/admin", 302)

        @app.get("/admin")
        def admin():
            return FileResponse(WEB / "admin.html", media_type="text/html; charset=utf-8")

        @app.get("/static/{name}")
        def static(name: str):
            if name not in ("admin.js", "style.css"):
                raise errors.ApiError(404, "not_found", "没有找到")
            return FileResponse(WEB / name, headers={"Cache-Control": "no-cache"})

        inner = door.Door(app, door.load(cfg.panel.access_password_file), WEB / "style.css")

    return Gate(SecurityHeaders(inner), cfg.panel)
