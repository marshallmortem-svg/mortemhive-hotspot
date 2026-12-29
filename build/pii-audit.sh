#!/usr/bin/env bash
# pii-audit.sh — fail if personal data appears in the given paths.
#
# Layers:
#   1. GENERIC patterns (safe to publish, no literal secrets): credential
#      assignments, ssid= lines, standalone 7–9 digit Id= lines,
#      coordinate lines (paired or keyed, 3+ decimals), e-mail addresses,
#      tokens, and amateur callsign shapes (US + international prefixes;
#      case-sensitive; public attributions and documented placeholder values
#      are excluded per-match).
#   2. Optional local deny-list at build/pii-audit.local (gitignored, NEVER in
#      the repo). Format, one entry per line:
#         plain string   -> content scan (case-insensitive literal)
#         F:string       -> filename scan (substring of a file/folder NAME)
#         #comment       -> ignored
#      Use F: only for DISTINCTIVE identifiers (common surnames as filename
#      rules collide with stock packages and stock timezone data).
#
# Modes:
#   pii-audit.sh [path ...]                  full (generic + local list)
#   pii-audit.sh --filename-only [p...]      names only (local F: rules)
#   pii-audit.sh --filename-only --generic-names [p...]
#                                            + callsign-shaped file NAMES
#                                            (use on MortemHive-owned dirs
#                                            and the boot partition only)
#
# Fails CLOSED: an unreadable/missing target or a scan error is exit 2, not a
# pass. Hits are reported as path:line only — matched values are never printed.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

FILENAME_ONLY=0
GENERIC_NAMES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --filename-only) FILENAME_ONLY=1; shift ;;
    --generic-names) GENERIC_NAMES=1; shift ;;
    *) break ;;
  esac
done

