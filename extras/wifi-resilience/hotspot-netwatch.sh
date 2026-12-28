#!/bin/bash
# hotspot-netwatch.sh — OPTIONAL extra: catches the "silent WiFi death" class the
# hardware watchdog cannot see (association alive-but-dead, stuck supplicant).
# Gentle recovery first, reboot as last resort. Never reboots just because the
# unit is out of range of every known network.
#
# v1.4: two separate counters —
#   DIS  = not associated (out of range / AP down): only ever a reassociate.
#   STK  = associated + DHCP done (gateway known) but the gateway does not
#          answer ping AND has no resolved ARP entry: the real "stuck" case.
# "Associated, no gateway yet" is the DHCP window: counts toward nothing.
# Recovery uses wpa_cli reconfigure + dhcpcd -n (on Pi-Star wlan0's supplicant
# is started by dhcpcd's hook, so `systemctl restart wpa_supplicant` hits the
# wrong instance).
IF="${NETWATCH_IF:-wlan0}"
RUN="${NETWATCH_RUN:-/run}"
DIS_F="$RUN/hotspot-netwatch.disassoc"
STK_F="$RUN/hotspot-netwatch.count"
HAD="$RUN/hotspot-netwatch.hadnet"
log() { logger -t hotspot-netwatch "$1" 2>/dev/null || true; }
rd() { local v; v=$(cat "$1" 2>/dev/null); [[ "$v" =~ ^[0-9]+$ ]] && echo "$v" || echo 0; }

STATE=$(wpa_cli -i "$IF" status 2>/dev/null | awk -F= '/^wpa_state=/{print $2}')
GW=$(ip -4 route show default dev "$IF" 2>/dev/null | awk '$2=="via"{print $3; exit}')
dis=$(rd "$DIS_F"); stk=$(rd "$STK_F")

gw_ok() {
  ping -I "$IF" -c 2 -W 3 "$1" >/dev/null 2>&1 && return 0
  # gateways that drop ICMP: a resolved ARP entry still proves the link works
  ip neigh show "$1" dev "$IF" 2>/dev/null | grep -qE 'REACHABLE|STALE|DELAY|PROBE'
}

# 1. not associated -> out of range or AP down; never a reboot reason
if [ "$STATE" != "COMPLETED" ]; then
  echo 0 > "$STK_F"
  dis=$((dis + 1))
  if [ -f "$HAD" ] && [ "$dis" -ge 15 ]; then
    log "no association ~15 min despite prior connection — one reassociate"
    wpa_cli -i "$IF" reassociate >/dev/null 2>&1
    dis=0
  fi
  echo "$dis" > "$DIS_F"
  exit 0
fi
echo 0 > "$DIS_F"

# 2. associated, no gateway yet -> DHCP window; counts toward nothing
if [ -z "$GW" ]; then
  exit 0
fi

# 3. associated with a gateway
if gw_ok "$GW"; then
  [ "$stk" != "0" ] && log "network OK again (was failing x$stk)"
  echo 0 > "$STK_F"
  touch "$HAD"
  exit 0
fi

stk=$((stk + 1)); echo "$stk" > "$STK_F"
log "associated but gateway unreachable (x$stk)"
if [ "$stk" -eq 3 ]; then
  wpa_cli -i "$IF" reassociate >/dev/null 2>&1
  log "action: wpa_cli reassociate"
elif [ "$stk" -eq 6 ]; then
  wpa_cli -i "$IF" reconfigure >/dev/null 2>&1
  dhcpcd -n "$IF" >/dev/null 2>&1
  iw dev "$IF" set power_save off >/dev/null 2>&1
  log "action: wpa_cli reconfigure + dhcpcd -n"
elif [ "$stk" -ge 9 ] && [ -f "$HAD" ]; then
  log "network stuck ~9 min (had connectivity this boot) — REBOOTING as last resort"
  rm -f "$HAD"   # disarm: after the reboot, require a fresh healthy period
  sync
  reboot
elif [ "$stk" -ge 15 ]; then
  log "still stuck at x$stk with no prior connection — supplicant reconfigure (no reboot loop)"
  wpa_cli -i "$IF" reconfigure >/dev/null 2>&1
  echo 6 > "$STK_F"
fi
exit 0
