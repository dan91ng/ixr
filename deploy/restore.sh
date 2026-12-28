#!/bin/bash
# 从备份恢复数据库：验证备份 → 停止面板 → 保存现在的数据库 → 换上备份 → 启动并检查。失败自动退回。
# 用法：/opt/ixr/restore.sh 备份文件。备份密码按提示输入；不在终端里运行时，从标准输入读取第一行。
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
self=$(readlink -f "${BASH_SOURCE[0]}")
. "$(dirname "$self")/lib.sh"
[ $# = 1 ] || die "用法：$0 备份文件"
[ "$(id -u)" = 0 ] || die "请用 root 运行"
[ -f "$APP/VERSION" ] && [ -f "$CONF/server.toml" ] || die "没有找到已安装的 IXR。换服务器时，请先用 install.sh 安装"
[ -f "$1" ] || die "找不到备份文件 $1"

panel() { runuser -u ixr -- "$APP/bin/ixr" "$@"; }
if [ -t 0 ]; then read -rsp "备份密码：" password; echo; else IFS= read -r password || true; fi
# The panel's user may not be able to read the file where it is, so it gets a copy.
file=$DATA/restore$$.tmp
as_panel() { runuser -u ixr -- sh -c "$@"; }
clean() { as_panel 'rm -f "$1" "$2"' - "$file" "$DATA/restore.db" || true; }
trap clean EXIT
as_panel 'umask 077; rm -f "$1"; cat > "$1"' - "$file" < "$1"
printf '%s\n' "$password" | panel restore-prepare "$file" || die "没有改动现在的数据库"
password=
if [ -t 0 ]; then
  read -rp "备份没有问题。现在的数据会换成备份里的，备份之后的修改和流量统计会丢失。输入 yes 继续：" answer
  [ "$answer" = yes ] || die "已取消，没有改动任何内容"
fi
read -r listen port < <("$APP/python/bin/python3.13" -I -B -c '
import sys, tomllib
p = tomllib.load(open(sys.argv[1], "rb"))["panel"]
print(p["listen_host"], p["listen_port"])' "$CONF/server.toml")

saved=
undo() {
  trap - ERR INT TERM HUP
  say "恢复没有成功，正在退回原来的数据库……" >&2
  journalctl -u ixr-panel.service -n 20 --no-pager -o cat 2>/dev/null >&2 || true
  systemctl stop ixr-panel.service || true
  if [ -n "$saved" ]; then
    as_panel 'set -e; umask 077; cp "$1" "$2.back"; rm -f "$2-wal" "$2-shm"; mv -f "$2.back" "$2"; [ ! -e "$1-wal" ] || cp "$1-wal" "$2-wal"' - "$saved" "$DATA/ixr.db" || true
  fi
  systemctl start ixr-panel.service || true
  if wait_for_services "$listen" "$port"; then say "已退回原来的数据库" >&2; else say "服务没有正常工作，请检查 journalctl -u ixr-panel" >&2; fi
  exit 1
}
trap undo ERR INT TERM HUP
systemctl stop ixr-panel.service
saved=$(panel restore-commit)
systemctl start ixr-panel.service
wait_for_services "$listen" "$port" || undo
trap - ERR INT TERM HUP
say "恢复完成。${saved:+原来的数据库保存在 $saved}"
