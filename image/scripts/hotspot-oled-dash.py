#!/usr/bin/env python3
# hotspot-oled-dash.py — MortemHive Hotspot: live dashboard for the MMDVM hat OLED.
# v1.8 (MortemHive v1.5): rendering redesign. Embedded 1-bit bitmap fonts as code
#   tables (5x7 body, 7x12 condensed display, 3x5 micro labels, 9x20 clock digits;
#   DejaVu only as per-glyph fallback), 8-px baseline grid with 2-px margins,
#   header no longer inverted (inversion = alerts only), NET✗/UV! as inverted
#   footer chips, Wi-Fi signal bars, 3-column vitals. Log parsing, guard
#   reasons, undervoltage, settings and systemd behaviour unchanged.
#   Previews: tools/render-previews.py.
# v1.7 (MortemHive v1.4): identity + FREQ refresh when /etc/mmdvmhost changes
#   (Apply Changes no longer needs a reboot to clear 'SET CALLSIGN + ID');
#   FREQ from [Info] RXFrequency; private calls (e.g. Parrot 9990) shown;
#   TX strip held from voice header to end-of-transmission (cap 180 s);
#   reachability check runs in a background thread (comet never blocks);
#   log parses cached by (st_size, st_mtime_ns); lenient configparser.
#   "Why it isn't transmitting": the status screen shows the guard's reason
#   (/run/hotspot-guard.reason), a settings-seed error, or the last DMRGateway
#   login failure. Under-voltage badge "UV!" from vcgencmd get_throttled
#   (bit 0 = now, bit 16 = since boot), checked at most every 60 s.
# v1.6: 'SET CALLSIGN + ID' now also triggers while the DMR Id is still the
#   stock placeholder (1234567) - mirrors hotspot-config-guard's checks.
# v1.5: shows 'SET CALLSIGN + ID' until the unit is configured
#   (pairs with hotspot-config-guard, which holds the transmitter until
#   a real callsign is set in the Pi-Star dashboard).
# v1.4 (MortemHive community edition): callsign + DMR ID are read from /etc/mmdvmhost
#   at startup (configure via the Pi-Star dashboard); splash shows your callsign;
#   greeting genericized. No personal data baked in.
# v1.2 (2026-10-05): idle carousel (status -> wifi -> vitals),
#   TGNAMES (TG names in activity line), TX inverted highlight when transmitting,
#   Wi-Fi dBm + SSID.
# v1.3.1: header badge auto-shrinks (2NET✓ -> 2N✓ -> ✓) so it can never
#   collide with the callsign.
# v1.3: liveness comet — 2 dots rotating in the top-right corner, advancing every
#   0.5s (redraw loop sped to 0.5s for smooth continuous motion; full circle ~3s).
# v1.2.2: fit-aware truncation — activity/Last lines can never collide with the
#   right-side BER/IP (fixes the 'squished' look); longer TG names handled.
# v1.2.1: fix RE_VOICE group indices (IndexError froze the panel on the first voice
#   header); parse log timestamps as UTC (negative age kept it stuck 'live');
#   numeric DMR IDs now resolve to callsigns via DMRIds.dat (TSV, cached).
# v1.1 (2026-10-02): select newest MMDVM/DMRGateway log by mtime (UTC naming).
# Deployed as /opt/mortemhive/bin/hotspot-oled-dash.py, systemd unit hotspot-oled.service.
# Panel class from /etc/mmdvmhost [OLED] Type (3 = SSD1306, 6 = SH1106).
import configparser
import glob
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont
from luma.core.interface.serial import i2c
from luma.oled.device import ssd1306, sh1106

CONFIG = "/etc/mmdvmhost"
LOGDIR = "/var/log/pi-star"
PLACEHOLDER_CALLS = ("", "N0CALL", "M1ABC", "MT1998", "YOUR_CALL")


def read_ini(path):
    """Lenient INI read: Pi-Star files can carry duplicate keys and '%' values."""
    cfg = configparser.ConfigParser(strict=False, interpolation=None)
    cfg.optionxform = str
    try:
        cfg.read(path)
    except Exception:
        pass
    return cfg


def _read_identity():
    """Callsign, DMR ID, FREQ from /etc/mmdvmhost (set via the Pi-Star dashboard)."""
    cfg = read_ini(CONFIG)
    cs = (cfg.get("General", "Callsign", fallback="") or "").strip().strip('"').upper() or "N0CALL"
    did = (cfg.get("General", "Id", fallback="") or "").strip().strip('"')
    rx = (cfg.get("Info", "RXFrequency", fallback="") or "").strip().strip('"')
    freq = "%.4f" % (int(rx) / 1e6) if rx.isdigit() and int(rx) > 0 else "---.----"
    return cs, did, freq


def _configured(cs, did):
    """True when a real station identity is set (mirrors hotspot-config-guard)."""
    return cs not in PLACEHOLDER_CALLS and bool(re.fullmatch(r"\d{7}", did)) and did != "1234567"


CALLSIGN, DMR_ID, FREQ = _read_identity()
CONFIGURED = _configured(CALLSIGN, DMR_ID)
_CFG_STAMP = None


def refresh_identity():
    """Re-read identity when /etc/mmdvmhost changes (cheap: one stat per frame)."""
    global CALLSIGN, DMR_ID, FREQ, CONFIGURED, _CFG_STAMP
    try:
        st = os.stat(CONFIG)
        stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        stamp = None
    if stamp == _CFG_STAMP:
        return
    _CFG_STAMP = stamp
    CALLSIGN, DMR_ID, FREQ = _read_identity()
    CONFIGURED = _configured(CALLSIGN, DMR_ID)
    _ID_CACHE.clear()

FONT_DIR = "/usr/share/fonts/truetype/dejavu"
IDLE_ROTATE_AFTER = 60
CAROUSEL_PERIOD = 8

TG_NAMES = {
    # BrandMeister
    "91": "Worldwide", "93": "N. America", "3100": "USA", "3112": "Florida",
    "31665": "Mothership", "9990": "Parrot",
    # TGIF (RF uses the 4-prefix form)
    "4003157": "Jax Mesh", "4003158": "N.FL AR", "4003160": "FL Open",
    "40031665": "Mothership", "40023456": "Coast2Coast", "400113": "Worldwide",
    "400110": "N. America", "400130": "SKYWARN", "400103": "TAC 1",
    "400104": "TAC 2", "400105": "TAC 3", "400850": "Panhandle",
    "4009990": "Parrot", "4003100": "USA",
}

