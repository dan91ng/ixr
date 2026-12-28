#!/bin/bash
# Build the installation package. Usage: build_release.sh <directory with the Xray 26.11.9 zip> <output directory>
# Everything is inside the package, so the server downloads and compiles nothing.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
xray_dir=$(realpath "$1"); out=$(realpath -m "$2")
XRAY_SHA256=b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82
zip=$xray_dir/Xray-linux-64.zip
[ -f "$zip" ] || curl -fsSL --retry 3 -o "$zip" https://github.com/XTLS/Xray-core/releases/download/v26.11.9/Xray-linux-64.zip
echo "$XRAY_SHA256  $zip" | sha256sum --quiet -c -

version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$root/backend/pyproject.toml")
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
pkg=$work/ixr-$version; mkdir -p "$pkg/app/bin" "$out"
python=${PYTHON:-python3}
"$python" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))' || { echo "needs Python 3.13" >&2; exit 1; }
"$python" -m pip install -q --disable-pip-version-check --no-compile --only-binary :all: --require-hashes \
  -r "$root/backend/requirements.lock" --target "$pkg/app/site"
cp -r "$root/backend" "$work/src"
"$python" -m pip install -q --disable-pip-version-check --no-compile --no-deps --target "$pkg/app/site" "$work/src"
rm -rf "$pkg/app/site/bin"
unzip -q "$zip" xray geoip.dat geosite.dat -d "$pkg/app/bin"
cat > "$pkg/app/bin/ixr" <<'EOF'
#!/bin/sh
# -I: ignore the environment and the user's own packages. -B: the program directory is read-only.
exec /usr/bin/python3 -I -B -c 'import sys; sys.path.insert(0, "/opt/ixr/site"); from ixr.cli import main; main()' "$@"
EOF
chmod 755 "$pkg/app/bin/ixr" "$pkg/app/bin/xray"
echo "$version" > "$pkg/app/VERSION"
cp "$root"/deploy/{install.sh,upgrade.sh,uninstall.sh,lib.sh,ixr-panel.service,ixr-xray.service,50-ixr.rules} "$pkg/"
chmod 755 "$pkg/install.sh" "$pkg/upgrade.sh" "$pkg/uninstall.sh"
# Windows line endings would break the scripts and units (B-14).
if grep -rlI $'\r' "$pkg" --include='*.sh' --include='*.service' --include='*.rules' --include=ixr --include='*.py'; then
  echo "CRLF line endings in the files above" >&2; exit 1
fi
(cd "$pkg" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
tar -C "$work" --owner=0 --group=0 --numeric-owner -czf "$out/ixr-$version.tar.gz" "ixr-$version"
(cd "$out" && sha256sum "ixr-$version.tar.gz" | tee "ixr-$version.tar.gz.sha256")
du -h "$out/ixr-$version.tar.gz" | cut -f1
