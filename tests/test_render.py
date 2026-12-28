"""The generated configuration: rule order, tags, outlets (spec sections 4 and 8.7)."""
import ipaddress
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from ixr.db.models import DnsServer, Grant, Line, Node, Pool, PoolMember, Port, Rule, User
from ixr.settings import store
from ixr.xray.render import blocked_networks, dump, render, structure, users_by_inbound
from ixr.xray.runtime import Xray, XrayError
from lab import XRAY
from sqlalchemy import select

API = "127.0.0.1:10086"
PARAMS = {"id": "11111111-1111-4111-8111-111111111111", "security": "auto", "network": "tcp", "header_type": "none", "host": "",
          "path": "", "tls": False, "sni": "", "alpn": [], "fingerprint": "", "cert_sha256": ""}


def node(name, probe, **kw):
    params = PARAMS | {k: kw.pop(k) for k in list(kw) if k in PARAMS}
    return Node(name=name, address="node.example.com", port=443, params=params, probe_port=probe, **kw)


@pytest.fixture
def full(db):
    """Two nodes, one of them in the DN42 pool, two ports, one line, two users."""
    with db.write() as s:
        store.put(s, {"entry.ix_port": 20002}, "admin")
        a, b = node("US", 32201), node("US-2 dn42", 32202)
        s.add_all([a, b])
        s.flush()
        p1 = Port(port=20001, alias="one", outlet_type="pool", outlet_pool_id=1)
        p2 = Port(port=20003, alias="two", outlet_type="node", outlet_node_id=b.id)
        ln = Line(node_id=a.id, sort_order=10)
        u1 = User(username="alice", display_name="A", sub_token="a" * 64)
        u2 = User(username="bob", display_name="B", sub_token="b" * 64)
        s.add_all([p1, p2, ln, u1, u2])
        s.flush()
        s.add_all([
            Rule(port_id=p1.id, sort_order=20, name="second", ips=["203.0.113.0/24"],
                 outlet_type="local_ip", outlet_ip="203.0.113.9"),
            Rule(port_id=p1.id, sort_order=10, name="first", domains=["domain:example.org"],
                 outlet_type="node", outlet_node_id=a.id),
            Rule(port_id=p1.id, sort_order=5, name="off", match_all=True, enabled=False, outlet_type="block"),
            Grant(user_id=u1.id, kind="port", port_id=p1.id, target_name="one", uuid=str(uuid.uuid4())),
            Grant(user_id=u1.id, kind="line", line_id=ln.id, target_name="US", uuid=str(uuid.uuid4())),
            Grant(user_id=u2.id, kind="line", line_id=ln.id, target_name="US", uuid=str(uuid.uuid4())),
        ])
    return db


def make(db):
    with db.read() as s:
        return render(s, API)


def rules(c):
    return [(r["ruleTag"], r.get("outboundTag") or r["balancerTag"]) for r in c["routing"]["rules"]]


def test_rule_order_and_outlets(full):
    c = make(full)
    P1, P2 = "port-000001", "port-000002"
    assert rules(c) == [
        ("probe-000001", "node-000001"), ("probe-000002", "node-000002"),
        ("dns-000001", "pool-000002"), ("dns-000002", "pool-000001"), ("dns-000003", "pool-000001"),
        ("hijack-dns", "dns-out"), ("no-private", "block"), ("line-000001", "node-000001"), ("line-rest", "block"),
        ("rule-000001", "pool-000002"), ("rule-000002", "pool-000002"),
        ("rule-000004", "node-000001"), ("rule-000003", "local-203.0.113.9"),
        (f"default-{P1}", "pool-000001"), (f"default-{P2}", "node-000002"), ("rest", "block"),
    ]
    by = {r["ruleTag"]: r for r in c["routing"]["rules"]}
    assert by["no-private"]["inboundTag"] == [P1, P2, "ix"] and by["hijack-dns"]["inboundTag"] == [P1, P2]
    assert by["rule-000001"]["inboundTag"] == [P1, P2] and by["rule-000004"]["inboundTag"] == [P1]
    assert c["outbounds"][0] == {"tag": "block", "protocol": "blackhole"}
    assert [b["fallbackTag"] for b in c["routing"]["balancers"]] == ["block", "block"]
    assert [b["selector"] for b in c["routing"]["balancers"]] == [["node-000001", "node-000002"], ["node-000002"]]
    assert c["observatory"]["enableConcurrency"] is True
    assert all(i["listen"] == "127.0.0.1" for i in c["inbounds"] if i["protocol"] == "socks")


def test_line_rule_matches_only_its_own_line(full):
    pattern = next(r for r in make(full)["routing"]["rules"] if r["ruleTag"] == "line-000001")["user"][0].removeprefix("regexp:")
    assert re.search(pattern, "u12.l1.g87@ixr.local")
    assert not any(re.search(pattern, x) for x in ("u12.l10.g1@ixr.local", "u1.l21.g1@ixr.local", "u1.p1.g1@ixr.local"))


