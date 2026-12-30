#!/usr/bin/env bash
# ============================================================================
# deploy-to-fresh-pistar.sh — install the MortemHive Hotspot layer onto a
# freshly flashed Pi-Star (4.2.3) so a unit built from stock gets the custom
# dashboard + reliability shields without re-flashing the whole image.
# Usage:   ./deploy-to-fresh-pistar.sh <pi-ip-or-hostname> [ssh-password]
#          FRESH=1 ./deploy-to-fresh-pistar.sh <ip>   # also replace radio configs
# Uses the stock Pi-Star login (user pi-star, image default) unless a
# password is given as the second argument (or via $SSHPASS).
#
# Safe to re-run: an existing /etc/mmdvmhost, /etc/dmrgateway, /etc/aprsgateway
# is left alone unless FRESH=1 (then it is backed up once to *.pre-mortemhive).
# An existing wpa_supplicant.conf with network blocks is never replaced.
# ============================================================================
set -euo pipefail
TARGET="${1:?usage: $0 <pi-ip> [ssh-password]}"
export SSHPASS="${2:-${SSHPASS:-raspberry}}"   # sshpass -e: never on the command line
H="pi-star@${TARGET}"
KIT="$(cd "$(dirname "$0")/.." && pwd)"
FRESH="${FRESH:-0}"
BIN=/opt/mortemhive/bin

SSH=(sshpass -e ssh -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new "$H")
SCP=(sshpass -e scp -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new)
step() { echo; echo "== $1 =="; }

# always relock the rootfs, even if a later step fails
relock() { "${SSH[@]}" 'sudo sync; sudo mount -o remount,ro / 2>/dev/null' >/dev/null 2>&1 || true; }
trap relock EXIT

step "1/8 connectivity"
"${SSH[@]}" 'echo connected: $(hostname) $(uname -r)' || { echo "FAILED — check IP/password/network"; exit 1; }

step "2/8 remount rootfs read-write"
"${SSH[@]}" 'sudo mount -o remount,rw /'

step "3/8 upload files"
FILES=(
  image/configs/mmdvmhost image/configs/dmrgateway image/configs/aprsgateway
  image/configs/wpa_supplicant.conf
  image/scripts/hotspot-oled-dash.py image/scripts/hotspot-config-guard.sh
  image/scripts/hotspot-display-assert.sh
  image/systemd/hotspot-oled.service image/systemd/hotspot-config-guard.service
  image/systemd/watchdog.conf image/systemd/99-wedge-autoreap.conf
  image/systemd/mmdvmhost-guard.conf image/systemd/dmrgateway-guard.conf
  image/systemd/mmdvmhost-oled-repaint.conf
  image/scripts/mortemhive-settings.sh image/scripts/mortemhive-settings-apply.py
  image/scripts/mortemhive-settings-export.sh image/systemd/mortemhive-settings.service
)
"${SSH[@]}" 'rm -rf /tmp/mortemhive && mkdir -p /tmp/mortemhive'
for f in "${FILES[@]}"; do "${SCP[@]}" "$KIT/$f" "$H:/tmp/mortemhive/"; done

step "4/8 install files (configured radio + WiFi configs are kept)"
"${SSH[@]}" "sudo FRESH=$FRESH BIN=$BIN bash -s" <<'REMOTE'
set -euo pipefail
T=/tmp/mortemhive
# radio configs: install only if missing, or with FRESH=1 after a one-time backup
for n in mmdvmhost dmrgateway aprsgateway; do
  dst=/etc/$n
  if [ ! -e "$dst" ]; then
    install -m 644 "$T/$n" "$dst"; echo "installed $dst (was missing)"
  elif [ "$FRESH" = 1 ]; then
    [ -e "$dst.pre-mortemhive" ] || cp -a "$dst" "$dst.pre-mortemhive"
    install -m 644 "$T/$n" "$dst"; echo "replaced $dst (FRESH=1; backup: $dst.pre-mortemhive)"
  else
    echo "kept existing $dst (set FRESH=1 to replace)"
  fi
done
# WiFi: never replace a file that already has network blocks (keeps this unit online)
w=/etc/wpa_supplicant/wpa_supplicant.conf
if [ -L "$w" ]; then
  echo "kept $w (symlink — not touched)"
elif grep -qE '^[[:space:]]*network[[:space:]]*=' "$w" 2>/dev/null; then
  echo "kept $w (existing WiFi networks present)"
else
  [ -e "$w" ] && [ ! -e "$w.pre-mortemhive" ] && cp -a "$w" "$w.pre-mortemhive"
  install -m 600 "$T/wpa_supplicant.conf" "$w"; echo "installed $w template"
