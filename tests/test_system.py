"""Two-step sign-in, records, backups and DNS servers. No Xray needed."""
import ast
import base64
import csv
import io
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import PASSWORD, ROOT, sign_in
from ixr import audit, backup, manage, monitor, routing, secret, totp
from ixr.app import create_app
from ixr.db.models import (
    Admin,
    AdminRecoveryCode,
    AuditLog,
    Backup,
    BackupKey,
    DnsServer,
    LoginSession,
    Pool,
    StoredSecret,
    Tutorial,
    TutorialImage,
)
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.manage import NodeIn, UserIn
from ixr.routing import DnsIn, OrderIn, PoolIn
from ixr.settings import store
from sqlalchemy import select
from starlette.testclient import TestClient

BACKUP_PASSWORD = "a long backup phrase"
UID = "33333333-3333-4333-8333-333333333333"
LOCAL = ("127.0.0.1", 5)


@pytest.fixture
def web(cfg, db, admin):
    with TestClient(create_app(cfg), client=LOCAL, base_url="http://panel") as c:
        c.other = TestClient(c.app, client=("127.0.0.1", 6), base_url="http://panel")
        sign_in(c, admin)
        yield c


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: now[0]))
    return now


def post(c, path, status=200, /, **body):
    r = c.post("/api/admin" + path, json=body)
    assert r.status_code == status, r.text
    return r.json()


def login(c, code=None, password=PASSWORD):
    r = c.post("/api/auth/admin/login", json={"username": "boss", "password": password, **({"code": code} if code else {})})
    return r.status_code, (r.json().get("error") or {}).get("code")


def records(db):
    with db.read() as s:
        return [(a.action, a.success) for a in s.scalars(select(AuditLog).order_by(AuditLog.id))]


