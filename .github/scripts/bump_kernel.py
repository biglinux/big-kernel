#!/usr/bin/env python3
"""Move a linux-big series to the newest kernel.org release of that series.

Runs unattended, once per series (--kernel linux-big73). When kernel.org has
a newer release of the series in <kernel>/PKGBUILD (_basekernel), a release
candidate included, it:

  1. sets pkgver to it (7.4-rc6 is 7.4.0rc6, as Manjaro names it; 7.4 is
     7.4.0) and pkgrel to 1, with the sources of that release and their
     checksums: the candidate's tarball, the release's, and from x.y.1 on
     the release's tarball and its stable patch;
  2. drops the patches that reached the kernel in that release: applied in
     order on the new tree, those that no longer apply but reverse;
  3. lists the patches the release took only in part, as "absorbed": patch
     adds the same table entry twice without complaint, so prepare() passes
     and a person has to trim the patch;
  4. runs the PKGBUILD's own prepare() through makepkg -o, which applies
     every patch and checks every option linux-big exists for.

The result is written to --result as JSON for the workflow: "current" (no
newer release), "bumped" (the PKGBUILD was updated and prepare() passed),
"failed" (it did not; nothing should be built) or "eol" (the series reached
its end of life and moving to the next one is a decision for a person). The
last release of a series comes already marked end of life: it is bumped to
all the same, with "eol": true in the result. "kernel" names the series'
package.
"""

import argparse
import hashlib
import http.client
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zlib

from watch_manjaro import version_key

RELEASES_URL = "https://www.kernel.org/releases.json"
CDN = "https://cdn.kernel.org/pub/linux/kernel/v{major}.x"
RC_TARBALLS = "https://git.kernel.org/torvalds/t"
USER_AGENT = "big-kernel-watch/1 (+https://github.com/biglinux/big-kernel)"

# The old release cannot be downloaded, unpacked or patched.
OLD_RELEASE_ERRORS = (
    OSError,
    http.client.HTTPException,
    tarfile.TarError,
    lzma.LZMAError,
    zlib.error,
    EOFError,
    subprocess.CalledProcessError,
)


def log(message):
    print(message, flush=True)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=300) as response:
        return response.read()


def pkgbuild_value(text, key):
    match = re.search(rf"^{key}=(\S+)\s*$", text, re.MULTILINE)
    if not match:
        raise SystemExit(f"PKGBUILD: no literal {key}=")
    return match.group(1).strip("'\"")


def latest_in_series(releases, series):
    """Return (newest release of series, whether the series is end of life).

    A series kernel.org no longer lists is past its end of life. Before its
    first stable release the series is listed as mainline: "7.4-rc6", then
    plain "7.4".
    """
    found = [
        release
        for release in releases.get("releases", [])
        if release.get("moniker") in ("mainline", "stable", "longterm")
        and (release["version"] == series or release["version"].startswith((series + ".", series + "-rc")))
    ]
    if not found:
        return None, True
    newest = max(found, key=lambda release: version_key(pkgver_of(release["version"])))
    return newest["version"], bool(newest.get("iseol"))


def pkgver_of(release):
    """kernel.org's name for a release as pkgver: 7.4-rc6 -> 7.4.0rc6, 7.4 -> 7.4.0."""
    base, _, rc = release.partition("-rc")
    if base.count(".") == 1:
        base += ".0"
    return f"{base}rc{rc}" if rc else base


def release_sources(series, pkgver):
    """The source=() entries pkgver is built from, each with its download URL."""
    if "rc" in pkgver:
        rc = pkgver.partition("rc")[2]
        return [(f"{RC_TARBALLS}/linux-${{_basekernel}}-${{_rc}}.tar.gz",
                 f"{RC_TARBALLS}/linux-{series}-rc{rc}.tar.gz")]
    cdn = CDN.format(major=series.split(".")[0])
    sources = [(f"{cdn}/linux-${{_basekernel}}.tar.xz", f"{cdn}/linux-{series}.tar.xz")]
    if pkgver != f"{series}.0":
        sources.append((f"{cdn}/patch-${{pkgver}}.xz", f"{cdn}/patch-{pkgver}.xz"))
    return sources


