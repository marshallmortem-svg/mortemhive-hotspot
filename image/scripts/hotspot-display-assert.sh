#!/bin/bash
# hotspot-display-assert.sh — MortemHive display assert.
#
# The MortemHive OLED dashboard (hotspot-oled.service) paints the panel
# directly, so MMDVMHost must keep its own display output OFF:
# [General] Display=None in /etc/mmdvmhost. Anything that rewrites that file
# — notably the Pi-Star dashboard's Display Type dropdown (applied via its
# web form) or a manual edit — would let MMDVMHost paint its stock screens
# over the custom dashboard.
#
# This runs as the FIRST ExecStartPre on mmdvmhost.service (installed by the
# 10-mortemhive-guard.conf drop-in), so Display=None is re-asserted BEFORE
# MMDVMHost reads its config, on every start. Best-effort by design: it never
# blocks the service start, and it logs what it did.
#
# Opt-out (v1.4): acts ONLY while hotspot-oled.service is enabled; any other
# state (disabled, masked, not-found, static) leaves the display choice alone.
#
# Test hooks: MMDVM_CONF overrides the config path; OLED_ENABLED=enabled
# skips the systemctl query; ASSERT_LOCK overrides the lock file (fixtures).
MMDVM_CONF="${MMDVM_CONF:-/etc/mmdvmhost}"
ASSERT_LOCK="${ASSERT_LOCK:-/run/mortemhive-rw.lock}"
log() { logger -t hotspot-display-assert "$1" 2>/dev/null || true; }

[ -f "$MMDVM_CONF" ] || exit 0

state="${OLED_ENABLED:-$(systemctl is-enabled hotspot-oled.service 2>/dev/null)}"
[ "$state" = enabled ] || exit 0

# Only [General] Display matters; other sections may carry their own keys.
general_display() {
  awk '/^[[:space:]]*\[/{f=($0 ~ /^[[:space:]]*\[General\][[:space:]]*$/); next}
       f && /^[[:space:]]*Display[[:space:]]*=/{sub(/^[^=]*=[[:space:]]*/,""); sub(/[[:space:]\r]+$/,""); print; exit}' "$MMDVM_CONF"
}
cur=$(general_display)
[ -z "$cur" ] && exit 0            # key absent: MMDVMHost default, nothing to do
[ "$cur" = None ] && exit 0

# Serialise against other MortemHive writers (settings seed, finisher).
exec 9>"$ASSERT_LOCK" 2>/dev/null && { flock -w 30 9 || { log "WARN: lock busy, skipped"; exit 0; }; }

# Rootfs is read-only by design: remount rw, edit, sync, restore prior state.
was_ro=0
findmnt -no OPTIONS / 2>/dev/null | tr ',' '\n' | grep -qx ro && was_ro=1
[ "$was_ro" = 1 ] && { mount -o remount,rw / 2>/dev/null || true; }
sed -i -E '/^[[:space:]]*\[General\][[:space:]]*$/,/^[[:space:]]*\[/ s/^[[:space:]]*Display[[:space:]]*=.*/Display=None/' "$MMDVM_CONF" 2>/dev/null || true
sync
if [ "$was_ro" = 1 ] && ! mount -o remount,ro / 2>/dev/null; then
  log "WARN: read-only remount deferred (rootfs busy); it stays rw until the next remount or reboot"
fi

if [ "$(general_display)" = None ]; then
  log "MMDVMHost [General] Display re-asserted to None (custom dashboard owns the panel)"
else
  log "WARN: could not re-assert Display=None (rootfs still read-only?)"
fi
exit 0