TARGETS=("$@")
if [ ${#TARGETS[@]} -eq 0 ]; then
  TARGETS=("$(cd "$HERE/.." && pwd)")
fi
LOCAL_LIST="${PII_LOCAL_LIST:-$HERE/pii-audit.local}"

for t in "${TARGETS[@]}"; do
  if [ ! -e "$t" ] || [ ! -r "$t" ]; then
    echo "PII AUDIT ERROR: target missing or unreadable: $t"
    exit 2
  fi
done

die_scan() { echo "PII AUDIT ERROR: scan failed ($1) — refusing to pass"; exit 2; }
# scan ARGS... : grep, but a read error (rc>=2) aborts the audit instead of
# being swallowed. rc 1 (no match) is fine.
scan() { local rc=0; grep "$@" || rc=$?; [ "$rc" -le 1 ] || return 2; return 0; }

# credential-looking assignments; ssid lines; standalone DMR IDs; paired OR
# keyed coordinates; e-mails; keys/tokens
GENERIC_CI='psk=[^ "]{8,}|psk="[^"]+"|ssid="[^"]+"|^[[:space:]]*Id=[0-9]{7,9}[[:space:]]*$|sshpass -p [^$]|[0-9]{1,3}[.][0-9]{3,} *[,/] *-?[0-9]{1,3}[.][0-9]{3,}|(Latitude|Longitude)[=:] *[-+]?[0-9]{1,3}[.][0-9]{3,}|@[a-z0-9.-]+[.](com|net|org|edu)|api[_-]?key|secret[=:]|token[=:]|[Pp]assword["]?[=:] *["]?[^" ]+'
# Callsign shapes: 1–2 letter, digit+letter or letter+digit prefix, a digit,
# then 1–4 letters (US, UK 2E0-style, VK, DL, EA, JA ... prefixes).
# Case-SENSITIVE so lower-case tech tokens and hex do not false-positive.
GENERIC_CS='\b([A-Z]{1,2}|[0-9][A-Z]|[A-Z][0-9])[0-9][A-Z]{1,4}\b'
ALLOW_FRAG='^(N0CALL|N0TST|M1ABC|G4KLX|MW0MWZ|CA6JAU|DB9MAT|DF2ET|I2C|P2P|MD5SUMS|SHA256SUMS)$'
# documented placeholder VALUES (not secrets) that may appear in a clean kit;
# N0TST is the test-fixture callsign; (ssid|psk)="%s" are format strings
ALLOW_VAL='([Pp]assword["]?[=:] *["]?(CHANGE_ME|PASSWORD|none|NONE|YOUR_[A-Z_]+|EXAMPLE[A-Z0-9_]*|raspberry|[.][.][.])["]? *$)|(psk=["]?(YOUR_[A-Z_]+|EXAMPLE[A-Z0-9_]*)["]? *$)|(ssid="(YourWiFi|EXAMPLE[A-Za-z0-9_]*)")|(Id=1234567[[:space:]]*$)|((ssid|psk)="%s")'

# input: path:line:content  -> drop allowed lines
clean_filter() {
  grep -v "[.]sha256:" \
    | grep -v "pii-audit[.]local" \
    | grep -vE "$ALLOW_VAL" \
    | grep -vE "pii-audit[.]sh:[0-9]+:(GENERIC_CI|GENERIC_CS|ALLOW_FRAG|ALLOW_VAL|HITS)=" \
    || true
}
loc_only() { awk -F: 'NF>=2 && $2 ~ /^[0-9]+$/ {print $1 ":" $2}'; }

HITS=""
if [ "$FILENAME_ONLY" -eq 0 ]; then
  raw1=$(scan -rniE -I --exclude-dir=.git -- "$GENERIC_CI" "${TARGETS[@]}") || die_scan generic
  _h1=$(printf '%s\n' "$raw1" | clean_filter | loc_only)
  raw2=$(scan -rnE -I --exclude-dir=.git -- "$GENERIC_CS" "${TARGETS[@]}") || die_scan callsign
  _h2=$(printf '%s\n' "$raw2" | grep -v "[.]sha256:" | while IFS= read -r ln; do
          [ -n "$ln" ] || continue
          f=$(printf '%s' "${ln#*:*:}" | grep -oE "$GENERIC_CS" | grep -vE "$ALLOW_FRAG" || true)
          [ -n "$f" ] && printf '%s\n' "$ln"
        done | loc_only)
  HITS="$_h1"$'\n'"$_h2"
fi

if [ "$GENERIC_NAMES" -eq 1 ]; then
  names=$(find "${TARGETS[@]}" -path '*/.git' -prune -o -print 2>/dev/null) || die_scan find
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    b=$(basename "$p")
    f=$(printf '%s' "$b" | grep -oE "$GENERIC_CS" | grep -vE "$ALLOW_FRAG" || true)
    [ -n "$f" ] && HITS="$HITS"$'\n'"FNAME: $p"
  done <<< "$names"
fi

if [ -f "$LOCAL_LIST" ]; then
  echo "strict mode: local deny-list active"
  while IFS= read -r entry || [ -n "$entry" ]; do
    entry="${entry%$'\r'}"
    [ -z "$entry" ] && continue
    case "$entry" in \#*) continue;; esac
    case "$entry" in
      F:*)
        pat="${entry#F:}"
        fh=$(find "${TARGETS[@]}" \( -path "*/.git" -o -path "*/usr/share/zoneinfo" \) -prune \
             -o -iname "*${pat}*" -print) || die_scan "find F: rule"
        [ -n "$fh" ] && HITS="$HITS"$'\n'"$(printf '%s\n' "$fh" | sed 's/^/FNAME: /')"
        ;;
      *)
        if [ "$FILENAME_ONLY" -eq 0 ]; then
          h=$(scan -rniF -I --exclude-dir=.git -e "$entry" -- "${TARGETS[@]}") || die_scan "local rule"
          h=$(printf '%s\n' "$h" | grep -v "[.]sha256:" | grep -v "pii-audit[.]local" | loc_only || true)
          [ -n "$h" ] && HITS="$HITS"$'\n'"$h"
        fi
        ;;
    esac
  done < "$LOCAL_LIST"
fi

if [ -n "$(printf '%s' "$HITS" | tr -d ' \n')" ]; then
  echo "PII AUDIT FAILED (locations only; values are not printed):"
  printf '%s\n' "$HITS" | grep -v '^$' | sort -u
  exit 1
fi
echo "PII audit clean: ${TARGETS[*]}"
