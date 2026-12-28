"""Creating, opening and upgrading the database."""
import fcntl
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ixr.config import ServerConfig
from ixr.db.engine import Database, DatabaseError, make_engine
from ixr.seed import initial
from ixr.settings import store
from ixr.settings.registry import SettingError

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


@contextmanager
def exclusive(cfg: ServerConfig):
    """Held by the running panel; maintenance commands take it too, so they refuse while the panel runs (5.7)."""
    fd = os.open(cfg.lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DatabaseError("数据库正被另一个 IXR 进程使用，请先停止面板服务") from None
        yield
    finally:
        os.close(fd)


def alembic_config(migrations: Path = MIGRATIONS) -> AlembicConfig:
    c = AlembicConfig()
    c.set_main_option("script_location", str(migrations))
    c.set_main_option("path_separator", "os")
    return c


def head(migrations: Path = MIGRATIONS) -> str:
    return ScriptDirectory.from_config(alembic_config(migrations)).get_current_head()


def _migrate(engine, migrations: Path) -> None:
    # SQLite rebuilds tables for some changes; foreign keys must be off meanwhile and are checked afterwards.
    with engine.connect().execution_options(ixr_write=True) as conn:
        conn.connection.driver_connection.execute("PRAGMA foreign_keys=OFF")
        try:
            with conn.begin():
                c = alembic_config(migrations)
                c.attributes["connection"] = conn
                command.upgrade(c, "head")
                if broken := conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                    raise DatabaseError(f"升级后数据关联检查失败：{len(broken)} 处")
        finally:
            conn.connection.driver_connection.execute("PRAGMA foreign_keys=ON")


def revision(engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def create(cfg: ServerConfig, overrides: dict | None = None, migrations: Path = MIGRATIONS) -> None:
    """First installation only. The file appears under its final name only once it is complete."""
    cfg.storage.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(cfg.storage.data_dir, 0o700)
    with exclusive(cfg):
        if cfg.db_path.exists():
            raise DatabaseError(f"数据库 {cfg.db_path} 已存在，不会覆盖")
        tmp = cfg.db_path.with_name("ixr.db.creating")
        tmp.unlink(missing_ok=True)
        os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        engine = make_engine(tmp, wal=False)
        try:
            _migrate(engine, migrations)
            with Session(engine.execution_options(ixr_write=True)) as s, s.begin():
                initial.fill(s, overrides)
        except BaseException:
            engine.dispose()
            tmp.unlink(missing_ok=True)
            raise
        engine.dispose()
        fd = os.open(tmp, os.O_RDONLY)
        os.fsync(fd)
        os.close(fd)
        # link() instead of rename(): fails if the name was taken meanwhile, so nothing is ever overwritten.
        os.link(tmp, cfg.db_path)
        tmp.unlink()


def _check_file(path: Path) -> None:
    if not path.exists():
        raise DatabaseError(f"找不到数据库 {path}。首次安装请先执行 ixr init；否则请检查数据目录或从备份恢复")
    try:
        con = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=10)
        try:
            result = con.execute("PRAGMA quick_check").fetchone()[0]
            known = con.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone()
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise DatabaseError(f"数据库 {path} 无法读取或已损坏：{e}") from e
    if result != "ok" or not known:
        raise DatabaseError(f"数据库 {path} 已损坏或不是 IXR 的数据库，已停止，没有改动它")


def open_database(cfg: ServerConfig, migrations: Path = MIGRATIONS) -> Database:
    """Open for normal use. Refuses anything that is missing, damaged, of another version, or incomplete."""
    _check_file(cfg.db_path)
    db = Database(cfg.db_path)
    try:
        have, want = revision(db.engine), head(migrations)
        if have != want:
            raise DatabaseError(f"数据库结构版本是 {have}，程序需要 {want}，请执行 ixr upgrade")
        with db.read() as s:
            store.get_all(s)
    except SettingError as e:
        db.close()
        raise DatabaseError(str(e)) from e
    except BaseException:
        db.close()
        raise
    return db


def upgrade(cfg: ServerConfig, migrations: Path = MIGRATIONS) -> tuple[str | None, str]:
    _check_file(cfg.db_path)
    with exclusive(cfg):
        return upgrade_file(cfg.db_path, migrations)


def upgrade_file(path: Path, migrations: Path = MIGRATIONS, *, wal: bool = True) -> tuple[str | None, str]:
    """All steps run in one transaction: on failure the database stays as it was."""
    _check_file(path)
    engine = make_engine(path, wal=wal)
    try:
        before = revision(engine)
        known = {r.revision for r in ScriptDirectory.from_config(alembic_config(migrations)).walk_revisions()}
        if before not in known:
            raise DatabaseError(f"数据库结构版本 {before} 比程序新，请使用更新的程序")
        _migrate(engine, migrations)
        return before, revision(engine)
    except DBAPIError as e:
        raise DatabaseError(f"升级数据库结构失败，数据库保持原样：{e.orig}") from e
    finally:
        engine.dispose()
