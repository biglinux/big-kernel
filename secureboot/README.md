# BigLinux Secure Boot keys

Two keys sign what shim and the kernel check:

| Key | Where it lives | What it does |
|---|---|---|
| **CA** (`biglinux-secureboot-ca`) | offline, with the maintainers | Users enroll its certificate as a MOK, once. It signs certificates only. |
| **Signing key** (`biglinux-secureboot-signing`) | the CI, secret `SECUREBOOT_SIGNING_KEY` | Signs the kernel image, the out-of-tree modules and the GRUB of big-secureboot, after the build. |

shim trusts what the signing key signs because the CA issued its certificate;
the kernel trusts the modules because every linux-big has the signing
certificate built in (`CONFIG_SYSTEM_TRUSTED_KEYS`). A new signing key reaches
every machine with the next packages: no one enrolls anything again.

## Set up the keys (once)

Until both certificates are committed, `prepare()` of the kernels and of
big-secureboot stops with a message saying so, and the test that the CA issued
the signing certificate is skipped. Do the steps in order: each one needs the
one before.

### 1. Create the keys

On a machine you trust, offline if you can:

```bash
secureboot/make-keys.sh ca ~/biglinux-sb          # the CA; keep its .key offline, backed up twice
secureboot/make-keys.sh signing ~/biglinux-sb     # the signing key the CA certifies
cp ~/biglinux-sb/biglinux-secureboot-ca.crt ~/biglinux-sb/biglinux-secureboot-signing.crt secureboot/
```

`make-keys.sh ca` asks for a passphrase and encrypts the CA's key with it;
`make-keys.sh signing` asks for it again to certify the signing key. Keep the
passphrase apart from the key's backups.

### 2. Commit the certificates

```bash
python3 -m unittest discover -s .github/scripts   # now also checks the CA issued the signing certificate
git add secureboot/biglinux-secureboot-ca.crt secureboot/biglinux-secureboot-signing.crt
```

Commit them before the PKGBUILDs that read them reach `main`, or with them:
the watchers run `prepare()` on `main`.

### 3. Prepare the CI

In biglinux/build-package:

- Its default branch must hold the job that signs after the build
  (`secureboot-sign` in `.github/workflows/_secure-package-pipeline.yml`, which
  runs `scripts/secureboot-sign.sh`) before this repository's `main` gets these
  PKGBUILDs. They no longer sign anything themselves, so an older pipeline
  would publish the kernels unsigned.
- Create the environment `secureboot` (Settings, Environments), limited to the
  branches that publish:

  | Name | Kind | Value |
  |---|---|---|
  | `SECUREBOOT_SIGNING_KEY` | secret | `biglinux-secureboot-signing.key` |
  | `SECUREBOOT_SIGNING_CERT` | variable | `biglinux-secureboot-signing.crt` |
  | `SECUREBOOT_CA_CERT` | variable | `biglinux-secureboot-ca.crt` |

- The two variables must be the committed certificates: the kernels build in
  `secureboot/biglinux-secureboot-signing.crt`, and a module signed with
  another key does not load under Secure Boot. Compare the fingerprints
  (`openssl x509 -noout -fingerprint -sha256 -in FILE`) of what you pasted
  and of the files in `secureboot/`.
- Delete `biglinux-secureboot-signing.key` from your machine. The CA's `.key`
  never goes to the CI or to a repository.
- Remove the secret `SECUREBOOT_KEY`, the "BigLinux Secure Boot 2026" key the
  earlier pipeline signed with: nothing uses it any more, and
  `big-secureboot/retired/` asks machines to remove it from their MOK list.

### 4. Test before publishing

On a test machine, or a VM with OVMF's Secure Boot firmware, Microsoft's keys
in its variables (`virt-fw-vars --enroll-microsoft`) and a TPM (swtpm). Build
big-secureboot and a kernel locally and install them, then sign the GRUB and
the kernel image in place, as the CI does (big-secureboot leaves the ESP alone
until its GRUB is signed):

```bash
sudo sbsign --key KEY --cert CRT --output /usr/share/big-secureboot/grubx64.efi /usr/share/big-secureboot/grubx64.efi
sudo sbsign --key KEY --cert CRT --output /usr/lib/modules/VERSION/vmlinuz /usr/lib/modules/VERSION/vmlinuz
sudo cp /usr/lib/modules/VERSION/vmlinuz /boot/vmlinuz-linux-bigNN
```

A locally built module package is not signed: for the module row, install a
kernel and its module package from a testing build, which the CI signs.

| Check | Expected |
|---|---|
| `sudo big-secureboot enable`, then restart | The blue screen (MokManager) asks to enroll the key; password `big`. |
| Secure Boot on in the firmware, then `big-secureboot status` | Every line `[ok]`, but the IOMMU in a VM without one. |
| `cat /sys/kernel/security/lockdown` | `[integrity]` |
| A module package (`linux-bigNN-v4l2loopback`) | Loads; `modinfo -F signer` names the signing key. |
| A machine set up with the published big-secureboot 1.2.1, upgraded together with the kernels | One blue screen with "Enroll MOK" and "Delete MOK"; then `status` has no MOK besides the BigLinux key. |
| An encrypted install, `sudo big-secureboot tpm enable` | The next starts skip the disk password (`secureboot/TPM.md`). |

### 5. Publish, in this order

1. big-secureboot: it brings the CA. A kernel signed with the new key starts on
   a machine set up with an earlier key only once the CA is enrolled; this
   update requests it (`big-secureboot refresh`), and at the next boot shim
   shows the blue screen once more.
2. The kernels, `linux-big72` and `linux-big73`, with a new pkgrel: they build
   in the signing certificate. They conflict with a big-secureboot older than
   the one that requests the CA.
3. Their module packages, which the module watcher sends once each kernel is
   published.

A machine set up with an earlier key is asked to remove it only once no
installed kernel is signed with it: shim would refuse that kernel, and its
modules would not load. On most machines the request comes with the kernel
update, on the same blue screen as the CA when both arrive together.

The watcher does not rebuild a version already published, and pacman does not
replace an installed package of the same version: a package already published
needs a new pkgrel.

## Replace the signing key

Before it expires (five years), or at once if it leaked:

```bash
# Keep the old certificate: revoking the old key needs it. Its private key
# was deleted after it went to the CI.
mv ~/biglinux-sb/biglinux-secureboot-signing.crt ~/biglinux-sb/old-signing.crt
secureboot/make-keys.sh signing ~/biglinux-sb
```

Commit the new `biglinux-secureboot-signing.crt`, put the new key and
certificate in the `secureboot` environment, and rebuild the kernels and every
module package together, each with a new pkgrel: a kernel trusts the modules
signed with the key whose certificate it carries.

A leaked signing key stays trusted by shim until its certificate is revoked
(`mokutil --mokx --import`, confirmed on the blue screen of every machine);
only a new CA, enrolled again by everyone, removes it for good. Keep the CA's
key where no CI and no network reaches it.
