"""Links and the checks behind the admin interface. No Xray needed."""
import base64
import json
import re
import socket

import pytest
from conftest import sign_in
from ixr import manage, routing, subscription, vmess
from ixr.app import create_app
from ixr.db.models import Grant, Line, Node, Pool, Port, Rule, User
from ixr.errors import ApiError
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.settings import store
from ixr.xray.render import render
from sqlalchemy import select
from starlette.testclient import TestClient

UID = "22222222-2222-4222-8222-222222222222"


def link(**kw):
    body = {"v": "2", "ps": "日本 01", "add": "node.example.com", "port": "443", "id": UID, "aid": "0", "net": "tcp"} | kw
    return "vmess://" + base64.b64encode(json.dumps(body).encode()).decode()


def node(**kw):
    return NodeIn(**{"name": "n1", "address": "node.example.com", "port": 443, "id": UID, **kw})


# ---------- links ----------
def test_import_keeps_the_name_and_round_trips():
    got, notes = vmess.parse(link())
    assert got["name"] == "日本 01" and got["port"] == 443 and notes == []
    NodeIn(**got)
    built = vmess.build("a | b", "relay.example.com", 20001, UID)
    assert vmess.parse(built)[0] | {} == got | {"name": "a | b", "address": "relay.example.com", "port": 20001}


def test_landing_link_carries_every_setting():
    node = {"id": UID, "security": "aes-128-gcm", "network": "ws", "header_type": "none", "host": "h.example.com",
            "path": "/p", "tls": True, "sni": "s.example.com", "alpn": ["h2", "http/1.1"], "fingerprint": "chrome",
            "cert_sha256": "ab" * 32}
    got, notes = vmess.parse(vmess.node_link("落地 1", "land.example.com", 443, node))
    assert got == node | {"name": "落地 1", "address": "land.example.com", "port": 443} and notes == []
    plain = node | {"network": "tcp", "header_type": "http", "tls": False,
                    "sni": "", "alpn": [], "fingerprint": "", "cert_sha256": ""}
    got, _ = vmess.parse(vmess.node_link("x", "land.example.com", 80, plain))
    assert got == plain | {"name": "x", "address": "land.example.com", "port": 80}


def test_import_accepts_urlsafe_and_unpadded():
    raw = link(ps="??>>~~").removeprefix("vmess://")
    assert vmess.parse(" vmess://" + raw.replace("+", "-").replace("/", "_").rstrip("=") + "\n")[0]["name"] == "??>>~~"


def test_import_changes_are_announced():
    got, notes = vmess.parse(link(scy="none"))
    assert got["security"] == "auto" and len(notes) == 1


@pytest.mark.parametrize("change, word", [
    ({"net": "h2"}, "h2"), ({"net": "kcp"}, "kcp"), ({"tls": "reality"}, "reality"), ({"aid": "64"}, "alterId"),
    ({"insecure": "1"}, "证书"), ({"allowInsecure": True}, "证书"), ({"port": "x"}, "端口"), ({"type": "srtp"}, "srtp"),
    ({"scy": "rc4"}, "rc4")])
def test_import_refuses_what_it_cannot_do(change, word):
    with pytest.raises(ValueError, match=word):
        vmess.parse(link(**change))


@pytest.mark.parametrize("text", ["", "vmess://", "vmess://@@@", "ss://abc", "vmess://" + base64.b64encode(b"[1]").decode()])
def test_import_refuses_garbage(text):
    with pytest.raises(ValueError):
        vmess.parse(text)


# ---------- checks ----------
@pytest.mark.parametrize("kw, field", [
    ({"name": " "}, "name"), ({"name": "x" * 65}, "name"), ({"name": "a\nb"}, "name"), ({"address": "http://x"}, "address"),
    ({"port": 0}, "port"), ({"port": 70000}, "port"), ({"id": "nope"}, "id"), ({"security": "none"}, "security"),
    ({"network": "h2"}, "network"), ({"network": "ws", "header_type": "http"}, "header_type"), ({"host": "a b"}, "host"),
    ({"tls": True, "fingerprint": "Chrome!"}, "fingerprint"), ({"tls": True, "cert_sha256": "abcd"}, "cert_sha256"),
    ({"sni": "x.example.com"}, "tls")])
