#!/bin/bash
# 全新安装 IXR。先完成全部检查再动手；中途失败会撤销本次所做的一切。
# 用法：install.sh [--coexist] [--public-url URL] [--entry-address 地址]
#                  [--listen 地址] [--port 端口] [--trusted-proxy IP或网段]... [--discover-proxy]
# 前几项也可以用环境变量 IXR_PUBLIC_URL、IXR_ENTRY_ADDRESS 给出。
set -Eeuo pipefail
umask 022
export LC_ALL=C.UTF-8
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/lib.sh"

coexist=0 discover=false listen=127.0.0.1 port=13198 api_port=10086 proxies=()
public_url=${IXR_PUBLIC_URL:-} entry=${IXR_ENTRY_ADDRESS:-}
while [ $# -gt 0 ]; do
  case $1 in
    --coexist) coexist=1 ;;
    --discover-proxy) discover=true ;;
    --public-url|--entry-address|--listen|--port|--trusted-proxy)
      [ $# -ge 2 ] || die "$1 后面缺少内容"
      case $1 in
        --public-url) public_url=$2 ;; --entry-address) entry=$2 ;; --listen) listen=$2 ;; --port) port=$2 ;;
        --trusted-proxy) proxies+=("$2") ;;
      esac
      shift ;;
    *) die "不认识的参数 $1" ;;
  esac
  shift
done
if [ -t 0 ]; then
  [ -n "$public_url" ] || read -rp "面板公网地址（例如 https://panel.example.com，可留空）：" public_url
  [ -n "$entry" ] || read -rp "客户端连接地址（IP 或域名，可留空）：" entry
fi

# ---------- checks: nothing is changed up to the line "changes start here" ----------
[ "$(id -u)" = 0 ] || die "请用 root 运行"
. /etc/os-release
[ "${ID:-}" = debian ] && { [ "${VERSION_ID:-}" = 12 ] || [ "${VERSION_ID:-}" = 13 ]; } || die "只支持 Debian 12 和 13"
[ "$(uname -m)" = x86_64 ] || die "只支持 amd64"
[ -d /run/systemd/system ] || die "需要 systemd"
/usr/bin/python3 -c 'import sys, sqlite3, ssl; sys.exit(sys.version_info[:2] != (3, 13))' 2>/dev/null \
  || die "需要系统自带的 Python 3.13（Debian 13 默认就是）"
missing=()
for need in ss:iproute2 paste:coreutils pkaction:polkitd useradd:passwd; do
  command -v "${need%%:*}" >/dev/null || missing+=("${need##*:}")
