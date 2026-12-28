"""Are the landing nodes there, and which address do they leave from (F-80 to F-84)? For display only: routing never looks here.

One thread does everything: a TCP check of every node each minute, opening a test address through every node every few
minutes (N-04), and the measurement through the nodes when asked for.
"""
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import queue
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ixr.db.engine import Database
from ixr.db.models import Job, Node, NodeStatus, NodeTest, Pool, PoolMember
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store
from ixr.xray.apply import Applier
from ixr.xray.render import in_pool
from ixr.xray.runtime import XrayError

log = logging.getLogger("ixr.monitor")
THROUGH_TIMEOUT = 8
THROUGH_AT_ONCE = 10


@dataclass(frozen=True)
class Target:
    id: int
    name: str
    address: str
    port: int
    probe_port: int | None
    fingerprint: str


@dataclass(frozen=True)
class Test:
    node: Target
    pool: int | None  # whose address this is; None: the ordinary one
    url: str


def members(s: Session, p: Pool) -> list[Node]:
    picked = set(s.scalars(select(PoolMember.node_id).where(PoolMember.pool_id == p.id)))
    nodes = s.scalars(select(Node).where(Node.deleted_at.is_(None), Node.enabled).order_by(Node.id))
    return [n for n in nodes if in_pool(p, n, picked)]


def fingerprint(n: Node) -> str:
    """A result counts only as long as the node is what it was when it was measured."""
    return hashlib.sha256(json.dumps([n.protocol, n.address, n.port, n.params], sort_keys=True).encode()).hexdigest()[:16]


def reach(address: str, port: int, timeout: float) -> tuple[str | None, int | None]:
    """(address it resolves to, milliseconds to connect). None: cannot be resolved, or cannot be reached."""
    try:
        found = socket.getaddrinfo(address, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None, None
    ips = list(dict.fromkeys(x[4][0] for x in sorted(found, key=lambda x: x[0] != socket.AF_INET)))
    for ip in ips[:3]:
        started = time.perf_counter()
        try:
            socket.create_connection((ip, port), timeout).close()
            return ip, max(1, round((time.perf_counter() - started) * 1000))
        except OSError:
            continue
    return ips[0] if ips else None, None


def _exactly(s: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        if not (more := s.recv(n - len(data))):
            raise ConnectionError("closed")
        data += more
    return data


def access(probe_port: int, url: str, timeout: float = THROUGH_TIMEOUT) -> tuple[int, bytes, int]:
    """Opens `url` through a node's probe entry. Returns the status, the beginning of the answer and the milliseconds it took.

    tcp://address:port is a DNS server: that it answers at all is enough, and counts as status 200.
    """
    u = urlsplit(url)
    secure = u.scheme == "https"
    host, port = u.hostname or "", u.port or (443 if secure else 80)
    name = host.encode("idna")
    started = time.perf_counter()
    with socket.create_connection(("127.0.0.1", probe_port), timeout) as s:
        s.sendall(b"\x05\x01\x00")
        if _exactly(s, 2) != b"\x05\x00":
            raise ConnectionError("not a SOCKS server")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + port.to_bytes(2))  # the node resolves the name
        head = _exactly(s, 4)
        if head[1]:
            raise ConnectionError("refused")
        _exactly(s, {1: 4, 4: 16}.get(head[3]) or _exactly(s, 1)[0])
        _exactly(s, 2)
        if u.scheme == "tcp":
            query = os.urandom(2) + b"\1\0\0\1" + bytes(6) + b"\0\0\2\0\1"  # who is responsible for the root?
            s.sendall(len(query).to_bytes(2) + query)
            if _exactly(s, 4)[2:] != query[:2]:
                raise ConnectionError("not a DNS server")
            return 200, b"", max(1, round((time.perf_counter() - started) * 1000))
        if secure:
            s = ssl.create_default_context().wrap_socket(s, server_hostname=host)
        with s:
            c = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(host, port, timeout=timeout)
            c.sock = s
            c.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"Connection": "close"})
            r = c.getresponse()
            took = round((time.perf_counter() - started) * 1000)
            return r.status, r.read(200), max(1, took)


def through(probe_port: int, url: str, timeout: float = THROUGH_TIMEOUT) -> tuple[str, int]:
    """The address the other side saw, for a `url` that answers with nothing else, and the milliseconds it took."""
    status, body, took = access(probe_port, url, timeout)
    if status != 200:
        raise ConnectionError(f"HTTP {status}")
    return str(ipaddress.ip_address(body.decode("ascii", "replace").strip())), took


def attempt(probe_port: int, url: str) -> tuple[int | None, str | None]:
    """(milliseconds, None) if it worked, or (None, why not)."""
    try:
        status, _, took = access(probe_port, url)
        return (took, None) if status < 400 else (None, f"返回了错误 {status}")
    except TimeoutError:
        return None, "超时"
    except ssl.SSLError:
        return None, "证书或加密连接有问题"
    except (OSError, ValueError, http.client.HTTPException):
        return None, "连接失败"