RE_MODE = re.compile(r"Mode set to (\w+)")
# group 1 = source, group 2 = destination (talkgroup OR private-call target)
RE_VOICE = re.compile(r"received (?:RF|network) (?:voice )?header from (\S+) to (?:TG )?(\S+)")
RE_END = re.compile(r"(?:received (?:RF|network) end of (?:voice )?transmission"
                    r"|(?:RF|network) (?:voice )?transmission lost"
                    r"|network watchdog has expired)")
RE_TS = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
TX_CAP = 180  # s; MMDVMHost's default timeout — a strip never sticks longer
RE_BER = re.compile(r"BER: ([\d.]+)%(?:, RSSI: (-?\d+))?")

# ---------------------------------------------------------------------------
# Pixel type system (v1.8). Every glyph below is authored on the pixel grid,
# so text is crisp on a 1-bit panel (TrueType thresholded to "1" mode turns
# mushy at 10-13 px). Rows run top -> bottom; '#' = lit. Row 0 is the cap
# line; the baseline is row cap-1; extra rows are descenders. Widths vary
# (proportional letters) but digits are tabular within each face.
# DejaVu is only a per-glyph fallback for characters not in a table
# (e.g. an SSID with accents) — it is never the primary face.
# ---------------------------------------------------------------------------

FONT_BODY = {  # 5x7 body face; rows top->bottom, row 6 = baseline, rows 7-8 = descenders
    ' ': '...|...|...|...|...|...|...',
    'A': '.###.|#...#|#...#|#####|#...#|#...#|#...#',
    'B': '####.|#...#|#...#|####.|#...#|#...#|####.',
    'C': '.###.|#...#|#....|#....|#....|#...#|.###.',
    'D': '####.|#...#|#...#|#...#|#...#|#...#|####.',
    'E': '#####|#....|#....|####.|#....|#....|#####',
    'F': '#####|#....|#....|####.|#....|#....|#....',
    'G': '.###.|#...#|#....|#.###|#...#|#...#|.####',
    'H': '#...#|#...#|#...#|#####|#...#|#...#|#...#',
    'I': '###|.#.|.#.|.#.|.#.|.#.|###',
    'J': '....#|....#|....#|....#|....#|#...#|.###.',
    'K': '#...#|#..#.|#.#..|##...|#.#..|#..#.|#...#',
    'L': '#....|#....|#....|#....|#....|#....|#####',
    'M': '#...#|##.##|#.#.#|#.#.#|#...#|#...#|#...#',
    'N': '#...#|#...#|##..#|#.#.#|#..##|#...#|#...#',
    'O': '.###.|#...#|#...#|#...#|#...#|#...#|.###.',
    'P': '####.|#...#|#...#|####.|#....|#....|#....',
    'Q': '.###.|#...#|#...#|#...#|#.#.#|#..#.|.##.#',
    'R': '####.|#...#|#...#|####.|#.#..|#..#.|#...#',
    'S': '.####|#....|#....|.###.|....#|....#|####.',
    'T': '#####|..#..|..#..|..#..|..#..|..#..|..#..',
    'U': '#...#|#...#|#...#|#...#|#...#|#...#|.###.',
    'V': '#...#|#...#|#...#|#...#|#...#|.#.#.|..#..',
    'W': '#...#|#...#|#...#|#.#.#|#.#.#|#.#.#|.#.#.',
    'X': '#...#|#...#|.#.#.|..#..|.#.#.|#...#|#...#',
    'Y': '#...#|#...#|.#.#.|..#..|..#..|..#..|..#..',
    'Z': '#####|....#|...#.|..#..|.#...|#....|#####',
    '0': '.###.|#...#|#..##|#.#.#|##..#|#...#|.###.',
    '1': '..#..|.##..|..#..|..#..|..#..|..#..|.###.',
    '2': '.###.|#...#|....#|...#.|..#..|.#...|#####',
    '3': '#####|...#.|..#..|...#.|....#|#...#|.###.',
    '4': '...#.|..##.|.#.#.|#..#.|#####|...#.|...#.',
    '5': '#####|#....|####.|....#|....#|#...#|.###.',
    '6': '..##.|.#...|#....|####.|#...#|#...#|.###.',
    '7': '#####|....#|...#.|..#..|.#...|.#...|.#...',
    '8': '.###.|#...#|#...#|.###.|#...#|#...#|.###.',
    '9': '.###.|#...#|#...#|.####|....#|...#.|.##..',
    'a': '.....|.....|.###.|....#|.####|#...#|.####',
    'b': '#....|#....|#.##.|##..#|#...#|#...#|####.',
    'c': '.....|.....|.###.|#....|#....|#...#|.###.',
    'd': '....#|....#|.##.#|#..##|#...#|#...#|.####',
    'e': '.....|.....|.###.|#...#|#####|#....|.###.',
    'f': '..##|.#..|.#..|####|.#..|.#..|.#..',
    'g': '.....|.....|.####|#...#|#...#|#...#|.####|....#|.###.',
    'h': '#....|#....|#.##.|##..#|#...#|#...#|#...#',
    'i': '.#.|...|##.|.#.|.#.|.#.|###',
    'j': '...#|....|..##|...#|...#|...#|...#|#..#|.##.',
    'k': '#...|#...|#..#|#.#.|##..|#.#.|#..#',
    'l': '##.|.#.|.#.|.#.|.#.|.#.|###',
    'm': '.....|.....|##.#.|#.#.#|#.#.#|#.#.#|#.#.#',
    'n': '.....|.....|#.##.|##..#|#...#|#...#|#...#',
    'o': '.....|.....|.###.|#...#|#...#|#...#|.###.',
    'p': '.....|.....|####.|#...#|#...#|#...#|####.|#....|#....',
    'q': '.....|.....|.####|#...#|#...#|#...#|.####|....#|....#',
    'r': '.....|.....|#.##.|##..#|#....|#....|#....',
    's': '.....|.....|.####|#....|.###.|....#|####.',
    't': '.#..|.#..|####|.#..|.#..|.#.#|..#.',
    'u': '.....|.....|#...#|#...#|#...#|#..##|.##.#',
    'v': '.....|.....|#...#|#...#|#...#|.#.#.|..#..',
    'w': '.....|.....|#...#|#...#|#.#.#|#.#.#|.#.#.',
    'x': '.....|.....|#...#|.#.#.|..#..|.#.#.|#...#',
    'y': '.....|.....|#...#|#...#|#...#|#...#|.####|....#|.###.',
    'z': '.....|.....|#####|...#.|..#..|.#...|#####',
    '.': '..|..|..|..|..|##|##',
    ',': '..|..|..|..|..|.#|.#|#.',
    ':': '..|..|##|##|..|##|##',
    ';': '..|..|.#|.#|..|.#|.#|#.',
    '!': '#|#|#|#|#|.|#',
    '?': '.###.|#...#|....#|...#.|..#..|.....|..#..',
    "'": '#|#|.|.|.|.|.',
    '"': '#.#|#.#|...|...|...|...|...',
    '`': '#.|.#|..|..|..|..|..',
    '-': '....|....|....|####|....|....|....',
    '_': '.....|.....|.....|.....|.....|.....|#####',
    '+': '.....|..#..|..#..|#####|..#..|..#..|.....',
    '=': '.....|.....|#####|.....|#####|.....|.....',
    '*': '.....|..#..|#.#.#|.###.|#.#.#|..#..|.....',
    '/': '....#|....#|...#.|..#..|.#...|#....|#....',
    '\\': '#....|#....|.#...|..#..|...#.|....#|....#',
    '|': '#|#|#|#|#|#|#',
    '(': '..#|.#.|#..|#..|#..|.#.|..#',
    ')': '#..|.#.|..#|..#|..#|.#.|#..',
    '[': '##|#.|#.|#.|#.|#.|##',
    ']': '##|.#|.#|.#|.#|.#|##',
    '{': '..#|.#.|.#.|#..|.#.|.#.|..#',
    '}': '#..|.#.|.#.|..#|.#.|.#.|#..',
    '<': '...#|..#.|.#..|#...|.#..|..#.|...#',
    '>': '#...|.#..|..#.|...#|..#.|.#..|#...',
    '#': '.#.#.|.#.#.|#####|.#.#.|#####|.#.#.|.#.#.',
    '%': '##..#|##..#|...#.|..#..|.#...|#..##|#..##',
    '&': '.##..|#..#.|#.#..|.#...|#.#.#|#..#.|.##.#',
    '@': '.###.|#...#|#.###|#.#.#|#.###|#....|.###.',
    '$': '..#..|.####|#.#..|.###.|..#.#|####.|..#..',
    '^': '..#..|.#.#.|#...#|.....|.....|.....|.....',
    '~': '.....|.....|.#...|#.#.#|...#.|.....|.....',
    "\u2192": '.....|..#..|...#.|#####|...#.|..#..|.....',
    "\u2713": '.....|....#|...##|#.##.|###..|.#...|.....',
    "\u2717": '.....|##.##|.###.|..#..|.###.|##.##|.....',
    "\u25cf": '.....|.###.|#####|#####|#####|.###.|.....',
    "\u2665": '.....|##.##|#####|#####|.###.|..#..|.....',
    "\u2026": '.....|.....|.....|.....|.....|.....|#.#.#',
    "\u00b0": '.#.|#.#|.#.|...|...|...|...',
    "\u00b7": '..|..|..|##|##|..|..',
}

