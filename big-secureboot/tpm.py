"""big-secureboot tpm: unlock the encrypted disk with the TPM.

A random key in its own LUKS slot opens the disk; the TPM keeps it sealed to
PCR 4 (shim and GRUB), 7 (the Secure Boot state and the keys that verified
them) and 8 (every GRUB command up to the unlock), and GRUB's boot.cfg
(boot.cfg in this package) asks the TPM for it before the menu. The passphrase
stays, for recovery.

The values are predicted, never copied from a boot that merely happened: PCR 4
from the firmware's events of this boot followed by the Authenticode digests
of the shim and GRUB pacman installed, PCR 7 from this boot, which must have
run those same files, and PCR 8 from the commands of boot.cfg. So the key goes
only to the boot chain the package installed, and a boot that ran anything
else leaves the sealed key as it is (state "recovery-required", shown by
"big-secureboot status").

Run by the big-secureboot script, as root, which holds its lock:

    tpm.py enable|disable|reseal|predict ESP
"""

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SHARE = Path("/usr/share/big-secureboot")
STATE = Path("/etc/big-secureboot")
KEY = STATE / "tpm.key"
RECORD = STATE / "tpm.conf"
EVENT_LOG = Path("/sys/kernel/security/tpm0/binary_bios_measurements")
UNIT = "big-secureboot-tpm.service"
SRK = "0x81000001"
PCRS = (4, 7, 8)
PCR_SELECTION = "sha256:4,7,8"
ESP_DIR = "EFI/big-secureboot"
# The storage key GRUB's key protector expects at the handle: ECC P-256,
# with no authorization and no dictionary-attack protection to lock it out.
SRK_TEMPLATE = (
    "-G",
    "ecc256:aes128cfb",
    "-a",
    "fixedtpm|fixedparent|sensitivedataorigin|userwithauth|noda|restricted|decrypt",
)
# The GRUB directories boot.cfg loads the menu from once the TPM opened the
# disk, on the LUKS volume itself: a btrfs root with its @ subvolume, or not.
GRUB_DIRS = ("/@/boot/grub", "/boot/grub")

# What boot.cfg runs up to the unlock, as GRUB measures each command into
# PCR 8: the text after expansion, one SHA-256 an event. Nothing runs before
# it: GRUB measures no command of its built-in config.
PCR8_COMMANDS = (
    "search --no-floppy --set=root --file /EFI/big-secureboot/grubx64.efi",
    "set cryptodisk_passphrase_tries=0",
    r"regexp --set=1:uuid /([0-9a-f-]+)\.key$ /EFI/big-secureboot/tpm/{uuid}.key",
    "tpm2_key_protector_init -s 0x81000001 -p 4,7,8 -b sha256 -k /EFI/big-secureboot/tpm/{uuid}.key",
    "cryptomount -u {uuid} -P tpm2",
)

EV_NO_ACTION = 0x3
EV_EFI_BOOT_SERVICES_APPLICATION = 0x80000003
TPM_ALG_SHA256 = 0x000B


class Refused(Exception):
    """A reason the TPM key cannot be sealed now, said to the user as is."""


# The kernel's resource manager, never tpm2-abrmd over D-Bus: the boot unit
# has no bus.
TPM_ENV = {**os.environ, "TPM2TOOLS_TCTI": "device:/dev/tpmrm0"}


