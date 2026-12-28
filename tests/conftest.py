import os
import shutil
from pathlib import Path

import pytest
from ixr import config, passwords, secret
from ixr.db import lifecycle
from ixr.db.models import Admin

PASSWORD = "correct-horse"

TOML = """
[panel]
listen_host = "{host}"
listen_port = {port}
trusted_proxies = {proxies}
discover_proxy = {discover}
[storage]
data_dir = "{d}/data"
backup_dir = "{d}/backups"
secret_key_file = "{d}/secret.key"
[xray]
binary = "/opt/ixr/bin/xray"
config = "{d}/xray.json"
service = "ixr-xray.service"
api = "{api}"
"""


@pytest.fixture
def make_config(tmp_path):
    def make(host="127.0.0.1", port=13198, proxies="[]", discover="false", api="127.0.0.1:10086", extra=""):
        f = tmp_path / "server.toml"
        f.write_text(TOML.format(d=tmp_path, host=host, port=port, proxies=proxies, discover=discover, api=api) + extra)
        return config.load(f)
    return make


@pytest.fixture(scope="session")
def template_db(tmp_path_factory):
    d = tmp_path_factory.mktemp("template")
    f = d / "server.toml"
    f.write_text(TOML.format(d=d, host="127.0.0.1", port=1, proxies="[]", discover="false", api="127.0.0.1:2"))
    cfg = config.load(f)
    lifecycle.create(cfg)
    return cfg.db_path


@pytest.fixture
def cfg(make_config, template_db):
    c = make_config()
    c.storage.data_dir.mkdir(mode=0o700)
    shutil.copyfile(template_db, c.db_path)
    os.chmod(c.db_path, 0o600)
    secret.create(c.storage.secret_key_file)
    return c


@pytest.fixture
def db(cfg):
    d = lifecycle.open_database(cfg)
    yield d
    d.close()


@pytest.fixture
def admin(db):
    """An administrator whose password is PASSWORD. Returns the name."""
    with db.write() as s:
        s.add(Admin(username="boss", password_hash=passwords.hash_password(PASSWORD)))
    return "boss"


def sign_in(client, name):
    """The client keeps the cookie and sends the token with every request."""
    r = client.post("/api/auth/admin/login", json={"username": name, "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = client.get("/api/admin/me").json()["csrf"]


ROOT = Path(__file__).resolve().parent.parent
