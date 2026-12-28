"""/subscription.php: the address and the answers must stay as client programs know them (F-73)."""
import base64
import math
import re
import threading
import time
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ixr import clients, vmess
from ixr.db.models import Grant, Line, Node, Port, User
from ixr.db.types import utcnow
from ixr.settings import store
from ixr.xray.render import user_status

router = APIRouter()
STATUS_TEXT = {"disabled": "已停用", "expired": "已到期", "quota_exhausted": "流量已用完", "active": "正常"}
FORMATS = {"v2ray": "txt", "surge": "txt", "clash": "yaml", "sing-box": "json"}  # and how the file is called
OTHER_NAMES = {"base64": "v2ray", "mihomo": "clash", "singbox": "sing-box"}
# What the programs call themselves in "User-Agent". Several name others they are compatible with, so the order counts.
PROGRAMS = (("clash", "clash"), ("mihomo", "clash"), ("stash", "clash"), ("sing-box", "sing-box"), ("singbox", "sing-box"),
            ("surge", "surge"))


@dataclass(frozen=True)
class Entry:
    grant_id: int
    kind: str
    name: str
    address: str
    port: int
    uuid: str

    @property
    def link(self) -> str:
        return vmess.build(self.name, self.address, self.port, self.uuid)


class NotReady(Exception):
    """A setting the subscription needs has not been filled in. The message is meant for the administrator."""


def entries(s: Session, u: User) -> list[Entry]:
    """What a user can connect to: ports first, then lines."""
    conf = store.get_many(s, ["entry.ixr_address", "entry.ix_address", "entry.ix_port",
                              "subscription.port_name", "subscription.line_name"])
    ports = s.execute(select(Grant, Port).join(Port, Port.id == Grant.port_id).where(
        Grant.user_id == u.id, Grant.active, Port.enabled, Port.deleted_at.is_(None)).order_by(Port.port)).all()
    lines = s.execute(select(Grant, Line, Node).join(Line, Line.id == Grant.line_id).join(Node, Node.id == Line.node_id).where(
        Grant.user_id == u.id, Grant.active, Line.enabled, Line.deleted_at.is_(None), Node.enabled,
        Node.deleted_at.is_(None)).order_by(Line.sort_order, Line.id)).all()
    ixr = conf["entry.ixr_address"]
    ix = conf["entry.ix_address"] or ixr
    if (ports and not ixr) or (lines and not ix):
        raise NotReady("还没有填写连接地址")
    found = [(g, conf["subscription.port_name"].format(username=u.username, alias=p.alias), ixr, p.port) for g, p in ports]
    found += [(g, conf["subscription.line_name"].format(username=u.username, line=x.display_name or n.name), ix,
               conf["entry.ix_port"]) for g, x, n in lines]
    out, seen = [], {}
    for g, name, address, port in found:
        # Clients drop or merge entries that share a name.
        seen[name] = seen.get(name, 0) + 1
        out.append(Entry(g.id, g.kind, name if seen[name] == 1 else f"{name} ({seen[name]})", address, port, g.uuid))
    return out


def wanted(format: str, program: str) -> str | None:
    """What was asked for; without that, what the program can read; if it is unknown, V2Ray's. None: there is no such format."""
    if name := format.strip().lower():
        name = OTHER_NAMES.get(name, name)
        return name if name in FORMATS else None
    return next((fmt for word, fmt in PROGRAMS if word in program.lower()), "v2ray")


def urls(public_url: str | None, u: User) -> dict[str, str]:
    return {f: url(public_url, u, f) for f in FORMATS} if public_url else {}


def url(public_url: str, u: User, fmt: str) -> str:
    return f"{public_url}/subscription.php?token={u.sub_token}&format={fmt}"


class RateLimit:
    """Requests per address in the current minute. Lives in memory: the panel is a single process."""

    def __init__(self):
        self._lock, self._minute, self._count = threading.Lock(), 0, {}

    def allow(self, key: str, limit: int) -> bool:
        with self._lock:
            minute = int(time.monotonic() // 60)
            if minute != self._minute:
                self._minute, self._count = minute, {}
            self._count[key] = self._count.get(key, 0) + 1
            return self._count[key] <= limit


def _text(status: int, message: str, headers: dict[str, str] | None = None) -> PlainTextResponse:
    return PlainTextResponse(message, status, {"Cache-Control": "no-store", **(headers or {})})


@router.get("/subscription.php")
def subscription(request: Request, token: str = "", format: str = ""):
    token = token.strip().lower()
    with request.app.state.db.read() as s:
        if not request.app.state.sub_limit.allow(request.state.client_ip, store.get(s, "security.subscription_per_minute")):
            return _text(429, "请求太频繁，请稍后再试\n", {"Retry-After": "60"})
        u = None
        if re.fullmatch(r"[0-9a-f]{64}", token):
            u = s.scalar(select(User).where(User.sub_token == token, User.deleted_at.is_(None), User.kind == "normal"))
        if u is None:
            return _text(404, "订阅不存在\n")
        status = user_status(u, utcnow())
        if status != "active":
            return _text(403, f"账户当前不可用：{STATUS_TEXT[status]}\n")
        fmt = wanted(format, request.headers.get("user-agent", ""))
        if fmt is None:
            return _text(400, "不支持的订阅格式\n")
        conf = store.get_many(s, ["system.public_url", "system.panel_name", "subscription.surge_interval", "route.probe_url",
                                  "subscription.groups", "subscription.rules"])
        try:
            items = entries(s, u)
            if fmt == "surge" and not conf["system.public_url"]:
                raise NotReady("还没有填写面板公网地址")
            if fmt in ("clash", "sing-box") and not items:
                raise NotReady("还没有分配节点")  # their groups must not be empty
        except NotReady as e:
            return _text(503, f"订阅暂时不可用：{e}\n")

    info = [f"upload={u.period_up}", f"download={u.period_down}"]
    if u.quota_bytes is not None:
        info.append(f"total={u.quota_bytes}")
    if u.expires_at is not None:
        info.append(f"expire={int(u.expires_at.timestamp())}")
    title = base64.b64encode(f"{conf['system.panel_name']} - {u.display_name}".encode()).decode()
    headers = {"Subscription-Userinfo": "; ".join(info), "Profile-Title": f"base64:{title}",
               "Content-Disposition": f'inline; filename="ixr-{fmt}.{FORMATS[fmt]}"'}
    if fmt in ("clash", "sing-box"):
        headers["Profile-Update-Interval"] = str(math.ceil(conf["subscription.surge_interval"] / 3600))
        template = clients.parse(conf["subscription.groups"], conf["subscription.rules"])
        make = clients.clash if fmt == "clash" else clients.sing_box
        return _text(200, make(items, template, conf["route.probe_url"]), headers)
    if fmt == "surge":
        head = f"#!MANAGED-CONFIG {url(conf['system.public_url'], u, 'surge')} " \
               f"interval={conf['subscription.surge_interval']} strict=false"
        body = "\n".join([head, "", "[Proxy]", *(vmess.surge_line(e.name, e.address, e.port, e.uuid) for e in items)]) + "\n"
    else:
        body = base64.b64encode("\n".join(e.link for e in items).encode()).decode()
    return _text(200, body, headers)
