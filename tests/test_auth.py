"""Signing in, sessions, limits, the portal and what gets written down. No Xray needed."""
import re
import subprocess
import sys
from datetime import timedelta

import bcrypt
import pytest
from conftest import PASSWORD, sign_in
from ixr import auth, manage, passwords
from ixr.app import OLD_PAGES, create_app
from ixr.db import lifecycle
from ixr.db.models import Admin, AuditLog, Grant, LoginSession, Node, User
from ixr.db.types import utcnow
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.settings import store
from sqlalchemy import select
from starlette.testclient import TestClient

UID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def web(cfg, db, admin):
    with db.write() as s:
        manage.save_user(s, UserIn(username="alice", password=PASSWORD))
        manage.save_user(s, UserIn(username="nopass"))
    with TestClient(create_app(cfg), client=("127.0.0.1", 5), base_url="http://panel", follow_redirects=False) as c:
        c.other = TestClient(c.app, client=("127.0.0.1", 6), base_url="http://panel")  # a second browser
        yield c


def login(c, name, password, role="user", **kw):
    path = "/api/auth/admin/login" if role == "admin" else "/api/auth/login"
    return c.post(path, json={"username": name, "password": password}, **kw)


def actions(db):
    with db.read() as s:
        return [(a.action, a.actor_type, a.actor, a.success) for a in s.scalars(select(AuditLog).order_by(AuditLog.id))]


# ---------- hashes ----------
def test_hashes():
    h = passwords.hash_password("geheim123")
    assert h.startswith("$argon2id$") and passwords.verify(h, "geheim123") and not passwords.verify(h, "geheim124")
    assert all(re.fullmatch(r"[A-Za-z0-9]{16}", passwords.generate()) for _ in range(200))
    assert not passwords.outdated(h) and not passwords.verify(None, "x") and not passwords.verify("junk", "x")


