"""/api/admin: everything the administrator's pages use. Only with an administrator's session (auth.py).

Every change of the configuration or of users takes `?apply=`: now; later (save only, apply together with others); or
nothing, which answers 409 `restart_needed` without saving if people would be disconnected. `applied` in the answer:
none / users / saved / restart. With `restart` the status is 202 and `job` is the number to poll at /jobs/{id}.
"""
from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from ixr import (
    __version__,
    audit,
    auth,
    history,
    manage,
    monitor,
    revisions,
    routing,
    subscription,
    system,
    totp,
    traffic,
    vmess,
)
from ixr.auth import PasswordIn
from ixr.db.models import (
    Admin,
    ConfigRevision,
    DnsServer,
    Grant,
    Job,
    Line,
    Node,
    NodeStatus,
    NodeTest,
    Pool,
    PoolMember,
    Port,
    Rule,
    TrafficCounter,
    User,
)
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.routing import DnsIn, OrderIn, PoolIn, RuleIn
from ixr.settings import store
from ixr.settings.registry import GROUPS, SETTINGS
from ixr.xray.render import user_status

router = APIRouter(prefix="/api/admin", dependencies=[Depends(auth.admin_only)])


def _change(request: Request, action: str, work, summary) -> JSONResponse:
    when = request.query_params.get("apply", "ask")
    if when not in ("ask", "now", "later"):
        raise ApiError(422, "invalid_input", "apply 只能是 now 或 later", "apply")
    applier, actor = request.app.state.applier, request.state.actor

    def audited(s: Session):
        s.flush()
        with audit.watch(s) as changes:
            value = work(s)
        text = summary if isinstance(summary, str) else summary(value)
        audit.record(s, actor, action, value, summary=text, changes=changes)
        return value
    done = applier.change(audited, summary, actor=actor.name, when=when)
    answer = {"id": getattr(done.value, "id", None), "applied": done.mode, "job": done.job, "problem": applier.problem}
    return JSONResponse(answer, 202 if done.job else 200)


@router.get("/me")
def me(request: Request):
    with request.app.state.db.read() as s:
        conf = store.get_many(s, ["system.panel_name", "system.timezone", "system.monitor_url", "security.password_min"])
        codes = totp.recovery_codes_left(s, request.state.person)
    return {"username": request.state.person.username, "csrf": request.state.session.csrf_token, "version": __version__,
            "panel_name": conf["system.panel_name"], "timezone": conf["system.timezone"],
            "monitor_url": conf["system.monitor_url"], "password_min": conf["security.password_min"],
            "totp": request.state.person.totp_enabled, "recovery_codes": codes}


@router.post("/password")
def change_password(request: Request, body: PasswordIn):
    auth.check_current(request, body)
    with request.app.state.db.write() as s:
        hashed = auth.new_password(s, "new_password", body.new_password)
        person = s.get_one(Admin, request.state.person.id)
        auth.set_password(s, person, hashed, keep=request.state.session.id)
        audit.record(s, request.state.actor, "admin_password_changed", person)
    return {"ok": True}