FONT_MICRO = {  # 3x5 uppercase micro-labels (M/N/W widened)
    ' ': '..|..|..|..|..',
    'A': '.#.|#.#|###|#.#|#.#',
    'B': '##.|#.#|##.|#.#|##.',
    'C': '.##|#..|#..|#..|.##',
    'D': '##.|#.#|#.#|#.#|##.',
    'E': '###|#..|##.|#..|###',
    'F': '###|#..|##.|#..|#..',
    'G': '.##|#..|#.#|#.#|.##',
    'H': '#.#|#.#|###|#.#|#.#',
    'I': '###|.#.|.#.|.#.|###',
    'J': '..#|..#|..#|#.#|.#.',
    'K': '#.#|#.#|##.|#.#|#.#',
    'L': '#..|#..|#..|#..|###',
    'M': '#...#|##.##|#.#.#|#...#|#...#',
    'N': '#..#|##.#|#.##|#..#|#..#',
    'O': '.#.|#.#|#.#|#.#|.#.',
    'P': '##.|#.#|##.|#..|#..',
    'Q': '.#.|#.#|#.#|##.|.##',
    'R': '##.|#.#|##.|#.#|#.#',
    'S': '.##|#..|.#.|..#|##.',
    'T': '###|.#.|.#.|.#.|.#.',
    'U': '#.#|#.#|#.#|#.#|###',
    'V': '#.#|#.#|#.#|#.#|.#.',
    'W': '#...#|#...#|#.#.#|##.##|#...#',
    'X': '#.#|#.#|.#.|#.#|#.#',
    'Y': '#.#|#.#|.#.|.#.|.#.',
    'Z': '###|..#|.#.|#..|###',
    '0': '###|#.#|#.#|#.#|###',
    '1': '.#.|##.|.#.|.#.|###',
    '2': '##.|..#|.#.|#..|###',
    '3': '##.|..#|.#.|..#|##.',
    '4': '#.#|#.#|###|..#|..#',
    '5': '###|#..|##.|..#|##.',
    '6': '.##|#..|###|#.#|###',
    '7': '###|..#|.#.|.#.|.#.',
    '8': '###|#.#|###|#.#|###',
    '9': '###|#.#|###|..#|##.',
    '.': '.|.|.|.|#',
    ':': '.|#|.|#|.',
    '-': '...|...|###|...|...',
    '/': '..#|..#|.#.|#..|#..',
    '%': '#.#|..#|.#.|#..|#.#',
    '+': '...|.#.|###|.#.|...',
    '!': '#|#|#|.|#',
    "\u00b0": '###|#.#|###|...|...',
    "'": '#|#|.|.|.',
}

