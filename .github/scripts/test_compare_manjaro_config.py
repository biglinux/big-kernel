"""Scenarios the Manjaro config comparison must get right, against a simulated mirror.

Run from the repository root: python3 -m unittest discover -s .github/scripts
"""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from unittest import mock

import compare_manjaro_config as compare

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

MANJARO_CONFIG = """\
#
# Automatically generated file; DO NOT EDIT.
#
CONFIG_CC_VERSION_TEXT="gcc (GCC) 16.2.1 20260810"
CONFIG_CC_IS_GCC=y
CONFIG_GCC_VERSION=160201
CONFIG_LTO_NONE=y
CONFIG_RUST=y
CONFIG_DEFAULT_HOSTNAME="manjaro"
# CONFIG_SCHED_BORE is not set
CONFIG_ZRAM=m
"""

OURS_CONFIG = """\
CONFIG_CC_VERSION_TEXT="clang version 23.1.7"
CONFIG_CC_IS_CLANG=y
CONFIG_CLANG_VERSION=230107
CONFIG_LTO_CLANG_THIN=y
# CONFIG_RUST is not set
CONFIG_DEFAULT_HOSTNAME="biglinux"
CONFIG_SCHED_BORE=y
CONFIG_ZRAM=m
"""

DELTA = """\
# Intended differences.

CONFIG_RUST\ty\tn\tno Rust with BTF and ThinLTO
CONFIG_DEFAULT_HOSTNAME\t"manjaro"\t"biglinux"\tBigLinux's name
CONFIG_SCHED_BORE\tn\ty\tBORE scheduler
"""


class Config(unittest.TestCase):
    def test_reads_values_and_unset(self):
        text = '# CONFIG_A is not set\nCONFIG_B=y\nCONFIG_C="x y"\nCONFIG_D=0x10\n# a comment\n\n'
        self.assertEqual(compare.read_config(text), {"CONFIG_A": "n", "CONFIG_B": "y", "CONFIG_C": '"x y"', "CONFIG_D": "0x10"})


class Differences(unittest.TestCase):
    def test_absent_symbol_counts_as_unset(self):
        found = compare.differences({"CONFIG_A": "y", "CONFIG_B": "n"}, {"CONFIG_C": "m"})
        self.assertEqual(found, {"CONFIG_A": ("y", "n"), "CONFIG_C": ("n", "m")})

    def test_toolchain_symbols_left_out(self):
        # Each differs between Manjaro's linux73 and linux74 (GCC) and linux-big's (Clang).
        for symbol in ("CC_VERSION_TEXT", "CC_HAS_NAMED_AS", "CC_IS_GCC", "CC_OPT_NO_ADDRSIG", "CC_NO_ARRAY_BOUNDS",
                       "CC_IMPLICIT_FALLTHROUGH", "GCC_VERSION", "CLANG_VERSION", "AS_IS_LLVM", "AS_VERSION",
                       "LD_IS_LLD", "LD_OPT_NO_WARN_RWX_SEGMENTS", "LLD_VERSION", "RUSTC_VERSION_TEXT",
                       "RUSTC_CLANG_LLVM_COMPATIBLE", "BINDGEN_VERSION_TEXT", "PAHOLE_HAS_BTF_TAG", "LTO",
                       "LTO_NONE", "LTO_CLANG_THIN", "HAS_LTO_CLANG", "AUTOFDO_CLANG",
                       "HAVE_CFI_ICALL_NORMALIZE_INTEGERS_RUSTC", "HAVE_KMSAN_COMPILER"):
            with self.subTest(symbol=symbol):
                self.assertEqual(compare.differences({f"CONFIG_{symbol}": "y"}, {}), {})

    def test_lookalike_choices_still_compared(self):
        for symbol in ("CC_OPTIMIZE_FOR_SIZE", "ARCH_WANT_COMPAT_IPC_PARSE_VERSION", "CFI", "FTRACE_MCOUNT_USE_CC",
                       "X86_X32_ABI", "LOCALVERSION", "RUST"):
            with self.subTest(symbol=symbol):
                self.assertEqual(compare.differences({f"CONFIG_{symbol}": "y"}, {}), {f"CONFIG_{symbol}": ("y", "n")})