done
[ ${#missing[@]} = 0 ] || die "缺少系统软件包：${missing[*]}。请先自行安装，本脚本不会代为安装"
[[ $port =~ ^[0-9]+$ ]] || die "端口必须是数字"

(cd "$here" && sha256sum --quiet --strict -c SHA256SUMS) || die "安装包不完整或被改动过"

[ ! -e "$DATA/ixr.db" ] || die "发现已有数据库 $DATA/ixr.db。为避免覆盖数据，安装已中止，没有改动任何内容。升级请用升级脚本"
for p in "$APP" "$DATA" "$CONF" "$POLKIT" "$UNIT_DIR/ixr-panel.service" "$UNIT_DIR/ixr-xray.service"; do
  if [ -d "$p" ]; then
    [ -z "$(ls -A "$p")" ] || die "$p 已存在且不是空的，没有改动任何内容"
  elif [ -e "$p" ]; then
    die "$p 已存在，没有改动任何内容"
  fi
done
for u in ixr ixr-xray; do
  if getent passwd "$u" >/dev/null || getent group "$u" >/dev/null; then die "系统里已经有名为 $u 的用户或组，没有改动任何内容"; fi
done

old=0
if [ -e /opt/ixr-manager ] || systemctl cat xray.service >/dev/null 2>&1; then old=1; fi
[ $old = 0 ] || [ $coexist = 1 ] || die "这台机器上有旧系统在运行。确认要共存安装时，请加上 --coexist"

busy=$(ss -lntuH | awk '{n = split($5, a, ":"); print a[n]}' | sort -un)
for p in "$port" "$api_port"; do
  ! grep -qx "$p" <<<"$busy" || die "端口 $p 已被占用，没有改动任何内容"
done
# Probe ports are TCP. UDP is left out: a running Xray opens short-lived UDP sockets that may fall into this range.
taken=$(ss -lntH | awk '{n = split($4, a, ":"); if (a[n] >= 32200 && a[n] <= 32999) print a[n]}' | sort -un | paste -sd' ')
[ -z "$taken" ] || die "探测端口范围 32200–32999 里有端口已被占用：$taken"
free_mb=$(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo)
[ "$free_mb" -ge 350 ] || die "可用内存只有 ${free_mb} MB，低于 350 MB，没有改动任何内容"

toml_list=$(printf '"%s", ' "${proxies[@]:-}"); toml_list=${toml_list%, }; [ ${#proxies[@]} -gt 0 ] || toml_list=
for v in "$public_url" "$entry" "$listen" "${proxies[@]:-}"; do
  [[ $v != *[\"\\[:cntrl:]]* ]] || die "参数里有不允许的字符"
done
OUR_PORTS="$port|$api_port"
[ $old = 0 ] || before=$(old_system_state)

# ---------- changes start here ----------
undo() {
  trap - ERR INT TERM HUP
  say "安装没有成功，正在撤销……" >&2
  journalctl -u ixr-panel.service -u ixr-xray.service -n 20 --no-pager -o cat 2>/dev/null >&2 || true
  remove_program
  rm -rf "$DATA" "$CONF"
  remove_users
  say "已撤销，系统回到安装前的状态" >&2
  exit 1
}
trap undo ERR INT TERM HUP

useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ixr
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ixr-xray
install -d -m 755 "$APP"
cp -r --no-preserve=ownership,timestamps "$here/app/." "$APP/"
cp "$here/lib.sh" "$here/uninstall.sh" "$APP/"
chown -R root:root "$APP"
chmod -R u=rwX,go=rX "$APP"

# Xray's user may pass through /etc/ixr, but reads only the generated configuration.
install -d -m 751 -o root -g ixr "$CONF"
install -d -m 2750 -o ixr -g ixr-xray "$CONF/xray"
install -d -m 700 -o ixr -g ixr "$DATA"
cat > "$CONF/server.toml" <<EOF
# IXR 启动参数。修改后执行 systemctl restart ixr-panel

[panel]
listen_host = "$listen"
listen_port = $port
# 前面那层代理的 IP 或网段。监听非本机地址时必填
trusted_proxies = [$toml_list]
# 还不知道代理 IP 时用：拒绝所有请求，只记录连接来源
discover_proxy = $discover
# 临时访问密码，正式登录功能完成后去掉
access_password_file = "$CONF/access-password"

[storage]
data_dir = "$DATA"
backup_dir = "$DATA/backups"
secret_key_file = "$CONF/secret.key"

[log]
level = "info"

[xray]
binary = "$APP/bin/xray"
config = "$CONF/xray/config.json"
service = "ixr-xray.service"
api = "127.0.0.1:$api_port"
EOF
chown root:ixr "$CONF/server.toml"
chmod 640 "$CONF/server.toml"
password=$("$APP/bin/ixr" door-password)
args=()
[ -z "$public_url" ] || args+=(--public-url "$public_url")
[ -z "$entry" ] || args+=(--entry-address "$entry")
# Creates the key as root, because the panel's user cannot write to /etc/ixr; both files are handed over right after.
"$APP/bin/ixr" init "${args[@]}"
chown -R ixr:ixr "$DATA" "$CONF/secret.key" "$CONF/access-password"

install -m 644 "$here/ixr-panel.service" "$here/ixr-xray.service" "$UNIT_DIR/"
install -D -m 644 "$here/50-ixr.rules" "$POLKIT"
systemctl daemon-reload
systemctl enable --quiet $UNITS
systemctl start ixr-panel.service

ok=0
probe_host=$listen; case $listen in 0.0.0.0) probe_host=127.0.0.1 ;; ::) probe_host=::1 ;; esac
for _ in $(seq 60); do
  if /usr/bin/python3 - "$probe_host" "$port" <<'EOF' && systemctl is-active --quiet ixr-xray.service; then ok=1; break; fi
import http.client, sys
c = http.client.HTTPConnection(sys.argv[1], int(sys.argv[2]), timeout=3)
try:
    c.request("GET", "/api/health")
    # 401: asks for the password. 403: accepts only the proxy. Both mean the panel is up.
    sys.exit(c.getresponse().status not in (200, 401, 403))
except OSError:
    sys.exit(1)
EOF
  sleep 0.5
done
[ $ok = 1 ] || { say "新服务没有在 30 秒内正常工作" >&2; undo; }

if [ $old = 1 ]; then
  after=$(old_system_state)
  if [ "$before" != "$after" ]; then
    systemctl stop $UNITS
    trap - ERR
    say "旧系统的状态与安装前不一致，已停止新服务。变化如下：" >&2
    diff <(printf '%s\n' "$before") <(printf '%s\n' "$after") >&2 || true
    exit 2
  fi
  say "旧系统的状态与安装前一致"
fi
trap - ERR INT TERM HUP
say "安装完成。面板监听 $listen:$port"
say "访问密码（只显示这一次）：$password"
