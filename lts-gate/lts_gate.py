#!/usr/bin/env python3
"""Test the long-term kernel series in testing and promote it to stable.

Each run reads both BigLinux repositories. When testing holds new packages of
the series linux-big-lts depends on (or new metapackages), and every
module package of the series was rebuilt for the kernel, it boots a VM three
times (guest/): BigLinux stable with Secure Boot off, to set up the signed
chain; on, to install the kernel under test; on again, to load each module
package. When all of it passes it asks Repo Management to move exactly the
packages testing holds to stable, in one request with each metapackage
(linux-big, linux-big-*) whose dependencies stable then holds. New
metapackages alone move without the VM.

A failure is recorded and not retested until testing holds other versions.
Each new failure, of the gate or of the run, is sent once to Telegram when
~/.config/lts-gate/telegram-token and telegram-chat exist.
"""

import hashlib
import html
import http.client
import io
import json
import os
import socket
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".github" / "scripts"))
from watch_manjaro import (  # noqa: E402
    MANJARO_DB,
    fetch as fetch_manjaro,
    kernel_rel,
    read_database,
    version_key,
)

REPO = "https://packages.biglinux.com.br"
PROMOTE = "https://repo-adm.biglinux.com.br/api/v1/promote"
LTS_META = "linux-big-lts"
HERE = Path(__file__).resolve().parent
STATE = (
    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "lts-gate"
)
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "lts-gate"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "lts-gate"
TOKEN = CONFIG / "repo-adm-token"
TELEGRAM = "https://api.telegram.org"
# Telegram refuses a message longer than this.
TELEGRAM_LIMIT = 4096
# The MokList owner shim uses for the keys it trusts.
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
# edk2 with Secure Boot and its variables template, as Arch, Debian and Fedora
# install them.
OVMF = (
    (
        "/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd",
        "/usr/share/edk2/x64/OVMF_VARS.4m.fd",
    ),
    ("/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
    ("/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd", "/usr/share/edk2/ovmf/OVMF_VARS.fd"),
)
BOOT_TIMEOUT = 1800
PROMOTE_TIMEOUT = 1800


class GateError(Exception):
    pass


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    filename: str
    sha256: str
    depends: tuple[str, ...]
    branch: str


@dataclass(frozen=True)
class Plan:
    series: str
    # Every package of the series, testing's where it has one.
    test: dict[str, Package]
    # What moves to stable in one request: name -> version.
    promote: dict[str, str]
    # What of it the VM must pass first: the series and linux-big-lts.
    tested: dict[str, str]
    # What of it moves without the series, while the series waits or failed.
    untested: dict[str, str]
    # Module packages not yet rebuilt for the kernel under test.
    behind: list[str]
    # Metapackages left in testing, each with why it waits.
    waiting: list[str]

    @property
    def kernel(self) -> Package:
        return self.test[f"linux-big{self.series}"]


def parse_db(branch: str, data: bytes) -> dict[str, Package]:
    packages = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as db:
        for member in db:
            desc = db.extractfile(member) if member.name.endswith("/desc") else None
            if desc is None:
                continue
            fields: dict[str, list[str]] = {}
            key = None
            for line in desc.read().decode().splitlines():
                if line.startswith("%") and line.endswith("%"):
                    key = line[1:-1]
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            package = Package(
                name=fields["NAME"][0],
                version=fields["VERSION"][0],
                filename=fields["FILENAME"][0],
                sha256=fields["SHA256SUM"][0],
                depends=tuple(fields.get("DEPENDS", ())),
                branch=branch,
            )
            packages[package.name] = package
    return packages


def old_nvidia_drivers() -> str | None:
    """Why the kernel metapackages wait: the 390xx and 470xx drivers Manjaro
    stable still has.

    They replace our module packages of both. Until nvidia-eol takes the place
    of the driver itself, it would stay without a module, still blocking nouveau.
    """
    try:
        manjaro = read_database(fetch_manjaro(MANJARO_DB.format(branch="stable")))
    except (OSError, EOFError, http.client.HTTPException, tarfile.TarError) as error:
        return f"Manjaro stable could not be read: {error}"
    drivers = [n for n in ("nvidia-390xx-utils", "nvidia-470xx-utils") if n in manjaro]
    return f"Manjaro stable still has {', '.join(drivers)}" if drivers else None


def make_plan(testing: dict[str, Package], stable: dict[str, Package]) -> Plan | None:
    meta = testing.get(LTS_META) or stable.get(LTS_META)
    if meta is None:
        raise GateError(f"{LTS_META} is in neither repository")
    series = next(
        (m[1] for dep in meta.depends if (m := re.fullmatch(r"linux-big(\d+)", dep))),
        None,
    )
    if series is None:
        raise GateError(f"{LTS_META} {meta.version} depends on no linux-bigNN")
    kernel = f"linux-big{series}"

    def of_series(name: str) -> bool:
        return name == kernel or name.startswith(f"{kernel}-")

    # Repo Management refuses a version stable already holds.
    new = {
        name: package
        for name, package in testing.items()
        if name not in stable
        or version_key(package.version) > version_key(stable[name].version)
    }
    promote = {name: p.version for name, p in new.items() if of_series(name)}
    promote, waiting = add_metapackages(new, stable, promote)
    if not promote and not waiting:
        return None
    tested = {
        name: version
        for name, version in promote.items()
        if of_series(name) or name == LTS_META
    }
    untested, _ = add_metapackages(
        {
            name: p
            for name, p in new.items()
            if name not in tested and not of_series(name)
        },
        stable,
        {},
    )
    test = {name: package for name, package in stable.items() if of_series(name)}
    test |= {name: package for name, package in new.items() if of_series(name)}
    if kernel not in test:
        raise GateError(f"{kernel} is in neither repository")
    version = test[kernel].version
    rel = kernel_rel(*version.rsplit("-", 1))
    behind = []
    for name, package in sorted(test.items()):
        if name == kernel:
            continue
        if name == f"{kernel}-headers":
            built_for_kernel = package.version == version
        else:
            built_for_kernel = package.version.rsplit("-", 1)[1].split(".")[0] == rel
        if not built_for_kernel:
            behind.append(f"{name} {package.version}")
    return Plan(series, test, promote, tested, untested, behind, waiting)


def add_metapackages(
    new: dict[str, Package], stable: dict[str, Package], promote: dict[str, str]
) -> tuple[dict[str, str], list[str]]:
    """PROMOTE plus the new metapackages stable can take with it, and why the
    others wait.

    Stable must never hold a package that depends on one it lacks. Every new
    metapackage starts in the request; one whose linux-big dependency the
    result lacks waits, and so does one whose new version would leave a
    package stable keeps without the version it pins. What is left is checked
    again, until nothing more waits.
    """
    promote = dict(promote)
    metapackages = {
        name for name in new if name == "linux-big" or name.startswith("linux-big-")
    }
    promote |= {name: new[name].version for name in metapackages}
    before = {name: package.version for name, package in stable.items()}
    waiting: dict[str, list[str]] = {}
    while True:
        result = stable | {name: new[name] for name in promote}
        after = {name: package.version for name, package in result.items()}
        held: dict[str, list[str]] = {}
        for name, package in result.items():
            for dep in package.depends:
                if not dep.startswith("linux-big") or satisfied(dep, after):
                    continue
                target = DEPENDENCY.fullmatch(dep)[1]
                if name in metapackages and name in promote:
                    held.setdefault(name, []).append(f"needs {dep}")
                elif target in metapackages and satisfied(dep, before):
                    held.setdefault(target, []).append(
                        f"would leave {name} without {dep}"
                    )
        if not held:
            break
        for name, reasons in held.items():
            promote.pop(name, None)
            waiting.setdefault(name, []).extend(reasons)
    return promote, [f"{name} {', '.join(waiting[name])}" for name in sorted(waiting)]


DEPENDENCY = re.compile(r"([^<>=]+)(?:(<=|>=|<|>|=)(.+))?")


def satisfied(dependency: str, available: dict[str, str]) -> bool:
    """Whether AVAILABLE meets DEPENDENCY: a name, or name=version.

    As in pacman, a pinned version without a pkgrel matches any pkgrel. The
    packages here pin with = or not at all; any other operator is never met,
    so the metapackage waits instead of moving unchecked.
    """
    match = DEPENDENCY.fullmatch(dependency)
    if match is None or match[1] not in available:
        return False
    operator, pinned = match[2], match[3]
    if operator is None:
        return True
    have = available[match[1]]
    if "-" not in pinned:
        have = have.rsplit("-", 1)[0]
    return operator == "=" and version_key(have) == version_key(pinned)


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as reply:
        return reply.read()


def read_repo(branch: str) -> dict[str, Package]:
    return parse_db(
        branch, fetch(f"{REPO}/biglinux-{branch}/x86_64/biglinux-{branch}.db")
    )


def download(packages: list[Package], directory: Path) -> None:
    directory.mkdir(parents=True)
    for package in packages:
        base = f"{REPO}/biglinux-{package.branch}/x86_64/{package.filename}"
        digest = hashlib.sha256()
        with (
            urllib.request.urlopen(base, timeout=120) as reply,
            open(directory / package.filename, "wb") as out,
        ):
            while chunk := reply.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != package.sha256:
            raise GateError(
                f"{package.filename}: sha256 differs from the {package.branch} database"
            )
        (directory / f"{package.filename}.sig").write_bytes(fetch(f"{base}.sig"))


def gate_lines(log: Path) -> list[str]:
    """The text after "GATE: " on each line of a serial log, whatever the console printed before it."""
    lines = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        start = line.find("GATE: ")
        if start >= 0:
            lines.append(line[start + 6 :].rstrip("\r "))
    return lines


def missing_lines(lines: list[str], expected: list[str]) -> list[str]:
    return [
        start for start in expected if not any(line.startswith(start) for line in lines)
    ]


def boot(stage: str, script: str, kernel: str, code: str, vars_fd: Path) -> list[str]:
    """Boot the VM once with guest/SCRIPT; return its GATE lines."""
    script_file = CACHE / f"{stage}.sh"
    script_file.write_text(
        f"kernel_pkg={kernel}\n" + (HERE / "guest" / script).read_text()
    )
    log = STATE / "logs" / f"{stage}.log"
    sock = CACHE / "swtpm.sock"
    sock.unlink(missing_ok=True)
    (CACHE / "tpm").mkdir(exist_ok=True)
    subprocess.run(
        [
            "swtpm",
            "socket",
            "--tpmstate",
            f"dir={CACHE / 'tpm'}",
            "--tpm2",
            "--ctrl",
            f"type=unixio,path={sock}",
            "--daemon",
            "--terminate",
        ],
        check=True,
        timeout=30,
    )
    qemu = [
        "qemu-system-x86_64",
        "-machine",
        "q35,smm=on,kernel-irqchip=split",
        "-accel",
        "kvm",
        "-cpu",
        "host",
        "-m",
        "2048",
        "-smp",
        "2",
        "-global",
        "driver=cfi.pflash01,property=secure,value=on",
        "-drive",
        f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
        "-drive",
        f"if=pflash,format=raw,unit=1,file={vars_fd}",
        "-drive",
        # The disk is rebuilt for every run: flushing the guest's writes to
        # the host's disk buys nothing.
        f"file={CACHE / 'disk.raw'},format=raw,if=virtio,cache=unsafe",
        "-drive",
        f"file={CACHE / 'extra.tar'},format=raw,if=virtio,readonly=on",
        "-device",
        "intel-iommu,intremap=on",
        "-chardev",
        f"socket,id=tpm,path={sock}",
        "-tpmdev",
        "emulator,id=tpm0,chardev=tpm",
        "-device",
        "tpm-tis,tpmdev=tpm0",
        "-fw_cfg",
        f"name=opt/lts-gate,file={script_file}",
        "-nic",
        "none",
        "-display",
        "none",
        "-serial",
        f"file:{log}",
        # A reboot the stage did not ask for (a panic) ends the VM instead of
        # running the script again.
        "-no-reboot",
    ]
    try:
        subprocess.run(qemu, check=True, timeout=BOOT_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return [*gate_lines(log), f"timeout: killed after {BOOT_TIMEOUT} s"]
    return gate_lines(log)


def run_gate(plan: Plan) -> str | None:
    """Test PLAN in the VM; return why it failed, or None."""
    try:
        code, template = next(
            (c, v) for c, v in OVMF if Path(c).exists() and Path(v).exists()
        )
    except StopIteration:
        raise GateError(
            f"no edk2 with Secure Boot (looked for {', '.join(c for c, _ in OVMF)})"
        ) from None
    kernel = plan.kernel
    shutil.rmtree(CACHE, ignore_errors=True)
    shutil.rmtree(STATE / "logs", ignore_errors=True)
    (STATE / "logs").mkdir(parents=True)
    download(list(plan.test.values()), CACHE / "pkgs")
    with tarfile.open(CACHE / "extra.tar", "w") as extra:
        for path in sorted((CACHE / "pkgs").iterdir()):
            extra.add(path, arcname=path.name)
    shutil.rmtree(CACHE / "pkgs")
    subprocess.run([HERE / "image.sh", CACHE, plan.series], check=True)
    vars_fd = CACHE / "vars.fd"
    subprocess.run(
        [
            "virt-fw-vars",
            "--input",
            template,
            "--output",
            vars_fd,
            "--enroll-generate",
            "lts-gate",
            "--microsoft-kek",
            "all",
            "--microsoft-db",
            "all",
            "--add-mok",
            SHIM_GUID,
            CACHE / "ca.der",
            # Enrolling turns Secure Boot on; the first boot runs without it.
            "--set-false",
            "SecureBootEnable",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    secure = ["boot secureboot=SecureBoot enabled", "boot lockdown=none [integrity]"]
    stages = (
        ("1-setup", "setup.sh", ["setup ok"]),
        (
            "2-upgrade",
            "upgrade.sh",
            [*secure, "base status ok", f"upgrade ok {kernel.name} {kernel.version}"],
        ),
        (
            "3-check",
            "check.sh",
            [
                *secure,
                f"boot kernel={kernel.version}-big",
                "check status ok",
                "modules signer",
            ],
        ),
    )
    for stage, script, expected in stages:
        lines = boot(stage, script, kernel.name, code, vars_fd)
        missing = missing_lines(lines, [*expected, "script rc=0", "end"])
        failures = [
            line
            for line in lines
            if line.startswith(("FAIL", "timeout")) or line.endswith("failed")
        ]
        failures += [
            line for line in lines if line.startswith("module ") and " failed" in line
        ]
        if missing or failures:
            return "\n".join(
                [stage, *(f"missing: {line}" for line in missing), *failures]
            )
        print(f"{stage}: passed", flush=True)
        if stage == "1-setup":
            subprocess.run(
                ["virt-fw-vars", "--input", vars_fd, "--output", vars_fd, "--sb"],
                check=True,
                capture_output=True,
                timeout=60,
            )
    return None


def request_json(request: urllib.request.Request) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(request, timeout=90) as reply:
            status, body = reply.status, reply.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, error.read()
    try:
        return status, json.loads(body)
    except ValueError:
        return status, {"body": body[:300].decode(errors="replace")}


def promote(packages: dict[str, str], token: str) -> dict:
    """Move PACKAGES (name -> version) from testing to stable through Repo Management."""
    headers = {"Authorization": f"Bearer {token}"}
    request = urllib.request.Request(
        PROMOTE,
        data=json.dumps({"packages": packages}).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    deadline = time.monotonic() + PROMOTE_TIMEOUT
    while True:
        status, reply = request_json(request)
        if status == 200:
            return reply
        if status != 202:
            raise GateError(f"promote answered {status}: {reply}")
        url = reply.get("status_url", "")
        # The token goes nowhere but Repo Management.
        if not url.startswith(f"{PROMOTE}/"):
            raise GateError(f"promote answered a status_url outside {PROMOTE}: {url}")
        if time.monotonic() > deadline:
            raise GateError(f"promote still running after {PROMOTE_TIMEOUT} s: {url}")
        time.sleep(15)
        request = urllib.request.Request(url, headers=headers)


def notify(title: str, detail: str, logs: Path | None = None) -> None:
    """Send a failure to the Telegram chat, unless it is the last notice sent.

    DETAIL goes in a preformatted block, which Telegram copies with one tap.
    The service exits with an error every run while a failure stands, so the
    same failure is sent once. A notice that cannot be sent is reported and
    leaves the run's result as it was.
    """
    text = f"{title}\n{detail}"
    last = STATE / "last-notice"
    if last.exists() and last.read_text(encoding="utf-8") == text:
        return
    try:
        token = (CONFIG / "telegram-token").read_text(encoding="utf-8").strip()
        chat = (CONFIG / "telegram-chat").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        print("telegram: not configured, no notice sent", file=sys.stderr)
        return
    request = urllib.request.Request(
        f"{TELEGRAM}/bot{token}/sendMessage",
        data=json.dumps(
            {
                "chat_id": chat,
                "text": notice_html(title, detail, logs),
                "parse_mode": "HTML",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # The URL holds the token: only the status or the reason is printed.
    try:
        status, reply = request_json(request)
    except OSError as error:
        print(f"telegram: {getattr(error, 'reason', error)}", file=sys.stderr)
        return
    if status != 200:
        print(
            f"telegram: answered {status}: {reply.get('description', '')}",
            file=sys.stderr,
        )
        return
    last.write_text(text, encoding="utf-8")


def notice_html(title: str, detail: str, logs: Path | None) -> str:
    """The notice as Telegram HTML, DETAIL cut to fit one message.

    Telegram counts the limit in UTF-16 units of the text without its tags.
    """
    header = f"\N{LARGE RED CIRCLE} {title}\nlts-gate on {socket.gethostname()}\n\n"
    footer = f"\nLogs: {logs}" if logs else ""
    room = TELEGRAM_LIMIT - utf16_units(header + footer)
    if utf16_units(detail) > room:
        cut = detail.encode("utf-16-le")[: 2 * (room - 1)]
        detail = cut.decode("utf-16-le", errors="ignore") + "\N{HORIZONTAL ELLIPSIS}"
    lines = [
        f"\N{LARGE RED CIRCLE} <b>{html.escape(title)}</b>",
        f"<i>lts-gate on {html.escape(socket.gethostname())}</i>",
        "",
        f"<pre>{html.escape(detail)}</pre>",
    ]
    if logs:
        lines.append(f"Logs: <code>{html.escape(str(logs))}</code>")
    return "\n".join(lines)


def utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def save_state(state: dict) -> None:
    path = STATE / "state.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=1, sort_keys=True))
    temporary.replace(path)


def move(packages: dict[str, str]) -> None:
    if not packages:
        return
    reply = promote(packages, TOKEN.read_text().strip())
    moved = ", ".join(f"{name} {version}" for name, version in sorted(packages.items()))
    print(f"stable: {reply['status']}: {moved}")


def main() -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    testing, stable = read_repo("testing"), read_repo("stable")
    plan = make_plan(testing, stable)
    kernels = {"linux-big", LTS_META}
    moving = sorted(kernels.intersection(plan.promote if plan else ()))
    if moving and (reason := old_nvidia_drivers()):
        print(f"waiting: {', '.join(moving)}: {reason}")
        # Both: without one of them, the other may no longer have to wait for it.
        others = {name: p for name, p in testing.items() if name not in kernels}
        plan = make_plan(others, stable)
    if plan is None:
        print("nothing new in testing")
        return 0
    for line in plan.waiting:
        print(f"waiting: {line}")
    if not plan.tested:
        move(plan.promote)
        return 0
    kernel = plan.kernel
    if plan.behind:
        print(
            f"waiting for module packages built for {kernel.name} {kernel.version}: {', '.join(plan.behind)}"
        )
        move(plan.untested)
        return 0
    try:
        state = json.loads((STATE / "state.json").read_text())
    except FileNotFoundError:
        state = {}
    if state.get("candidate") != plan.tested:
        print(
            f"testing {kernel.name} {kernel.version} ({len(plan.test)} packages)",
            flush=True,
        )
        reason = run_gate(plan)
        state = {"candidate": plan.tested, "failure": reason}
        save_state(state)
    if state["failure"]:
        title = f"{kernel.name} {kernel.version} failed"
        print(
            f"{title}:\n{state['failure']}\nlogs in {STATE / 'logs'}", file=sys.stderr
        )
        notify(title, state["failure"], STATE / "logs")
        move(plan.untested)
        return 1
    move(plan.promote)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GateError as error:
        print(error, file=sys.stderr)
        notify("lts-gate error", str(error))
        sys.exit(1)
    except Exception as error:
        notify(f"lts-gate stopped by {type(error).__name__}", str(error))
        raise
