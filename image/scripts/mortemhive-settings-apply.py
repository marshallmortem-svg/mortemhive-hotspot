#!/usr/bin/env python3
"""mortemhive-settings-apply.py — apply a settings seed dropped on the boot volume.

Reads mortemhive-settings.conf from the root of the FAT boot partition
(/boot, or /boot/firmware if present) and writes it into the system:

  [station] callsign, dmr_id, dashboard_password
  [dmr]     brandmeister_password, tgif_password
  [wifi]    country
  [wifiN]   ssid, psk, priority         (N = 1, 2, ...; repeatable)

Every key is optional; unknown sections/keys are warned about and ignored.
Secrets are never logged — only what was applied ("applied callsign, ...").

  * file absent                 -> exit 0 silently
  * parse/validation error      -> file left untouched, line number logged,
                                   reason written to /run/mortemhive-settings.error,
                                   exit 0 (never blocks boot)
  * success                     -> file deleted from the boot volume, exit 0
  * idempotent                  -> re-applying the same seed changes nothing

Python 3.9 stdlib only. Test hook: MORTEMHIVE_ROOT=<dir> prefixes every path
(no remount, no chpasswd — the password is written to <root>/chpasswd.out).
"""
import configparser
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.environ.get("MORTEMHIVE_ROOT", "")
TEST = bool(ROOT)


def P(path):
    return ROOT + path if ROOT else path


ERROR_FILE = P("/run/mortemhive-settings.error")
SEED_NAME = "mortemhive-settings.conf"
KNOWN = {
    "station": {"callsign", "dmr_id", "dashboard_password"},
    "dmr": {"brandmeister_password", "tgif_password"},
    "wifi": {"country"},
}
WIFI_KEYS = {"ssid", "psk", "priority"}
TGIF_NAMES = ("tgif",)


class SeedError(Exception):
    def __init__(self, msg, line=None):
        super().__init__(msg)
        self.line = line


def log(msg):
    print("mortemhive-settings: " + msg, flush=True)
    if not TEST:
        try:
            subprocess.run(["logger", "-t", "mortemhive-settings", msg], timeout=5)
        except Exception:
            pass


def find_seed():
    for d in ("/boot/firmware", "/boot"):
        p = P(d + "/" + SEED_NAME)
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------- parsing
def parse_seed(path):
    """Strict line-based INI parse so every error has a line number."""
    data, section, seen = {}, None, set()
    with open(path, encoding="utf-8-sig", errors="strict") as fh:
        lines = fh.read().splitlines()
    for no, raw in enumerate(lines, 1):
        s = raw.strip()
        if not s or s[0] in "#;":
            continue
        if s.startswith("["):
            if not s.endswith("]"):
                raise SeedError("bad section header", no)
            section = s[1:-1].strip().lower()
            if section in data:
                raise SeedError("section [%s] repeated" % section, no)
            data[section] = {}
            continue
        if "=" not in s:
            raise SeedError("expected key=value", no)
        if section is None:
            raise SeedError("key outside any [section]", no)
        k, v = s.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if (section, k) in seen:
            raise SeedError("key %s repeated" % k, no)
        seen.add((section, k))
        data[section][k] = (v, no)
    return data


