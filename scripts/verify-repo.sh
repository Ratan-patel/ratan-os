#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "Checking shell syntax across ratan-os..."
while IFS= read -r -d '' f; do
  bash -n "$f"
done < <(find . -path './.git' -prune -o \( -name '*.sh' -o -path '*/usr/local/bin/*' -o -path '*/auto/config' \) -type f -print0)

echo "Checking executable bits on binaries and desktop targets..."
for bin in \
  config/includes.chroot/usr/local/bin/sentinel-audit \
  lite/config/includes.chroot/usr/local/bin/ratan-audit \
  lite/config/includes.chroot/usr/local/bin/ratan-collections \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-ai \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-audit \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-collections; do
  [[ -x "$bin" ]] || { echo "FAIL: missing executable bit on $bin" >&2; exit 1; }
done

echo "Testing offline ratan-collections, ratan-ai, and audit scripts..."
./lite-ai/config/includes.chroot/usr/local/bin/ratan-collections >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai help >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai status >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai doctor >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --version | grep -q "1.7.0"
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --help >/dev/null
./config/includes.chroot/usr/local/bin/sentinel-audit --help >/dev/null
TMP_AUD="$(mktemp -d)"
trap 'rm -rf "$TMP_AUD"' EXIT
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --json --sarif --html --markdown --csv --cbom --sbom "$TMP_AUD/out.txt" >/dev/null
python3 -c 'import json,os,sys; j=json.load(open(sys.argv[1])); s=json.load(open(sys.argv[2])); c=json.load(open(sys.argv[6])); b=json.load(open(sys.argv[7])); assert j["version"]=="1.7.0" and "external_listening_count" in j and "pqc_ssh_kex_available" in j and "sysctl_hardened_count" in j and "hardening_score" in j and s["version"]=="2.1.0" and "mitreAttack" in s["runs"][0]["properties"] and c["bomFormat"]=="CycloneDX" and c["specVersion"]=="1.7" and b["bomFormat"]=="CycloneDX" and b["specVersion"]=="1.7" and os.path.isfile(sys.argv[3]) and os.path.isfile(sys.argv[4]) and os.path.isfile(sys.argv[5])' "$TMP_AUD/out.json" "$TMP_AUD/out.sarif.json" "$TMP_AUD/out.html" "$TMP_AUD/out.md" "$TMP_AUD/out.csv" "$TMP_AUD/out.cbom.json" "$TMP_AUD/out.sbom.json"
cmp -s lite/config/includes.chroot/usr/local/bin/ratan-audit lite-ai/config/includes.chroot/usr/local/bin/ratan-audit

echo "Testing pure-Python ISO 9660 + Joliet builder round-trip..."
mkdir -p "$TMP_AUD/iso_src/sub"
echo "ratan-os-iso-ok" > "$TMP_AUD/iso_src/sub/readme-long-name.txt"
python3 scripts/build_data_iso.py "$TMP_AUD/iso_src" "$TMP_AUD/test.iso" --volume-id "RATAN_TEST" --verify >/dev/null



echo "All ratan-os static & script checks PASSED."
