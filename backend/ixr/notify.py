"""Messages to the administrator through a Telegram bot (N-03). It only sends; it never listens to anybody.

One thread looks twice a minute at what is wrong now and compares that with what was told already (table `alerts`). So a
message that could not be sent is simply still due the next time, and nothing else in the panel ever waits for Telegram.
"""
import http.client
import json
import logging
import re
import ssl
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ixr import audit, auth, secret
from ixr.backup import Backups
from ixr.db.engine import Database
from ixr.db.models import Alert, AuditLog, Job, Node, NodeStatus, NodeTest, Pool, StoredSecret, User
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.logs import mask
from ixr.monitor import fingerprint, members
from ixr.settings import store
from ixr.xray.apply import Applier
from ixr.xray.render import user_status
from ixr.xray.runtime import XrayError

log = logging.getLogger("ixr.notify")
TOKEN, PURPOSE = "telegram", b"telegram"  # noqa: S105 - the name of the row, not a password
EVERY = 30
TIMEOUT = 10
WAIT = (60, 120, 300, 600, 1800)  # after the first, second... failure in a row
LINES, LETTERS = 30, 3500  # Telegram takes 4096
KINDS = ("nodes", "apply", "xray", "expiry", "quota", "backup", "login")
LOGIN_FAILURES = ("admin_login_failed", "admin_code_refused", "admin_password_refused", "admin_totp_refused")


class NotSent(Exception):
    """In words for the administrator. Never contains the token."""


def send(api: str, token: str, chat: str, text: str) -> None:
    u = urlsplit(api)
    secure = u.scheme == "https"
    kw = {"context": ssl.create_default_context()} if secure else {}
    c = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(u.hostname, u.port, timeout=TIMEOUT, **kw)
    try:
        body = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode()
        c.request("POST", f"/bot{token}/sendMessage", body, {"Content-Type": "application/json", "Connection": "close"})
        r = c.getresponse()
        data = r.read(20_000)
    except TimeoutError:
        raise NotSent("连接 Telegram 超时") from None
    except (OSError, http.client.HTTPException):
        raise NotSent("连接不上 Telegram，请检查服务器能否访问它") from None
    finally:
        c.close()
    try:
        answer = json.loads(data)
        ok, why = r.status == 200 and answer["ok"] is True, str(answer.get("description", ""))[:200]
    except (ValueError, KeyError, TypeError, AttributeError):
        ok, why = False, ""
    if ok:
        return
    if r.status in (401, 404):
        raise NotSent("机器人令牌不正确")
    if r.status == 403 or "chat not found" in why:
        raise NotSent("机器人不能给这个会话发消息。请先在 Telegram 里给机器人发一句话，再核对会话编号")
    raise NotSent(f"Telegram 没有接受消息（{r.status}）{'：' + why.replace(token, '') if why else ''}")


@dataclass(frozen=True)
class Now:
    """Something that is wrong at this moment."""
    key: str
    kind: str
    text: str
    back: str | None = None  # what to say when it is over; None: nothing
    mark: str = ""  # another mark means that it happened again
    quiet: bool = False  # not known at present, or said by another message: nothing new, but also not over


# ---------- what is wrong ----------
def _tests(s: Session, conf: dict[str, Any], now: datetime) -> dict[tuple[int | None, int], str]:
    """Per pool address (None: the ordinary one) and node: bad / good. What is missing here is not known."""
    most = max(conf["health.fail_threshold"], conf["health.recover_threshold"])
    since = now - timedelta(seconds=conf["health.test_interval"] * (most + 2) + 600)
    rows: dict[tuple[int | None, int], list[bool]] = defaultdict(list)
    for t in s.scalars(select(NodeTest).where(NodeTest.at > since).order_by(NodeTest.id.desc())):
        rows[t.pool_id, t.node_id].append(t.ok)
    out = {}
    for key, oks in rows.items():
        bad, good = oks[:conf["health.fail_threshold"]], oks[:conf["health.recover_threshold"]]
        if len(bad) == conf["health.fail_threshold"] and not any(bad):
            out[key] = "bad"
        elif all(good):
            out[key] = "good"
    return out