def validate(data):
    warn = []
    out = {"wifi": []}
    for sec, kv in data.items():
        if re.fullmatch(r"wifi\d+", sec):
            allowed = WIFI_KEYS
        elif sec in KNOWN:
            allowed = KNOWN[sec]
        else:
            warn.append("unknown section [%s] ignored" % sec)
            continue
        for k in list(kv):
            if k not in allowed:
                warn.append("unknown key %s in [%s] ignored (line %d)" % (k, sec, kv[k][1]))
                del kv[k]

    st = data.get("station", {})
    if "callsign" in st:
        v, no = st["callsign"]
        v = v.upper()
        if not re.fullmatch(r"[A-Z0-9/]{3,12}", v) or not re.search(r"\d", v):
            raise SeedError("callsign looks invalid", no)
        out["callsign"] = v
    if "dmr_id" in st:
        v, no = st["dmr_id"]
        if not re.fullmatch(r"[1-9]\d{6}", v) or v == "1234567":
            raise SeedError("dmr_id must be your 7-digit DMR ID", no)
        out["dmr_id"] = v
    for key in ("dashboard_password",):
        if key in st:
            v, no = st[key]
            if not v or "\n" in v or ":" in v:
                raise SeedError("%s empty or contains ':'" % key, no)
            out[key] = v
    dmr = data.get("dmr", {})
    for key in ("brandmeister_password", "tgif_password"):
        if key in dmr:
            v, no = dmr[key]
            if not v or '"' in v:
                raise SeedError("%s empty or contains a double quote" % key, no)
            out[key] = v
    w = data.get("wifi", {})
    if "country" in w:
        v, no = w["country"]
        if not re.fullmatch(r"[A-Za-z]{2}", v):
            raise SeedError("country must be a 2-letter code", no)
        out["country"] = v.upper()
    nets = sorted((s for s in data if re.fullmatch(r"wifi\d+", s)), key=lambda s: int(s[4:]))
    for sec in nets:
        kv = data[sec]
        if "ssid" not in kv:
            first = min((x[1] for x in kv.values()), default=0)
            raise SeedError("[%s] has no ssid" % sec, first or None)
        ssid, no = kv["ssid"]
        if not (1 <= len(ssid.encode()) <= 32) or '"' in ssid:
            raise SeedError("[%s] ssid length/quote invalid" % sec, no)
        net = {"ssid": ssid}
        if "psk" in kv:
            psk, no = kv["psk"]
            if not (8 <= len(psk) <= 63 or re.fullmatch(r"[0-9a-fA-F]{64}", psk)) or '"' in psk:
                raise SeedError("[%s] psk must be 8-63 chars (or 64 hex)" % sec, no)
            net["psk"] = psk
        if "priority" in kv:
            pr, no = kv["priority"]
            if not re.fullmatch(r"\d{1,4}", pr):
                raise SeedError("[%s] priority must be a number" % sec, no)
            net["priority"] = pr
        out["wifi"].append(net)
    return out, warn


# ---------------------------------------------------------------- INI editing
SEC_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")


def ini_set(lines, section, key, value, only_if=None):
    """Set key=value in [section] of a Pi-Star style INI (list of lines).
    Replaces the first existing key (keeps position) or appends it at the end
    of the section. only_if(section_lines) -> bool filters sections.
    Returns (lines, changed, found_section)."""
    out, cur, changed, found = [], None, False, False
    i = 0
    n = len(lines)
    while i < n:
        m = SEC_RE.match(lines[i])
        if m and m.group(1).strip() == section:
            # collect section body
            j = i + 1
            while j < n and not SEC_RE.match(lines[j]):
                j += 1
            body = lines[i + 1:j]
            if only_if is None or only_if(body):
                found = True
                done = False
                newbody = []
                for ln in body:
                    km = re.match(r"^(\s*)([^=#;\s][^=]*?)\s*=", ln)
                    if km and km.group(2) == key and not done:
                        new = "%s=%s" % (key, value)
                        if ln.rstrip("\n") != new:
                            changed = True
                        newbody.append(new + "\n")
                        done = True
                    else:
                        newbody.append(ln)
                if not done:
                    k = len(newbody)
                    while k > 0 and newbody[k - 1].strip() == "":
                        k -= 1
                    newbody.insert(k, "%s=%s\n" % (key, value))
                    changed = True
                out.append(lines[i])
                out.extend(newbody)
            else:
                out.extend(lines[i:j])
            i = j
            continue
        out.append(lines[i])
        i += 1
    return out, changed, found


def sec_value(body, key):
    for ln in body:
        km = re.match(r"^\s*([^=#;\s][^=]*?)\s*=\s*(.*?)\s*$", ln)
        if km and km.group(1) == key:
            return km.group(2).strip('"')
    return None


def sections(lines):
    return [m.group(1).strip() for m in (SEC_RE.match(l) for l in lines) if m]


def read_lines(path):
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        return fh.readlines()


def write_atomic(path, lines_or_text, mode=None):
    text = lines_or_text if isinstance(lines_or_text, str) else "".join(lines_or_text)
    d = os.path.dirname(path)
    st = os.stat(path) if os.path.exists(path) else None
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".mh-seed.")
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    if st is not None:
        os.chmod(tmp, mode if mode is not None else (st.st_mode & 0o7777))
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    elif mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


