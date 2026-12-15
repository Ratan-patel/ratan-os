#!/usr/bin/env bash
set -Eeuo pipefail

ISO="${1:-artifacts/ratan-os-lite-amd64.iso}"
[[ -f "$ISO" ]] || { echo "ISO not found: $ISO" >&2; exit 2; }

DEFAULT_ACCEL="tcg"
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  DEFAULT_ACCEL="kvm"
fi

exec qemu-system-x86_64 \
  -M pc \
  -accel "${QEMU_ACCEL:-$DEFAULT_ACCEL}" \
  -m "${RATAN_QEMU_RAM:-2048}" \
  -smp "${RATAN_QEMU_CPUS:-2}" \
  -cdrom "$ISO" \
  -boot order=d \
  -nic user,model=e1000 \
  -display "${RATAN_QEMU_DISPLAY:-gtk}"
