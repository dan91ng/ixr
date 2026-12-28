"""/api/admin: what the (still very plain) admin page uses.

Changes are applied before the answer is sent; `applied` says what happened: none / users / restart.
Queued jobs with a number to poll (spec section 6) come with stage 3.
"""
from typing import Annotated, Any

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from ixr import __version__, manage, subscription, vmess
from ixr.db.models import Grant, Line, Node, Pool, Port, User
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.settings import store
from ixr.settings.registry import SETTINGS
from ixr.xray.render import user_status

router = APIRouter(prefix="/api/admin")
# The rest of the registry gets its page in stage 5.
SHOWN_SETTINGS = ["system.panel_name", "system.public_url", "entry.ixr_address", "entry.ix_address", "entry.ix_port"]


def _change(request: Request, work) -> dict[str, Any]:
    result, mode = request.app.state.applier.change(work)
    return {"id": getattr(result, "id", None), "applied": mode, "problem": request.app.state.applier.problem}


@router.get("/overview")
def overview(request: Request):
    st = request.app.state
    with st.db.read() as s:
        grants = dict(s.execute(select(Grant.line_id, func.count()).where(Grant.active, Grant.kind == "line")
                                .group_by(Grant.line_id)).all())
        port_grants = dict(s.execute(select(Grant.port_id, func.count()).where(Grant.active, Grant.kind == "port")
                                     .group_by(Grant.port_id)).all())
        lines = {x.node_id: x for x in s.scalars(select(Line).where(Line.deleted_at.is_(None), Line.enabled))}
        nodes = []
        for n in s.scalars(select(Node).where(Node.deleted_at.is_(None)).order_by(Node.name)):
            line = lines.get(n.id)
            # The UUID is left out here and fetched only when asked for (F-10).
            nodes.append({"id": n.id, "name": n.name, "enabled": n.enabled, "address": n.address, "port": n.port,
                          "network": n.params["network"], "tls": n.params["tls"], "probe_port": n.probe_port,
                          "line_id": line.id if line else None, "grants": grants.get(line.id, 0) if line else 0})
        ports = [{"id": p.id, "port": p.port, "alias": p.alias, "enabled": p.enabled, "outlet_type": p.outlet_type,
                  "outlet_id": p.outlet_node_id or p.outlet_pool_id, "grants": port_grants.get(p.id, 0)}
                 for p in s.scalars(select(Port).where(Port.deleted_at.is_(None)).order_by(Port.port))]
        pools = [{"id": p.id, "name": p.name} for p in s.scalars(select(Pool).order_by(Pool.id))]
        values = store.get_many(s, SHOWN_SETTINGS)
        users = s.scalar(select(func.count()).select_from(User).where(User.deleted_at.is_(None), User.kind == "normal"))
    return {"version": __version__, "csrf": request.state.csrf, "problem": st.applier.problem, "nodes": nodes, "ports": ports,
            "pools": pools, "user_count": users,
            "settings": [{"key": k, "label": SETTINGS[k].label, "help": SETTINGS[k].help, "value": v,
                          "number": k == "entry.ix_port"} for k, v in values.items()]}


@router.put("/settings")
def settings(request: Request, changes: Annotated[dict[str, Any], Body()]):
    if extra := [k for k in changes if k not in SHOWN_SETTINGS]:
        raise ApiError(422, "invalid_setting", "这里不能修改这个设置", extra[0])
    return _change(request, lambda s: manage.save_settings(s, request.app.state.cfg, changes))


# ---------- nodes and lines ----------
class LinkIn(BaseModel):
    link: str


@router.post("/nodes/parse")
def parse_node(body: LinkIn):
    """Turns a vmess:// link into form fields. Nothing is saved, so the administrator sees what will be."""
    try:
        node, notes = vmess.parse(body.link)
    except ValueError as e:
        raise ApiError(422, "invalid_link", str(e), "link") from None
    return {"node": node, "notes": notes}


@router.get("/nodes/{node_id}")
def one_node(request: Request, node_id: int):
    with request.app.state.db.read() as s:
        n = manage._get(s, Node, node_id, "节点")
        return {"name": n.name, "address": n.address, "port": n.port, "enabled": n.enabled,
                "probe_port": n.probe_port, **n.params}