class Delta(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.work.name, "config.manjaro-delta")

    def tearDown(self):
        self.work.cleanup()

    def read(self, text):
        with open(self.path, "w", encoding="utf-8") as out:
            out.write(text)
        return compare.read_delta(self.path)

    def test_reads_one_difference_per_line(self):
        known = self.read(DELTA)
        self.assertEqual(sorted(known), ["CONFIG_DEFAULT_HOSTNAME", "CONFIG_RUST", "CONFIG_SCHED_BORE"])
        self.assertEqual(known["CONFIG_DEFAULT_HOSTNAME"][0], ('"manjaro"', '"biglinux"'))

    def test_bad_line_names_its_number(self):
        for line in ("CONFIG_RUST y n spaces, not tabs", "CONFIG_RUST\ty\tn", "CONFIG_RUST\ty\tn\t ", "RUST\ty\tn\twhy",
                     "CONFIG_RUST\ty\tn\twhy\textra"):
            with self.subTest(line=line), self.assertRaises(SystemExit) as raised:
                self.read(f"# header\n\n{line}\n")
            self.assertIn(f"{self.path}:3:", str(raised.exception.code))

    def test_duplicate_symbol_names_second_line(self):
        with self.assertRaises(SystemExit) as raised:
            self.read(DELTA + "CONFIG_RUST\ty\tm\tagain\n")
        self.assertIn(f"{self.path}:6:", str(raised.exception.code))

    def test_missing_file_lists_nothing(self):
        self.assertEqual(compare.read_delta(self.path), {})

    def test_repository_delta_files_parse(self):
        found = 0
        for entry in os.listdir(ROOT):
            path = os.path.join(ROOT, entry, compare.DELTA)
            if re.fullmatch(r"linux-big[0-9]+", entry) and os.path.isfile(path):
                with self.subTest(path=path):
                    self.assertTrue(compare.read_delta(path))
                found += 1
        self.assertGreater(found, 0)


class Compare(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.work.name, "config.manjaro-delta")
        with open(self.path, "w", encoding="utf-8") as out:
            out.write(DELTA)
        self.known = compare.read_delta(self.path)

    def tearDown(self):
        self.work.cleanup()

    def run_compare(self, ours):
        return compare.compare(compare.read_config(MANJARO_CONFIG), compare.read_config(ours), self.known)

    def test_matching_line_makes_difference_known(self):
        self.assertEqual(self.run_compare(OURS_CONFIG), ([], []))

    def test_moved_value_new_and_stale(self):
        new, stale = self.run_compare(OURS_CONFIG.replace("CONFIG_SCHED_BORE=y", "CONFIG_SCHED_BORE=m"))
        self.assertEqual(new, [("CONFIG_SCHED_BORE", "n", "m")])
        self.assertEqual(stale, ["CONFIG_SCHED_BORE\tn\ty\tBORE scheduler"])

    def test_vanished_difference_makes_line_stale(self):
        new, stale = self.run_compare(OURS_CONFIG.replace('"biglinux"', '"manjaro"'))
        self.assertEqual(new, [])
        self.assertEqual(stale, ['CONFIG_DEFAULT_HOSTNAME\t"manjaro"\t"biglinux"\tBigLinux\'s name'])

    def test_unlisted_difference_is_new(self):
        new, stale = self.run_compare(OURS_CONFIG.replace("CONFIG_ZRAM=m", "CONFIG_ZRAM=y"))
        self.assertEqual((new, stale), ([("CONFIG_ZRAM", "m", "y")], []))


class Issue(unittest.TestCase):
    def test_issue_names_version_and_resolutions(self):
        report = compare.issue("linux-big73", "linux73", "7.3.9-2", [("CONFIG_ZRAM", "m", "y")], ["CONFIG_X\tn\ty\twhy"])
        self.assertEqual(report["title"], "linux-big73: config differs from Manjaro's linux73")
        body = report["body"]
        self.assertIn("```\nCONFIG_ZRAM\tm\ty\n```", body)
        self.assertIn("```\nCONFIG_X\tn\ty\twhy\n```", body)
        self.assertIn("`linux-big73/config`", body)
        self.assertIn("`linux-big73/config.manjaro-delta`", body)

    def test_backticks_stay_inside_block(self):
        body = compare.issue("linux-big73", "linux73", "7.3.9-2", [("CONFIG_X", '"a```b"', "n")], [])["body"]
        self.assertIn('````\nCONFIG_X\t"a```b"\tn\n````', body)