@router.get("/overview")
def overview(request: Request):
    st = request.app.state
    with st.db.read() as s:
        grants = dict(s.execute(select(Grant.line_id, func.count()).where(Grant.active, Grant.kind == "line")
                                .group_by(Grant.line_id)).all())
        port_grants = dict(s.execute(select(Grant.port_id, func.count()).where(Grant.active, Grant.kind == "port")
                                     .group_by(Grant.port_id)).all())
        moved = {(c.dimension, c.object_id): c.total_up + c.total_down for c in s.scalars(select(TrafficCounter))}
        lines = {x.node_id: x for x in s.scalars(select(Line).where(Line.deleted_at.is_(None), Line.enabled))}
        status = {x.node_id: x for x in s.scalars(select(NodeStatus))}
        members: dict[int, list[int]] = defaultdict(list)
        for m in s.scalars(select(PoolMember)):
            members[m.pool_id].append(m.node_id)
        nodes, tests = [], _tests(s)
        for n in s.scalars(select(Node).where(Node.deleted_at.is_(None)).order_by(Node.name)):
            line = lines.get(n.id)
            # The UUID is left out here and fetched only when asked for (F-10).
            nodes.append({"id": n.id, "name": n.name, "enabled": n.enabled, "address": n.address, "port": n.port,
                          "network": n.params["network"], "tls": n.params["tls"], "probe_port": n.probe_port,
                          "line_id": line.id if line else None, "grants": grants.get(line.id, 0) if line else 0,
                          "line_name": line.display_name if line else None, "line_order": line.sort_order if line else 0,
                          "status": _status(n, status.get(n.id)),
                          "test": tests.get(n.id) if n.enabled else None,
                          "traffic": moved.get(("node", n.id), 0)})
        ports = [{"id": p.id, "port": p.port, "alias": p.alias, "enabled": p.enabled, "outlet_type": p.outlet_type,
                  "outlet_id": p.outlet_node_id or p.outlet_pool_id, "grants": port_grants.get(p.id, 0),
                  "sniffing": p.sniffing, "sniff_route_only": p.sniff_route_only,
                  "traffic": moved.get(("port", p.id), 0)}
                 for p in s.scalars(select(Port).where(Port.deleted_at.is_(None)).order_by(Port.port))]
        pools = [{"id": p.id, "name": p.name, "keyword": p.keyword, "is_system": p.is_system, "member_ids": members[p.id],
                  "fallback_node_id": p.fallback_node_id, "test_url": p.test_url}
                 for p in s.scalars(select(Pool).order_by(Pool.id))]
        rules = [{"id": r.id, "port_id": r.port_id, "name": r.name, "enabled": r.enabled, "match_all": r.match_all,
                  "domains": r.domains, "ips": r.ips, "outlet_type": r.outlet_type,
                  "outlet_id": r.outlet_node_id or r.outlet_pool_id, "outlet_ip": r.outlet_ip}
                 for r in s.scalars(select(Rule).order_by(Rule.sort_order, Rule.id))]
        dns = [{"id": d.id, "address": d.address, "domains": d.domains, "skip_fallback": d.skip_fallback, "enabled": d.enabled,
                "outlet_type": d.outlet_type, "outlet_id": d.outlet_node_id or d.outlet_pool_id}
               for d in s.scalars(select(DnsServer).order_by(DnsServer.sort_order, DnsServer.id))]
        values = store.get_all(s)
        backup = system.backup_state(request, s)
        users = s.scalar(select(func.count()).select_from(User).where(User.deleted_at.is_(None), User.kind == "normal"))
        waiting = revisions.pending(s)
        job = s.scalar(select(Job.id).where(Job.queue == "config", Job.state.in_(("queued", "running"))).order_by(Job.id.desc()))
    return {"problem": st.applier.problem, "waiting": waiting, "job": job, "backup": backup,
            "nodes": nodes, "ports": ports, "rules": rules, "dns": dns, "local_ips": routing.local_ips(),
            "pools": pools, "user_count": users, "traffic": sum(v for (d, _), v in moved.items() if d == "port"),
            "settings": [{"key": k, "group": GROUPS[SETTINGS[k].group], "label": SETTINGS[k].label, "help": SETTINGS[k].help,
                          "optional": SETTINGS[k].optional, "value": v, **SETTINGS[k].form} for k, v in values.items()]}


def _status(n: Node, st: NodeStatus | None) -> dict[str, Any] | None:
    if st is None or not n.enabled or st.fingerprint != monitor.fingerprint(n):
        return None  # nothing measured yet with the present settings
    return {k: getattr(st, k) for k in ("state", "state_since", "latency_ms", "checked_at", "resolved_ip", "exit_ip", "exit_ms",
                                        "exit_checked_at")}


def _tests(s: Session) -> dict[int, dict[str, Any]]:
    """Per node: the latest test, and how many of the last 24 hours worked. When everything failed at once does not count."""
    now = utcnow()
    worked = func.sum(cast(NodeTest.ok, Integer))  # without the cast the sum comes back as True
    counted = {i: (n, ok) for i, n, ok in s.execute(
        select(NodeTest.node_id, func.count(), worked).where(
            NodeTest.pool_id.is_(None), NodeTest.doubtful.is_(False), NodeTest.at > now - timedelta(days=1))
        .group_by(NodeTest.node_id))}
    # The last 24 hours of the clock: which part of the tests worked, or nothing when there were none.
    hours = [f"{now - timedelta(hours=h):%Y-%m-%d %H}" for h in range(23, -1, -1)]
    hour = func.strftime("%Y-%m-%d %H", NodeTest.at)
    hourly = {(i, h): ok / n for i, h, n, ok in s.execute(
        select(NodeTest.node_id, hour, func.count(), worked).where(
            NodeTest.pool_id.is_(None), NodeTest.doubtful.is_(False), NodeTest.at > now - timedelta(days=1))
        .group_by(NodeTest.node_id, hour))}
    last = select(func.max(NodeTest.id)).where(NodeTest.pool_id.is_(None)).group_by(NodeTest.node_id)
    out = {}
    for t in s.scalars(select(NodeTest).where(NodeTest.id.in_(last))):
        n, ok = counted.get(t.node_id, (0, 0))
        out[t.node_id] = {"ok": t.ok, "ms": t.ms, "at": t.at, "count": n, "rate": ok / n * 100 if n else None,
                          "hours": [hourly.get((t.node_id, h)) for h in hours]}
    return out


