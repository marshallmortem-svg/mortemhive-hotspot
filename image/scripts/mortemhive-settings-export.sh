#!/bin/bash
# mortemhive-settings-export.sh — write a mortemhive-settings.conf from the
# current system (or a mounted card root) so the settings survive a re-flash.
#
# Usage: mortemhive-settings-export.sh [--root DIR] [--out FILE] [--no-dashboard-password]
#   --root DIR   read /etc/... under DIR (e.g. a mounted card's rootfs)
#   --out FILE   output (default /boot/mortemhive-settings.conf; with --root:
#                ./mortemhive-settings.conf)
#   The dashboard password is NOT exported (only a hash exists): you are
#   prompted for a new one; leave it blank to skip. Non-interactive: set
#   MH_DASH_PW or pass --no-dashboard-password.
# The file is written mode 600. It contains secrets: keep it private.
set -euo pipefail
ROOT=""; OUT=""; ASK=1
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT="${2:?--root needs a dir}"; shift 2 ;;
    --out) OUT="${2:?--out needs a file}"; shift 2 ;;
    --no-dashboard-password) ASK=0; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
if [ -z "$OUT" ]; then
  if [ -n "$ROOT" ]; then OUT=./mortemhive-settings.conf; else OUT=/boot/mortemhive-settings.conf; fi
fi

DPW="${MH_DASH_PW:-}"
if [ -z "$DPW" ] && [ "$ASK" = 1 ] && [ -t 0 ]; then
  read -r -s -p "New dashboard password for pi-star (blank = keep the image default): " DPW; echo
  if [ -n "$DPW" ]; then
    read -r -s -p "Repeat: " DPW2; echo
    [ "$DPW" = "$DPW2" ] || { echo "passwords differ" >&2; exit 1; }
  fi
fi

# boot volume is mounted read-only on Pi-Star: remount around the write
odir=$(cd "$(dirname "$OUT")" && pwd)
mp=$(findmnt -no TARGET -T "$odir" 2>/dev/null || true)
relock=0
if [ -n "$mp" ] && findmnt -no OPTIONS "$mp" | tr ',' '\n' | grep -qx ro; then
  mount -o remount,rw "$mp"; relock=1
fi
trap '[ "$relock" = 1 ] && { sync; mount -o remount,ro "$mp" 2>/dev/null || true; }' EXIT

umask 077
MH_ROOT="$ROOT" MH_OUT="$OUT" MH_DPW="$DPW" python3 - <<'PY'
import configparser, os, re
root = os.environ["MH_ROOT"]
P = lambda p: root + p
def ini(path):
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.optionxform = str
    try: c.read(path)
    except Exception: pass
    return c
def g(c, s, k):
    v = c.get(s, k, fallback="") if c.has_section(s) else ""
    return v.strip().strip('"')
m = ini(P("/etc/mmdvmhost")); d = ini(P("/etc/dmrgateway"))
call = g(m, "General", "Callsign").upper(); did = g(m, "General", "Id")
out = ["# MortemHive settings seed — applied on first boot, then deleted.",
       "# Contains secrets. Keep it private; never commit or share it.", "", "[station]"]
if call and call not in ("N0CALL", "M1ABC", "MT1998", "YOUR_CALL"): out.append("callsign=" + call)
if re.fullmatch(r"[1-9]\d{6}", did) and did != "1234567": out.append("dmr_id=" + did)
if os.environ.get("MH_DPW"): out.append("dashboard_password=" + os.environ["MH_DPW"])
out += ["", "[dmr]"]
bm = g(d, "DMR Network 1", "Password")
if bm and bm not in ("CHANGE_ME", "PASSWORD", "passw0rd"): out.append("brandmeister_password=" + bm)
for s in d.sections():
    if re.fullmatch(r"DMR Network \d+", s) and ("tgif" in (g(d, s, "Name") + g(d, s, "Address")).lower()):
        t = g(d, s, "Password")
        if t and t not in ("passw0rd", "PASSWORD"): out.append("tgif_password=" + t)
        break
# wpa_supplicant
country, nets, cur = "", [], None
try:
    for ln in open(P("/etc/wpa_supplicant/wpa_supplicant.conf"), encoding="utf-8", errors="replace"):
        s = ln.strip()
        if s.startswith("#"): continue
        if cur is None:
            mm = re.match(r"country\s*=\s*(\w\w)", s)
            if mm: country = mm.group(1)
            if re.match(r"network\s*=\s*\{", s): cur = {}
        elif s.startswith("}"):
            if cur.get("ssid"): nets.append(cur)
            cur = None
        else:
            mm = re.match(r"(ssid|psk|priority)\s*=\s*(.*)", s)
            if mm:
                v = mm.group(2).strip()
                if v.startswith('"') and v.endswith('"'): v = v[1:-1]
                cur[mm.group(1)] = v
except OSError:
    pass
out += ["", "[wifi]"]
if country: out.append("country=" + country)
for i, n in enumerate(nets, 1):
    out += ["", "[wifi%d]" % i]
    for k in ("ssid", "psk", "priority"):
        if k in n: out.append("%s=%s" % (k, n[k]))
path = os.environ["MH_OUT"]
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh: fh.write("\n".join(out) + "\n")
os.chmod(path, 0o600)
has = lambda key: "yes" if any(l.split("=", 1)[0] == key for l in out) else "no"
print("wrote %s (callsign %s, dmr_id %s, %d wifi network(s), bm %s, tgif %s, dashboard %s)" % (
    path, has("callsign"), has("dmr_id"), len(nets), has("brandmeister_password"),
    has("tgif_password"), "yes" if os.environ.get("MH_DPW") else "skipped"))
PY
