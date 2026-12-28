"""One error format for the whole API: code, Chinese message, field."""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from ixr.settings.registry import SettingError
from ixr.xray.runtime import XrayError

log = logging.getLogger("ixr")
MESSAGES = {404: ("not_found", "没有找到"), 413: ("too_large", "提交的内容太大"),
            405: ("method_not_allowed", "不支持这种请求方式")}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.field = status, code, message, field


def _reply(status: int, code: str, message: str, field: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "field": field}}, status_code=status)


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, e: ApiError):
        return _reply(e.status, e.code, e.message, e.field)

    @app.exception_handler(SettingError)
    async def _setting(_: Request, e: SettingError):
        return _reply(422, "invalid_setting", str(e), e.key)

    @app.exception_handler(XrayError)
    async def _xray(_: Request, e: XrayError):
        log.warning("没有保存：%s", e)
        return _reply(409, "xray_refused", f"没有保存。{e}")

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, e: RequestValidationError):
        # Only the field name: the default answer would echo the submitted value, passwords included.
        loc = [str(x) for x in e.errors()[0]["loc"] if x not in ("body", "query", "path")]
        return _reply(422, "invalid_input", "提交的内容格式不对", ".".join(loc) or None)

    @app.exception_handler(HTTPException)
    async def _http(_: Request, e: HTTPException):
        return _reply(e.status_code, *MESSAGES.get(e.status_code, ("http_error", "请求失败")))

    @app.exception_handler(Exception)
    async def _crash(request: Request, e: Exception):
        return _reply(500, "internal_error", "服务器内部错误，详情见日志")