# ---------------------------------------------------------------- appliers
def apply_mmdvm(cfg, done):
    path = P("/etc/mmdvmhost")
    if not ("callsign" in cfg or "dmr_id" in cfg) or not os.path.exists(path):
        return
    lines = read_lines(path)
    ch = False
    if "callsign" in cfg:
        lines, c, _ = ini_set(lines, "General", "Callsign", cfg["callsign"])
        ch |= c
        done.add("callsign")
    if "dmr_id" in cfg:
        lines, c, _ = ini_set(lines, "General", "Id", cfg["dmr_id"])
        ch |= c
        lines, c2, _ = ini_set(lines, "DMR", "Id", cfg["dmr_id"],
                               only_if=lambda b: sec_value(b, "Id") is not None)
        ch |= c2
        done.add("dmr_id")
    if ch:
        write_atomic(path, lines)


def is_tgif(body):
    name = (sec_value(body, "Name") or "").lower()
    addr = (sec_value(body, "Address") or "").lower()
    return any(t in name or t in addr for t in TGIF_NAMES)


def apply_dmrgw(cfg, done):
    path = P("/etc/dmrgateway")
    want = any(k in cfg for k in ("dmr_id", "brandmeister_password", "tgif_password"))
    if not want or not os.path.exists(path):
        return
    lines = read_lines(path)
    ch = False
    nets = [s for s in sections(lines) if re.fullmatch(r"DMR Network \d+", s)]
    if "dmr_id" in cfg:
        for s in nets:
            def enabled(b):
                return sec_value(b, "Enabled") == "1"
            # keep an owner's 2-digit ESSID suffix if it already matches
            def keep_essid(b, s=s):
                cur = sec_value(b, "Id") or ""
                return not re.fullmatch(cfg["dmr_id"] + r"\d{2}", cur)
            lines, c, _ = ini_set(lines, s, "Id", cfg["dmr_id"],
                                  only_if=lambda b: enabled(b) and keep_essid(b))
            ch |= c
    if "brandmeister_password" in cfg:
        lines, c, found = ini_set(lines, "DMR Network 1", "Password",
                                  '"%s"' % cfg["brandmeister_password"])
        ch |= c
        if found:
            done.add("bm password")
    if "tgif_password" in cfg:
        hit = False
        for s in nets:
            lines, c, found = ini_set(lines, s, "Password", '"%s"' % cfg["tgif_password"],
                                      only_if=is_tgif)
            ch |= c
            hit |= found
        if hit:
            done.add("tgif password")
        else:
            log("warning: no TGIF section in /etc/dmrgateway; tgif_password not applied")
    if ch:
        write_atomic(path, lines)


def apply_wifi(cfg, done):
    if not cfg["wifi"] and "country" not in cfg:
        return
    path = P("/etc/wpa_supplicant/wpa_supplicant.conf")
    head = []
    if os.path.exists(path):
        depth = 0
        for ln in read_lines(path):
            s = ln.strip()
            if depth == 0 and re.match(r"network\s*=\s*\{", s):
                depth = 1
                continue
            if depth:
                if s.startswith("}"):
                    depth = 0
                continue
            if re.match(r"(ctrl_interface|update_config|country|ap_scan|p2p_disabled)\s*=", s):
                head.append(s)
    if not any(h.startswith("ctrl_interface") for h in head):
        head.insert(0, "ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev")
    if not any(h.startswith("update_config") for h in head):
        head.insert(1, "update_config=1")
    if "country" in cfg:
        head = [h for h in head if not h.startswith("country")] + ["country=" + cfg["country"]]
    if not cfg["wifi"]:
        # country only: keep existing networks
        lines = read_lines(path) if os.path.exists(path) else []
        lines = [l for l in lines if not re.match(r"\s*country\s*=", l)]
        idx = next((i for i, l in enumerate(lines) if re.match(r"\s*network\s*=", l)), len(lines))
        lines.insert(idx, "country=%s\n" % cfg["country"])
        text = "".join(lines)
    else:
        parts = ["\n".join(head), ""]
        for n in cfg["wifi"]:
            blk = ["network={", '\tssid="%s"' % n["ssid"]]
            if "psk" in n:
                psk = n["psk"]
                blk.append("\tpsk=%s" % psk if re.fullmatch(r"[0-9a-fA-F]{64}", psk) else '\tpsk="%s"' % psk)
            else:
                blk.append("\tkey_mgmt=NONE")
            if "priority" in n:
                blk.append("\tpriority=%s" % n["priority"])
            blk.append("}")
            parts.append("\n".join(blk))
            parts.append("")
        text = "\n".join(parts)
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "a").close()
        os.chmod(path, 0o600)
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        cur = fh.read()
    if cur != text:
        write_atomic(path, text, mode=0o600)
    if cfg["wifi"]:
        done.add("%d wifi network%s" % (len(cfg["wifi"]), "" if len(cfg["wifi"]) == 1 else "s"))
    if "country" in cfg:
        done.add("wifi country")