@router.put("/settings")
def settings(request: Request, changes: Annotated[dict[str, Any], Body()]):
    return _change(request, "settings_changed", lambda s: manage.save_settings(
        s, request.app.state.cfg, changes, request.state.actor.name), "修改设置")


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
                "probe_port": n.probe_port, "test_url": n.test_url or "", **n.params}


@router.get("/nodes/{node_id}/tests")
def node_tests(request: Request, node_id: int):
    """The latest results, newest first (N-04)."""
    with request.app.state.db.read() as s:
        n = manage._get(s, Node, node_id, "节点")
        pools = {p.id: p for p in s.scalars(select(Pool))}
        rows = s.scalars(select(NodeTest).where(NodeTest.node_id == n.id).order_by(NodeTest.id.desc()).limit(200))
        return {"name": n.name, "url": n.test_url or store.get(s, "health.test_url"), "days": store.get(s, "stats.test_days"),
                "tests": [{"id": t.id, "at": t.at, "ok": t.ok, "ms": t.ms, "problem": t.problem, "doubtful": t.doubtful,
                           "pool": pools[t.pool_id].name if t.pool_id else None}
                          for t in rows if t.pool_id is None or t.pool_id in pools]}


@router.get("/nodes/{node_id}/link")
def node_link(request: Request, node_id: int):
    with request.app.state.db.read() as s:
        n = manage._get(s, Node, node_id, "节点")
        return {"link": vmess.node_link(n.name, n.address, n.port, n.params)}


@router.post("/nodes")
def add_node(request: Request, body: NodeIn):
    return _change(request, "node_added", lambda s: manage.save_node(s, request.app.state.cfg, body),
                   lambda n: f"新增节点“{n.name}”")


@router.put("/nodes/{node_id}")
def edit_node(request: Request, node_id: int, body: NodeIn):
    return _change(request, "node_changed", lambda s: manage.save_node(s, request.app.state.cfg, body, node_id),
                   lambda n: f"修改节点“{n.name}”")


@router.delete("/nodes/{node_id}")
def delete_node(request: Request, node_id: int, confirm: bool = False):
    return _change(request, "node_deleted", lambda s: manage.delete_node(s, node_id, confirm), lambda n: f"删除节点“{n.name}”")


class LineIn(BaseModel):
    enabled: bool


@router.put("/nodes/{node_id}/line")
def line(request: Request, node_id: int, body: LineIn, confirm: bool = False):
    return _change(request, "line_changed", lambda s: manage.set_line(s, node_id, body.enabled, confirm),
                   lambda n: f"{'开通' if body.enabled else '关闭'}线路“{n.name}”")


class LineNameIn(BaseModel):
    name: str


@router.put("/lines/{line_id}")
def rename_line(request: Request, line_id: int, body: LineNameIn):
    return _change(request, "line_renamed", lambda s: manage.rename_line(s, line_id, body.name),
                   lambda n: f"修改线路名称，节点“{n.name}”")


@router.put("/lines-order")
def order_lines(request: Request, body: OrderIn):
    return _change(request, "lines_ordered", lambda s: manage.order_lines(s, body.ids), "调整线路顺序")


class ProbeIn(BaseModel):
    node_id: int | None = None  # empty: all


@router.post("/probe", status_code=202)
def probe(request: Request, body: ProbeIn):
    """Measures through the nodes in the background; poll /jobs/{id}."""
    return {"job": request.app.state.monitor.request(request.state.actor.name, body.node_id)}


# ---------- rules and pools ----------
@router.post("/rules")
def add_rule(request: Request, body: RuleIn):
    return _change(request, "rule_added", lambda s: routing.save_rule(s, body), lambda r: f"新增规则“{r.name}”")


@router.put("/rules/{rule_id}")
def edit_rule(request: Request, rule_id: int, body: RuleIn):
    return _change(request, "rule_changed", lambda s: routing.save_rule(s, body, rule_id), lambda r: f"修改规则“{r.name}”")


