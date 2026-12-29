#!/usr/bin/env bash
# ============================================================================
# build-mortemhive-image.sh — build the MortemHive Hotspot SD image.
# RUN ON A LINUX HOST (root) with:
#   /opt/pistar-image-build/mortemhive-kit/                    (this kit)
#   /opt/pistar-image-build/Pi-Star_RPi_V4.2.3_18-Apr-2025.zip (base)
# Output: /opt/pistar-image-build/MORTEMHIVE-Hotspot-v<VERSION>.{img,zip,sha256}
# The version comes from the kit's VERSION file; the base ZIP must match the
# digest pinned in build/base-image.sha256.
# ============================================================================
set -euo pipefail
BUILD_DIR="${BUILD_DIR:-/opt/pistar-image-build}"
cd "$BUILD_DIR"
KIT="${KIT:-$BUILD_DIR/mortemhive-kit}"
VERSION="$(tr -d '[:space:]' < "$KIT/VERSION")"
OUT="MORTEMHIVE-Hotspot-v$VERSION"
BASE_ZIP=Pi-Star_RPi_V4.2.3_18-Apr-2025.zip
WORK=$PWD/work
rm -rf "$WORK"; mkdir -p "$WORK"/{boot,root}

echo "== [0/9] verify base ZIP against the pinned sha256 =="
PIN=$(awk -v f="$BASE_ZIP" '$0 !~ /^#/ && $2==f {print $1}' "$KIT/build/base-image.sha256")
GOT=$(sha256sum "$BASE_ZIP" | awk '{print $1}')
if ! [[ "$PIN" =~ ^[0-9a-f]{64}$ ]]; then
  echo "base ZIP is not pinned yet. Its sha256 is:"
  echo "  $GOT  $BASE_ZIP"
  echo "Verify this copy, record that line in build/base-image.sha256, and re-run."
  exit 3
fi
[ "$PIN" = "$GOT" ] || { echo "BASE ZIP CHECKSUM MISMATCH: expected $PIN got $GOT"; exit 3; }
echo "base ZIP sha256 OK"

echo "== [1/9] unzip base (python3 — hosts may lack unzip) =="
python3 -m zipfile -e "$BASE_ZIP" "$WORK/"
IMG=$(find "$WORK" -maxdepth 1 -name "*.img" | head -1)
echo "base img: $IMG  ($(stat -c %s "$IMG") bytes)"

echo "== [2/9] loop mount =="
LOOP=$(losetup -Pf --show "$IMG")
trap 'umount "$WORK/root" 2>/dev/null; umount "$WORK/boot" 2>/dev/null; losetup -d "$LOOP" 2>/dev/null' EXIT
sleep 1
mount "${LOOP}p1" "$WORK/boot"
mount "${LOOP}p2" "$WORK/root"

