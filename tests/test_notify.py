"""Messages through Telegram (N-03), against a pretended Telegram on this machine."""
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from conftest import PASSWORD, sign_in
from ixr import api, audit, manage, monitor, notify, secret
from ixr.app import create_app
from ixr.db.models import Alert, AuditLog, Job, Node, NodeStatus, NodeTest, Pool, StoredSecret, User
from ixr.manage import NodeIn, UserIn
from ixr.settings import store
from sqlalchemy import select
from starlette.testclient import TestClient

TOKEN = "123456789:" + "AbCdEfGh" * 4 + "wxyz"
NOW = datetime(2030, 3, 10, 5, 0, tzinfo=UTC)
UID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def telegram():
    """What it was sent is in `got`; what it answers is taken from `answer`."""
    t = SimpleNamespace(got=[], paths=[], answer=(200, {"ok": True}))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            t.paths.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, answer = t.answer
            if status == 200:
                t.got.append(body)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    t.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield t
    server.shutdown()
    server.server_close()


@pytest.fixture
def bot(cfg, db, telegram, monkeypatch):
    """The notifier without its thread. `later` moves the clock, `news` is one round and returns the lines that arrived."""
    now = [NOW]
    monkeypatch.setattr(notify, "utcnow", lambda: now[0])
    key = secret.load(cfg.storage.secret_key_file)
    applier = SimpleNamespace(lock=threading.Lock(), problem=None, service=SimpleNamespace(pid=lambda: applier.pid), pid=5)
    n = notify.Notifier(db, applier, SimpleNamespace(problem=None), lambda: key)
    with db.write() as s:
        store.put(s, {"notify.telegram_api": telegram.url, "notify.telegram_chat": "42", "system.panel_name": "IXR"}, "test")
        s.add(StoredSecret(name=notify.TOKEN, sealed=secret.seal(key, notify.PURPOSE, TOKEN.encode()), hint="wxyz"))

    def news():
        telegram.got.clear()
        n._not_before = 0.0
        n.round()
        assert len(telegram.got) <= 1
        return telegram.got[0]["text"].split("\n")[1:] if telegram.got else []

    def later(**kw):
        now[0] += timedelta(**kw)
    n.news, n.later, n.now = news, later, now
    return n


def nodes(s, cfg, *names):
    return [manage.save_node(s, cfg, NodeIn(name=x, address="node.invalid", port=443, id=UID)) for x in names]


def set_state(db, bot, state, *ids):
    """What the monitor would have found: TCP state and the last three tests."""
    with db.write() as s:
        for i in ids:
            if st := s.get(NodeStatus, i):
                s.delete(st)
                s.flush()
            same = monitor.fingerprint(s.get_one(Node, i))
            s.add(NodeStatus(node_id=i, fingerprint=same, state=state, ok_count=0, fail_count=0))
            add_tests(s, bot, i, state == "ok")


def add_tests(s, bot, i, ok, pool=None, times=3):
    s.add_all(NodeTest(node_id=i, pool_id=pool, at=bot.now[0], ok=ok, ms=20 if ok else None) for _ in range(times))


def test_availability_counts_every_test(cfg, db, monkeypatch):
    monkeypatch.setattr(api, "utcnow", lambda: NOW)
    with db.write() as s:
        good, mixed = (n.id for n in nodes(s, cfg, "good", "mixed"))
        for minutes, second in ((5, True), (15, False), (65, True), (75, True), (85, False), (95, False), (60 * 30, False)):
            for i, ok in ((good, True), (mixed, second)):
                s.add(NodeTest(node_id=i, at=NOW - timedelta(minutes=minutes), ok=ok, ms=20 if ok else None))
        # The node is not to blame for this one.
        s.add(NodeTest(node_id=good, at=NOW - timedelta(minutes=1), ok=False, doubtful=True))
    with db.read() as s:
        got = api._tests(s)
    assert (got[good]["count"], got[good]["rate"]) == (6, 100) and got[good]["hours"][-3:] == [1, 1, None]
    assert (got[mixed]["count"], got[mixed]["rate"]) == (6, 50) and got[mixed]["hours"][-3:] == [0.5, 0.5, None]


