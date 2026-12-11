#!/bin/bash
# Builds the test VM's disk from BigLinux stable as users have it: the kernel
# series under test and its headers (the VM has no network to fetch their
# dependencies), big-secureboot and GRUB, plus the unit that runs the
# host's script at each boot (guest/). Writes, in OUT:
#   disk.raw  GPT with an ESP and a btrfs root in @. The ESP holds only a plain
#             GRUB at the fallback path that boots the kernel directly, until
#             setup.sh installs the real chain.
#   ca.der    the key big-secureboot enrolls, for the host to put in MokList.
# Needs podman (or docker) and no privileges: the file systems are built from
# directories, never mounted.
# Usage: image.sh OUT SERIES
set -euo pipefail
die() {
  printf '%s\n' "$*" >&2
  exit 1
}
(($# == 2)) || die "usage: image.sh OUT SERIES"
[[ $2 == +([0-9]) ]] || die "SERIES is the kernel series, as 73"
out=$(realpath "$1")
kernel=linux-big$2
here=$(dirname "$(realpath "$0")")
image=docker.io/talesam/community-build:latest
if command -v podman >/dev/null; then
  engine=podman
  # Root in a rootless container is the user outside it.
  owner=0:0
else
  engine=docker
  owner=$(id -u):$(id -g)
fi
root=lts-gate-root
disk=lts-gate-disk
cleanup() { "$engine" rm -f "$root" "$disk" >/dev/null 2>&1 || true; }
cleanup
trap cleanup EXIT

"$engine" run -d --name "$root" --memory=4g -v "$here/guest":/guest:ro "$image" sleep infinity >/dev/null
"$engine" exec -u root -i -e KERNEL="$kernel" "$root" bash -s <<'EOF'
set -euo pipefail
# The repositories of an installed BigLinux (iso-profiles' root overlay).
cat >/etc/pacman.conf <<'C'
[options]
HoldPkg = pacman glibc manjaro-system
Architecture = auto
SigLevel = Required DatabaseNever
LocalFileSigLevel = Optional
[biglinux-priority]
SigLevel = PackageRequired
Server = https://packages.biglinux.com.br/$repo/$arch
[core]
SigLevel = PackageRequired
Include = /etc/pacman.d/mirrorcdn
[extra]
SigLevel = PackageRequired
Include = /etc/pacman.d/mirrorcdn
[multilib]
SigLevel = PackageRequired
Include = /etc/pacman.d/mirrorcdn
[biglinux-stable]
SigLevel = PackageRequired
Server = https://packages.biglinux.com.br/$repo/$arch
[biglinux-extra]
SigLevel = PackageRequired
Server = https://packages.biglinux.com.br/$repo/$arch
C
if ! pacman -Syu --noconfirm --needed "$KERNEL" "$KERNEL-headers" big-secureboot mkinitcpio systemd \
  systemd-sysvcompat grub efibootmgr mokutil btrfs-progs dosfstools libarchive \
  >/root/pacman.log 2>&1; then
  tail -20 /root/pacman.log
  exit 1
fi
pacman -Q "$KERNEL" big-secureboot grub
rm -f /var/cache/pacman/pkg/*

# A container has no hardware for autodetect to find: build the initramfs
# for the VM's disks.
sed -i 's/^MODULES=.*/MODULES=(virtio_pci virtio_blk btrfs)/' /etc/mkinitcpio.conf
for dir in /usr/lib/modules/*/; do
  [[ -f $dir/pkgbase && $(<"$dir/pkgbase") == "$KERNEL" ]] || continue
  install -m644 "$dir/vmlinuz" "/boot/vmlinuz-$KERNEL"
  kver=${dir%/}
  if ! mkinitcpio -k "${kver##*/}" -g "/boot/initramfs-$KERNEL.img" -S autodetect \
    >/root/mkinitcpio.log 2>&1; then
    tail /root/mkinitcpio.log
    exit 1
  fi
done

sed -i -e 's/^GRUB_TIMEOUT=.*/GRUB_TIMEOUT=1/' \
  -e 's/^#\?GRUB_CMDLINE_LINUX=.*/GRUB_CMDLINE_LINUX="console=tty0 console=ttyS0,115200"/' \
  -e '/^#\?GRUB_TERMINAL/d' -e '/^#\?GRUB_SERIAL_COMMAND/d' \
  -e 's/^GRUB_DISTRIBUTOR=.*/GRUB_DISTRIBUTOR="BigLinux"/' /etc/default/grub
cat >>/etc/default/grub <<'G'
GRUB_TERMINAL_INPUT="console serial"
GRUB_TERMINAL_OUTPUT="gfxterm serial"
GRUB_SERIAL_COMMAND="serial --unit=0 --speed=115200"
G
cat >/etc/fstab <<'F'
LABEL=ltsroot  /          btrfs  rw,relatime,subvol=@  0 0
LABEL=ESP      /boot/efi  vfat   rw,relatime           0 2
F
mkdir -p /boot/efi
echo lts-gate >/etc/hostname
: >/etc/machine-id
passwd -d root >/dev/null
echo qemu_fw_cfg >/etc/modules-load.d/lts-gate.conf
install -Dm755 /guest/stage.sh /usr/local/bin/lts-gate-stage
install -Dm644 /guest/lts-gate-stage.service /etc/systemd/system/lts-gate-stage.service
systemctl enable lts-gate-stage.service >/dev/null 2>&1
systemctl mask systemd-firstboot.service serial-getty@ttyS0.service >/dev/null 2>&1
EOF
"$engine" cp "$root:/usr/share/big-secureboot/big-secureboot.der" "$out/ca.der"
"$engine" stop -t 0 "$root" >/dev/null

# The root file system is built in memory: mkfs.btrfs reads the tree and
# writes the image in small pieces, which took 50 minutes on a host whose disk
# serves a few dozen random reads a second. Compressed, as BigLinux mounts it,
# the tree and the image fit in about 3.5 GB.
"$engine" run -d --name "$disk" --memory=6g --tmpfs /work:size=5g -v "$out":/out "$image" sleep infinity >/dev/null
"$engine" exec -u root "$disk" bash -c 'pacman -Sy --noconfirm --needed dosfstools mtools btrfs-progs grub >/dev/null && mkdir -p /work/fs/@'
"$engine" export "$root" | "$engine" exec -i -u root "$disk" tar -x -C /work/fs/@ --exclude=./guest
"$engine" exec -u root -i -e KERNEL="$kernel" -e OWNER="$owner" "$disk" bash -s <<'EOF'
set -euo pipefail
cd /work
rm -f fs/@/.dockerenv fs/@/run/.containerenv
cat >grub-first.cfg <<G
serial --unit=0 --speed=115200
terminal_input serial console
terminal_output serial console
search --no-floppy --label --set=root ltsroot
linux /@/boot/vmlinuz-$KERNEL root=LABEL=ltsroot rootflags=subvol=@ rw console=tty0 console=ttyS0,115200
initrd /@/boot/initramfs-$KERNEL.img
boot
G
grub-mkimage -O x86_64-efi -p /EFI/BOOT -c grub-first.cfg -o BOOTX64.EFI \
  normal configfile linux boot echo test search search_label part_gpt fat btrfs serial terminal \
  minicmd zstd gzio all_video efi_gop
truncate -s 256M esp.img
mkfs.fat -F 32 -n ESP esp.img >/dev/null
export MTOOLS_SKIP_CHECK=1
mmd -i esp.img ::/EFI ::/EFI/BOOT
mcopy -i esp.img BOOTX64.EFI ::/EFI/BOOT/BOOTX64.EFI
truncate -s 8G root.img
mkfs.btrfs -q -L ltsroot --rootdir fs --subvol @ --compress zstd:1 root.img
rm -rf fs
rm -f /out/disk.raw
truncate -s $((1 + 256 + 8 * 1024 + 1))M /out/disk.raw
sfdisk -q /out/disk.raw <<P
label: gpt
start=2048, size=$((256 * 2048)), type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name=ESP
start=$((2048 + 256 * 2048)), size=$((8 * 1024 * 2048)), type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name=root
P
dd if=esp.img of=/out/disk.raw bs=1M seek=1 conv=notrunc,sparse status=none
dd if=root.img of=/out/disk.raw bs=1M seek=257 conv=notrunc,sparse status=none
chown "$OWNER" /out/disk.raw
EOF