@router.post("/nodes")
def add_node(request: Request, body: NodeIn):
    return _change(request, lambda s: manage.save_node(s, request.app.state.cfg, body))


@router.put("/nodes/{node_id}")
def edit_node(request: Request, node_id: int, body: NodeIn):
    return _change(request, lambda s: manage.save_node(s, request.app.state.cfg, body, node_id))


@router.delete("/nodes/{node_id}")
def delete_node(request: Request, node_id: int, confirm: bool = False):
    return _change(request, lambda s: manage.delete_node(s, node_id, confirm))


class LineIn(BaseModel):
    enabled: bool


@router.put("/nodes/{node_id}/line")
def line(request: Request, node_id: int, body: LineIn, confirm: bool = False):
    return _change(request, lambda s: manage.set_line(s, node_id, body.enabled, confirm))


# ---------- ports ----------
@router.post("/ports")
def add_port(request: Request, body: PortIn):
    return _change(request, lambda s: manage.save_port(s, request.app.state.cfg, body))


@router.put("/ports/{port_id}")
def edit_port(request: Request, port_id: int, body: PortIn):
    return _change(request, lambda s: manage.save_port(s, request.app.state.cfg, body, port_id))


@router.delete("/ports/{port_id}")
def delete_port(request: Request, port_id: int, confirm: bool = False):
    return _change(request, lambda s: manage.delete_port(s, port_id, confirm))


# ---------- users ----------
@router.get("/users")
def users(request: Request, q: str = "", page: int = 1):
    with request.app.state.db.read() as s:
        size = store.get(s, "ui.page_size")
        where = (User.deleted_at.is_(None), User.kind == "normal", manage.search(q))
        total = s.scalar(select(func.count()).select_from(User).where(*where))
        rows = s.scalars(select(User).where(*where).order_by(User.username, User.id)
                         .limit(size).offset((max(1, page) - 1) * size)).all()
        counts = dict(s.execute(select(Grant.user_id, func.count()).where(Grant.active, Grant.user_id.in_([u.id for u in rows]))
                                .group_by(Grant.user_id)).all())
        now = utcnow()
        return {"total": total, "page_size": size, "users": [
            {"id": u.id, "username": u.username, "display_name": u.display_name, "status": user_status(u, now),
             "grants": counts.get(u.id, 0)} for u in rows]}


@router.get("/users/{user_id}")
def one_user(request: Request, user_id: int):
    with request.app.state.db.read() as s:
        u = manage._get(s, User, user_id, "用户")
        grants = s.scalars(select(Grant).where(Grant.user_id == u.id, Grant.active).order_by(Grant.id)).all()
        base, note, links = store.get(s, "system.public_url"), None, {}
        try:
            links = {e.grant_id: {"name": e.name, "link": e.link} for e in subscription.entries(s, u)}
        except subscription.NotReady as e:
            note = str(e)
        if not base:
            note = note or "还没有填写面板公网地址"
        return {"id": u.id, "username": u.username, "display_name": u.display_name, "enabled": u.enabled, "note": note,
                "port_ids": [g.port_id for g in grants if g.kind == "port"],
                "line_ids": [g.line_id for g in grants if g.kind == "line"],
                "subscriptions": {f: subscription.url(base, u, f) for f in ("v2ray", "surge")} if base else {},
                "grants": [{"id": g.id, "target": g.target_name, "kind": g.kind, **links.get(g.id, {})} for g in grants]}


@router.post("/users")
def add_user(request: Request, body: UserIn):
    return _change(request, lambda s: manage.save_user(s, body))


@router.put("/users/{user_id}")
def edit_user(request: Request, user_id: int, body: UserIn):
    return _change(request, lambda s: manage.save_user(s, body, user_id))


@router.delete("/users/{user_id}")
def delete_user(request: Request, user_id: int):
    return _change(request, lambda s: manage.delete_user(s, user_id))


@router.post("/users/{user_id}/token")
def reset_token(request: Request, user_id: int):
    return _change(request, lambda s: manage.reset_token(s, user_id))


class UuidIn(BaseModel):
    uuid: str | None = None


@router.post("/grants/{grant_id}/uuid")
def new_uuid(request: Request, grant_id: int, body: UuidIn):
    return _change(request, lambda s: manage.new_uuid(s, grant_id, body.uuid))
