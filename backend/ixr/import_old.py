"""Taking over the data of the old system, once, into a database that has just been created (spec appendix B).

Everything happens in one transaction: either all of it arrives or nothing does. What cannot be taken over as it is stops the
import; what is changed or left out on purpose is reported. Messages name nodes and users, never UUIDs, tokens or addresses.
"""
import json
import re
import secrets
import sqlite3
import uuid
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ixr import audit, auth, manage, revisions, routing, vmess
from ixr.config import ServerConfig
from ixr.db import lifecycle
from ixr.db.engine import DatabaseError
from ixr.db.models import Admin, AuditLog, Grant, Line, Node, Pool, Port, User
from ixr.errors import ApiError
from ixr.settings import store
from ixr.traffic import QUIET
from ixr.xray.render import dump, render, user_status
from ixr.xray.runtime import Xray, XrayError

OLD_ZONE = ZoneInfo("Asia/Shanghai")  # fixed in the old programs, whatever the server's own zone was
OURS = "@ixr.local"  # how the old system marked the entries it gave to users; all others are older than its user accounts
HOLDER, HOLDER_NAME = "old-credentials", "旧系统凭证"
ENDED = "旧系统里已经解除"
ACTIONS = {
    "user_created": "user_added", "user_updated": "user_changed", "user_deleted": "user_deleted", "user_login": "user_login",
    "profile_updated": "profile_updated", "usage_reset": "usage_cleared", "subscription_token_rotated": "subscription_reset",
    "admin_password_changed": "admin_password_changed", "route_assignments_deactivated": "line_changed",
    "port_assignments_deactivated": "port_changed",
}


class OldDataError(DatabaseError):
    """The message is meant for the operator."""


def run(cfg: ServerConfig, folder: Path) -> list[str]:
    """`folder`: the old system's data directory or a copy of it; it is only read. Returns what to tell the operator."""
    old = _Old(folder)
    with lifecycle.exclusive(cfg):
        db = lifecycle.open_database(cfg)
        try:
            with db.write() as s:
                job = _Import(s, cfg, old)
                try:
                    job.run()
                    Xray(cfg.xray, cfg.storage.data_dir).test(dump(render(s, cfg.xray.api)))
                except (ApiError, XrayError) as e:
                    raise OldDataError(f"{job.at}：{e}") from e
                audit.record(s, audit.Actor("system", "服务器命令"), "old_data_imported", message=job.summary)
                revisions.record(s, "system", "导入旧系统数据")
        finally:
            db.close()
    return [job.summary, *job.notes]