def _nodes(s: Session, conf: dict[str, Any], now: datetime) -> Iterable[Now]:
    nodes = {n.id: n for n in s.scalars(select(Node).where(Node.deleted_at.is_(None), Node.enabled).order_by(Node.id))}
    status = {x.node_id: x for x in s.scalars(select(NodeStatus)) if x.node_id in nodes
              and x.fingerprint == fingerprint(nodes[x.node_id])}
    tests = _tests(s, conf, now)
    offline = {i for i, x in status.items() if x.state == "offline"}
    bad = offline | {i for i in nodes if tests.get((None, i)) == "bad"}
    everything = len(nodes) > 1 and bad == nodes.keys()
    if everything:
        yield Now("network", "nodes", f"全部 {len(nodes)} 个节点同时不通，可能是本机网络或测试地址异常",
                  "节点已恢复连接，不再是全部不通")
    keys = {"network"}
    for i, n in nodes.items():
        keys.add(key := f"node:{i}")
        unknown = i not in status or status[i].state == "unknown" or (None, i) not in tests
        if i in bad:
            what = "已离线" if i in offline else "能连接，但经过它打不开测试地址"
            yield Now(key, "nodes", f"节点“{n.name}”{what}", f"节点“{n.name}”已恢复正常", quiet=everything)
        elif unknown:
            yield Now(key, "nodes", "", quiet=True)
    for p in s.scalars(select(Pool).where(Pool.test_url.is_not(None)).order_by(Pool.id)):
        inside = [n for n in members(s, p) if n.id in nodes]
        failing = [n for n in inside if tests.get((p.id, n.id)) == "bad"]
        keys.add(whole := f"pool:{p.id}")
        together = len(inside) > 1 and len(failing) == len(inside)
        if together:
            yield Now(whole, "nodes", f"自动池“{p.name}”的检测地址经过所有节点都打不开",
                      f"自动池“{p.name}”的检测地址已恢复", quiet=everything)
        for n in inside:
            keys.add(key := f"pool:{p.id}:{n.id}")
            if n in failing:
                yield Now(key, "nodes", f"经过节点“{n.name}”打不开自动池“{p.name}”的检测地址",
                          f"经过节点“{n.name}”又能打开自动池“{p.name}”的检测地址", quiet=together or n.id in bad)
            elif (p.id, n.id) not in tests:
                yield Now(key, "nodes", "", quiet=True)
    # Nodes and pools that were removed or switched off have not "recovered".
    s.execute(delete(Alert).where(Alert.kind == "nodes", Alert.key.not_in(keys)))


def _people(s: Session, conf: dict[str, Any], now: datetime) -> Iterable[Now]:
    zone = ZoneInfo(conf["system.timezone"])
    for u in s.scalars(select(User).where(User.deleted_at.is_(None), User.kind == "normal", User.enabled)):
        status = user_status(u, now)
        if status != "expired" and u.expires_at and u.expires_at <= now + timedelta(days=conf["notify.expiry_days"]):
            yield Now(f"expiry:{u.id}", "expiry", f"用户 {u.username} 将在 {u.expires_at.astimezone(zone):%Y-%m-%d %H:%M} 到期",
                      mark=u.expires_at.isoformat())
        if u.quota_bytes and status != "expired":
            used = (u.period_up + u.period_down) * 100 / u.quota_bytes
            if used >= 100:
                yield Now(f"quota:{u.id}:full", "quota", f"用户 {u.username} 的流量额度已用完，已暂停使用")
            elif used >= conf["notify.quota_percent"]:
                yield Now(f"quota:{u.id}:most", "quota", f"用户 {u.username} 的流量额度已用 {int(used)}%")


def _failed_logins(s: Session, conf: dict[str, Any], now: datetime) -> Iterable[Now]:
    where = (AuditLog.at > now - timedelta(seconds=conf["security.login_window"]), AuditLog.action.in_(LOGIN_FAILURES))
    count = s.scalar(select(func.count()).select_from(AuditLog).where(*where))
    if count >= conf["security.login_account_limit"]:
        ips = list(filter(None, s.scalars(select(AuditLog.ip).where(*where).distinct().limit(4))))
        yield Now("login", "login", f"管理员登录失败过多：{conf['security.login_window'] // 60} 分钟内 {count} 次"
                  + (f"，来自 {'、'.join(ips[:3])}{' 等' if len(ips) > 3 else ''}" if ips else ""))


