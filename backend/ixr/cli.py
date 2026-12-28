"""ixr: start the panel and maintain it from the server's command line."""
import argparse
import logging
import os
import sys
from pathlib import Path

from ixr import __version__, config, door, logs, secret
from ixr.db import lifecycle
from ixr.db.engine import DatabaseError
from ixr.settings.registry import SettingError


def cmd_init(cfg, args):
    given = {"system.public_url": args.public_url, "entry.ixr_address": args.entry_address}
    # Database first: if one already exists nothing else may be touched.
    lifecycle.create(cfg, {k: v for k, v in given.items() if v})
    secret.create(cfg.storage.secret_key_file)
    print(f"已创建数据库 {cfg.db_path}")


def cmd_upgrade(cfg, _):
    before, after = lifecycle.upgrade(cfg)
    print(f"数据库结构已是最新（{after}）" if before == after else f"数据库结构已从 {before} 升级到 {after}")


def cmd_door_password(cfg, _):
    if cfg.panel.access_password_file is None:
        raise config.ConfigError("配置文件里没有设置 access_password_file")
    print(door.create(cfg.panel.access_password_file))


def cmd_check(cfg, _):
    secret.load(cfg.storage.secret_key_file)
    lifecycle.open_database(cfg).close()
    print("配置文件和数据库正常")


def cmd_serve(cfg, _):
    import uvicorn

    from ixr.app import create_app
    secret.load(cfg.storage.secret_key_file)
    lifecycle.open_database(cfg).close()  # a readable message instead of a traceback from inside the server
    logging.getLogger("ixr").info("IXR %s 启动，监听 %s:%s", __version__, cfg.panel.listen_host, cfg.panel.listen_port)
    # One process only: scheduler, settlement and configuration lock all live in it (spec 8.1).
    uvicorn.run(create_app(cfg), host=cfg.panel.listen_host, port=cfg.panel.listen_port, workers=1, log_config=None,
                access_log=False, proxy_headers=False, server_header=False, timeout_graceful_shutdown=10)


def main(argv: list[str] | None = None) -> None:
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="ixr", description="IXR 面板")
    p.add_argument("--config", type=Path, default=config.DEFAULT_PATH, help="server.toml 的位置")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(required=True)
    c = sub.add_parser("init", help="首次安装：创建数据库和主密钥")
    c.add_argument("--public-url", help="面板公网地址")
    c.add_argument("--entry-address", help="客户端连接地址")
    c.set_defaults(run=cmd_init)
    sub.add_parser("serve", help="启动面板").set_defaults(run=cmd_serve)
    sub.add_parser("upgrade", help="升级数据库结构（先停止面板）").set_defaults(run=cmd_upgrade)
    sub.add_parser("door-password", help="生成新的临时访问密码，重启面板后生效").set_defaults(run=cmd_door_password)
    sub.add_parser("check", help="检查配置文件和数据库").set_defaults(run=cmd_check)
    args = p.parse_args(argv)
    try:
        cfg = config.load(args.config)
        logs.setup(cfg.log.level)
        args.run(cfg, args)
    except (config.ConfigError, DatabaseError, SettingError) as e:
        print(f"错误：{logs.mask(str(e))}", file=sys.stderr)
        sys.exit(1)