# ---------- the old files ----------
class _Old:
    def __init__(self, folder: Path):
        self.folder = folder
        self.state: dict = self._json("state.json", dict)
        self.nodes: list[dict] = self._json("outbounds.json", list)
        self.ix: dict = self._json("ix_legacy.json", dict)
        self.routes: list[dict] = self._json("ix_routes.json", dict).get("routes", [])
        self.export: dict = self._json("export.json", dict)
        try:
            self.admin_hash = (folder / "admin_password_hash").read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            self.admin_hash = ""
        self.users, self.port_grants, self.line_grants, self.audit = self._tables()

    def _json(self, name: str, kind: type) -> Any:
        try:
            value = json.loads((self.folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise OldDataError(f"无法读取旧系统的 {name}：{type(e).__name__}") from e
        if not isinstance(value, kind):
            raise OldDataError(f"旧系统的 {name} 内容不对")
        return value

    def _tables(self) -> list[list[dict[str, Any]]]:
        path = (self.folder / "users.db").absolute()
        if not path.is_file():
            raise OldDataError("找不到旧系统的 users.db")
        try:
            with closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=10)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")  # all tables as of the same moment
                return [[dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY id")]  # noqa: S608
                        for t in ("users", "user_ports", "user_routes", "audit_logs")]
        except sqlite3.Error as e:
            raise OldDataError(f"无法读取旧系统的 users.db：{e}") from e


def _time(text: str | None) -> datetime | None:
    if not (text or "").strip():
        return None
    try:
        return datetime.fromisoformat(text.strip()).replace(tzinfo=OLD_ZONE)
    except ValueError:
        raise OldDataError(f"看不懂旧系统里的时间：{text[:40]}") from None


def _items(text: str) -> list[str]:
    return [x for x in re.split(r"[,，\s]+", text or "") if x]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "node"


def _tag(name: str) -> str:
    """How the old system called a node inside Xray."""
    return f"via-{name}" if name == _safe(name) else f"via-~{name.encode().hex()}~"


def _uuid(value: Any, whose: str) -> str:
    try:
        return str(uuid.UUID(str(value or "").strip()))
    except ValueError:
        raise OldDataError(f"{whose}的 UUID 格式不对") from None


# ---------- into the new tables ----------
class _Import:
    def __init__(self, s: Session, cfg: ServerConfig, old: _Old):
        self.s, self.cfg, self.old = s, cfg, old
        self.at = "准备"  # what is being worked on, for messages
        self.notes: list[str] = []
        self.summary = ""
        self.nodes: dict[str, Node] = {}
        self.ports: dict[int, Port] = {}
        self.lines: dict[int, Line] = {}  # by node
        self.uuids: dict[str, str] = {}  # those that let somebody in, and whose they are

    def run(self) -> None:
        if any(self.s.scalar(select(func.count()).select_from(m)) for m in (User, Node, Port, Grant)):
            raise OldDataError("新系统里已经有用户、节点或端口。旧数据只能导入刚安装好的空系统，没有改动任何内容")
        for name, step in (("节点", self._nodes), ("自动池", self._pools), ("连接地址和端口", self._entries),
                           ("分流规则", self._rules), ("线路", self._lines), ("用户", self._users),
                           ("授权", lambda: self._grants(True)), ("旧凭证", self._old_credentials),
                           ("已解除的授权", lambda: self._grants(False)),
                           ("管理员", self._admin), ("操作日志", self._audit)):
            self.at = name
            step()
            self.s.flush()
        self.at = "最后检查"
        n = {m: self.s.scalar(select(func.count()).select_from(m)) for m in (Node, Line, Port)}
        active, ended = (self.s.scalar(select(func.count()).select_from(Grant).where(Grant.active.is_(x), Grant.user_id.in_(
            select(User.id).where(User.kind == "normal")))) for x in (True, False))
        self.summary = (f"已导入 {len(self.old.users)} 个用户、{n[Node]} 个节点、{n[Line]} 条线路、{n[Port]} 个端口、"
                        f"{active} 条有效授权、{ended} 条已解除的授权、{self.held} 个旧凭证")

    def _nodes(self) -> None:
        for x in self.old.nodes:
            name = str(x.get("name") or "").strip()
            self.at = f"节点“{name}”"
            path, host = str(x.get("path") or ""), str(x.get("host") or "")
            if x.get("network") == "grpc":  # the old system took the service name from either field
                path = path.lstrip("/") or host
            # The same way as a link that an administrator pastes, with the same checks.
            fields = {"ps": name, "add": x.get("address"), "port": x.get("remote_port"), "id": x.get("id"), "aid": x.get("aid"),
                      "scy": x.get("security"), "net": x.get("network"), "type": x.get("header_type"), "host": host, "path": path,
                      "tls": x.get("tls"), "sni": x.get("sni"), "alpn": ",".join(_items(str(x.get("alpn") or ""))),
                      "fp": x.get("fp"), "insecure": x.get("insecure")}
            try:
                parsed, notes = vmess.parse(vmess._encode(fields))
            except ValueError as e:
                raise OldDataError(f"{self.at}：{e}") from None
            self.nodes[name] = manage.save_node(self.s, self.cfg, manage.NodeIn(**parsed))
            self.notes += [f"{self.at}：{x}" for x in notes]

    def _pools(self) -> None:
        self.pools: dict[str, tuple[Pool | None, bool]] = {}  # old name -> the pool, and whether anything is in it
        used = {str(r.get("outbound")) for p in self.old.state.get("ports", []) for r in p.get("rules", [])}
        for x in self.old.state.get("smart_pools", []):
            name, keyword = str(x["name"]).strip(), str(x.get("keyword") or "").strip()
            self.at = f"自动池“{name}”"
            wanted = [str(m).strip() for m in x.get("members", [])]
            if gone := [m for m in wanted if m not in self.nodes]:
                self.notes.append(f"{self.at}：成员 {'、'.join(gone)} 已不存在，没有导入")
            members = [self.nodes[m].id for m in wanted if m in self.nodes]
            filled = bool(members or (keyword and any(keyword.upper() in n.upper() for n in self.nodes)))
            if keyword.upper() == "DN42":  # a new database already has this pool, with its rules and its DNS server
                p = self.s.scalars(select(Pool).where(Pool.keyword == "DN42", Pool.is_system.is_(False))).one()
                routing.save_pool(self.s, routing.PoolIn(name=p.name, keyword=keyword, member_ids=members), p.id)
            elif filled or name in used:
                p = routing.save_pool(self.s, routing.PoolIn(name=name, keyword=keyword, member_ids=members))
            else:
                p = None
                self.notes.append(f"{self.at}是空的，也没有被使用，没有导入")
            self.pools[name] = p, filled

    def _entries(self) -> None:
        ix = self.old.ix
        if ix.get("global_rules"):
            raise OldDataError("旧系统的 IX 入口有全局规则，新版没有对应的功能，请先决定怎么处理")
        inbounds = ix.get("inbounds") or []
        stream = inbounds[0].get("streamSettings", {}) if inbounds else {}
        if not ix.get("enabled", True) or len(inbounds) != 1 or inbounds[0].get("protocol") != "vmess" \
                or inbounds[0].get("port") != ix.get("shared_port") or stream.get("network", "tcp") != "tcp" \
                or stream.get("security", "none") not in ("", "none"):
            raise OldDataError("旧系统的 IX 入口不是一个普通的 VMess + TCP 共享入口，不能自动导入")
        entry = str(self.old.export.get("default_address") or "").strip()
        ix_entry = {str(r.get("address") or "").strip() for r in self.old.routes}
        if len(ix_entry) > 1:
            raise OldDataError("旧系统的各条线路使用不同的连接地址，新版只支持一个")
        ix_entry = next(iter(ix_entry), "") or entry
        store.put(self.s, {"entry.ixr_address": entry or None,
                           "entry.ix_address": ix_entry if ix_entry != entry else None}, "import")
        # The old system may still be running and hold these ports; it is stopped before the new one starts.
        manage.check_port("entry.ix_port", ix["shared_port"], manage.taken_ports(self.s, self.cfg), in_use_already=True)
        store.put(self.s, {"entry.ix_port": ix["shared_port"]}, "import")
        aliases = self.old.export.get("aliases") or {}
        fast = self.s.scalars(select(Pool.id).where(Pool.is_system)).one()
        for x in self.old.state.get("ports", []):
            port = int(x["port"])
            self.at = f"端口 {port}"
            manage.check_port("port", port, manage.taken_ports(self.s, self.cfg), in_use_already=True)
            alias = manage.visible_name("alias", "别名", str(aliases.get(str(port)) or "").strip() or f"IXR-{port}")
            # The old system showed a default outlet but always used all nodes.
            self.ports[port] = p = Port(port=port, alias=alias, outlet_type="pool", outlet_pool_id=fast,
                                        sniff_route_only=bool(x.get("sniffRouteOnly", True)))
            self.s.add(p)
            self.s.flush()

    def _rules(self) -> None:
        for x in self.old.state.get("ports", []):
            for r in x.get("rules", []):
                name, to = str(r.get("name") or "规则").strip()[:64], str(r.get("outbound") or "").strip()
                self.at = f"端口 {x['port']} 的规则“{name}”"
                domains, ips = _items(r.get("domains", "")), _items(r.get("ips", ""))
                if "*" in domains + ips:
                    domains = ips = []
                body = {"port_id": self.ports[int(x["port"])].id, "name": name, "domains": "\n".join(domains),
                        "ips": "\n".join(ips), "match_all": not (domains or ips)}
                pool, filled = self.pools.get(to, (None, False))
                if to.startswith("localip:"):
                    body |= {"outlet_type": "local_ip", "outlet_ip": to.partition(":")[2].strip()}
                elif pool:
                    body |= {"outlet_type": "pool", "outlet_id": pool.id, "enabled": filled}
                    if not filled:  # the old system passed over such a rule, the new one would block
                        self.notes.append(f"{self.at}指向空的自动池，在旧系统里不起作用，导入后是停用状态")
                elif to in self.nodes:
                    body |= {"outlet_type": "node", "outlet_id": self.nodes[to].id}
                else:
                    self.notes.append(f"{self.at}的出口“{to}”已不存在，在旧系统里不起作用，没有导入")
                    continue
                routing.save_rule(self.s, routing.RuleIn(**body))

    def _node_of(self, code: str, tag: str = "") -> Node | None:
        """Which node a line of the old system leads to; the same order of attempts as there."""
        by_tag = {_tag(n): n for n in self.nodes}
        if code in self.nodes and tag == "via-" + _safe(code):
            return self.nodes[code]
        if tag in by_tag:
            return self.nodes[by_tag[tag]]
        for ref in filter(None, (tag, code)):
            if ref in self.nodes:
                return self.nodes[ref]
            if ref in by_tag:
                return self.nodes[by_tag[ref]]
            if ref.startswith("via-") and len(found := [n for n in self.nodes if ref == "via-" + _safe(n)]) == 1:
                return self.nodes[found[0]]
        return None

    def _lines(self) -> None:
        wanted = [(r["route_code"], r.get("outbound_tag") or "", r.get("display_name") or "") for r in self.old.routes]
        wanted += [(g["route_code"], g["outbound_tag"], g["display_name"]) for g in self.old.line_grants if g["active"]]
        wanted += [(r["route_code"], "", "") for r in self.old.ix.get("legacy_routes", [])]
        for code, tag, shown in wanted:
            self.at = f"线路“{code}”"
            node = self._node_of(code, tag)
            if node is None:
                raise OldDataError(f"{self.at}指向的节点已不存在")
            if node.id not in self.lines:
                self.lines[node.id] = x = Line(node_id=node.id, display_name=shown if shown not in ("", node.name) else None,
                                               sort_order=(len(self.lines) + 1) * 10)
                self.s.add(x)
            elif shown and shown != (self.lines[node.id].display_name or node.name):
                self.notes.append(f"{self.at}有不同的名称“{shown}”，新版统一用“{self.lines[node.id].display_name or node.name}”")

    def _users(self) -> None:
        now = datetime.now(OLD_ZONE)
        for x in self.old.users:
            name = x["username"]
            self.at = f"用户“{name}”"
            if not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", name):
                raise OldDataError(f"{self.at}的用户名不符合新版的要求")
            if not x["password_hash"].startswith("$2"):
                raise OldDataError(f"{self.at}的密码格式不认识")
            if not re.fullmatch(r"[0-9a-f]{64}", x["subscription_token"]):
                raise OldDataError(f"{self.at}的订阅凭证格式不对")
            # The old system counted both directions together and reported them as download; ended grants count as well.
            used = sum(g["traffic_used_bytes"] for g in self.old.port_grants + self.old.line_grants if g["user_id"] == x["id"])
            u = User(id=x["id"], username=name, display_name=manage.visible_name("display_name", "显示名", x["display_name"]),
                     password_hash=x["password_hash"], enabled=bool(x["enabled"]), quota_bytes=x["traffic_limit_bytes"],
                     expires_at=_time(x["expires_at"]), sub_token=x["subscription_token"], period_up=0, period_down=used,
                     total_down=used, last_login_at=_time(x["last_login_at"]), created_at=_time(x["created_at"]))
            u.status = user_status(u, now)
            self.s.add(u)

    def _claim(self, value: Any, whose: str) -> str:
        uid = _uuid(value, whose)
        if uid in self.uuids:
            raise OldDataError(f"{whose}和{self.uuids[uid]}使用同一个 UUID，不能自动导入")
        self.uuids[uid] = whose
        return uid

    def _grants(self, active: bool) -> None:
        """Ended ones come last, when all UUIDs that let somebody in are known: only those must stay as they are."""
        names = {x["id"]: x["username"] for x in self.old.users}
        rows = [("port", g) for g in self.old.port_grants] + [("line", g) for g in self.old.line_grants]
        for kind, g in rows:
            if bool(g["active"]) is not active:
                continue
            what = g["label"] if kind == "port" else g["display_name"]
            self.at = f"用户“{names.get(g['user_id'], '?')}”的授权“{what}”"
            target: dict[str, int] = {}
            if kind == "port" and (p := self.ports.get(g["port"])):
                target, what = {"port_id": p.id}, p.alias if active else what
            elif kind == "line" and (n := self._node_of(g["route_code"], g["outbound_tag"])) and n.id in self.lines:
                target = {"line_id": self.lines[n.id].id}
            if active:
                if not target:
                    raise OldDataError(f"{self.at}指向的端口或线路已不存在")
                if not str(g["xray_email"]).lower().endswith(OURS):
                    raise OldDataError(f"{self.at}的标记不对")
                more = {"uuid": self._claim(g["uuid"], self.at)}
            else:
                uid = _uuid(g["uuid"] or uuid.uuid4(), self.at)
                more = {"uuid": str(uuid.uuid4()) if uid in self.uuids else uid, "active": False, "revoke_reason": ENDED,
                        "revoked_at": _time(g["unassigned_at"] or g["updated_at"]), "quiet_rounds": QUIET}
                self.uuids.setdefault(more["uuid"], self.at)
            self.s.add(Grant(user_id=g["user_id"], kind=kind, target_name=what, created_at=_time(g["assigned_at"]),
                             total_down=g["traffic_used_bytes"], **target, **more))
            self.s.flush()  # keeps the old order

    def _old_credentials(self) -> None:
        """UUIDs that work but belong to no user: one per port, and those from before there were user accounts. People may still
        use them, so they go to an account of their own, which nobody can sign in to."""
        found = []
        given = {str(g["uuid"] or "").strip().lower() for g in self.old.port_grants if g["active"]}
        for x in self.old.state.get("ports", []):
            p = self.ports[int(x["port"])]
            if x.get("uuid") and x.get("email") and str(x["uuid"]).strip().lower() not in given:
                found.append(("port", p.id, p.alias, x["uuid"]))
        route = {}
        for r in self.old.ix.get("legacy_routes", []):
            route.setdefault(r["email"], r["route_code"])
        for c in self.old.ix["inbounds"][0]["settings"].get("clients", []):
            if c["email"].lower().endswith(OURS):
                continue  # a user's; comes from the database
            if c["email"] not in route:
                raise OldDataError("有一个旧 IX 凭证没有指定线路，在旧系统里从服务器直接出去，新版不支持。请先决定怎么处理")
            line = self.lines[self._node_of(route[c["email"]]).id]
            found.append(("line", line.id, line.display_name or self.s.get_one(Node, line.node_id).name, c["id"]))
        self.held, holders = len(found), []
        for kind, i, name, uid in found:
            self.at = f"旧凭证“{name}”"
            for taken in holders:  # an account can have each port and line once
                if (kind, i) not in taken[1]:
                    break
            else:
                number = f"-{len(holders) + 1}" if holders else ""
                u = User(username=HOLDER + number, display_name=HOLDER_NAME + number, kind="system",
                         sub_token=secrets.token_hex(32))
                self.s.add(u)
                self.s.flush()
                holders.append(taken := (u, set()))
            taken[1].add((kind, i))
            self.s.add(Grant(user_id=taken[0].id, kind=kind, target_name=name, uuid=self._claim(uid, self.at),
                             **{f"{kind}_id": i}))
            self.s.flush()

    def _admin(self) -> None:
        if not self.old.admin_hash:
            self.notes.append("旧系统没有保存后台密码，请使用新装时显示的密码")
            return
        if not self.old.admin_hash.startswith("$2"):
            raise OldDataError("旧后台密码的格式不认识")
        admin = self.s.scalar(select(Admin).order_by(Admin.id).limit(1))
        if admin is None:
            admin = Admin(username="admin", password_hash="")
            self.s.add(admin)
        auth.set_password(self.s, admin, self.old.admin_hash)
        self.notes.append(f"后台用户名是 {admin.username}，密码沿用旧后台的密码")

    def _audit(self) -> None:
        names, skipped = {x["id"]: x["username"] for x in self.old.users}, Counter()
        for x in self.old.audit:
            if x["action"] not in ACTIONS:
                skipped[x["action"]] += 1
                continue
            try:
                detail = json.loads(x["details_json"] or "{}") or {}
            except ValueError:
                detail = {}
            person = x["target_type"] == "user"
            by_user = x["action"] in ("user_login", "profile_updated")
            self.s.add(AuditLog(
                at=_time(x["created_at"]), actor_type="user" if by_user else "admin", actor=x["actor"],
                action=ACTIONS[x["action"]],
                success=bool(x["success"]), target_type="users" if person else None, target_id=x["target_id"] if person else None,
                target_name=names.get(x["target_id"]) or detail.get("username") if person else detail.get("route_code"),
                detail={"message": "旧系统的记录"}))
        if skipped:
            self.notes.append(f"操作日志：{skipped.total()} 条新版没有对应类型的记录没有导入")


assert set(ACTIONS.values()) <= set(audit.ACTIONS)  # noqa: S101
