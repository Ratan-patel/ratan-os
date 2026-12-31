#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "Checking shell syntax across ratan-os..."
while IFS= read -r -d '' f; do
  bash -n "$f"
done < <(find . -path './.git' -prune -o \( -name '*.sh' -o -path '*/usr/local/bin/*' -o -path '*/auto/config' \) -type f -print0)

echo "Checking executable bits on binaries and scripts..."
for bin in \
  config/includes.chroot/usr/local/bin/sentinel-audit \
  lite/config/includes.chroot/usr/local/bin/ratan-audit \
  lite/config/includes.chroot/usr/local/bin/ratan-collections \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-ai \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-audit \
  lite-ai/config/includes.chroot/usr/local/bin/ratan-collections \
  scripts/build_data_iso.py; do
  [[ -x "$bin" ]] || { echo "FAIL: missing executable bit on $bin" >&2; exit 1; }
done

echo "Checking Debian Trixie config & security invariants..."
grep -q '^LB_KEYRING_PACKAGES="debian-archive-keyring"$' config/chroot
if grep -rnE 'archive\.ubuntu\.com|ubuntu-keyring|LB_HDD_LABEL="UBUNTU"|/srv/ubuntu-live' config/ lite/config/ lite-ai/config/; then
  echo "FAIL: Ubuntu leftover detected in live-build config" >&2
  exit 1
fi
for chroot_cfg in config/chroot lite/config/chroot lite-ai/config/chroot; do
  grep -q '^LB_SECURITY="true"$' "$chroot_cfg" || { echo "FAIL: LB_SECURITY not true in $chroot_cfg" >&2; exit 1; }
done
for auto_cfg in auto/config lite/auto/config lite-ai/auto/config; do
  grep -q -- '--security true' "$auto_cfg" || { echo "FAIL: --security true missing in $auto_cfg" >&2; exit 1; }
done
for desk in \
  lite/config/includes.chroot/etc/skel/Desktop/Ratan-OS-Lite-Collections.desktop \
  lite-ai/config/includes.chroot/etc/skel/Desktop/Ratan-OS-Lite-Collections.desktop \
  lite-ai/config/includes.chroot/etc/skel/Desktop/Ratan-OS-Lite-AI-Assistant.desktop; do
  grep -q -- '--hold' "$desk" || { echo "FAIL: --hold missing in $desk" >&2; exit 1; }
done
if grep -nE ':\$\{LD_LIBRARY_PATH:-\}' lite-ai/config/includes.chroot/usr/local/bin/ratan-ai; then
  echo "FAIL: CWE-426 empty LD_LIBRARY_PATH risk detected in ratan-ai" >&2
  exit 1
fi
if grep -q 'SentinelOS' config/includes.chroot/usr/local/bin/sentinel-audit; then
  echo "FAIL: SentinelOS banner leftover in sentinel-audit" >&2
  exit 1
fi

echo "Testing offline ratan-collections, ratan-ai, and audit scripts..."
./lite-ai/config/includes.chroot/usr/local/bin/ratan-collections >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai help >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai status >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai doctor >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --version | grep -q "1.7.0"
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --help >/dev/null
./config/includes.chroot/usr/local/bin/sentinel-audit --help >/dev/null

set +e
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --invalid-option >/dev/null 2>&1
rc_ra=$?
./config/includes.chroot/usr/local/bin/sentinel-audit --invalid-option >/dev/null 2>&1
rc_sa=$?
set -e
[[ "$rc_ra" -eq 2 ]] || { echo "FAIL: ratan-audit unknown flag exited $rc_ra (expected 2)" >&2; exit 1; }
[[ "$rc_sa" -eq 2 ]] || { echo "FAIL: sentinel-audit unknown flag exited $rc_sa (expected 2)" >&2; exit 1; }

TMP_AUD="$(mktemp -d)"
trap 'rm -rf "$TMP_AUD"' EXIT
./lite-ai/config/includes.chroot/usr/local/bin/ratan-audit --json --sarif --html --markdown --csv --cbom --sbom "$TMP_AUD/out.txt" >/dev/null
python3 - "$TMP_AUD/out.json" "$TMP_AUD/out.sarif.json" "$TMP_AUD/out.html" "$TMP_AUD/out.md" "$TMP_AUD/out.csv" "$TMP_AUD/out.cbom.json" "$TMP_AUD/out.sbom.json" <<'PY'
import json
import os
import sys

j = json.load(open(sys.argv[1], encoding="utf-8"))
s = json.load(open(sys.argv[2], encoding="utf-8"))
html_txt = open(sys.argv[3], encoding="utf-8").read()
c = json.load(open(sys.argv[6], encoding="utf-8"))
b = json.load(open(sys.argv[7], encoding="utf-8"))

assert j["version"] == "1.7.0"
for key in (
    "external_listening_count",
    "pqc_ssh_kex_supported",
    "pqc_ssh_kex_enabled",
    "pqc_openssl_available",
    "firewall_status",
    "world_writable_truncated",
    "suid_truncated",
    "sysctl_hardened_count",
    "hardening_score",
):
    assert key in j, f"Missing JSON key: {key}"

assert s["version"] == "2.1.0"
rules = s["runs"][0]["tool"]["driver"]["rules"]
assert isinstance(rules, list) and len(rules) > 0
rule_ids = {r["id"] for r in rules}
for r in s["runs"][0]["results"]:
    assert r["ruleId"] in rule_ids
    assert len(r["locations"]) >= 1

assert c["$schema"] == "http://cyclonedx.org/schema/bom-1.7.schema.json"
assert c["bomFormat"] == "CycloneDX"
assert c["specVersion"] == "1.7"
assert b["bomFormat"] == "CycloneDX" and b["specVersion"] == "1.7" and b["serialNumber"].startswith("urn:uuid:")
assert "mitreAttack" in s["runs"][0]["properties"]
assert c["serialNumber"].startswith("urn:uuid:")
valid_asset_types = {"algorithm", "certificate", "protocol", "related-crypto-material"}
for comp in c["components"]:
    if comp["type"] == "cryptographic-asset":
        assert comp["cryptoProperties"]["assetType"] in valid_asset_types

assert 'meta name="viewport"' in html_txt
assert "default-src 'none'; style-src 'unsafe-inline'" in html_txt
assert os.path.isfile(sys.argv[4]) and os.path.isfile(sys.argv[5])
PY

cmp -s lite/config/includes.chroot/usr/local/bin/ratan-audit lite-ai/config/includes.chroot/usr/local/bin/ratan-audit

echo "Testing pure-Python ISO 9660 + Joliet builder round-trip..."
mkdir -p "$TMP_AUD/iso_src/sub"
echo "ratan-os-iso-ok" > "$TMP_AUD/iso_src/sub/readme-long-name.txt"
python3 scripts/build_data_iso.py "$TMP_AUD/iso_src" "$TMP_AUD/test.iso" --volume-id "RATAN_TEST" --verify >/dev/null

echo "Running Python unit tests (standard and -O)..."
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 python3 -O -m unittest discover -s tests -v

echo "All ratan-os v1.7.0 static, script & unit checks PASSED."
