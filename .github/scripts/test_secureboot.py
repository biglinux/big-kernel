"""Secure Boot: what the PKGBUILDs must keep for it.

The CI signs the kernel image, the out-of-tree modules and the GRUB of
big-secureboot after the build (build-package, secureboot-sign.sh), with a
signing key the BigLinux CA certifies: no PKGBUILD holds or uses the key.
Booted with Secure Boot, linux-big runs locked down, where it loads a module
only when a key it trusts signed it; the signing key's certificate is built
into every kernel so the out-of-tree modules load whatever chain booted it.

Run from the repository root: python3 -m unittest discover -s .github/scripts
"""

import hashlib
import importlib.util
import json
import os
import re
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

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

    PATCHES = (
        "0300-efi-lock-down-the-kernel-in-Secure-Boot-mode.patch",
        "0301-x86-microcode-amd-keep-the-SHA-check-under-Secure-Boot.patch",
    )

    def test_every_series_carries_the_patches_and_the_options(self):
        kernels = list(pkgbuilds(r"linux-big[0-9]+"))
        self.assertTrue(kernels)
        for name, text in kernels:
            with self.subTest(name):
                for patch in self.PATCHES:
                    self.assertIn(patch, text)
                    self.assertTrue(os.path.isfile(os.path.join(ROOT, name, patch)))
                with open(os.path.join(ROOT, name, "config"), encoding="utf-8") as f:
                    config = f.read()
                for option in ("CONFIG_SECURITY_LOCKDOWN_LSM_EARLY=y", "CONFIG_LOCK_DOWN_IN_EFI_SECURE_BOOT=y"):
                    self.assertIn(option + "\n", config)
                    self.assertIn("  " + option + "\n", text, "prepare() must check it survives")

    def test_the_patches_check_before_the_lsm_hooks_exist(self):
        """Guards: security refusal: a refreshed patch that drops one of these
        hunks still applies, and the kernel takes initrd ACPI tables, acpi_rsdp=
        or unchecked microcode under Secure Boot again."""
        expected = {
            self.PATCHES[0]: {
                "drivers/acpi/tables.c": "lockdown_early_locked_down(LOCKDOWN_ACPI_TABLES)",
                "drivers/acpi/osl.c": "lockdown_early_locked_down(LOCKDOWN_ACPI_TABLES)",
            },
            self.PATCHES[1]: {
                "arch/x86/kernel/cpu/microcode/amd.c": "efi_secureboot_mode_enabled",
            },
        }
        for name, _ in pkgbuilds(r"linux-big[0-9]+"):
            for patch, needed in expected.items():
                with self.subTest(name=name, patch=patch):
                    with open(os.path.join(ROOT, name, patch), encoding="utf-8") as f:
                        parts = re.split(r"^\+\+\+ b/(\S+)\n", f.read(), flags=re.MULTILINE)
                    hunks = dict(zip(parts[1::2], parts[2::2]))
                    for path, call in needed.items():
                        added = [line for line in hunks.get(path, "").splitlines() if line.startswith("+")]
                        self.assertTrue(any(call in line for line in added), f"{path} must add {call}")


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

    def test_easy_anti_cheat_options_only_under_secure_boot(self):
        """Guards: regression: the options Easy Anti-Cheat checks on the kernel
        command line reach the installed kernels' entries, but only when GRUB
        started under Secure Boot (it sets lockdown=y then). The variable's name
        is a contract with the live menu in iso-profiles."""
        # Epic's EAC Linux v2 setup guide, Fedora: the options it adds.
        wanted = {"lockdown=integrity", "sysctl.kernel.kexec_load_disabled=1", "intel_iommu=on", "iommu.passthrough=0"}
        with open(os.path.join(self.DIR, "05_big-secureboot"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^exec /usr/bin/big-secureboot grub-options$")
        script = subprocess.run(
            ["bash", os.path.join(self.DIR, "big-secureboot"), "grub-options"],
            capture_output=True, text=True, check=True,
        ).stdout
        match = re.fullmatch(
            r'if \[ "\$\{lockdown\}" = "y" \]; then\n'
            r'  set big_secureboot_cmdline="([^"]*)"\n'
            r"  export big_secureboot_cmdline\nfi\n",
            script,
        )
        self.assertIsNotNone(match, script)
        self.assertEqual(set(match[1].split()), wanted)
        # Sourced as grub-mkconfig does: the user's options stay, and the
        # variable reaches grub.cfg unexpanded, for GRUB to expand at boot.
        dropin = subprocess.run(
            ["sh", "-c", '. "$1"; printf %s "$GRUB_CMDLINE_LINUX_DEFAULT"', "sh",
             os.path.join(self.DIR, "90-big-secureboot.cfg")],
            env={"PATH": os.environ["PATH"], "GRUB_CMDLINE_LINUX_DEFAULT": "quiet splash"},
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual(dropin, "quiet splash ${big_secureboot_cmdline}")
        # The live GRUB sets the same variable for the live menu's start entries.
        self.assertIn("bash big-secureboot grub-options > live-memdisk/boot.cfg\n  cat >> live-memdisk/boot.cfg <<", self.text)
        self.assertIn('install -Dm755 05_big-secureboot "$pkgdir/etc/grub.d/05_big-secureboot"', self.text)
        self.assertIn('install -Dm644 90-big-secureboot.cfg "$pkgdir/etc/default/grub.d/90-big-secureboot.cfg"', self.text)


class TestStub(unittest.TestCase):
    """The grub.cfg big-secureboot writes next to its GRUB, run against a
    grub-probe that answers as it does on BigLinux's encrypted install."""

    SCRIPT = os.path.join(ROOT, "big-secureboot", "big-secureboot")

    def stub(self, abstraction, themed="no", disks="a4f4eb65-a78a-4988-9660-3fec037d8d1a"):
        with tempfile.TemporaryDirectory() as bin_dir:
            # grub-probe's own output on that install: one module a line.
            answers = {
                "fs_uuid": "ec356ae3-76aa-4bc9-a698-2e97cad8fdf7",
                "abstraction": abstraction,
                "cryptodisk_uuid": disks,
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

    def test_each_disk_gets_the_field_prompt_before_its_unlock(self):
        stub = self.stub("cryptodisk\nluks2", themed="loop")
        uuid = "a4f4eb65-a78a-4988-9660-3fec037d8d1a"
        order = [
            stub.index("set crypt_dir=$cmdpath/crypt"),
            stub.index(f"set crypt_uuid={uuid}"),
            stub.index("source $crypt_dir/unlock.cfg"),
            stub.index(f"cryptomount -u {uuid}"),
            stub.index("background_image"),
        ]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("prompt.cfg", stub)
        self.assertNotIn("crypt_step", stub)

    def test_several_disks_are_numbered_and_each_one_is_unlocked(self):
        """Guards: two identical screens read as a rejected password."""
        stub = self.stub("cryptodisk\nluks2", themed="loop", disks="first\nsecond")
        order = [
            stub.index("set crypt_uuid=first"),
            stub.index("set crypt_step=1/2"),
            stub.index("cryptomount -u first"),
            stub.index("set crypt_uuid=second"),
            stub.index("set crypt_step=2/2"),
            stub.index("cryptomount -u second"),
        ]
        self.assertEqual(order, sorted(order))

    def test_plain_boot_draws_no_prompt(self):
        for themed in ("yes", "loop"):
            self.assertNotIn("$crypt_dir", self.stub("", themed=themed))

    def fits(self, unlock_cfg, image):
        with tempfile.TemporaryDirectory() as tmp:
            if unlock_cfg is not None:
                with open(os.path.join(tmp, "unlock.cfg"), "w") as f:
                    f.write(unlock_cfg)
            with open(os.path.join(tmp, "grubx64.efi"), "wb") as f:
                f.write(image)
            program = f"SHARE={tmp}\neval \"$(sed -n '/^field_prompt_fits() {{/,/^}}/p' {self.SCRIPT})\"\nfield_prompt_fits {tmp}\n"
            return subprocess.run(["bash", "-c", program]).returncode == 0

    def test_the_field_prompt_needs_its_font_in_our_grub(self):
        """Guards: regression: a signed GRUB built before the theme shipped the
        font draws the text in another one, off the field."""
        cfg = 'set gfxterm_font="Terminus Bold 20"\n'
        self.assertTrue(self.fits(cfg, b"\0NAME\0Terminus Bold 20\0"))
        self.assertFalse(self.fits(cfg, b"\0NAME\0Terminus Regular 16\0"))
        self.assertFalse(self.fits(None, b"\0NAME\0Terminus Bold 20\0"))


def load_tpm():
    spec = importlib.util.spec_from_file_location("tpm", os.path.join(ROOT, "big-secureboot", "tpm.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tpm = load_tpm()
UUID = "f370b1c4-7287-4a8e-bc5e-08a912ce9fad"


def sha256(data):
    return hashlib.sha256(data).digest()


def chain(digests):
    value = bytes(32)
    for digest in digests:
        value = sha256(value + digest)
    return value


class TestRetiredKeys(unittest.TestCase):
    """big-secureboot asks to remove a retired MOK only once no installed
    kernel is signed with it: shim would refuse that kernel, and its modules
    would not load."""

    SCRIPT = os.path.join(ROOT, "big-secureboot", "big-secureboot")
    FUNCTIONS = ("has_key", "retired_enrolled", "delete_key", "signed_by", "retired_kernels", "retire_keys")

    def retire(self, kernels, signed_by_old, readable=True, pending=()):
        """Runs retire_keys with stand-ins for mokutil and sbverify, with the
        retired key enrolled and the removals named in pending ("old", "ca")
        already requested; returns what mokutil was asked to do."""
        with tempfile.TemporaryDirectory() as work:
            retired = os.path.join(work, "retired")
            os.mkdir(retired)
            certificates = {"old": os.path.join(retired, "old.der"), "ca": os.path.join(work, "ca.der")}
            fingerprints = {}
            for name, path in certificates.items():
                subprocess.run(
                    ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-subj", f"/CN={name}", "-days", "1",
                     "-keyout", os.path.join(work, f"{name}.key"), "-outform", "DER", "-out", path],
                    capture_output=True, check=True, timeout=60,
                )
                fingerprints[name] = subprocess.run(
                    ["openssl", "x509", "-inform", "DER", "-in", path, "-noout", "-fingerprint", "-sha1"],
                    capture_output=True, text=True, check=True, timeout=30,
                ).stdout.split("=")[1].replace(":", "").strip().lower()
            for version in kernels:
                os.makedirs(os.path.join(work, "modules", version))
                open(os.path.join(work, "modules", version, "vmlinuz"), "wb").close()
            log = os.path.join(work, "mokutil.log")
            requested = "".join(f"echo 'SHA1 Fingerprint: {fingerprints[n]}'; " for n in pending)
            stand_ins = {
                "mokutil": f'case "$1" in\n--list-enrolled) echo "SHA1 Fingerprint: {fingerprints["old"]}" ;;\n'
                f"--list-delete) {requested}: ;;\n"
                f'--delete) cat >/dev/null; echo "delete ${{2##*/}}" >>{log} ;;\n'
                f"--revoke-delete) echo revoke-delete >>{log} ;;\nesac\n",
                "sbverify": f'[ "$1" = --help ] && exit 0\n[ "$1" = --list ] && exit {0 if readable else 1}\n'
                f"exit {0 if signed_by_old else 1}\n",
            }
            for name, body in stand_ins.items():
                with open(os.path.join(work, name), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n" + body)
                os.chmod(os.path.join(work, name), 0o755)
            ranges = "; ".join(f"/^{name}() {{/,/^}}/p" for name in self.FUNCTIONS)
            # Under the script's own options and in a command substitution, as
            # its callers run it: set -e does not reach inside one.
            program = (
                "set -euo pipefail\n"
                'die() { echo "$*" >&2; exit 1; }\nsay() { printf "%s\\n" "$*"; }\n'
                f"eval \"$(sed -n '/^fingerprint()/p; {ranges}' {self.SCRIPT})\"\n"
                f"CERT={certificates['ca']} RETIRED={retired} MODULES={work}/modules PASSWORD=big\n"
                "names=$(retire_keys)\n"
            )
            subprocess.run(
                ["bash", "-c", program], env={**os.environ, "PATH": f"{work}:{os.environ['PATH']}"},
                capture_output=True, text=True, check=True, timeout=60,
            )
            if not os.path.exists(log):
                return []
            with open(log, encoding="utf-8") as f:
                return f.read().split("\n")[:-1]

    def test_kept_while_a_kernel_needs_it(self):
        """Guards: security refusal: a key an installed kernel needs is kept."""
        self.assertEqual(self.retire(["7.2.15-5-big"], signed_by_old=True), [])

    def test_kept_while_a_kernel_is_unreadable(self):
        """Guards: security refusal: a kernel whose signatures cannot be read keeps the key."""
        self.assertEqual(self.retire(["7.2.15-5-big"], signed_by_old=False, readable=False), [])

    def test_removed_once_no_kernel_needs_it(self):
        """Guards: regression: the retired key goes once no kernel needs it."""
        self.assertEqual(self.retire(["7.3.7-5-big"], signed_by_old=False), ["delete old.der"])
        self.assertEqual(self.retire([], signed_by_old=True), ["delete old.der"])

    def test_removal_withdrawn_when_a_kernel_needs_it_again(self):
        """Guards: security refusal: a downgrade withdraws a pending removal,
        but not one disable --remove-key asked for along with the CA's."""
        self.assertEqual(self.retire(["7.2.15-5-big"], signed_by_old=True, pending=["old"]), ["revoke-delete"])
        self.assertEqual(self.retire(["7.2.15-5-big"], signed_by_old=True, pending=["old", "ca"]), [])


class TestBootEntry(unittest.TestCase):
    """big-secureboot goes on without its boot entry only where the fallback
    path starts the system, and leaves no entry the firmware would stop at."""

    SCRIPT = os.path.join(ROOT, "big-secureboot", "big-secureboot")
    FUNCTIONS = ("boot_entries", "delete_entries", "create_boot_entry", "ensure_boot_entry",
                 "fallback_starts_our_chain", "cmd_disable")
    SHIM = "\\EFI\\big-secureboot\\shimx64.efi"
    GRUB = "\\EFI\\BigLinux\\grubx64.efi"
    WINDOWS = "\\EFI\\Microsoft\\Boot\\bootmgfw.efi"
    # The firmware's list, first in BootOrder first, one "number loader" a line:
    # it keeps at most $ROOM entries, and removes none with $KEEPS. As
    # efibootmgr 18, -a finds the last alone.
    EFIBOOTMGR = """#!/usr/bin/env python3
import os, sys
path, args = os.environ["ENTRIES"], sys.argv[1:]
with open(path) as f:
    entries = [line.split() for line in f]
if "--create" in args:
    if len(entries) >= int(os.environ["ROOM"]):
        sys.exit(5)
    number = next(n for n in (f"{i:04X}" for i in range(99)) if n not in [e[0] for e in entries])
    entries.insert(0, [number, args[args.index("--loader") + 1]])
elif "-B" in args:
    if os.environ["KEEPS"]:
        sys.exit(5)
    entries = [e for e in entries if e[0] != args[args.index("-b") + 1]]
elif "-a" in args:
    sys.exit(16 if args[args.index("-b") + 1] != max(e[0] for e in entries) else 0)
elif "-o" in args:
    entries.sort(key=lambda e: args[args.index("-o") + 1].split(",").index(e[0]))
else:
    print("BootOrder: " + ",".join(e[0] for e in entries))
    for number, loader in sorted(entries):
        print(f"Boot{number}* label\\tHD(1,GPT,0a-1b,0x800,0x1000)/{loader}")
with open(path, "w") as f:
    f.writelines(" ".join(e) + "\\n" for e in entries)
"""

    def run_function(self, function, entries, room, secure_boot=True, enrolled=True, ours=True, fbx64=False, signed=False,
                     loaders=True, keeps=False):
        """Runs FUNCTION with stand-ins for the firmware; returns its exit
        status and the loaders left in BootOrder."""
        with tempfile.TemporaryDirectory() as work:
            for path in ("esp/EFI/BOOT", "esp/EFI/BigLinux", "sys/class/block/disk1", "sys/firmware/efi"):
                os.makedirs(os.path.join(work, path))
            files = {"esp/EFI/BigLinux/grubx64.efi": "", "sys/class/block/disk1/partition": "1\n",
                     "entries": "".join(f"{i:04X} {loader}\n" for i, loader in enumerate(entries))}
            if fbx64:
                files["esp/EFI/BOOT/fbx64.efi"] = ""
            if loaders:
                os.mkdir(os.path.join(work, "esp/EFI/big-secureboot"))
                files["esp/EFI/big-secureboot/shimx64.efi"] = ""
            stand_ins = {
                "efibootmgr": self.EFIBOOTMGR,
                "findmnt": "#!/bin/sh\necho /dev/disk1\n",
                "lsblk": '#!/bin/sh\ncase "$2" in PKNAME) echo disk ;; PARTUUID) echo 0A-1B ;; esac\n',
                "mokutil": f"#!/bin/sh\necho SecureBoot {'enabled' if secure_boot else 'disabled'}\n",
                "sbverify": f"#!/bin/sh\necho {'signature 1' if signed else 'No signature table present'}\n",
            }
            for name, body in {**files, **stand_ins}.items():
                with open(os.path.join(work, name), "w", encoding="utf-8") as f:
                    f.write(body)
                if name in stand_ins:
                    os.chmod(os.path.join(work, name), 0o755)
            ranges = "/^enabled()/p; " + "; ".join(f"/^{name}() {{/,/^}}/p" for name in self.FUNCTIONS)
            text = subprocess.run(
                ["sed", "-n", ranges, self.SCRIPT], capture_output=True, text=True, check=True, timeout=30,
            ).stdout.replace("/sys/", f"{work}/sys/")
            program = (
                "set -euo pipefail\n"
                'die() { echo "$*" >&2; exit 1; }\nsay() { :; }\nneed_root() { :; }\ntake_lock() { :; }\n'
                f"find_esp() {{ echo {work}/esp; }}\ndistributor() {{ echo BigLinux; }}\n"
                "retired_enrolled() { :; }\nplace() { :; }\n"
                f"key_enrolled() {{ {'true' if enrolled else 'false'}; }}\n"
                f"fallback_holds_our_chain() {{ {'true' if ours else 'false'}; }}\n"
                f"LOADER='{self.SHIM}' LABEL=ours ESP_DIR=EFI/big-secureboot FALLBACK_DIR=EFI/BOOT\n"
                f"RECORD={work}/record TPM_RECORD={work}/tpm CERT=ca\n{text}\n{function}\n"
            )
            result = subprocess.run(
                ["bash", "-c", program], capture_output=True, text=True, check=False, timeout=60,
                env={**os.environ, "PATH": f"{work}:{os.environ['PATH']}", "ENTRIES": f"{work}/entries", "ROOM": str(room),
                     "KEEPS": "1" if keeps else ""},
            )
            with open(os.path.join(work, "entries"), encoding="utf-8") as f:
                return result.returncode, [line.split()[1] for line in f]

    def test_entry_created_first(self):
        self.assertEqual(self.run_function("ensure_boot_entry", [self.GRUB], room=9), (0, [self.SHIM, self.GRUB]))
        self.assertEqual(
            self.run_function("ensure_boot_entry", [self.WINDOWS, self.SHIM, self.GRUB], room=9),
            (0, [self.SHIM, self.WINDOWS, self.GRUB]),
        )

    def test_duplicate_first_in_order_stays(self):
        """Guards: recovery: the entry that started the system was removed, and
        the firmware could refuse to put the kept one in its place."""
        first = self.SHIM.upper()
        self.assertEqual(
            self.run_function("efibootmgr -o 0001,0000; ensure_boot_entry", [self.SHIM, first], room=9), (0, [first]))

    def test_unsigned_grub_gives_its_place(self):
        """Guards: regression: under Secure Boot the firmware stopped at the
        entry of a GRUB it refuses, ahead of the fallback path."""
        self.assertEqual(self.run_function("ensure_boot_entry", [self.GRUB], room=1), (0, [self.SHIM]))
        self.assertEqual(self.run_function("ensure_boot_entry", [self.GRUB, self.WINDOWS], room=0), (0, [self.WINDOWS]))

    def test_startable_grub_keeps_its_entry(self):
        for case in ({"secure_boot": False}, {"signed": True}):
            with self.subTest(case):
                self.assertEqual(self.run_function("ensure_boot_entry", [self.GRUB], room=1, **case), (0, [self.GRUB]))

    def test_stops_where_the_fallback_would_not_start(self):
        """Guards: security refusal: a setup that may not start is not reported as done."""
        for case in ({"enrolled": False}, {"ours": False}, {"fbx64": True}, {"keeps": True}):
            with self.subTest(case):
                self.assertEqual(self.run_function("ensure_boot_entry", [self.GRUB], room=1, **case), (1, [self.GRUB]))

    def test_refused_entry_leaves_the_existing_one(self):
        """Guards: recovery: undoing a refused entry took the one that starts the system."""
        self.assertEqual(self.run_function('create_boot_entry esp "$LOADER" ours', [self.SHIM], room=1), (1, [self.SHIM]))

    def test_disable_leaves_grub_an_entry(self):
        """Guards: regression: beside Windows, disabling left no entry for BigLinux."""
        self.assertEqual(
            self.run_function("cmd_disable", [self.SHIM, self.WINDOWS], room=2), (0, [self.GRUB, self.WINDOWS]))
        self.assertEqual(
            self.run_function("cmd_disable", [self.SHIM, self.WINDOWS, self.GRUB], room=9), (0, [self.WINDOWS, self.GRUB]))
        # Ours was refused after GRUB's gave its place.
        self.assertEqual(self.run_function("cmd_disable", [self.WINDOWS], room=2), (0, [self.GRUB, self.WINDOWS]))

    def test_disable_finishes_when_grub_is_refused(self):
        """Guards: recovery: the advice for a refused entry never stops disable,
        also where the ESP is on no partition of a disk."""
        for case in ("", "lsblk() { [[ $2 == PARTUUID ]] && echo 0A-1B; }; ", "findmnt() { return 1; }; "):
            with self.subTest(case):
                self.assertEqual(self.run_function(case + "cmd_disable", [self.WINDOWS], room=1), (0, [self.WINDOWS]))

    def test_unreadable_entries_stay(self):
        """Guards: recovery: a list that could not be read counted as an empty one."""
        unreadable = "efibootmgr() { [[ $1 != -v ]] && command efibootmgr \"$@\"; }; "
        for secure_boot in (True, False):
            with self.subTest(secure_boot=secure_boot):
                self.assertEqual(
                    self.run_function(unreadable + "ensure_boot_entry", [self.GRUB], room=9, secure_boot=secure_boot),
                    (1, [self.GRUB]))
        self.assertEqual(self.run_function(unreadable + "cmd_disable", [self.SHIM], room=9), (0, [self.SHIM]))

    def test_interrupted_disable_starts_over(self):
        """Guards: recovery: a second disable left GRUB without an entry."""
        interrupted = "(create_boot_entry() { exit 9; }; cmd_disable) || cmd_disable"
        self.assertEqual(self.run_function(interrupted, [self.SHIM, self.WINDOWS], room=2), (0, [self.GRUB, self.WINDOWS]))

    def test_disable_never_enabled_adds_nothing(self):
        """Guards: regression: removing the package changed what a computer
        that never used it started."""
        self.assertEqual(self.run_function("cmd_disable", [self.WINDOWS], room=2, loaders=False), (0, [self.WINDOWS]))


class TestBootCfg(unittest.TestCase):
    """The boot.cfg built into big-secureboot's GRUB."""

    def setUp(self):
        with open(os.path.join(ROOT, "big-secureboot", "boot.cfg"), encoding="utf-8") as f:
            self.lines = [line.strip() for line in f if line.strip() and not line.lstrip().startswith("#")]

    def test_measured_commands_are_the_predicted_ones(self):
        """Guards: regression: PCR 8 is predicted from tpm.PCR8_COMMANDS; a
        boot.cfg that runs other commands up to the unlock never gets the key."""
        key = f"/EFI/big-secureboot/tpm/{UUID}.key"
        ran = []
        for line in self.lines:
            if line.startswith(("for ", "fi", "done", "else")):
                continue
            command = line.removeprefix("if ").removesuffix("; then")
            command = command.replace('"$key"', key).replace('"$uuid"', UUID).replace("'", "")
            ran.append(command)
            if command.startswith("cryptomount ") and "-P tpm2" in command:
                break
        # PCR8_COMMANDS holds the strings GRUB measured on a test VM
        # (tpm2_eventlog, PCR 8).
        self.assertEqual(ran, [c.format(uuid=UUID) for c in tpm.PCR8_COMMANDS])

    def test_open_disk_never_reaches_the_esp_config(self):
        """Guards: security refusal: once the TPM opened the disk, no file of
        the ESP runs; what returns from the menu restarts the machine."""
        start = next(i for i, line in enumerate(self.lines) if line.startswith("if cryptomount") and "-P tpm2" in line)
        end = self.lines.index("fi", start)
        opened = self.lines[start + 1 : end]
        self.assertTrue(opened[-3].startswith("normal "), opened)
        self.assertEqual(opened[-2:], ["reboot", "halt"])
        self.assertFalse(any("$cmdpath" in line or "configfile" in line for line in opened))


def event_log(events, algorithms=((0x0004, 20), (0x000B, 32))):
    """A crypto-agile TCG event log (TCG PC Client Platform Firmware Profile,
    section 10): the Spec ID event in the SHA-1 format, then one event a tuple
    (pcr, type, sha256 digest)."""
    spec = b"Spec ID Event03\0" + struct.pack("<IBBBBI", 0, 0, 2, 0, 2, len(algorithms))
    spec += b"".join(struct.pack("<HH", alg, size) for alg, size in algorithms) + b"\0"
    data = struct.pack("<II20sI", 0, tpm.EV_NO_ACTION, bytes(20), len(spec)) + spec
    for pcr, kind, digest in events:
        digests = b"".join(
            struct.pack("<H", alg) + (digest if alg == 0x000B else bytes(size)) for alg, size in algorithms
        )
        data += struct.pack("<III", pcr, kind, len(algorithms)) + digests + struct.pack("<I", 3) + b"abc"
    return data


class TestTpm(unittest.TestCase):
    """tpm.py: what it reads and what it predicts for the TPM."""

    APP = 0x80000003
    SEPARATOR = 0x4
    AUTHORITY = 0x800000E0
    IPL = 0xD

    def h(self, n):
        return sha256(bytes([n]))

    def boot(self, shim, grub):
        """A boot through a vendor boot manager, shim and GRUB, then the kernel."""
        return [
            (4, 0x80000007, self.h(1)),  # EV_EFI_ACTION
            (7, self.AUTHORITY, self.h(2)),
            (4, self.SEPARATOR, self.h(3)),
            (4, self.APP, self.h(4)),  # a vendor boot manager
            (4, self.APP, shim),
            (7, self.AUTHORITY, self.h(5)),  # the CA that verified GRUB
            (4, self.APP, grub),
            *((8, self.IPL, sha256(c.format(uuid=UUID).encode())) for c in tpm.PCR8_COMMANDS),
            (4, self.APP, self.h(6)),  # the kernel, after the unlock
            (8, self.IPL, self.h(7)),
        ]

    def live(self, events):
        return b"".join(chain(d for p, _, d in events if p == pcr) for pcr in (4, 7, 8))

    def test_event_log_round_trip(self):
        events = self.boot(self.h(10), self.h(11))
        self.assertEqual(tpm.read_event_log(event_log(events)), events)

    def test_event_log_refusals(self):
        """Guards: security refusal: a log without SHA-256 or cut short gives no prediction."""
        sha1_only = event_log([(4, self.APP, self.h(1))], algorithms=((0x0004, 20),))
        whole = event_log(self.boot(self.h(10), self.h(11)))
        for data in (sha1_only, whole[:-2], whole + bytes(5), whole[:20]):
            with self.assertRaises(tpm.Refused):
                tpm.read_event_log(data)

    def test_prediction_for_the_installed_chain(self):
        """PCR 4 keeps the firmware's events and takes the new shim and GRUB;
        PCR 7 is this boot's up to GRUB; PCR 8 is boot.cfg's commands."""
        shim, old_grub, new_grub = self.h(10), self.h(11), self.h(12)
        events = self.boot(shim, old_grub)
        values = tpm.prediction(events, self.live(events), shim, new_grub, UUID, require_grub=False)
        commands = [
            "search --no-floppy --set=root --file /EFI/big-secureboot/grubx64.efi",
            "set cryptodisk_passphrase_tries=0",
            rf"regexp --set=1:uuid /([0-9a-f-]+)\.key$ /EFI/big-secureboot/tpm/{UUID}.key",
            f"tpm2_key_protector_init -s 0x81000001 -p 4,7,8 -b sha256 -k /EFI/big-secureboot/tpm/{UUID}.key",
            f"cryptomount -u {UUID} -P tpm2",
        ]
        expected = (
            chain([self.h(1), self.h(3), self.h(4), shim, new_grub])
            + chain([self.h(2), self.h(5)])
            + chain(sha256(c.encode()) for c in commands)
        )
        self.assertEqual(values, expected)

    def test_prediction_refusals(self):
        """Guards: security refusal: a boot that did not run the installed
        chain, or whose log does not match the TPM, is never sealed to."""
        shim, grub = self.h(10), self.h(11)
        events = self.boot(shim, grub)
        live = self.live(events)
        cases = {
            "another shim": (events, live, self.h(20), grub, False),
            "another GRUB": (events, live, shim, self.h(21), True),
            "log not the TPM's": (events, bytes(96), shim, grub, False),
            "no GRUB measurements": ([e for e in events if e[0] != 8], self.live([e for e in events if e[0] != 8]), shim, grub, False),
        }
        for name, (log, values, installed_shim, installed_grub, require_grub) in cases.items():
            with self.subTest(name), self.assertRaises(tpm.Refused):
                tpm.prediction(log, values, installed_shim, installed_grub, UUID, require_grub)
        tpm.prediction(events, live, shim, grub, UUID, require_grub=True)

    def test_damaged_sealed_key_does_not_load(self):
        """A key file cut short on the ESP reads as one to seal again."""
        for blob in (b"", b"\x00", b"\x00\x10" + bytes(8)):
            self.assertFalse(tpm.blob_loads(blob))

    def test_secure_boot_state(self):
        """Guards: security refusal: shim's validation off counts as Secure Boot off."""
        self.assertTrue(tpm.secure_boot_on("SecureBoot enabled\n"))
        self.assertFalse(tpm.secure_boot_on("SecureBoot disabled\n"))
        self.assertFalse(tpm.secure_boot_on("SecureBoot enabled\nSecureBoot validation is disabled in shim\n"))
        self.assertFalse(tpm.secure_boot_on(""))

    def test_layouts(self):
        """Guards: regression: only the layouts boot.cfg opens are accepted."""
        luks = ["cryptodisk", "luks2", "gcry_rijndael", "gcry_rijndael", "gcry_sha256"]
        self.assertEqual(tpm.check_layout(luks, [UUID.upper()], "/@/boot/grub"), UUID)
        self.assertEqual(tpm.check_layout(luks, [UUID], "/boot/grub"), UUID)
        self.assertEqual(tpm.check_layout(luks, [UUID], "/@/boot/grub", at_beside=True), UUID)
        with self.assertRaises(tpm.Refused, msg="an @ beside a top-level /boot/grub"):
            tpm.check_layout(luks, [UUID], "/boot/grub", at_beside=True)
        with self.assertRaises(tpm.Refused, msg="a subvolume or mount named boot"):
            tpm.check_layout(luks, [UUID], "/boot/grub", root_top=False)
        refused = {
            "not encrypted": ([], [], "/@/boot/grub"),
            "LUKS1": (["cryptodisk", "luks", "gcry_rijndael", "gcry_sha256"], [UUID], "/boot/grub"),
            "LVM on LUKS": (luks + ["lvm"], [UUID], "/boot/grub"),
            "RAID": (luks + ["mdraid1x"], [UUID], "/boot/grub"),
            "two LUKS volumes": (luks, [UUID, UUID.replace("f", "e")], "/boot/grub"),
            "separate /boot": (luks, [UUID], "/grub"),
            "other subvolume": (luks, [UUID], "/@root/boot/grub"),
        }
        for name, args in refused.items():
            with self.subTest(name), self.assertRaises(tpm.Refused):
                tpm.check_layout(*args)

    def test_layout_reads_grub(self):
        """Guards: regression: layout() reads grub-mkrelpath as GRUB 2.16 prints it."""
        luks = "cryptodisk\nluks2\ngcry_rijndael\ngcry_sha256\n"
        # (grub-mkrelpath of /, of /boot/grub, / and /boot/grub on one device, /@ exists)
        cases = {
            "ext4 or btrfs top at /": ("", "/boot/grub", True, False, UUID),
            "btrfs @ at /": ("/@", "/@/boot/grub", True, True, UUID),
            "@ beside a top-level /boot/grub": ("", "/boot/grub", True, True, None),
            "boot subvolume beside @": ("/@", "/boot/grub", False, False, None),
            "/boot mounted apart": ("", "/boot/grub", False, False, None),
        }
        for name, (root, grub, same_device, at, expected) in cases.items():
            outputs = {
                ("grub-probe", "--target=abstraction", "/boot/grub"): luks,
                ("grub-probe", "--target=cryptodisk_uuid", "/boot/grub"): UUID + "\n",
                ("grub-mkrelpath", "/"): root + "\n",
                ("grub-mkrelpath", "/boot/grub"): grub + "\n",
            }

            def run(*argv, check=True, outputs=outputs):
                return subprocess.CompletedProcess(argv, 0, outputs[argv].encode(), b"")

            def stat(path, same_device=same_device):
                return os.stat_result((0, 0, 1 if same_device or path == "/" else 2, 0, 0, 0, 0, 0, 0, 0))

            with (
                self.subTest(name),
                mock.patch.object(tpm, "run", run),
                mock.patch.object(tpm.os, "stat", stat),
                mock.patch.object(tpm.os.path, "lexists", lambda path, at=at: path == "/@" and at),
            ):
                if expected:
                    self.assertEqual(tpm.layout(), expected)
                else:
                    self.assertRaises(tpm.Refused, tpm.layout)

    @unittest.skipUnless(
        os.path.exists("/usr/lib/systemd/systemd-pcrlock") and os.path.exists("/usr/lib/systemd/boot/efi/systemd-bootx64.efi"),
        "needs systemd-pcrlock and systemd-boot as the Authenticode oracle",
    )
    def test_authenticode_matches_systemd(self):
        image = "/usr/lib/systemd/boot/efi/systemd-bootx64.efi"
        out = subprocess.run(
            ["/usr/lib/systemd/systemd-pcrlock", "lock-pe", "--pcr=4", image],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout
        digests = [d["digest"] for r in json.loads(out)["records"] for d in r["digests"] if d["hashAlg"] == "sha256"]
        self.assertEqual(tpm.authenticode(image).hex(), digests[0])


if __name__ == "__main__":
    unittest.main()
