#!/bin/bash
# Usage: run.sh <xray binary dir> <output dir>. Needs root (or CAP_SYS_ADMIN) for namespaces.
# Everything happens in a private network + mount + pid namespace: nothing reaches a real network.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export XRAY_DIR=$(realpath "$1") OUT=$(realpath -m "$2")
rm -rf "$OUT"; mkdir -p "$OUT"
exec unshare --mount --net --pid --fork --kill-child --mount-proc bash -euc '
  ip link set lo up
  # Any address in these ranges is answered locally, so a leak is always caught, never lost.
  for r in 11.22.0.0/16 1.1.1.1/32 8.8.8.8/32 172.20.0.0/14 10.0.0.0/8 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do
    ip route add local $r dev lo
  done
  # Kernels without IPv6 are fine: the IPv6 cases are then judged from the Xray log.
  ip -6 route add local fc00::/7 dev lo 2>/dev/null || true
  echo "nameserver 11.22.0.53" > "$OUT/resolv.conf"
  echo "127.0.0.1 localhost" > "$OUT/hosts"
  mount --bind "$OUT/resolv.conf" /etc/resolv.conf
  mount --bind "$OUT/hosts" /etc/hosts
  exec python3 "$0"
' "$here/verify.py"