@router.delete("/rules/{rule_id}")
def delete_rule(request: Request, rule_id: int):
    return _change(request, "rule_deleted", lambda s: routing.delete_rule(s, rule_id), lambda r: f"删除规则“{r.name}”")


@router.put("/rules-order")
def order_rules(request: Request, body: OrderIn):
    return _change(request, "rules_ordered", lambda s: routing.order_rules(s, body), "调整规则顺序")


@router.post("/pools")
def add_pool(request: Request, body: PoolIn):
    return _change(request, "pool_added", lambda s: routing.save_pool(s, body), lambda p: f"新增自动池“{p.name}”")


@router.put("/pools/{pool_id}")
def edit_pool(request: Request, pool_id: int, body: PoolIn):
    return _change(request, "pool_changed", lambda s: routing.save_pool(s, body, pool_id), lambda p: f"修改自动池“{p.name}”")


@router.delete("/pools/{pool_id}")
def delete_pool(request: Request, pool_id: int):
    return _change(request, "pool_deleted", lambda s: routing.delete_pool(s, pool_id), lambda p: f"删除自动池“{p.name}”")


# ---------- DNS servers ----------
@router.post("/dns")
def add_dns(request: Request, body: DnsIn):
    return _change(request, "dns_added", lambda s: routing.save_dns(s, body), lambda d: f"新增 DNS 服务器 {d.address}")


@router.put("/dns/{dns_id}")
def edit_dns(request: Request, dns_id: int, body: DnsIn):
    return _change(request, "dns_changed", lambda s: routing.save_dns(s, body, dns_id), lambda d: f"修改 DNS 服务器 {d.address}")


@router.delete("/dns/{dns_id}")
def delete_dns(request: Request, dns_id: int):
    return _change(request, "dns_deleted", lambda s: routing.delete_dns(s, dns_id), lambda d: f"删除 DNS 服务器 {d.address}")


@router.put("/dns-order")
def order_dns(request: Request, body: OrderIn):
    return _change(request, "dns_ordered", lambda s: routing.order_dns(s, body), "调整 DNS 服务器顺序")


# ---------- ports ----------
@router.post("/ports")
def add_port(request: Request, body: PortIn):
    return _change(request, "port_added", lambda s: manage.save_port(s, request.app.state.cfg, body),
                   lambda p: f"新增端口“{p.alias}”")


@router.put("/ports/{port_id}")
def edit_port(request: Request, port_id: int, body: PortIn):
    return _change(request, "port_changed", lambda s: manage.save_port(s, request.app.state.cfg, body, port_id),
                   lambda p: f"修改端口“{p.alias}”")


@router.delete("/ports/{port_id}")
def delete_port(request: Request, port_id: int, confirm: bool = False):
    return _change(request, "port_deleted", lambda s: manage.delete_port(s, port_id, confirm), lambda p: f"删除端口“{p.alias}”")


# ---------- users ----------
def _rows(s: Session, users: list[User]) -> list[dict[str, Any]]:
    """What the list shows. The number of queries does not depend on the number of users (F-66)."""
    counts = {(uid, kind): n for uid, kind, n in s.execute(
        select(Grant.user_id, Grant.kind, func.count()).where(Grant.active, Grant.user_id.in_([u.id for u in users]))
        .group_by(Grant.user_id, Grant.kind))}
    now = utcnow()
    return [{"id": u.id, "username": u.username, "display_name": u.display_name, "status": user_status(u, now),
             "used_bytes": u.period_up + u.period_down, "quota_bytes": u.quota_bytes, "expires_at": u.expires_at,
             "port_count": counts.get((u.id, "port"), 0), "line_count": counts.get((u.id, "line"), 0)} for u in users]


NORMAL = (User.deleted_at.is_(None), User.kind == "normal")
SYSTEM = (User.deleted_at.is_(None), User.kind == "system")  # keep credentials from before there were user accounts


@router.get("/users-summary")
def users_summary(request: Request):
    with request.app.state.db.read() as s:
        by_status = dict(s.execute(select(User.status, func.count()).where(*NORMAL).group_by(User.status)).all())
        grants = dict(s.execute(select(Grant.kind, func.count()).join(User, User.id == Grant.user_id).where(Grant.active, *NORMAL)
                                .group_by(Grant.kind)).all())
        return {"total": sum(by_status.values()), "active": by_status.get("active", 0),
                "port_grants": grants.get("port", 0), "line_grants": grants.get("line", 0)}