def run(*argv, check=True, timeout=30):
    try:
        return subprocess.run(argv, capture_output=True, check=check, timeout=timeout, env=TPM_ENV)
    except FileNotFoundError:
        raise Refused(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise Refused(f"{argv[0]} did not answer within {timeout} seconds") from None


def read_event_log(data):
    """The events of a crypto-agile TCG event log, as (pcr, type, sha256)."""
    try:
        return parse_event_log(data)
    except struct.error:
        raise Refused("the TPM event log is truncated") from None


def parse_event_log(data):
    # The first event is in the SHA-1 format and holds the Spec ID event,
    # which gives each algorithm's digest size.
    _, _, _, size = struct.unpack_from("<II20sI", data, 0)
    spec = data[32 : 32 + size]
    if not spec.startswith(b"Spec ID Event03\0"):
        raise Refused("the TPM event log is not in the crypto-agile format")
    (count,) = struct.unpack_from("<I", spec, 24)
    sizes = dict(struct.unpack_from("<HH", spec, 28 + 4 * i) for i in range(count))
    if TPM_ALG_SHA256 not in sizes:
        raise Refused("the TPM event log has no SHA-256 digests")
    events = []
    offset = 32 + size
    while offset < len(data):
        pcr, kind, count = struct.unpack_from("<III", data, offset)
        offset += 12
        digest = None
        for _ in range(count):
            (alg,) = struct.unpack_from("<H", data, offset)
            if alg not in sizes:
                raise Refused(f"the TPM event log uses an unknown algorithm {alg:#x}")
            if alg == TPM_ALG_SHA256:
                digest = data[offset + 2 : offset + 2 + sizes[alg]]
            offset += 2 + sizes[alg]
        (size,) = struct.unpack_from("<I", data, offset)
        offset += 4 + size
        if offset > len(data) or digest is None:
            raise Refused("the TPM event log is truncated")
        events.append((pcr, kind, digest))
    return events


def extend(digests):
    value = bytes(32)
    for digest in digests:
        value = hashlib.sha256(value + digest).digest()
    return value


def replay(events, pcr):
    return extend(d for p, kind, d in events if p == pcr and kind != EV_NO_ACTION)


def authenticode(path):
    """The SHA-256 Authenticode digest of a PE image, which the firmware and
    shim extend into PCR 4 when they start it."""
    data = Path(path).read_bytes()
    (pe,) = struct.unpack_from("<I", data, 0x3C)
    sections, optional_size = struct.unpack_from("<H12xH", data, pe + 6)
    optional = pe + 24
    (magic,) = struct.unpack_from("<H", data, optional)
    directories = optional + (112 if magic == 0x20B else 96)
    checksum = optional + 64
    certificate_entry = directories + 4 * 8
    (headers_size,) = struct.unpack_from("<I", data, optional + 60)
    _, certificate_size = struct.unpack_from("<II", data, certificate_entry)
    digest = hashlib.sha256()
    digest.update(data[:checksum])
    digest.update(data[checksum + 4 : certificate_entry])
    digest.update(data[certificate_entry + 8 : headers_size])
    hashed = headers_size
    table = optional + optional_size
    # Each section header: name, virtual size and address, then the size and
    # file offset of its data; the data is hashed in file order.
    raw = (struct.unpack_from("<16xII", data, table + 40 * i) for i in range(sections))
    for offset, size in sorted((offset, size) for size, offset in raw):
        if size:
            digest.update(data[offset : offset + size])
            hashed += size
    rest = len(data) - certificate_size - hashed
    if rest > 0:
        digest.update(data[hashed : hashed + rest])
    return digest.digest()


def pcr8(uuid):
    return extend(hashlib.sha256(c.format(uuid=uuid).encode()).digest() for c in PCR8_COMMANDS)


def secure_boot_on(sb_state):
    """Whether mokutil --sb-state says Secure Boot verifies the boot chain.
    shim adds a line when its own validation is turned off (mokutil
    --disable-validation), which also lets any loader through."""
    return "SecureBoot enabled" in sb_state and "validation is disabled" not in sb_state


def live_pcrs():
    with tempfile.TemporaryDirectory() as work:
        out = Path(work, "pcrs")
        read = run("tpm2_pcrread", PCR_SELECTION, "-o", str(out), check=False)
        values = out.read_bytes() if read.returncode == 0 else b""
    if len(values) != 32 * len(PCRS):
        raise Refused("the TPM has no SHA-256 bank for PCR 4, 7 and 8")
    return values


def prediction(events, live, shim, grub, uuid, require_grub):
    """PCR 4, 7 and 8 as they will be when the shim and GRUB of digests shim
    and grub run boot.cfg up to the unlock, from the events of this boot and
    the live PCR values. Refuses when this boot did not run that shim (and
    that GRUB, when require_grub): its PCR 7 would then say nothing of theirs."""
    if live != b"".join(replay(events, pcr) for pcr in PCRS):
        raise Refused("the TPM event log does not match the TPM's PCRs")
    # GRUB's first command ends what the firmware and shim measured; the
    # kernel and what GRUB loads come after it.
    cut = next((i for i, (pcr, _, _) in enumerate(events) if pcr == 8), None)
    if cut is None:
        raise Refused("this boot did not go through GRUB with measurements (PCR 8 is empty)")
    before = events[:cut]
    apps = [i for i, (pcr, kind, _) in enumerate(before) if pcr == 4 and kind == EV_EFI_BOOT_SERVICES_APPLICATION]
    if len(apps) < 2 or before[apps[-2]][2] != shim:
        raise Refused("this boot did not start through the installed shim; start once through BigLinux Secure Boot")
    if require_grub and before[apps[-1]][2] != grub:
        raise Refused("this boot did not run the installed GRUB; run sudo big-secureboot refresh, and restart")
    firmware = [d for pcr, kind, d in before[: apps[-2]] if pcr == 4 and kind != EV_NO_ACTION]
    return extend([*firmware, shim, grub]) + replay(before, 7) + pcr8(uuid)


def predict_now(uuid, require_grub):
    """The prediction for the shim and GRUB pacman installed, from this boot."""
    if not Path("/dev/tpmrm0").exists() or not EVENT_LOG.exists():
        raise Refused("this computer has no TPM 2.0 with an event log")
    if not secure_boot_on(run("mokutil", "--sb-state", check=False).stdout.decode()):
        raise Refused(
            "Secure Boot is off, or shim's validation is: without it the TPM would release the key to any boot loader"
        )
    events = read_event_log(EVENT_LOG.read_bytes())
    shim = authenticode(SHARE / "shimx64.efi")
    grub = authenticode(SHARE / "grubx64.efi")
    return prediction(events, live_pcrs(), shim, grub, uuid, require_grub)


def read_record():
    try:
        text = RECORD.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def write_record(record):
    STATE.mkdir(mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE, prefix=".tpm.conf.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(f"{k}={v}\n" for k, v in record.items())
    os.replace(tmp, RECORD)


def ensure_srk():
    if run("tpm2_readpublic", "-c", SRK, check=False).returncode == 0:
        return
    with tempfile.TemporaryDirectory() as work:
        ctx = str(Path(work, "srk.ctx"))
        made = run("tpm2_createprimary", "-Q", "-C", "o", "-g", "sha256", *SRK_TEMPLATE, "-c", ctx, check=False)
        if made.returncode == 0:
            made = run("tpm2_evictcontrol", "-Q", "-C", "o", "-c", ctx, SRK, check=False)
    if made.returncode:
        raise Refused(
            "the TPM refused a storage key; is its owner hierarchy password-protected? (tpm2_changeauth -c owner -p PASSWORD removes it)"
        )


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def split_blob(blob):
    """GRUB's raw key file: TPM2B_PUBLIC then TPM2B_PRIVATE."""
    (size,) = struct.unpack_from(">H", blob, 0)
    return blob[: 2 + size], blob[2 + size :]


def blob_loads(blob):
    if len(blob) < 4 or 2 + struct.unpack_from(">H", blob, 0)[0] >= len(blob):
        return False
    with tempfile.TemporaryDirectory() as work:
        pub, priv = (Path(work, n) for n in ("pub", "priv"))
        public, private = split_blob(blob)
        pub.write_bytes(public)
        priv.write_bytes(private)
        loaded = run("tpm2_load", "-C", SRK, "-u", str(pub), "-r", str(priv), "-c", str(Path(work, "ctx")), check=False)
    return loaded.returncode == 0


def seal(key, values):
    """The key sealed to the PCR values, as GRUB's raw key file."""
    with tempfile.TemporaryDirectory() as work:
        w = Path(work)
        (w / "pcrs").write_bytes(values)
        pcrs, policy, pub, priv = (str(w / n) for n in ("pcrs", "policy", "pub", "priv"))
        run("tpm2_createpolicy", "-Q", "--policy-pcr", "-l", PCR_SELECTION, "-f", pcrs, "-L", policy)
        create = ["tpm2_create", "-Q", "-C", SRK, "-L", policy, "-i", str(key), "-u", pub, "-r", priv]
        run(*create, "-a", "fixedtpm|fixedparent|noda")
        blob = (w / "pub").read_bytes() + (w / "priv").read_bytes()
    if not blob_loads(blob):
        raise Refused("the TPM does not load the key it just sealed")
    return blob


def blob_path(esp, uuid):
    return Path(esp, ESP_DIR, "tpm", f"{uuid}.key")


def publish(esp, uuid, blob):
    """Puts the sealed key on the ESP through a temporary name: FAT has no
    journal, so the bytes reach the disk before the name points at them."""
    path = blob_path(esp, uuid)
    tmp = path.with_suffix(".new")
    try:
        path.parent.mkdir(exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as error:
        tmp.unlink(missing_ok=True)
        raise Refused(f"the sealed key could not be written to the ESP: {error.strerror}") from None


def luks_device(uuid):
    out = run("blkid", "-U", uuid, check=False)
    if out.returncode:
        raise Refused(f"no device has the LUKS UUID {uuid}")
    return out.stdout.decode().strip()


def check_layout(abstraction, uuids, directory, root_top=True, at_beside=False):
    """The LUKS UUID boot.cfg can open, when grub-probe and grub-mkrelpath
    say /boot/grub is a file system directly on one LUKS2 volume, in one of
    GRUB_DIRS. LUKS1 is left out: cryptsetup dumps no LUKS1 header as JSON,
    and the unlock was never tried on one. For /boot/grub, root_top says /
    is the top of that file system (a subvolume or mount named boot gives the
    same directory), and at_beside that / holds an @ (subvolume or directory)
    whose menu boot.cfg would prefer."""
    if "cryptodisk" not in abstraction:
        raise Refused("/boot is not on an encrypted disk: there is no passphrase for the TPM to replace")
    other = [m for m in abstraction if m not in ("cryptodisk", "luks2") and not m.startswith("gcry_")]
    if other or len(uuids) != 1 or directory not in GRUB_DIRS:
        raise Refused(
            "the TPM unlock supports /boot/grub on a file system directly on one LUKS2 volume, "
            f"in {' or '.join(GRUB_DIRS)}; this one is {directory} on {' '.join(abstraction)}"
        )
    if directory == "/boot/grub" and not root_top:
        raise Refused("/boot is a separate subvolume or mount; the TPM unlock supports /boot/grub on the root file system")
    if directory == "/boot/grub" and at_beside:
        raise Refused("/boot/grub is beside an @ at the top of its file system, whose menu GRUB would load after the TPM unlock")
    return uuids[0].lower()


def layout():
    abstraction = run("grub-probe", "--target=abstraction", "/boot/grub").stdout.decode().split()
    uuids = run("grub-probe", "--target=cryptodisk_uuid", "/boot/grub", check=False).stdout.decode().split()
    directory = run("grub-mkrelpath", "/boot/grub").stdout.decode().strip()
    # grub-mkrelpath prints nothing for the top of a file system.
    root_top = not run("grub-mkrelpath", "/").stdout.decode().strip()
    root_top = root_top and os.stat("/").st_dev == os.stat("/boot/grub").st_dev
    return check_layout(abstraction, uuids, directory, root_top, os.path.lexists("/@"))


def keyslots(device):
    """The LUKS2 key slots in use, by number as text."""
    return json.loads(run("cryptsetup", "luksDump", "--dump-json-metadata", device).stdout)["keyslots"]


def free_slot(device):
    used = {int(n) for n in keyslots(device)}
    free = [n for n in range(32) if n not in used]
    if not free:
        raise Refused(f"{device} has no free key slot")
    return free[0]


WARNING = """\
Unlocking the disk with the TPM

- The computer starts up to the login screen without the disk password.
  Whoever turns it on gets that far; from there the login password protects
  your files. With automatic login, the desktop opens for anyone. Taken out of
  this computer, the disk stays unreadable.
- Keep the disk password where you can reach it without this computer. It is
  asked again after a firmware (BIOS/UEFI) update, when the TPM is reset or
  cleared, after a motherboard repair, when Secure Boot or its keys change
  (Windows and firmware updates can change them), and once after a shim update.
- If it is asked when nothing was updated, someone may have changed how the
  computer starts: check before typing it.
- If the TPM or the motherboard fails and the disk password is lost, the data
  cannot be recovered.
- Editing a boot entry or opening GRUB's console asks the disk password.
"""


def enable(esp):
    if RECORD.exists():
        raise Refused("the TPM unlock is already on; big-secureboot tpm disable turns it off")
    uuid = layout()
    device = luks_device(uuid)
    values = predict_now(uuid, require_grub=True)
    if not sys.stdin.isatty():
        raise Refused("run it in a terminal: it asks to confirm, and for the disk password")
    print(WARNING)
    try:
        answer = input("Type yes to turn it on: ")
    except EOFError:
        answer = ""
    if answer != "yes":
        raise Refused("nothing was changed")
    # The passphrase that stays for recovery, proved before anything changes.
    if subprocess.run(["cryptsetup", "open", "--test-passphrase", device], check=False).returncode:
        raise Refused("the disk password was not accepted; the disk was not changed")
    ensure_srk()
    STATE.mkdir(mode=0o700, exist_ok=True)
    # The key under its final name and the record before the slot: a run cut
    # short leaves what disable needs to remove the slot.
    with open(os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(os.urandom(64))
    adding = False
    try:
        blob = seal(KEY, values)
        slot = free_slot(device)
        write_record({"uuid": uuid, "slot": slot, "sealed": values.hex(), "state": "adding"})
        # The key is random: a slow key derivation would only slow GRUB down.
        unlock = ["--key-file", "/crypto_keyfile.bin"] if os.access("/crypto_keyfile.bin", os.R_OK) else []
        add = ["cryptsetup", "luksAddKey", *unlock, "--new-key-slot", str(slot), "--pbkdf", "pbkdf2"]
        add += ["--iter-time", "100", device, str(KEY)]
        adding = True
        if subprocess.run(add, check=False).returncode:
            raise Refused(f"the TPM key could not be added to {device}; the disk was not changed")
        test = ["cryptsetup", "open", "--test-passphrase", "--key-slot", str(slot), "--key-file", str(KEY), device]
        if run(*test, check=False).returncode:
            raise Refused(f"the new key slot {slot} does not open {device}")
        publish(esp, uuid, blob)
    except BaseException:
        # Removes the slot this key opens, if the add got that far. If the
        # slot could not be removed, the key and the record stay so disable
        # can remove it.
        if adding:
            subprocess.run(["cryptsetup", "luksRemoveKey", "-q", device, str(KEY)], capture_output=True, check=False)
            if str(slot) in keyslots(device):
                print(
                    f"big-secureboot: key slot {slot} of {device} is left: sudo big-secureboot tpm disable removes it"
                )
                raise
        KEY.unlink(missing_ok=True)
        RECORD.unlink(missing_ok=True)
        raise
    write_record({"uuid": uuid, "slot": slot, "sealed": values.hex(), "blob": sha256(blob), "state": "active"})
    if run("systemctl", "enable", UNIT, check=False).returncode:
        print(
            f"Warning: the TPM unlocks the disk from the next start, but {UNIT} could not be enabled, "
            f"so nothing seals the key again after an update: sudo systemctl enable {UNIT}"
        )
    else:
        print("Done: from the next start, the TPM unlocks the disk.")


def disable(esp):
    record = read_record()
    if not record:
        print("The TPM unlock is off.")
        return
    uuid, slot = record["uuid"], record["slot"]
    # Kept until the slot is gone, so the boot reseal does not publish the
    # sealed key again and disable can be run again.
    write_record({**record, "state": "disabling"})
    path = blob_path(esp, uuid)
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass
    if KEY.exists():
        # By the key, not the slot number: the slot may have been removed by
        # hand and its number reused, or the key moved to another slot.
        device = luks_device(uuid)
        # The recorded slot answers at once; trying every slot costs each
        # passphrase slot's key derivation, seconds apiece.
        test = ["cryptsetup", "open", "--test-passphrase", "--key-file", str(KEY), device]
        opens = run(*test, "--key-slot", slot, check=False).returncode == 0
        if opens or run(*test, check=False, timeout=600).returncode == 0:
            before = len(keyslots(device))
            run("cryptsetup", "luksRemoveKey", "-q", device, str(KEY), timeout=600)
            if len(keyslots(device)) != before - 1:
                raise Refused(f"the TPM key's slot is still on {device}; run disable again")
        # It opens nothing now: removed here, by hand, or never added.
        KEY.unlink()
    else:
        device = luks_device(uuid)
        print(
            f"{KEY} is missing (a restored snapshot?), so key slot {slot} of {device} may still hold the TPM key. "
            f"Once sure it is not your password's, remove it: sudo cryptsetup luksKillSlot {device} {slot}"
        )
    RECORD.unlink()
    run("systemctl", "disable", UNIT, check=False)
    try:
        STATE.rmdir()
    except OSError:
        pass
    print("The disk password is asked at every start again.")


def reseal(esp, require_grub):
    """Seals the key again for the installed boot chain, when this boot
    shows its PCR 7 and the values differ from the sealed ones, or the sealed
    key no longer loads (a cleared TPM). Otherwise records why not."""
    record = read_record()
    if not record or record.get("state") in ("adding", "disabling"):
        return
    uuid = record["uuid"]
    try:
        values = predict_now(uuid, require_grub)
        ensure_srk()
        path = blob_path(esp, uuid)
        # The file on the ESP must be the one sealed to these values: one put
        # back from a backup still loads, and GRUB still cannot unseal it.
        current = path.exists() and sha256(path.read_bytes()) == record.get("blob")
        if values.hex() != record.get("sealed") or not current or not blob_loads(path.read_bytes()):
            if not KEY.exists():
                raise Refused(f"{KEY} is missing; turn the TPM unlock off and on again")
            blob = seal(KEY, values)
            publish(esp, uuid, blob)
            record["blob"] = sha256(blob)
            print("big-secureboot: the TPM key is sealed for this boot chain.")
    except (Refused, OSError, subprocess.CalledProcessError) as error:
        why = f"{error.cmd[0]} failed" if isinstance(error, subprocess.CalledProcessError) else str(error)
        if not require_grub:
            print(f"big-secureboot: the disk password is asked once at the next start: {why}.")
            return
        write_record({**record, "state": "recovery-required", "reason": why})
        print(f"big-secureboot: the TPM key is left as it is: {why}.")
        return
    record.pop("reason", None)
    write_record({**record, "sealed": values.hex(), "state": "active"})


def main():
    command, esp = sys.argv[1], sys.argv[2]
    try:
        if command == "enable":
            enable(esp)
        elif command == "disable":
            disable(esp)
        elif command == "reseal":
            reseal(esp, require_grub=True)
        elif command == "predict":
            reseal(esp, require_grub=False)
        else:
            raise Refused(f"unknown command {command}")
    except Refused as why:
        sys.exit(f"big-secureboot: {why}")
    except subprocess.CalledProcessError as error:
        sys.exit(f"big-secureboot: {error.cmd[0]} failed: {error.stderr.decode().strip()}")


if __name__ == "__main__":
    main()