def test_a_node_that_goes_and_comes_back(cfg, db, bot, telegram):
    with db.write() as s:
        a, b = (n.id for n in nodes(s, cfg, "a", "b"))
    assert bot.news() == []  # nothing is known yet
    set_state(db, bot, "ok", a, b)
    assert bot.news() == []
    set_state(db, bot, "offline", a)
    assert bot.news() == ["⚠️ 节点“a”已离线"] and bot.news() == []
    assert telegram.got == [] and telegram.paths == [f"/bot{TOKEN}/sendMessage"]
    set_state(db, bot, "ok", a)
    assert bot.news() == ["✅ 节点“a”已恢复正常"] and bot.news() == []
    # Again within the cooldown: silent; still so afterwards: told.
    bot.later(minutes=5)
    set_state(db, bot, "offline", a)
    assert bot.news() == []
    bot.later(minutes=26)
    set_state(db, bot, "offline", a)
    assert bot.news() == ["⚠️ 节点“a”已离线"]
    # Reachable, but nothing gets through.
    with db.write() as s:
        add_tests(s, bot, b, False, times=2)
    assert bot.news() == []
    with db.write() as s:
        add_tests(s, bot, b, False, times=1)
        s.get_one(Node, a).enabled = False  # switched off: no longer a problem, but not "back" either
    assert bot.news() == ["⚠️ 节点“b”能连接，但经过它打不开测试地址"]


def test_all_nodes_at_once_are_one_message(cfg, db, bot):
    with db.write() as s:
        ids = [n.id for n in nodes(s, cfg, "a", "b", "c")]
        pool = s.scalars(select(Pool).where(Pool.name == "DN42")).one()
        pool.keyword, dn42 = "", pool.id
        s.add_all(monitor.PoolMember(pool_id=dn42, node_id=i) for i in ids[:2])
    set_state(db, bot, "offline", *ids)
    with db.write() as s:
        for i in ids[:2]:
            add_tests(s, bot, i, False, dn42)
    got = bot.news()
    assert len(got) == 1 and "全部 3 个节点同时不通" in got[0] and "本机网络" in got[0]
    set_state(db, bot, "ok", *ids[:2])
    # Now it can be said which one it is, and that the address inside DN42 is not there.
    assert set(bot.news()) == {"⚠️ 自动池“DN42”的检测地址经过所有节点都打不开", "⚠️ 节点“c”已离线",
                               "✅ 节点已恢复连接，不再是全部不通"}
    assert bot.news() == []
    with db.write() as s:
        add_tests(s, bot, ids[0], True, dn42)
    got = bot.news()
    assert "✅ 自动池“DN42”的检测地址已恢复" in got and "⚠️ 经过节点“b”打不开自动池“DN42”的检测地址" in got and len(got) == 2


def test_everything_else(cfg, db, bot):
    with db.write() as s:
        u = manage.save_user(s, UserIn(username="alice", quota_bytes=1000))
        late = manage.save_user(s, UserIn(username="late"))
        s.flush()
        late.expires_at, u.period_down = NOW + timedelta(days=2), 799
        ids = u.id, late.id
    assert bot.news() == ["⚠️ 用户 late 将在 2030-03-12 13:00 到期"]
    with db.write() as s:
        s.get_one(User, ids[0]).period_up = 51
        s.get_one(User, ids[1]).expires_at = NOW + timedelta(days=30)
    assert bot.news() == ["⚠️ 用户 alice 的流量额度已用 85%"]
    with db.write() as s:
        s.get_one(User, ids[0]).period_up = 300
    assert bot.news() == ["⚠️ 用户 alice 的流量额度已用完，已暂停使用"] and bot.news() == []

    bot.applier.pid = 0
    assert bot.news() == []  # it may be restarting
    assert bot.news() == ["⚠️ Xray 没有运行，所有线路都不能使用"]
    with bot.applier.lock:
        assert bot.news() == []
    bot.applier.pid = 6
    assert bot.news() == ["✅ Xray 已恢复运行"]
    bot.applier.problem = f"连续 3 次没能把用户同步到 Xray：{UID}"
    got = bot.news()
    assert len(got) == 1 and "同步到 Xray" in got[0] and UID not in got[0]
    bot.applier.problem = "连续 4 次没能把用户同步到 Xray：x"  # only the number is another one: within the cooldown anyway
    bot.backups.problem = "自动备份失败：磁盘空间不够"
    assert bot.news() == ["⚠️ 自动备份失败：磁盘空间不够"]
    bot.applier.problem = bot.backups.problem = None
    assert bot.news() == []

    def failed_jobs(state):
        with db.write() as s:
            s.add(Job(queue="config", kind="apply", state=state, message="坏了", actor="admin", finished_at=bot.now[0]))
    bot.later(hours=1)
    failed_jobs("failed")
    assert bot.news() == ["⚠️ 应用配置失败：坏了"]
    failed_jobs("succeeded")
    assert bot.news() == []
    with db.write() as s:
        for i in range(5):
            audit.record(s, audit.Actor("admin", "boss", None, f"192.0.2.{i % 2}"), "admin_login_failed", success=False)
        for a in s.scalars(select(AuditLog).where(AuditLog.action == "admin_login_failed")):
            a.at = bot.now[0]
    got = bot.news()
    assert len(got) == 1 and "15 分钟内 5 次" in got[0] and "192.0.2.0、192.0.2.1" in got[0]


