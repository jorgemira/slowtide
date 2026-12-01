#!/bin/sh
# Builds a root-owned virtualenv from the hash-pinned list. Wheels only, so no package code runs during installation.
# With an argument, Django itself is taken at that version instead of the pinned one.
set -eu
umask 022
root=/opt/slowtide
name=$(date +%Y%m%d-%H%M%S)
list=$(mktemp); trap 'rm -f "$list"' EXIT
if [ "${1:-}" ]; then
    awk '/^django==/{skip=1} skip{ if ($0 !~ /\\$/) skip=0; next } {print}' "$root/app/deploy/requirements.txt" > "$list"
else
    cat "$root/app/deploy/requirements.txt" > "$list"
fi
mkdir -p "$root/venvs"
# The installer lives in its own environment, so the app never carries pip around.
tools="$root/audit"
[ -x "$tools/bin/pip" ] || python3 -I -m venv "$tools"
"$tools/bin/pip" install --disable-pip-version-check -q --upgrade --only-binary :all: pip pip-audit
python3 -I -m venv --without-pip "$root/venvs/$name"
pip="$tools/bin/pip --python $root/venvs/$name/bin/python install --disable-pip-version-check -q --only-binary :all: --no-deps"
$pip --require-hashes -r "$list"
[ -z "${1:-}" ] || $pip "django==$1"
"$root/venvs/$name/bin/python" -I -m compileall -q "$root/venvs/$name/lib" > /dev/null || true
"$tools/bin/pip" --python "$root/venvs/$name/bin/python" check
echo "$name" > "$root/venvs/latest"