# ---------- two-step sign-in ----------
def test_codes_are_those_of_rfc_6238():
    key = b"12345678901234567890"
    for at, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert totp.code_at(key, at // 30) == code
    assert totp.uri(key, "我的: IXR", "boss").startswith("otpauth://totp/%E6%88%91%E7%9A%84%20%20IXR:boss?secret=GEZDGNBV")


@pytest.fixture
def second(web, clock):
    """Two-step sign-in is on. `code(n)` is what the app shows n steps from now."""
    shown = post(web, "/totp/begin", current_password=PASSWORD)
    key = base64.b32decode(shown["secret"])
    assert shown["secret"] in shown["uri"]

    def code(n=0):
        return totp.code_at(key, int(clock[0]) // 30 + n)
    codes = post(web, "/totp/confirm", code=code())["recovery_codes"]
    clock[0] += 30
    return SimpleNamespace(code=code, recovery=codes, key=key, secret=shown["secret"])


def test_switching_on(web, db, clock, cfg):
    assert login(web.other) == (200, None)
    assert post(web, "/totp/begin", 422, current_password="wrong")["error"]["field"] == "current_password"
    post(web, "/totp/confirm", 409, code="123456")
    key = base64.b32decode(post(web, "/totp/begin", current_password=PASSWORD)["secret"])
    right = totp.code_at(key, int(clock[0]) // 30)
    assert post(web, "/totp/confirm", 422, code=f"{(int(right) + 1) % 10**6:06d}")["error"]["code"] == "wrong_code"
    assert web.get("/api/admin/me").json()["totp"] is False and login(web.other) == (200, None)
    codes = post(web, "/totp/confirm", code=f"{right[:3]} {right[3:]}")["recovery_codes"]
    assert len(set(codes)) == 10 and all(re.fullmatch(r"(\w{4}-){2}\w{4}", c) for c in codes)
    me = web.get("/api/admin/me").json()
    assert (me["totp"], me["recovery_codes"]) == (True, 10)
    assert web.other.get("/api/admin/me").status_code == 401  # signed in with the password alone
    with db.read() as s:
        a = s.scalar(select(Admin))
        kept = bytes(a.totp_secret_enc)
        assert key not in kept and secret.unseal(secret.load(cfg.storage.secret_key_file), totp.PURPOSE, kept) == key
        stored = set(s.scalars(select(AdminRecoveryCode.code_hash)))
        assert len(stored) == 10 and not stored & {x for c in codes for x in (c, c.replace("-", ""))}


def test_signing_in_with_a_code(web, db, second, clock):
    c = web.other
    assert login(c) == (401, "code_needed") and login(c, second.code(), "wrong-password") == (401, "wrong_login")
    assert login(c, second.code(5)) == (401, "wrong_code") and login(c, "junk") == (401, "wrong_code")
    assert login(c, second.code()) == (200, None)
    assert login(c, second.code()) == login(c, second.code(-1)) == (401, "wrong_code")  # used, and older than that
    assert login(c, second.code(1)) == (200, None)  # a phone that is a little fast
    assert login(c, second.recovery[0].upper().replace("-", " ")) == (200, None)
    assert login(c, second.recovery[0]) == (401, "wrong_code")
    assert web.get("/api/admin/me").json()["recovery_codes"] == 9
    assert ("admin_code_refused", False) in records(db)
    with db.read() as s:
        assert [a.detail for a in s.scalars(select(AuditLog).where(AuditLog.action == "admin_login"))][-1] == {"with": "recovery"}


def test_codes_cannot_be_guessed(web, second):
    c = web.other
    for _ in range(5):
        assert login(c, "000000") == (401, "wrong_code")  # the right password in between does not help
    assert login(c, second.code()) == (429, "too_many_attempts")
    assert login(c) == (401, "code_needed")
    post(web, "/totp/off", 429, current_password=PASSWORD, code=second.code())


def test_changing_and_switching_off(web, db, second, clock):
    for path in ("/totp/begin", "/totp/off", "/totp/recovery-codes"):
        assert post(web, path, 422, current_password=PASSWORD)["error"]["code"] == "wrong_code"
    new = post(web, "/totp/recovery-codes", current_password=PASSWORD, code=second.code())["recovery_codes"]
    assert login(web.other, second.recovery[1]) == (401, "wrong_code") and login(web.other, new[1]) == (200, None)
    clock[0] += 30
    post(web, "/totp/begin", current_password=PASSWORD, code=second.code())  # not finished: the old one stays valid
    clock[0] += 30
    post(web, "/totp/off", current_password=PASSWORD, code=second.code())
    assert login(web.other) == (200, None) and web.get("/api/admin/me").json()["recovery_codes"] == 0
    post(web, "/totp/recovery-codes", 409, current_password=PASSWORD)
    assert ("admin_totp_off", True) in records(db)


def test_nothing_secret_is_written_down(web, db, second, caplog):
    with caplog.at_level(logging.DEBUG):
        login(web.other, second.code())
        login(web.other, second.recovery[2])
        login(web.other, "998877")
    with db.read() as s:
        text = caplog.text + str([(a.detail, a.target_name) for a in s.scalars(select(AuditLog))])
    assert not any(x in text for x in (second.secret, second.recovery[2], "998877", PASSWORD))


def command(cfg, *args, **kw):
    f = cfg.storage.data_dir.parent / "server.toml"
    return subprocess.run([sys.executable, "-m", "ixr", "--config", str(f), *args], capture_output=True, text=True, **kw)


def test_lost_phone(cfg, db, admin):
    with db.write() as s:
        totp.switch_on(s, secret.load(cfg.storage.secret_key_file), s.scalar(select(Admin)), totp.new_key(), 1)
    db.close()
    r = command(cfg, "admin-totp-off")
    assert r.returncode == 0 and "已停用" in r.stdout, r.stderr
    with TestClient(create_app(cfg), client=LOCAL, base_url="http://panel") as c:
        assert login(c) == (200, None)


# ---------- records ----------
def test_every_action_has_words():
    """Looks through the source for the names that are written down."""
    found = set()
    for f in (ROOT / "backend/ixr").rglob("*.py"):
        for call in ast.walk(ast.parse(f.read_text())):
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "attr", getattr(call.func, "id", ""))
            if name == "add_argument":
                continue
            place = {"record": 2, "_change": 1}.get(name)
            given = [call.args[place]] if place is not None and len(call.args) > place else []
            for a in given + [k.value for k in call.keywords if k.arg == "action"]:
                found |= {x.value for x in ast.walk(a)
                          if isinstance(x, ast.Constant) and re.fullmatch(r"[a-z]+(_[a-z]+)+", str(x.value))}
    assert len(found) > 40 and found <= audit.ACTIONS.keys(), found - audit.ACTIONS.keys()


def test_records_page(web, db, cfg):
    def do(action, change):
        """What the panel does with every change, without the Xray that would have to agree."""
        with db.write() as s, audit.watch(s) as found:
            row = change(s)
            s.flush()
        with db.write() as s:
            audit.record(s, audit.Actor("admin", "boss"), action, row, changes=found)
        return row.id
    node = {"address": "node.example.com", "network": "ws"}
    n = do("node_added", lambda s: manage.save_node(s, cfg, NodeIn(name="香港", port=443, id=UID, path="/p", **node)))
    changed = NodeIn(name="香港 2", port=8443, id=UID.replace("3", "4"), path="/q", **node)
    do("node_changed", lambda s: manage.save_node(s, cfg, changed, n))
    pool = do("pool_added", lambda s: routing.save_pool(s, PoolIn(name="亚洲", member_ids=[n])))
    do("pool_changed", lambda s: routing.save_pool(s, PoolIn(name="亚洲", member_ids=[]), pool))
    post(web, "/users", 422, username="=cmd()", display_name="x", password=PASSWORD)
    with db.write() as s:
        audit.record(s, audit.Actor("user", "=cmd()", ip="198.51.100.7"), "user_login_failed", success=False)
        audit.record(s, audit.SYSTEM, "apply_failed", success=False, job=3, message="Xray 没有启动")
        s.add(AuditLog(at=datetime(2026, 1, 31, 15, 59, tzinfo=UTC), actor_type="admin", actor="old", action="pool_added",
                       success=True, detail={}))
        store.put(s, {"system.timezone": "Asia/Shanghai"}, "test")
    everything = web.get("/api/admin/audit").json()
    by = {}
    for e in everything["entries"]:
        if e["actor"] != "old":
            by.setdefault(e["action"], e)
    assert by["修改节点"]["target"] == "节点 香港 2"
    lines = "\n".join(by["修改节点"]["lines"])
    assert all(x in lines for x in ("名称：香港 → 香港 2", "端口号：443 → 8443", "路径：/p → /q", "UUID已修改")), lines
    assert by["修改自动池"]["lines"] == ["手动加入的出口：香港 2 → 空"]
    assert "手动加入的出口：空 → 香港 2" in "\n".join(by["新增自动池"]["lines"])
    assert "空" not in "\n".join(by["新增节点"]["lines"]) and "地址：node.example.com" in "\n".join(by["新增节点"]["lines"])
    assert by["应用配置失败"]["lines"] == ["Xray 没有启动"] and not by["应用配置失败"]["success"]
    assert UID not in str(everything) and UID.replace("3", "4") not in str(everything)

    def find(**kw):
        return [e["action"] for e in web.get("/api/admin/audit", params=kw).json()["entries"]]
    assert find(who="198.51.100") == ["用户登录失败"] and find(who="OLD") == ["新增自动池"]
    assert find(what="香港") == ["修改节点", "新增节点"] and find(action="pool_changed") == ["修改自动池"]
    assert set(find(result="failed")) == {"用户登录失败", "应用配置失败"} and find(who="%") == []
    # 15:59 UTC is the last minute of January in Shanghai.
    assert find(since="2026-01-31", until="2026-01-31") == ["新增自动池"] and find(until="2026-01-30") == []
    assert find(page=2) == [] and web.get("/api/admin/audit?since=junk").status_code == 422
    r = web.get("/api/admin/audit.csv", params={"who": "cmd"})
    assert "attachment" in r.headers["content-disposition"] and r.text.startswith("\ufeff时间,")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert len(rows) == 2 and rows[1][1] == "'=cmd()" and rows[1][5] == "失败"
    assert len(list(csv.reader(io.StringIO(web.get("/api/admin/audit.csv").text)))) == everything["total"] + 1
    for method in ("PUT", "DELETE", "POST"):
        assert web.request(method, "/api/admin/audit", json={}).status_code == 405


def test_long_record_files_come_in_parts(web, db):
    with db.write() as s:
        s.add_all(AuditLog(actor_type="system", actor="系统", action="usage_cleared", target_name=f"n{i}", success=True,
                           detail={}) for i in range(1203))
    names = [r[4] for r in csv.reader(io.StringIO(web.get("/api/admin/audit.csv?action=usage_cleared").text))][1:]
    assert names == [f"n{i}" for i in reversed(range(1203))]


# ---------- backups ----------
def files(cfg, end=".ixrbackup"):
    return sorted(x.name for x in cfg.storage.backup_dir.glob("*" + end))


@pytest.fixture
def backups(cfg, db):
    b = backup.Backups(cfg, db)
    b.set_password(audit.SYSTEM, BACKUP_PASSWORD)
    return b


def restored(cfg, name, password=BACKUP_PASSWORD):
    notes = backup.prepare_restore(cfg, cfg.storage.backup_dir / name, password)
    c = sqlite3.connect(cfg.storage.data_dir / "restore.db")
    try:
        return notes, [r[0] for r in c.execute("SELECT username FROM users WHERE kind = 'normal' ORDER BY id")]
    finally:
        c.close()
        (cfg.storage.data_dir / "restore.db").unlink()


def test_backup_pages(web, db, cfg):
    state = web.get("/api/admin/backups").json()
    assert not state["ready"] and state["backups"] == [] and post(web, "/backups", 409)["error"]["code"] == "no_backup_password"

    def password(new, confirm=None, current=PASSWORD, status=200):
        return post(web, "/backups/password", status, current_password=current, new_password=new, confirm_password=confirm or new)
    for wrong in (("short",), (PASSWORD,), (BACKUP_PASSWORD, "other one"), (BACKUP_PASSWORD, None, "wrong")):
        password(*wrong, status=422)
    password(BACKUP_PASSWORD)
    for _ in range(100):  # the first one is made at once
        if (state := web.get("/api/admin/backups").json())["backups"]:
            break
        time.sleep(0.1)
    assert [b["automatic"] for b in state["backups"]] == [True] and state["ready"] and state["last_at"]
    i = post(web, "/backups")["id"]
    b = web.get("/api/admin/backups").json()["backups"][0]
    r = web.get(f"/api/admin/backups/{i}/file")
    assert b["id"] == i and not b["automatic"] and len(r.content) == b["size"]
    assert b["filename"] in r.headers["content-disposition"]
    assert r.content.startswith(backup.MAGIC) and b"SQLite format" not in r.content and b"boss" not in r.content
    assert (cfg.storage.backup_dir / b["filename"]).stat().st_mode & 0o777 == 0o600
    assert web.delete(f"/api/admin/backups/{i}").status_code == 200 and len(files(cfg)) == 1
    assert web.delete(f"/api/admin/backups/{i}").status_code == web.get(f"/api/admin/backups/{i}/file").status_code == 404
    got = [a for a, _ in records(db)]
    assert {"backup_password_set", "backup_made", "backup_downloaded", "backup_deleted"} <= set(got)
    with db.read() as s:
        kept = str([a.detail for a in s.scalars(select(AuditLog))]) + str(s.scalar(select(BackupKey)).private_key)
    assert BACKUP_PASSWORD not in kept
    assert sorted(x.name for x in cfg.storage.data_dir.iterdir() if "tmp" in x.name) == []


def test_backup_opens_with_its_password_only(cfg, db, backups):
    with db.write() as s:
        manage.save_user(s, UserIn(username="alice"))
    first = backups.create(audit.SYSTEM).filename
    with db.write() as s:
        manage.save_user(s, UserIn(username="bob"))
    backups.set_password(audit.SYSTEM, "another long phrase")
    second = backups.create(audit.SYSTEM).filename
    assert restored(cfg, first)[1] == ["alice"] and restored(cfg, second, "another long phrase")[1] == ["alice", "bob"]
    for name, password in ((first, "another long phrase"), (second, BACKUP_PASSWORD), (second, "")):
        with pytest.raises(backup.BackupError, match="密码不正确"):
            restored(cfg, name, password)


@pytest.mark.parametrize("size", [0, 1, 3])
def test_damaged_backups_are_noticed(cfg, db, backups, size):
    """At different lengths, so that there is one encrypted piece, and several."""
    with db.write() as s:
        s.add_all(AuditLog(actor_type="system", actor="x", action="usage_cleared", success=True,
                           detail={"x": base64.b64encode(os.urandom(700_000)).decode()}) for _ in range(size))
    good = cfg.storage.backup_dir / backups.create(audit.SYSTEM).filename
    data = good.read_bytes()
    body = len(backup.MAGIC) + 4 + int.from_bytes(data[len(backup.MAGIC):][:4])
    piece = backup.PIECE + backup.TAG
    assert (len(data) - body > piece) == (size > 1)
    bad = {"middle": data[:body + 500] + bytes([data[body + 500] ^ 1]) + data[body + 501:], "end": data[:-1], "head": data[:body],
           "more": data + b"x", "other": b"SQLite format 3" + data, "empty": b""}
    if size > 1:
        bad |= {"last piece": data[:body + piece], "order": data[:body] + data[body + piece:] + data[body:body + piece]}
    at = data.index(b'"created_at"')
    bad["date"] = data[:at + 16] + (b"1" if data[at + 16:at + 17] != b"1" else b"2") + data[at + 17:]
    assert restored(cfg, good.name)
    for what, content in bad.items():
        good.write_bytes(content)
        with pytest.raises(backup.BackupError):
            restored(cfg, good.name)
            pytest.fail(what)
        assert not (cfg.storage.data_dir / "restore.db").exists()


def test_when_a_backup_is_due(cfg, db, backups):
    with db.write() as s:
        store.put(s, {"system.timezone": "Asia/Shanghai", "backup.hour": 4}, "test")
    four = datetime(2026, 3, 10, 20, 0, tzinfo=UTC)  # 4 o'clock on the 11th in Shanghai
    assert backups.due(four)
    with db.write() as s:
        s.add(Backup(filename="a", size=1, sha256="x", automatic=True, created_at=four + timedelta(minutes=1)))
        s.add(Backup(filename="b", size=1, sha256="x", automatic=False, created_at=four + timedelta(hours=30)))  # does not count
    for hours, want in ((1, False), (23.9, False), (24, True), (80, True)):
        assert backups.due(four + timedelta(hours=hours)) is want


def test_old_automatic_backups_go(cfg, db, backups):
    with db.write() as s:
        store.put(s, {"backup.keep": 2}, "test")
    mine = backups.create(audit.SYSTEM).filename
    made = [backups.create(audit.SYSTEM, automatic=True).filename for _ in range(4)]
    assert set(files(cfg)) == {mine, *made[2:]}
    with db.read() as s:
        assert set(s.scalars(select(Backup.filename))) == {mine, *made[2:]}


def test_failure_is_shown_and_tried_again_later(cfg, db, backups, monkeypatch):
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=1000))
    backups._not_before = 0.0
    backups.run_automatic()
    assert "磁盘空间不够" in backups.problem and backups._not_before > 0
    assert ("backup_failed", False) in records(db) and files(cfg) == []
    monkeypatch.undo()
    backups.run_automatic()
    assert backups.problem is None and len(files(cfg)) == 1