def test_nothing_is_lost_when_telegram_does_not_answer(cfg, db, bot, telegram, caplog):
    telegram.answer = 500, {"ok": False, "description": f"broken {TOKEN}"}
    bot.applier.pid = 0
    assert bot.news() == [] and bot.news() == []
    assert "500" in bot.problem and TOKEN not in bot.problem and bot._not_before > 0
    waits = []
    for _ in range(6):
        bot.news()
        waits.append(round(bot._not_before - notify.time.monotonic()))
    assert waits == [120, 300, 600, 1800, 1800, 1800]
    telegram.answer = 200, {"ok": True}
    assert bot.news() == ["⚠️ Xray 没有运行，所有线路都不能使用"] and bot.problem is None and bot.last_sent
    telegram.answer = 403, {"ok": False}
    bot.applier.pid = 7
    assert bot.news() == [] and "给机器人发一句话" in bot.problem
    telegram.answer = 200, {"ok": True}
    assert bot.news() == ["✅ Xray 已恢复运行"]
    assert TOKEN not in caplog.text


def test_switched_off_kinds_and_long_lists(cfg, db, bot, telegram):
    with db.write() as s:
        store.put(s, {"notify.xray": False, "notify.expiry": False}, "test")
        for i in range(70):
            manage.save_user(s, UserIn(username=f"user{i:02}", quota_bytes=1)).period_up = 5
    bot.applier.pid = 0
    seen = []
    for _ in range(3):
        got = bot.news()
        assert 0 < len(got) <= notify.LINES and len(telegram.got[0]["text"]) < 4096
        seen += got
    assert len(set(seen)) == len(seen) == 70 and not any("Xray" in x for x in seen) and bot.news() == []
    with db.write() as s:
        store.put(s, {"notify.telegram_chat": None}, "test")
        s.get_one(User, s.scalar(select(User.id).where(User.username == "user00"))).quota_bytes = 6
    assert bot.news() == []


def test_through_the_interface(cfg, db, admin, telegram):
    with TestClient(create_app(cfg), client=("127.0.0.1", 5), base_url="http://panel") as c:
        for method, path in (("GET", ""), ("PUT", ""), ("DELETE", ""), ("POST", "/test")):
            assert c.request(method, "/api/admin/telegram" + path).status_code == 401
        sign_in(c, admin)
        c.app.app.app.state.notifier.close()  # only what is asked for here is to be sent
        state = lambda: c.get("/api/admin/telegram").json()  # noqa: E731

        def test():
            r = c.post("/api/admin/telegram/test")
            return r.status_code, (r.json().get("error") or {}).get("message", "")
        assert state()["hint"] is None and "令牌" in test()[1]
        for wrong in ("", "abc", TOKEN[:20], TOKEN + "/../x"):
            assert c.put("/api/admin/telegram", json={"token": wrong}).status_code == 422
        r = c.put("/api/admin/telegram", json={"token": f" {TOKEN} "})
        assert r.status_code == 200 and state()["hint"] == "wxyz" and state()["readable"] and "接收会话" in test()[1]
        for wrong in ("me", "12 34", "https://t.me/x"):
            assert c.put("/api/admin/settings", json={"notify.telegram_chat": wrong}).status_code == 422
        with db.write() as s:
            manage.save_settings(s, cfg, {"notify.telegram_chat": "-100123", "notify.telegram_api": telegram.url})
        assert test() == (200, "") and telegram.got[0]["chat_id"] == "-100123" and "测试消息" in telegram.got[0]["text"]
        telegram.answer = 401, {"ok": False, "description": "Unauthorized"}
        assert test() == (409, "机器人令牌不正确")
        seen = c.get("/api/admin/overview").text + c.get("/api/admin/telegram").text + c.get("/api/admin/audit").text
        assert TOKEN not in seen and TOKEN[:15] not in seen
        with db.read() as s:
            assert TOKEN.encode() not in s.get_one(StoredSecret, "telegram").sealed
            assert {"telegram_set", "telegram_tested"} <= set(s.scalars(select(AuditLog.action)))
        assert c.delete("/api/admin/telegram").status_code == 200 and state()["hint"] is None
        with db.read() as s:
            assert s.scalars(select(Alert)).all() == [] and PASSWORD


def test_unreachable(telegram):
    with pytest.raises(notify.NotSent, match="连接不上"):
        notify.send("http://127.0.0.1:1", TOKEN, "42", "x")
    telegram.answer = 400, {"ok": False, "description": "Bad Request: chat not found"}
    with pytest.raises(notify.NotSent, match="会话编号"):
        notify.send(telegram.url, TOKEN, "42", "x")