def test_bad_nodes(cfg, db, kw, field):
    with db.write() as s, pytest.raises(ApiError) as e:
        manage.save_node(s, cfg, node(**kw))
    assert e.value.field == field


def test_probe_ports_are_assigned_and_kept(cfg, db):
    with db.write() as s:
        a, b = manage.save_node(s, cfg, node()), manage.save_node(s, cfg, node(name="n2"))
        assert a.probe_port != b.probe_port and 32200 <= a.probe_port <= 32999
        first = a.probe_port
        assert manage.save_node(s, cfg, node(name="new name"), a.id).probe_port == first
        with pytest.raises(ApiError, match="n2"):
            manage.save_node(s, cfg, node(name="n2"), a.id)


def test_port_conflicts(cfg, db):
    with db.write() as s:
        n = manage.save_node(s, cfg, node())
        p = manage.save_port(s, cfg, PortIn(port=20001, alias="p"))
        store.put(s, {"entry.reserved_ports": [20009]}, "admin")
        manage.save_settings(s, cfg, {"entry.ix_port": 20002})
        api = int(cfg.xray.api.rpartition(":")[2])
        for taken in (20001, 20002, 20009, n.probe_port, cfg.panel.listen_port, api):
            with pytest.raises(ApiError) as e:
                manage.save_port(s, cfg, PortIn(port=taken, alias="q"))
            assert e.value.code == "port_conflict"
        with pytest.raises(ApiError), s.begin_nested():
            manage.save_settings(s, cfg, {"entry.ix_port": 20001})
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with pytest.raises(ApiError, match="本机其他程序"):
                manage.save_port(s, cfg, PortIn(port=other.getsockname()[1], alias="q"))
        assert manage.save_port(s, cfg, PortIn(port=20001, alias="renamed"), p.id).alias == "renamed"


def test_unknown_port_usage_means_refusal(tmp_path):
    with pytest.raises(ApiError, match="无法确认"):
        manage.listening_ports(tmp_path)


def setup_line(s, cfg):
    n = manage.save_node(s, cfg, node())
    manage.save_settings(s, cfg, {"entry.ix_port": 20002})
    manage.set_line(s, n.id, True, False)
    p = manage.save_port(s, cfg, PortIn(port=20001, alias="p"))
    s.flush()
    return n, s.scalars(select(Line)).one(), p


def test_line_needs_the_shared_port_first(cfg, db):
    with db.write() as s:
        n = manage.save_node(s, cfg, node())
        with pytest.raises(ApiError, match="IX 共享端口"):
            manage.set_line(s, n.id, True, False)


def test_grants_by_difference(cfg, db):
    with db.write() as s:
        _, ln, p = setup_line(s, cfg)
        u = manage.save_user(s, UserIn(username="alice", port_ids=[p.id], line_ids=[ln.id]))
        before = {g.kind: g.uuid for g in s.scalars(select(Grant).where(Grant.active))}
        manage.save_user(s, UserIn(username="alice", display_name="A"), u.id)  # lists left out: nothing changes
        manage.save_user(s, UserIn(username="alice", port_ids=[], line_ids=[ln.id]), u.id)
        s.flush()
        assert {g.kind: g.uuid for g in s.scalars(select(Grant).where(Grant.active))} == {"line": before["line"]}
        manage.save_user(s, UserIn(username="alice", port_ids=[p.id], line_ids=[ln.id]), u.id)
        assert s.scalar(select(Grant.uuid).where(Grant.active, Grant.kind == "port")) != before["port"]


