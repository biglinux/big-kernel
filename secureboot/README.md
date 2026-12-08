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

## Create the keys (once)

On a machine you trust, offline if you can:

```bash
secureboot/make-keys.sh ca ~/biglinux-sb          # the CA; keep its .key offline, backed up twice
secureboot/make-keys.sh signing ~/biglinux-sb     # the signing key the CA certifies
cp ~/biglinux-sb/biglinux-secureboot-ca.crt ~/biglinux-sb/biglinux-secureboot-signing.crt secureboot/
```

`make-keys.sh ca` asks for a passphrase and encrypts the CA's key with it;
`make-keys.sh signing` asks for it again to certify the signing key. Keep the
passphrase apart from the key's backups.

Commit the two `.crt` files. Then, in biglinux/build-package, create the
environment `secureboot` (limited to the branches that publish) with the secret
`SECUREBOOT_SIGNING_KEY` (the content of `biglinux-secureboot-signing.key`) and
the variables `SECUREBOOT_SIGNING_CERT` and `SECUREBOOT_CA_CERT` (the two
certificates). Delete the signing key's file from that machine afterwards; the
CA's `.key` never goes to the CI or to a repository.

Rebuild linux-big, its module packages and big-secureboot, each with a new
pkgrel: the kernel takes the signing certificate in, big-secureboot takes the
CA in. The watcher does not rebuild a version already published, and pacman
does not replace an installed package with the same version.

Publish big-secureboot before the kernels: a kernel signed with the new key
starts on a machine set up with an earlier key only once the CA is enrolled.
A machine set up with an earlier key gets the CA requested by that update
(`big-secureboot refresh`): at its next boot shim shows the blue screen once
more, and the new GRUB and kernels start once the CA is confirmed there. The
removal of its earlier key is requested once no installed kernel is signed
with it: shim would refuse that kernel, and its modules would not load.

## Replace the signing key

Before it expires (five years), or at once if it leaked:

```bash
# Keep the old certificate: revoking the old key needs it. Its private key
# was deleted after it went to the CI.
mv ~/biglinux-sb/biglinux-secureboot-signing.crt ~/biglinux-sb/old-signing.crt
secureboot/make-keys.sh signing ~/biglinux-sb
```

Commit the new `biglinux-secureboot-signing.crt`, put the new key and
certificate in the `secureboot` environment, and rebuild big-secureboot, the
kernels and every module package together, each with a new pkgrel: a kernel
trusts the modules signed with the key whose certificate it carries, and
big-secureboot's GRUB is signed with the key too.

A leaked signing key stays trusted by shim until its certificate is revoked
(`mokutil --mokx --import`, confirmed on the blue screen of every machine),
and only a new CA, enrolled again by everyone, removes it for good. Revoke it
only once the machines run the GRUB and kernels signed with the new key:
shim refuses whatever the old one signed. Keep the CA's key where no CI and no
network reaches it.