def memory(status: Path = Path("/proc/self/status")) -> tuple[int, int]:
    """What the panel uses now and has used at most, in MB."""
    found = dict(re.findall(r"^(VmRSS|VmHWM):\s+(\d+) kB$", status.read_text(), re.MULTILINE))
    return int(found["VmRSS"]) // 1024, int(found["VmHWM"]) // 1024


def at_once[T, R](work: Callable[[T], R], items: Iterable[T], n: int) -> dict[T, R]:
    """Like a thread pool, but with threads that do not hold up the end of the program."""
    todo: queue.SimpleQueue[T] = queue.SimpleQueue()
    for x in items:
        todo.put(x)
    done: dict[T, R] = {}

    def worker():
        while True:
            try:
                x = todo.get_nowait()
            except queue.Empty:
                return
            done[x] = work(x)
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(n, todo.qsize()))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return done


def note(st: NodeStatus, reached: bool, fail_at: int, recover_at: int) -> None:
    """Three failures in a row: offline. Two successes in a row: back again. In between: being watched."""
    st.ok_count, st.fail_count = (st.ok_count + 1, 0) if reached else (0, st.fail_count + 1)
    state = st.state
    if reached and (state != "offline" or st.ok_count >= recover_at):
        state = "ok"
    elif not reached and st.fail_count >= fail_at:
        state = "offline"
    elif not reached and state != "offline":
        state = "watching"
    if state != st.state:
        st.state, st.state_since = state, utcnow()


