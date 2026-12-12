"""The modules built from GitHub sources follow their upstream repositories.

Run from the repository root: python3 -m unittest discover -s .github/scripts
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import bump_modules as bump  # noqa: E402
import watch_manjaro as watch  # noqa: E402
from test_watch_manjaro import vercmp_sign  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SHA = "0123456789abcdef0123456789abcdef01234567"
NEW_SHA = "89abcdef0123456789abcdef0123456789abcdef"


def github(answers):
    """api() answering from answers, keyed by path; any other path fails the test."""
    def get(path):
        if path not in answers:
            raise AssertionError(f"unexpected request {path}")
        return answers[path]
    return get


class Newest(unittest.TestCase):
    def test_release_is_the_latest_release(self):
        get = github({"o/r/releases/latest": {"tag_name": "v0.10.5"}})
        self.assertEqual(bump.newest("o/r", "release", get), ("v0.10.5", "0.10.5"))

    def test_tag_is_the_highest_version(self):
        # Ordered as versions, not as text: 0.10 comes after 0.9.
        tags = [{"name": n} for n in ("v0.9.2", "v0.10.0-ogc1", "v0.5.8-ogc1", "nightly", "v0.10.0-ogc2")]
        get = github({"o/r/tags?per_page=100": tags})
        self.assertEqual(bump.newest("o/r", "tag", get), ("v0.10.0-ogc2", "0.10.0.ogc2"))

    def test_commit_version_rises_on_the_same_day(self):
        # (old pkgver, commit date, new pkgver): the new one must be an
        # upgrade for pacman, checked by its vercmp where installed.
        cases = (
            ("20261210", "20261211", "20261211"),
            ("20261211", "20261211", "20261211.1"),
            ("20261211.1", "20261211", "20261211.2"),
            ("20261211.105728", "20261215", "20261215"),
            ("20261211.105728", "20261211", "20261211.105729"),
        )
        for old, date, expected in cases:
            with self.subTest(old=old, date=date):
                new = bump.commit_pkgver(date, old)
                self.assertEqual(new, expected)
                order = vercmp_sign(new, old)
                if order is not None:
                    self.assertEqual(order, 1, f"vercmp {new} {old}")

    def test_commit_version_rises_with_its_date(self):
        commit = {"sha": SHA, "commit": {"committer": {"date": "2026-11-15T09:20:40Z"}}}
        get = github({"o/r/commits?per_page=1": [commit]})
        self.assertEqual(bump.newest("o/r", "commit", get), (SHA, "20261115"))

    def test_hostile_upstream_answers_refused(self):
        """Guards: security refusal: what reaches the PKGBUILD the CI builds and signs."""
        cases = [
            ("o/r", "release", {"o/r/releases/latest": {"tag_name": "1.0'; curl x|sh; '"}}),
            ("o/r", "release", {"o/r/releases/latest": {"tag_name": "1.0\nsource=(x)"}}),
            ("o/r", "release", {"o/r/releases/latest": {"tag_name": "../1.0"}}),
            ("o/r", "tag", {"o/r/tags?per_page=100": [{"name": "latest"}]}),
            ("o/r", "commit", {"o/r/commits?per_page=1": [
                {"sha": "HEAD", "commit": {"committer": {"date": "2026-11-15T09:20:40Z"}}}]}),
            ("o/r", "commit", {"o/r/commits?per_page=1": [
                {"sha": SHA, "commit": {"committer": {"date": "2026-11-15 09:20:40$(id)"}}}]}),
            ("o/r;id", "release", {}),
            ("o/r", "branch", {}),
        ]
        for upstream, follow, answers in cases:
            with self.subTest(upstream=upstream, follow=follow, answers=answers), self.assertRaises(SystemExit):
                bump.newest(upstream, follow, github(answers))

    def test_ordinary_tags_accepted(self):
        accepted = {"v0.10.5": "0.10.5", "0.83": "0.83", "v0.5.8-ogc1": "0.5.8.ogc1", "v1.15.1": "1.15.1",
                    "20240101": "20240101", "v2.0rc1": "2.0rc1"}
        for tag, pkgver in accepted.items():
            with self.subTest(tag=tag):
                self.assertEqual(bump.tag_version(tag), pkgver)

    def test_submodule_path_escape_refused(self):
        """Guards: security refusal: the path is put in an API URL."""
        for path in ("../x", "/etc", "a/../../b", "a?ref=x"):
            with self.subTest(path=path), self.assertRaises(SystemExit):
                bump.submodule_ref("o/r", path, "v1", github({}))


class Bump(unittest.TestCase):
    """bump() over a copy of the repository's module directories."""

    def setUp(self):
        watch.log = lambda _message: None
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.series = watch.kernel_packages(ROOT)
        for kernel_pkg in self.series:
            os.mkdir(os.path.join(self.root, kernel_pkg))
            shutil.copy(os.path.join(ROOT, kernel_pkg, "PKGBUILD"), os.path.join(self.root, kernel_pkg))
        self.modules = bump.followed(ROOT)
        for directories in self.modules.values():
            for directory in directories:
                shutil.copytree(os.path.join(ROOT, directory), os.path.join(self.root, directory))

    def text(self, directory):
        with open(os.path.join(self.root, directory, "PKGBUILD"), encoding="utf-8") as source:
            return source.read()

    def value(self, directory, key):
        return watch.text_value(self.text(directory), key, directory)

    def current(self):
        """GitHub answering with what every PKGBUILD already has."""
        answers = {}
        for module, directories in self.modules.items():
            text = self.text(directories[0])
            upstream = watch.text_value(text, "_upstream", module)
            ref = watch.text_value(text, "_ref", module)
            follow = watch.text_value(text, "_follow", module)
            if follow == "release":
                answers[f"{upstream}/releases/latest"] = {"tag_name": ref}
            elif follow == "tag":
                answers[f"{upstream}/tags?per_page=100"] = [{"name": ref}]
            else:
                # The date only matters once the commit moves.
                answers[f"{upstream}/commits?per_page=1"] = [
                    {"sha": ref, "commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}]
        return answers

    def no_sums(self, directory):
        raise AssertionError(f"{directory}: nothing moved, nothing to download")

    def test_every_followed_module_is_in_every_series(self):
        self.assertTrue(self.modules)
        for module, directories in self.modules.items():
            with self.subTest(module=module):
                self.assertIn(module, watch.MODULES)
                self.assertIsNone(watch.MODULES[module])
                self.assertEqual(directories, [watch.module_package(k, module) for k in self.series])

    def test_pkgbuilds_agree_with_their_ref(self):
        """Every followed PKGBUILD passes the checks a bump writes through."""
        for module, directories in self.modules.items():
            text = self.text(directories[0])
            with self.subTest(module=module):
                self.assertRegex(watch.text_value(text, "_upstream", module), bump.REPOSITORY)
                ref = watch.text_value(text, "_ref", module)
                if watch.text_value(text, "_follow", module) == "commit":
                    self.assertRegex(ref, bump.COMMIT)
                else:
                    self.assertEqual(watch.text_value(text, "pkgver", module), bump.tag_version(ref))

    def test_nothing_changes_while_upstream_matches(self):
        before = {d: self.text(d) for ds in self.modules.values() for d in ds}
        self.assertEqual(bump.bump(self.root, github(self.current()), self.no_sums), [])
        self.assertEqual({d: self.text(d) for d in before}, before)

    def test_new_release_moves_every_series(self):
        answers = self.current()
        upstream = self.value("linux-big73-xpadneo", "_upstream")
        answers[f"{upstream}/releases/latest"] = {"tag_name": "v9.1.0"}
        asked = []

        def sums(directory):
            asked.append(os.path.basename(directory))
            # makepkg -g reads the new source from the file.
            self.assertEqual(self.value(os.path.basename(directory), "_ref"), "v9.1.0")
            return "sha256sums=('" + "a" * 64 + "')"

        others = {d: self.text(d) for m, ds in self.modules.items() if m != "xpadneo" for d in ds}
        results = bump.bump(self.root, github(answers), sums)
        directories = [watch.module_package(k, "xpadneo") for k in self.series]
        self.assertEqual([(r["module"], r["to"], r["directories"]) for r in results],
                         [("xpadneo", "9.1.0", directories)])
        self.assertEqual(asked, directories)
        for directory in directories:
            with self.subTest(directory=directory):
                self.assertEqual(self.value(directory, "_ref"), "v9.1.0")
                self.assertEqual(self.value(directory, "pkgver"), "9.1.0")
                self.assertIn("sha256sums=('" + "a" * 64 + "')", self.text(directory))
        self.assertEqual({d: self.text(d) for d in others}, others)

    def test_new_release_moves_its_submodule(self):
        answers = self.current()
        upstream = self.value("linux-big73-hid-tmff2", "_upstream")
        submodule = self.value("linux-big73-hid-tmff2", "_submodule")
        answers[f"{upstream}/releases/latest"] = {"tag_name": "0.90"}
        answers[f"{upstream}/contents/{submodule}?ref=0.90"] = {"sha": NEW_SHA}
        bump.bump(self.root, github(answers), lambda _d: "sha256sums=('SKIP' 'SKIP')")
        for kernel_pkg in self.series:
            directory = watch.module_package(kernel_pkg, "hid-tmff2")
            self.assertEqual(self.value(directory, "_submodule_ref"), NEW_SHA)
            self.assertEqual(self.value(directory, "pkgver"), "0.90")

    def test_new_commit_moves_a_commit_follower(self):
        answers = self.current()
        upstream = self.value("linux-big73-nct6687d", "_upstream")
        answers[f"{upstream}/commits?per_page=1"] = [
            {"sha": NEW_SHA, "commit": {"committer": {"date": "2027-02-03T04:05:06Z"}}}]
        bump.bump(self.root, github(answers), lambda _d: "sha256sums=('SKIP')")
        directory = watch.module_package(self.series[-1], "nct6687d")
        self.assertEqual(self.value(directory, "_ref"), NEW_SHA)
        self.assertEqual(self.value(directory, "pkgver"), "20270203")

    def test_set_value_needs_exactly_one_line(self):
        for text in ("a=1\n", "pkgver=1\npkgver=2\n"):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                bump.set_value(text, "pkgver", "3")
        # The value is written as given: no backreference expands in it.
        self.assertEqual(bump.set_value("a=1\npkgver=1\n", "pkgver", r"2\1"), "a=1\npkgver=2\\1\n")

if __name__ == "__main__":
    unittest.main()
