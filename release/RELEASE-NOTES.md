# MortemHive Hotspot v1.4

Flash-and-go Pi-Star SD image for **Raspberry Pi Zero W (v1.1) + MMDVM hat** (SSD1306 OLED).

## New in v1.4
- **Settings seed: settings survive a re-flash.** Drop `mortemhive-settings.conf` on the boot
  volume (callsign, DMR ID, Wi-Fi networks, BrandMeister/TGIF and dashboard passwords). It is
  applied on first boot before the modem starts, then deleted. A mistake in the file applies
  nothing and shows `SEED ERR L<line>` on the OLED. Make the file from a working unit with
  `mortemhive-settings-export.sh`. Never part of the image.
- **No-transmit guard hardened.** `systemctl reload` can no longer start the daemons past the
  guard (the stock `ExecReload` is cleared). Placeholders are matched case-insensitively
  (N0CALL, M1ABC, MT1998, YOUR_CALL), the DMR ID must be 7 digits, and only *enabled*
  DMRGateway networks are checked (Id must match; password must not be `CHANGE_ME`). Disabled
  TGIF/XLX sections no longer lock you out. The guard unit no longer starts MMDVMHost early.
- **TGIF moved to `[DMR Network 4]`** (still disabled). Network 2 is the dashboard's DMR+ slot,
  and Apply Changes used to overwrite TGIF there.
- **SETUP fixed:** keep DMR Master = DMRGateway; pick BM_3102_United_States in the separate
  BrandMeister Master box. Choosing BrandMeister as *DMR Master* silently bypassed DMRGateway.
- **OLED:** tells you why it isn't transmitting (guard reason / seed error / gateway login
  failure), shows `UV!` on under-voltage, picks up callsign/ID/frequency changes without a
  reboot, reads the frequency from the config, shows private calls (Parrot), keeps the TX
  strip up for the whole over (cap 180 s), never stalls the comet on a dead network, and is
  repainted after every MMDVMHost start.
- **Our scripts moved to `/opt/mortemhive/bin`.** `/usr/local/sbin` is Pi-Star's own git
  checkout, pulled nightly.
- **Kernel held** (`apt-mark hold raspberrypi-kernel raspberrypi-bootloader`).
- **First-boot finisher** now really disables itself (it used to try while `/` was read-only).
- **deploy script:** safe to re-run. It keeps configured radio configs (`FRESH=1` to replace,
  with a one-time backup) and existing Wi-Fi networks. The password goes via `sshpass -e`, the
  dead bullseye-backports line is commented out, and failures are loud.
- **Display assert** only acts while the custom dashboard is enabled, touches only
  `[General]`, and is serialised with a lock.
- **Wi-Fi extras:** netwatch no longer reboots after roaming / during DHCP. It accepts gateways
  that drop ping and recovers with `wpa_cli reconfigure` + `dhcpcd -n`.
- **PII audit:** read errors fail the build. It adds Wi-Fi SSID, DMR ID, 3-decimal coordinate
  and international callsign rules, checks file names and the boot partition, and prints
  `path:line` only.
- **Build:** a single `VERSION` file; the base ZIP must match `build/base-image.sha256`.
- `tests/run-tests.sh`: local fixtures for the guard, display assert and settings seed.

## Upgrading from v1.3 with the deploy script
Re-run `deploy/deploy-to-fresh-pistar.sh <ip>`. Your radio configs are kept, so move a TGIF
setup from `[DMR Network 2]` to `[DMR Network 4]` yourself (Expert -> Full Edit -> DMR GW).
Old copies of our scripts in `/usr/local/sbin` are removed.

## Base
- **Pi-Star 4.2.3 / kernel 5.10.103**, which predates CVE-2026-31648 (unchanged).
- Pinned deps unchanged: luma.oled 3.16.0 / luma.core 2.6.0 / pillow 11.2.1 / smbus2 0.6.1 / RPi.GPIO 0.7.0.

**Flash:** Raspberry Pi Imager -> Use custom -> `MORTEMHIVE-Hotspot-v1.4.zip`
**Verify:** `MORTEMHIVE-Hotspot-v1.4.sha256` next to this release.

---

# MortemHive Hotspot v1.3

Flash-and-go Pi-Star SD image for **Raspberry Pi Zero W (v1.1) + MMDVM hat** (SSD1306 OLED).

## New in v1.3
- **Self-healing display** — MMDVMHost's own screen output is re-asserted to `None` before every
  MMDVMHost start, so the custom dashboard can never be covered by MMDVMHost's stock screens —
  not even by the Pi-Star dashboard's "Apply Changes". (Opt-out: disable the `hotspot-oled`
  service and the image leaves your display choice alone.)
- **Bulletproof first-boot installer** — found by our first community flasher and fixed the same
  day: the v1.2 installer could not install the OLED software (it assumed `pip3` existed and its
  pip invocation passed quoted arguments). It now installs `python3-pip` itself, uses clean bare
  package names, and still retries on every boot until the software is actually importable.
- **Browser-first setup guide (SETUP.md)** — every step now has a no-terminal path; the Pi-Star
  "Expert" Quick Edit editors handle the read-only disk and service restarts. SSH moved to a
  helper appendix; nobody needs to know what SSH is to get on the air.
- **Screen-state glossary** — every message the OLED can display is documented (`SET CALLSIGN + ID`,
  `NET✓/NET✗`, `no signal?`, the network badge), so users can read their own screen and send a
  photo instead of a puzzle.

## Carried from v1.2
- **Watchdog-proof no-transmit guard** — the modem refuses to start while the callsign or DMR ID
  is a stock placeholder, even against Pi-Star's own service watchdog.
- **Hardened PII audit**; TGIF ships disabled; BrandMeister needs your password; FM sample cleared.
- **Pinned deps**: luma.oled 3.16.0 / luma.core 2.6.0 / pillow 11.2.1 / smbus2 0.6.1 / RPi.GPIO 0.7.0.

## Base
- **Pi-Star 4.2.3 / kernel 5.10.103** — predates CVE-2026-31648
- Custom OLED dashboard (status / wi-fi / system / mascot screens, inverted TX strip, liveness comet)
- Reliability shields armed (hardware watchdog + freeze-reaper)

**Flash:** Raspberry Pi Imager -> Use custom -> `MORTEMHIVE-Hotspot-v1.3.zip`
**Verify:** `MORTEMHIVE-Hotspot-v1.3.sha256` next to this release.
**First boot:** connect Wi-Fi first (or join Pi-Star-Setup), let the install finish (minutes),
then set your callsign + DMR ID at http://pi-star.local — until then the guard refuses to start
the modem.
