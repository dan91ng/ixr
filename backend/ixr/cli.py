"""ixr: start the panel and maintain it from the server's command line."""
import argparse
import logging
import os
import re
import sys
from pathlib import Path

from sqlalchemy import select

from ixr import __version__, audit, auth, backup, config, import_old, logs, passwords, secret, totp
from ixr.db import lifecycle
from ixr.db.engine import DatabaseError
from ixr.db.models import Admin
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


def cmd_admin_password(cfg, args):
    """Prints only the password on standard output, so that the installer can read it."""
    with lifecycle.exclusive(cfg):
        db = lifecycle.open_database(cfg)
        try:
            with db.write() as s:
                admin = s.scalar(select(Admin).order_by(Admin.id).limit(1))
                if admin and args.if_missing:
                    return
                if admin is None:
                    admin = Admin(username="admin")
                    s.add(admin)
                if args.username:
                    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", args.username):
                        raise config.ConfigError("管理员用户名需要 3 到 64 位字母、数字、下划线、点或短横线")
                    admin.username = args.username
                password = passwords.generate()
                admin.password_hash = passwords.hash_password(password)
                s.flush()
                auth.set_password(s, admin, admin.password_hash)
                audit.record(s, audit.Actor("system", "服务器命令"), "admin_password_reset", admin)
                name = admin.username
        finally:
            db.close()
    print(f"管理员用户名：{name}。密码只显示这一次：", file=sys.stderr)
    print(password)


def cmd_admin_totp_off(cfg, _):
    with lifecycle.exclusive(cfg):
        db = lifecycle.open_database(cfg)
        try:
            with db.write() as s:
                admins = s.scalars(select(Admin).where(Admin.totp_enabled)).all()
                for admin in admins:
                    totp.switch_off(s, admin)
                    audit.record(s, audit.Actor("system", "服务器命令"), "admin_totp_off", admin)
        finally:
            db.close()
    print("已停用两步验证，现在只用密码就能登录" if admins else "没有启用两步验证")


def cmd_restore_prepare(cfg, args):
    password = sys.stdin.readline().rstrip("\r\n")
    for note in backup.prepare_restore(cfg, args.file, password):
        print(note)


def cmd_restore_commit(cfg, _):
    print(backup.commit_restore(cfg) or "")


def cmd_import_old(cfg, args):
    for line in import_old.run(cfg, args.folder):
        print(line)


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
    c = sub.add_parser("admin-password", help="重置管理员密码；还没有管理员时创建一个（先停止面板）")
    c.add_argument("--username", help="同时改用这个用户名")
    c.add_argument("--if-missing", action="store_true", help="已有管理员时什么都不做")
    c.set_defaults(run=cmd_admin_password)
    sub.add_parser("admin-totp-off", help="停用管理员的两步验证（先停止面板）").set_defaults(run=cmd_admin_totp_off)
    c = sub.add_parser("restore-prepare", help="验证备份并准备好，不改动现在的数据库；密码从标准输入读取。请用 restore.sh")
    c.add_argument("file", type=Path)
    c.set_defaults(run=cmd_restore_prepare)
    c = sub.add_parser("restore-commit", help="换上准备好的数据库（先停止面板）；输出原数据库现在的位置")
    c.set_defaults(run=cmd_restore_commit)
    c = sub.add_parser("import-old", help="把旧系统的数据导入刚安装好的空系统（先停止面板）；只读取旧数据")
    c.add_argument("folder", type=Path, help="旧系统的数据目录，或它的副本")
    c.set_defaults(run=cmd_import_old)
    sub.add_parser("check", help="检查配置文件和数据库").set_defaults(run=cmd_check)
    args = p.parse_args(argv)
    try:
        cfg = config.load(args.config)
        logs.setup(cfg.log.level)
        args.run(cfg, args)
    except (config.ConfigError, DatabaseError, SettingError) as e:
        print(f"错误：{logs.mask(str(e))}", file=sys.stderr)
        sys.exit(1)
