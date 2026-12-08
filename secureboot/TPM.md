# Unlocking the encrypted disk with the TPM

`big-secureboot tpm` lets the TPM 2.0 open an encrypted install at boot, so
the computer starts to the login screen without the disk password. It is off
until someone turns it on, and only with big-secureboot enabled and Secure
Boot on.

```bash
sudo big-secureboot tpm enable    # asks to confirm, then the disk password
sudo big-secureboot tpm disable   # the disk password is asked at every start again
sudo big-secureboot status        # "the TPM unlocks the disk", or why not
```

## What it protects, and what not

- A disk taken out of the computer stays unreadable: the key is in this
  computer's TPM, which gives it only to the boot chain below.
- Whoever turns the computer on reaches the login screen, and with automatic
  login the desktop: from there the login password protects the files.
- Changing how the computer starts (another boot loader, an older signed GRUB,
  Secure Boot off, a `grub.cfg` written on the ESP) gets no key: GRUB asks the
  disk password. If it is asked when nothing was updated, someone may have
  changed the boot chain.
- Once the TPM opened the disk, GRUB's console and its entry editor ask the
  disk password, and no file of the ESP runs.
- Keep the disk password: it is asked after a firmware update, a TPM clear, a
  motherboard repair, a change of the Secure Boot keys, and once after a shim
  update. If the TPM fails and the password is lost, the data is lost.

## Supported layout

The layout BigLinux's installer creates: `/boot/grub` on a file system directly
on one LUKS2 volume, at `/@/boot/grub` (btrfs) or `/boot/grub`. `tpm enable`
refuses LUKS1, LVM or RAID on LUKS, a second LUKS volume, a separate
`/boot` and another subvolume, an `@` beside a top-level `/boot/grub`, and a
second BigLinux whose own `\EFI\big-secureboot` GRUB could find first.

## How it works

`enable` adds a random 64-byte key to a new LUKS slot (PBKDF2: the key is
random, a slow derivation would only slow GRUB down), seals it with the TPM
and writes the sealed key to `\EFI\big-secureboot\tpm\<LUKS UUID>.key`. The
installer's passphrase stays. `/etc/big-secureboot/tpm.conf` records the LUKS
UUID, the slot and the values the key is sealed to.

The GRUB big-secureboot signs carries its first script, `boot.cfg`, in its
memdisk. It looks for the sealed key, asks the TPM for it
(`tpm2_key_protector_init`, `cryptomount -P tpm2`) and, once the disk is open,
runs the menu of the encrypted `/boot/grub` as a top-level one, which Esc does
not leave; whatever returns from it restarts the computer. When the TPM keeps
the key, the script goes on to the `grub.cfg` next to GRUB on the ESP, which
asks the passphrase.

The key is sealed to three PCRs of the SHA-256 bank:

| PCR | Holds | Changes when |
|---|---|---|
| 4 | the Authenticode digests of shim and GRUB, after the firmware's own events | shim or GRUB is updated |
| 7 | the Secure Boot state and the certificates that verified shim and GRUB | Secure Boot or its keys change |
| 8 | every GRUB command up to the unlock | `boot.cfg` changes |

Every command of `boot.cfg` up to the unlock names no device and reads nothing
from the ESP but the sealed key, so PCR 8 is the same on every boot, through
the boot entry or the fallback path, with a USB disk plugged in or not.

The values are predicted, never copied from whatever booted:

- PCR 4: the firmware's events of this boot, then the digests of the shim and
  GRUB pacman installed in `/usr/share/big-secureboot`.
- PCR 7: this boot's, which must have started the installed shim (and, for
  `enable` and the boot-time reseal, the installed GRUB): it is the only boot
  whose PCR 7 says what theirs will be.
- PCR 8: the SHA-256 of each command `boot.cfg` runs (`tpm.py`,
  `PCR8_COMMANDS`, which a test checks against `boot.cfg`).

So the TPM gives the key only to the chain pacman installed. The package
upgrade (`big-secureboot refresh`) seals the key again for a new GRUB before
the next boot; for a new shim, whose PCR 7 cannot be known in advance, the
disk password is asked once. At each boot `big-secureboot-tpm.service` seals
the key again when the values changed or the TPM lost its storage key, as long
as this boot ran the installed shim and GRUB with Secure Boot on; otherwise it
leaves the sealed key as it is and `status` says why (`recovery-required`).

| `status` says | Do |
|---|---|
| Secure Boot is off, or shim's validation is | Turn Secure Boot on again in the firmware; if it is on, shim's validation is off: `sudo mokutil --enable-validation`, confirmed on the blue screen. The next start unlocks. |
| this boot did not run the installed GRUB | `sudo big-secureboot refresh`, then restart. |
| this boot did not start through the installed shim | Start once through "BigLinux Secure Boot". |
| the TPM event log does not match the TPM's PCRs | The firmware's log is unusable: turn the TPM unlock off. |

A boot whose firmware measures something unusual into PCR 4 (a one-time
choice in the firmware's boot menu, on some machines) asks the password, and
the key is sealed for it; the next ordinary boot asks once more and seals it
back.

`disable` removes the sealed key, then the slot, after checking the key in
`/etc/big-secureboot` opens it. When that key is missing (a restored
snapshot), it names the slot instead of guessing which one to remove.

## Compared with the official practices

Sources: GNU GRUB Manual 2.16, [TPM2 key protector in GRUB](https://www.gnu.org/software/grub/manual/grub/html_node/TPM2-key-protector.html);
UAPI Group, [Linux TPM PCR Registry](https://uapi-group.org/specifications/specs/linux_tpm_pcr_registry/);
systemd, [systemd-cryptenroll(1)](https://www.freedesktop.org/software/systemd/man/latest/systemd-cryptenroll.html).

| Practice | Source | Here |
|---|---|---|
| GRUB, not the initrd, unlocks a disk that holds `/boot` | GRUB; `systemd-cryptenroll` binds a key the initrd uses | GRUB's TPM2 key protector |
| Seal a new random key, keep the passphrase for recovery | GRUB: "it is recommended to seal a new random disk key and use the existing password for recovery" | Followed |
| Leave out PCR 0 and 2 | systemd: "it is typically not advisable to use PCRs such as 0 and 2"; GRUB calls them "nice to include" | Left out: they would ask the password after every firmware update |
| Bind to the MOK list (PCR 14) | systemd, for shim | Left out: PCR 4 pins shim and GRUB themselves, and enrolling an unrelated MOK would cost a password |
| Predict PCR 4 for an update | GRUB: "predict the value with the updated bootloader binary" | Followed for GRUB; a new shim asks the password once |
| A signed (authorized) policy | GRUB and systemd, with pcr-oracle | Not used: the signing key would live on the same disk, it needs the same prediction, and pcr-oracle is not packaged |
| The TPM 2.0 Key File format (`--tpm2key`) | GRUB's help calls the raw format a compatibility one | Raw (`-k`): no packaged tool writes a key file for a predicted PCR policy |
| Cap the PCRs once the key is out | GRUB | PCR 8 caps itself: every later GRUB command extends it |
| SRK in the owner hierarchy, no authorization | GRUB | A persistent ECC P-256 SRK at `0x81000001`; `enable` refuses when the owner hierarchy has a password |
| Ask the disk password for GRUB's console and editor once the TPM unlocked | GRUB | GRUB does it; no GRUB password is set |
| A PIN as a second factor | systemd | Not offered: GRUB 2.16's TPM2 protector has no PIN; its MFA key protector (`mfa_key_protector_init`) could join the TPM with a typed password |