def test_deleting_asks_first_and_keeps_history(cfg, db):
    with db.write() as s:
        n, ln, p = setup_line(s, cfg)
        u = manage.save_user(s, UserIn(username="alice", port_ids=[p.id], line_ids=[ln.id]))
        r = Rule(port_id=p.id, sort_order=1, name="r", match_all=True, outlet_type="node", outlet_node_id=n.id)
        s.add(r)
        s.flush()
        with pytest.raises(ApiError, match="规则“r”"):
            manage.delete_node(s, n.id, True)
        for act in (lambda ok: manage.delete_port(s, p.id, ok), lambda ok: manage.delete_node(s, n.id, ok)):
            with pytest.raises(ApiError) as e:
                act(False)
            assert e.value.code == "confirm_needed"
            act(True)
            s.flush()
        grants = s.scalars(select(Grant)).all()
        assert len(grants) == 2 and all(not g.active and "已删除" in g.revoke_reason for g in grants)
        assert s.get(Node, n.id).deleted_at and s.get(Port, p.id).deleted_at and s.get(Line, ln.id).deleted_at
        manage.delete_user(s, u.id)
        s.flush()
        manage.save_user(s, UserIn(username="Alice"))
        assert len(s.scalars(select(User)).all()) == 2


def test_search_takes_wildcards_literally(db):
    with db.write() as s:
        for name in ("a_b", "axb"):
            manage.save_user(s, UserIn(username=name))
        assert s.scalars(select(User.username).where(manage.search("a_"))).all() == ["a_b"]