def apply_dashboard(cfg, done):
    if "dashboard_password" not in cfg:
        return
    line = "pi-star:%s\n" % cfg["dashboard_password"]
    if TEST:
        with open(P("/chpasswd.out"), "w") as fh:
            fh.write(line)
    else:
        r = subprocess.run(["chpasswd"], input=line.encode(), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        if r.returncode != 0:
            raise RuntimeError("chpasswd failed")
        # Pi-Star's web login uses /var/www/.htpasswd for user pi-star
        ht = "/var/www/.htpasswd"
        if os.path.exists(ht) and os.path.exists("/usr/bin/htpasswd"):
            # -i: read the password from stdin (never on the command line)
            subprocess.run(["/usr/bin/htpasswd", "-i", ht, "pi-star"],
                           input=cfg["dashboard_password"].encode(), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
    done.add("dashboard password")


# ---------------------------------------------------------------- remount
def root_is_ro():
    try:
        with open("/proc/mounts") as fh:
            for ln in fh:
                f = ln.split()
                if len(f) > 3 and f[1] == "/":
                    return "ro" in f[3].split(",")
    except OSError:
        pass
    return False


def remount(target, mode):
    if TEST:
        return True
    return subprocess.run(["mount", "-o", "remount," + mode, target],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def boot_mount_of(path):
    return os.path.dirname(path)


def set_error(msg):
    try:
        os.makedirs(os.path.dirname(ERROR_FILE), exist_ok=True)
        with open(ERROR_FILE, "w") as fh:
            fh.write(msg + "\n")
    except OSError:
        pass


def main():
    seed = find_seed()
    if not seed:
        return 0
    try:
        os.remove(ERROR_FILE)
    except OSError:
        pass
    try:
        data = parse_seed(seed)
        cfg, warns = validate(data)
    except SeedError as e:
        msg = "%s: %s%s — file left in place, nothing applied" % (
            os.path.basename(seed), "line %d: " % e.line if e.line else "", e)
        log("ERROR " + msg)
        set_error(msg)
        return 0
    except (OSError, UnicodeDecodeError) as e:
        msg = "%s: unreadable (%s) — nothing applied" % (os.path.basename(seed), type(e).__name__)
        log("ERROR " + msg)
        set_error(msg)
        return 0
    for w in warns:
        log("warning: " + w)

    was_ro = root_is_ro()
    if was_ro and not remount("/", "rw"):
        msg = "could not remount / read-write — nothing applied"
        log("ERROR " + msg)
        set_error(msg)
        return 0
    done = set()
    try:
        apply_mmdvm(cfg, done)
        apply_dmrgw(cfg, done)
        apply_wifi(cfg, done)
        apply_dashboard(cfg, done)
        os.sync()
    except Exception as e:
        msg = "apply failed (%s) — file left in place" % type(e).__name__
        log("ERROR " + msg)
        set_error(msg)
        if was_ro:
            os.sync()
            remount("/", "ro")
        return 0
    if was_ro:
        if not remount("/", "ro"):
            log("warning: read-only remount deferred (rootfs busy)")

    order = ["callsign", "dmr_id"]
    rest = sorted(d for d in done if d not in order)
    summary = ", ".join([d for d in order if d in done] + rest) or "nothing (no recognised keys)"
    log("applied " + summary)

    # remove the seed (it holds secrets) from the FAT boot volume
    bdir = boot_mount_of(seed)
    boot_ro = False
    try:
        os.remove(seed)
    except OSError:
        boot_ro = True
    if boot_ro:
        remount(bdir, "rw")
        try:
            os.remove(seed)
        except OSError as e:
            log("warning: could not delete %s (%s)" % (seed, type(e).__name__))
            return 0
        remount(bdir, "ro")
    os.sync()
    log("deleted %s from the boot volume" % seed)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:   # never brick boot
        log("ERROR unexpected %s — nothing more done" % type(e).__name__)
        set_error("unexpected error (%s)" % type(e).__name__)
        sys.exit(0)
