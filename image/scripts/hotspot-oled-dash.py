#!/usr/bin/env python3
# hotspot-oled-dash.py — MortemHive Hotspot: live dashboard for the MMDVM hat OLED.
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
# v1.2 (Nyx, 2026-10-05): idle carousel (status -> wifi -> vitals -> nyx),
#   TGNAMES (TG names in activity line), TX inverted highlight when transmitting,
#   Wi-Fi dBm + SSID, chibi-Nyx mascot (wave on splash, idle on the NYX screen).
# v1.3.1: header badge auto-shrinks (2NET✓ -> 2N✓ -> ✓) so it can never
#   collide with the callsign.
# v1.3: liveness comet — 2 dots rotating in the top-right corner, advancing every
#   0.5s (redraw loop sped to 0.5s for smooth continuous motion; full circle ~3s).
# v1.2.2: fit-aware truncation — activity/Last lines can never collide with the
#   right-side BER/IP (fixes the 'squished' look); longer TG names handled.
# v1.2.1: fix RE_VOICE group indices (IndexError froze the panel on the first voice
#   header); parse log timestamps as UTC (negative age kept it stuck 'live');
#   numeric DMR IDs now resolve to callsigns via DMRIds.dat (TSV, cached).
# v1.1 (Nyx, 2026-10-02): select newest MMDVM/DMRGateway log by mtime (UTC naming).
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

# chibi-Nyx sprites (1 = lit pixel). Wave = splash hello, idle = NYX screen.
PET_WAVE = ['..........#............##...................', '.........##.............##..................', '........##..............###.................', '.......###....######....###.................', '.......###..###########.###.................', '.......####################.................', '.......####################.................', '.......#####################................', '....#.#######################...............', '....##########################..............', '.....#########################..............', '....###########################.............', '....##########################..............', '...##########.#####..#########.###..........', '....#########.#####.#############.#.........', '....#######..#.######..########.####........', '.#############.###.####.#####.#...##.......#', '.#....##########...#########.#.#...#.......#', '..#.######.###.....#.#.#######....#.........', '...#..####.###.....###.#########.#..........', '...##.#####.##......##.###########..........', '...#######.............###########..........', '#.#########....#.#.....##########.........#.', '#############........############.........##', '.###############################............', '..##############..##############............', '.################################..........#', '.###############################...........#', '..#.############################............', '.....##########..############...............', '....###########..############...............', '.......########...#########.##..............', '.......########....######.#.................', '......##########....#####...................', '.......##################...................', '.......##################...................', '.......##################...................', '.........################...................', '.......###.############.....................', '...........#......#...#.....................', '...........#...#..#...#.....................', '...........#####..#####.....................', '...........#####..######....................', '...........#####..######....................', '..........######..######....................', '..........######..#######...................', '..........######..#######...................', '..........######..#######...................']
PET_IDLE = ['.........#..............#.........', '........##..............##........', '.......###..............###.......', '.......###...########...###.......', '......####.############.####......', '......######################......', '.......#####################......', '......#######################.....', '...##########################.....', '....##########################....', '....###########################...', '...############################...', '...#################.#########....', '...##########.#####..##########...', '...############################...', '...#######...#.###......#######...', '.#############.###.############.#.', '.#....##########...###.#####......', '..#..#####.###.....###.######..#..', '...#..####.###.....###..####..#...', '...########.##......##.########...', '..########.............#########..', '###########....###.....###########', '#############.......#############.', '..##############################..', '.###############.################.', '.################################.', '.################################.', '..#..########################.....', '.....##########..############.....', '....###########...############....', '.......########....########.......', '.......########....########.......', '......###########...########......', '.......####################.......', '.......####################.......', '.......####################.......', '.........################.#.......', '........##.############.##........', '...........#...#..................', '...........#...#..#...#...........', '...........#####..#####...........', '..........######.######...........', '...........#####.######...........', '..........######.#######..........', '..........######.#######..........', '..........######.#######..........', '..........######..######..........']