def test_php_hashes():
    long = "密" * 40  # 120 bytes: PHP looks at the first 72 only
    php = bcrypt.hashpw(long.encode()[:72], bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$")
    assert passwords.verify(php, long) and passwords.verify(php, long + "x") and not passwords.verify(php, "密" * 23)
    assert passwords.outdated(php) and not passwords.verify("$2y$04$broken", "x")


# ---------- signing in ----------
def test_sign_in_and_out(web, db):
    r = login(web, "ALICE ", PASSWORD, headers={"X-Forwarded-Proto": "https"})
    cookie = r.headers["set-cookie"]
    assert r.status_code == 200 and re.search(r"ixr_user=\S{40,}; HttpOnly; Max-Age=604800; Path=/; SameSite=lax; Secure", cookie)
    login(web, "alice", PASSWORD)
    me = web.get("/api/portal/me").json()
    assert me["username"] == "alice" and me["status"] == "active" and me["last_login_at"]
    with db.read() as s:
        stored = {x.token_hash for x in s.scalars(select(LoginSession))}
    assert not any(web.cookies["ixr_user"] in x for x in stored)
    kept = web.cookies["ixr_user"]
    assert web.post("/api/auth/logout").status_code == 200 and "ixr_user" not in web.cookies
    assert web.get("/api/portal/me", cookies={"ixr_user": kept}).status_code == 401  # gone on the server too


def test_roles_are_separate(web, admin):
    assert login(web, admin, PASSWORD).status_code == 401  # an administrator is not a user
    assert login(web, "alice", PASSWORD, "admin").status_code == 401
    login(web, "alice", PASSWORD)
    assert web.get("/api/admin/me").status_code == 401
    assert web.get("/api/admin/me", cookies={"ixr_admin": web.cookies["ixr_user"]}).status_code == 401


def test_every_interface_asks_for_a_session(web):
    """Also those somebody adds later."""
    open_ones = {"/", "/admin", "/api/health", "/subscription.php", "/api/auth/login", "/api/auth/logout",
                 "/api/auth/admin/login", "/api/auth/admin/logout", "/static", *OLD_PAGES}

    def walk(routes, prefix=""):
        for r in routes:
            if inner := getattr(getattr(r, "original_router", None), "routes", None):
                yield from walk(inner, prefix)
            elif path := getattr(r, "path", None):
                yield prefix + path, getattr(r, "methods", None) or {"GET"}
    seen = 0
    for path, methods in walk(web.app.app.app.routes):
        if path in open_ones:
            continue
        for method in methods - {"HEAD"}:
            r = web.request(method, re.sub(r"\{\w+\}", "1", path), json={})
            assert (r.status_code, r.json()["error"]["code"]) == (401, "signed_out"), (method, path, r.text)
            seen += 1
    assert seen > 25


def test_same_answer_for_unknown_name_and_wrong_password(web, db):
    answers = [login(web, n, "wrong-password").json() for n in ("alice", "nobody", "nopass", "x" * 5000)]
    assert len({str(a) for a in answers}) == 1 and answers[0]["error"]["message"] == "用户名或密码不正确"
    # People type passwords into the name field, so unknown names are not kept.
    assert "nobody" not in str(actions(db)) and ("user_login_failed", "user", "alice", False) in actions(db)


def test_too_many_failures(web, db, admin):
    for _ in range(5):
        assert login(web, "alice", "wrong-password").status_code == 401
    r = login(web, "Alice", PASSWORD)  # even the right one, written differently
    assert r.status_code == 429 and "15 分钟" in r.json()["error"]["message"]
    assert login(web, admin, PASSWORD, "admin").status_code == 200  # others are not affected
    for i in range(25):
        login(web, f"guess{i}", "wrong-password")
    assert login(web, admin, PASSWORD, "admin").status_code == 429  # now it is the address


def test_limiter():
    now = [1000.0]
    x = auth.Limiter(lambda: now[0])

    def fail(n):
        for _ in range(n):
            x.failed(("user", "a"), 5, 900, 900)
    fail(4)
    now[0] += 901
    fail(4)
    assert x.wait(("user", "a")) == 0  # the first four are too old to count
    fail(1)
    assert x.wait(("user", "b"), ("user", "a")) == 900 and x.wait(("user", "b")) == 0
    now[0] += 900
    assert x.wait(("user", "a")) == 0
    fail(4)
    x.forget(("user", "a"))
    fail(4)
    assert x.wait(("user", "a")) == 0
    assert auth._address("2001:db8:1:2:3::4") == auth._address("2001:db8:1:2::9") != auth._address("2001:db8:1:3::9")


def test_changes_need_the_token_and_our_own_page(web, admin):
    login(web, admin, PASSWORD, "admin")
    csrf = web.get("/api/admin/me").json()["csrf"]
    body = {"current_password": PASSWORD, "new_password": "short", "confirm_password": "short"}
    for headers, code in (({}, "csrf"), ({"X-CSRF-Token": "0" * 32}, "csrf"),
                          ({"X-CSRF-Token": csrf, "Sec-Fetch-Site": "cross-site"}, "wrong_origin"),
                          ({"X-CSRF-Token": csrf, "Origin": "https://evil.example.com"}, "wrong_origin"),
                          ({"X-CSRF-Token": csrf, "Origin": "http://panel"}, "invalid_input"),
                          # A proxy that replaces the host name must not lock everybody out.
                          ({"X-CSRF-Token": csrf, "Origin": "https://real.example.com", "Sec-Fetch-Site": "same-origin"},
                           "invalid_input")):
        assert web.post("/api/admin/password", json=body, headers=headers).json()["error"]["code"] == code
    assert login(web, admin, PASSWORD, "admin", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_old_hash_is_replaced_after_sign_in(web, db):
    php = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$")
    with db.write() as s:
        s.scalar(select(User).where(User.username == "alice")).password_hash = php
    assert login(web, "alice", PASSWORD).status_code == login(web, "alice", PASSWORD).status_code == 200
    with db.read() as s:
        assert s.scalar(select(User.password_hash).where(User.username == "alice")).startswith("$argon2id$")


def test_sessions_end(web, db):
    login(web, "alice", PASSWORD)
    assert web.get("/api/portal/me").status_code == 200
    with db.write() as s:
        s.scalar(select(LoginSession)).expires_at = utcnow() - timedelta(seconds=1)
    assert web.get("/api/portal/me").status_code == 401
    login(web, "alice", PASSWORD)
    with db.write() as s:  # the administrator sets a new password
        u = s.scalar(select(User).where(User.username == "alice"))
        manage.save_user(s, UserIn(username="alice", password="another-one"), u.id)
    assert web.get("/api/portal/me").status_code == 401 and login(web, "alice", "another-one").status_code == 200
    with db.write() as s:
        manage.delete_user(s, u.id)
    assert web.get("/api/portal/me").status_code == login(web, "alice", "another-one").status_code == 401


def test_administrator_changes_the_password(web, db, admin):
    login(web, admin, PASSWORD, "admin")
    login(web.other, admin, PASSWORD, "admin")
    web.headers["X-CSRF-Token"] = web.get("/api/admin/me").json()["csrf"]

    def change(current, new, confirm=None):
        r = web.post("/api/admin/password", json={"current_password": current, "new_password": new,
                                                  "confirm_password": new if confirm is None else confirm})
        return r.status_code, r.json().get("error", {}).get("field")
    assert change("wrong-password", "new-password") == (422, "current_password")
    assert change(PASSWORD, "new-password", "other") == (422, "confirm_password")
    assert change(PASSWORD, PASSWORD) == change(PASSWORD, "x" * 201) == change(PASSWORD, "") == (422, "new_password")
    assert change(PASSWORD, "new-password") == (200, None)
    assert web.get("/api/admin/me").status_code == 200 and web.other.get("/api/admin/me").status_code == 401
    assert login(web.other, admin, PASSWORD, "admin").status_code == 401
    assert ("admin_password_changed", "admin", admin, True) in actions(db)


# ---------- portal ----------
def test_portal(web, cfg, db):
    with db.write() as s:
        store.put(s, {"entry.ixr_address": "relay.example.com", "system.public_url": "https://panel.example.com"}, "t")
        p = manage.save_port(s, cfg, PortIn(port=20001, alias="main"))
        u = s.scalar(select(User).where(User.username == "alice"))
        manage.save_user(s, UserIn(username="alice", quota_bytes=1000, port_ids=[p.id]), u.id)
    login(web, "alice", PASSWORD)
    me = web.get("/api/portal/me").json()
    assert [n["name"] for n in me["nodes"]] == ["alice | IXR | main"] and me["subscriptions"]["surge"].endswith("format=surge")
    assert [t["title"] for t in me["tutorials"]] == ["v2rayN 基础使用", "v2rayNG 安卓基础使用"]
    names = re.findall(r"image:([\w.-]+)", me["tutorials"][0]["body"])
    for name in names:
        r = web.get(f"/api/portal/tutorials/{me['tutorials'][0]['id']}/images/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/") and "private" in r.headers["cache-control"]
    assert len(names) == 4 and web.get("/api/portal/tutorials/1/images/nothing.png").status_code == 404
    with db.write() as s:  # no way in: no links, tokens or nodes in the answer either
        s.get_one(User, u.id).period_up = 1000
    me = web.get("/api/portal/me")
    assert me.json()["status"] == "quota_exhausted" and "vmess://" not in me.text and "token=" not in me.text
    assert me.json()["nodes"] == me.json()["tutorials"] == []


def test_user_changes_own_profile(web, db):
    login(web, "alice", PASSWORD)
    web.headers["X-CSRF-Token"] = web.get("/api/portal/me").json()["csrf"]

    def save(**kw):
        r = web.put("/api/portal/profile", json={"display_name": "alice", "current_password": PASSWORD, **kw})
        return r.json().get("error", {}).get("message", "ok")
    assert save() == "没有需要保存的修改" and save(current_password="wrong-password") == "当前密码不正确"
    assert save(display_name="爱丽丝") == "ok" and "可见字符" in save(display_name=" ")
    assert save(display_name="爱丽丝", new_password="short", confirm_password="short").startswith("密码需要")
    assert save(display_name="爱丽丝", new_password="new-password", confirm_password="new-password") == "ok"
    assert web.get("/api/portal/me").json()["display_name"] == "爱丽丝" and login(web, "alice", "new-password").status_code == 200
    web.headers["X-CSRF-Token"] = web.get("/api/portal/me").json()["csrf"]
    assert web.put("/api/portal/profile", json={"display_name": "x", "current_password": "y", "status": "z"}).status_code == 422


# ---------- limits in the form ----------
def test_user_limits(db):
    with db.write() as s:
        u = manage.save_user(s, UserIn(username="bob", quota_bytes=5, expires_at="2099-01-31T23:59", reset_mode="weekly",
                                       reset_value=1))
        assert u.expires_at.isoformat() == "2099-01-31T23:59:00+08:00" and u.next_reset_at and u.password_hash is None
        manage.save_user(s, UserIn(username="bob", enabled=False), u.id)  # left out: unchanged
        assert (u.quota_bytes, u.reset_mode, u.status) == (5, "weekly", "disabled")
        manage.save_user(s, UserIn(username="bob", quota_bytes=None, expires_at=None, reset_mode="none"), u.id)
        assert (u.quota_bytes, u.expires_at, u.next_reset_at) == (None, None, None)
        for kw, field in (({"quota_bytes": 0}, "quota_bytes"), ({"expires_at": "soon"}, "expires_at"),
                          ({"password": "short"}, "password"), ({"reset_mode": "monthly_day", "reset_value": 32}, "reset_value"),
                          ({"reset_mode": "weekly"}, "reset_value"),
                          ({"reset_mode": "daily"}, "reset_mode")):
            with pytest.raises(manage.ApiError) as e:
                manage.save_user(s, UserIn(username="bob", **kw), u.id)
            assert e.value.field == field


# ---------- records ----------
def test_records_say_what_changed_but_no_secrets(cfg, db):
    with db.write() as s:
        with manage.auth.audit.watch(s) as changes:
            n = manage.save_node(s, cfg, NodeIn(name="n1", address="node.example.com", port=443, id=UID))
            manage.save_settings(s, cfg, {"entry.ix_port": 20002})
            manage.set_line(s, n.id, True, False)
            u = manage.save_user(s, UserIn(username="alice", password=PASSWORD, line_ids=[1]))
        text = str(changes)
        assert {c["table"] for c in changes} == {"nodes", "settings", "users", "grants", "lines"}
        secrets = (UID, PASSWORD, u.sub_token, u.password_hash, s.scalar(select(Grant.uuid)))
        assert not any(x in text for x in secrets)
        with manage.auth.audit.watch(s) as changes:
            manage.save_user(s, UserIn(username="alice", display_name="A", quota_bytes=7), u.id)
        assert all(c["table"] == "users" and c["name"] == "alice" for c in changes)
        assert {k: v for c in changes for k, v in c["fields"].items()} == {
            "display_name": ["alice", "A"], "quota_bytes": [None, 7]}
        assert s.get(Node, n.id)


# ---------- server command ----------
def test_admin_password_command(cfg, db):
    db.close()

    def ixr(*args):
        f = cfg.storage.data_dir.parent / "server.toml"
        return subprocess.run([sys.executable, "-m", "ixr", "--config", str(f), "admin-password", *args],
                              capture_output=True, text=True)

    def works(name, password):
        with TestClient(create_app(cfg), client=("127.0.0.1", 5)) as c:
            return login(c, name, password, "admin").status_code == 200
    first = ixr("--username", "boss")
    assert first.returncode == 0 and "boss" in first.stderr, first.stderr
    password = first.stdout.strip()
    assert len(password) == 16 and works("boss", password)
    assert ixr("--if-missing").stdout == "" and works("boss", password)
    second = ixr().stdout.strip()
    assert second != password and works("boss", second) and not works("boss", password)
    assert ixr("--username", "a b").returncode == 1
    with lifecycle.exclusive(cfg):
        assert "停止面板" in ixr().stderr
    d = lifecycle.open_database(cfg)
    with d.read() as s:
        assert len(s.scalars(select(Admin)).all()) == 1
    d.close()


def test_sign_in_helper(web, admin):
    sign_in(web, admin)
    assert web.get("/api/admin/users-summary").json() == {"total": 2, "active": 2, "port_grants": 0, "line_grants": 0}
