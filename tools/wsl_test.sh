#!/bin/bash
# Copy the working tree into WSL and run all tests there, each file as its own process at the same time.
# Run as root in WSL: bash tools/wsl_test.sh [--install] [tests/test_x.py ...]
#   --install  also build the package and run tools/install_test.sh
# Expects: user "dev" with a virtualenv in ~/venv, Xray 26.11.9 in /opt/xray-dev (see README).
# The files that go into the package are kept in /opt/ixr-build.
set -u
src=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); dst=/home/dev/ixr-next
install=0; [ "${1:-}" != --install ] || { install=1; shift; }
if [ "$src" != $dst ]; then
  rsync -a --delete --chmod=D755,F644 --exclude .git --exclude .venv --exclude __pycache__ --exclude '*.egg-info' \
    --exclude .pytest_cache --exclude .ruff_cache --exclude docs/deploy.local.md "$src/" $dst/ || exit 1
  chown -R dev:dev $dst
fi
cd $dst || exit 1
# Random ports of the tests must not fall into the range for probe ports, which the installation test needs free.
sysctl -qw net.ipv4.ip_local_port_range='33100 60999'
logs=$(mktemp -d); chmod 755 "$logs"
files=("$@"); [ $# -gt 0 ] || files=(tests/test_*.py)
names=(); pids=(); bad=0
start() { local name=$1; shift; "$@" >"$logs/$name" 2>&1 & pids+=($!); names+=("$name"); }
for f in "${files[@]}"; do
  n=$(basename "$f" .py); x=""; case $n in test_e2e) x="-n 5" ;; test_apply) x="-n 4" ;; esac
  start "$n" su dev -c "XRAY_DIR=/opt/xray-dev ~/venv/bin/python -m pytest $x -q -p no:cacheprovider -c backend/pyproject.toml --rootdir . $f"
done
start ruff su dev -c "~/venv/bin/ruff check -q --no-cache backend tests tools"
if [ $install = 1 ]; then
  start install bash -c "bash tools/build_release.sh /opt/ixr-build /opt/ixr-dist &&
    XRAY_DIR=/opt/xray-dev bash tools/install_test.sh \$(ls -t /opt/ixr-dist/ixr-*.tar.gz | head -1) /home/dev/venv/bin/python \$(ls -t /opt/ixr-dist/ixr-*.tar.gz | sed -n 2p)"
fi
for i in "${!pids[@]}"; do
  log=$logs/${names[$i]}
  if wait "${pids[$i]}"; then
    [ "${names[$i]}" = install ] && echo "OK   install: $(grep -c ^PASS "$log") passed" && grep ^INFO "$log" || echo "OK   ${names[$i]}: $(grep -E ' passed' "$log" | tail -1)"
  else
    bad=1; echo "FAIL ${names[$i]}"; tail -70 "$log"
  fi
done
echo "total ${SECONDS}s"; rm -rf "$logs"; exit $bad
