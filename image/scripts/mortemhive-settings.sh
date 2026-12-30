#!/bin/bash
# mortemhive-settings.sh — boot-time wrapper for the settings seed.
# Exits 0 silently when no seed is present; otherwise hands off to the
# python applier (stdlib only), serialised with the other MortemHive writers.
# Never fails boot: every path exits 0.
for d in /boot/firmware /boot; do
  [ -f "$d/mortemhive-settings.conf" ] && found=1
done
[ "${found:-0}" = 1 ] || exit 0
exec 9>/run/mortemhive-rw.lock 2>/dev/null && flock -w 60 9
/usr/bin/python3 /opt/mortemhive/bin/mortemhive-settings-apply.py || true
exit 0