def test_list_follows_the_directory(cfg, db, backups):
    a, b = (backups.create(audit.SYSTEM).filename for _ in range(2))
    d, other = cfg.storage.backup_dir, "ixr-20260102T030405Z-auto-abcd.ixrbackup"
    (d / a).unlink()
    shutil.copy(d / b, d / other)
    (d / "unfinished.ixrbackup.part").write_text("")
    (d / "before-upgrade-1.db").write_text("")
    backups.tidy()
    with db.read() as s:
        assert {(x.filename, x.automatic) for x in s.scalars(select(Backup))} == {(b, False), (other, True)}
        assert s.scalar(select(Backup.created_at).where(Backup.automatic)) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert files(cfg, ".part") == [] and files(cfg, ".db") == ["before-upgrade-1.db"]


def test_restoring(cfg, db, admin, backups, tmp_path):
    """With the commands, as restore.sh does it. The second time on a "new server", with another master key."""
    with db.write() as s:
        manage.save_user(s, UserIn(username="alice"))
        a = s.scalar(select(Admin))
        totp.switch_on(s, secret.load(cfg.storage.secret_key_file), a, totp.new_key(), 1)
        s.add(LoginSession(admin_id=a.id, token_hash="t", password_version=1, csrf_token="c", ip="x",
                           expires_at=utcnow() + timedelta(hours=1)))
        s.add(StoredSecret(name="telegram", hint="wxyz",
                           sealed=secret.seal(secret.load(cfg.storage.secret_key_file), b"telegram", b"1:x")))
    name = str(cfg.storage.backup_dir / backups.create(audit.SYSTEM).filename)
    with db.write() as s:
        manage.save_user(s, UserIn(username="late"))
    r = command(cfg, "restore-prepare", name, input="wrong\n")
    assert r.returncode == 1 and "密码不正确" in r.stderr and "Traceback" not in r.stderr
    assert command(cfg, "restore-commit").returncode == 1
    r = command(cfg, "restore-prepare", name, input=BACKUP_PASSWORD + "\n")  # while the panel is running
    assert r.returncode == 0 and "备份时间" in r.stdout and "两步验证" not in r.stdout and "Telegram" not in r.stdout, r.stderr

    numbers = "SELECT totp_enabled FROM admins", f"SELECT count(*) FROM {LoginSession.__tablename__}", \
        "SELECT count(*) FROM stored_secrets"

    def content():
        c = sqlite3.connect(cfg.db_path)
        try:
            return ([x[0] for x in c.execute("SELECT username FROM users WHERE kind = 'normal' ORDER BY id")],
                    *(c.execute(q).fetchone()[0] for q in numbers))
        finally:
            c.close()
    assert content()[0] == ["alice", "late"]
    db.close()
    r = command(cfg, "restore-commit")
    assert r.returncode == 0, r.stderr
    assert content() == (["alice"], 1, 0, 1)
    saved = sqlite3.connect(r.stdout.strip())
    assert saved.execute("SELECT count(*) FROM users WHERE username = 'late'").fetchone()[0] == 1
    saved.close()
    assert {oct(x.stat().st_mode & 0o777) for x in cfg.storage.backup_dir.iterdir()} == {"0o600"}
    with TestClient(create_app(cfg), client=LOCAL) as c:
        assert login(c) == (401, "code_needed")

    cfg.storage.secret_key_file.unlink()
    secret.create(cfg.storage.secret_key_file)
    cfg.db_path.write_bytes(b"broken" * 1000)
    r = command(cfg, "restore-prepare", name, input=BACKUP_PASSWORD + "\n")
    assert r.returncode == 0 and "两步验证是在另一台服务器上设置的" in r.stdout and "Telegram" in r.stdout, r.stderr
    r = command(cfg, "restore-commit")
    assert r.returncode == 0 and "damaged-" in r.stdout, r.stderr
    assert content() == (["alice"], 0, 0, 0)
    with TestClient(create_app(cfg), client=LOCAL) as c:
        assert login(c) == (200, None)