echo "== [3/9] inject MortemHive files =="
install -m 644 "$KIT/image/configs/mmdvmhost"                    "$WORK/root/etc/mmdvmhost"
install -m 644 "$KIT/image/configs/dmrgateway"                   "$WORK/root/etc/dmrgateway"
install -m 644 "$KIT/image/configs/aprsgateway"                  "$WORK/root/etc/aprsgateway"
install -m 600 "$KIT/image/configs/wpa_supplicant.conf"          "$WORK/root/etc/wpa_supplicant/wpa_supplicant.conf"
install -D -m 755 "$KIT/image/scripts/hotspot-oled-dash.py" "$WORK/root/opt/mortemhive/bin/hotspot-oled-dash.py"
install -m 644 "$KIT/image/systemd/hotspot-oled.service"         "$WORK/root/etc/systemd/system/hotspot-oled.service"
install -D -m 755 "$KIT/image/scripts/hotspot-config-guard.sh" "$WORK/root/opt/mortemhive/bin/hotspot-config-guard.sh"
install -m 644 "$KIT/image/systemd/hotspot-config-guard.service" "$WORK/root/etc/systemd/system/hotspot-config-guard.service"
install -D -m 755 "$KIT/image/scripts/hotspot-display-assert.sh" "$WORK/root/opt/mortemhive/bin/hotspot-display-assert.sh"
# settings seed (v1.4): applier + export helper; the seed FILE itself never ships
install -D -m 755 "$KIT/image/scripts/mortemhive-settings.sh"        "$WORK/root/opt/mortemhive/bin/mortemhive-settings.sh"
install -D -m 755 "$KIT/image/scripts/mortemhive-settings-apply.py"  "$WORK/root/opt/mortemhive/bin/mortemhive-settings-apply.py"
install -D -m 755 "$KIT/image/scripts/mortemhive-settings-export.sh" "$WORK/root/opt/mortemhive/bin/mortemhive-settings-export.sh"
install -m 644 "$KIT/image/systemd/mortemhive-settings.service"     "$WORK/root/etc/systemd/system/mortemhive-settings.service"
mkdir -p "$WORK/root/etc/systemd/system.conf.d" "$WORK/root/etc/sysctl.d"
install -m 644 "$KIT/image/systemd/watchdog.conf"                "$WORK/root/etc/systemd/system.conf.d/watchdog.conf"
install -m 644 "$KIT/image/systemd/99-wedge-autoreap.conf"       "$WORK/root/etc/sysctl.d/99-wedge-autoreap.conf"
mkdir -p "$WORK/root/etc/systemd/system/mmdvmhost.service.d" "$WORK/root/etc/systemd/system/dmrgateway.service.d"
install -m 644 "$KIT/image/systemd/mmdvmhost-guard.conf"         "$WORK/root/etc/systemd/system/mmdvmhost.service.d/10-mortemhive-guard.conf"
install -m 644 "$KIT/image/systemd/mmdvmhost-oled-repaint.conf"   "$WORK/root/etc/systemd/system/mmdvmhost.service.d/20-mortemhive-oled.conf"
install -m 644 "$KIT/image/systemd/dmrgateway-guard.conf"        "$WORK/root/etc/systemd/system/mmdvmhost.service.d/20-mortemhive-oled.conf"
  "$WORK/root/etc/systemd/system/dmrgateway.service.d/10-mortemhive-guard.conf"

echo "== [4/9] enable services + first-boot finisher =="
mkdir -p "$WORK/root/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/hotspot-oled.service "$WORK/root/etc/systemd/system/multi-user.target.wants/hotspot-oled.service"
ln -sf /etc/systemd/system/mortemhive-settings.service "$WORK/root/etc/systemd/system/multi-user.target.wants/mortemhive-settings.service"
ln -sf /etc/systemd/system/hotspot-config-guard.service "$WORK/root/etc/systemd/system/multi-user.target.wants/hotspot-config-guard.service"

mkdir -p "$WORK/root/opt/mortemhive/bin"
cat > "$WORK/root/opt/mortemhive/bin/hotspot-finish-setup.sh" <<'FIN'
#!/bin/bash
# One-time first-boot finisher: install the OLED dashboard python deps
# (needs internet once). Safe to leave in place; it no-ops when satisfied.
# Retries on every boot until the deps are actually importable; disables
# itself only on success (an offline first boot is not a dead end).
# v1.4: systemctl disable writes to /etc, so it must run while / is rw —
# remount rw, disable, THEN remount ro, on every success path.
was_ro=0; findmnt -no OPTIONS / 2>/dev/null | grep -qw ro && was_ro=1
relock() { sync; [ "$was_ro" = 1 ] && mount -o remount,ro / 2>/dev/null; return 0; }
if python3 -c "import luma.oled" 2>/dev/null; then
  mount -o remount,rw / 2>/dev/null
  systemctl disable hotspot-finish-setup.service 2>/dev/null
  relock
  exit 0