def _applying(s: Session, problem: str | None, now: datetime) -> Iterable[Now]:
    job = s.scalar(select(Job).where(Job.queue == "config", Job.state.in_(("succeeded", "failed")),
                                     Job.finished_at > now - timedelta(days=1)).order_by(Job.id.desc()).limit(1))
    if job and job.state == "failed":
        yield Now("apply", "apply", f"应用配置失败：{job.message or problem or ''}", mark=f"job {job.id}")
    elif problem:
        yield Now("apply", "apply", problem, mark=re.sub(r"\d+", "", problem)[:200])


# ---------- what to say ----------
def compare(s: Session, found: Iterable[Now], kinds: set[str], now: datetime, cooldown: timedelta) -> list[tuple[Alert, str]]:
    """Brings `alerts` up to date. Returns what is to be said now, each with the row it belongs to."""
    rows, over = {a.key: a for a in s.scalars(select(Alert))}, []
    for x in found:
        a = rows.pop(x.key, None)
        if x.kind not in kinds:
            if a:
                s.delete(a)
            continue
        if a is None:
            if not x.quiet:
                s.add(Alert(key=x.key, kind=x.kind, mark=x.mark, text=x.text, back=x.back, due=True, told=False, seen_at=now))
            continue
        a.seen_at = now
        if x.quiet:
            a.due = a.due and a.told
        elif a.due or not a.told or a.mark != x.mark:
            if a.due or a.sent_at is None or now - a.sent_at >= cooldown:
                a.due, a.mark, a.text, a.back = True, x.mark, x.text, x.back
    for a in rows.values():
        if a.kind not in kinds or a.seen_at < now - timedelta(days=1 if a.due else 7):  # stale
            s.delete(a)
        elif a.back is None:  # it happened; that it is over does not make it untold
            a.told = False
        elif a.told:
            over.append((a, "✅ " + a.back))
        else:
            a.due = False
    s.flush()
    due = s.scalars(select(Alert).where(Alert.due).order_by(Alert.seen_at, Alert.key)).all()
    return [(a, "⚠️ " + a.text) for a in due] + over


def compose(name: str, news: list[tuple[Alert, str]]) -> tuple[str, list[Alert]]:
    """One message for everything; what does not fit comes with the next one."""
    text, said = f"【{name}】", []
    for a, line in news[:LINES]:
        line = mask(line)[:500]
        if len(text) + len(line) >= LETTERS:
            break
        text += "\n" + line
        said.append(a)
    return text, said


