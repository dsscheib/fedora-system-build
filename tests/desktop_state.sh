#!/usr/bin/env bash
# Run before and after apply in the same VM and diff the two outputs.
set -euo pipefail
root=${1:-/}
printf 'default target: '
systemctl get-default
printf 'display manager: '
systemctl show display-manager.service --property=Id,FragmentPath,UnitFileState | sort
for firewall in firewalld.service nftables.service ufw.service; do
  printf 'firewall %s:\n' "$firewall"
  { systemctl show "$firewall" --property=LoadState,ActiveState,UnitFileState || :; } | sort
done
printf 'desktop sessions:\n'
for relative in usr/share/wayland-sessions usr/share/xsessions; do
  dir="${root%/}/$relative"
  [[ -d "$dir" ]] || continue
  find "$dir" -maxdepth 1 -type f -name '*.desktop' -print0 | sort -z | xargs -0 -r sha256sum
done
