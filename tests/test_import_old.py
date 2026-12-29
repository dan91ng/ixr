"""Taking over the old system's data: everything arrives, everybody can still connect, and nothing is lost silently."""
import base64
import json
import sqlite3
import uuid

import pytest
from conftest import PASSWORD, sign_in
from ixr import cli, import_old, passwords, vmess
from ixr.app import create_app
from ixr.db import lifecycle
from ixr.db.models import Admin, AuditLog, ConfigRevision, Grant, Line, Node, Pool, PoolMember, Port, Rule, User
from ixr.import_old import HOLDER, OldDataError
from ixr.settings import store
from lab import XRAY, Client, Landing, XrayProcess, free_port, until
from sqlalchemy import func, select
from starlette.testclient import TestClient

IDS = {k: str(uuid.uuid5(uuid.NAMESPACE_DNS, k)) for k in (
    "tokyo", "dn42", "paris", "alice-port", "alice-tokyo", "bob-tokyo", "bob-paris", "alice-gone", "port-old", "line-old")}
OLD_HASH = "$2y$04$" + passwords.bcrypt.hashpw(PASSWORD.encode(), passwords.bcrypt.gensalt(4)).decode()[7:]
SCHEMA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, display_name TEXT, password_hash TEXT, subscription_token TEXT,
  enabled INTEGER, status TEXT, traffic_limit_bytes INTEGER, expires_at TEXT, last_login_at TEXT, created_at TEXT,
  updated_at TEXT);
CREATE TABLE user_ports (id INTEGER PRIMARY KEY, user_id INTEGER, port INTEGER, label TEXT, active INTEGER,
  traffic_used_bytes INTEGER, assigned_at TEXT, unassigned_at TEXT, updated_at TEXT, uuid TEXT, xray_email TEXT);
CREATE TABLE user_routes (id INTEGER PRIMARY KEY, user_id INTEGER, route_code TEXT, display_name TEXT, outbound_tag TEXT,
  uuid TEXT, xray_email TEXT, active INTEGER, traffic_used_bytes INTEGER, assigned_at TEXT, unassigned_at TEXT, updated_at TEXT);
CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, actor TEXT, action TEXT, target_type TEXT, target_id INTEGER,
  details_json TEXT, success INTEGER, created_at TEXT);
