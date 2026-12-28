# Shared by install.sh, upgrade.sh and uninstall.sh. Every path and name the new system owns is listed here and nowhere else.
APP=/opt/ixr
DATA=/var/lib/ixr
CONF=/etc/ixr
UNITS="ixr-panel.service ixr-xray.service"
UNIT_DIR=/etc/systemd/system
POLKIT=/etc/polkit-1/rules.d/50-ixr.rules
OLD_UNITS="xray.service nginx.service ixr-health-check.timer ixr-usage-stats.timer ssh.service sshd.service"

say() { printf '%s\n' "$*"; }
die() { printf '错误：%s\n' "$*" >&2; exit 1; }

# What must be the same before and after we did anything (spec 8.9). One fact per line, without anything that changes by itself.
old_system_state() {
  local u php
  php=$(systemctl list-units --type=service --all --no-legend --plain 'php*-fpm.service' 2>/dev/null | awk '{print $1}')
  for u in $OLD_UNITS $php; do
    systemctl show -p Id,LoadState,ActiveState,MainPID,NRestarts "$u" 2>/dev/null | paste -sd' '
  done
  # Listening sockets that are not ours, without process names (workers come and go) and without the short-lived
  # UDP sockets a running Xray opens for its own traffic.
  ss -lntuH | awk '{n = split($5, a, ":"); if ($1 != "udp" || a[n] < 32768) print $1, $5}' | grep -vE "[:.](${OUR_PORTS:-none})\$" | sort -u
}

# Waits until the panel answers and Xray runs. Arguments: listen address, port.
wait_for_services() {
  local host=$1 _
  case $host in 0.0.0.0) host=127.0.0.1 ;; ::) host=::1 ;; esac
  for _ in $(seq 60); do
    if "$APP/python/bin/python3.13" -I -B - "$host" "$2" <<'EOF' && systemctl is-active --quiet ixr-xray.service; then return 0; fi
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
  return 1
}

# Compares with $before; if the old system changed, stops the new one and ends with 2.
verify_old_system() {
  local after; after=$(old_system_state)
  [ "$before" != "$after" ] || { say "旧系统的状态与$1前一致"; return 0; }
  systemctl stop $UNITS
  trap - ERR INT TERM HUP
  say "旧系统的状态与$1前不一致，已停止新服务。变化如下：" >&2
  diff <(printf '%s\n' "$before") <(printf '%s\n' "$after") >&2 || true
  exit 2
}

remove_program() {
  local u
  for u in $UNITS; do
    systemctl disable --now "$u" >/dev/null 2>&1 || true
    rm -f "$UNIT_DIR/$u"
  done
  rm -f "$POLKIT"
  systemctl daemon-reload
  systemctl reset-failed $UNITS >/dev/null 2>&1 || true
  rm -rf "$APP"
}

remove_users() {
  local u
  for u in ixr ixr-xray; do
    if getent passwd "$u" >/dev/null; then userdel "$u"; fi
    if getent group "$u" >/dev/null; then groupdel "$u"; fi
  done
}