# ---------- tutorials ----------
PNG = b"\x89PNG\r\n\x1a\n" + bytes(100)


def test_tutorials(web, db, cfg):
    """Written by the administrator, read by a user."""
    with db.write() as s:
        manage.save_user(s, UserIn(username="alice", password=PASSWORD))
    assert web.other.post("/api/auth/login", json={"username": "alice", "password": PASSWORD}).status_code == 200

    def seen():
        return web.other.get("/api/portal/me").json()["tutorials"]

    def put(status=200, **kw):
        r = web.put(f"/api/admin/tutorials/{i}", json={"title": "iOS", "platform": "iOS 15+", "body": "text", **kw})
        assert r.status_code == status, r.text
        return r.json().get("error")
    assert len(seen()) == 2
    i = post(web, "/tutorials", title=" iOS ", platform="iOS 15+")["id"]
    assert len(seen()) == 2 and put(422, body=" \n", enabled=True)["field"] == "body"  # hidden while it is empty
    put(body="", enabled=False)

    def upload(data, status=200):
        return post(web, f"/tutorials/{i}/images", status, data=base64.b64encode(data).decode())
    name = upload(PNG)["name"]
    assert upload(PNG)["name"] != name
    for wrong in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"", b"RIFFxxxxWAVE", PNG + bytes(1 << 20)):
        assert upload(wrong, 422)["error"]["field"] == "data"
    post(web, f"/tutorials/{i}/images", 422, data="%%%")
    post(web, "/tutorials/999/images", 404, data=base64.b64encode(PNG).decode())
    text = f"Intro\r\n\r\n![a [b]](image:{name})\r\n1. **x**\r\n"
    link = {"label": "App Store", "url": "https://apps.example.com/x?a=1"}
    assert "nothing.png" in put(422, body=text + "![x](image:nothing.png)")["message"]
    for url in ("javascript:alert(1)", "//example.com", "example.com", "https://", "https://a b", "https://u:p@example.com", "ftp://x.example"):
        assert put(422, downloads=[{**link, "url": url}])["field"] == "downloads"
    assert put(422, downloads=[{**link, "label": " "}])["field"] == "downloads" and put(422, title="x" * 65)["field"] == "title"
    picture = f"/api/portal/tutorials/{i}/images/{name}"
    assert web.other.get(picture).status_code == 404 and web.get(picture.replace("portal", "admin")).content == PNG
    put(body=text, downloads=[link], enabled=True)
    t = seen()[-1]
    assert (t["title"], t["downloads"], t["body"]) == ("iOS", [link], text.replace("\r\n", "\n").strip())
    r = web.other.get(picture)
    assert r.content == PNG and r.headers["content-type"] == "image/png" and r.headers["x-content-type-options"] == "nosniff"

    ids = [x["id"] for x in web.get("/api/admin/tutorials").json()["tutorials"]]
    assert web.put("/api/admin/tutorials-order", json={"ids": ids[::-1]}).status_code == 200
    assert [x["id"] for x in seen()] == ids[::-1]
    assert web.put("/api/admin/tutorials-order", json={"ids": ids[1:]}).status_code == 409
    used, spare = (x["name"] for x in web.get("/api/admin/tutorials").json()["tutorials"][0]["images"])
    assert used == name and web.delete(f"/api/admin/tutorials/{i}/images/{used}").status_code == 409
    assert web.delete(f"/api/admin/tutorials/{i}/images/{spare}").status_code == 200
    put(body=text, downloads=[link], enabled=False)
    assert i not in [x["id"] for x in seen()] and web.other.get(picture).status_code == 404
    for x in ids:
        assert web.delete(f"/api/admin/tutorials/{x}").status_code == 200
    assert seen() == [] and web.delete(f"/api/admin/tutorials/{i}").status_code == 404 and put(404)
    with db.read() as s:
        assert s.scalars(select(TutorialImage.id)).all() == []
    entries = web.get("/api/admin/audit").json()["entries"]
    said = {e["action"]: "\n".join(e["lines"]) for e in reversed(entries)}
    assert {"新增教程", "修改教程", "删除教程", "调整教程顺序", "上传教程图片", "删除教程图片"} <= said.keys()
    assert "Intro" not in str(entries) and any("App Store https://apps.example.com" in x for e in entries for x in e["lines"])


