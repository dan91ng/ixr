"""/api/admin, the parts that are not about routing or users: two-step sign-in, records and backups."""
import csv
import io
import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from ixr import audit, auth, backup, totp
from ixr.auth import PasswordIn
from ixr.db.models import Admin, AuditLog, Backup, BackupKey, LoginSession
from ixr.errors import ApiError
from ixr.manage import like
from ixr.settings import store

router = APIRouter(prefix="/api/admin", dependencies=[Depends(auth.admin_only)])


# ---------- two-step sign-in ----------
class SecondIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    code: str = ""  # needed when it is switched on already


class CodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str


SETUP_SECONDS = 900


def _confirm_identity(request: Request, body: SecondIn) -> Admin:
    person = auth.check_password(request, auth.ADMIN, request.state.person.username, body.current_password,
                                 wrong=ApiError(422, "wrong_password", "当前密码不正确", "current_password"),
                                 action="admin_password_refused")
    if person.totp_enabled:
        auth.check_code(request, person, body.code, wrong=ApiError(422, "wrong_code", "验证码不正确，或已经用过", "code"),
                        action="admin_totp_refused")
    return person


@router.post("/totp/begin")
def totp_begin(request: Request, body: SecondIn):
    """Nothing is saved yet: a code from the app has to prove first that scanning worked."""
    person = _confirm_identity(request, body)
    waiting, now = request.app.state.totp_waiting, time.monotonic()
    for k in [k for k, (_, until) in waiting.items() if until < now]:
        waiting.pop(k, None)
    key = totp.new_key()
    waiting[request.state.session.id] = key, now + SETUP_SECONDS
    with request.app.state.db.read() as s:
        name = store.get(s, "system.panel_name")
    return {"secret": totp.typed_form(key), "uri": totp.uri(key, name, person.username)}


@router.post("/totp/confirm")
def totp_confirm(request: Request, body: CodeIn):
    st, mine = request.app.state, request.state.session.id
    key, until = st.totp_waiting.get(mine, (b"", 0.0))
    if until < time.monotonic():
        raise ApiError(409, "start_again", "等待时间太长，请重新开始设置")
    if (step := totp.matching_step(key, body.code.strip().replace(" ", ""), None)) is None:
        raise ApiError(422, "wrong_code", "验证码不正确。请确认手机的时间是准确的", "code")
    with st.db.write() as s:
        admin = s.get_one(Admin, request.state.person.id)
        codes = totp.switch_on(s, st.master_key(), admin, key, step)
        # Whoever signed in with the password alone has to do it again.
        s.execute(delete(LoginSession).where(LoginSession.admin_id == admin.id, LoginSession.id != mine))
        audit.record(s, request.state.actor, "admin_totp_on", admin)
    st.totp_waiting.pop(mine, None)
    return {"recovery_codes": codes}


@router.post("/totp/off")
def totp_off(request: Request, body: SecondIn):
    person = _confirm_identity(request, body)
    with request.app.state.db.write() as s:
        admin = s.get_one(Admin, person.id)
        totp.switch_off(s, admin)
        audit.record(s, request.state.actor, "admin_totp_off", admin)
    return {"ok": True}


@router.post("/totp/recovery-codes")
def totp_recovery_codes(request: Request, body: SecondIn):
    person = _confirm_identity(request, body)
    if not person.totp_enabled:
        raise ApiError(409, "totp_is_off", "还没有启用两步验证")
    with request.app.state.db.write() as s:
        admin = s.get_one(Admin, person.id)
        codes = totp.new_recovery_codes(s, admin)
        audit.record(s, request.state.actor, "admin_recovery_codes", admin)
    return {"recovery_codes": codes}


# ---------- server.toml ----------
SERVER = {
    "panel.listen_host": "监听地址", "panel.listen_port": "监听端口", "panel.trusted_proxies": "可信代理",
    "panel.discover_proxy": "识别代理模式", "storage.data_dir": "数据目录", "storage.backup_dir": "备份目录",
    "storage.secret_key_file": "主密钥文件", "log.level": "日志级别", "xray.binary": "Xray 程序", "xray.config": "Xray 配置文件",
    "xray.service": "Xray 服务名", "xray.api": "Xray 接口",
}


@router.get("/server")
def server(request: Request):
    """What the panel was started with (spec 5.6). Only to look at: whoever may change it has access to the server anyway."""
    values, out = request.app.state.cfg.model_dump(mode="json"), []
    for key, label in SERVER.items():
        section, name = key.split(".")
        v = values[section][name]
        text = ("是" if v else "否") if isinstance(v, bool) else ("、".join(v) or "无") if isinstance(v, list) else str(v)
        out.append({"key": key, "label": label, "value": text})
    return {"values": out}


# ---------- records ----------
class Wanted(BaseModel):
    """How the list and the file are narrowed down. Days are those of the system's time zone."""
    since: date | None = None
    until: date | None = None
    who: str = ""  # name or address
    what: str = ""  # name of the object
    action: str = ""
    result: str = ""  # ok / failed


Filter = Annotated[Wanted, Depends()]