def _with_eol(finish, reason):
    """finish() that also marks the result as the series' last release."""
    return lambda status, **details: finish(status, eol=True, reason=reason, **details)


def source_entries(text):
    """The source=() entries in order, without comments."""
    block = re.search(r"^source=\((.*?)^\)", text, re.S | re.M).group(1)
    return [line.strip() for line in block.splitlines() if line.strip() and not line.strip().startswith("#")]


def checksums(text):
    block = re.search(r"^sha256sums=\((.*?)\)", text, re.S | re.M).group(1)
    return re.findall(r"'([0-9a-f]{64}|SKIP)'", block)


def set_checksums(text, sums):
    body = "sha256sums=(" + "\n            ".join(f"'{s}'" for s in sums) + ")"
    return re.sub(r"^sha256sums=\(.*?\)", lambda _m: body, text, count=1, flags=re.S | re.M)


def bump(text, pkgver, sources, sums):
    """The PKGBUILD moved to pkgver, with pkgrel 1 and its release's sources.

    Those are what source=() lists before config, the first of our own.
    """
    rc = pkgver.partition("rc")[2]
    if re.search(r"^_rc=", text, re.M):
        text = re.sub(r"^_rc=\S*$", f"_rc={'rc' + rc if rc else ''}", text, count=1, flags=re.M)
    elif rc:
        raise SystemExit("PKGBUILD: no _rc= for a release candidate")
    text = re.sub(r"^pkgver=\S+$", f"pkgver={pkgver}", text, count=1, flags=re.M)
    text = re.sub(r"^pkgrel=\S+$", "pkgrel=1", text, count=1, flags=re.M)
    own = source_entries(text).index("config")
    head = "source=(" + "\n        ".join([*sources, "config"]) + "\n"
    text = re.sub(r"^source=\(.*?^\s*config\n", lambda _m: head, text, count=1, flags=re.S | re.M)
    return set_checksums(text, [*sums, *checksums(text)[own:]])


def drop_patch(text, name):
    """The PKGBUILD without one patch in source=() and its checksum."""
    entries = source_entries(text)
    index = entries.index(name)
    sums = checksums(text)
    del sums[index]
    text = re.sub(rf"^[ \t]+{re.escape(name)}\n", "", text, count=1, flags=re.M)
    return set_checksums(text, sums)


def applies(tree, patch, reverse=False):
    command = ["patch", "-p1", "--dry-run", "-s", "-f"] + (["-R"] if reverse else ["-N"])
    with open(patch, "rb") as data:
        return subprocess.run(command, cwd=tree, stdin=data, capture_output=True).returncode == 0


def upstreamed_patches(tree, patches):
    """The patches the new release already contains, in source=() order.

    They are applied one after another, as prepare() does, because a patch
    is written on top of the ones before it: on a bare tree its context would
    not match either way. One that does not apply but reverses is already in
    the kernel. One that does neither by dry run is applied for real all the
    same: --dry-run writes nothing, so a patch that creates a file and changes
    it further down (0001-steam-deck.patch) never fits it. The first that
    really does not apply stops the search; prepare() then fails on it and
    names it.
    """
    found = []
    for patch in patches:
        if applies(tree, patch):
            with open(patch, "rb") as data:
                subprocess.run(["patch", "-p1", "-N", "-s"], cwd=tree, stdin=data, check=True)
        elif applies(tree, patch, reverse=True):
            found.append(patch)
        else:
            with open(patch, "rb") as data:
                done = subprocess.run(["patch", "-p1", "-N", "-s", "-f"], cwd=tree, stdin=data,
                                      capture_output=True).returncode == 0
            if not done:
                break
    return found