def test_tutorials_have_limits(web, db):
    with db.write() as s:
        i = s.scalar(select(Tutorial.id).limit(1))
        s.add_all(TutorialImage(tutorial_id=i, name=f"{n}.png", mime="image/png", data=PNG) for n in range(20))
        s.add_all(Tutorial(title="x", platform="x", body="x") for _ in range(48))
    assert post(web, "/tutorials", 409, title="a", platform="b")["error"]["code"] == "too_many"
    assert post(web, f"/tutorials/{i}/images", 409, data=base64.b64encode(PNG).decode())["error"]["code"] == "too_many"
    # The texts that came with the panel can be saved as they are.
    for t in web.get("/api/admin/tutorials").json()["tutorials"][-2:]:
        body = {k: t[k] for k in ("title", "platform", "body", "downloads", "enabled")}
        assert web.put(f"/api/admin/tutorials/{t['id']}", json=body).status_code == 200
    assert "tutorial_changed" not in [a for a, _ in records(db)]


# ---------- DNS servers ----------
@pytest.mark.parametrize("typed, kept", [
    (" 1.1.1.1 ", "1.1.1.1"), ("2001:DB8::1", "2001:db8::1"), ("TCP://1.1.1.1:5353", "tcp://1.1.1.1:5353"),
    ("tcp://[2001:db8::1]", "tcp://[2001:db8::1]"),
    ("https://dns.example.com", "https://dns.example.com/dns-query"), ("https://DNS.example.com:8443/q?a=1", "https://dns.example.com:8443/q?a=1")])