def _where(w: Wanted, zone: ZoneInfo) -> list[Any]:
    def midnight(d: date) -> datetime:
        return datetime(d.year, d.month, d.day, tzinfo=zone)
    a, out = AuditLog, []
    if w.since:
        out.append(a.at >= midnight(w.since))
    if w.until:
        out.append(a.at < midnight(min(w.until, date(9998, 1, 1)) + timedelta(days=1)))
    if w.who.strip():
        out.append(or_(like(a.actor, w.who), like(a.ip, w.who)))
    if w.what.strip():
        out.append(like(a.target_name, w.what))
    if w.action:
        out.append(a.action == w.action)
    if w.result in ("ok", "failed"):
        out.append(a.success.is_(w.result == "ok"))
    return out


def _entry(r: audit.Reader, x: AuditLog) -> dict[str, Any]:
    return {"id": x.id, "at": x.at, "actor": x.actor, "ip": x.ip, "action": audit.ACTIONS.get(x.action, x.action),
            "target": f"{audit.TABLES.get(x.target_type, '')} {x.target_name}".strip() if x.target_name else "",
            "success": x.success, "lines": r.lines(x)}


@router.get("/audit")
def audit_list(request: Request, w: Filter, page: int = 1):
    with request.app.state.db.read() as s:
        conf = store.get_many(s, ["system.timezone", "ui.page_size", "stats.audit_days"])
        where, size = _where(w, ZoneInfo(conf["system.timezone"])), conf["ui.page_size"]
        rows = s.scalars(select(AuditLog).where(*where).order_by(AuditLog.id.desc())
                         .limit(size).offset((min(max(1, page), 10**6) - 1) * size)).all()
        used = s.scalars(select(AuditLog.action).distinct()).all()
        r = audit.Reader(s, conf["system.timezone"])
        return {"total": s.scalar(select(func.count()).select_from(AuditLog).where(*where)), "page_size": size,
                "days": conf["stats.audit_days"], "entries": [_entry(r, x) for x in rows],
                "actions": [{"value": k, "text": v} for k, v in audit.ACTIONS.items() if k in used]}


def _cell(v: Any) -> str:
    """Spreadsheets run cells that begin like a formula, and names are chosen by users."""
    text = str(v or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/audit.csv")
def audit_file(request: Request, w: Filter):
    db = request.app.state.db
    with db.read() as s:
        zone = store.get(s, "system.timezone")
    where = _where(w, ZoneInfo(zone))

    def batch(s: Session, before: int | None) -> list[AuditLog]:
        more = [] if before is None else [AuditLog.id < before]
        return list(s.scalars(select(AuditLog).where(*where, *more).order_by(AuditLog.id.desc()).limit(500)))

    def text() -> Iterator[str]:
        yield "\ufeff" + ",".join(("时间", "操作人", "来源 IP", "动作", "对象", "结果", "说明")) + "\r\n"  # the mark is for Excel
        last = None
        while True:
            with db.read() as s:  # a short look each time, so that nothing is held up by a slow download
                rows, r, out = batch(s, last), audit.Reader(s, zone), io.StringIO()
                for x in rows:
                    e = _entry(r, x)
                    csv.writer(out).writerow(map(_cell, (r.time(x.at), e["actor"], e["ip"], e["action"], e["target"],
                                                         "成功" if x.success else "失败", "\n".join(e["lines"]))))
            if not rows:
                return
            last = rows[-1].id
            yield out.getvalue()
    return StreamingResponse(text(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="ixr-records.csv"'})


# ---------- backups ----------
def backup_state(request: Request, s: Session) -> dict[str, Any]:
    """For the reminder on every page."""
    return {"ready": s.scalar(select(BackupKey.id).limit(1)) is not None,
            "last_at": s.scalar(select(func.max(Backup.created_at))), "problem": request.app.state.backups.problem}


@router.get("/backups")
def backups(request: Request):
    with request.app.state.db.read() as s:
        rows = s.scalars(select(Backup).order_by(Backup.created_at.desc(), Backup.id.desc())).all()
        return {**backup_state(request, s), "password_set_at": s.scalar(select(BackupKey.created_at)),
                "password_min": backup.PASSWORD_MIN,
                "backups": [{"id": b.id, "filename": b.filename, "size": b.size, "automatic": b.automatic, "sha256": b.sha256,
                             "created_at": b.created_at} for b in rows]}


@router.post("/backups/password")
def backup_password(request: Request, body: PasswordIn):
    if body.new_password == body.current_password:
        raise ApiError(422, "invalid_input", "备份密码不要和登录密码相同", "new_password")
    if not backup.PASSWORD_MIN <= len(body.new_password) <= 200:
        raise ApiError(422, "invalid_input", f"备份密码需要 {backup.PASSWORD_MIN} 到 200 位", "new_password")
    auth.check_current(request, body)
    request.app.state.backups.set_password(request.state.actor, body.new_password)
    return {"ok": True}


@router.post("/backups")
def backup_now(request: Request):
    return {"id": request.app.state.backups.create(request.state.actor).id}


@router.get("/backups/{backup_id}/file")
def backup_file(request: Request, backup_id: int):
    with request.app.state.db.write() as s:
        b, path = request.app.state.backups.file(s, backup_id)
        audit.record(s, request.state.actor, "backup_downloaded", b)
    return FileResponse(path, media_type="application/octet-stream", filename=b.filename)


@router.delete("/backups/{backup_id}")
def backup_delete(request: Request, backup_id: int):
    request.app.state.backups.delete(request.state.actor, backup_id)
    return {"ok": True}