"""
T = "2026-12-05 20:00:00"  # 12:00 UTC


def old_node(name, uid, **kw):
    return {"name": name, "protocol": "vmess", "address": "node.example.com", "remote_port": 443, "id": uid, "aid": 0,
            "security": "auto", "network": "tcp", "header_type": "none", "host": "", "path": "", "tls": "", "sni": "", "alpn": "",
            "fp": "", "insecure": "0", "probe_port": 31200, **kw}


class Old:
    """A small old system. Tests change it before it is written."""

    def __init__(self, folder):
        self.folder = folder
        self.nodes = [old_node("via-Tokyo", IDS["tokyo"]), old_node("Paris 01", IDS["paris"], security="none"),
                      old_node("HK-DN42", IDS["dn42"])]
        self.port, self.ix_port = 20001, 20002
        self.rules = [{"name": "全部", "id": "r1", "domains": "", "ips": "", "outbound": "Paris 01"}]
        self.pools = [{"id": "google", "name": "Google智能自动", "members": [], "keyword": "", "builtin": True},
                      {"id": "dn42", "name": "DN42智能自动", "members": ["via-Tokyo", "gone"], "keyword": "DN42",
                       "builtin": True}]
        self.ix = {"version": 1, "enabled": True, "shared_tag": "mixed", "shared_port": 20002, "global_rules": [], "inbounds": [{
            "tag": "mixed", "port": 20002, "protocol": "vmess", "streamSettings": {"network": "tcp", "security": "none"},
            "settings": {"clients": [{"id": IDS["line-old"], "email": "someone@example.com"}]}}],
            "legacy_routes": [{"email": "someone@example.com", "route_code": "Paris 01"}]}
        # Tags as the old program made them: the name itself if it is plain, otherwise encoded.
        paris = f"via-~{b'Paris 01'.hex()}~"
        self.routes = [{"route_code": "Paris 01", "display_name": "Paris 01", "outbound_tag": paris,
                        "address": "relay.example.com"},
                       {"route_code": "via-Tokyo", "display_name": "东京", "outbound_tag": "via-via-Tokyo",
                        "address": "relay.example.com"}]
        self.export = {"default_address": "relay.example.com", "aliases": {"20001": "主端口"}}
        self.users = [(3, "alice", "Alice", OLD_HASH, "a" * 64, 1, "active", 5000, "2030-01-31 08:00:00", T, T, T),
                      (7, "bob", "Bob", OLD_HASH, "b" * 64, 0, "disabled", None, None, None, T, T)]
        self.user_ports = [(1, 3, 20001, "主端口", 1, 100, T, None, T, IDS["alice-port"], "u3.p1@ixr.local")]
        self.user_routes = [
            (1, 3, "via-Gone", "via-Gone", "via-via-Gone", IDS["alice-gone"], "a@ixr.local", 0, 1000, T, T, T),
            (2, 3, "via-Tokyo", "东京", "via-via-Tokyo", IDS["alice-tokyo"], "b@ixr.local", 1, 30, T, None, T),
            (3, 7, "via-Tokyo", "东京", "via-via-Tokyo", IDS["bob-tokyo"], "c@ixr.local", 1, 4, T, None, T),
            (4, 7, "Paris 01", "Paris 01", paris, IDS["bob-paris"], "d@ixr.local", 1, 0, T, None, T)]
        self.audit = [(1, "admin", "user_created", "user", 3, '{"username": "alice"}', 1, T),
                      (2, "alice", "user_login", "user", 3, "", 1, T),
                      (3, "x", "something_else", "x", None, None, 1, T)]

    def write(self):
        self.folder.mkdir()
        state = {"ports": [{"port": self.port, "protocol": "vmess", "uuid": IDS["port-old"], "email": "ixr-20001@example.com",
                            "default": "auto-fast", "sniffRouteOnly": True, "rules": self.rules}], "smart_pools": self.pools}
        for name, value in (("state", state), ("outbounds", self.nodes), ("ix_legacy", self.ix), ("export", self.export),
                            ("ix_routes", {"version": 1, "routes": self.routes})):
            (self.folder / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        (self.folder / "admin_password_hash").write_text(OLD_HASH + "\n")
        con = sqlite3.connect(self.folder / "users.db")
        con.executescript(SCHEMA)
        for table, rows in (("users", self.users), ("user_ports", self.user_ports), ("user_routes", self.user_routes),
                            ("audit_logs", self.audit)):
            for r in rows:
                con.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(r))})", r)  # noqa: S608
        con.commit()
        con.close()
        return self.folder


@pytest.fixture
def old(tmp_path):
    return Old(tmp_path / "old")


@pytest.fixture
def new(cfg):
    """Freshly installed; the real Xray looks at the resulting configuration."""
    return cfg.model_copy(update={"xray": cfg.xray.model_copy(update={"binary": XRAY, "api": f"127.0.0.1:{free_port()}"})})


def opened(cfg):
    return lifecycle.open_database(cfg)


def test_everything_arrives(old, new):
    before = {f.name: f.read_bytes() for f in old.write().iterdir()}
    said = import_old.run(new, old.folder)
    assert "2 个用户、3 个节点、2 条线路、1 个端口、4 条有效授权、1 条已解除的授权、2 个旧凭证" in said[0]
    text = "\n".join(said)
    assert "gone" in text and "Google智能自动" in text and "加密方式" in text and "操作日志：1 条" in text
    assert not any(x in text for x in (*IDS.values(), "a" * 64, "node.example.com", OLD_HASH))
    assert {f.name: f.read_bytes() for f in old.folder.iterdir()} == before  # only read
    db = opened(new)
    with db.read() as s:
        conf = store.get_many(s, ["entry.ixr_address", "entry.ix_address", "entry.ix_port"])
        assert conf == {"entry.ixr_address": "relay.example.com", "entry.ix_address": None, "entry.ix_port": 20002}
        nodes = {n.name: n for n in s.scalars(select(Node))}
        assert {k: n.params["id"] for k, n in nodes.items()} == {
            "via-Tokyo": IDS["tokyo"], "Paris 01": IDS["paris"], "HK-DN42": IDS["dn42"]}
        assert nodes["Paris 01"].params["security"] == "auto" and nodes["via-Tokyo"].probe_port >= 32200
        # The DN42 pool is the one that rules and DNS already use; the empty pool stayed behind.
        assert s.scalars(select(Pool.name).order_by(Pool.id)).all() == ["auto-fast", "DN42"]
        assert s.scalars(select(PoolMember.node_id)).all() == [nodes["via-Tokyo"].id]
        port = s.scalars(select(Port)).one()
        assert (port.port, port.alias, port.outlet_type) == (20001, "主端口", "pool")
        rule = s.scalars(select(Rule).where(Rule.port_id == port.id)).one()
        assert rule.match_all and rule.outlet_node_id == nodes["Paris 01"].id
        assert [(x.node_id, x.display_name) for x in s.scalars(select(Line).order_by(Line.sort_order))] == [
            (nodes["Paris 01"].id, None), (nodes["via-Tokyo"].id, "东京")]
        alice, bob, holder = s.scalars(select(User).order_by(User.id))
        assert (alice.id, alice.username, alice.sub_token) == (3, "alice", "a" * 64)
        assert (alice.quota_bytes, alice.status) == (5000, "active")
        assert alice.expires_at.isoformat() == "2030-01-31T00:00:00+00:00" and alice.created_at.hour == 12
        # Ended grants count towards what was used, as before.
        assert (alice.period_down, alice.total_down, alice.period_up) == (1130, 1130, 0)
        assert (bob.id, bob.enabled, bob.status) == (7, False, "disabled")
        assert (holder.username, holder.kind, holder.password_hash) == (HOLDER, "system", None)
        grants = {g.uuid: g for g in s.scalars(select(Grant))}
        assert set(grants) == {v for k, v in IDS.items() if k not in ("tokyo", "dn42", "paris")}
        gone = grants[IDS["alice-gone"]]
        assert not gone.active and gone.target_name == "via-Gone" and gone.line_id is None
        assert gone.revoked_at and gone.total_down == 1000
        assert {grants[IDS[k]].user_id for k in ("port-old", "line-old")} == {holder.id}
        admin = s.scalars(select(Admin)).one()
        assert admin.username == "admin" and admin.password_hash == OLD_HASH
        assert s.scalars(select(AuditLog.action).order_by(AuditLog.id)).all() == ["user_added", "user_login", "old_data_imported"]
        assert s.scalar(select(func.count()).select_from(ConfigRevision)) == 1
    db.close()
    with pytest.raises(OldDataError, match="已经有用户"):  # never a second time
        import_old.run(new, old.folder)


@pytest.fixture(scope="module")
def landing(tmp_path_factory):
    x = Landing(tmp_path_factory.mktemp("landing"))
    yield x
    x.close()


def test_everybody_still_connects(old, new, landing, tmp_path):
    """With the credentials they have, through the real Xray, to the same nodes as before."""
    for node, n in ((old.nodes[0], 1), (old.nodes[1], 3)):
        x = landing.nodes[n]
        node |= {"address": x["address"], "remote_port": x["port"], "id": x["id"], "network": x.get("network", "tcp"),
                 "path": x.get("path", "")}
    old.port, old.ix_port = free_port(), free_port()
    old.export["aliases"] = {str(old.port): "主端口"}
    old.ix["shared_port"] = old.ix["inbounds"][0]["port"] = old.ix_port
    old.user_ports = [(*r[:2], old.port, *r[3:]) for r in old.user_ports]
    old.write()
    probe = 23900  # tests that run at the same time use other ranges, see test_e2e
    db = opened(new)
    with db.write() as s:
        store.put(s, {"route.probe_url": "http://probe.example.com/generate_204", "system.public_url": "https://panel.example.com",
                      "entry.probe_port_first": probe, "entry.probe_port_last": probe + 20}, "test")
    db.close()
    import_old.run(new, old.folder)
    service, c = XrayProcess(new.xray.config, tmp_path / "relay.log"), None
    try:
        with TestClient(create_app(new, service), client=("127.0.0.1", 5), base_url="http://panel") as web:
            until(service.pid, 60)
            until(lambda: not (new.storage.data_dir / "apply.pending").exists(), 60)
            r = web.get(f"/subscription.php?token={'a' * 64}&format=v2ray")
            links = [vmess.parse(x)[0] for x in base64.b64decode(r.text).decode().split("\n")]
            assert [(x["name"], x["address"], x["port"], x["id"]) for x in links] == [
                ("alice | IXR | 主端口", "relay.example.com", old.port, IDS["alice-port"]),
                ("alice | IX | 东京", "relay.example.com", old.ix_port, IDS["alice-tokyo"])]
            assert "download=1130" in r.headers["subscription-userinfo"]
            assert web.get(f"/subscription.php?token={'b' * 64}").status_code == 403
            who = {"alice-port": old.port, "alice-tokyo": old.ix_port, "port-old": old.port, "line-old": old.ix_port,
                   "bob-paris": old.ix_port}
            c = Client(tmp_path, [vmess.build(k, "127.0.0.1", p, IDS[k]) for k, p in who.items()])
            assert {k: c.go(k) for k in who} == {"alice-port": "node3", "alice-tokyo": "node1", "port-old": "node3",
                                                 "line-old": "node3", "bob-paris": "blocked"}
            # The old password of the administration still works, and the old credentials can be seen and switched off there.
            sign_in(web, "admin")
            answer = web.get("/api/admin/users").json()
            assert [u["username"] for u in answer["users"]] == ["alice", "bob"] and answer["total"] == 2
            holder = answer["system"][0]
            assert (holder["username"], holder["port_count"], holder["line_count"]) == (HOLDER, 1, 1)
            detail = web.get(f"/api/admin/users/{holder['id']}").json()
            assert detail["system"] and detail["subscriptions"] == {}
            r = web.put(f"/api/admin/users/{holder['id']}", json={"username": HOLDER, "enabled": False}, params={"apply": "now"})
            assert r.status_code == 200, r.text
            assert (c.go("port-old"), c.go("alice-port")) == ("blocked", "node3")
    finally:
        if c:
            c.close()
        service.stop()


def test_rules_and_pools_of_every_kind(old, new):
    old.pools += [{"id": "asia", "name": "亚洲", "members": ["via-Tokyo"], "keyword": ""},
                  {"id": "none", "name": "空池", "members": [], "keyword": "nothing"}]
    old.rules = [{"name": "a", "domains": "domain:example.com，full:www.example.org\ngeosite:google", "ips": "",
                  "outbound": "亚洲"},
                 {"name": "b", "domains": "", "ips": "203.0.113.7/24 geoip:cn", "outbound": "DN42智能自动"},
                 {"name": "c", "domains": "example.net", "ips": "", "outbound": "空池"},
                 {"name": "d", "domains": "example.net", "ips": "", "outbound": "没有了"},
                 {"name": "e", "domains": "*", "ips": "10.0.0.1", "outbound": "via-Tokyo"}]
    said = "\n".join(import_old.run(new, old.write()))
    assert "规则“c”" in said and "规则“d”" in said
    db = opened(new)
    with db.read() as s:
        pools = dict(s.execute(select(Pool.name, Pool.id)).all())
        found = [(r.name, r.enabled, r.match_all, r.domains, r.ips, r.outlet_pool_id)
                 for r in s.scalars(select(Rule).where(Rule.port_id.is_not(None)).order_by(Rule.sort_order))]
    db.close()
    assert found == [
        ("a", True, False, ["domain:example.com", "full:www.example.org", "geosite:google"], [], pools["亚洲"]),
        ("b", True, False, [], ["203.0.113.0/24", "geoip:cn"], pools["DN42"]),
        ("c", False, False, ["example.net"], [], pools["空池"]), ("e", True, True, [], [], None)]


def test_old_uuids_that_collide(old, new):
    """The same line twice among the old credentials; and a UUID that ended for a user but still works at the port."""
    client = {"id": str(uuid.uuid4()), "email": "other@example.com"}
    old.ix["inbounds"][0]["settings"]["clients"] += [client, {"id": IDS["alice-tokyo"], "email": "x@ixr.local"}]
    old.ix["legacy_routes"].append({"email": "other@example.com", "route_code": "Paris 01"})
    old.user_ports.append((2, 7, 20001, "主端口", 0, 0, T, T, T, IDS["port-old"], "e@ixr.local"))
    # Port credentials that a user has taken over are that user's.
    import_old.run(new, old.write())
    db = opened(new)
    with db.read() as s:
        owners = dict(s.execute(select(Grant.uuid, User.username).join(User, User.id == Grant.user_id).where(Grant.active)).all())
        assert owners[client["id"]] == HOLDER + "-2" and owners[IDS["line-old"]] == owners[IDS["port-old"]] == HOLDER
        ended = s.scalars(select(Grant).where(Grant.user_id == 7, Grant.active.is_(False))).one()
        assert ended.uuid != IDS["port-old"]
    db.close()


def _node(**kw):
    return lambda o: o.nodes[0].update(kw)


@pytest.mark.parametrize(("change", "word"), [
    (_node(insecure="1"), "证书"), (_node(aid=64), "alterId"), (_node(network="http"), "传输方式"), (_node(id="x"), "UUID"),
    (_node(tls="reality"), "安全方式"),
    (lambda o: o.ix["global_rules"].append({"outboundTag": "direct"}), "全局规则"),
    (lambda o: o.ix["legacy_routes"].clear(), "没有指定线路"),
    (lambda o: o.ix["inbounds"][0]["streamSettings"].update(network="ws"), "IX 入口"),
    (lambda o: o.user_routes.append((9, 7, "via-X", "X", "via-X", str(uuid.uuid4()), "z@ixr.local", 1, 0, T, None, T)),
     "已不存在"),
    (lambda o: o.ix["inbounds"][0]["settings"]["clients"][0].update(id=IDS["bob-paris"]), "同一个 UUID"),
    (lambda o: o.users.append((8, "x y", "X", OLD_HASH, "c" * 64, 1, "active", None, None, None, T, T)), "用户名"),
    (lambda o: o.users.append((8, "carol", "X", "md5", "c" * 64, 1, "active", None, None, None, T, T)), "密码"),
    (lambda o: o.rules.append({"name": "坏", "domains": "http://x", "ips": "", "outbound": "Paris 01"}), "规则“坏”"),
    (lambda o: setattr(o, "ix_port", o.ix.update(shared_port=20001) or o.ix["inbounds"][0].update(port=20001)), "20001"),
])
def test_what_cannot_be_taken_over_stops_the_import(old, new, change, word):
    change(old)
    old.write()
    with pytest.raises(OldDataError, match=word) as e:
        import_old.run(new, old.folder)
    assert not any(x in str(e.value) for x in IDS.values())
    db = opened(new)
    with db.read() as s:
        assert not any(s.scalar(select(func.count()).select_from(m)) for m in (User, Node, Port, Grant, Line, AuditLog))
        assert store.get(s, "entry.ix_port") is None
    db.close()


def test_command(old, cfg, tmp_path, capsys):
    f = tmp_path / "server.toml"
    f.write_text(f.read_text().replace("/opt/ixr/bin/xray", str(XRAY)))
    cli.main(["--config", str(f), "import-old", str(old.write())])
    assert "已导入 2 个用户" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--config", str(f), "import-old", str(tmp_path / "nowhere")])
    assert "state.json" in capsys.readouterr().err