try:
    F_HEAD = ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"), 13)
    F_BODY = ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSansMono-Bold.ttf"), 12)
    F_SMALL = ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSans.ttf"), 10)
    F_BIG = ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"), 21)
    F_TITLE = ImageFont.truetype(os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"), 18)
except Exception:
    F_HEAD = F_BODY = F_SMALL = F_BIG = F_TITLE = ImageFont.load_default()


def rows_to_image(rows):
    w = max(len(r) for r in rows)
    img = Image.new("1", (w, len(rows)), 0)
    px = img.load()
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "#":
                px[x, y] = 1
    return img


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


def fit_badge(d, left_end, right):
    """Shrink the header badge (2NET✓ -> 2N✓ -> ✓) until it clears the callsign."""
    cands = [right]
    if "NET" in right:
        cands.append(right.replace("NET", "N"))
    cands.append(right[-1])
    for c in cands:
        if 108 - d.textlength(c, font=F_HEAD) - left_end >= 8:
            return c
    return cands[-1]


def header(d, left, right):
    d.rectangle([0, 0, 127, 15], fill=1)
    d.text((3, 1), left, font=F_HEAD, fill=0)
    right = fit_badge(d, 3 + d.textlength(left, font=F_HEAD), right)
    rw = d.textlength(right, font=F_HEAD)
    d.text((108 - rw, 1), right, font=F_HEAD, fill=0)


def draw_comet(d, ink):
    """Two-dot liveness comet, top-right corner, advancing every 0.5s."""
    phase = int(time.time() * 2) % 6
    head, tail = phase, (phase + 1) % 6
    for k in (head, tail):
        ang = math.radians(k * 60 - 90)
        cx = int(round(117.5 + 5 * math.cos(ang)))
        cy = int(round(7.5 + 5 * math.sin(ang)))
        if k == head:
            d.rectangle([cx - 1, cy - 1, cx, cy], fill=ink)
        else:
            d.rectangle([cx, cy, cx, cy], fill=ink)


def _fit(d, prefix, tail, budget_px):
    """Trim `tail` until prefix+tail fits within budget_px at F_BODY."""
    while tail and d.textlength(prefix + tail, font=F_BODY) > budget_px:
        tail = tail[:-1]
    return prefix + tail


def draw_status(dev, st):
    img = Image.new("1", (128, 64), 0)
    d = ImageDraw.Draw(img)
    header(d, CALLSIGN, st["net"])
    draw_comet(d, 0)
    if not CONFIGURED:
        d.text((3, 19), "SET CALLSIGN + ID", font=F_BODY, fill=1)
    elif st.get("why"):
        d.rectangle([0, 17, 127, 32], fill=1)
        d.text((3, 19), _fit(d, "", st["why"], 121), font=F_BODY, fill=0)
    elif st["live"] and st["last"] and st["tg"]:
        if st["last"] == CALLSIGN or st["raw_last"] == DMR_ID:
            line = _fit(d, "TX → ", tg_label(st["tg"]), 121)
            d.rectangle([0, 17, 127, 32], fill=1)
            d.text((3, 19), line, font=F_BODY, fill=0)
        else:
            line = _fit(d, "● " + st["last"][:8] + " → ", tg_label(st["tg"]), 121)
            d.text((3, 19), line, font=F_BODY, fill=1)
    elif st["tg"]:
        line = _fit(d, "Last on ", tg_label(st["tg"]), 121)
        d.text((3, 19), line, font=F_BODY, fill=1)
    else:
        d.text((3, 19), "Listening…", font=F_BODY, fill=1)
    if st["ber"] is not None:
        r = str(st["ber"])[:4] + "%"
    else:
        r = "." + st["ip_last"] if st["ip_last"] != "?" else ""
    budget = 121
    if r:
        rw = d.textlength(r, font=F_BODY)
        d.text((124 - rw, 34), r, font=F_BODY, fill=1)
        budget = 121 - rw - 4
    lh = "Last: " + (st["last"][:8] if st["last"] else FREQ + " MHz")
    if st["last"] and st["age"] >= 60:
        lh2 = lh + " %dm" % int(st["age"] // 60)
        if d.textlength(lh2, font=F_BODY) <= budget:
            lh = lh2
    while d.textlength(lh, font=F_BODY) > budget and len(lh) > 6:
        lh = lh[:-1]
    d.text((3, 34), lh, font=F_BODY, fill=1)
    d.line([0, 50, 127, 50], fill=1)
    icon = "NET✓" if st["online"] else "NET✗"
    d.text((3, 52), icon + " " + st["mode"] + ("  UV!" if st.get("uv") else ""), font=F_SMALL, fill=1)
    clk = datetime.now().strftime("%-I:%M%p")
    cw = d.textlength(clk, font=F_SMALL)
    d.text((124 - cw, 52), clk, font=F_SMALL, fill=1)
    dev.display(img)


def draw_wifi(dev, st):
    img = Image.new("1", (128, 64), 0)
    d = ImageDraw.Draw(img)
    dbm, ssid = get_wifi()
    header(d, "WI-FI", st["net"])
    draw_comet(d, 0)
    txt = (str(dbm) + " dBm") if dbm is not None else "no signal?"
    tw = d.textlength(txt, font=F_BIG)
    d.text(((128 - tw) // 2, 20), txt, font=F_BIG, fill=1)
    d.text((3, 44), "SSID " + ssid[:18], font=F_SMALL, fill=1)
    ip, _ = get_net_info()
    iw = d.textlength(ip, font=F_SMALL)
    d.text((124 - iw, 54), ip, font=F_SMALL, fill=1)
    dev.display(img)


def draw_vitals(dev, st):
    img = Image.new("1", (128, 64), 0)
    d = ImageDraw.Draw(img)
    header(d, "SYSTEM", st["net"])
    draw_comet(d, 0)
    d.text((3, 20), "TEMP  " + get_temp() + "C", font=F_BODY, fill=1)
    d.text((3, 34), "UP    " + get_uptime(), font=F_BODY, fill=1)
    try:
        la = "%.2f" % os.getloadavg()[0]
    except Exception:
        la = "--"
    d.text((3, 48), "LOAD  " + la + ("  UV!" if under_voltage() else ""), font=F_BODY, fill=1)
    dev.display(img)


def draw_nyx(dev, st, pet_idle):
    img = Image.new("1", (128, 64), 0)
    d = ImageDraw.Draw(img)
    draw_comet(d, 1)
    img.paste(pet_idle, (4, 8), pet_idle)
    x = 4 + pet_idle.width + 8
    d.text((x, 4), "NYX", font=F_BIG, fill=1)
    d.text((x, 30), "online", font=F_SMALL, fill=1)
    d.text((x, 42), "hi friend ♥", font=F_SMALL, fill=1)
    d.text((x, 54), datetime.now().strftime("%-I:%M%p"), font=F_SMALL, fill=1)
    dev.display(img)


def splash(dev, pet_wave):
    img = Image.new("1", (128, 64), 0)
    d = ImageDraw.Draw(img)
    img.paste(pet_wave, (2, 6), pet_wave)
    x = 2 + pet_wave.width + 6
    d.text((x, 4), CALLSIGN[:8], font=F_TITLE, fill=1)
    d.text((x, 26), "HOTSPOT", font=F_HEAD, fill=1)
    d.text((x, 42), "dash v1.7", font=F_SMALL, fill=1)
    d.text((x, 53), "by nyx ♥", font=F_SMALL, fill=1)
    dev.display(img)
    time.sleep(2.5)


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
    pet_wave = rows_to_image(PET_WAVE)
    pet_idle = rows_to_image(PET_IDLE)
    start_net_worker()
    splash(dev, pet_wave)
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
                    car["idx"] = (car["idx"] + 1) % 4
                screen = car["idx"]
            else:
                screen = 0
            if screen == 0:
                draw_status(dev, st)
            elif screen == 1:
                draw_wifi(dev, st)
            elif screen == 2:
                draw_vitals(dev, st)
            else:
                draw_nyx(dev, st, pet_idle)
        except Exception as e:
            print("render error:", e, flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    main()