fi
systemctl stop hotspot-oled.service 2>/dev/null
mount -o remount,rw / 2>/dev/null
# keep the 5.10.103 kernel: never let apt / unattended-upgrades move it
apt-mark hold raspberrypi-kernel raspberrypi-bootloader >/dev/null 2>&1 || true
apt-get update -qq
apt-get install -y libopenjp2-7 python3-pip
pip3 install --default-timeout 100 luma.oled==3.16.0 luma.core==2.6.0 pillow==11.2.1 smbus2==0.6.1 RPi.GPIO==0.7.0 \
  || pip3 install --break-system-packages --default-timeout 100 luma.oled==3.16.0 luma.core==2.6.0 pillow==11.2.1 smbus2==0.6.1 RPi.GPIO==0.7.0
if python3 -c "import luma.oled" 2>/dev/null; then
  systemctl disable hotspot-finish-setup.service 2>/dev/null
  relock
  systemctl restart hotspot-oled.service
  logger -t hotspot-finish-setup "OLED deps installed; finisher disabled" 2>/dev/null || true
else
  relock
  logger -t hotspot-finish-setup "OLED deps NOT installed (offline?) - will retry at next boot" 2>/dev/null || true
fi
FIN
chmod 755 "$WORK/root/opt/mortemhive/bin/hotspot-finish-setup.sh"
cat > "$WORK/root/etc/systemd/system/hotspot-finish-setup.service" <<'UNIT'
[Unit]
Description=MortemHive Hotspot first-boot finisher (OLED deps)
After=network-online.target
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/opt/mortemhive/bin/hotspot-finish-setup.sh
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
ln -sf /etc/systemd/system/hotspot-finish-setup.service "$WORK/root/etc/systemd/system/multi-user.target.wants/hotspot-finish-setup.service"

echo "== [5/9] verify injected files (sha256 manifest) =="
(cd "$WORK/root" && sha256sum -c "$KIT/build/expected-injected.sha256")

echo "== [6/9] boot-partition readme =="
{ echo "MORTEMHIVE HOTSPOT v$VERSION — flash-and-go Pi-Star image"; cat <<'NOTE'; } > "$WORK/boot/MORTEMHIVE-README.txt"
Pi-Star 4.2.3 / kernel 5.10.103 — predates CVE-2026-31648 (the kernel is
held so apt never moves it).

*** READ THIS FIRST ***

You do not need any special software or terminal skills. Everything is set up in a web
browser at http://pi-star.local (default login pi-star / raspberry - change it).

1. WiFi: connect this Pi to your network BEFORE (or immediately after) first boot - either
   drop a wpa_supplicant.conf on this boot volume before powering up, or join the
   "Pi-Star-Setup" access point ~2 minutes after boot from your phone. The first boot needs
   internet ONCE to install the OLED screen support.
2. SET YOUR CALLSIGN + DMR ID on the dashboard's Configuration page. The modem services
   REFUSE TO START until you do - a built-in guard checks the callsign AND the DMR ID - so
   do this first. The full walkthrough (including BrandMeister + TGIF) is the SETUP.md file
   in the MortemHive repo.
3. The dependency install (on a single-core Zero) can take several MINUTES on first boot.
   A dark screen during that window is expected - it retries on every boot until it
   succeeds. Patience, not panic.

KEEP YOUR SETTINGS ACROSS RE-FLASHES: drop a mortemhive-settings.conf here
(callsign, DMR ID, Wi-Fi, BrandMeister/TGIF + dashboard passwords). It is applied
on first boot, then deleted. Make one from a working unit with
  sudo /opt/mortemhive/bin/mortemhive-settings-export.sh   (see README.md)

