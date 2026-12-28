"""Every change goes through Applier.change(): save, then either sync users (A) or restart with a new configuration (B).

Spec 8.4. Jobs, revisions and restoring older versions come in stage 3; the two paths stay the same.
"""
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.orm import Session

from ixr.config import ServerConfig
from ixr.db.engine import Database
from ixr.xray.render import dump, render, structure, users_by_inbound
from ixr.xray.runtime import Service, SystemdService, Xray, XrayError

log = logging.getLogger("ixr.apply")
Mode = Literal["none", "users", "restart"]


class Applier:
    def __init__(self, cfg: ServerConfig, db: Database, service: Service | None = None):
        self.cfg, self.db = cfg, db
        self.xray = Xray(cfg.xray, cfg.storage.data_dir)
        self.service = service or SystemdService(cfg.xray.service)
        self.path: Path = cfg.xray.config
        # Exists while a new configuration is being put in place: after a crash it says "do not trust what is running".
        self.marker = cfg.storage.data_dir / "apply.pending"
        self.lock = threading.Lock()
        self.problem: str | None = None  # shown in the panel
        self._sync_failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- changes ----------
    def change[T](self, work: Callable[[Session], T]) -> tuple[T, Mode]:
        """Run `work` in one transaction and bring Xray in line. If a restart fails, neither the database nor Xray changes."""
        with self.lock:
            with self.db.write() as s:
                result = work(s)
                s.flush()
                new, old = render(s, self.cfg.xray.api), self._on_disk()
                restart = self.marker.exists() or old is None or structure(old) != structure(new)
                if restart:
                    self._replace(new)
            if restart:
                self.problem = None
                return result, "restart"
            if new == old:
                return result, "none"
            # The change is saved. If Xray cannot be reached now, the check every minute repeats the sync.
            self._write(dump(new))
            self._sync_noting_problems(new)
            return result, "users"

    def align(self) -> None:
        """At start-up: the database is right, whatever the file and the running Xray say."""
        with self.lock:
            try:
                with self.db.read() as s:
                    new = render(s, self.cfg.xray.api)
                old = self._on_disk()
                if self.marker.exists() or old is None or structure(old) != structure(new) or not self._healthy():
                    log.info("启动时对齐：按数据库重新应用 Xray 配置")
                    self._replace(new)
                else:
                    if old != new:
                        self._write(dump(new))
                    self._sync(new)
                self.problem = None
            except XrayError as e:
                self.problem = f"启动时应用 Xray 配置失败：{e}"
                log.error(self.problem)
            except Exception as e:
                self.problem = f"启动时应用 Xray 配置失败：{e}"
                log.exception("启动时应用 Xray 配置失败")

    def check_users(self) -> None:
        """Every minute: does Xray know exactly the users it should? Also takes care of users that have expired."""
        with self.lock:
            with self.db.read() as s:
                new = render(s, self.cfg.xray.api)
            old = self._on_disk()
            if self.marker.exists() or old is None or structure(old) != structure(new):
                return  # an earlier restart failed; the problem is already on display
            if old != new:
                self._write(dump(new))
            self._sync_noting_problems(new)

    # ---------- background thread ----------
    def start(self, interval: float = 60) -> None:
        def loop():
            self.align()
            while not self._stop.wait(interval):
                try:
                    self.check_users()
                except Exception:
                    log.exception("核对 Xray 用户时出错")
        self._thread = threading.Thread(target=loop, name="xray-check", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)

    # ---------- details ----------
    def _on_disk(self) -> dict[str, Any] | None:
        try:
            config = json.loads(self.path.read_bytes())
            structure(config)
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

    def _replace(self, new: dict[str, Any]) -> None:
        content = dump(new)
        self.xray.test(content)
        old = self.path.read_bytes() if self.path.exists() else None
        self.marker.touch(mode=0o600)
        self._write(content)
        try:
            self.service.restart()
            if not self._wait_healthy():
                raise XrayError("Xray 用新配置启动后没有正常工作，可能是端口被占用")
        except XrayError as e:
            raise XrayError(f"{e}。{self._restore(old)}") from e
        self.marker.unlink(missing_ok=True)

    def _restore(self, old: bytes | None) -> str:
        try:
            if old is None:
                self.path.unlink(missing_ok=True)
                self.service.stop()
                return "之前没有可用的配置，Xray 已停止"
            self._write(old)
            self.service.restart()
            if self._wait_healthy():
                self.marker.unlink(missing_ok=True)
                return "已恢复原来的配置"
        except XrayError:
            log.exception("恢复原配置失败")
        self.problem = "Xray 没有正常运行，请检查服务状态"
        return "恢复原来的配置也没有成功，Xray 现在不可用"

    def _sync_noting_problems(self, config: dict[str, Any]) -> None:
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