def package(files=(), links=()):
    """A .pkg.tar.zst holding these (path, bytes) files and (path, target) symbolic links."""
    with tempfile.TemporaryDirectory() as staging:
        for path, _target in [*files, *links]:
            os.makedirs(os.path.dirname(os.path.join(staging, path)), exist_ok=True)
        for path, data in files:
            with open(os.path.join(staging, path), "wb") as out:
                out.write(data)
        for path, target in links:
            os.symlink(target, os.path.join(staging, path))
        archive = os.path.join(staging, "package.pkg.tar.zst")
        subprocess.run(["tar", "--zstd", "-cf", archive, "-C", staging, "usr"], check=True, timeout=60)
        with open(archive, "rb") as data:
            return data.read()


def database(entries):
    """A pacman repository database of these {name: {FIELD: value}}."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, fields in entries.items():
            desc = "".join(f"%{key}%\n{value}\n\n" for key, value in {"NAME": name, **fields}.items()).encode()
            info = tarfile.TarInfo(f"{name}-{fields.get('VERSION', '')}/desc")
            info.size = len(desc)
            archive.addfile(info, io.BytesIO(desc))
    return buffer.getvalue()


BUILD = "usr/lib/modules/7.3.9-2-MANJARO/build"


class Main(unittest.TestCase):
    """A whole run against a mirror that has linux73-headers 7.3.9-2 and no linux72."""

    FILENAME = "linux73-headers-7.3.9-2-x86_64.pkg.tar.zst"
    CORE_DB = f"{compare.MANJARO_CORE}/core.db"
    PACKAGE_URL = f"{compare.MANJARO_CORE}/{FILENAME}"

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        base = self.work.name
        self.root, self.cache = os.path.join(base, "repo"), os.path.join(base, "cache")
        self.result = os.path.join(base, "result.json")
        for kernel in ("linux-big72", "linux-big73"):
            os.makedirs(os.path.join(self.root, kernel))
            for name, text in (("PKGBUILD", ""), ("config", OURS_CONFIG)):
                with open(os.path.join(self.root, kernel, name), "w", encoding="utf-8") as out:
                    out.write(text)
        self.write_delta(DELTA)
        self.serve(package([(f"{BUILD}/.config", MANJARO_CONFIG.encode())]))

    def tearDown(self):
        self.work.cleanup()

    def write_delta(self, text):
        with open(os.path.join(self.root, "linux-big73", compare.DELTA), "w", encoding="utf-8") as out:
            out.write(text)

    def serve(self, data, sha256=None):
        self.sha256 = sha256 or hashlib.sha256(data).hexdigest()
        entry = {"VERSION": "7.3.9-2", "FILENAME": self.FILENAME, "SHA256SUM": self.sha256}
        self.mirror = {self.CORE_DB: database({"linux73-headers": entry, "linux73": {"VERSION": "7.3.9-2"}}),
                       self.PACKAGE_URL: data}

    def fetch(self, url):
        self.fetched.append(url)
        if url not in self.mirror:
            raise urllib.error.URLError("timed out")
        return self.mirror[url]

    def run_compare(self):
        self.fetched = []
        argv = ["compare_manjaro_config.py", "--root", self.root, "--cache", self.cache, "--result", self.result]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(compare.watch, "fetch", self.fetch), \
                mock.patch.object(compare.watch, "log", lambda _message: None):
            self.assertEqual(compare.main(), 0)
        with open(self.result, encoding="utf-8") as result:
            return json.load(result)

    def assert_refused(self, named):
        with self.assertRaises(SystemExit) as raised:
            self.run_compare()
        self.assertIn(named, str(raised.exception.code))
        self.assertFalse(os.path.exists(self.result))

    def test_clean_series_has_no_body(self):
        # linux-big72 is not in the result: a series Manjaro does not build is not clean.
        self.assertEqual(self.run_compare(), [{"title": "linux-big73: config differs from Manjaro's linux73", "body": None}])

    def test_new_and_stale_make_one_issue(self):
        self.write_delta(DELTA.replace("CONFIG_SCHED_BORE\tn\ty", "CONFIG_SCHED_BORE\tn\tm"))
        issues = self.run_compare()
        self.assertEqual([issue["title"] for issue in issues], ["linux-big73: config differs from Manjaro's linux73"])
        self.assertIn("CONFIG_SCHED_BORE\tn\ty\n", issues[0]["body"])
        self.assertIn("CONFIG_SCHED_BORE\tn\tm\tBORE scheduler\n", issues[0]["body"])

    def test_unbuilt_series_skipped(self):
        self.run_compare()
        self.assertEqual(self.fetched, [self.CORE_DB, self.PACKAGE_URL])

    def test_second_run_fetches_only_database(self):
        first = self.run_compare()
        self.assertEqual(self.run_compare(), first)
        self.assertEqual(self.fetched, [self.CORE_DB])

    def test_replaced_package_downloaded_again(self):
        # Guards: regression: core.db can list another package under the same file name.
        self.run_compare()
        self.serve(package([(f"{BUILD}/.config", MANJARO_CONFIG.replace("CONFIG_ZRAM=m", "CONFIG_ZRAM=y").encode())]))
        issues = self.run_compare()
        self.assertEqual(self.fetched, [self.CORE_DB, self.PACKAGE_URL])
        self.assertIn("CONFIG_ZRAM\ty\tm\n", issues[0]["body"])

    def test_sha256_mismatch_refused(self):
        self.serve(self.mirror[self.PACKAGE_URL], sha256="0" * 64)
        self.assert_refused(self.PACKAGE_URL)
        self.assertEqual(os.listdir(self.cache), [])

    def test_package_without_usable_config_refused(self):
        # Guards: security refusal: tar writes only to stdout, so a link reaches nothing on the runner.
        for files, links in (
            ([(f"{BUILD}/Makefile", b"all:\n")], ()),
            ((), [(f"{BUILD}/.config", "/etc/passwd")]),
            ([(f"{BUILD}/.config", b"CONFIG_X=\xff\n")], ()),
        ):
            with self.subTest(files=files, links=links):
                self.serve(package(files, links))
                self.assert_refused(self.FILENAME)
                self.assertEqual(os.listdir(self.cache), [])

    def test_unusable_version_refused(self):
        # Guards: security refusal: the version goes into an issue title and body.
        data = self.mirror[self.PACKAGE_URL]
        for version in (None, "", "7.3.9-2 [notes](https://example.org)", "7.3.9"):
            with self.subTest(version=version):
                entry = {"FILENAME": self.FILENAME, "SHA256SUM": hashlib.sha256(data).hexdigest()}
                if version is not None:
                    entry["VERSION"] = version
                self.mirror[self.CORE_DB] = database({"linux73-headers": entry})
                self.assert_refused("linux73-headers")

    def test_unreachable_mirror_names_address(self):
        self.mirror = {}
        self.assert_refused(self.CORE_DB)

    def test_bad_delta_line_stops_run(self):
        self.write_delta(DELTA + "CONFIG_ZRAM m y no tabs\n")
        self.assert_refused(f"{compare.DELTA}:6:")
        self.assertEqual(self.fetched, [self.CORE_DB])

    def test_unlisted_configs_leave_cache(self):
        # Guards: regression: --cache may name a directory that holds other files.
        os.makedirs(os.path.join(self.cache, "notes"))
        for name in ("0" * 64 + ".config", "0" * 64 + ".config.part", "todo.txt"):
            with open(os.path.join(self.cache, name), "w", encoding="utf-8") as out:
                out.write(MANJARO_CONFIG)
        self.run_compare()
        self.assertEqual(sorted(os.listdir(self.cache)), sorted([self.sha256 + ".config", "notes", "todo.txt"]))


if __name__ == "__main__":
    unittest.main()
