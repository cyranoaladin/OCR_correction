#!/usr/bin/env bash
# Usage : bash isole.sh SOURCE_CHECKOUT VENV COMMAND [ARG...]
set -eu
tree=$(realpath -- "$1")
venv=$(realpath -- "$2")
shift 2
bench=$(cd -- "$(dirname -- "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/home"
bwrap --die-with-parent --unshare-net --unshare-pid --clearenv \
  --ro-bind /usr /usr --ro-bind /etc /etc --ro-bind /sys /sys --proc /proc --dev /dev \
  --symlink usr/lib /lib --symlink usr/lib64 /lib64 --symlink usr/bin /bin \
  --bind "$tmp" /tmp --dir /project --dir /bench \
  --ro-bind "$tree/backend" /project/backend --ro-bind "$tree/tests" /project/tests \
  --ro-bind "$tree/circuit" /project/circuit --ro-bind "$tree/pyproject.toml" /project/pyproject.toml \
  --ro-bind "$venv" /project/.venv --ro-bind "$bench/banc.py" /bench/banc.py \
  --setenv HOME /tmp/home --setenv ATELIER_DATA /tmp/atelier-fictif --setenv PATH /usr/bin:/bin \
  --setenv PYTHONPATH /project/backend --setenv PYTHONDONTWRITEBYTECODE 1 \
  --setenv LANG C.UTF-8 --setenv PYTEST_ADDOPTS '-p no:cacheprovider' --chdir /project "$@"