@router.get("/users")
def users(request: Request, q: str = "", page: int = 1):
    with request.app.state.db.read() as s:
        size = store.get(s, "ui.page_size")
        where = (*NORMAL, manage.search(q))
        total = s.scalar(select(func.count()).select_from(User).where(*where))
        rows = s.scalars(select(User).where(*where).order_by(User.username, User.id)
                         .limit(size).offset((max(1, page) - 1) * size)).all()
        others = s.scalars(select(User).where(*SYSTEM, manage.search(q)).order_by(User.id)).all()
        return {"total": total, "page_size": size, "users": _rows(s, rows), "system": _rows(s, others)}


@router.get("/users/{user_id}")
def one_user(request: Request, user_id: int):
    with request.app.state.db.read() as s:
        u = manage._get(s, User, user_id, "用户")
        grants = s.scalars(select(Grant).where(Grant.user_id == u.id, Grant.active).order_by(Grant.id)).all()
        base, note, links = store.get(s, "system.public_url"), None, {}
        zone = ZoneInfo(store.get(s, "system.timezone"))
        try:
            links = {e.grant_id: {"name": e.name, "link": e.link} for e in subscription.entries(s, u)}
        except subscription.NotReady as e:
            note = str(e)
        if not base:
            note = note or "还没有填写面板公网地址"
        return {**_rows(s, [u])[0], "enabled": u.enabled, "note": note, "system": u.kind == "system",
                "has_password": u.password_hash is not None,
                "created_at": u.created_at, "last_login_at": u.last_login_at,
                "expires_local": u.expires_at.astimezone(zone).strftime("%Y-%m-%dT%H:%M") if u.expires_at else None,
                "reset_mode": u.reset_mode, "reset_value": u.reset_value, "next_reset_at": u.next_reset_at,
                "total_bytes": u.total_up + u.total_down,
                "port_ids": [g.port_id for g in grants if g.kind == "port"],
                "line_ids": [g.line_id for g in grants if g.kind == "line"],
                "subscriptions": subscription.urls(base, u) if u.kind == "normal" else {},
                "grants": [{"id": g.id, "target": manage.target_name(s, g), "kind": g.kind,
                            "total_bytes": g.total_up + g.total_down,
                            **links.get(g.id, {})} for g in grants]}


@router.post("/users")
def add_user(request: Request, body: UserIn):
    return _change(request, "user_added", lambda s: manage.save_user(s, body), "新增用户")


@router.put("/users/{user_id}")
def edit_user(request: Request, user_id: int, body: UserIn):
    return _change(request, "user_changed", lambda s: manage.save_user(s, body, user_id), "修改用户")


@router.delete("/users/{user_id}")
def delete_user(request: Request, user_id: int):
    return _change(request, "user_deleted", lambda s: manage.delete_user(s, user_id), "删除用户")


@router.post("/users/{user_id}/token")
def reset_token(request: Request, user_id: int):
    return _change(request, "subscription_reset", lambda s: manage.reset_token(s, user_id), "重置订阅链接")


@router.post("/users/{user_id}/clear-usage")
def clear_usage(request: Request, user_id: int):
    return _change(request, "usage_cleared", lambda s: manage.clear_usage(s, user_id), "清零流量")


class UuidIn(BaseModel):
    uuid: str | None = None


@router.post("/grants/{grant_id}/uuid")
def new_uuid(request: Request, grant_id: int, body: UuidIn):
    return _change(request, "uuid_changed", lambda s: manage.new_uuid(s, grant_id, body.uuid), "更换 UUID")