def test_direct_outlet_has_its_own_protection(full):
    out = next(o for o in make(full)["outbounds"] if o["protocol"] == "freedom")
    block, allow = out["settings"]["finalRules"]
    assert block["action"] == "block" and block["delay"] == "0" and "127.0.0.0/8" in block["ip"] and allow == {"action": "allow"}


def test_same_content_same_bytes(full):
    assert dump(make(full)) == dump(make(full))


def test_names_and_users_do_not_change_the_structure(full):
    before = make(full)
    with full.write() as s:
        s.get_one(Node, 1).name = "Tokyo"
        s.get_one(Port, 1).alias = "renamed"
        s.get_one(User, 2).enabled = False
    after = make(full)
    assert structure(after) == structure(before) and after != before
    assert {t: len(u) for t, u in users_by_inbound(after).items()} == {"port-000001": 1, "port-000002": 0, "ix": 1}


@pytest.mark.parametrize("change", [
    {"enabled": False}, {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}, {"deleted_at": datetime.now(UTC)},
    {"quota_bytes": 100, "period_up": 60, "period_down": 40}])
def test_users_who_may_not_connect_are_left_out(full, change):
    with full.write() as s:
        for k, v in change.items():
            setattr(s.get_one(User, 1), k, v)
    assert not any(e.startswith("u1.") for u in users_by_inbound(make(full)).values() for e in u)


def test_missing_outlets_block(full):
    """F-35: never fall through to another way out."""
    with full.write() as s:
        s.get_one(Node, 1).enabled = False
        s.get_one(Node, 2).enabled = False
    c = make(full)
    got = dict(rules(c))
    assert got["rule-000004"] == got["rule-000001"] == got["default-port-000001"] == got["default-port-000002"] == "block"
    assert "observatory" not in c and c["routing"]["balancers"] == []
    assert users_by_inbound(c)["ix"] == {}  # the line has no node, so nobody can use it


def test_empty_system(db):
    c = make(db)
    assert c["inbounds"] == [] and [o["tag"] for o in c["outbounds"]] == ["block", "dns-out"]
    assert not any(r.get("inboundTag") == [] for r in c["routing"]["rules"])


def test_pool_members_and_fallback(full):
    with full.write() as s:
        pool = Pool(name="mine", fallback_type="node", fallback_node_id=1)
        s.add(pool)
        s.flush()
        s.add(PoolMember(pool_id=pool.id, node_id=2))
    b = make(full)["routing"]["balancers"][2]
    assert b["selector"] == ["node-000002"] and b["fallbackTag"] == "node-000001"


def test_blocked_networks():
    nets = [ipaddress.ip_network(n) for n in blocked_networks(["172.20.0.0/14", "fd00::/8", "127.0.0.0/8"])]

    def blocked(ip):
        return any(ipaddress.ip_address(ip) in n for n in nets if n.version == ipaddress.ip_address(ip).version)
    assert all(map(blocked, ["127.0.0.1", "10.1.1.1", "172.16.0.1", "172.24.0.1", "192.168.0.1", "169.254.169.254", "100.64.0.1",
                             "::1", "fc00::1", "fe80::1", "255.255.255.255"]))
    assert not any(map(blocked, ["172.20.0.1", "172.23.255.255", "fd12::1", "1.2.3.4", "2001:db8::1", "172.32.0.1"]))
    assert not any(ipaddress.ip_network("10.0.0.0/8") == n for n in
                   map(ipaddress.ip_network, blocked_networks(["0.0.0.0/0"])))


@pytest.mark.parametrize("params", [
    {}, {"header_type": "http", "host": "h.example.com", "path": "/p"}, {"security": "aes-128-gcm"},
    {"security": "chacha20-poly1305"}, {"network": "ws", "path": "/w", "host": "h.example.com"},
    {"network": "ws", "tls": True, "sni": "s.example.com", "alpn": ["http/1.1"], "fingerprint": "chrome"},
    {"network": "grpc", "path": "svc"},
    {"network": "grpc", "path": "svc", "tls": True, "cert_sha256": "ab" * 32 + "," + "cd" * 32}])
def test_real_xray_accepts_every_kind_of_node(full, cfg, params):
    with full.write() as s:
        s.get_one(Node, 1).params = PARAMS | params
    assert XRAY.exists(), "needs the real Xray, see README"
    Xray(cfg.xray.model_copy(update={"binary": XRAY}), cfg.storage.data_dir).test(dump(make(full)))


def test_real_xray_refuses_nonsense_with_a_readable_reason(full, cfg):
    with full.write() as s:
        s.scalars(select(Rule).where(Rule.name == "first")).one().domains = ["geosite:no-such-list"]
        s.scalars(select(DnsServer)).first().enabled = False
    x = Xray(cfg.xray.model_copy(update={"binary": XRAY}), cfg.storage.data_dir)
    with pytest.raises(XrayError, match="(?i)no-such-list"):
        x.test(dump(make(full)))
    assert not list(cfg.storage.data_dir.glob("xray-*"))
