# MortemHive Hotspot — First-Time Setup

**You do not need to know what SSH is to set this up.** Everything here can be done in a web
browser — from a phone or a computer — at http://pi-star.local (default login: pi-star /
raspberry — change it). Each step shows the browser way first. The SSH version is at the bottom
for helpers; it is never required.

The dashboard has three areas you will use:

- **Configuration** — the main settings form (callsign, DMR master, display).
- **Expert** — browser-based file editors, including "Quick Edit" forms for MMDVMHost and
  DMR GW. These do the hard parts for you: they handle the read-only system disk and restart
  the services after saving.
- **Front page** — live status; scroll down to see network logins and service states.

If you can log into your home router in a browser, you can do everything on this page.

## 1. First boot

Connect WiFi first (or join the "Pi-Star-Setup" access point ~2 minutes after power-up). The
first boot needs internet once to install the OLED software — several minutes on a Zero, and it
retries on every boot until it succeeds. A dark screen during that window is normal.

## 2. Callsign + DMR ID (browser)

1. Open http://pi-star.local and log in.
2. On the **Configuration** page, enter your **Callsign** and **DMR ID** (register at
   radioid.net if you have not — free, tied to your license).
3. Click **Apply Changes**.

The image has a built-in **no-transmit guard**: the modem refuses to start while the station
identity is still a placeholder, so nothing transmits until this step is done. While it is not
configured, the OLED shows "SET CALLSIGN + ID" — that is expected, not a fault.

**What the guard checks (v1.4):** the Callsign and DMR ID on the Configuration page, plus any
DMR network you have *switched on* in DMRGateway — its `Id` must be your DMR ID (an extra
2-digit ESSID is fine) and its password must not still be `CHANGE_ME`. Networks that are
switched off (TGIF as shipped, XLX) are ignored, so there is nothing to hand-edit. If the modem
is held off, the OLED tells you why (for example `BM password not set`).