# ---------- usage ----------
@router.get("/usage")
def usage(request: Request):
    """Totals since the beginning. Ports and nodes are counted on the wire, users by content, so they never agree (F-91)."""
    with request.app.state.db.read() as s:
        counters = {(c.dimension, c.object_id): c for c in s.scalars(select(TrafficCounter))}
        rules = dict(s.execute(select(Rule.port_id, func.count()).where(Rule.port_id.is_not(None)).group_by(Rule.port_id)).all())
        pools = {p.id: p.name for p in s.scalars(select(Pool))}
        nodes = {n.id: n for n in s.scalars(select(Node))}

        def line(dimension, i, **more):
            c = counters.get((dimension, i))
            return {"id": i, "up": c.total_up if c else 0, "down": c.total_down if c else 0, **more}

        def outlet(p):
            if p.outlet_type == "block":
                return "阻断"
            return nodes[p.outlet_node_id].name if p.outlet_type == "node" else pools.get(p.outlet_pool_id, "")
        ports = [line("port", p.id, port=p.port, name=p.alias, deleted=p.deleted_at is not None, rules=rules.get(p.id, 0),
                      outlet=outlet(p)) for p in s.scalars(select(Port).order_by(Port.port, Port.id))
                 if p.deleted_at is None or ("port", p.id) in counters]
        if ("port", traffic.IX_ENTRY) in counters:
            ports.append(line("port", traffic.IX_ENTRY, port=store.get(s, "entry.ix_port"), name="IX 共享入口", deleted=False,
                              rules=0, outlet="按线路"))
        people = s.scalars(select(User).where((User.deleted_at.is_(None)) | (User.total_up + User.total_down > 0))
                           .order_by((User.total_up + User.total_down).desc(), User.id).limit(200)).all()
        since = [c.since for c in counters.values()]
        return {"since": min(since) if since else None, "updated_at": request.app.state.applier.settled_at, "ports": ports,
                "nodes": [line("node", n.id, name=n.name, deleted=n.deleted_at is not None) for n in nodes.values()
                          if n.deleted_at is None or ("node", n.id) in counters],
                "users": [{"id": u.id, "name": u.display_name, "username": u.username, "deleted": u.deleted_at is not None,
                           "up": u.total_up, "down": u.total_down, "period": u.period_up + u.period_down} for u in people]}


@router.get("/usage/users/{user_id}")
def usage_of_user(request: Request, user_id: int):
    """By port and line; grants that were revoked and given again are added up."""
    with request.app.state.db.read() as s:
        rows: dict[tuple, dict[str, Any]] = defaultdict(lambda: {"up": 0, "down": 0, "active": False})
        for g in s.scalars(select(Grant).where(Grant.user_id == user_id).order_by(Grant.id)):
            r = rows[g.kind, g.port_id or g.line_id or g.target_name]
            r |= {"kind": g.kind, "name": manage.target_name(s, g), "up": r["up"] + g.total_up, "down": r["down"] + g.total_down,
                  "active": r["active"] or g.active}
        return {"grants": sorted(rows.values(), key=lambda r: -(r["up"] + r["down"]))}


@router.get("/history")
def usage_history(request: Request, dimension: str = "user", id: int | None = None, range: str = "24h",
                  since: date | None = None, until: date | None = None):
    return history.look(request, dimension, id, range, since, until)


# ---------- applying and versions ----------
@router.post("/apply", status_code=202)
def apply(request: Request):
    job_id = request.app.state.applier.apply(request.state.actor.name)
    with request.app.state.db.write() as s:
        audit.record(s, request.state.actor, "apply_requested", job=job_id)
    return {"applied": "restart", "job": job_id}


@router.get("/jobs/{job_id}")
def job(request: Request, job_id: int):
    with request.app.state.db.read() as s:
        j = s.get(Job, job_id)
        if j is None:
            raise ApiError(404, "not_found", "任务已不存在")
        return {"id": j.id, "state": j.state, "stage": j.stage, "message": j.message, "revision": j.revision_id,
                "created_at": j.created_at, "finished_at": j.finished_at}


@router.get("/revisions")
def all_revisions(request: Request):
    with request.app.state.db.read() as s:
        current = revisions.latest(s, "applied")
        c = ConfigRevision
        rows = s.execute(select(c.id, c.created_at, c.actor, c.summary, c.state).order_by(c.id.desc())).all()
        return {"current": current.id if current else None, "revisions": [dict(r._mapping) for r in rows]}


@router.post("/revisions/{revision_id}/restore")
def restore(request: Request, revision_id: int, confirm: bool = False):
    def work(s):
        rev = s.get(ConfigRevision, revision_id)
        if rev is None:
            raise ApiError(404, "not_found", "这个版本已不存在")
        revisions.restore(s, rev.snapshot)
        lost = revisions.lost_grants(s)
        if lost and not confirm:
            names = "、".join(dict.fromkeys(f"{'端口' if g.kind == 'port' else '线路'}“{g.target_name}”" for g in lost))
            raise ApiError(409, "confirm_needed", f"恢复后 {names} 将不可用，会解除 {len(lost)} 条授权")
        manage.revoke(lost, f"恢复到版本 {revision_id}，目标不存在")
    return _change(request, "version_restored", work, f"恢复到版本 {revision_id}")