class Notifier:
    def __init__(self, db: Database, applier: Applier, backups: Backups, master_key: Callable[[], bytes]):
        self.db, self.applier, self.backups, self.master_key = db, applier, backups, master_key
        self.problem: str | None = None
        self.last_sent: datetime | None = None
        self._failures, self._not_before, self._stopped = 0, 0.0, 0
        self._stop, self._wake = False, threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        def loop():
            while not self._stop:
                self._wake.wait(EVERY)
                self._wake.clear()
                try:
                    if not self._stop and time.monotonic() >= self._not_before:
                        self.round()
                except Exception:
                    log.exception("检查通知时出错")
        self._thread = threading.Thread(target=loop, name="notify", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)  # it may be waiting for Telegram; nothing is lost if it is cut off

    def again(self) -> None:
        """Something about the bot was changed: do not wait for the next try."""
        self.problem, self._failures, self._not_before = None, 0, 0.0
        self._wake.set()

    # ---------- where to ----------
    def token(self, s: Session) -> str | None:
        row = s.get(StoredSecret, TOKEN)
        found = secret.unseal(self.master_key(), PURPOSE, row.sealed) if row else None
        return found.decode() if found else None

    def say(self, text: str) -> None:
        with self.db.read() as s:
            token, conf = self.token(s), store.get_many(s, ["notify.telegram_chat", "notify.telegram_api"])
        if not token:
            raise NotSent("还没有填写机器人令牌")
        if not conf["notify.telegram_chat"]:
            raise NotSent("还没有填写接收会话")
        send(conf["notify.telegram_api"], token, conf["notify.telegram_chat"], text)

    # ---------- every half minute ----------
    def _xray(self) -> Iterable[Now]:
        """Restarts take a moment, so it has to be gone twice in a row."""
        text = "Xray 没有运行，所有线路都不能使用", "Xray 已恢复运行"
        try:
            running = None if self.applier.lock.locked() else bool(self.applier.service.pid())
        except (XrayError, OSError):
            running = None
        if running is not None:
            self._stopped = 0 if running else self._stopped + 1
        if running is None or self._stopped:
            yield Now("xray", "xray", *text, quiet=running is None or self._stopped < 2)

    def round(self) -> None:
        now = utcnow()
        with self.db.read() as s:
            conf = store.get_many(s, [k for k in store.SETTINGS if k.startswith("notify.")] + [
                "system.panel_name", "system.timezone", "health.fail_threshold", "health.recover_threshold",
                "health.test_interval", "security.login_window", "security.login_account_limit"])
            if not conf["notify.telegram_chat"] or self.token(s) is None:
                return
        kinds = {k for k in KINDS if conf[f"notify.{k}"]}
        found = list(self._xray())
        if problem := self.backups.problem:
            found.append(Now("backup", "backup", problem))
        with self.db.write() as s:
            found += [*_applying(s, self.applier.problem, now), *_nodes(s, conf, now), *_people(s, conf, now),
                      *_failed_logins(s, conf, now)]
            news = compare(s, found, kinds, now, timedelta(minutes=conf["notify.cooldown"]))
            s.flush()
        if not news:
            return
        text, said = compose(conf["system.panel_name"], news)
        try:
            self.say(text)
        except NotSent as e:
            self._not_before = time.monotonic() + WAIT[min(self._failures, len(WAIT) - 1)]
            self._failures += 1
            self.problem = str(e)
            log.warning("通知没有发出去（第 %d 次）：%s", self._failures, e)
            return
        self.problem, self._failures, self.last_sent = None, 0, utcnow()
        with self.db.write() as s:
            for a in said:
                row = s.get(Alert, a.key)
                if row is None:  # the bot was removed in this moment
                    continue
                # It was either news, or the end of something.
                row.told, row.sent_at, row.due = row.due, self.last_sent if row.due else row.sent_at, False


# ---------- interface ----------
router = APIRouter(prefix="/api/admin/telegram", dependencies=[Depends(auth.admin_only)])


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str


@router.get("")
def state(request: Request):
    n = request.app.state.notifier
    with request.app.state.db.read() as s:
        row = s.get(StoredSecret, TOKEN)
        return {"hint": row.hint if row else None, "readable": row is None or n.token(s) is not None,
                "chat": store.get(s, "notify.telegram_chat"), "problem": n.problem, "last_sent": n.last_sent}


@router.put("")
def set_token(request: Request, body: TokenIn):
    token = body.token.strip()
    if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}", token):
        raise ApiError(422, "invalid_input", "令牌格式不对。它由 BotFather 提供，由数字、冒号和一长串字符组成", "token")
    with request.app.state.db.write() as s:
        s.merge(StoredSecret(name=TOKEN, sealed=secret.seal(request.app.state.master_key(), PURPOSE, token.encode()),
                             hint=token[-4:], updated_at=utcnow()))
        audit.record(s, request.state.actor, "telegram_set")
    request.app.state.notifier.again()
    return {"ok": True}


@router.delete("")
def remove_token(request: Request):
    with request.app.state.db.write() as s:
        if row := s.get(StoredSecret, TOKEN):
            s.delete(row)
            audit.record(s, request.state.actor, "telegram_removed")
        s.execute(delete(Alert))
    request.app.state.notifier.again()
    return {"ok": True}


@router.post("/test")
def test_message(request: Request):
    n = request.app.state.notifier
    with request.app.state.db.read() as s:
        name = store.get(s, "system.panel_name")
    try:
        n.say(f"【{name}】\n这是一条测试消息，通知已经可以使用。")
    except NotSent as e:
        raise ApiError(409, "not_sent", str(e)) from None
    with request.app.state.db.write() as s:
        audit.record(s, request.state.actor, "telegram_tested")
    n.again()
    return {"ok": True}
