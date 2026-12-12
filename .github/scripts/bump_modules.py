#!/usr/bin/env python3
"""Move the modules built from GitHub sources to their newest upstream version.

A module PKGBUILD with _upstream=OWNER/REPO follows that repository, as
_follow says: "release", its latest release that is not a pre-release;
"tag", its highest version tag; "commit", the newest commit of its default
branch. When that is not _ref, this script writes the new _ref and pkgver
(and _submodule_ref, the commit the new _ref pins at _submodule) into the
PKGBUILD of every series, and refreshes sha256sums with makepkg -g. The
workflow commits that, and the module watcher (watch_manjaro.py) sees each
series' module behind its PKGBUILD and sends it to be built.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watch_manjaro as watch  # noqa: E402

API = "https://api.github.com/repos/"

# What lands in the PKGBUILD comes from GitHub, and the CI builds and signs
# that PKGBUILD: anything but these shapes, a quote or a line break for one,
# could change what it runs.
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
TAG = re.compile(r"v?[0-9][0-9A-Za-z.]*(?:-[0-9A-Za-z.]+)?")
COMMIT = re.compile(r"[0-9a-f]{40}")
SUBMODULE_PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*")
SUMS = re.compile(r"^sha256sums=\([^)]*\)", re.MULTILINE)


def api(path):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": watch.USER_AGENT}
    token = os.environ.get("GITHUB_TOKEN")
    if token:  # the repositories are public: a token only raises the rate limit
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(API + path, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def tag_version(tag):
    """pkgver for a version tag: v0.5.8-ogc1 -> 0.5.8.ogc1."""
    if not TAG.fullmatch(tag):
        raise SystemExit(f"refusing tag {tag!r}: not a version")
    return tag.removeprefix("v").replace("-", ".")


def version_key(tag):
    """Orders version tags as versions: 0.10.5 after 0.9.2."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"[.-]", tag.removeprefix("v"))]


def newest(upstream, follow, get=api):
    """(_ref, pkgver) of the newest version of upstream."""
    if not REPOSITORY.fullmatch(upstream):
        raise SystemExit(f"refusing _upstream={upstream!r}")
    if follow == "release":
        tag = get(f"{upstream}/releases/latest")["tag_name"]
        return tag, tag_version(tag)
    if follow == "tag":
        tags = [t["name"] for t in get(f"{upstream}/tags?per_page=100") if TAG.fullmatch(t["name"])]
        if not tags:
            raise SystemExit(f"{upstream}: no version tag")
        tag = max(tags, key=version_key)
        return tag, tag_version(tag)
    if follow == "commit":
        commit = get(f"{upstream}/commits?per_page=1")[0]
        sha, date = commit["sha"], commit["commit"]["committer"]["date"]
        if not COMMIT.fullmatch(sha):
            raise SystemExit(f"{upstream}: refusing commit {sha!r}")
        # 2026-11-15T09:20:40Z -> 20261115; commit_pkgver keeps it rising.
        match = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T\d\d:\d\d:\d\dZ", date)
        if not match:
            raise SystemExit(f"{upstream}: refusing commit date {date!r}")
        return sha, "".join(match.groups())
    raise SystemExit(f"{upstream}: _follow={follow!r} is not release, tag or commit")


def commit_pkgver(date, old):
    """pkgver for a commit of date: the date, or old's next on the same day.

    20261211 after 20261210; 20261211.1 after 20261211, as pacman must see
    every new commit as an upgrade.
    """
    day, _, count = old.partition(".")
    if day != date:
        return date
    return f"{date}.{int(count or 0) + 1}"


def submodule_ref(upstream, path, ref, get=api):
    """The commit upstream pins at path, at ref."""
    if not SUBMODULE_PATH.fullmatch(path):
        raise SystemExit(f"refusing _submodule={path!r}")
    sha = get(f"{upstream}/contents/{path}?ref={ref}")["sha"]
    if not COMMIT.fullmatch(sha):
        raise SystemExit(f"{upstream}: refusing submodule commit {sha!r}")
    return sha


def followed(root):
    """{module: its directories, one per series} for the modules with _upstream."""
    modules = {}
    for kernel_pkg in watch.kernel_packages(root):
        for module in watch.MODULES:
            directory = watch.module_package(kernel_pkg, module)
            path = os.path.join(root, directory, "PKGBUILD")
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as source:
                if re.search(r"^_upstream=", source.read(), re.MULTILINE):
                    modules.setdefault(module, []).append(directory)
    return modules


def set_value(text, key, value):
    """text with its one key=... line set to value."""
    pattern = re.compile(rf"^{key}=.*$", re.MULTILINE)
    if len(pattern.findall(text)) != 1:
        raise SystemExit(f"expected one {key}= line")
    return pattern.sub(lambda _m: f"{key}={value}", text)


def makepkg_sums(directory):
    """The sha256sums array makepkg computes for the sources of directory."""
    output = subprocess.run(
        ["makepkg", "-g"], cwd=directory, capture_output=True, encoding="utf-8", check=True, timeout=900,
    ).stdout
    match = SUMS.search(output)
    if not match:
        raise SystemExit(f"{directory}: makepkg -g printed no sha256sums")
    return match.group(0)


def bump(root, get=api, sums=makepkg_sums):
    """Move every followed module that is behind; what changed."""
    results = []
    for module, directories in followed(root).items():
        texts = {}
        for directory in directories:
            with open(os.path.join(root, directory, "PKGBUILD"), encoding="utf-8") as source:
                texts[directory] = source.read()
        where = directories[0]
        first = texts[where]
        upstream = watch.text_value(first, "_upstream", where)
        old = watch.text_value(first, "pkgver", where)
        follow = watch.text_value(first, "_follow", where)
        ref, pkgver = newest(upstream, follow, get)
        if ref == watch.text_value(first, "_ref", where):
            watch.log(f"{module} {old}: {upstream} has nothing newer")
            continue
        if follow == "commit":
            pkgver = commit_pkgver(pkgver, old)
        values = {"_ref": ref, "pkgver": pkgver}
        if re.search(r"^_submodule=", first, re.MULTILINE):
            values["_submodule_ref"] = submodule_ref(upstream, watch.text_value(first, "_submodule", where), ref, get)
        for directory, text in texts.items():
            for key, value in values.items():
                text = set_value(text, key, value)
            path = os.path.join(root, directory, "PKGBUILD")
            # makepkg -g reads the new sources from the file itself.
            with open(path, "w", encoding="utf-8") as out:
                out.write(text)
            new_sums = sums(os.path.join(root, directory))
            with open(path, "w", encoding="utf-8") as out:
                out.write(SUMS.sub(lambda _m, s=new_sums: s, text, count=1))
        watch.log(f"{module}: {old} -> {pkgver} ({upstream} {ref})")
        results.append({"module": module, "from": old, "to": pkgver, "upstream": upstream, "ref": ref,
                        "directories": directories})
    return results


def main():
    parser = argparse.ArgumentParser(description="Move the modules built from GitHub sources to their newest upstream version.")
    parser.add_argument("--root", default=".", help="the big-kernel repository")
    parser.add_argument("--result", help="write what changed here, as JSON")
    args = parser.parse_args()
    results = bump(args.root)
    if args.result:
        with open(args.result, "w", encoding="utf-8") as out:
            json.dump(results, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
