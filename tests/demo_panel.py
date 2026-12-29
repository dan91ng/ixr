"""A panel of its own with the real Xray, fake landing nodes and throw-away data, for the page and memory tests.

By hand: python tests/demo_panel.py <empty directory> <port> <first of 50 probe ports>, then sign in as "boss".
"""
import json
import logging
import random
import signal
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import uvicorn
from conftest import PASSWORD, TOML
from ixr import config, logs, manage, passwords, secret
from ixr.app import create_app
from ixr.db import lifecycle
from ixr.db.models import Admin, Grant, Line, TrafficDaily, TrafficHourly, User
from ixr.db.types import utcnow
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.settings import store
from ixr.traffic import day_start
from lab import XRAY, Landing, XrayProcess, free_port, until
from sqlalchemy import select

NODES = ("香港 01", "日本 02", "美国 03")


def nodes(d: Path) -> None:
    """The landing nodes, in a process of their own: the connections they hold must not count as memory of the panel."""
    landing = Landing(d)
    (d / "nodes.tmp").write_text(json.dumps(list(landing.nodes.values())))
    (d / "nodes.tmp").rename(d / "nodes.json")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    try:
        sys.stdin.read()  # ends together with the panel, however that ends
    finally:
        landing.close()


def usage(s) -> None:
    """Something for the charts to show: forty days, and the last two by the hour."""
    rnd, zone, now = random.Random(1), store.get(s, "system.timezone"), utcnow()
    buckets = [(TrafficDaily, day_start(now - timedelta(days=i), zone)) for i in range(40)]
    buckets += [(TrafficHourly, now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=i)) for i in range(48)]
    sums = {}
    for g in s.scalars(select(Grant)):
        node = s.get_one(Line, g.line_id).node_id if g.line_id else 1
        for table, at in buckets:
            down = rnd.randrange(2 ** 31) * (24 if table is TrafficDaily else 1)
            for key in (("user", g.user_id), ("grant", g.id), ("port", g.port_id or 0), ("node", node)):
                x = sums.setdefault((table, at, *key), [0, 0])
                x[0] += down // rnd.randrange(3, 12)
                x[1] += down
    s.add_all(t(bucket=at, dimension=d, object_id=i, up=up, down=down) for (t, at, d, i), (up, down) in sums.items())


def serve(d: Path, port: int, probe: int) -> None:
    f = d / "server.toml"
    f.write_text(TOML.format(d=d, host="127.0.0.1", port=port, proxies="[]", discover="false", api=f"127.0.0.1:{free_port()}"))
    cfg = config.load(f)
    lifecycle.create(cfg, {"entry.probe_port_first": probe, "entry.probe_port_last": probe + 49})
    secret.create(cfg.storage.secret_key_file)
    cfg = cfg.model_copy(update={"xray": cfg.xray.model_copy(update={"binary": XRAY})})
    helper = subprocess.Popen([sys.executable, __file__, d], stdin=subprocess.PIPE)
    until((d / "nodes.json").exists, 60)
    landing = json.loads((d / "nodes.json").read_text())
    db = lifecycle.open_database(cfg)
    with db.write() as s:
        s.add(Admin(username="boss", password_hash=passwords.hash_password(PASSWORD)))
        store.put(s, {"entry.ixr_address": "127.0.0.1", "entry.ix_port": free_port(), "route.probe_interval": 10,
                      "route.probe_url": "http://probe.example.com/generate_204", "health.test_url": "http://probe.example.com/204",
                      "security.subscription_per_minute": 600,
                      "system.public_url": "https://panel.example.com"}, "demo")
        for name, x in zip(NODES, landing, strict=True):
            manage.set_line(s, manage.save_node(s, cfg, NodeIn(name=name, **x)).id, True, False)
        p = manage.save_port(s, cfg, PortIn(port=free_port(), alias="主力"))
        s.flush()
        for name in ("alice", "bobby"):
            manage.save_user(s, UserIn(username=name, password=PASSWORD, quota_bytes=50 * 2**30, port_ids=[p.id],
                                       line_ids=list(s.scalars(select(Line.id)))))
        s.flush()
        usage(s)
        old = User(username="old-credentials", display_name="旧系统凭证", kind="system", sub_token="0" * 64)
        s.add(old)
        s.flush()
        s.add(Grant(user_id=old.id, kind="port", target_name=p.alias, port_id=p.id, uuid=str(uuid.uuid4())))
    db.close()
    # What the pages need to add one more node.
    (d / "spare.json").write_text(json.dumps(landing[0] | {"free": free_port()}))
    logs.setup("info")
    logging.getLogger("ixr").info("demo panel on port %d", port)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    service = XrayProcess(cfg.xray.config, d / "relay.log")
    try:
        uvicorn.run(create_app(cfg, service), host="127.0.0.1", port=port, log_config=None, access_log=False, proxy_headers=False)
    finally:
        service.stop()
        helper.stdin.close()
        helper.wait(20)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        nodes(Path(sys.argv[1]))
    else:
        serve(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
