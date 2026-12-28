#!/bin/bash
# Build the installation package. Usage: build_release.sh <directory for the two downloads> <output directory>
# Downloads Xray 26.11.9 and a standalone Python 3.13 into that directory unless they are there; both are checked.
# Everything is inside the package, so the server downloads and compiles nothing.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
files=$(realpath "$1"); out=$(realpath -m "$2")
XRAY_SHA256=b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82
PYTHON_SHA256=ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7
zip=$files/Xray-linux-64.zip
tgz=$files/cpython-3.13.18+20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz
fetch() {  # file, sha256, address
  [ -f "$1" ] || { curl -fsSL --retry 3 -o "$1.part" "$3"; echo "$2  $1.part" | sha256sum --quiet -c -; mv "$1.part" "$1"; }
  echo "$2  $1" | sha256sum --quiet -c -
}
fetch "$zip" $XRAY_SHA256 https://github.com/XTLS/Xray-core/releases/download/v26.11.9/Xray-linux-64.zip
fetch "$tgz" $PYTHON_SHA256 "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/$(basename "$tgz" | sed s/+/%2B/)"

version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$root/backend/pyproject.toml")
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
pkg=$work/ixr-$version; mkdir -p "$pkg/app/bin" "$out"
tar -xzf "$tgz" -C "$pkg/app"
py=$pkg/app/python; python=$py/bin/python3.13
# Builds for glibc 2.28 and older, so that the package also runs on CentOS 8.
"$python" -m pip install -q --disable-pip-version-check --no-compile --only-binary :all: --require-hashes \
  --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 --python-version 3.13 --implementation cp \
  -r "$root/backend/requirements.lock" --target "$pkg/app/site"
cp -r "$root/backend" "$work/src"
# The pages: compiled here, so the server needs no Node.js.
mkdir "$work/frontend"; tar -C "$root/frontend" --exclude node_modules --exclude .stamp -cf - . | tar -C "$work/frontend" -xf -
(cd "$work/frontend" && npm ci --silent --ignore-scripts --no-audit --no-fund --prefer-offline &&
  npx vite build --logLevel warn --outDir "$work/src/ixr/web" --emptyOutDir)
[ -f "$work/src/ixr/web/admin.html" ] && [ -f "$work/src/ixr/web/portal.html" ]
"$python" -m pip install -q --disable-pip-version-check --no-compile --no-deps --target "$pkg/app/site" "$work/src"
rm -rf "$pkg/app/site/bin"
"$python" - "$pkg/app" <<'EOF'
import pathlib, re, sys
bad = [str(f) for f in pathlib.Path(sys.argv[1]).rglob("*") if f.is_file() and f.open("rb").read(4) == b"\x7fELF"
       and max((int(x) for x in re.findall(rb"GLIBC_2\.(\d+)", f.read_bytes())), default=0) > 28]
sys.exit("these files need a newer glibc than 2.28: " + ", ".join(bad) if bad else 0)
EOF
# The panel needs neither pip nor the windows, tests and headers of Python.
if ldd "$python" | grep -q libpython; then echo "this Python needs its shared library, look at the clean-up below" >&2; exit 1; fi
find "$py/bin" -mindepth 1 ! -name python3.13 -delete
rm -rf "$py/include" "$py/share" "$py"/lib/{pkgconfig,tcl*,tk*,itcl*,thread*,libtcl*,libtk*,libpython*}
rm -rf "$py"/lib/python3.13/{test,idlelib,tkinter,turtledemo,turtle.py,ensurepip,config-3.13*,lib-dynload/_tkinter*} "$py"/lib/python3.13/site-packages/*
# Compiled in advance, because the program directory is read-only later. Not tied to file times, which installing changes.
find "$pkg/app" -name __pycache__ -prune -exec rm -rf {} +
"$python" -I -m compileall -q --invalidation-mode unchecked-hash -s "$pkg/app" -p /opt/ixr "$py/lib/python3.13" "$pkg/app/site"
unzip -q "$zip" xray geoip.dat geosite.dat -d "$pkg/app/bin"
cat > "$pkg/app/bin/ixr" <<'EOF'
#!/bin/sh
# -I: ignore the environment and the user's own packages. -B: the program directory is read-only.
exec /opt/ixr/python/bin/python3.13 -I -B -c 'import sys; sys.path.insert(0, "/opt/ixr/site"); from ixr.cli import main; main()' "$@"
EOF
chmod 755 "$pkg/app/bin/ixr" "$pkg/app/bin/xray"
echo "$version" > "$pkg/app/VERSION"
cp "$root"/deploy/{install.sh,upgrade.sh,uninstall.sh,restore.sh,lib.sh,ixr-panel.service,ixr-xray.service,50-ixr.rules,nginx.example.conf} "$pkg/"
chmod 755 "$pkg/install.sh" "$pkg/upgrade.sh" "$pkg/uninstall.sh" "$pkg/restore.sh"
# Windows line endings would break the scripts and units (B-14).
if grep -rlI $'\r' "$pkg" --include='*.sh' --include='*.service' --include='*.rules' --include=ixr --include='*.py' --exclude-dir=python; then
  echo "CRLF line endings in the files above" >&2; exit 1
fi
(cd "$pkg" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
tar -C "$work" --owner=0 --group=0 --numeric-owner -czf "$out/ixr-$version.tar.gz" "ixr-$version"
(cd "$out" && sha256sum "ixr-$version.tar.gz" | tee "ixr-$version.tar.gz.sha256")
du -h "$out/ixr-$version.tar.gz" | cut -f1
