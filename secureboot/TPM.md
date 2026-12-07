# Unlocking an encrypted disk with the TPM: best practices

What the official documentation recommends for unlocking a LUKS disk with a
TPM 2.0 at boot, for the layout BigLinux's installer creates: the whole system,
`/boot` included, inside one LUKS2 volume, opened by GRUB under Secure Boot.
Each point names its source and how `big-secureboot tpm` stands against it.

Sources:

- GNU GRUB Manual 2.16, [TPM2 key protector in GRUB](https://www.gnu.org/software/grub/manual/grub/html_node/TPM2-key-protector.html)
- UAPI Group, [Linux TPM PCR Registry](https://uapi-group.org/specifications/specs/linux_tpm_pcr_registry/)
- systemd, [systemd-cryptenroll(1)](https://www.freedesktop.org/software/systemd/man/latest/systemd-cryptenroll.html)
- [pcr-oracle](https://github.com/okirch/pcr-oracle), the PCR prediction tool the GRUB manual points to
- `tpm2_key_protector_init --help` in GRUB 2.16

## Which tool unlocks the disk

GRUB must open the volume to read its own configuration and the kernel, so the
key has to be released to GRUB: that is GRUB's TPM2 key protector
(`tpm2_key_protector_init`, then `cryptomount -P tpm2`). `systemd-cryptenroll`
binds a key that the initrd uses, which only helps when `/boot` is outside the
encrypted volume. The initrd here opens the disk with `/crypto_keyfile.bin`,
which already lives inside it.

## Practices

### Seal a new random key, keep the passphrase

- GRUB: "it is recommended to seal a new random disk key and use the existing
  password for recovery"; the example adds it with
  `cryptsetup luksAddKey ... --pbkdf=pbkdf2`.
- systemd: "it is generally recommended to ensure a passphrase, a recovery key,
  a FIDO2 token, or a TPM2 key is always enrolled".
- big-secureboot: follows. A 64-byte random key in its own slot (PBKDF2), and
  the installer's passphrase stays.

### Choose the PCRs

What each PCR measures (UAPI registry, GRUB manual):

| PCR | Measured by | Contents | Changes when |
|---|---|---|---|
| 0 | firmware | firmware code | the firmware is updated |
| 2 | firmware | option ROMs, pluggable code | a card or its firmware changes |
| 4 | firmware | boot loaders (shim, GRUB) | shim or GRUB is updated |
| 7 | firmware, shim | Secure Boot state, db/dbx, SBAT | Secure Boot is toggled, keys or dbx change |
| 8 | GRUB | every command and the kernel command line | the GRUB script changes |
| 9 | GRUB | every file GRUB reads, the kernel and initrd | the kernel or initrd changes |
| 14 | shim | MOK certificates and hashes | a MOK is enrolled or removed |

The two documents disagree on the firmware PCRs:

- GRUB: "it is nice to include PCR 0, 2, 4, and 7 to ensure the integrity of
  the firmware and bootloaders"; PCR 8 and 9 need "a sophisticated tool" to
  predict.
- systemd: "it is typically not advisable to use PCRs such as 0 and 2", and
  "encrypted volumes would be bound to some combination of PCRs 7, 11, and 14
  (if shim/MOK is used)". PCR 11 is filled by systemd-stub, which GRUB does not
  use. "Validation through certificates hashes is typically preferable over
  validation through direct measurements."

big-secureboot seals to PCR 4, 7 and 8. PCR 8 holds the commands GRUB ran up
to `cryptomount`, so a configuration other than the one signed into GRUB's
memdisk gets no key. Not bound: 0 and 2 (firmware integrity, at the cost of a
passphrase after each firmware update) and 14 (the MOK list, which changes only
when a key is enrolled or removed).

### Plan for PCR brittleness

- GRUB: a boot loader update changes PCR 4; this "can be mitigated by
  extracting the events from the TPM event log and predict the value with the
  updated bootloader binary". After a firmware update PCR 0 to 7 cannot be
  predicted, "so it is necessary to reboot the system ... and seal or sign the
  sealed key again".
- GRUB and systemd: an authorized (signed) PCR policy lets the key stay sealed
  once while each new set of PCR values is signed. GRUB documents it with
  pcr-oracle; systemd says signed policies are "more useful in scenarios where
  software updates shall be possible".
- big-secureboot: seals again on the first boot after a change
  (`big-secureboot-tpm.service`), so the passphrase is asked once after each
  shim or GRUB update. Not done: predicting PCR 4 at update time, or a signed
  policy (pcr-oracle is not in the Manjaro repositories).

### Use the TPM 2.0 Key File format

- GRUB's help marks the raw format `-k` as "Mainly for backward compatibility.
  Please use '--tpm2key'." The manual's examples use `--tpm2key`, which is also
  what an authorized policy needs.
- big-secureboot: uses the raw format (`TPM2B_PUBLIC` plus `TPM2B_PRIVATE`).

### Cap the PCRs after the key is released

- GRUB: a key sealed to PCR 8 caps itself, since every later GRUB command
  extends PCR 8; with other PCRs, `-c` extends the listed PCRs after release so
  the running system cannot unseal the key again.
- big-secureboot: follows, through PCR 8.

### Storage Root Key and owner hierarchy

- GRUB: the protector uses the SRK "in the owner hierarchy without
  authorization"; an owner password makes unsealing fail and is removed with
  `tpm2_changeauth -c owner -p password`.
- GRUB: in NV index mode, users in the `tss` group can change the NV index that
  holds the key.
- big-secureboot: SRK mode, persistent ECC SRK at `0x81000001`, sealed key on
  the ESP. It refuses with a message when the owner hierarchy has a password.

### Protect GRUB's console and entry editor

- GRUB: once a disk is unlocked by the TPM, the console and the menu entry
  editor ask the LUKS password, "as modifying a boot entry is effectively the
  same as altering the grub.cfg file read from encrypted files". A separate
  GRUB password (superusers) "is not recommended to rely on".
- big-secureboot: follows; it sets no GRUB password.

### Second factor

- systemd offers a TPM PIN, "making the TPM a second factor rather than a
  single point of failure".
- GRUB 2.16's `tpm2_key_protector_init` has no PIN option.
- big-secureboot: TPM only. The login password protects the files on this
  computer; the disk is unreadable in another one.

### Warn before the passphrase

- GRUB prints "PCR Mismatch! Check firmware and bootloader before typing
  passphrase!" when the PCRs differ from the sealed policy: the boot chain
  changed, by an update or by someone else.
- big-secureboot tells the user, before turning the option on, when the
  passphrase comes back: firmware update, TPM reset or clear, motherboard
  repair, Secure Boot off, and once after each boot loader update.
