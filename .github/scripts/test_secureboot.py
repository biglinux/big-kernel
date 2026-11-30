"""Secure Boot: what the PKGBUILDs must keep for it.

The CI signs the kernel image, the out-of-tree modules and the GRUB of
big-secureboot after the build (build-package, secureboot-sign.sh), with a
signing key the BigLinux CA certifies: no PKGBUILD holds or uses the key.
Booted with Secure Boot, linux-big runs locked down, where it loads a module
only when a key it trusts signed it; the signing key's certificate is built
into every kernel so the out-of-tree modules load whatever chain booted it.

Run from the repository root: python3 -m unittest discover -s .github/scripts
"""

import os
import re
import subprocess
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CA = os.path.join(ROOT, "secureboot", "biglinux-secureboot-ca.crt")
SIGNING = os.path.join(ROOT, "secureboot", "biglinux-secureboot-signing.crt")
TRUSTED_KEYS = 'CONFIG_SYSTEM_TRUSTED_KEYS="certs/biglinux-secureboot-signing.pem"'
# The same option as the PKGBUILDs' _required_options array writes it.
REQUIRED = """  CONFIG_SYSTEM_TRUSTED_KEYS='"certs/biglinux-secureboot-signing.pem"'\n"""


def pkgbuilds(pattern):
    for name in sorted(os.listdir(ROOT)):
        path = os.path.join(ROOT, name, "PKGBUILD")
        if re.fullmatch(pattern, name) and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                yield name, f.read()


class TestNoSigningInBuilds(unittest.TestCase):
    def test_no_pkgbuild_signs_while_it_builds(self):
        packages = list(pkgbuilds(r"linux-big.*|big-secureboot"))
        self.assertTrue(packages)
        for name, text in packages:
            with self.subTest(name):
                self.assertNotRegex(text, r"(?m)_sb_|source \.\./secureboot/sign\.sh|BIGCOMMUNITY_SB_KEY|^\s*sbsign ")


class TestKernels(unittest.TestCase):
    def test_every_kernel_trusts_the_signing_key(self):
        kernels = list(pkgbuilds(r"linux-big[0-9]+"))
        self.assertTrue(kernels)
        for name, text in kernels:
            with self.subTest(name):
                self.assertIn(REQUIRED, text, "prepare() must check the option survives")
                self.assertIn('"$startdir/../secureboot/biglinux-secureboot-signing.crt" certs/biglinux-secureboot-signing.pem', text)
                with open(os.path.join(ROOT, name, "config"), encoding="utf-8") as f:
                    self.assertIn(TRUSTED_KEYS + "\n", f.read())


class TestLockdown(unittest.TestCase):
    """Booted with Secure Boot, linux-big locks itself down (integrity), as
    Easy Anti-Cheat requires: only signed modules load."""

    PATCH = "0300-efi-lock-down-the-kernel-in-Secure-Boot-mode.patch"

    def test_every_series_carries_the_patch_and_the_options(self):
        kernels = list(pkgbuilds(r"linux-big[0-9]+"))
        self.assertTrue(kernels)
        for name, text in kernels:
            with self.subTest(name):
                self.assertIn(self.PATCH, text)
                self.assertTrue(os.path.isfile(os.path.join(ROOT, name, self.PATCH)))
                with open(os.path.join(ROOT, name, "config"), encoding="utf-8") as f:
                    config = f.read()
                for option in ("CONFIG_SECURITY_LOCKDOWN_LSM_EARLY=y", "CONFIG_LOCK_DOWN_IN_EFI_SECURE_BOOT=y"):
                    self.assertIn(option + "\n", config)
                    self.assertIn("  " + option + "\n", text, "prepare() must check it survives")