FONT_DISPLAY = {  # 7x12 condensed display cut: 2-px stems, slashed zero
    ' ': '....|....|....|....|....|....|....|....|....|....|....|....',
    'A': '.#####.|#######|##...##|##...##|##...##|##...##|#######|#######|##...##|##...##|##...##|##...##',
    'B': '######.|#######|##...##|##...##|##...##|######.|######.|##...##|##...##|##...##|#######|######.',
    'C': '.#####.|#######|##...##|##.....|##.....|##.....|##.....|##.....|##.....|##...##|#######|.#####.',
    'D': '######.|#######|##...##|##...##|##...##|##...##|##...##|##...##|##...##|##...##|#######|######.',
    'E': '#######|#######|##.....|##.....|##.....|######.|######.|##.....|##.....|##.....|#######|#######',
    'F': '#######|#######|##.....|##.....|##.....|######.|######.|##.....|##.....|##.....|##.....|##.....',
    'G': '.#####.|#######|##...##|##.....|##.....|##.####|##.####|##...##|##...##|##...##|#######|.#####.',
    'H': '##...##|##...##|##...##|##...##|##...##|#######|#######|##...##|##...##|##...##|##...##|##...##',
    'I': '##|##|##|##|##|##|##|##|##|##|##|##',
    'J': '.....##|.....##|.....##|.....##|.....##|.....##|.....##|.....##|.....##|##...##|#######|.#####.',
    'K': '##...##|##...##|##..##.|##..##.|##.##..|####...|####...|##.##..|##..##.|##..##.|##...##|##...##',
    'L': '##.....|##.....|##.....|##.....|##.....|##.....|##.....|##.....|##.....|##.....|#######|#######',
    'M': '##...##|###.###|#######|##.#.##|##.#.##|##...##|##...##|##...##|##...##|##...##|##...##|##...##',
    'N': '##...##|###..##|###..##|####.##|##.#.##|##.#.##|##.#.##|##.#.##|##.####|##..###|##..###|##...##',
    'O': '.#####.|#######|##...##|##...##|##...##|##...##|##...##|##...##|##...##|##...##|#######|.#####.',
    'P': '######.|#######|##...##|##...##|##...##|#######|######.|##.....|##.....|##.....|##.....|##.....',
    'Q': '.#####.|#######|##...##|##...##|##...##|##...##|##...##|##...##|##.#.##|##..###|#######|.###.##',
    'R': '######.|#######|##...##|##...##|##...##|#######|######.|##..##.|##..##.|##...##|##...##|##...##',
    'S': '.#####.|#######|##...##|##.....|##.....|######.|.######|.....##|.....##|##...##|#######|.#####.',
    'T': '######|######|..##..|..##..|..##..|..##..|..##..|..##..|..##..|..##..|..##..|..##..',
    'U': '##...##|##...##|##...##|##...##|##...##|##...##|##...##|##...##|##...##|##...##|#######|.#####.',
    'V': '##...##|##...##|##...##|##...##|##...##|##...##|##...##|.##.##.|.##.##.|.##.##.|..###..|..###..',
    'W': '##...##|##...##|##...##|##...##|##...##|##...##|##...##|##.#.##|##.#.##|#######|###.###|##...##',
    'X': '##...##|##...##|.##.##.|.##.##.|..###..|..###..|..###..|..###..|.##.##.|.##.##.|##...##|##...##',
    'Y': '##...##|##...##|##...##|.##.##.|.##.##.|..###..|..###..|..###..|..###..|..###..|..###..|..###..',
    'Z': '#######|#######|.....##|....##.|....##.|...##..|..##...|.##....|.##....|##.....|#######|#######',
    '0': '.#####.|#######|##...##|##..###|##..###|##.#.##|##.#.##|###..##|###..##|##...##|#######|.#####.',
    '1': '...##..|..###..|.####..|##.##..|...##..|...##..|...##..|...##..|...##..|...##..|#######|#######',
    '2': '.#####.|#######|##...##|.....##|.....##|....###|..####.|.###...|###....|##.....|#######|#######',
    '3': '.#####.|#######|##...##|.....##|.....##|..####.|..#####|.....##|.....##|##...##|#######|.#####.',
    '4': '##...##|##...##|##...##|##...##|##...##|##...##|#######|#######|.....##|.....##|.....##|.....##',
    '5': '#######|#######|##.....|##.....|######.|#######|.....##|.....##|.....##|##...##|#######|.#####.',
    '6': '.#####.|#######|##...##|##.....|##.....|######.|#######|##...##|##...##|##...##|#######|.#####.',
    '7': '#######|#######|.....##|.....##|....##.|....##.|...##..|...##..|..##...|..##...|..##...|..##...',
    '8': '.#####.|#######|##...##|##...##|##...##|.#####.|#######|##...##|##...##|##...##|#######|.#####.',
    '9': '.#####.|#######|##...##|##...##|##...##|#######|.######|.....##|.....##|##...##|#######|.#####.',
    '-': '.....|.....|.....|.....|.....|#####|#####|.....|.....|.....|.....|.....',
    '.': '..|..|..|..|..|..|..|..|..|..|##|##',
    ':': '..|..|..|##|##|..|..|..|##|##|..|..',
    '/': '....##|....##|...##.|...##.|...##.|..##..|..##..|.##...|.##...|.##...|##....|##....',
    '!': '##|##|##|##|##|##|##|##|..|..|##|##',
}

FONT_BIG = {  # 9x20 tabular clock digits: 3-px stems, 2-px bars
    '0': '.#######.|#########|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|#########|.#######.',
    '1': '...###...|..####...|.#####...|##.###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|.#######.|.#######.',
    '2': '.#######.|#########|###...###|......###|......###|......###|......###|......###|.....####|..######.|.######..|####.....|###......|###......|###......|###......|###......|###......|#########|#########',
    '3': '.#######.|#########|###...###|......###|......###|......###|......###|......###|......###|..######.|..#######|......###|......###|......###|......###|......###|......###|###...###|#########|.#######.',
    '4': '###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|###...###|#########|#########|......###|......###|......###|......###|......###|......###|......###|......###|......###',
    '5': '#########|#########|###......|###......|###......|###......|###......|###......|###......|########.|#########|......###|......###|......###|......###|......###|......###|###...###|#########|.#######.',
    '6': '.#######.|#########|###...###|###......|###......|###......|###......|###......|###......|########.|#########|###...###|###...###|###...###|###...###|###...###|###...###|###...###|#########|.#######.',
    '7': '#########|#########|......###|......###|.....###.|.....###.|.....###.|.....###.|....###..|....###..|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...|...###...',
    '8': '.#######.|#########|###...###|###...###|###...###|###...###|###...###|###...###|###...###|.#######.|.#######.|###...###|###...###|###...###|###...###|###...###|###...###|###...###|#########|.#######.',
    '9': '.#######.|#########|###...###|###...###|###...###|###...###|###...###|###...###|###...###|#########|.########|......###|......###|......###|......###|......###|......###|###...###|#########|.#######.',
    ':': '...|...|...|...|...|###|###|###|...|...|...|...|...|###|###|###|...|...|...|...',
}

def panel_device():
    t = 6
    try:
        t = read_ini(CONFIG).getint("OLED", "Type", fallback=6)
    except Exception:
        pass
    serial = i2c(port=1, address=0x3C)
    if t == 3:
        dev = ssd1306(serial, width=128, height=64)
    else:
        dev = sh1106(serial, width=128, height=64)
    dev.cleanup = lambda: None
    return dev, t


def tail_lines(path, n=80):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            block = min(size, 24000)
            f.seek(size - block)
            data = f.read().decode("utf-8", errors="replace")
        return data.splitlines()[-n:]
    except Exception:
        return []


def newest_log(name):
    files = glob.glob(os.path.join(LOGDIR, name + "-*.log"))
    best, best_t = None, -1.0
    for f in files:
        try:
            t = os.path.getmtime(f)
        except OSError:
            continue
        if t > best_t:
            best, best_t = f, t
    return best


_NET_CACHE = {"ip": "0.0.0.0", "online": True}
_WIFI_CACHE = {"dbm": None, "ssid": "?", "t": 0.0}
_VITAL_CACHE = {"temp": "--", "t": 0.0}