class Monitor:
    def __init__(self, db: Database, applier: Applier):
        self.db, self.applier = db, applier
        self._stop = False
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- the thread ----------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _loop(self) -> None:
        due = report = 0.0
        due_test = time.monotonic() + 30  # Xray may still be starting
        while not self._stop:
            try:
                if time.monotonic() >= report:  # so that the log shows whether it grows
                    report = time.monotonic() + 3600
                    log.info("面板内存 %d MB，最高 %d MB", *memory())
                self.run_jobs()
                if time.monotonic() >= due:
                    due = time.monotonic() + 60  # in case the next line fails
                    with self.db.read() as s:
                        due = time.monotonic() + store.get(s, "health.interval")
                    self.check()
                if time.monotonic() >= due_test:
                    due_test = time.monotonic() + 60
                    with self.db.read() as s:
                        wait = store.get(s, "health.test_interval")
                    try:
                        self.test()
                        due_test = time.monotonic() + wait
                    except (ApiError, XrayError) as e:  # changes are waiting to be applied, or Xray does not run
                        log.debug("没有做可用性测试：%s", e)
            except Exception:
                if not self._stop:
                    log.exception("检查节点时出错")
            self._wake.wait(max(0.0, min(due, due_test) - time.monotonic()))
            self._wake.clear()

    # ---------- checks ----------
    def _targets(self, s: Session, only: int | None = None) -> list[Target]:
        q = select(Node).where(Node.deleted_at.is_(None), Node.enabled).order_by(Node.id)
        return [Target(n.id, n.name, n.address, n.port, n.probe_port, fingerprint(n))
                for n in s.scalars(q if only is None else q.where(Node.id == only))]

    def _rows(self, s: Session, targets: Iterable[Target]) -> dict[Target, NodeStatus]:
        """The rows to write to. Nodes that were changed or removed meanwhile are left out."""
        now = {t.id: t.fingerprint for t in self._targets(s)}
        have = {x.node_id: x for x in s.scalars(select(NodeStatus))}
        out = {}
        for t in targets:
            if now.get(t.id) != t.fingerprint:
                continue
            st = have.get(t.id)
            if st is None or st.fingerprint != t.fingerprint:
                if st:
                    s.delete(st)
                    s.flush()
                st = NodeStatus(node_id=t.id, fingerprint=t.fingerprint, state="unknown", ok_count=0, fail_count=0)
                s.add(st)
            out[t] = st
        return out

    def check(self, only: int | None = None) -> None:
        """TCP only, without going through Xray."""
        with self.db.read() as s:
            conf = store.get_many(s, ["health.timeout", "health.concurrency", "health.fail_threshold",
                                      "health.recover_threshold"])
            targets = self._targets(s, only)
        got = at_once(lambda t: reach(t.address, t.port, conf["health.timeout"]), targets, conf["health.concurrency"])
        if self._stop:
            return
        with self.db.write() as s:
            for t, st in self._rows(s, got).items():
                (ip, ms), before = got[t], st.state
                note(st, ms is not None, conf["health.fail_threshold"], conf["health.recover_threshold"])
                st.latency_ms, st.checked_at = ms, utcnow()
                if ip:
                    st.resolved_ip, st.resolved_at = ip, utcnow()
                if "offline" in (before, st.state) and before != st.state:
                    log.warning("节点“%s”%s", t.name, "离线" if st.state == "offline" else "恢复正常")
            if only is None:
                s.execute(delete(NodeStatus).where(NodeStatus.node_id.not_in([t.id for t in self._targets(s)])))

    def measure(self, only: int | None = None) -> str:
        """Through every node to the address that tells our own (F-83). Kept only if Xray ran the saved settings all along."""
        with self.db.read() as s:
            url, targets = store.get(s, "health.ip_check_url"), self._targets(s, only)

        def one(t: Target) -> tuple[str | None, int | None]:
            try:
                return through(t.probe_port or 0, url)
            except (OSError, ValueError, http.client.HTTPException):
                return None, None
        got = self._through_all(one, targets)
        with self.db.write() as s:
            for t, st in self._rows(s, got).items():
                (st.exit_ip, st.exit_ms), st.exit_checked_at = got[t], utcnow()
        failed = [t.name for t, (ip, _) in got.items() if ip is None]
        if not failed:
            return f"测速完成，{len(got)} 个节点都能正常访问"
        return f"测速完成，{len(got)} 个节点中有 {len(failed)} 个不通：" + "、".join(failed[:10])

    def _through_all[T, R](self, work: Callable[[T], R], items: Iterable[T]) -> dict[T, R]:
        running = self.applier.running()
        if running is None:
            raise ApiError(409, "not_applied", "有修改还没有生效，或 Xray 没有运行，请先应用配置再测速")
        got = at_once(work, items, THROUGH_AT_ONCE)
        if self.applier.running() != running:
            raise ApiError(409, "changed_meanwhile", "测速期间配置有变化，结果已丢弃，请重新测速")
        return got

    def test(self, only: int | None = None) -> str:
        """Opens the test address through every node, and those of pools through their members (N-04).

        Returns what did not work, in words.
        """
        with self.db.read() as s:
            url, targets = store.get(s, "health.test_url"), {t.id: t for t in self._targets(s, only)}
            own = dict(s.execute(select(Node.id, Node.test_url).where(Node.id.in_(targets))).all())
            tests = [Test(t, None, own[i] or url) for i, t in targets.items()]
            for p in s.scalars(select(Pool).where(Pool.test_url.is_not(None)).order_by(Pool.id)):
                tests += [Test(targets[n.id], p.id, p.test_url) for n in members(s, p) if n.id in targets]
        got = self._through_all(lambda t: attempt(t.node.probe_port or 0, t.url), tests)
        if self._stop:
            return ""
        together: dict[int | None, list[bool]] = {}
        for t in tests:
            together.setdefault(t.pool, []).append(got[t][0] is not None)
        # When every node fails at the same moment, the nodes are probably not to blame.
        doubtful = {p for p, oks in together.items() if len(oks) > 1 and not any(oks)}
        now = utcnow()
        with self.db.write() as s:
            same = {t.id: t.fingerprint for t in self._targets(s)}
            s.add_all(NodeTest(node_id=t.node.id, pool_id=t.pool, at=now, ok=got[t][0] is not None, ms=got[t][0],
                               problem=got[t][1], doubtful=t.pool in doubtful)
                      for t in tests if same.get(t.node.id) == t.node.fingerprint)
        if None in doubtful:
            return "所有节点都打不开测试地址，可能是测试地址或本机网络异常"
        failed = [t.node.name for t in tests if t.pool is None and got[t][0] is None]
        return "打不开测试地址：" + "、".join(failed[:10]) if failed else ""

    # ---------- on request ----------
    def request(self, actor: str, only: int | None = None) -> int:
        """Returns the job's number. The same request that is still waiting is not queued twice."""
        key = f"node:{only}" if only else "all"
        with self.db.write() as s:
            if only and not s.get(Node, only):
                raise ApiError(404, "not_found", "节点已不存在")
            if not self._targets(s, only):
                raise ApiError(409, "nothing_to_check", "这个节点已停用" if only else "没有启用的节点")
            job = s.scalar(select(Job).where(Job.queue == "probe", Job.state == "queued", Job.dedupe_key == key))
            if job is None:
                job = Job(queue="probe", kind="measure", dedupe_key=key, payload={"node": only}, actor=actor)
                s.add(job)
                s.flush()
            number = job.id
        self._wake.set()
        return number

    def run_jobs(self) -> None:
        while not self._stop:
            with self.db.write() as s:
                job = s.scalar(select(Job).where(Job.queue == "probe", Job.state == "queued").order_by(Job.id).limit(1))
                if job is None:
                    return
                job.state, job.stage, job.started_at = "running", "measuring", utcnow()
                number, only = job.id, job.payload.get("node")
            end: dict[str, Any] = {"state": "succeeded", "stage": "done"}
            try:
                self.check(only)
                end["message"] = self.measure(only)
                if more := self.test(only):
                    end["message"] += "；" + more
            except (ApiError, XrayError) as e:
                end = {"state": "failed", "stage": "failed", "message": str(e)}
            except Exception:
                log.exception("测速时出错")
                end = {"state": "failed", "stage": "failed", "message": "测速时发生内部错误，详情见日志"}
            if self._stop:
                return
            with self.db.write() as s:
                s.execute(update(Job).where(Job.id == number).values(**end, finished_at=utcnow()))