def test_dns_addresses(typed, kept):
    assert routing.dns_address(typed) == kept


@pytest.mark.parametrize("typed", [
    "", "localhost", "fakedns", "dns.example.com", "1.1.1.1:53", "https+local://1.1.1.1/dns-query", "tcp+local://1.1.1.1",
    "quic+local://1.1.1.1",
    "h2c://1.1.1.1", "tcp://1.1.1.1/x", "tcp://1.1.1.1:99999", "https://", "https://a b/x", "https://u:p@example.com/",
    "https://1.1.1.1:0/x", "1.1.1.1\n8.8.8.8"])
def test_wrong_dns_addresses(typed):
    with pytest.raises(ApiError) as e:
        routing.dns_address(typed)
    assert e.value.field == "address"


def test_dns_servers(cfg, db):
    with db.write() as s:
        n = manage.save_node(s, cfg, NodeIn(name="n", address="node.invalid", port=443, id=UID))
        fast = s.scalars(select(Pool.id).where(Pool.is_system)).one()
        old = s.scalars(select(DnsServer).order_by(DnsServer.sort_order)).all()
        x = routing.save_dns(s, DnsIn(address="9.9.9.9", domains="domain:Example.com", skip_fallback=True, outlet_type="node",
                                      outlet_id=n.id))
        assert (x.domains, x.outlet_node_id, x.sort_order > old[-1].sort_order) == (["domain:example.com"], n.id, True)
        with pytest.raises(ApiError, match="DNS 服务器 9.9.9.9"):
            manage.delete_node(s, n.id, True)
        for wrong, field in (({"outlet_type": "block"}, "outlet_type"), ({"outlet_type": "local_ip"}, "outlet_type"),
                             ({"skip_fallback": True}, "domains"), ({"outlet_id": 999}, None), ({"domains": "*"}, "domains")):
            with pytest.raises(ApiError) as e:
                routing.save_dns(s, DnsIn(**{"address": "9.9.9.9", "outlet_id": fast, **wrong}))
            assert field in (None, e.value.field)
        ids = [x.id, *(o.id for o in old)]
        routing.order_dns(s, OrderIn(ids=ids))
        assert s.scalars(select(DnsServer.id).order_by(DnsServer.sort_order)).all() == ids
        with pytest.raises(ApiError, match="刷新"):
            routing.order_dns(s, OrderIn(ids=ids[1:]))
        general = [o.id for o in old if not o.skip_fallback]
        for i in general[:-1]:
            routing.delete_dns(s, i)
    for act in (lambda s: routing.delete_dns(s, general[-1]),
                lambda s: routing.save_dns(s, DnsIn(address="1.1.1.1", enabled=False, outlet_id=fast), general[-1])):
        with pytest.raises(ApiError, match="至少要保留"), db.write() as s:
            act(s)
    with db.read() as s:
        assert s.get(DnsServer, general[-1]).enabled