def _net_worker():
    """Background reachability + IP probe every 20 s. A TCP connect (not ICMP,
    which some networks drop) with a hard timeout; the render loop only ever
    reads the cached result, so the comet never stalls on a dead network."""
    while True:
        ip = "0.0.0.0"
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("1.1.1.1", 53))  # UDP connect: no packet sent
                ip = s.getsockname()[0]
        except Exception:
            pass
        online = False
        if ip != "0.0.0.0":
            try:
                socket.create_connection(("1.1.1.1", 53), timeout=3).close()
                online = True
            except Exception:
                online = False
        _NET_CACHE.update({"ip": ip, "online": online})
        time.sleep(20)


def start_net_worker():
    threading.Thread(target=_net_worker, name="netprobe", daemon=True).start()


def get_net_info():
    return _NET_CACHE["ip"], _NET_CACHE["online"]


def get_wifi():
    now = time.time()
    if now - _WIFI_CACHE["t"] > 60:
        dbm = None
        ssid = "?"
        try:
            with open("/proc/net/wireless") as f:
                for line in f:
                    if line.strip().startswith("wlan0"):
                        parts = line.split()
                        dbm = int(float(parts[3].rstrip(".")))
                        break
        except Exception:
            pass
        try:
            out = subprocess.check_output(["wpa_cli", "-i", "wlan0", "status"],
                                          stderr=subprocess.DEVNULL, timeout=5).decode()
            for line in out.splitlines():
                if line.startswith("ssid="):
                    ssid = line.split("=", 1)[1]
                    break
        except Exception:
            pass
        _WIFI_CACHE.update({"dbm": dbm, "ssid": ssid, "t": now})
    return _WIFI_CACHE["dbm"], _WIFI_CACHE["ssid"]


def get_temp():
    now = time.time()
    if now - _VITAL_CACHE["t"] > 10:
        try:
            out = subprocess.check_output(["vcgencmd", "measure_temp"],
                                          stderr=subprocess.DEVNULL, timeout=5).decode()
            _VITAL_CACHE["temp"] = out.strip().replace("temp=", "").replace("'C", "")
        except Exception:
            pass
        _VITAL_CACHE["t"] = now
    return _VITAL_CACHE["temp"]


def get_uptime():
    try:
        with open("/proc/uptime") as fh:
            seconds = int(float(fh.read().split()[0]))
        days, rem = divmod(seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes = rem // 60
        if days:
            return "%dd %dh" % (days, hours)
        return "%dh %dm" % (hours, minutes)
    except Exception:
        return "--"


_SPECIAL = {}  # optional manual ID overrides, e.g. {"1234567": "N0CALL"}
_ID_CACHE = {}


def resolve_id(num):
    """Numeric DMR ID -> callsign via DMRIds.dat (TSV, cached); local overrides win."""
    if not re.fullmatch(r"\d{4,7}", num):
        return None
    if DMR_ID and num == DMR_ID:
        return CALLSIGN
    if num in _SPECIAL:
        return _SPECIAL[num]
    if num in _ID_CACHE:
        return _ID_CACHE[num]
    call = None
    try:
        out = subprocess.run(
            ["grep", "-m1", "^" + num + "\t", "/usr/local/etc/DMRIds.dat"],
            capture_output=True, timeout=5).stdout.decode()
        if out:
            parts = out.strip().split("\t")
            if len(parts) >= 2:
                call = parts[1].strip().upper() or None
    except Exception:
        pass
    _ID_CACHE[num] = call
    return call


_LOG_CACHE = {}


def _cached(path, n, fn):
    """Parse the tail of `path` with fn(lines) only when the file changed,
    keyed by (path, st_size, st_mtime_ns)."""
    if not path:
        return fn([])
    try:
        st = os.stat(path)
        key = (path, st.st_size, st.st_mtime_ns)
    except OSError:
        return fn([])
    hit = _LOG_CACHE.get(n)
    if hit and hit[0] == key:
        return hit[1]
    res = fn(tail_lines(path, n))
    _LOG_CACHE[n] = (key, res)
    return res


def _log_ts(ln):
    m = RE_TS.search(ln)
    if not m:
        return None
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc).timestamp()


def _parse_mmdvm(lines):
    r = {"mode": "?", "tg": None, "src": None, "start": None, "open": False,
         "ber": None, "rssi": None}
    for ln in lines:
        try:
            m = RE_MODE.search(ln)
            if m:
                r["mode"] = m.group(1)
            m = RE_VOICE.search(ln)
            if m:
                r["src"], r["tg"] = m.group(1), m.group(2).rstrip(",")
                r["start"] = _log_ts(ln)
                r["open"] = True
                r["ber"] = r["rssi"] = None
                continue
            if RE_END.search(ln):
                r["open"] = False
            m = RE_BER.search(ln)
            if m:
                r["ber"] = m.group(1)
                r["rssi"] = m.group(2)
        except Exception:
            continue
    return r


RE_GW_UP = re.compile(r"([\w.+-]+), Logged into the master successfully")
RE_GW_FAIL = re.compile(r"([\w.+-]+), (?:Login to the master has failed|Connection to the master has timed out"
                        r"|.*?(?:login|password).*?(?:fail|reject|NAK))", re.I)


def _parse_gw(lines):
    nets, fail = [], None
    for ln in lines:
        m = RE_GW_UP.search(ln)
        if m:
            if m.group(1) not in nets:
                nets.append(m.group(1))
            if fail and fail == m.group(1):
                fail = None            # recovered since the failure
            continue
        m = RE_GW_FAIL.search(ln)
        if m:
            fail = m.group(1)
            if fail in nets:
                nets.remove(fail)
    return {"nets": nets, "fail": fail}


GUARD_REASON = "/run/hotspot-guard.reason"
SEED_ERROR = "/run/mortemhive-settings.error"


def _read_small(path):
    try:
        with open(path) as fh:
            return fh.read(200).strip()
    except OSError:
        return ""


def why_not_tx(gw_fail):
    """Short (<= 17 char) reason the hotspot is not on the air, or ''."""
    seed = _read_small(SEED_ERROR)
    if seed:
        m = re.search(r"line (\d+)", seed)
        return "SEED ERR L" + m.group(1) if m else "SEED FILE ERROR"
    r = _read_small(GUARD_REASON)
    if r:
        first = r.split(";")[0]
        low = first.lower()
        if "callsign" in low:
            return "SET CALLSIGN"
        if "dmr id" in low:
            return "SET DMR ID"
        n = re.search(r"Network (\d+)", first)
        tag = ("N" + n.group(1) + " ") if n else ""
        if "change_me" in low or "password" in low:
            return "SET " + tag + "PASSWORD"
        if "id does not match" in low:
            return tag + "ID MISMATCH"
        return "HELD: " + first[:11]
    if gw_fail:
        return (gw_fail[:8] + " LOGIN ✗")
    return ""


