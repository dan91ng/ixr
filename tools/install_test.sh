#!/bin/bash
# Installs and removes the real package next to a pretend old system. Usage: install_test.sh <ixr-....tar.gz> <python with the dev packages>
# Only for a disposable WSL machine: it creates and deletes /opt/ixr, /etc/ixr, /var/lib/ixr and an xray.service.
set -uo pipefail
grep -qi microsoft /proc/version || { echo "only for WSL" >&2; exit 1; }
[ "$(id -u)" = 0 ] || exit 1
for p in /opt/ixr-manager /opt/ixr /etc/ixr /var/lib/ixr /etc/systemd/system/xray.service; do
  [ ! -e $p ] || { echo "$p exists, refusing" >&2; exit 1; }
done
here=$(cd "$(dirname "$0")" && pwd); python=$2
work=$(mktemp -d); tar -xzf "$1" -C "$work"; pkg=$(echo "$work"/ixr-*)
bad=0
check() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; bad=1; fi; }
is() { local name=$1; shift; "$@" >/dev/null 2>&1; check "$name" $?; }
not() { local name=$1; shift; if "$@" >/dev/null 2>&1; then check "$name" 1; else check "$name" 0; fi; }
# Everything the new system could touch, names and contents.
snapshot() {
  { find /opt /etc/systemd/system /etc/polkit-1 /etc/ixr /var/lib/ixr -printf '%p %m %u %g %s\n' 2>/dev/null
    find /etc/ixr /var/lib/ixr /etc/systemd/system -type f -exec sha256sum {} + 2>/dev/null
    grep -vE '^$' /etc/passwd /etc/group; } | sort
}
old_pid() { systemctl show -p MainPID,NRestarts xray.service | paste -sd' '; }
refuses() {  # name, expected words, command...
  local name=$1 words=$2 s; shift 2; s=$(snapshot)
  local out; out=$("$@" 2>&1 </dev/null); local rc=$?
  if [ $rc != 0 ] && [[ $out == *$words* ]] && [ "$s" = "$(snapshot)" ]; then check "$name" 0; else check "$name" 1; echo "rc=$rc $out"; diff <(echo "$s") <(snapshot) | head; fi
}
cleanup() {
  [ ! -e /opt/ixr/uninstall.sh ] || /opt/ixr/uninstall.sh --purge >/dev/null
  systemctl disable --now xray.service >/dev/null 2>&1
  rm -rf /etc/systemd/system/xray.service /opt/ixr-manager "$work"; systemctl daemon-reload
}
trap cleanup EXIT

