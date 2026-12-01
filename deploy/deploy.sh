#!/bin/sh
# Updates the app to a given commit: back up, switch, migrate, check, and go back if it does not answer.
# Usage (as root): deploy.sh COMMIT
set -eu
umask 022
root=/opt/slowtide
cd "$root/app"
before=$(git rev-parse HEAD); oldvenv=$(readlink "$root/venv" || true)
systemctl start slowtide-backup.service
git fetch -q origin main
git merge-base --is-ancestor "$1" origin/main
git checkout -q --detach "$1"
if ! git diff --quiet "$before" "$1" -- deploy/requirements.txt; then
    deploy/build-venv.sh
    ln -sfn "$root/venvs/$(cat "$root/venvs/latest")" "$root/venv"
fi
SLOWTIDE_BUILD=1 SLOWTIDE_DATA_DIR=$(mktemp -d) "$root/venv/bin/python" manage.py collectstatic --noinput | tail -n 1
/usr/local/sbin/slowtide-manage migrate -v0
install -m 644 deploy/units/* /etc/systemd/system/
systemctl daemon-reload
deploy/restart.sh
if ! deploy/healthy.sh; then
    git checkout -q --detach "$before"; ln -sfn "$oldvenv" "$root/venv"
    install -m 644 deploy/units/* /etc/systemd/system/; systemctl daemon-reload
    systemctl reset-failed slowtide || true; systemctl restart slowtide || true
    echo "did not answer; back on $before (the database keeps the new migrations)" >&2
    exit 1
fi
echo "now on $1"
