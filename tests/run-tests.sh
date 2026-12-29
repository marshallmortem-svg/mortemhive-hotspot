#!/usr/bin/env bash
# run-tests.sh — local fixtures for the guard, display assert and settings seed.
# No root, no hardware: everything runs against temp files / a fake root.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; KIT="$(cd "$HERE/.." && pwd)"
S="$KIT/image/scripts"; FX="$HERE/fixtures"
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  ok   $1"; }
bad() { fail=$((fail+1)); echo "  FAIL $1"; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT

echo "== guard =="
guard() { MMDVM_CONF="$T/m" DMRGW_CONF="$T/g" GUARD_REASON="$T/reason" bash "$S/hotspot-config-guard.sh" >/dev/null 2>&1; }
cp "$KIT/image/configs/mmdvmhost" "$T/m"; cp "$KIT/image/configs/dmrgateway" "$T/g"
guard; check "shipped image is refused" "[ $? = 1 ]"
for cs in "" n0call M1ABC mt1998 YOUR_CALL; do
  printf '[General]\nCallsign=%s\nId=3109999\n' "$cs" > "$T/m"; guard
  check "placeholder callsign '${cs:-empty}' refused" "[ $? = 1 ]"
done
for id in "" 1234567 310999 31099990; do
  printf '[General]\nCallsign=N0TST\nId=%s\n' "$id" > "$T/m"; guard
  check "bad DMR ID '${id:-empty}' refused" "[ $? = 1 ]"
done
printf '[General]\nCallsign=n0tst\nId=3109999\n' > "$T/m"
guard; check "enabled BM with CHANGE_ME refused" "[ $? = 1 ] && grep -q CHANGE_ME '$T/reason'"
sed -i 's/CHANGE_ME/EXAMPLE_BM_PW/; s/^Id=1234567$/Id=3109999/' "$T/g"
guard; check "configured station passes (disabled TGIF/XLX ignored)" "[ $? = 0 ] && [ ! -e '$T/reason' ]"
sed -i '/^\[DMR Network 1\]/,/^\[/ s/^Id=3109999$/Id=310999901/' "$T/g"
guard; check "ESSID suffix accepted" "[ $? = 0 ]"
sed -i '/^\[DMR Network 1\]/,/^\[/ s/^Id=310999901$/Id=3100001/' "$T/g"
guard; check "enabled network with foreign Id refused" "[ $? = 1 ]"

echo "== display assert =="
printf '[General]\nDisplay=OLED\n[Nextion]\nDisplay=OLED\n' > "$T/d"
MMDVM_CONF="$T/d" OLED_ENABLED=enabled ASSERT_LOCK="$T/l" bash "$S/hotspot-display-assert.sh"
check "[General] Display set to None" "grep -A1 '^\[General\]' '$T/d' | grep -q '^Display=None$'"
check "other sections untouched" "grep -A1 '^\[Nextion\]' '$T/d' | grep -q '^Display=OLED$'"
printf '[General]\nDisplay=OLED\n' > "$T/d2"
MMDVM_CONF="$T/d2" OLED_ENABLED=disabled bash "$S/hotspot-display-assert.sh"
check "opt-out leaves the file alone" "grep -q '^Display=OLED$' '$T/d2'"

echo "== settings seed =="
mkroot() {
  R="$T/root-$1"; mkdir -p "$R/boot" "$R/run" "$R/etc/wpa_supplicant"
  cp "$KIT/image/configs/mmdvmhost" "$KIT/image/configs/dmrgateway" "$R/etc/"
  cp "$FX/settings/wpa_supplicant.conf" "$R/etc/wpa_supplicant/"
}
apply() { MORTEMHIVE_ROOT="$R" python3 "$S/mortemhive-settings-apply.py"; }
mkroot absent; out=$(apply); check "absent seed: silent exit 0" "[ $? = 0 ] && [ -z \"\$out\" ]"
mkroot good; cp "$FX/settings/mortemhive-settings.conf" "$R/boot/"
# shellcheck disable=SC2034  # used inside check() eval strings
out=$(apply 2>&1); rc=$?
check "apply exits 0" "[ $rc = 0 ]"
check "callsign upper-cased into [General]" "grep -A3 '^\[General\]' '$R/etc/mmdvmhost' | grep -q '^Callsign=N0TST$'"
check "Id into [General]" "grep -A4 '^\[General\]' '$R/etc/mmdvmhost' | grep -q '^Id=3109999$'"
check "Id into enabled DMR Network 1" "awk '/^\[DMR Network 1\]/{f=1;next}/^\[/{f=0}f' '$R/etc/dmrgateway' | grep -q '^Id=3109999$'"
check "BM password into DMR Network 1" "awk '/^\[DMR Network 1\]/{f=1;next}/^\[/{f=0}f' '$R/etc/dmrgateway' | grep '^Password' | grep -q EXAMPLE_BM_PW"
check "TGIF password into the TGIF section" "awk '/^\[DMR Network 4\]/{f=1;next}/^\[/{f=0}f' '$R/etc/dmrgateway' | grep '^Password' | grep -q EXAMPLE_TGIF_PW"
check "TGIF stays disabled" "awk '/^\[DMR Network 4\]/{f=1;next}/^\[/{f=0}f' '$R/etc/dmrgateway' | grep -q '^Enabled=0$'"
W="$R/etc/wpa_supplicant/wpa_supplicant.conf"
check "old networks replaced" "! grep -q EXAMPLE_OLD_NET '$W'"
check "2 networks written" "[ \$(grep -c 'network={' '$W') = 2 ]"
check "header kept, country updated" "grep -q '^ctrl_interface=' '$W' && grep -q '^update_config=1' '$W' && grep -q '^country=GB$' '$W'"
check "wpa file mode 600" "[ \$(stat -c %a '$W') = 600 ]"
check "dashboard password via chpasswd input" "grep -qx 'pi-star:EXAMPLE_DASH_PW' '$R/chpasswd.out'"
check "seed deleted from boot" "[ ! -e '$R/boot/mortemhive-settings.conf' ]"
check "no secret in the log output" "! printf '%s' \"\$out\" | grep -q EXAMPLE_"
check "log lists what was applied" "printf '%s' \"\$out\" | grep -q 'applied callsign, dmr_id, 2 wifi networks'"
check "unknown section warned" "printf '%s' \"\$out\" | grep -q 'unknown section \[future\]'"
sum1=$(cat "$R"/etc/mmdvmhost "$R"/etc/dmrgateway "$W" | sha256sum)
cp "$FX/settings/mortemhive-settings.conf" "$R/boot/"; apply >/dev/null 2>&1
sum2=$(cat "$R"/etc/mmdvmhost "$R"/etc/dmrgateway "$W" | sha256sum)
check "idempotent (second apply changes nothing)" "[ \"$sum1\" = \"$sum2\" ]"
G="$R/etc"; MMDVM_CONF="$G/mmdvmhost" DMRGW_CONF="$G/dmrgateway" GUARD_REASON="$R/run/r" bash "$S/hotspot-config-guard.sh" >/dev/null 2>&1
check "guard accepts the seeded station" "[ $? = 0 ]"
mkroot bad; cp "$FX/settings/bad-line3.conf" "$R/boot/mortemhive-settings.conf"
before=$(sha256sum < "$R/etc/mmdvmhost")
apply >/dev/null 2>&1; rc=$?
check "parse error exits 0" "[ $rc = 0 ]"
check "parse error leaves the file in place" "[ -e '$R/boot/mortemhive-settings.conf' ]"
check "parse error reports line 3" "grep -q 'line 3' '$R/run/mortemhive-settings.error'"
check "parse error applies nothing" "[ \"$before\" = \"\$(sha256sum < '$R/etc/mmdvmhost')\" ]"
mkroot fw; mkdir -p "$R/boot/firmware"; cp "$FX/settings/mortemhive-settings.conf" "$R/boot/firmware/"
apply >/dev/null 2>&1; check "/boot/firmware/ location accepted" "[ ! -e '$R/boot/firmware/mortemhive-settings.conf' ] && grep -q '^Callsign=N0TST$' '$R/etc/mmdvmhost'"

echo "== settings export (round trip) =="
R="$T/root-good"; E="$T/exported.conf"
MH_DASH_PW=EXAMPLE_NEW_PW bash "$S/mortemhive-settings-export.sh" --root "$R" --out "$E" >/dev/null
check "export written mode 600" "[ \$(stat -c %a '$E') = 600 ]"
check "export has no password hash" "! grep -q '\\\$6\\\$' '$E'"
mkroot rt; cp "$E" "$R/boot/mortemhive-settings.conf"; apply >/dev/null 2>&1
check "export -> apply round trip reproduces the configs" "cmp -s '$T/root-good/etc/mmdvmhost' '$R/etc/mmdvmhost' && cmp -s '$T/root-good/etc/dmrgateway' '$R/etc/dmrgateway' && cmp -s '$T/root-good/etc/wpa_supplicant/wpa_supplicant.conf' '$R/etc/wpa_supplicant/wpa_supplicant.conf'"

echo; echo "passed: $pass  failed: $fail"
[ "$fail" = 0 ]