Also on the Configuration page: the **Radio/Modem** dropdown ("What kind of radio or modem
hardware do you have?"). Pick the entry matching your board — the common Zero-size MMDVM_HS_Hat
boards are "MMDVM_HS_Hat (DB9MAT & DF2ET) for Pi (GPIO)". Leaving it blank (or wrong) can have
the dashboard rewrite the modem port settings when you apply.

## 3. BrandMeister (browser)

1. Register at brandmeister.network, then open SelfCare and set a **Hotspot Security** entry.
2. In the Pi-Star dashboard: **Configuration** page -> **DMR Configuration** -> leave
   **DMR Master** set to **DMRGateway**. Do **not** pick a BrandMeister server in the DMR Master
   box — that bypasses DMRGateway, and the gateway then refuses to run.
3. In the separate **BrandMeister Master** box choose **BM_3102_United_States**, make sure
   BrandMeister is enabled, and put your Hotspot Security value in the **BrandMeister Password**
   box. Leave **DMR+** disabled.
4. Apply Changes.

Success check: the dashboard front page shows your network login status, and the OLED's bottom
line shows "NET✓" once things are up.

## 4. TGIF (browser, optional — it ships switched off)

1. Register at tgif.network and note your hotspot password from SelfCare.
2. In the dashboard, open **Expert** (top menu) -> under **Quick Edit** click **DMR GW**.
3. Click **Full Edit** (not Quick Edit) for DMR GW, find the section **[DMR Network 4]**
   (named `TGIF_Network`) and:
   - set **Enabled** to `1`,
   - put your TGIF hotspot password in the **Password** field,
   - set **Id** to your own DMR ID (the shipped placeholder `1234567` makes the
     no-transmit guard refuse the gateway, and the OLED names the network),
   - leave address and port as they are (they are pre-filled; port 62031).
4. Click **Save**. The editor restarts the gateway for you.

TGIF lives in `[DMR Network 4]` since v1.4: `[DMR Network 2]` belongs to the dashboard's DMR+
setting, and **Apply Changes** rewrites it — anything you put there gets replaced.

On the radio, TGIF talkgroups are dialed in the 7-digit form: TGIF 3157 -> 4003157.

## 5. The OLED dashboard

You should see a splash with your callsign, then rotating screens — status (last heard /
talkgroup), Wi-Fi (dBm / SSID / IP), system (temp / uptime / load), and the mascot screen —
with a small two-dot "comet" circling the top-right corner of every screen. If the comet
freezes, the Pi is struggling; that is its job.

### What the screen can show (mini glossary)

- `SET CALLSIGN + ID` — the unit is not configured yet (see section 2); it clears by itself
  once both are real.
- `Listening…` — configured; the modem is idle and waiting for activity.
- An inverted line such as `SET N1 PASSWORD`, `SET DMR ID`, `N1 ID MISMATCH` — the
  no-transmit guard is holding the modem off and this is why (the full text is in
  `/run/hotspot-guard.reason`). `BM_3102 LOGIN ✗` — the gateway's last login to that network
  failed (usually a wrong Hotspot Security password). `SEED ERR L12` — your
  `mortemhive-settings.conf` has a problem on line 12 and was not applied.
- `UV!` (bottom line / SYSTEM screen) — the Pi has seen under-voltage since boot. Use a better
  power supply or a shorter, thicker USB cable; low voltage causes random Wi-Fi and SD trouble.
- `NET✓` / `NET✗` (bottom line) — internet reachability, checked every ~20 seconds.
- `no signal?` (Wi-Fi screen) — the Wi-Fi chip has not joined a network yet.
- `1NET✓` / `2NET✓` or just `-` (top badge) — how many DMR networks are logged in; `-` until
  the first login. It fills in when BrandMeister/TGIF connect.
- A frozen comet dot — the Pi is struggling; it should keep circling.
- The custom dashboard works fine while the unit is offline (it just says so); everything
  clears on its own once WiFi and the network logins are in place.

This one is self-healing: the image keeps MMDVMHost's own display switched off, and if that
setting ever gets flipped by accident it is corrected automatically at the next MMDVMHost
restart. If you still see the stock "MMDVMHost" screens instead of the custom dashboard, the
browser fix takes a minute:

1. **Configuration** page -> MMDVMHost section -> **Display Type** dropdown -> set it to
   **None** — yes, None, even though your hat has an OLED. This setting means "let MMDVMHost
   paint the screen", and the custom dashboard paints it instead.
2. Apply Changes.

Garbled or shifted screen? That is the wrong panel type for your hat: **Expert** -> Quick Edit
-> **MMDVMHost** -> `[OLED]` section -> **Type**: `3` (SSD1306) or `6` (SH1106) -> Save.

## 6. If something looks wrong — before asking for help

- **Look at the OLED.** It is your status display: NET✓ / NET✗ (internet), signal dBm, IP,
  temperature, uptime. A photo of the screen usually says it all.
- **The dashboard front page** shows whether the DMR networks are logged in; scroll down for
  the service states.
- **In the browser, no terminal needed:** Expert -> Quick Edit -> **DMR GW** to see your
  networks and their enabled state; the Configuration page for callsign / master / display.
- Getting help is much faster with a small kit: a photo of the OLED, plus two browser
screenshots — the **front page**, and the **Configuration page's MMDVMHost section**
(that one shows your Display Type and which modes are on). Share these privately with
your helper only: they can show your callsign, your location, and network details —
before posting screenshots anywhere public, crop those out.

## 7. A word about "Apply Changes"

The Configuration page writes the config files from whatever its form currently shows. After
ANY **Apply Changes**, it is worth glancing at these three (all in the browser):

1. Configuration -> MMDVMHost section: **Display Type** is still **None**.
2. Expert -> Full Edit -> DMR GW: `[DMR Network 4]` (TGIF) still `Enabled=1` (if you use TGIF).
3. Configuration page: **DMR Master** is still **DMRGateway** and your Callsign / DMR ID are
   still real. If the modem is held off, the OLED shows the reason.

If any got reset, just set it back the same way and Save — that is all there is to it.

## 8. Over SSH (helpers only)

Everything above works in the browser; these blocks are for someone comfortable with a
terminal. SSH in as `pi-star` (default password `raspberry`), and remember the root filesystem
is read-only by design — remount around edits, as shown.

Fix the display setting (same as section 5, for scripts):

    sudo mount -o remount,rw /
    sudo sed -i 's/^Display=.*/Display=None/' /etc/mmdvmhost
    sudo sync; sudo mount -o remount,ro /
    sudo systemctl restart mmdvmhost hotspot-oled

Quick checks:

    for u in mmdvmhost dmrgateway hotspot-oled; do echo "$u: $(systemctl is-active $u)"; done
    grep -n "^Callsign=\|^Id=" /etc/mmdvmhost /etc/dmrgateway         # identity lines
    grep "^Display=" /etc/mmdvmhost                                    # want: Display=None
    /opt/mortemhive/bin/hotspot-config-guard.sh && echo CONFIGURED         # guard state
    cat /run/hotspot-guard.reason 2>/dev/null                          # why it is held off
    journalctl -u hotspot-oled -b --no-pager | tail -20                # dashboard log
    grep "Logged into the master" /var/log/pi-star/DMRGateway-*.log    # network logins

Panel present on the I2C bus (hardware sanity):

    sudo i2cdetect -y 1        # the OLED answers at 0x3C

## 9. Quick reference

- Default login: `pi-star` / `raspberry` at http://pi-star.local — change it.
- The no-transmit guard holds the modem off until Callsign and DMR ID are real. By design.
- BrandMeister: Configuration -> DMR Master = **DMRGateway**, BrandMeister Master =
  BM_3102_United_States + password. TGIF: Expert -> Full Edit -> DMR GW -> `[DMR Network 4]`. Display: Configuration -> MMDVMHost -> Display Type = None.
- Root filesystem is read-only by default; the Expert editors and this guide's blocks handle
  that for you.

73 — see you on the air.
