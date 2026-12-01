#!/bin/sh
# Restarts the app even if it has just crashed repeatedly. systemd refuses to start a unit that failed too often,
# which would otherwise block the very restart that brings a working version back. Whether it works is for
# healthy.sh to say, so a failure here must not stop the script that called it.
systemctl stop slowtide || true
systemctl reset-failed slowtide || true
systemctl start slowtide || true