_PWR = {"uv": False, "t": -1e9}


def under_voltage():
    """True if under-voltage now (bit 0) or since boot (bit 16); <=1 fork/60 s."""
    now = time.monotonic()
    if now - _PWR["t"] >= 60:
        _PWR["t"] = now
        try:
            out = subprocess.check_output(["vcgencmd", "get_throttled"],
                                          stderr=subprocess.DEVNULL, timeout=3).decode()
            v = int(out.strip().split("=")[1], 16)
            _PWR["uv"] = bool(v & 0x1 or v & 0x10000)
        except Exception:
            pass
    return _PWR["uv"]


def parse_state():
    st = {"mode": "?", "tg": None, "last": None, "raw_last": None, "live": False, "age": 999,
          "ber": None, "rssi": None, "net": "-", "ip_last": "?", "online": True}
    mm = _cached(newest_log("MMDVM"), 140, _parse_mmdvm)
    now = time.time()
    st["mode"], st["ber"], st["rssi"] = mm["mode"], mm["ber"], mm["rssi"]
    if mm["src"]:
        st["tg"] = mm["tg"]
        st["raw_last"] = mm["src"]
        st["last"] = resolve_id(mm["src"]) or mm["src"]
        if mm["start"] is not None:
            st["age"] = now - mm["start"]
        # live from voice header until end-of-transmission, capped; a large
        # negative age (clock not yet synced) is not "live"
        st["live"] = mm["open"] and -5 <= st["age"] <= TX_CAP
    gw = _cached(newest_log("DMRGateway"), 80, _parse_gw)
    st["net"] = "%dNET✓" % len(gw["nets"]) if gw["nets"] else "-"
    st["why"] = why_not_tx(gw["fail"])
    st["uv"] = under_voltage()
    ip, online = get_net_info()
    st["ip_last"] = ip.split(".")[-1]
    st["online"] = online
    return st


def tg_label(tg):
    return TG_NAMES.get(tg, "TG " + tg)



FONT_DIRS = (FONT_DIR, "/usr/share/fonts/TTF", "/usr/share/fonts/dejavu")


def _ttf(name, size):
    for d in FONT_DIRS:
        try:
            return ImageFont.truetype(os.path.join(d, name), size)
        except Exception:
            continue
    return None


class PixelFont(object):
    """Bitmap face from a string table. Strings render once and are cached,
    so a full repaint is a handful of 1-bit pastes."""

    def __init__(self, table, cap, spacing=1, space=None, upper_only=False,
                 fallback=("DejaVuSans-Bold.ttf", 9)):
        self.cap = cap
        self.spacing = spacing
        self.upper_only = upper_only
        self._fb_spec = fallback
        self._fb = None
        self.glyphs = {}
        self.rows = cap
        for ch, spec in table.items():
            rows = spec.split("|")
            self.rows = max(self.rows, len(rows))
            self.glyphs[ch] = rows
        self._img = {}
        self._strs = {}
        if space is not None:
            self.glyphs[" "] = ["." * space] * cap

    def _glyph(self, ch):
        g = self._img.get(ch)
        if g is not None:
            return g
        rows = self.glyphs.get(ch)
        if rows is None and self.upper_only:
            rows = self.glyphs.get(ch.upper())
        if rows is not None:
            w = len(rows[0])
            im = Image.new("1", (w, self.rows), 0)
            px = im.load()
            for y, row in enumerate(rows):
                for x, c in enumerate(row):
                    if c == "#":
                        px[x, y] = 1
        else:
            im = self._fallback(ch)
        self._img[ch] = im
        return im

    def _fallback(self, ch):
        """DejaVu, thresholded, baseline-aligned — only for missing glyphs."""
        if self._fb is None:
            self._fb = _ttf(*self._fb_spec) or False
        if self._fb:
            try:
                w = max(1, int(math.ceil(self._fb.getlength(ch))))
                tmp = Image.new("L", (w + 2, self.rows), 0)
                ImageDraw.Draw(tmp).text((0, self.cap), ch, font=self._fb, fill=255, anchor="ls")
                im = tmp.point(lambda v: 255 if v >= 128 else 0).convert("1")
                box = im.getbbox()
                if box:
                    return im.crop((box[0], 0, box[2], self.rows))
            except Exception:
                pass
        q = self.glyphs.get("?") or ["." * 3] * self.cap
        im = Image.new("1", (len(q[0]), self.rows), 0)
        for y, row in enumerate(q):
            for x, c in enumerate(row):
                if c == "#":
                    im.putpixel((x, y), 1)
        return im

    def textlength(self, s):
        if not s:
            return 0
        return sum(self._glyph(c).width for c in s) + self.spacing * (len(s) - 1)

    def render(self, s):
        im = self._strs.get(s)
        if im is None:
            w = max(1, self.textlength(s))
            im = Image.new("1", (w, self.rows), 0)
            x = 0
            for c in s:
                g = self._glyph(c)
                im.paste(g, (x, 0))
                x += g.width + self.spacing
            if len(self._strs) > 256:
                self._strs.clear()
            self._strs[s] = im
        return im

    def draw(self, d, x, baseline, s, fill=1):
        """Draw `s` with its baseline on row `baseline`; returns the end x."""
        if not s:
            return x
        im = self.render(s)
        d.bitmap((int(x), baseline - self.cap + 1), im, fill=fill)
        return x + im.width


BODY = PixelFont(FONT_BODY, 7, fallback=("DejaVuSans.ttf", 9))
MICRO = PixelFont(FONT_MICRO, 5, upper_only=True, fallback=("DejaVuSans.ttf", 6))
DISPLAY = PixelFont(FONT_DISPLAY, 12, upper_only=True, fallback=("DejaVuSans-Bold.ttf", 16))
BIG = PixelFont(FONT_BIG, 20, spacing=2, fallback=("DejaVuSans-Bold.ttf", 26))

# ---------------------------------------------------------------------------
# Grid (128 x 64). 2-px margins; one 8-px baseline rhythm: every text
# baseline sits on y = 5 (mod 8). Screens use the rows 13 / 29 / 45 / 61
# (16-px pitch) plus 21 / 37 for label/value pairs.
# ---------------------------------------------------------------------------
W, H = 128, 64
L, R = 2, 125                  # left / right text edge (inclusive)
B_HEAD, B_ROW1, B_ROW2, B_FOOT = 13, 29, 45, 61
B_LABEL = 37                   # micro-label row above a value row
RULE_Y = 51                    # footer hairline
BADGE_R = 109                  # badge right edge; the comet owns x 113-125
COMET_C = (119.5, 8.0)