What you get: custom OLED dashboard (status / wifi / system / mascot screens, TX strip,
liveness comet), self-healing display setup (the custom dashboard ALWAYS wins over
MMDVMHost's stock screens), hardware watchdog + freeze-reaper shields, DMRGateway ready for
BrandMeister (TGIF ships disabled - switch it on in the browser, see the setup guide).
NOTE

echo "== [7/9] PII audit — LAST, over everything injected incl. boot =="
FILES=(
  "$WORK/root/etc/mmdvmhost" "$WORK/root/etc/dmrgateway" "$WORK/root/etc/aprsgateway"
  "$WORK/root/etc/wpa_supplicant/wpa_supplicant.conf"
  "$WORK/root/opt/mortemhive/bin/hotspot-oled-dash.py" "$WORK/root/opt/mortemhive/bin/hotspot-finish-setup.sh"
  "$WORK/root/opt/mortemhive/bin/hotspot-config-guard.sh"
  "$WORK/root/opt/mortemhive/bin/hotspot-display-assert.sh"
  "$WORK/root/etc/systemd/system/hotspot-oled.service" "$WORK/root/etc/systemd/system/hotspot-finish-setup.service"
  "$WORK/root/etc/systemd/system/hotspot-config-guard.service"
  "$WORK/root/opt/mortemhive/bin/mortemhive-settings.sh"
  "$WORK/root/opt/mortemhive/bin/mortemhive-settings-apply.py"
  "$WORK/root/opt/mortemhive/bin/mortemhive-settings-export.sh"
  "$WORK/root/etc/systemd/system/mortemhive-settings.service"
  "$WORK/root/etc/systemd/system/mmdvmhost.service.d/10-mortemhive-guard.conf"
  "$WORK/root/etc/systemd/system/mmdvmhost.service.d/20-mortemhive-oled.conf"
  "$WORK/root/etc/systemd/system/dmrgateway.service.d/10-mortemhive-guard.conf"
  "$WORK/root/etc/systemd/system.conf.d/watchdog.conf" "$WORK/root/etc/sysctl.d/99-wedge-autoreap.conf"
  "$WORK/boot/MORTEMHIVE-README.txt"
)
# content-scan exactly the files this kit installs (stock upstream files have
# public author credits that would false-positive); then sweep the WHOLE card
# for personal-looking file NAMES.
# A settings seed holds secrets and must never ship in the image.
for seed in "$WORK/boot/mortemhive-settings.conf" "$WORK/boot/firmware/mortemhive-settings.conf"; do
  [ -e "$seed" ] && { echo "PII AUDIT FAILED: settings seed present in the image: $seed"; exit 1; }
done
# v1.4: also content-scan every top-level text file on the FAT boot partition
# (where a user would drop wpa_supplicant.conf / mortemhive-settings.conf —
# neither may ever ship), and check callsign-shaped NAMES in the boot
# partition and the dirs MortemHive owns.
while IFS= read -r -d '' bf; do FILES+=("$bf"); done < <(find "$WORK/boot" -maxdepth 1 -type f \( -iname '*.txt' -o -iname '*.conf' \) -print0)
bash "$KIT/build/pii-audit.sh" "${FILES[@]}"
bash "$KIT/build/pii-audit.sh" --filename-only "$WORK/root" "$WORK/boot"
bash "$KIT/build/pii-audit.sh" --filename-only --generic-names "$WORK/boot" "$WORK/root/opt/mortemhive" "$WORK/root/etc/systemd/system"

echo "== [8/9] unmount + repack =="
sync
umount "$WORK/root"; umount "$WORK/boot"; losetup -d "$LOOP"; trap - EXIT
mv "$IMG" "$OUT.img"
rm -rf "$WORK"
echo "repacking (level 1)..."
OUT="$OUT" python3 - <<'PY'
import zipfile, os, time
name = os.environ["OUT"] + ".img"
z = os.environ["OUT"] + ".zip"
t0 = time.time()
with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as f:
    f.write(name)
print("zip done in %.0fs: %d bytes" % (time.time() - t0, os.path.getsize(z)))
PY

echo "== [9/9] hashes =="
sha256sum "$OUT.img" "$OUT.zip" > "$OUT.sha256"
cat "$OUT.sha256"
ls -lh "$OUT.img" "$OUT.zip"
echo "BUILD DONE"
