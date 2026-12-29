#!/bin/bash
# Copy the working tree into WSL and run all tests there, many files at the same time.
# Run as root in WSL: bash tools/wsl_test.sh [--install] [tests/test_x.py ...]
#   --install  also build the package and run tools/install_test.sh
# Expects: user "dev" with a virtualenv in ~/venv, Xray 26.11.9, Chromium and nginx (see README).
# The files that go into the package are kept in /opt/ixr-build.
set -u
src=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); dst=/home/dev/ixr-next
install=0; [ "${1:-}" != --install ] || { install=1; shift; }
if [ "$src" != $dst ]; then
  rsync -a --delete --chmod=D755,F644 --exclude .git --exclude .venv --exclude __pycache__ --exclude '*.egg-info' \
    --exclude .pytest_cache --exclude .ruff_cache --exclude '*.local.md' \
    --exclude node_modules --exclude /backend/ixr/web --exclude /frontend/.stamp "$src/" $dst/ || exit 1
  chown -R dev:dev $dst
fi
cd $dst || exit 1
# Random ports of the tests must not fall into the range for probe ports, which the installation test needs free.
sysctl -qw net.ipv4.ip_local_port_range='33100 60999'
logs=$(mktemp -d); chmod 755 "$logs"
# The pages, built only when something changed. The tests look at the result, so this comes first.
su dev -c 'cd frontend && want=$(find . -path ./node_modules -prune -o -type f ! -name .stamp -print0 | sort -z | xargs -0 sha256sum | sha256sum)
  if [ "$(cat .stamp 2>/dev/null)" != "$want" ] || [ ! -f ../backend/ixr/web/admin.html ]; then
    { cmp -s package-lock.json node_modules/.lock || { npm ci --ignore-scripts --no-audit --no-fund && cp package-lock.json node_modules/.lock; }; } &&
    npx vite build --logLevel warn && echo "$want" > .stamp
  fi' >"$logs/build" 2>&1 || { echo "FAIL frontend build"; tail -40 "$logs/build"; exit 1; }
files=("$@"); [ $# -gt 0 ] || files=(tests/test_*.py)
names=(); pids=(); bad=0; shown=0
start() { local name=$1; shift; "$@" >"$logs/$name" 2>&1 & pids+=($!); names+=("$name"); }
report() {  # waits for everything started so far
  for ((; shown < ${#pids[@]}; shown++)); do
    log=$logs/${names[$shown]}
    if wait "${pids[$shown]}"; then
      [ "${names[$shown]}" = install ] && echo "OK   install: $(grep -c ^PASS "$log") passed" && grep ^INFO "$log" || echo "OK   ${names[$shown]}: $(grep -E ' passed' "$log" | tail -1)"
    else
      bad=1; echo "FAIL ${names[$shown]}"; tail -70 "$log"
    fi
  done
}
# In three steps, or the many Xrays and browsers keep each other waiting until something times out:
# most tests; then the pages, the memory and the import, whose checks all start a real Xray; then the package.
early=(); late=()
for f in "${files[@]}"; do case $f in *test_pages.py|*test_memory.py|*test_import_old.py) late+=("$f") ;; *) early+=("$f") ;; esac; done
run() {
 for f in "$@"; do
  n=$(basename "$f" .py); x=""; case $n in test_e2e) x="-n 5" ;; test_apply) x="-n 4" ;; test_app|test_auth|test_system) x="-n 3" ;; test_pages) x="-n 2" ;; esac
  start "$n" su dev -c "XRAY_DIR=/opt/xray-dev ~/venv/bin/python -m pytest $x -q -p no:cacheprovider -c backend/pyproject.toml --rootdir . $f"
 done
}
run ${early[@]+"${early[@]}"}
start vue-tsc su dev -c "cd frontend && npx vue-tsc --noEmit && echo passed: ' passed'"
start ruff su dev -c "~/venv/bin/ruff check -q --no-cache backend tests tools"
report
run ${late[@]+"${late[@]}"}
report
if [ $install = 1 ]; then
  start install bash -c "bash tools/build_release.sh /opt/ixr-build /opt/ixr-dist &&
    XRAY_DIR=/opt/xray-dev bash tools/install_test.sh \$(ls -t /opt/ixr-dist/ixr-*.tar.gz | head -1) /home/dev/venv/bin/python \$(ls -t /opt/ixr-dist/ixr-*.tar.gz | sed -n 2p)"
fi
report
echo "total ${SECONDS}s"; rm -rf "$logs"; exit $bad
