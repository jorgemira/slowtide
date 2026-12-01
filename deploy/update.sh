#!/bin/sh
# Installs a newer patch release of the pinned Django series into a fresh virtualenv, tries it, then switches.
# Anything going wrong leaves (or puts back) the version that was working.
set -eu
umask 022
root=/opt/slowtide
pin=$(sed -n 's/^django==\([0-9]*\.[0-9]*\)\..*/\1/p' "$root/app/deploy/requirements.txt")
[ -n "$pin" ] || { echo "no Django pin" >&2; exit 1; }
have=$("$root/venv/bin/python" -I -c 'import django; print(django.get_version())')
report=$(mktemp); trap 'rm -f "$report"' EXIT
# Remove old virtualenvs, keeping the newest three and whichever is in use.
find "$root/venvs" -mindepth 1 -maxdepth 1 -type d | sort -r | tail -n +4 | while IFS= read -r dir; do
    [ "$dir" = "$(readlink "$root/venv")" ] || rm -rf "$dir"
done
"$root/audit/bin/pip" install --disable-pip-version-check -q --dry-run --ignore-installed --no-deps --only-binary :all: \
    --report "$report" "django~=$pin.0"
want=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["install"][0]["metadata"]["version"])' "$report")
if [ "$(printf '%s\n%s\n' "$have" "$want" | sort -V | tail -n 1)" = "$have" ]; then
    echo "Django $have is current"
    exit 0
fi
"$root/app/deploy/build-venv.sh" "$want"
old=$(readlink "$root/venv"); new="$root/venvs/$(cat "$root/venvs/latest")"
try() {
    # The new code is tried as the unprivileged user, never as root.
    systemd-run --quiet --wait --pipe --collect -p User=slowtide -p Group=slowtide -p PrivateNetwork=true \
        -p ProtectSystem=strict -p ProtectHome=true -p PrivateTmp=true -p NoNewPrivileges=true \
        -p ReadWritePaths=/var/lib/slowtide -p EnvironmentFile=/etc/slowtide/web.env \
        -p WorkingDirectory="$root/app" "$@"
}
try "$new/bin/python" manage.py check
try "$new/bin/python" manage.py migrate --check
ln -sfn "$new" "$root/venv"
"$root/app/deploy/restart.sh"
if "$root/app/deploy/healthy.sh"; then
    echo "Django updated from $have to $want"
else
    ln -sfn "$old" "$root/venv"
    "$root/app/deploy/restart.sh"
    "$root/app/deploy/healthy.sh" || echo "and the old version does not answer either" >&2
    echo "Django $want did not work; back on $have" >&2
    exit 1
fi