def bar(d, baseline, y_pad=2):
    """Inverted alert band (full bleed) around one body line."""
    d.rectangle([0, baseline - BODY.cap + 1 - y_pad, W - 1, baseline + y_pad], fill=1)


def chip(d, x, baseline, text, font=None):
    """Small inverted chip (alerts inside the footer); returns end x."""
    font = font or BODY
    w = font.textlength(text)
    d.rectangle([x, baseline - font.cap, x + w + 1, baseline + 1], fill=1)
    font.draw(d, x + 1, baseline, text, fill=0)
    return x + w + 2


def fit(font, text, budget, ellipsis=True):
    """Trim `text` until it fits `budget` px; adds '…' when trimmed."""
    if font.textlength(text) <= budget:
        return text
    tail = "\u2026" if ellipsis else ""
    while text and font.textlength(text.rstrip() + tail) > budget:
        text = text[:-1]
    return text.rstrip() + tail


def _fit(d, prefix, tail, budget_px):
    """v1.4 helper kept for compatibility: prefix + trimmed tail in BODY."""
    return prefix + fit(BODY, tail, budget_px - BODY.textlength(prefix) - BODY.spacing)


def fit_badge(d, left_end, right):
    """Shrink the header badge (2NET✓ -> 2N✓ -> ✓) until it clears the callsign."""
    cands = [right]
    if "NET" in right:
        cands.append(right.replace("NET", "N"))
    cands.append(right[-1])
    for c in cands:
        if BADGE_R + 1 - BODY.textlength(c) - left_end >= 6:
            return c
    return cands[-1]


def header(d, left, right):
    """Shared header: display-cut title, body badge right, comet corner.
    Not inverted: inversion is reserved for alerts."""
    left = fit(DISPLAY, left, BADGE_R - L - 24, ellipsis=False)
    end = DISPLAY.draw(d, L, B_HEAD, left)
    right = fit_badge(d, end, right)
    BODY.draw(d, BADGE_R + 1 - BODY.textlength(right), B_HEAD, right)


def draw_comet(d, ink=1):
    """Two-dot liveness comet, top-right corner, advancing every 0.5s."""
    phase = int(_now_ts() * 2) % 6
    head, tail = phase, (phase + 1) % 6
    for k in (head, tail):
        ang = math.radians(k * 60 - 90)
        cx = int(round(COMET_C[0] + 5 * math.cos(ang)))
        cy = int(round(COMET_C[1] + 5 * math.sin(ang)))
        if k == head:
            d.rectangle([cx - 1, cy - 1, cx, cy], fill=ink)
        else:
            d.rectangle([cx, cy, cx, cy], fill=ink)


def _now_ts():
    return time.time()


def _now():
    return datetime.now()


def clock_parts(now=None):
    """('9:41', 'PM') — 12-hour clock without a leading zero."""
    now = now or _now()
    return "%d:%02d" % (now.hour % 12 or 12, now.minute), ("AM" if now.hour < 12 else "PM")


def footer(d, st):
    """Shared footer: hairline, NET✓/NET✗ + mode (+ UV! chip), clock right."""
    d.line([L, RULE_Y, R, RULE_Y], fill=1)
    x = L
    if st.get("online", True):
        x = BODY.draw(d, x, B_FOOT, "NET\u2713")
    else:
        x = chip(d, x, B_FOOT, "NET\u2717")
    x = BODY.draw(d, x + 4, B_FOOT, str(st.get("mode") or "?").upper()[:6])
    if st.get("uv"):
        chip(d, x + 4, B_FOOT, "UV!")
    hm, ap = clock_parts()
    mx = R + 1 - MICRO.textlength(ap)
    MICRO.draw(d, mx, B_FOOT, ap)
    BODY.draw(d, mx - 2 - BODY.textlength(hm), B_FOOT, hm)


def label_value(d, x, baseline, label, value, align="left", vfont=None):
    """Micro-label + value on one baseline; returns (x0, x1) of the pair."""
    vfont = vfont or BODY
    lw, vw = MICRO.textlength(label), vfont.textlength(value)
    total = lw + 3 + vw if label else vw
    x0 = x if align == "left" else x + 1 - total
    if label:
        MICRO.draw(d, x0, baseline, label)
        vfont.draw(d, x0 + lw + 3, baseline, value)
    else:
        vfont.draw(d, x0, baseline, value)
    return x0, x0 + total


def new_canvas():
    img = Image.new("1", (W, H), 0)
    return img, ImageDraw.Draw(img)


