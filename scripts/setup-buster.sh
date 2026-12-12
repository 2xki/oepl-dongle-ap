#!/bin/sh
# Prepare an old Raspberry Pi OS 10 (Buster) for oepl-dongle-ap, without upgrading the OS:
#   - Python 3.11 built from source into /opt/python3.11 (the system Python 3.7 is not touched)
#   - wireguard-tools (wg, wg-quick) built from source, for kernels that already have the
#     WireGuard module (Raspberry Pi kernel 5.10 does: check with `sudo modprobe wireguard`)
#   - headers needed to build Pillow
#
# Takes ~30-45 min on a Pi 3. Run it inside `screen` or `tmux` so an SSH drop doesn't stop it:
#   sudo apt-get install -y screen && screen -S build
#   sh scripts/setup-buster.sh
set -eu

PY_VERSION=3.11.18
WG_TOOLS_VERSION=1.0.20260223
PREFIX=/opt/python3.11

echo "== build dependencies"
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    build-essential pkg-config curl xz-utils ca-certificates \
    libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev libffi-dev \
    liblzma-dev uuid-dev libncursesw5-dev libgdbm-dev \
    libjpeg-dev libfreetype6-dev fonts-dejavu-core

WORK=$(mktemp -d)
# sudo: `make altinstall` leaves root-owned .pyc files in the build tree
trap 'sudo rm -rf "$WORK"' EXIT
cd "$WORK"

if [ -x "$PREFIX/bin/python3.11" ]; then
    echo "== $PREFIX/bin/python3.11 already installed, skipping"
else
    echo "== building Python $PY_VERSION (this is the slow part)"
    curl -fsSLO "https://www.python.org/ftp/python/$PY_VERSION/Python-$PY_VERSION.tar.xz"
    tar xf "Python-$PY_VERSION.tar.xz"
    cd "Python-$PY_VERSION"
    ./configure --prefix="$PREFIX" --with-ensurepip=install
    make -j"$(nproc)"
    sudo make altinstall
    cd "$WORK"
fi
"$PREFIX/bin/python3.11" -c "import ssl, sqlite3, ctypes, lzma, bz2, zlib; print('python ok,', ssl.OPENSSL_VERSION)"

if command -v wg >/dev/null 2>&1; then
    echo "== wireguard-tools already installed, skipping"
else
    echo "== building wireguard-tools $WG_TOOLS_VERSION"
    curl -fsSLO "https://git.zx2c4.com/wireguard-tools/snapshot/wireguard-tools-$WG_TOOLS_VERSION.tar.xz"
    tar xf "wireguard-tools-$WG_TOOLS_VERSION.tar.xz"
    make -C "wireguard-tools-$WG_TOOLS_VERSION/src" -j"$(nproc)"
    sudo make -C "wireguard-tools-$WG_TOOLS_VERSION/src" install WITH_WGQUICK=yes WITH_SYSTEMDUNITS=yes
fi
wg --version

if sudo modprobe wireguard; then
    echo "== WireGuard kernel module: ok"
else
    echo "!! no WireGuard kernel module: use the reverse SSH tunnel instead (docs/exposing.md option B)"
fi

echo
echo "Done. Create the venv with:  $PREFIX/bin/python3.11 -m venv .venv"
