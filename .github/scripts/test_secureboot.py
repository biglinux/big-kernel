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
        for needed in ("btrfs", "luks2", "argon2", "tpm", "tpm2_key_protector", "tss2", "gfxmenu", "png"):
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



class TestStub(unittest.TestCase):
    """The grub.cfg big-secureboot writes next to its GRUB, run against a
    grub-probe that answers as it does on BigLinux's encrypted install."""

    SCRIPT = os.path.join(ROOT, "big-secureboot", "big-secureboot")

    def stub(self, abstraction, themed="no"):
        import tempfile

        with tempfile.TemporaryDirectory() as bin_dir:
            # grub-probe's own output on that install: one module a line.
            answers = {
                "fs_uuid": "ec356ae3-76aa-4bc9-a698-2e97cad8fdf7",
                "abstraction": abstraction,
                "cryptodisk_uuid": "a4f4eb65-a78a-4988-9660-3fec037d8d1a",
            }
            cases = "".join(
                f'  --target={target}) printf "%b\\n" {answer!r} ;;\n'
                for target, answer in answers.items()
            )
            with open(os.path.join(bin_dir, "grub-probe"), "w") as f:
                f.write(f'#!/bin/sh\ncase "$1" in\n{cases}esac\n')
            with open(os.path.join(bin_dir, "grub-mkrelpath"), "w") as f:
                f.write("#!/bin/sh\necho /@/boot/grub\n")
            for name in ("grub-probe", "grub-mkrelpath"):
                os.chmod(os.path.join(bin_dir, name), 0o755)
            program = (
                'die() { echo "$*" >&2; exit 1; }\n'
                f"eval \"$(sed -n '/^stub() {{/,/^}}/p' {self.SCRIPT})\"\n"
                f"stub {themed}\n"
            )
            return subprocess.run(
                ["bash", "-c", program],
                env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
                capture_output=True,
                text=True,
                check=True,
            ).stdout

    def test_encrypted_boot_is_unlocked_first(self):
        stub = self.stub("cryptodisk\nluks2\ngcry_rijndael\ngcry_sha256")
        unlock = stub.index("cryptomount -u a4f4eb65-a78a-4988-9660-3fec037d8d1a")
        self.assertLess(unlock, stub.index("search --no-floppy --fs-uuid"))

    def test_plain_boot_unlocks_nothing(self):
        self.assertNotIn("cryptomount", self.stub(""))

    def test_themed_prompt_is_drawn_around_the_unlock(self):
        stub = self.stub("cryptodisk\nluks2", themed="yes")
        draw = stub.index("source $crypt_dir/prompt.cfg")
        unlock = stub.index("cryptomount -u")
        self.assertLess(stub.index("set crypt_dir=$cmdpath/crypt"), draw)
        self.assertLess(draw, unlock)
        self.assertLess(unlock, stub.index("background_image"))

    def test_plain_boot_draws_no_prompt(self):
        self.assertNotIn("prompt.cfg", self.stub("", themed="yes"))


class TestBootCfg(unittest.TestCase):
    """The boot.cfg built into big-secureboot's GRUB."""

    def test_open_disk_never_reaches_the_esp_config(self):
        """Guards: security refusal: Esc from the menu of a disk the TPM opened
        must not go on to the ESP's grub.cfg, which nothing measured."""
        with open(os.path.join(ROOT, "big-secureboot", "PKGBUILD"), encoding="utf-8") as f:
            text = f.read()
        cfg = re.search(r"cat > memdisk/boot\.cfg <<'CFG'\n(.*?)\nCFG\n", text, re.S).group(1)
        opened = re.search(r'\n(\s*)if cryptomount -u "\$uuid" -P tpm2; then\n(.*?)\n\1fi\n', cfg, re.S)
        self.assertIsNotNone(opened, "the TPM unlock is not tested before the menu is loaded")
        self.assertEqual(opened.group(2).rstrip().splitlines()[-1].strip(), "reboot")


class TestTpmPredict(unittest.TestCase):
    """big-secureboot's PCR prediction from the TPM event log."""

    SCRIPT = os.path.join(ROOT, "big-secureboot", "big-secureboot")

    @classmethod
    def setUpClass(cls):
        with open(cls.SCRIPT, encoding="utf-8") as f:
            text = f.read()
        cls.program = re.search(r"python3 -I -c '\n(.*?)\n' \"\$dir/tpm/\"", text, re.S).group(1)

    @staticmethod
    def event(num, pcr, kind, digest, command=None):
        text = f"""- EventNum: {num}
  PCRIndex: {pcr}
  EventType: {kind}
  DigestCount: 1
  Digests:
  - AlgorithmId: sha256
    Digest: "{digest}"
"""
        if command:
            text += f'  Event:\n    String: "grub_cmd: {command}\\0"\n'
        return text

    def predict(self, log):
        import hashlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "pcrs.bin")
            done = subprocess.run(
                ["python3", "-I", "-c", self.program, "/EFI/big-secureboot/tpm/", out],
                input="---\nevents:\n" + log, text=True, check=False, timeout=10,
            )
            if done.returncode:
                return None
            with open(out, "rb") as f:
                return f.read()

    def test_every_measurement_before_the_unlock(self):
        """Firmware apps before shim count in PCR 4; kernels loaded after the unlock do not."""
        import hashlib

        def h(n):
            return hashlib.sha256(bytes([n])).hexdigest()

        events = [
            (4, "EV_EFI_BOOT_SERVICES_APPLICATION", h(1)),  # a vendor boot manager
            (7, "EV_EFI_VARIABLE_AUTHORITY", h(2)),
            (4, "EV_EFI_BOOT_SERVICES_APPLICATION", h(3)),  # shim
            (4, "EV_EFI_BOOT_SERVICES_APPLICATION", h(4)),  # GRUB
            (8, "EV_IPL", h(5), "tpm2_key_protector_init -T (hd0,gpt1)/EFI/big-secureboot/tpm/x.key"),
            (8, "EV_IPL", h(6), "cryptomount -u x -P tpm2"),
            (4, "EV_EFI_BOOT_SERVICES_APPLICATION", h(7)),  # the kernel, after the unlock
        ]
        log = "".join(self.event(i, *e) for i, e in enumerate(events))
        pcr = {4: bytes(32), 7: bytes(32), 8: bytes(32)}
        for index, _, digest, *_ in events[:6]:
            pcr[index] = hashlib.sha256(pcr[index] + bytes.fromhex(digest)).digest()
        self.assertEqual(self.predict(log), pcr[4] + pcr[7] + pcr[8])

    def test_boot_without_our_unlock(self):
        """A boot that never ran our key protector gives no prediction."""
        log = self.event(0, 8, "EV_IPL", "00" * 32, "cryptomount -u x")
        self.assertIsNone(self.predict(log))


if __name__ == "__main__":
    unittest.main()