class TestCertificate(unittest.TestCase):
    @unittest.skipUnless(os.path.isfile(CA) and os.path.isfile(SIGNING), "secureboot/make-keys.sh has not been run yet")
    def test_the_ca_issued_the_signing_certificate(self):
        result = subprocess.run(["openssl", "verify", "-CAfile", CA, SIGNING], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class TestPackage(unittest.TestCase):
    """big-secureboot: what the package ships is there and consistent."""

    DIR = os.path.join(ROOT, "big-secureboot")

    def setUp(self):
        with open(os.path.join(self.DIR, "PKGBUILD"), encoding="utf-8") as f:
            self.text = f.read()

    def array(self, name):
        body = re.search(rf"^{name}=\((.*?)\)", self.text, re.M | re.S).group(1)
        return re.findall(r"'([^']*)'|\"([^\"]*)\"|(\S+)", body)

    def test_every_local_source_exists_and_has_a_checksum(self):
        sources = [next(v for v in m if v) for m in self.array("source")]
        sums = [next(v for v in m if v) for m in self.array("sha256sums")]
        self.assertEqual(len(sources), len(sums))
        for source in sources:
            if "://" not in source:
                self.assertTrue(os.path.isfile(os.path.join(self.DIR, source)), source)

    def test_the_install_script_runs_commands_the_tool_has(self):
        with open(os.path.join(self.DIR, "big-secureboot"), encoding="utf-8") as f:
            tool = f.read()
        commands = set(re.findall(r"^  (\w+)\)", tool, re.M))
        options = set(re.findall(r"^      (--[\w-]+)\)", tool, re.M))
        self.assertIn("install=big-secureboot.install", self.text)
        with open(os.path.join(self.DIR, "big-secureboot.install"), encoding="utf-8") as f:
            script = f.read()
        for name in ("post_install", "post_upgrade", "pre_remove"):
            self.assertIn(name + "()", script)
        for command, option in re.findall(r"/usr/bin/big-secureboot (\w+) ?(--[\w-]+)?", script):
            self.assertIn(command, commands)
            if option:
                self.assertIn(option, options)

    def test_the_grub_has_no_serial_command(self):
        modules = re.search(r"^_grub_modules=\((.*?)\)", self.text, re.M | re.S).group(1).split()
        self.assertNotIn("serial", modules, "CVE-2026-97876 went through the serial command")
        for needed in ("btrfs", "luks2", "argon2", "tpm", "gfxmenu", "png"):
            self.assertIn(needed, modules)

    def test_what_easy_anti_cheat_checks_besides_secure_boot(self):
        with open(os.path.join(self.DIR, "90-big-secureboot.cfg"), encoding="utf-8") as f:
            grub = f.read()
        self.assertIn("intel_iommu=on", grub)
        self.assertIn("iommu.passthrough=0", grub)
        self.assertIn('${GRUB_CMDLINE_LINUX_DEFAULT}', grub, "the user's own options must stay")
        with open(os.path.join(self.DIR, "90-big-secureboot.conf"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^kernel\.kexec_load_disabled = 1$")
        for name in ("90-big-secureboot.cfg", "90-big-secureboot.conf"):
            self.assertIn(name, self.text)

# The CLI's functions with a stand-in mokutil that keeps its lists in files:
# what is enrolled, what an import or a delete scheduled.
FAKE_MOKUTIL = r"""
mok() { cat "$STATE/$1" 2>/dev/null; }
fp() { openssl x509 -inform DER -in "$1" -noout -fingerprint -sha1 | sed 's/.*=//'; }
mokutil() {
  case $1 in
    --list-enrolled) sed 's/^/SHA1 Fingerprint: /' "$STATE/enrolled" 2>/dev/null ;;
    --list-new) sed 's/^/SHA1 Fingerprint: /' "$STATE/new" 2>/dev/null ;;
    --list-delete) sed 's/^/SHA1 Fingerprint: /' "$STATE/delete" 2>/dev/null ;;
    --import) cat >/dev/null; fp "$2" >> "$STATE/new" ;;
    --delete) cat >/dev/null; fp "$2" >> "$STATE/delete" ;;
    --revoke-import) : > "$STATE/new" ;;
  esac
}
"""
