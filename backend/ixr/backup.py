"""Encrypted copies of the database (N-05): made every day, kept on this machine, restored with a command on the server.

The panel can write backups without knowing the password: it only has a public key. The private key that opens them is
encrypted with the backup password and travels in the head of every file. File: MAGIC, length of the head (4 bytes),
head (JSON), then the compressed database in pieces, each encrypted and numbered.
"""
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import zlib
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO
from zoneinfo import ZoneInfo

from argon2.exceptions import Argon2Error
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ixr import __version__, audit, secret, totp
from ixr.audit import Actor
from ixr.config import ServerConfig
from ixr.db import lifecycle
from ixr.db.engine import Database, DatabaseError, make_engine
from ixr.db.models import Admin, Backup, BackupKey, LoginSession, StoredSecret
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store

log = logging.getLogger("ixr.backup")
MAGIC = b"IXR-BACKUP-1\n"
PIECE = 1 << 20
TAG = 16
KDF = {"time": 3, "memory": 65536, "lanes": 1}  # 64 MB: it runs only when the password is set and when restoring
SUFFIX = ".ixrbackup"
NAME = re.compile(r"ixr-(\d{8}T\d{6}Z)-(auto|manual)-[0-9a-f]{4}\.ixrbackup")
PASSWORD_MIN = 12  # whoever gets hold of a file can try passwords as long as he likes


