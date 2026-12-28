# Shared by install.sh and uninstall.sh. Every path and name the new system owns is listed here and nowhere else.
APP=/opt/ixr
DATA=/var/lib/ixr
CONF=/etc/ixr
UNITS="ixr-panel.service ixr-xray.service"
UNIT_DIR=/etc/systemd/system
POLKIT=/etc/polkit-1/rules.d/50-ixr.rules
OLD_UNITS="xray.service nginx.service ixr-health-check.timer ixr-usage-stats.timer ssh.service"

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