mkdir -p /opt/ixr-manager
cat > /etc/systemd/system/xray.service <<'EOF'
[Service]
ExecStart=/usr/bin/python3 -m http.server 13199 --directory /opt/ixr-manager
EOF
systemctl daemon-reload; systemctl start xray.service; sleep 0.5
old=$(old_pid); fresh=$(snapshot)
inst=("$pkg/install.sh" --coexist --public-url https://panel.example.com)

refuses "旧系统存在、没有 --coexist：拒绝且无改动" "--coexist" "$pkg/install.sh"
refuses "端口被占用：拒绝且无改动" "13199" "${inst[@]}" --port 13199
cp -r "$pkg" "$work/tampered"; echo >> "$work/tampered/app/bin/ixr"
refuses "安装包被改动：拒绝且无改动" "安装包" "$work/tampered/install.sh" --coexist

# A package whose Xray cannot start: everything has to be undone.
cp -r "$pkg" "$work/broken"; printf '#!/bin/sh\nexit 1\n' > "$work/broken/app/bin/xray"
(cd "$work/broken" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
refuses "中途失败：自动撤销，恢复原样" "已撤销" "$work/broken/install.sh" --coexist

out=$("${inst[@]}" 2>&1 </dev/null); rc=$?; check "共存安装" $rc; [ $rc = 0 ] || { echo "$out"; exit 1; }; echo "$out" | sed 's/）：.*/）：<hidden>/'
password=${out##*：}
is "两个服务都在运行" systemctl is-active ixr-panel.service ixr-xray.service
is "开机自启" systemctl is-enabled ixr-panel.service ixr-xray.service
for u in panel xray; do
  who=$(ps -o user= -p "$(systemctl show -p MainPID --value ixr-$u.service)")
  [ "$who" != root ] && [ -n "$who" ]; check "ixr-$u 不是 root（$who）" $?
done
is "ixr 能重启自己的 Xray" runuser -u ixr -- systemctl --no-ask-password restart ixr-xray.service
for c in "restart xray.service" "stop ixr-panel.service" "daemon-reload" "disable ixr-xray.service"; do
  not "ixr 不能执行 systemctl $c" runuser -u ixr -- systemctl --no-ask-password $c
done
not "Xray 用户读不到主密钥" runuser -u ixr-xray -- cat /etc/ixr/secret.key
not "Xray 用户读不到数据库" runuser -u ixr-xray -- cat /var/lib/ixr/ixr.db
not "其他用户读不到 Xray 配置" runuser -u nobody -- cat /etc/ixr/xray/config.json
refuses "没有安装过的机器不能升级" "请用 root" runuser -u nobody -- "$pkg/upgrade.sh"
is "Xray 用户能读到配置" runuser -u ixr-xray -- cat /etc/ixr/xray/config.json
"$python" "$here/installed_check.py" "$password"; check "经后台添加、订阅、真实连接" $?
for u in panel xray; do
  echo "INFO ixr-$u 内存：$(( $(systemctl show -p MemoryCurrent --value ixr-$u.service) / 1048576 )) MB，峰值 $(( $(systemctl show -p MemoryPeak --value ixr-$u.service) / 1048576 )) MB"
done

# Upgrades: a good one leaves Xray and its connections alone; a bad one, and one cut off half-way, end where they began.
again() { rm -rf "$work/next"; cp -r "$pkg" "$work/next"; echo "$1" > "$work/next/app/VERSION"; }
seal() { (cd "$work/next" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS); }
xray_pid() { systemctl show -p MainPID --value ixr-xray.service; }
content() { runuser -u ixr -- /usr/bin/python3 -c 'import sqlite3; c = sqlite3.connect("/var/lib/ixr/ixr.db"); print([c.execute(f"select * from {t} order by 1").fetchall() for t in ("nodes", "ports", "users", "grants", "settings", "config_revisions")])' | sha256sum; }
ids=$(id -u ixr ixr-xray 2>/dev/null; id -u ixr-xray); was=$(xray_pid); data=$(content)
again 9.9.1; seal; "$work/next/upgrade.sh" >"$work/up" 2>&1 </dev/null; check "升级" $?; tail -3 "$work/up"
[ "$(cat /opt/ixr/VERSION)" = 9.9.1 ] && [ "$(xray_pid)" = "$was" ] && [ "$(content)" = "$data" ] && [ ! -e /opt/ixr.old ]; check "升级后数据不变、Xray 没有重启" $?
[ "$(stat -c '%U %a' /var/lib/ixr/backups/before-upgrade-*.db)" = "ixr 600" ]; check "升级前备份了数据库，只有 ixr 能读" $?
again 9.9.2; printf '#!/bin/sh\necho broken >&2; exit 1\n' > "$work/next/app/bin/ixr"; seal
"$work/next/upgrade.sh" >"$work/up" 2>&1 </dev/null; [ $? = 1 ] && grep -q 已退回 "$work/up"; check "坏的新版本：升级失败并自动退回" $?
[ "$(cat /opt/ixr/VERSION)" = 9.9.1 ] && [ "$(content)" = "$data" ] && [ ! -e /opt/ixr.old ] && systemctl is-active --quiet ixr-panel ixr-xray; check "退回后仍是原来的版本和数据" $?
again 9.9.3; sed -i 's|^wait_for_services .*|kill -KILL $$|' "$work/next/upgrade.sh"; seal
"$work/next/upgrade.sh" >/dev/null 2>&1 </dev/null; [ -e /opt/ixr.old ]; check "（模拟升级到一半断电）" $?
again 9.9.4; seal; "$work/next/upgrade.sh" >"$work/up" 2>&1 </dev/null; rc=$?; [ $rc = 0 ] && grep -q 上次升级没有完成 "$work/up" && [ "$(cat /opt/ixr/VERSION)" = 9.9.4 ] && [ "$(content)" = "$data" ]; check "断电后再次升级：先退回再升级" $?; [ $rc = 0 ] || cat "$work/up"
cp -r "$pkg" "$work/tampered2"; echo >> "$work/tampered2/app/VERSION"
"$work/tampered2/upgrade.sh" >"$work/up" 2>&1 </dev/null; [ $? = 1 ] && [ "$(cat /opt/ixr/VERSION)" = 9.9.4 ]; check "安装包被改动：拒绝升级" $?

logs=$(journalctl -u ixr-panel.service -u ixr-xray.service --since -10min -o cat)
if grep -qE "$password|Traceback|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-" <<<"$logs"; then check "日志没有密码、UUID 和异常" 1; grep -E "Traceback|Error" <<<"$logs" | head; else check "日志没有密码、UUID 和异常" 0; fi

systemctl stop ixr-panel.service  # keeps the files still while they are compared
refuses "已有数据时再次安装：中止且无改动" "已有数据库" "${inst[@]}"
systemctl start ixr-panel.service
[ "$old" = "$(old_pid)" ]; check "旧系统进程号和重启次数不变（$old）" $?

/opt/ixr/uninstall.sh >/dev/null; check "卸载" $?
[ -s /var/lib/ixr/ixr.db ] && [ -s /etc/ixr/secret.key ] && [ ! -e /opt/ixr ]; check "默认保留数据库和主密钥" $?
refuses "卸载后数据还在：再次安装会中止" "已有数据库" "${inst[@]}"
"$pkg/uninstall.sh" --purge >/dev/null; check "连数据一起卸载" $?
if [ "$fresh" = "$(snapshot)" ]; then check "卸载后没有任何残留" 0; else check "卸载后没有任何残留" 1; diff <(echo "$fresh") <(snapshot); fi
# The way it goes on the first real deployment: find out who the proxy is, then let only the proxy in.
"$pkg/install.sh" --coexist --listen 0.0.0.0 --discover-proxy >/dev/null 2>&1 </dev/null; check "识别代理模式安装" $?
me=$(ip -4 -o addr show eth0 | awk '{split($4, a, "/"); print a[1]}')
code() { curl -s -o /dev/null -w '%{http_code}' "http://$1:13198/admin"; }
[ "$(code "$me")$(code 127.0.0.1)" = 403403 ]; check "识别代理模式拒绝所有请求" $?
journalctl -u ixr-panel.service --since -1min -o cat | grep -q "收到来自 $me 的连接"; check "日志里能看到来源 IP" $?
sed -i "s|^trusted_proxies = .*|trusted_proxies = [\"$me\"]|; s|^discover_proxy = .*|discover_proxy = false|" /etc/ixr/server.toml
systemctl restart ixr-panel.service; for _ in $(seq 40); do [ "$(code "$me")" != 000 ] && break; sleep 0.25; done
[ "$(code "$me")$(code 127.0.0.1)" = 401403 ]; check "写入代理 IP 后只有它能访问" $?
"$pkg/uninstall.sh" --purge >/dev/null
[ "$old" = "$(old_pid)" ] && curl -fs -o /dev/null http://127.0.0.1:13199/; check "旧系统仍然正常" $?
exit $bad
