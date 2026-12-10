#!/bin/bash
# shellcheck disable=SC2154 # the host prepends kernel_pkg=linux-bigNN
# Second boot, Secure Boot on, still the stable kernel: proves the stable
# system boots through the signed chain, then installs the kernel and headers
# under test from the second disk (a tar of the packages, with their .sig).
set -euo pipefail
pkgs=/var/lib/lts-gate/pkgs
mkdir -p "$pkgs"
tar -xf /dev/vdb -C "$pkgs"
if big-secureboot status >/dev/null; then
  printf 'GATE: base status ok\n'
else
  printf 'GATE: base status failed\n'
  big-secureboot status || true
  exit 1
fi
# pacman checks each package's .sig next to it (LocalFileSigLevel).
pacman -U --noconfirm "$pkgs/$kernel_pkg"-{[0-9],headers-}*.pkg.tar.zst
printf 'GATE: upgrade ok %s\n' "$(pacman -Q "$kernel_pkg")"