# ---------- the interface without a usable Xray ----------
def test_pages_and_refusals(cfg, db, admin, tmp_path):
    c = cfg.model_copy(update={"xray": cfg.xray.model_copy(update={"binary": tmp_path / "none"})})
    with TestClient(create_app(c), client=("127.0.0.1", 5), follow_redirects=False) as web:
        for path in ("/", "/admin"):
            r = web.get(path)
            assert r.status_code == 200 and "<div id=\"app\">" in r.text and r.headers["cache-control"] == "no-store"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            script = re.search(r'src="(/static/[^"]+)"', r.text)[1]
            assert "immutable" in web.get(script).headers["cache-control"]
        assert web.get("/static/../app.py").status_code == web.get("/static/none.js").status_code == 404
        old = ("/admin.php", "/users-admin.php?x=1", "/user.php")
        assert [web.get(p).headers["location"] for p in old] == ["/admin", "/admin", "/"]
        r = web.post("/api/auth/login", content=b"x" * 3_000_000)  # from a stranger
        assert r.status_code == 413 and r.json()["error"]["code"] == "too_large"
        sign_in(web, admin)
        # No Xray here: nothing is saved, and the administrator is told why.
        r = web.post("/api/admin/users", json={"username": "alice"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "xray_refused"
        assert web.get("/api/admin/users").json()["total"] == 0
        r = web.post("/api/admin/users", json={"username": "alice", "password": 5})
        assert r.json()["error"] == {"code": "invalid_input", "message": "提交的内容格式不对", "field": "password"}


def test_subscription_errors(cfg, db):
    with db.write() as s:
        u = manage.save_user(s, UserIn(username="alice"))
        token = u.sub_token
    with TestClient(create_app(cfg), client=("127.0.0.1", 5)) as c:
        assert c.get("/subscription.php").status_code == 404
        assert c.get(f"/subscription.php?token={'0' * 64}").status_code == 404
        assert c.get(f"/subscription.php?token={token}&format=quantumult").status_code == 400
        assert c.get(f"/subscription.php?token={token}&format=surge").status_code == 503  # no public address yet
        with db.write() as s:
            s.get_one(User, u.id).enabled = False
        r = c.get(f"/subscription.php?token={token}")
        assert r.status_code == 403 and "已停用" in r.text
        codes = [c.get("/subscription.php").status_code for _ in range(40)]
        assert codes[-1] == 429 and codes[0] == 404


# ---------- lines, sniffing, deleting ----------
def test_line_names_and_order(cfg, db):
    with db.write() as s:
        n, ln, p = setup_line(s, cfg)
        m = manage.save_node(s, cfg, node(name="n2"))
        manage.set_line(s, m.id, True, False)
        s.flush()
        other = s.scalars(select(Line).where(Line.node_id == m.id)).one()
        store.put(s, {"entry.ixr_address": "relay.example.com"}, "t")
        u = manage.save_user(s, UserIn(username="alice", port_ids=[p.id], line_ids=[ln.id, other.id]))
        s.flush()

        def names():
            s.flush()
            return [x.name for x in subscription.entries(s, u)]
        assert names() == ["alice | IXR | p", "alice | IX | n1", "alice | IX | n2"]
        manage.order_lines(s, [other.id, ln.id])
        assert manage.rename_line(s, ln.id, "  Tokyo ").id == n.id
        assert names() == ["alice | IXR | p", "alice | IX | n2", "alice | IX | Tokyo"]
        manage.rename_line(s, ln.id, " ")
        assert ln.display_name is None and names()[-1] == "alice | IX | n1"
        for ids in ([ln.id], [ln.id, ln.id, other.id], [ln.id, 99]):
            with pytest.raises(ApiError) as e:
                manage.order_lines(s, ids)
            assert e.value.code == "changed_meanwhile"
        with pytest.raises(ApiError):
            manage.rename_line(s, ln.id, "x" * 65)
        # What a grant was for is written down when it ends, not when it began.
        manage.rename_line(s, ln.id, "Tokyo")
        g = s.scalars(select(Grant).where(Grant.line_id == ln.id)).one()
        assert g.target_name == "n1" and manage.target_name(s, g) == "Tokyo"
        manage.set_line(s, n.id, False, True)
        manage.rename_line(s, ln.id, "Osaka")
        assert g.target_name == manage.target_name(s, g) == "Tokyo"


def test_sniffing_belongs_to_the_port(cfg, db):
    with db.write() as s:
        p = manage.save_port(s, cfg, PortIn(port=20001, alias="p"))
        s.flush()
        assert p.sniffing and p.sniff_route_only
        manage.save_port(s, cfg, PortIn(port=20001, alias="p", sniffing=False, sniff_route_only=False), p.id)
        manage.save_port(s, cfg, PortIn(port=20001, alias="q"), p.id)  # left out: as it was
        s.flush()
        assert not p.sniffing and not p.sniff_route_only and "sniffing" not in render(s, "127.0.0.1:1")["inbounds"][0]
        manage.save_port(s, cfg, PortIn(port=20001, alias="q", sniffing=True), p.id)
        s.flush()
        assert render(s, "127.0.0.1:1")["inbounds"][0]["sniffing"]["routeOnly"] is False


def test_deleting_a_node_names_its_pools(cfg, db):
    def question(n):
        with pytest.raises(ApiError) as e:
            manage.delete_node(s, n.id, False)
        assert e.value.code == "confirm_needed" and n.deleted_at is None
        return e.value.message
    with db.write() as s:
        system = s.scalars(select(Pool.name).where(Pool.is_system)).one()
        a, b = manage.save_node(s, cfg, node(name="HK 1")), manage.save_node(s, cfg, node(name="JP 1"))
        s.flush()
        routing.save_pool(s, routing.PoolIn(name="asia", member_ids=[a.id, b.id]))
        routing.save_pool(s, routing.PoolIn(name="harbour", keyword="hk"))
        s.flush()
        said = question(a)
        assert f"自动池 {system}、asia、harbour 里移除" in said and "自动池 harbour 变空" in said and "授权" not in said
        assert "harbour" not in question(b) and "变空" not in question(b)
        manage.save_node(s, cfg, node(name="HK 1", enabled=False), a.id)
        s.flush()
        assert "asia" in question(a) and "harbour" not in question(a) and "变空" not in question(a)
        manage.delete_node(s, a.id, True)
        s.flush()
        assert f"自动池 {system}、asia 变空" in question(b)
