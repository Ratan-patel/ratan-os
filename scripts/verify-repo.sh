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

echo "Testing offline ratan-collections and ratan-ai help/status..."
./lite-ai/config/includes.chroot/usr/local/bin/ratan-collections >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai help >/dev/null
./lite-ai/config/includes.chroot/usr/local/bin/ratan-ai status >/dev/null

echo "All ratan-os static & script checks PASSED."
