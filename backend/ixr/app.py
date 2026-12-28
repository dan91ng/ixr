from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from sqlalchemy import text

from ixr import errors
from ixr.config import ServerConfig
from ixr.db import lifecycle
from ixr.net import Gate


def create_app(cfg: ServerConfig):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with lifecycle.exclusive(cfg):
            app.state.db = lifecycle.open_database(cfg)
            try:
                yield
            finally:
                app.state.db.close()

    app = FastAPI(title="IXR", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    errors.install(app)

    @app.get("/api/health")
    def health(request: Request):
        with request.app.state.db.read() as s:
            s.execute(text("SELECT 1"))
        return {"status": "ok"}

    return Gate(app, cfg.panel)