def added_blocks(patch):
    """(file, lines) of each run of lines a patch adds, without its indentation."""
    blocks, target, block, old, new = [], None, [], 0, 0
    with open(patch, encoding="utf-8", errors="replace") as text:
        for line in text:
            in_hunk = old > 0 or new > 0
            if in_hunk and line.startswith("+"):
                new -= 1
                block.append(line[1:])
                continue
            if block:
                blocks.append((target, normalized(block)))
                block = []
            if in_hunk:
                if not line.startswith("\\"):
                    old -= 1
                    new -= not line.startswith("-")
            elif line.startswith("+++ "):
                target = line[4:].split("\t")[0].strip().partition("/")[2]
            elif target and (header := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
                old, new = (int(count or 1) for count in header.groups())
            else:
                # A commit message may quote a hunk: only one under +++ counts.
                target = None
    if block:
        blocks.append((target, normalized(block)))
    return [(target, lines) for target, lines in blocks if lines]


def normalized(lines):
    return [" ".join(line.split()) for line in lines if line.strip()]


def contains(tree, name, block):
    path = os.path.join(tree, name)
    if not os.path.isfile(path):
        return False
    with open(path, encoding="utf-8", errors="replace") as text:
        lines = normalized(text)
    return any(lines[i : i + len(block)] == block for i in range(len(lines) - len(block) + 1))


def absorbed_files(old_tree, new_tree, patch):
    """The files where the new release has lines the patch adds and the old one lacked.

    Lines both releases have are the patch repeating existing code.
    """
    return sorted({
        name for name, block in added_blocks(patch)
        if contains(new_tree, name, block) and not contains(old_tree, name, block)
    })


def failure_reasons(output):
    """The lines of a makepkg run that say why it failed.

    patch does not name the file it fails on, so each failure is preceded by
    the "Applying patch" line prepare() printed before it.
    """
    reasons, applying = [], None
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("Applying "):
            applying = line
        elif re.search(r"FAILED|can't find file|Reversed|did not survive|ERROR", line):
            if applying and applying not in reasons:
                reasons.append(applying)
            reasons.append(line)
    return reasons[:30]


def prepare_tree(workdir, tarball, stable_patch=None):
    """A release's kernel tree: the tarball, with the stable patch when it has one."""
    with tarfile.open(tarball) as archive:
        archive.extractall(workdir, filter="tar")
    tree = os.path.join(workdir, sorted(os.listdir(workdir))[0])
    if stable_patch:
        # Decompressed here: given as stdin, an lzma file hands patch its raw,
        # still compressed, descriptor.
        with lzma.open(stable_patch) as data:
            subprocess.run(["patch", "-p1", "-s"], cwd=tree, input=data.read(), check=True)
    return tree


def download(sources, cache):
    """The cached files of a release's sources, fetched when missing."""
    paths = []
    for _entry, url in sources:
        name = url.rsplit("/", 1)[1]
        path = os.path.join(cache, name)
        if not os.path.exists(path):
            log(f"downloading {name}")
            data = fetch(url)
            with open(path + ".part", "wb") as out:
                out.write(data)
            os.replace(path + ".part", path)
        paths.append(path)
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="the big-kernel repository")
    parser.add_argument("--kernel", required=True, help="the series' directory: linux-big73")
    parser.add_argument("--cache", default=os.path.expanduser("~/.cache/big-kernel"), help="downloads")
    parser.add_argument("--result", default="bump-result.json")
    parser.add_argument("--releases", help="a releases.json to use instead of kernel.org's")
    parser.add_argument("--no-prepare", action="store_true", help="skip makepkg -o")
    args = parser.parse_args()

    # Before any early return: the workflow caches this directory, and a run
    # with nothing to download must still leave it there.
    os.makedirs(args.cache, exist_ok=True)
    if not re.fullmatch(r"linux-big[0-9]+", args.kernel):
        raise SystemExit(f"--kernel: expected linux-bigNN, got {args.kernel!r}")
    pkgbuild = os.path.join(args.root, args.kernel, "PKGBUILD")
    text = open(pkgbuild, encoding="utf-8").read()
    current = pkgbuild_value(text, "pkgver")
    series = pkgbuild_value(text, "_basekernel")

    def finish(status, **details):
        result = {"status": status, "kernel": args.kernel, "series": series, "from": current, **details}
        json.dump(result, open(args.result, "w", encoding="utf-8"), indent=2)
        log(json.dumps(result, indent=2))
        return 0

    releases = json.load(open(args.releases)) if args.releases else json.loads(fetch(RELEASES_URL))
    latest, eol = latest_in_series(releases, series)
    latest = latest and pkgver_of(latest)
    reason = f"kernel.org lists {series} as end of life"
    # A series' last release is published already marked end of life (7.2.15
    # on 2026-11-01): it is still taken, then the end of life is reported.
    newer = latest is not None and version_key(latest) > version_key(current)
    if latest is None or (eol and not newer):
        return finish("eol", to=latest, reason=reason)
    if not newer:
        return finish("current", to=latest)
    if eol:
        finish = _with_eol(finish, reason)
    log(f"{args.kernel} {current} -> {latest}")

    sources = release_sources(series, latest)
    downloads = download(sources, args.cache)
    sums = [hashlib.sha256(open(path, "rb").read()).hexdigest() for path in downloads]

    original = text
    text = bump(text, latest, [entry for entry, _url in sources], sums)

    kernel_dir = os.path.dirname(pkgbuild)
    dropped = []
    with tempfile.TemporaryDirectory() as workdir, tempfile.TemporaryDirectory() as old_workdir:
        tree = prepare_tree(workdir, *downloads)
        patches = [os.path.join(kernel_dir, e) for e in source_entries(text) if e.endswith(".patch")]
        # Before upstreamed_patches(), which applies the series to the tree.
        # The comparison only reports: without the old release the bump goes on.
        absorbed = None
        try:
            old_tree = prepare_tree(old_workdir, *download(release_sources(series, current), args.cache))
        except OLD_RELEASE_ERRORS as error:
            log(f"{current} not usable ({error}): not compared with {latest}")
        else:
            absorbed = {os.path.basename(patch): absorbed_files(old_tree, tree, patch) for patch in patches}
        for patch in upstreamed_patches(tree, patches):
            log(f"{os.path.basename(patch)}: already in {latest}, dropped")
            dropped.append(os.path.basename(patch))
    if absorbed is not None:
        absorbed = {name: files for name, files in absorbed.items() if files and name not in dropped}
    # Kept to put the series back when prepare() fails: the workflow goes on
    # to commit other changes, and a pull --rebase refuses a dirty tree.
    removed = {}
    for name in dropped:
        text = drop_patch(text, name)
        path = os.path.join(kernel_dir, name)
        with open(path, "rb") as data:
            removed[path] = data.read()
        os.remove(path)
    with open(pkgbuild, "w", encoding="utf-8") as out:
        out.write(text)

    if args.no_prepare:
        return finish("bumped", to=latest, dropped=dropped, absorbed=absorbed, prepared=False)

    # prepare() applies every patch and checks every required option. SRCDEST:
    # makepkg downloads into the cache, not the directory the workflow commits.
    run = subprocess.run(
        ["makepkg", "--nobuild", "--nocheck", "--syncdeps", "--noconfirm", "--noprogressbar", "--cleanbuild"],
        check=False,
        cwd=kernel_dir,
        env={**os.environ, "SRCDEST": os.path.abspath(args.cache)},
        capture_output=True,
        text=True,
    )
    shutil.rmtree(os.path.join(kernel_dir, "src"), ignore_errors=True)
    if run.returncode != 0:
        with open(pkgbuild, "w", encoding="utf-8") as out:
            out.write(original)
        for path, data in removed.items():
            with open(path, "wb") as out:
                out.write(data)
        return finish("failed", to=latest, dropped=dropped, absorbed=absorbed, reasons=failure_reasons(run.stdout + run.stderr))
    return finish("bumped", to=latest, dropped=dropped, absorbed=absorbed, prepared=True)


if __name__ == "__main__":
    sys.exit(main())
