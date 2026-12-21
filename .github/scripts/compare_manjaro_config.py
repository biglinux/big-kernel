#!/usr/bin/env python3
"""Report where a series' config differs from Manjaro's without a recorded reason.

linux-big starts from the Manjaro kernel configuration, and Manjaro keeps
changing it: a new driver, a hardening option, a fix. For every linux-bigNN
with a config, this compares it with the config Manjaro unstable's
linuxNN-headers was built with (usr/lib/modules/*/build/.config).
linux-bigNN/config.manjaro-delta lists the differences we keep on purpose,
one a line: symbol, Manjaro's value, ours and why, separated by tabs, with
"n" for a symbol that is not set or absent. A difference matches a line only
on all three values.

--result gets, as JSON for the workflow, the issue of each series compared:
its body lists the differences no line explains and the lines whose
difference is gone, and is null when there are none. Its title names the
series and not Manjaro's version, so the workflow updates the open issue of a
series instead of opening another, and closes it once the body is null. A
series Manjaro does not build is skipped. The configs are kept in --cache by
the package's SHA-256, so a run that finds the same packages downloads nothing.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

import watch_manjaro as watch

# core.db comes over HTTPS and is not signed: the SHA-256 it lists proves only
# that a package is the one the database names.
MANJARO_CORE = "https://mirrors.manjaro.org/repo/unstable/core/x86_64"
HEADERS_CONFIG = "usr/lib/modules/*/build/.config"
DELTA = "config.manjaro-delta"

# Symbols the compiler, assembler, linker, rustc, bindgen and pahole decide:
# Manjaro builds with GCC and binutils and linux-big with Clang, LLD and
# ThinLTO, so they differ on every release. CC_OPTIMIZE_FOR_* is a choice.
TOOLCHAIN_SYMBOL = re.compile(
    r"CONFIG_(?:CC_(?!OPTIMIZE_FOR_)\w+|(?:GCC|CLANG|AS|LD|LLD|RUSTC|BINDGEN|PAHOLE)_\w+"
    r"|(?:HAS_)?LTO(?:_\w+)?|(?:AUTOFDO|PROPELLER)_CLANG|HAVE_CFI_\w+|HAVE_\w+_COMPILER)"
)
CONFIG_VALUE = re.compile(r"^(CONFIG_\w+)=(.*)$|^# (CONFIG_\w+) is not set$", re.MULTILINE)
SYMBOL = re.compile(r"CONFIG_\w+")
PACKAGE_FILE = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*\.pkg\.tar\.zst")
SHA256 = re.compile(r"[0-9a-f]{64}")
# A name this script writes in --cache, the only kind it removes.
CACHED_CONFIG = re.compile(SHA256.pattern + r"\.config(?:\.part)?")
PACKAGE_VERSION = re.compile(r"(?:[0-9]+:)?[A-Za-z0-9._+]+-[0-9]+(?:\.[0-9]+)?")


def read_config(text):
    """{symbol: value} of a kernel .config; a symbol not set is "n"."""
    values = {}
    for match in CONFIG_VALUE.finditer(text):
        symbol, value, unset = match.groups()
        if symbol:
            values[symbol] = value
        else:
            values[unset] = "n"
    return values


def differences(manjaro, ours):
    """{symbol: (Manjaro's value, ours)} where they differ, toolchain symbols aside."""
    found = {}
    for symbol in sorted(manjaro.keys() | ours.keys()):
        values = (manjaro.get(symbol, "n"), ours.get(symbol, "n"))
        if values[0] != values[1] and not TOOLCHAIN_SYMBOL.fullmatch(symbol):
            found[symbol] = values
    return found


def read_delta(path):
    """{symbol: ((Manjaro's value, ours), line)} from a config.manjaro-delta, if there is one."""
    try:
        with open(path, encoding="utf-8") as delta:
            lines = delta.read().splitlines()
    except FileNotFoundError:
        return {}
    known = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 4 or not SYMBOL.fullmatch(fields[0]) or not all(field.strip() for field in fields[1:]):
            raise SystemExit(f"{path}:{number}: expected SYMBOL<tab>MANJARO<tab>OURS<tab>REASON, got {line!r}")
        if fields[0] in known:
            raise SystemExit(f"{path}:{number}: {fields[0]} is already listed")
        known[fields[0]] = ((fields[1], fields[2]), line)
    return known


def compare(manjaro, ours, known):
    """The differences no line of known matches, and the lines no difference matches."""
    found = differences(manjaro, ours)
    new = [(symbol, *values) for symbol, values in found.items() if symbol not in known or known[symbol][0] != values]
    stale = [line for symbol, (values, line) in known.items() if found.get(symbol) != values]
    return new, stale


def code_block(lines):
    """Markdown that shows lines verbatim: the fence outlasts any backticks in them."""
    text = "\n".join(lines)
    fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", text))])
    return f"{fence}\n{text}\n{fence}"


def issue(kernel, package, version, new, stale):
    """The issue of one series: no body when nothing is left to resolve."""
    title = f"{kernel}: config differs from Manjaro's {package}"
    if not (new or stale):
        return {"title": title, "body": None}
    delta = f"{kernel}/{DELTA}"
    body = [f"`{kernel}/config` differs from the config of Manjaro's {package} {version} (unstable)."]
    if new:
        body += ["", f"Differences `{delta}` does not list (symbol, Manjaro, ours):", "",
                 code_block("\t".join(difference) for difference in new)]
    if stale:
        body += ["", f"Lines of `{delta}` whose difference is gone:", "", code_block(stale)]
    body += [
        "",
        f"Resolve each difference by changing `{kernel}/config`, or by adding its line to `{delta}`",
        "with a tab and the reason. Update or remove each line whose difference is gone.",
    ]
    return {"title": title, "body": "\n".join(body)}


def download(url):
    try:
        return watch.fetch(url)
    except OSError as error:
        raise SystemExit(f"error: could not download {url}: {error}") from error


def headers_config(entry, cached):
    """The .config of a linuxNN-headers package: from the cache, or downloaded and verified."""
    if os.path.exists(cached):
        with open(cached, encoding="utf-8") as config:
            return config.read()
    url = f"{MANJARO_CORE}/{entry['FILENAME']}"
    data = download(url)
    if hashlib.sha256(data).hexdigest() != entry["SHA256SUM"]:
        raise SystemExit(f"error: {url} does not match the SHA-256 core.db lists, refused")
    tar = subprocess.run(
        ["tar", "--zstd", "--wildcards", "-xOf", "-", HEADERS_CONFIG],
        input=data, capture_output=True, check=False, timeout=300,
    )
    if tar.returncode != 0 or not tar.stdout:
        reason = tar.stderr.decode(errors="replace").strip()
        raise SystemExit(f"error: {entry['FILENAME']} has no {HEADERS_CONFIG}: {reason}")
    try:
        text = tar.stdout.decode()
    except UnicodeDecodeError as error:
        raise SystemExit(f"error: {entry['FILENAME']}: {HEADERS_CONFIG} is not UTF-8: {error}") from error
    with open(cached + ".part", "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(cached + ".part", cached)
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="the big-kernel repository")
    parser.add_argument("--cache", required=True, help="Manjaro's configs, by package SHA-256")
    parser.add_argument("--result", required=True, help="write the issue of each series here, as JSON")
    args = parser.parse_args()

    os.makedirs(args.cache, exist_ok=True)
    database = dict(watch.database_entries(download(f"{MANJARO_CORE}/core.db")))
    issues, kept = [], set()
    for kernel in watch.kernel_packages(args.root):
        config = os.path.join(args.root, kernel, "config")
        known = read_delta(os.path.join(args.root, kernel, DELTA))
        package = "linux" + kernel[len(watch.META):]
        entry = database.get(f"{package}-headers")
        if entry is None:
            watch.log(f"{kernel}: Manjaro unstable has no {package}-headers, skipped")
            continue
        if not (PACKAGE_VERSION.fullmatch(entry.get("VERSION", ""))
                and PACKAGE_FILE.fullmatch(entry.get("FILENAME", ""))
                and SHA256.fullmatch(entry.get("SHA256SUM", ""))):
            raise SystemExit(f"error: core.db lists no valid version, package file and SHA-256 for {package}-headers")
        cached = entry["SHA256SUM"] + ".config"
        kept.add(cached)
        manjaro = read_config(headers_config(entry, os.path.join(args.cache, cached)))
        with open(config, encoding="utf-8") as ours:
            new, stale = compare(manjaro, read_config(ours.read()), known)
        watch.log(f"{kernel} against {package} {entry['VERSION']}: {len(new)} new difference(s), {len(stale)} stale line(s)")
        issues.append(issue(kernel, package, entry["VERSION"], new, stale))
    for name in os.listdir(args.cache):
        if name not in kept and CACHED_CONFIG.fullmatch(name):
            os.remove(os.path.join(args.cache, name))
    with open(args.result, "w", encoding="utf-8") as out:
        json.dump(issues, out, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
