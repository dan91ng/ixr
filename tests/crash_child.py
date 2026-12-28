"""Run by test_apply.py: makes a change and is killed (SIGKILL) at a chosen moment, like a power cut for the panel.

Usage: crash_child.py <server.toml> <moment> <new port>
"""
import os
import signal
import sys
from pathlib import Path

from ixr import config, manage, revisions
from ixr.db import lifecycle
from ixr.xray.apply import Applier
from lab import PidFileService

path, moment, port = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
cfg = config.load(path)
applier = Applier(cfg, lifecycle.open_database(cfg), PidFileService(cfg.xray.config, path.with_name("xray.pid")))


def die(*_, **__):
    os.kill(os.getpid(), signal.SIGKILL)


def before(owner, name):
    setattr(owner, name, die)


def after(owner, name):
    real = getattr(owner, name)

    def run(*args, **kw):
        real(*args, **kw)
        die()
    setattr(owner, name, run)


def at_second(owner, name):
    real = getattr(owner, name)

    def run(*args, **kw):
        setattr(owner, name, die)
        real(*args, **kw)
    setattr(owner, name, run)


{
    "saved": lambda: before(applier, "run_jobs"),
    "marked": lambda: before(applier, "_write"),
    "written": lambda: after(applier, "_write"),
    "stopped": lambda: before(applier.service, "start"),
    "restarted": lambda: after(applier.service, "restart"),
    "checked": lambda: before(revisions, "mark_applied"),
    "recorded": lambda: after(revisions, "mark_applied"),
    # These two are used with a port that is taken, so the new configuration fails.
    "rolling back": lambda: before(revisions, "roll_back"),
    "rolled back": lambda: at_second(applier, "_replace"),  # the database is back already, Xray is not
}[moment]()
applier.change(lambda s: manage.save_port(s, cfg, manage.PortIn(port=port, alias="late", outlet_type="block")), "late")
applier.run_jobs()
sys.exit("was not killed")