class BackupError(DatabaseError):
    """Not a usable backup, or not the right password."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---------- keys ----------
def _from_password(password: str, salt: bytes, kdf: dict[str, int]) -> bytes:
    return hash_secret_raw(password.encode(), salt, kdf["time"], kdf["memory"], kdf["lanes"], 32, Type.ID)


def new_keys(password: str) -> tuple[str, dict[str, Any]]:
    """The public key, and the private one that only the password opens."""
    private, salt, nonce = X25519PrivateKey.generate(), secrets.token_bytes(16), secrets.token_bytes(12)
    public = private.public_key().public_bytes_raw()
    sealed = AESGCM(_from_password(password, salt, KDF)).encrypt(nonce, private.private_bytes_raw(), public)
    return _b64(public), {"kdf": KDF, "salt": _b64(salt), "nonce": _b64(nonce), "key": _b64(sealed)}


def _file_key(shared: bytes, ephemeral: bytes, public: bytes) -> bytes:
    return HKDF(SHA256(), 32, ephemeral + public, b"ixr backup 1").derive(shared)


def _open_key(head: dict[str, Any], password: str) -> bytes:
    try:
        sealed, public, ephemeral = head["private"], base64.b64decode(head["public"]), base64.b64decode(head["ephemeral"])
        kdf = {k: int(sealed["kdf"][k]) for k in KDF}
        if not (kdf["time"] <= 20 and kdf["memory"] <= 1 << 20 and kdf["lanes"] <= 8):
            raise ValueError
        key = AESGCM(_from_password(password, base64.b64decode(sealed["salt"]), kdf))
        nonce, data = base64.b64decode(sealed["nonce"]), base64.b64decode(sealed["key"])
    except (KeyError, ValueError, TypeError, AttributeError, Argon2Error):
        raise BackupError("备份文件的开头已损坏") from None
    try:
        private = X25519PrivateKey.from_private_bytes(key.decrypt(nonce, data, public))
        return _file_key(private.exchange(X25519PublicKey.from_public_bytes(ephemeral)), ephemeral, public)
    except (InvalidTag, ValueError):
        raise BackupError("备份密码不正确。请使用生成这份备份时设置的密码") from None


# ---------- the file ----------
def _pieces(f: BinaryIO, size: int) -> Iterator[bytes]:
    while data := f.read(size):
        yield data


def _with_last[T](items: Iterable[T]) -> Iterator[tuple[int, T, bool]]:
    n, held = 0, None
    for x in items:
        if held is not None:
            yield n, held, False
            n += 1
        held = x
    if held is not None:
        yield n, held, True


def _nonce(n: int, last: bool) -> bytes:
    """Every piece has its place, and the last one says so: a file that was cut or rearranged does not open."""
    return n.to_bytes(11) + bytes([last])


def _compressed(f: BinaryIO) -> Iterator[bytes]:
    z, waiting = zlib.compressobj(6), b""
    for data in _pieces(f, PIECE):
        waiting += z.compress(data)
        while len(waiting) >= PIECE:
            yield waiting[:PIECE]
            waiting = waiting[PIECE:]
    waiting += z.flush()
    while waiting:
        yield waiting[:PIECE]
        waiting = waiting[PIECE:]


def _write(source: Path, target: BinaryIO, public: str, sealed: dict[str, Any], revision: str) -> bytes:
    """Returns the key of this file, which is not kept anywhere else, for checking the result."""
    one_time = X25519PrivateKey.generate()
    ephemeral, pub = one_time.public_key().public_bytes_raw(), base64.b64decode(public)
    key = _file_key(one_time.exchange(X25519PublicKey.from_public_bytes(pub)), ephemeral, pub)
    head = json.dumps({"created_at": utcnow().isoformat(timespec="seconds"), "version": __version__, "revision": revision,
                       "public": public, "private": sealed, "ephemeral": _b64(ephemeral)}).encode()
    target.write(MAGIC + len(head).to_bytes(4) + head)
    cipher, about = AESGCM(key), hashlib.sha256(head).digest()
    with source.open("rb") as f:
        for n, data, last in _with_last(_compressed(f)):
            target.write(cipher.encrypt(_nonce(n, last), data, about))
    return key


def _head(f: BinaryIO) -> tuple[dict[str, Any], bytes]:
    if f.read(len(MAGIC)) != MAGIC:
        raise BackupError("这不是 IXR 的备份文件")
    raw = f.read(min(int.from_bytes(f.read(4)), 100_000))
    try:
        head = json.loads(raw)
        if not isinstance(head, dict):
            raise ValueError
    except ValueError:
        raise BackupError("备份文件的开头已损坏") from None
    return head, hashlib.sha256(raw).digest()


def _read(f: BinaryIO, key: bytes, about: bytes) -> Iterator[bytes]:
    """The database, from a file that stands right behind its head."""
    cipher, z = AESGCM(key), zlib.decompressobj()
    try:
        for n, data, last in _with_last(_pieces(f, PIECE + TAG)):
            waiting = cipher.decrypt(_nonce(n, last), data, about)
            while waiting:
                yield z.decompress(waiting, PIECE)
                waiting = z.unconsumed_tail
        while more := z.decompress(b"", PIECE):
            yield more
    except (InvalidTag, zlib.error):
        raise BackupError("备份文件不完整或已损坏") from None
    if not z.eof:
        raise BackupError("备份文件不完整或已损坏")


def _digest(parts: Iterable[bytes]) -> str:
    h = hashlib.sha256()
    for x in parts:
        h.update(x)
    return h.hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as f:
        return _digest(_pieces(f, PIECE))


def _new_file(path: Path) -> BinaryIO:
    path.unlink(missing_ok=True)
    return os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb")


def _sync(f: BinaryIO) -> None:
    f.flush()
    os.fsync(f.fileno())


def _copy_database(source: Path, target: Path) -> str:
    """A consistent copy while the panel goes on working. Returns the version of its structure."""
    _new_file(target).close()
    a, b = sqlite3.connect(f"file:{source}?mode=rw", uri=True, timeout=10), sqlite3.connect(target)
    try:
        a.backup(b)
        b.execute("PRAGMA journal_mode=DELETE")
        if b.execute("PRAGMA quick_check").fetchone()[0] != "ok" or b.execute("PRAGMA foreign_key_check").fetchone():
            raise BackupError("数据库检查没有通过")
        return b.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        b.close()
        a.close()


# ---------- in the panel ----------
class Backups:
    def __init__(self, cfg: ServerConfig, db: Database):
        self.db, self.source, self.dir = db, cfg.db_path, cfg.storage.backup_dir
        self.copy = cfg.storage.data_dir / "backup.tmp"  # as well protected as the database itself
        self.problem: str | None = None
        self._lock, self._wake, self._stop = threading.Lock(), threading.Event(), False
        self._not_before = 0.0
        self._thread: threading.Thread | None = None

    # ---------- every day ----------
    def start(self) -> None:
        self.tidy()

        def loop():
            while not self._stop:
                try:
                    if time.monotonic() >= self._not_before and self.due(utcnow()):
                        self.run_automatic()
                except Exception:
                    log.exception("自动备份时出错")
                self._wake.wait(60)
                self._wake.clear()
        self._thread = threading.Thread(target=loop, name="backup", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=60)

    def due(self, now: datetime) -> bool:
        """Has the hour passed since the last one? A machine that was off at that time makes up for it."""
        with self.db.read() as s:
            conf = store.get_many(s, ["backup.hour", "system.timezone"])
            last = s.scalar(select(Backup.created_at).where(Backup.automatic).order_by(Backup.created_at.desc()).limit(1))
            if s.scalar(select(BackupKey.id).limit(1)) is None:
                return False
        local = now.astimezone(ZoneInfo(conf["system.timezone"]))
        when = local.replace(hour=conf["backup.hour"], minute=0, second=0, microsecond=0)
        if when > local:
            when -= timedelta(days=1)
        return last is None or last < when

    def run_automatic(self) -> None:
        try:
            self.create(audit.SYSTEM, automatic=True)
        except Exception as e:
            self._not_before = time.monotonic() + 3600
            known = isinstance(e, (ApiError, DatabaseError))
            self.problem = f"自动备份失败：{e if known else '发生内部错误，详情见日志'}"
            log.error("自动备份失败", exc_info=None if known else e)
            with self.db.write() as s:
                audit.record(s, audit.SYSTEM, "backup_failed", success=False, message=self.problem)

    # ---------- what the administrator can do ----------
    def set_password(self, actor: Actor, password: str) -> None:
        """Later backups need this password. Earlier ones keep the one they were made with."""
        public, sealed = new_keys(password)
        with self.db.write() as s:
            changed = s.scalar(select(BackupKey.id).limit(1)) is not None
            s.execute(delete(BackupKey))
            s.add(BackupKey(public_key=public, private_key=sealed))
            audit.record(s, actor, "backup_password_changed" if changed else "backup_password_set")
        self._not_before = 0.0
        self._wake.set()

    def create(self, actor: Actor, *, automatic: bool = False) -> Backup:
        with self._lock:
            with self.db.read() as s:
                key = s.scalar(select(BackupKey))
            if key is None:
                raise ApiError(409, "no_backup_password", "请先设置备份密码")
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            size = self.source.stat().st_size
            if shutil.disk_usage(self.dir).free < 3 * size + (50 << 20):
                raise ApiError(409, "disk_full", "磁盘空间不够，没有生成备份")
            name = f"ixr-{utcnow():%Y%m%dT%H%M%SZ}-{'auto' if automatic else 'manual'}-{secrets.token_hex(2)}{SUFFIX}"
            target, unfinished = self.dir / name, self.dir / (name + ".part")
            try:
                revision = _copy_database(self.source, self.copy)
                with _new_file(unfinished) as f:
                    file_key = _write(self.copy, f, key.public_key, key.private_key, revision)
                    _sync(f)
                with unfinished.open("rb") as f:  # what is on the disk now gives back exactly the copy
                    if _digest(_read(f, file_key, _head(f)[1])) != _file_digest(self.copy):
                        raise BackupError("写入后的检查没有通过")
                row = Backup(filename=name, size=unfinished.stat().st_size, sha256=_file_digest(unfinished), automatic=automatic)
                unfinished.rename(target)
            finally:
                self.copy.unlink(missing_ok=True)
                unfinished.unlink(missing_ok=True)
            with self.db.write() as s:
                s.add(row)
                s.flush()
                audit.record(s, actor, "backup_made", row)
                if automatic:
                    self._forget_old(s)
            self.problem = None
            return row

    def _forget_old(self, s: Session) -> None:
        """Only automatic ones: what somebody made by hand stays until somebody deletes it."""
        old = s.scalars(select(Backup).where(Backup.automatic).order_by(Backup.created_at.desc(), Backup.id.desc())
                        .offset(store.get(s, "backup.keep"))).all()
        for b in old:
            (self.dir / b.filename).unlink(missing_ok=True)
            s.delete(b)

    def file(self, s: Session, backup_id: int) -> tuple[Backup, Path]:
        b = s.get(Backup, backup_id)
        if b is None or not (self.dir / b.filename).is_file():
            raise ApiError(404, "not_found", "这份备份已不存在")
        return b, self.dir / b.filename

    def delete(self, actor: Actor, backup_id: int) -> None:
        with self._lock, self.db.write() as s:
            b, path = self.file(s, backup_id)
            audit.record(s, actor, "backup_deleted", b)
            s.delete(b)
            path.unlink()

    def tidy(self) -> None:
        """The directory is right: files may have been put there or taken away, for example by restoring an older database."""
        with self._lock:
            self.copy.unlink(missing_ok=True)
            for x in self.dir.glob("*" + SUFFIX + ".part"):
                x.unlink(missing_ok=True)
            there = {x.name: x for x in self.dir.glob("*" + SUFFIX) if NAME.fullmatch(x.name) and x.is_file()}
            with self.db.write() as s:
                known = {b.filename: b for b in s.scalars(select(Backup))}
                for name in known.keys() - there.keys():
                    s.delete(known[name])
                for name in sorted(there.keys() - known.keys()):
                    when, kind = NAME.fullmatch(name).groups()
                    s.add(Backup(filename=name, size=there[name].stat().st_size, sha256=_file_digest(there[name]),
                                 automatic=kind == "auto",
                                 created_at=datetime.strptime(when, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)))


# ---------- restoring, on the server's command line ----------
def _staged(cfg: ServerConfig) -> Path:
    return cfg.storage.data_dir / "restore.db"


def prepare_restore(cfg: ServerConfig, file: Path, password: str) -> list[str]:
    """Unpacks and checks a backup next to the database, which stays as it is. Returns what the operator should know."""
    staged = _staged(cfg)
    try:
        with file.open("rb") as f, _new_file(staged) as out:
            head, about = _head(f)
            for data in _read(f, _open_key(head, password), about):
                out.write(data)
        before, after = lifecycle.upgrade_file(staged, wal=False)
        notes = [f"备份时间：{head.get('created_at')}，由版本 {head.get('version')} 生成"]
        if before != after:
            notes.append("数据库结构已升级到当前版本")
        master = secret.load(cfg.storage.secret_key_file)
        engine = make_engine(staged, wal=False)
        try:
            with Session(engine.execution_options(ixr_write=True)) as s, s.begin():
                store.get_all(s)
                s.execute(delete(LoginSession))
                for admin in s.scalars(select(Admin)):
                    if not totp.readable(master, admin):
                        totp.switch_off(s, admin)
                        notes.append(f"管理员 {admin.username} 的两步验证是在另一台服务器上设置的，已关闭，登录后请重新设置")
                for x in s.scalars(select(StoredSecret)):
                    if secret.unseal(master, x.name.encode(), x.sealed) is None:
                        s.delete(x)
                        notes.append("Telegram 机器人令牌是在另一台服务器上保存的，已移除，登录后请在“消息通知”里重新填写")
                audit.record(s, Actor("system", "服务器命令"), "backup_restored", made_at=head.get("created_at"))
        finally:
            engine.dispose()
        return notes
    except OSError as e:
        staged.unlink(missing_ok=True)
        raise BackupError(f"无法读取备份或写入数据目录：{e.strerror}") from None
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def commit_restore(cfg: ServerConfig) -> Path | None:
    """Puts the prepared database in place. The panel must be stopped. Returns where the previous one is now."""
    staged = _staged(cfg)
    if not staged.exists():
        raise BackupError("没有准备好的备份，请先验证备份文件")
    with lifecycle.exclusive(cfg):
        saved = None
        cfg.storage.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = f"{utcnow():%Y%m%dT%H%M%SZ}"
        if cfg.db_path.exists():
            saved = cfg.storage.backup_dir / f"before-restore-{stamp}.db"
            try:
                _copy_database(cfg.db_path, saved)  # closing it also empties the -wal file
            except (sqlite3.DatabaseError, BackupError, TypeError):
                # Perhaps this is why somebody restores: keep it as it is.
                saved.unlink(missing_ok=True)
                saved = cfg.storage.backup_dir / f"damaged-{stamp}.db"
                for end in ("", "-wal"):
                    if (part := cfg.db_path.with_name(cfg.db_path.name + end)).exists():
                        shutil.copy(part, saved.with_name(saved.name + end))  # with its permissions
        for end in ("-wal", "-shm"):
            cfg.db_path.with_name(cfg.db_path.name + end).unlink(missing_ok=True)
        os.replace(staged, cfg.db_path)
        fd = os.open(cfg.storage.data_dir, os.O_RDONLY)
        os.fsync(fd)
        os.close(fd)
        for old in sorted(cfg.storage.backup_dir.glob("before-restore-*.db"))[:-3]:
            old.unlink()
        return saved
