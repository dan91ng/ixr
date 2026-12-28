#!/bin/bash
# 卸载 IXR。只删除新系统自己的服务、目录和用户，默认保留数据库和主密钥；加 --purge 连数据一起删除。
set -euo pipefail
export LC_ALL=C.UTF-8
self=$(readlink -f "${BASH_SOURCE[0]}")
. "$(dirname "$self")/lib.sh"
purge=0
case ${1:-} in "") ;; --purge) purge=1 ;; *) die "不认识的参数 $1" ;; esac
[ "$(id -u)" = 0 ] || die "请用 root 运行"
[ -e "$APP/VERSION" ] || [ -e "$DATA/ixr.db" ] || [ -e "$CONF/server.toml" ] || die "没有找到已安装的 IXR"

# The script may be the installed copy, which is about to be deleted; bash must have read all of it by then.
main() {
  remove_program
  if [ $purge = 1 ]; then
    rm -rf "$DATA" "$CONF"
  else
    rm -rf "$CONF/xray" "$CONF/access-password"
    # The users disappear, and their numbers may be given to someone else one day.
    chown -R root:root "$DATA" "$CONF"
  fi
  remove_users
  if [ $purge = 1 ]; then
    say "已卸载，数据也已删除"
  else
    say "已卸载。数据库保留在 $DATA，配置和主密钥保留在 $CONF"
  fi
  exit 0
}
main
