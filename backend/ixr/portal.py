"""/api/portal: what a user sees after signing in (F-70 to F-72)."""
from datetime import date

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from ixr import audit, auth, history, manage, subscription
from ixr.auth import PasswordIn
from ixr.db.models import Grant, Tutorial, TutorialImage, User
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store
from ixr.xray.render import user_status

router = APIRouter(prefix="/api/portal", dependencies=[Depends(auth.user_only)])


@router.get("/me")
def me(request: Request):
    with request.app.state.db.read() as s:
        u = s.get_one(User, request.state.person.id)
        status = user_status(u, utcnow())
        conf = store.get_many(s, ["system.panel_name", "system.timezone", "system.public_url", "security.password_min"])
        grants = dict(s.execute(select(Grant.kind, func.count()).where(Grant.active, Grant.user_id == u.id)
                                .group_by(Grant.kind)).all())
        answer = {
            "csrf": request.state.session.csrf_token, "panel_name": conf["system.panel_name"],
            "timezone": conf["system.timezone"], "password_min": conf["security.password_min"],
            "username": u.username, "display_name": u.display_name, "status": status, "used_bytes": u.period_up + u.period_down,
            "quota_bytes": u.quota_bytes, "expires_at": u.expires_at, "next_reset_at": u.next_reset_at,
            "last_login_at": u.last_login_at, "port_count": grants.get("port", 0), "line_count": grants.get("line", 0),
            "nodes": [], "subscriptions": {}, "tutorials": [], "note": None}
        if status != "active":  # no way in, so no links either (F-71)
            return answer
        try:
            answer["nodes"] = [{"id": e.grant_id, "kind": e.kind, "name": e.name, "address": e.address, "port": e.port,
                                "uuid": e.uuid, "link": e.link} for e in subscription.entries(s, u)]
        except subscription.NotReady:
            answer["note"] = "管理员还没有完成连接设置，节点暂时不可用。"
        answer["subscriptions"] = subscription.urls(conf["system.public_url"], u)
        shown = s.scalars(select(Tutorial).where(Tutorial.enabled).order_by(Tutorial.sort_order, Tutorial.id))
        answer["tutorials"] = [{"id": t.id, "title": t.title, "platform": t.platform, "body": t.body, "downloads": t.downloads}
                               for t in shown]
        return answer


@router.get("/history")
def own_history(request: Request, range: str = "7d", since: date | None = None, until: date | None = None):
    """Only what this user has used (N-01)."""
    return history.look(request, "user", request.state.person.id, range, since, until)


class ProfileIn(PasswordIn):
    display_name: str


@router.put("/profile")
def profile(request: Request, body: ProfileIn):
    auth.check_current(request, body)
    with request.app.state.db.write() as s:
        u = s.get_one(User, request.state.person.id)
        name = manage.visible_name("display_name", "显示名称", body.display_name)
        if name == u.display_name and not body.new_password:
            raise ApiError(422, "nothing_changed", "没有需要保存的修改")
        with audit.watch(s) as changes:
            u.display_name = name
            if body.new_password:
                auth.set_password(s, u, auth.new_password(s, "new_password", body.new_password), keep=request.state.session.id)
        audit.record(s, request.state.actor, "profile_updated", u, changes=changes)
    return {"ok": True}


@router.get("/tutorials/{tutorial_id}/images/{name}")
def tutorial_image(request: Request, tutorial_id: int, name: str):
    with request.app.state.db.read() as s:
        found = s.scalar(select(TutorialImage).join(Tutorial, Tutorial.id == TutorialImage.tutorial_id).where(
            Tutorial.enabled, TutorialImage.tutorial_id == tutorial_id, TutorialImage.name == name))
    if found is None:
        raise ApiError(404, "not_found", "没有找到")
    return Response(found.data, media_type=found.mime, headers={"Cache-Control": "private, max-age=86400"})
