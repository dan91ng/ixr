"""SQLite access. Only the panel process writes; all writes go through Database.write()."""
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


class DatabaseError(Exception):
    """The database cannot be used. The message is meant to be read by the operator."""


def make_engine(path: Path, *, wal: bool = True) -> Engine:
    # mode=rw: a missing file is an error, never a silently created empty database (B-05).
    engine = create_engine(f"sqlite:///file:{path}?mode=rw&uri=true", connect_args={"timeout": 10})

    @event.listens_for(engine, "connect")
    def _connect(dbapi, _):
        dbapi.isolation_level = None  # we send BEGIN ourselves, see below
        cur = dbapi.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=10000")
        if wal:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    @event.listens_for(engine, "begin")
    def _begin(conn):
        # IMMEDIATE for writers: take the lock up front instead of failing half-way through.
        conn.exec_driver_sql("BEGIN IMMEDIATE" if conn.get_execution_options().get("ixr_write") else "BEGIN")

    return engine


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.engine = make_engine(path)
        self._writer = self.engine.execution_options(ixr_write=True)
        self._lock = threading.Lock()

    @contextmanager
    def read(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as s:
            yield s

    @contextmanager
    def write(self) -> Iterator[Session]:
        """One transaction: commits when the block ends, rolls back on any exception."""
        with self._lock, Session(self._writer, expire_on_commit=False) as s, s.begin():
            yield s

    def close(self) -> None:
        self.engine.dispose()
