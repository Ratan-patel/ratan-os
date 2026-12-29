#!/usr/bin/env bash
set -Eeuo pipefail

ISO="${1:-artifacts/ratan-os-lite-amd64.iso}"
[[ -f "$ISO" ]] || { echo "ISO not found: $ISO" >&2; exit 2; }

DEFAULT_ACCEL="tcg"
[[ -r /dev/kvm && -w /dev/kvm ]] && DEFAULT_ACCEL="kvm"

HOST_MB=4096
[[ -r /proc/meminfo ]] && HOST_MB="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)"
HOST_CPUS="$(nproc 2>/dev/null || echo 2)"
if (( HOST_MB <= 5632 )); then
  AUTO_RAM="2048"; AUTO_CPUS=2
elif (( HOST_MB <= 12288 )); then
  AUTO_RAM="4096"; AUTO_CPUS=$(( HOST_CPUS >= 4 ? 4 : HOST_CPUS ))
else
  AUTO_RAM="6144"; AUTO_CPUS=$(( HOST_CPUS >= 4 ? 4 : HOST_CPUS ))
fi

exec qemu-system-x86_64 \
  -M pc \
  -accel "${QEMU_ACCEL:-$DEFAULT_ACCEL}" \
  -m "${RATAN_QEMU_RAM:-$AUTO_RAM}" \
  -smp "${RATAN_QEMU_CPUS:-$AUTO_CPUS}" \
  -cdrom "$ISO" \
  -boot order=d \
  -nic user,model=e1000 \
  -display "${RATAN_QEMU_DISPLAY:-gtk}"