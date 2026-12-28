#!/bin/bash
# hotspot-config-guard.sh — MortemHive no-transmit guard.
#
# Checks that this hotspot has a real station identity configured:
#   exit 0 = configured  -> modem services may run
#   exit 1 = NOT configured -> refuse (used as an ExecStartPre on
#            mmdvmhost.service and dmrgateway.service via the drop-ins in
#            /etc/systemd/system/*.service.d/10-mortemhive-guard.conf)
#
# Because this runs as an ExecStartPre, the modem services REFUSE TO START
# while unconfigured. That holds even against Pi-Star's own pistar-watchdog,
# which restarts missing services but cannot bypass a failed pre-start check.
#
# Rules (v1.4):
#   * [General] Callsign in /etc/mmdvmhost, upper-cased, must not be empty or a
#     placeholder (N0CALL, M1ABC, MT1998, YOUR_CALL).
#   * [General] Id in /etc/mmdvmhost must be a 7-digit DMR ID, not 1234567.
#   * In /etc/dmrgateway only ENABLED [DMR Network n] sections are checked:
#     their Id (if set) must be that DMR ID, optionally + a 2-digit ESSID, and
#     their Password must not be the CHANGE_ME placeholder. Disabled sections
#     (TGIF shipped off, XLX, ...) never block a valid station.
#
# The reason for a refusal is written to $GUARD_REASON (tmpfs) so the OLED can
# show it; the file is removed when the station is configured.
#
# --enforce : also stop the services if they are currently running while
#             unconfigured (belt-and-braces, used by the boot-time unit).
#
# Test hooks: MMDVM_CONF / DMRGW_CONF / GUARD_REASON override paths (fixtures).
MMDVM_CONF="${MMDVM_CONF:-/etc/mmdvmhost}"
DMRGW_CONF="${DMRGW_CONF:-/etc/dmrgateway}"
GUARD_REASON="${GUARD_REASON:-/run/hotspot-guard.reason}"

refuse() {
  logger -t hotspot-config-guard "$1" 2>/dev/null || true
  echo "hotspot-config-guard: $1" >&2
}

# ini FILE SECTION KEY -> first value of KEY inside [SECTION] (quotes/space stripped)
ini() {
  awk -v s="[$2]" -v k="$3" '
    { sub(/\r$/, "") }
    /^[[:space:]]*\[/ { cur=$0; gsub(/^[[:space:]]+|[[:space:]]+$/, "", cur); f=(cur==s); next }
    f {
      line=$0; sub(/^[[:space:]]+/, "", line)
      i=index(line, "="); if (i==0) next
      key=substr(line, 1, i-1); sub(/[[:space:]]+$/, "", key)
      if (key==k) { v=substr(line, i+1); gsub(/^[[:space:]]+|[[:space:]]+$/, "", v); gsub(/"/, "", v); print v; exit }
    }' "$1" 2>/dev/null
}

bad=0
reason=""
add() { bad=1; reason="${reason:+$reason; }$1"; }

if [ ! -r "$MMDVM_CONF" ]; then
  add "cannot read $MMDVM_CONF"
else
  cs=$(ini "$MMDVM_CONF" General Callsign | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')
  id=$(ini "$MMDVM_CONF" General Id | tr -d '[:space:]')
  case "$cs" in
    "")                             add "callsign not configured (empty)" ;;
    N0CALL|M1ABC|MT1998|YOUR_CALL)  add "callsign still a stock placeholder ($cs)" ;;
  esac
  if ! [[ "$id" =~ ^[0-9]{7}$ ]]; then
    add "DMR ID not set (need 7 digits)"
  elif [ "$id" = 1234567 ]; then
    add "DMR ID still the stock placeholder (1234567)"
  fi
fi

if [ "$bad" = 0 ] && [ -f "$DMRGW_CONF" ]; then
  sections=$(grep -oE '^[[:space:]]*\[DMR Network [0-9]+\]' "$DMRGW_CONF" | tr -d '[]' | sed 's/^[[:space:]]*//')
  while IFS= read -r s; do
    [ -n "$s" ] || continue
    [ "$(ini "$DMRGW_CONF" "$s" Enabled)" = 1 ] || continue
    nid=$(ini "$DMRGW_CONF" "$s" Id | tr -d '[:space:]')
    if [ -n "$nid" ] && ! [[ "$nid" =~ ^${id}([0-9]{2})?$ ]]; then
      add "[$s] Id does not match the DMR ID"
    fi
    pw=$(ini "$DMRGW_CONF" "$s" Password)
    if [ "$pw" = CHANGE_ME ]; then
      add "[$s] password still CHANGE_ME"
    fi
  done <<< "$sections"
fi

if [ "$bad" = 1 ]; then
  printf '%s\n' "$reason" > "$GUARD_REASON" 2>/dev/null || true
  refuse "REFUSING modem start: $reason. Set Callsign + DMR ID in the Pi-Star dashboard (http://pi-star.local)."
  if [ "${1:-}" = "--enforce" ]; then
    systemctl stop mmdvmhost.service dmrgateway.service 2>/dev/null || true
  fi
  exit 1
fi
rm -f "$GUARD_REASON" 2>/dev/null || true
exit 0
