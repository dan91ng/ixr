#!/bin/bash
# 升级 IXR：检查 → 备份数据库 → 替换程序 → 升级数据库结构 → 启动检查。任何一步失败都自动退回原来的版本。
# 用法：在新版安装包的目录里执行 ./upgrade.sh。配置文件不变。除非 Xray 程序本身有变化，否则不重启 Xray。
set -Eeuo pipefail
umask 022
export LC_ALL=C.UTF-8
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/lib.sh"
OLD=$APP.old

# ---------- checks ----------
[ $# = 0 ] || die "不认识的参数 $1"
[ "$(id -u)" = 0 ] || die "请用 root 运行"
(cd "$here" && sha256sum --quiet --strict -c SHA256SUMS) || die "安装包不完整或被改动过"
[ -f "$DATA/ixr.db" ] && [ -f "$CONF/server.toml" ] && { [ -f "$APP/VERSION" ] || [ -f "$OLD/VERSION" ]; } \
  || die "没有找到已安装的 IXR，请用 install.sh 安装"
python=$here/app/python/bin/python3.13
"$python" -I -B -c 'import sqlite3, ssl' || die "安装包自带的 Python 在这台机器上无法运行"
free_mb=$(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo)
for u in $UNITS; do  # what our own services use now is there for their successors
  used=$(systemctl show -p MemoryCurrent --value "$u")
  [[ ! $used =~ ^[0-9]{1,12}$ ]] || free_mb=$((free_mb + used / 1048576))
done
[ "$free_mb" -ge 350 ] || die "可用内存只有 ${free_mb} MB，低于 350 MB，没有改动任何内容"
need_kb=$(( $(du -sk "$here/app" "$DATA/ixr.db" | awk '{n += $1} END {print n}') * 2 ))
[ "$(df -Pk "$APP" "$DATA" 2>/dev/null | awk 'NR > 1 {print $4}' | sort -n | head -1)" -ge "$need_kb" ] || die "磁盘空间不够，没有改动任何内容"

# Listen address, port, and all ports that belong to us.
read -r listen port OUR_PORTS < <("$python" -I -B - "$CONF" <<'EOF'
import json, pathlib, sys, tomllib
conf = pathlib.Path(sys.argv[1])
c = tomllib.loads((conf / "server.toml").read_text())
ports = {c["panel"]["listen_port"], int(c["xray"]["api"].rpartition(":")[2])}
try:
    ports |= {i["port"] for i in json.loads((conf / "xray/config.json").read_text())["inbounds"]}
except (OSError, ValueError, KeyError):
    pass
print(c["panel"]["listen_host"], c["panel"]["listen_port"], "|".join(map(str, sorted(ports))))
EOF
)
old=0
if [ -e /opt/ixr-manager ] || systemctl cat xray.service >/dev/null 2>&1; then old=1; fi
[ $old = 0 ] || before=$(old_system_state)

# ---------- going back ----------
# $OLD holds everything needed for it: the program, the unit files, and the name of the database copy.
go_back() {
  systemctl stop ixr-panel.service || true
  local copy; copy=$(cat "$OLD/.upgrade/database" 2>/dev/null || true)
  if [ -n "$copy" ] && [ -f "$copy" ]; then
    # Kept for the case that something was changed in the meantime.
    if ! cmp -s "$copy" "$DATA/ixr.db"; then mv "$DATA/ixr.db" "$DATA/backups/replaced-$(date -u +%Y%m%dT%H%M%SZ).db"; fi
    rm -f "$DATA/ixr.db-wal" "$DATA/ixr.db-shm"
    install -m 600 -o ixr -g ixr "$copy" "$DATA/ixr.db.back"
    mv -f "$DATA/ixr.db.back" "$DATA/ixr.db"
  fi
  if [ -f "$OLD/.upgrade/ready" ]; then
    install -m 644 "$OLD"/.upgrade/*.service "$UNIT_DIR/"
    install -m 644 "$OLD/.upgrade/50-ixr.rules" "$POLKIT"
  fi
  local restart=0
  if [ -e "$APP" ]; then
    cmp -s "$APP/bin/xray" "$OLD/bin/xray" || restart=1
    rm -rf "$APP"
  fi
  mv "$OLD" "$APP"
  rm -rf "$APP/.upgrade" "$APP.new"
  systemctl daemon-reload
  [ $restart = 0 ] || systemctl restart ixr-xray.service || true
  systemctl start ixr-panel.service
}
undo() {
  trap - ERR INT TERM HUP
  say "升级没有成功，正在退回原来的版本……" >&2
  journalctl -u ixr-panel.service -n 20 --no-pager -o cat 2>/dev/null >&2 || true
  if [ -e "$OLD" ]; then go_back; else rm -rf "$APP.new" "$APP/.upgrade"; systemctl start ixr-panel.service; fi
  if wait_for_services "$listen" "$port"; then say "已退回版本 $(cat "$APP/VERSION")" >&2; else say "已退回，但服务没有正常工作，请检查" >&2; fi
  [ $old = 0 ] || verify_old_system 升级 >&2
  exit 1
}

if [ -e "$OLD" ] && [ -f "$APP/VERSION" ] && systemctl is-active --quiet ixr-panel.service && wait_for_services "$listen" "$port"; then
  # Only the clean-up was missing. Going back now would throw away what has been changed since.
  say "上次升级已经完成，只是没有清理"
  rm -rf "$OLD"
elif [ -e "$OLD" ]; then
  say "上次升级没有完成，先退回原来的版本"
  go_back
  wait_for_services "$listen" "$port" || die "退回原来的版本后服务没有正常工作，请检查 journalctl -u ixr-panel"
fi
from=$(cat "$APP/VERSION") to=$(cat "$here/app/VERSION")

# ---------- changes start here ----------
trap undo ERR INT TERM HUP
rm -rf "$APP.new"
install -d -m 755 "$APP.new"
cp -r --no-preserve=ownership,timestamps "$here/app/." "$APP.new/"
cp "$here/lib.sh" "$here/uninstall.sh" "$here/restore.sh" "$APP.new/"
chown -R root:root "$APP.new"
chmod -R u=rwX,go=rX "$APP.new"

systemctl stop ixr-panel.service
# As the panel's user: the directory is its own, and it could have put a link there.
copy=$DATA/backups/before-upgrade-$(date -u +%Y%m%dT%H%M%SZ).db
runuser -u ixr -- "$APP.new/python/bin/python3.13" -I -B - "$DATA/ixr.db" "$copy" <<'EOF'
import os, pathlib, sqlite3, sys
os.umask(0o077)
source, target = sys.argv[1:]
pathlib.Path(target).parent.mkdir(mode=0o700, exist_ok=True)
a, b = sqlite3.connect(source), sqlite3.connect(target)
a.backup(b)
assert b.execute("PRAGMA quick_check").fetchone()[0] == "ok"
b.close()
a.close()
EOF
install -d -m 700 "$APP/.upgrade"
cp "$UNIT_DIR/ixr-panel.service" "$UNIT_DIR/ixr-xray.service" "$POLKIT" "$APP/.upgrade/"
printf '%s\n' "$copy" > "$APP/.upgrade/database"
touch "$APP/.upgrade/ready"
sync -f "$APP"

mv "$APP" "$OLD"
mv "$APP.new" "$APP"
install -m 644 "$here/ixr-panel.service" "$here/ixr-xray.service" "$UNIT_DIR/"
install -m 644 "$here/50-ixr.rules" "$POLKIT"
systemctl daemon-reload
runuser -u ixr -- "$APP/bin/ixr" upgrade
password=$(runuser -u ixr -- "$APP/bin/ixr" admin-password --if-missing 2>/dev/null)  # versions before 1.0.0.dev3 had no administrator
for f in bin/xray bin/geoip.dat bin/geosite.dat; do
  cmp -s "$OLD/$f" "$APP/$f" || { say "Xray 程序有更新，重启 ixr-xray"; systemctl restart ixr-xray.service; break; }
done
systemctl start ixr-panel.service
wait_for_services "$listen" "$port" || { say "新版本没有在 30 秒内正常工作" >&2; undo; }
trap - ERR INT TERM HUP
rm -rf "$OLD"
# The temporary password for the whole site is gone since 1.0.0.dev3. Not earlier, because the old version needs it.
sed -i '/^# 临时访问密码/d; /^access_password_file = /d' "$CONF/server.toml"
rm -f "$CONF/access-password"
# Keep the copies of the last three upgrades.
ls -1t "$DATA"/backups/before-upgrade-*.db | tail -n +4 | xargs -r rm -f
[ $old = 0 ] || verify_old_system 升级
say "升级完成：$from → $to。升级前的数据库备份在 $copy"
[ -z "$password" ] || say "已创建管理员 admin，密码（只显示这一次，登录后可以修改）：$password"