def draw_status(dev, st):
    img, d = new_canvas()
    header(d, CALLSIGN, st["net"])
    draw_comet(d, 1)
    budget = R - L + 1
    alert = None
    if not CONFIGURED:
        alert = "SET CALLSIGN + ID"
    elif st.get("why"):
        alert = st["why"].upper()
    elif st["live"] and st["last"] and st["tg"]:
        if st["last"] == CALLSIGN or st["raw_last"] == DMR_ID:
            alert = "TX \u2192 " + tg_label(st["tg"]).upper()
        else:
            pre = "\u25cf " + st["last"][:8] + " \u2192 "
            BODY.draw(d, L, B_ROW1, pre + fit(BODY, tg_label(st["tg"]), budget - BODY.textlength(pre) - 1))
    elif st["tg"]:
        pre = "Last on "
        BODY.draw(d, L, B_ROW1, pre + fit(BODY, tg_label(st["tg"]), budget - BODY.textlength(pre) - 1))
    else:
        BODY.draw(d, L, B_ROW1, "Listening\u2026")
    if alert:
        bar(d, B_ROW1)
        BODY.draw(d, L, B_ROW1, fit(BODY, alert, budget), fill=0)
    # row 2: last heard (or RX freq) left, BER% or IP tail right
    if st["ber"] is not None:
        rl, rv = "BER", str(st["ber"])[:4] + "%"
    elif st["ip_last"] != "?":
        rl, rv = "IP", "." + st["ip_last"]
    else:
        rl, rv = "", ""
    right_x0 = R + 1
    if rv:
        right_x0, _ = label_value(d, R, B_ROW2, rl, rv, align="right")
    room = right_x0 - 6 - L
    if st["last"]:
        call = st["last"][:8]
        age = (" %dm" % int(st["age"] // 60)) if st["age"] >= 60 else ""
        lw = MICRO.textlength("LAST") + 3
        if BODY.textlength(call + age) > room - lw:
            age = ""
        label_value(d, L, B_ROW2, "LAST", fit(BODY, call + age, room - lw))
    else:
        x = MICRO.draw(d, L, B_ROW2, "RX") + 3
        x = BODY.draw(d, x, B_ROW2, FREQ)
        if x + 3 + MICRO.textlength("MHZ") <= L + room:
            MICRO.draw(d, x + 3, B_ROW2, "MHZ")
    footer(d, st)
    dev.display(img)


def wifi_level(dbm):
    """dBm -> 0..4 bars (>= -55 / -65 / -75 / -85)."""
    if dbm is None:
        return 0
    for n, edge in ((4, -55), (3, -65), (2, -75), (1, -85)):
        if dbm >= edge:
            return n
    return 0


WIFI_WORDS = {4: "EXCELLENT", 3: "GOOD", 2: "FAIR", 1: "WEAK", 0: "NO SIGNAL"}


def signal_bars(d, x, baseline, level):
    """Four 3-px bars, 3/6/9/12 px tall; unlit bars keep a 1-px floor."""
    for i in range(4):
        h = 3 * (i + 1)
        bx = x + i * 4
        if i < level:
            d.rectangle([bx, baseline - h + 1, bx + 2, baseline], fill=1)
        else:
            d.rectangle([bx, baseline, bx + 2, baseline], fill=1)
    return x + 15


def draw_wifi(dev, st):
    """Hero row: bars + dBm. The IP rides on the hero row when it fits, so the
    SSID gets the full width below; a long IP drops to the value row instead."""
    img, d = new_canvas()
    dbm, ssid = get_wifi()
    header(d, "WI-FI", st["net"])
    draw_comet(d, 1)
    lvl = wifi_level(dbm)
    x = signal_bars(d, L, B_ROW1, lvl) + 4
    x = DISPLAY.draw(d, x, B_ROW1, str(dbm) if dbm is not None else "--")
    hero_end = MICRO.draw(d, x + 2, B_ROW1, "DBM")
    ip, _ = get_net_info()
    ipw = BODY.textlength(ip)
    if hero_end + 6 <= R + 1 - ipw:
        BODY.draw(d, R + 1 - ipw, B_ROW1, ip)
        label_value(d, L, B_ROW2, "SSID", fit(BODY, ssid, R + 1 - L - MICRO.textlength("SSID") - 3))
    else:
        word = WIFI_WORDS[lvl] if dbm is not None else "NO SIGNAL"
        MICRO.draw(d, R + 1 - MICRO.textlength(word), B_ROW1, word)
        MICRO.draw(d, L, B_LABEL, "SSID")
        MICRO.draw(d, R + 1 - MICRO.textlength("IP"), B_LABEL, "IP")
        BODY.draw(d, R + 1 - ipw, B_ROW2, ip)
        BODY.draw(d, L, B_ROW2, fit(BODY, ssid, R + 1 - ipw - 6 - L))
    footer(d, st)
    dev.display(img)


def _value_runs(text):
    """Split '23h 59m' / '52.1' into (run, face) pairs: numbers in the display
    cut, units in micro-caps (Apple-style small units)."""
    runs, cur, kind = [], "", None
    for ch in text:
        k = "n" if (ch.isdigit() or ch in ".-") else ("s" if ch == " " else "u")
        if k != kind and cur:
            runs.append((cur, kind))
            cur = ""
        cur += ch
        kind = k
    if cur:
        runs.append((cur, kind))
    return runs


def value_width(text):
    w = 0
    for run, k in _value_runs(text):
        w += {"n": DISPLAY.textlength(run) + 1, "u": MICRO.textlength(run) + 1, "s": 2}[k]
    return max(0, w - 1)


def draw_value(d, x, baseline, text):
    for run, k in _value_runs(text):
        if k == "n":
            x = DISPLAY.draw(d, x, baseline, run) + 1
        elif k == "u":
            x = MICRO.draw(d, x, baseline, run.upper()) + 1
        else:
            x += 2
    return x


def draw_vitals(dev, st):
    img, d = new_canvas()
    header(d, "SYSTEM", st["net"])
    draw_comet(d, 1)
    try:
        la = "%.2f" % os.getloadavg()[0]
    except Exception:
        la = "--"
    t = get_temp()
    cols = [("TEMP", (t + "\u00b0C") if t != "--" else "--", "left"),
            ("UPTIME", get_uptime(), "center"),
            ("LOAD", la, "right")]
    for label, val, align in cols:
        vw, lw = value_width(val), MICRO.textlength(label)
        if align == "left":
            vx, lx = L, L
        elif align == "right":
            vx, lx = R + 1 - vw, R + 1 - lw
        else:
            vx, lx = W // 2 - vw // 2, W // 2 - lw // 2
        MICRO.draw(d, lx, B_ROW1, label)
        draw_value(d, vx, B_ROW2, val)
    st = dict(st)
    st["uv"] = under_voltage()
    footer(d, st)
    dev.display(img)


DASH_VERSION = "1.8"


def draw_splash(dev):
    img, d = new_canvas()
    DISPLAY.draw(d, L, B_HEAD, fit(DISPLAY, CALLSIGN[:8] or "HOTSPOT", R + 1 - L, ellipsis=False))
    x = L
    for ch in "HOTSPOT":          # tracked caps: +1 px letterspacing
        x = BODY.draw(d, x, B_ROW1, ch) + 1
    MICRO.draw(d, L, B_ROW2, "DASH V" + DASH_VERSION)
    BODY.draw(d, L, B_FOOT, fit(BODY, "mortemhive", R + 1 - L))
    draw_comet(d, 1)
    dev.display(img)


def splash(dev):
    """2.5 s hello."""
    for _ in range(5):
        draw_splash(dev)
        time.sleep(0.5)


def main():
    dev, t = None, None
    for _ in range(30):
        try:
            dev, t = panel_device()
            break
        except Exception as e:
            print("panel init retry:", e, flush=True)
            time.sleep(3)
    if dev is None:
        sys.exit("no panel")
    print("panel ready (type %s)" % t, flush=True)
    start_net_worker()
    splash(dev)
    car = {"last_activity": time.time(), "idx": 1, "flip": time.time(), "rotating": False}
    while True:
        try:
            refresh_identity()
            st = parse_state()
            now = time.time()
            if st["live"]:
                car["last_activity"] = now
                car["rotating"] = False
                car["idx"] = 1
                screen = 0
            elif now - car["last_activity"] > IDLE_ROTATE_AFTER:
                if not car["rotating"]:
                    car["rotating"] = True
                    car["flip"] = now
                    car["idx"] = 1
                elif now - car["flip"] > CAROUSEL_PERIOD:
                    car["flip"] = now
                    car["idx"] = (car["idx"] + 1) % 3
                screen = car["idx"]
            else:
                screen = 0
            if screen == 0:
                draw_status(dev, st)
            elif screen == 1:
                draw_wifi(dev, st)
            else:
                draw_vitals(dev, st)
        except Exception as e:
            print("render error:", e, flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    main()
