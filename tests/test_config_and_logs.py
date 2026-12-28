import logging

import pytest
from ixr import config, logs, secret
from ixr.config import ConfigError


def test_example_file_is_valid():
    from conftest import ROOT
    cfg = config.load(ROOT / "deploy/server.example.toml")
    assert cfg.panel.listen_port == 13198 and cfg.xray.api == "127.0.0.1:10086"


@pytest.mark.parametrize("kw, part", [
    (dict(api="0.0.0.0:10086"), "回环"), (dict(api="10.0.0.1:10086"), "回环"), (dict(api="127.0.0.1"), "格式"),
    (dict(host="0.0.0.0"), "trusted_proxies"), (dict(host="0.0.0.0", proxies='["0.0.0.0/0"]'), "所有地址"),
    (dict(host="0.0.0.0", proxies='["203.0.113.7"]', discover="true"), "同时"),
    (dict(port=0), "listen_port"), (dict(extra="\n[typo]\nx = 1\n"), "typo"),
])
def test_unsafe_or_wrong_config_is_refused(make_config, kw, part):
    with pytest.raises(ConfigError, match=part):
        make_config(**kw)


def test_public_address_needs_proxy_or_discovery(make_config):
    assert make_config(host="0.0.0.0", proxies='["203.0.113.7"]').panel.trusted_proxies == ["203.0.113.7/32"]
    assert make_config(host="0.0.0.0", discover="true").panel.discover_proxy


def test_missing_and_broken_files(tmp_path):
    with pytest.raises(ConfigError, match="找不到"):
        config.load(tmp_path / "none.toml")
    (tmp_path / "bad.toml").write_text("[panel")
    with pytest.raises(ConfigError, match="无法读取"):
        config.load(tmp_path / "bad.toml")


def test_logs_never_contain_secrets(capsys):
    root = logging.getLogger()
    old = root.handlers[:], root.level
    try:
        logs.setup("info")
        token, uid = "ab" * 32, "11111111-2222-4333-8444-555555555555"
        logging.info("GET /subscription.php?token=%s&format=surge id=%s", token, uid)
        logging.info("POST https://api.example.com/bot123456789:%s/sendMessage", "Ab_-" * 9)
        logging.info("share vmess://eyJhIjoxfQ== {'password': 'hunter2-long'}")
        try:
            raise RuntimeError(f"bad {uid} {token}")
        except RuntimeError:
            logging.exception("failed")
        err = capsys.readouterr().err
    finally:
        root.handlers[:], root.level = old
    assert "format=surge" in err and "failed" in err
    for s in (token, uid, "eyJhIjoxfQ", "hunter2", "Ab_-"):
        assert s not in err


def test_secret_key(tmp_path):
    p = tmp_path / "secret.key"
    assert secret.create(p) and p.stat().st_mode & 0o777 == 0o600
    key = secret.load(p)
    assert len(key) == 32 and not secret.create(p) and secret.load(p) == key
    p.chmod(0o644)
    with pytest.raises(ConfigError, match="权限"):
        secret.load(p)
