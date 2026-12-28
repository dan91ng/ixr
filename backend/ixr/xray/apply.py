"""Every change goes through Applier.change(): save, then either sync users (A) or queue a restart (B). Spec 8.4.

The database is the truth. A change that needs a restart is saved as a pending version; the worker thread puts it in place
and, if Xray does not come up with it, returns the database and Xray to the last version that worked.
"""
import copy
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ixr import audit, quota, revisions, traffic
from ixr.config import ServerConfig
from ixr.db.engine import Database
from ixr.db.models import ConfigRevision, Job
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store
from ixr.xray.render import dump, render, structure, users_by_inbound
from ixr.xray.runtime import Service, SystemdService, Xray, XrayError

log = logging.getLogger("ixr.apply")
Mode = Literal["none", "users", "saved", "restart"]
When = Literal["ask", "now", "later"]


@dataclass
class Changed[T]:
    value: T
    mode: Mode  # saved: waits to be applied together with others; restart: `job` is doing it
    job: int | None = None


class Applier:
    def __init__(self, cfg: ServerConfig, db: Database, service: Service | None = None):
        self.cfg, self.db = cfg, db
        self.xray = Xray(cfg.xray, cfg.storage.data_dir)
        self.service = service or SystemdService(cfg.xray.service)
        self.path: Path = cfg.xray.config
        # Exists while a new configuration is being put in place: after a crash it says "do not trust what is running".
        self.marker = cfg.storage.data_dir / "apply.pending"
        self.lock = threading.Lock()  # one change or one job at a time
        self.problem: str | None = None  # shown in the panel
        self._sync_failures = 0
        self._cleaned: datetime | None = None
        self.settled_at: datetime | None = None
        self._stop = False
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- changes ----------
    def change[T](self, work: Callable[[Session], T], summary: str | Callable[[T], str] = "修改配置", *,
                  actor: str = "admin", when: When = "now") -> Changed[T]:
        """Run `work` in one transaction and bring Xray in line. A configuration Xray refuses is not saved at all."""
        with self.lock:
            sample = self._sample()
            with self.db.write() as s:
                if sample:  # bill what was used so far, before anybody loses a grant or has the quota cleared
                    traffic.settle(s, sample, utcnow())
                before = structure(render(s, self.cfg.xray.api))
                value = work(s)
                s.flush()
                new, old = render(s, self.cfg.xray.api), self._on_disk()
                broken = old is None or self.marker.exists()
                in_place = not broken and structure(new) == structure(old)
                restart = broken or (not in_place and structure(new) != before)
                if restart:
                    if when == "ask" and not broken and any(users_by_inbound(old).values()):
                        raise ApiError(409, "restart_needed", "这项修改需要重启 Xray，现有连接会断开几秒")
                    self.xray.test(dump(new))
                rev = revisions.record(s, actor, summary if isinstance(summary, str) else summary(value))
                if rev:
                    for g in s.info.get("revoked", []):
                        g.revoke_revision_id = rev.id
                if in_place:
                    revisions.mark_applied(s)
                job = self._enqueue(s, actor) if restart and when != "later" else None
            if job:
                self._wake.set()
                return Changed(value, "restart", job)
            if broken:
                return Changed(value, "saved")
            # Who may connect changes at once, even while other changes wait for a restart.
            # The change is saved. If Xray cannot be reached now, the check every minute repeats the sync.
            synced = self._put_users(old, new)
            return Changed(value, "saved" if restart else "users" if synced else "none")

    def apply(self, actor: str = "admin") -> int:
        """Apply what was saved for later, or try again after a failure. Returns the job's number."""
        with self.lock, self.db.write() as s:
            if not (revisions.pending(s) or self.marker.exists() or self.problem):
                raise ApiError(409, "nothing_to_apply", "没有等待应用的修改")
            job = self._enqueue(s, actor)
        self._wake.set()
        return job

    # ---------- jobs ----------
    @staticmethod
    def _enqueue(s: Session, actor: str) -> int:
        """One waiting job is enough for any number of changes: it applies the latest version (F-104)."""
        job = s.scalar(select(Job).where(Job.queue == "config", Job.state == "queued", Job.dedupe_key == "apply"))
        if job is None:
            job = Job(queue="config", kind="apply", dedupe_key="apply", actor=actor)
            s.add(job)
        rev = revisions.latest(s)
        job.revision_id = rev.id if rev else None
        s.flush()
        return job.id

    def run_jobs(self) -> None:
        while not self._stop:
            with self.lock:
                with self.db.write() as s:
                    job = s.scalar(select(Job).where(Job.queue == "config", Job.state == "queued").order_by(Job.id).limit(1))
                    if job is None:
                        return
                    job.state, job.stage, job.started_at = "running", "applying", utcnow()
                    number = job.id
                try:
                    stage, message = self._apply(lambda x, number=number: self._note(number, stage=x))
                except Exception:
                    log.exception("应用配置时出错")
                    stage, message = "restore_failed", "应用时发生内部错误，详情见日志"
                    self.problem = message
                self._note(number, stage=stage, message=message, state="succeeded" if stage == "done" else "failed",
                           finished_at=utcnow())
                if stage != "done":
                    with self.db.write() as s:
                        audit.record(s, audit.SYSTEM, "apply_failed", success=False, job=number, message=message)

    def _note(self, number: int, **values) -> None:
        with self.db.write() as s:
            s.execute(update(Job).where(Job.id == number).values(**values))

    def prepare(self) -> None:
        """Before anything else after a start: jobs of the previous run are not repeated, align() does what is needed."""
        with self.db.write() as s:
            s.execute(update(Job).where(Job.state.in_(("queued", "running"))).values(
                state="interrupted", finished_at=utcnow(), message="后端中途停止。启动后已按数据库重新核对 Xray 配置"))
            s.execute(delete(Job).where(Job.created_at < utcnow() - timedelta(days=store.get(s, "stats.job_days"))))
            if s.scalar(select(ConfigRevision.id).limit(1)) is None:
                revisions.record(s, "system", "初始配置")

    # ---------- keeping in line ----------
    def align(self) -> None:
        """At start-up: the database is right, whatever the file and the running Xray say."""
        with self.lock:
            try:
                with self.db.read() as s:
                    new = render(s, self.cfg.xray.api)
                old = self._on_disk()
                if self.marker.exists() or old is None or structure(old) != structure(new) or not self._healthy():
                    log.info("启动时对齐：按数据库重新应用 Xray 配置")
                    stage, message = self._apply(lambda _: None)
                    if stage != "done":
                        self.problem = f"启动时应用 Xray 配置失败：{message}"
                        log.error(self.problem)
                else:
                    self._put_users(old, new)
                    with self.db.write() as s:
                        revisions.mark_applied(s)
            except Exception as e:
                self.problem = f"启动时应用 Xray 配置失败：{e}"
                log.exception("启动时应用 Xray 配置失败")

    def running(self) -> tuple[int, str] | None:
        """Names what is running right now, if that is exactly what the database says; otherwise None."""
        with self.lock:
            with self.db.read() as s:
                want = structure(render(s, self.cfg.xray.api))
            old = self._on_disk()
            if self.marker.exists() or old is None or structure(old) != want or not (pid := self.service.pid()):
                return None
            return pid, hashlib.sha256(dump(want)).hexdigest()

    def _sample(self) -> traffic.Sample | None:
        try:
            pid = self.service.pid()
            sample = self.xray.sample(pid) if pid else None
            self.settled_at = utcnow() if sample else self.settled_at
            return sample
        except XrayError as e:
            log.warning("这一轮没有结算流量：%s", e)
            return None

    def tick(self) -> None:
        """Every minute: settle the traffic, start new quota periods, then let Xray know exactly the users it should."""
        with self.lock:
            sample, now = self._sample(), utcnow()
            with self.db.write() as s:
                if sample:
                    traffic.settle(s, sample, now)
                quota.run_resets(s, now)
                quota.refresh_status(s, now)
                if self._cleaned is None or now - self._cleaned > timedelta(hours=6):
                    traffic.clean_up(s, now)
                    self._cleaned = now
                s.flush()
                new = render(s, self.cfg.xray.api)
            old = self._on_disk()
            if old is not None and not self.marker.exists():  # otherwise a restart failed; the problem is already on display
                self._put_users(old, new)

    # ---------- background thread ----------
    def _interval(self) -> int:
        with self.db.read() as s:
            return store.get(s, "stats.interval")

    def start(self) -> None:
        self.prepare()

        def loop():
            self.align()
            due = time.monotonic() + self._interval()
            while not self._stop:
                try:
                    self.run_jobs()
                    if time.monotonic() >= due:
                        due = time.monotonic() + 60  # in case the next line fails
                        due = time.monotonic() + self._interval()
                        self.tick()
                except Exception:
                    log.exception("结算流量或核对 Xray 时出错")
                self._wake.wait(max(0.0, due - time.monotonic()))
                self._wake.clear()
        self._thread = threading.Thread(target=loop, name="xray", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=60)

    # ---------- details ----------
    def _on_disk(self) -> dict[str, Any] | None:
        try:
            config = json.loads(self.path.read_bytes())
            structure(config)
            users_by_inbound(config)
            return config
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("%s 的内容不对，会重新生成", self.path)
            return None

    def _write(self, content: bytes) -> None:
        tmp = self.path.with_suffix(".new")
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o640)
        with os.fdopen(fd, "wb") as f:
            os.fchmod(fd, 0o640)  # readable by the directory's group, which is Xray's user
            f.write(content)
            f.flush()
            os.fsync(fd)
        os.replace(tmp, self.path)

    def _healthy(self) -> bool:
        try:
            return bool(self.service.pid()) and self.xray.ready()
        except XrayError:
            return False

    def _wait_healthy(self, timeout: float = 20) -> bool:
        """Up, answering, and still the same process a moment later: a port conflict ends Xray right after its start."""
        end = time.monotonic() + timeout
        last_seen = time.monotonic()
        while time.monotonic() < end:
            try:
                pid = self.service.pid()
                if pid:
                    last_seen = time.monotonic()
                elif time.monotonic() - last_seen > 2:
                    return False  # it ended by itself: do not keep everybody waiting for the time-out
                if pid and self.xray.ready():
                    time.sleep(0.5)
                    if self.service.pid() == pid:
                        return True
            except XrayError:
                pass
            time.sleep(0.05)
        return False

    def _apply(self, report: Callable[[str], None]) -> tuple[str, str | None]:
        """Put the database's configuration in place. Returns the final stage (F-105) and what to tell the administrator."""
        try:
            with self.db.read() as s:
                new = render(s, self.cfg.xray.api)
            self.xray.test(dump(new))
            self._replace(new)
        except XrayError as e:
            return self._go_back(e, report)
        self._finished()
        return "done", None

    def _go_back(self, why: XrayError, report: Callable[[str], None]) -> tuple[str, str]:
        log.warning("新配置没有生效：%s", why)
        report("restoring")
        with self.db.write() as s:
            undone = revisions.roll_back(s)
            new = render(s, self.cfg.xray.api)
        if not undone:  # the version that used to work does not work now: trying it a second time would change nothing
            self.problem = f"Xray 没有正常运行：{why}"
            return "restore_failed", str(why)
        try:
            old = self._on_disk()
            if self.marker.exists() or old is None or structure(old) != structure(new):
                self._replace(new)
            else:
                self._put_users(old, new)
        except XrayError as e:
            log.error("恢复上一个版本失败：%s", e)
            self.problem = "Xray 没有正常运行，请检查服务状态"
            return "restore_failed", f"{why}。恢复到上一个版本也没有成功，Xray 现在不可用"
        self._finished()
        return "rolled_back", f"{why}。已恢复到上一个版本，这次的修改没有生效"

    def _replace(self, new: dict[str, Any]) -> None:
        try:
            if sample := self._sample():  # the restart sets the counters to zero
                with self.db.write() as s:
                    traffic.settle(s, sample, utcnow())
        except Exception:
            log.exception("重启 Xray 前没能结算流量")
        self.marker.touch(mode=0o600)
        self._write(dump(new))
        self.service.restart()
        if not self._wait_healthy():
            raise XrayError("Xray 用新配置启动后没有正常工作，可能是端口被占用")

    def _finished(self) -> None:
        # In this order: a crash in between only costs one more restart.
        with self.db.write() as s:
            revisions.mark_applied(s)
        self.marker.unlink(missing_ok=True)
        self.problem, self._sync_failures = None, 0

    def _put_users(self, old: dict[str, Any], new: dict[str, Any]) -> bool:
        """Path A: the running structure stays, only its users become those of `new`. Returns whether the file changed."""
        wanted = {i["tag"]: i["settings"]["clients"] for i in new["inbounds"] if i["protocol"] == "vmess"}
        config = copy.deepcopy(old)
        for i in config["inbounds"]:
            if i["protocol"] == "vmess":
                i["settings"]["clients"] = wanted.get(i["tag"], [])
        if config != old:
            self._write(dump(config))
        try:
            self._sync(config)
        except XrayError as e:
            self._sync_failures += 1
            log.warning("同步 Xray 用户失败（第 %d 次）：%s", self._sync_failures, e)
            if self._sync_failures >= 3:
                self.problem = f"连续 {self._sync_failures} 次没能把用户同步到 Xray：{e}"
        else:
            if self._sync_failures >= 3:
                self.problem = None
            self._sync_failures = 0
        return config != old

    def _sync(self, config: dict[str, Any]) -> None:
        inbounds = {i["tag"]: i for i in config["inbounds"]}
        for tag, want in users_by_inbound(config).items():
            have = self.xray.users(tag)
            if have == want:
                continue
            # A changed UUID counts as both: Xray ignores an "add" for a name it already has.
            if gone := [e for e, uid in have.items() if want.get(e) != uid]:
                self.xray.remove(tag, gone)
            if new := [{"id": uid, "email": e} for e, uid in want.items() if have.get(e) != uid]:
                self.xray.add(inbounds[tag], new)
            if self.xray.users(tag) != want:
                raise XrayError(f"入口 {tag} 的用户列表与数据库不一致")