def test_pool_members_are_recorded_only_when_they_change(cfg, db):
    with db.write() as s:
        n = manage.save_node(s, cfg, NodeIn(name="n", address="node.invalid", port=443, id=UID))
        with audit.watch(s) as found:
            p = routing.save_pool(s, PoolIn(name="p", member_ids=[n.id]))
        assert [c["fields"] for c in found if "members" in c["fields"]] == [{"members": [[], ["n"]]}]
        with audit.watch(s) as found:
            routing.save_pool(s, PoolIn(name="p", member_ids=[n.id]), p.id)
        assert found == []


# ---------- what the panel was started with ----------
def test_server_settings_are_shown_only(web, cfg):
    values = {x["key"]: x["value"] for x in web.get("/api/admin/server").json()["values"]}
    assert values["storage.data_dir"] == str(cfg.storage.data_dir) and values["panel.trusted_proxies"] == "无"
    assert values["panel.discover_proxy"] == "否" and values["xray.service"] == "ixr-xray.service"
    known = {f"{a}.{b}" for a, x in cfg.model_dump().items() if isinstance(x, dict) for b in x}
    assert known - set(values) <= {"panel.access_password_file"} and set(values) <= known
    for method in ("POST", "PUT", "DELETE"):
        assert web.request(method, "/api/admin/server", json={}).status_code == 405


def test_memory_is_written_down():
    now, most = monitor.memory()
    assert 10 < now <= most < 2000
