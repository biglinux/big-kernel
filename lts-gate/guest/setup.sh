#!/bin/bash
# First boot, Secure Boot off, on the stable kernel: installs GRUB and lets
# big-secureboot set up the signed chain as on a user's machine. The CA is
# already in MokList (the host put it in the UEFI variables), so nothing waits
# for MokManager.
set -euo pipefail
grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=BigLinux >/dev/null
install -m644 /boot/efi/EFI/BigLinux/grubx64.efi /boot/efi/EFI/BOOT/BOOTX64.EFI
grub-mkconfig -o /boot/grub/grub.cfg >/dev/null 2>&1
big-secureboot enable
printf 'GATE: setup ok\n'