fi
chmod 600 "$w"
install -d -m 755 "$BIN"
for s in hotspot-oled-dash.py hotspot-config-guard.sh hotspot-display-assert.sh \
         mortemhive-settings.sh mortemhive-settings-apply.py mortemhive-settings-export.sh; do
  install -m 755 "$T/$s" "$BIN/$s"
done
# v1.3 and older put these into /usr/local/sbin, which is Pi-Star's own git
# checkout (pulled nightly) — remove our stray copies from there.
for s in hotspot-oled-dash.py hotspot-config-guard.sh hotspot-display-assert.sh hotspot-finish-setup.sh hotspot-netwatch.sh; do
  rm -f "/usr/local/sbin/$s"
done
install -m 644 "$T/hotspot-oled.service" "$T/hotspot-config-guard.service" "$T/mortemhive-settings.service" /etc/systemd/system/
install -d /etc/systemd/system.conf.d /etc/sysctl.d \
  /etc/systemd/system/mmdvmhost.service.d /etc/systemd/system/dmrgateway.service.d
install -m 644 "$T/watchdog.conf" /etc/systemd/system.conf.d/watchdog.conf
install -m 644 "$T/99-wedge-autoreap.conf" /etc/sysctl.d/99-wedge-autoreap.conf
install -m 644 "$T/mmdvmhost-guard.conf" /etc/systemd/system/mmdvmhost.service.d/10-mortemhive-guard.conf
install -m 644 "$T/mmdvmhost-oled-repaint.conf" /etc/systemd/system/mmdvmhost.service.d/20-mortemhive-oled.conf
install -m 644 "$T/dmrgateway-guard.conf" /etc/systemd/system/dmrgateway.service.d/10-mortemhive-guard.conf
systemctl daemon-reload
systemctl enable hotspot-oled.service hotspot-config-guard.service mortemhive-settings.service
rm -rf "$T"
echo "install stage ok"
REMOTE

step "5/8 dependencies (needs internet; slow on a Zero — a few minutes)"
# bullseye-backports is gone from the Debian mirrors (404) and fails apt-get update
"${SSH[@]}" 'sudo sed -i -E "/^[[:space:]]*deb.*bullseye-backports/s/^/# disabled by MortemHive (EOL): /" /etc/apt/sources.list /etc/apt/sources.list.d/*.list 2>/dev/null || true'
"${SSH[@]}" 'sudo apt-mark hold raspberrypi-kernel raspberrypi-bootloader >/dev/null'
"${SSH[@]}" 'sudo apt-get update -qq && sudo apt-get install -y libopenjp2-7 python3-pip'
PKGS='luma.oled==3.16.0 luma.core==2.6.0 pillow==11.2.1 smbus2==0.6.1 RPi.GPIO==0.7.0'
"${SSH[@]}" "sudo pip3 install --default-timeout 100 $PKGS" \
  || "${SSH[@]}" "sudo pip3 install --break-system-packages --default-timeout 100 $PKGS"

step "6/8 apply system config (guard-aware: modem runs only when configured)"
"${SSH[@]}" 'sudo systemctl daemon-reload && sudo systemctl daemon-reexec && sudo sysctl --system >/dev/null && echo sysctl-ok' \
  || { echo "FAILED: systemd/sysctl reload"; exit 1; }
"${SSH[@]}" "if sudo $BIN/hotspot-config-guard.sh; then echo 'station configured -> modem services may run'; else sudo systemctl stop mmdvmhost dmrgateway 2>/dev/null || true; echo 'NOT CONFIGURED yet -> modem services held off (guard). Set Callsign + DMR ID in the dashboard.'; fi"
"${SSH[@]}" 'sudo systemctl restart hotspot-oled && sleep 5 && systemctl is-active --quiet hotspot-oled && echo oled-active' \
  || { echo "FAILED: hotspot-oled is not active — journalctl -u hotspot-oled -b | tail"; exit 1; }

step "7/8 relock rootfs read-only"
"${SSH[@]}" 'sudo sync; sudo mount -o remount,ro / && echo RO-OK'

step "8/8 next steps"
cat <<'NOTE'
  * Reboot to apply everything:  ssh pi-star@<ip> 'sudo reboot'
  * Then set your callsign + DMR ID at http://pi-star.local (dashboard).
    Until you do, the guard refuses to start the modem services — by design
    (it survives Pi-Star's own service watchdog).
  * Watch the OLED: splash -> dashboard with the liveness comet.
  * If the screen stays dark: journalctl -u hotspot-oled -b | tail
NOTE
echo "DONE."
