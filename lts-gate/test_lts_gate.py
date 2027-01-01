"""What lts_gate decides from the repositories and from the VM's console.

Run from the repository root: python3 -m unittest discover -s lts-gate
"""

import html
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import lts_gate as gate  # noqa: E402
import watch_manjaro  # noqa: E402


def database(branch, packages):
    """A repository database holding PACKAGES ({name: (version, depends)})."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as db:
        for name, (version, depends) in packages.items():
            desc = (
                f"%FILENAME%\n{name}-{version}-x86_64.pkg.tar.zst\n\n%NAME%\n{name}\n\n"
                f"%VERSION%\n{version}\n\n%SHA256SUM%\n{'0' * 64}\n\n"
            )
            if depends:
                desc += "%DEPENDS%\n" + "\n".join(depends) + "\n\n"
            info = tarfile.TarInfo(f"{name}-{version}/desc")
            info.size = len(desc.encode())
            db.addfile(info, io.BytesIO(desc.encode()))
    return gate.parse_db(branch, data.getvalue())


# The long-term series as stable has it: 7.3.8-1 and its modules (7030801).
STABLE = {
    "linux-big-lts": ("7.3-1", ["linux-big73"]),
    "linux-big-lts-zfs": ("7.3-1", ["linux-big73-zfs"]),
    "linux-big73": ("7.3.8-1", []),
    "linux-big73-headers": ("7.3.8-1", []),
    "linux-big73-zfs": ("2.4.4-7030801", ["linux-big73=7.3.8-1"]),
    "linux-big73-nvidia": ("620.70.06-7030801", ["linux-big73=7.3.8-1"]),
    "linux-big74": ("7.4.1-1", []),
}


def plan_for(testing):
    plan = gate.make_plan(database("testing", testing), database("stable", STABLE))
    assert plan is not None
    return plan


class Plan(unittest.TestCase):
    def test_nothing_in_testing(self):
        testing = database("testing", {"linux-big74": ("7.4.2-1", [])})
        self.assertIsNone(gate.make_plan(testing, database("stable", STABLE)))

    def test_waits_for_modules_behind_the_kernel(self):
        plan = plan_for(
            {
                "linux-big73": ("7.3.9-1", []),
                "linux-big73-headers": ("7.3.9-1", []),
                "linux-big73-zfs": ("2.4.4-7030901", []),
            }
        )
        self.assertEqual(plan.behind, ["linux-big73-nvidia 620.70.06-7030801"])

    def test_headers_must_match_kernel(self):
        plan = plan_for({"linux-big73": ("7.3.9-1", [])})
        self.assertIn("linux-big73-headers 7.3.8-1", plan.behind)

    def test_ready_kernel_promotes_what_testing_holds(self):
        testing = {
            "linux-big73": ("7.3.9-1", []),
            "linux-big73-headers": ("7.3.9-1", []),
            "linux-big73-zfs": ("2.4.4-7030901", []),
            "linux-big73-nvidia": ("620.70.06-7030901.1", []),
            "linux-big-lts-zfs": ("7.3-2", ["linux-big73-zfs"]),
            "linux-big74": ("7.4.2-1", []),
        }
        plan = plan_for(testing)
        self.assertEqual(plan.behind, [])
        self.assertEqual(plan.kernel.version, "7.3.9-1")
        self.assertEqual(
            plan.promote,
            {
                name: version
                for name, (version, _) in testing.items()
                if name != "linux-big74"
            },
        )
        self.assertEqual({p.branch for p in plan.test.values()}, {"testing"})

    def test_module_rebuild_alone_is_tested_on_stable_kernel(self):
        plan = plan_for({"linux-big73-zfs": ("2.4.5-7030801", [])})
        self.assertEqual(plan.behind, [])
        self.assertEqual(plan.promote, {"linux-big73-zfs": "2.4.5-7030801"})
        self.assertEqual(plan.kernel.branch, "stable")
        self.assertEqual(plan.test["linux-big73-zfs"].branch, "testing")
        self.assertEqual(
            sorted(plan.test),
            [
                "linux-big73",
                "linux-big73-headers",
                "linux-big73-nvidia",
                "linux-big73-zfs",
            ],
        )

    def test_series_follows_testing_meta(self):
        plan = plan_for({"linux-big-lts": ("7.4-1", ["linux-big74"])})
        self.assertEqual(plan.series, "74")
        self.assertEqual(plan.kernel.version, "7.4.1-1")

    def test_copy_of_stable_moves_nothing(self):
        testing = database("testing", {"linux-big73-zfs": STABLE["linux-big73-zfs"]})
        self.assertIsNone(gate.make_plan(testing, database("stable", STABLE)))

    def test_metapackages_move_with_their_series(self):
        plan = plan_for(
            {
                "linux-big73": ("7.3.9-1", []),
                "linux-big73-headers": ("7.3.9-1", []),
                "linux-big73-zfs": ("2.4.4-7030901", []),
                "linux-big73-nvidia": ("620.70.06-7030901", []),
                "linux-big": ("1:7.3-3", ["linux-big73=7.3.9-1"]),
                "linux-big-zfs": ("1:7.3-3", ["linux-big=1:7.3-3", "linux-big73-zfs"]),
            }
        )
        self.assertIn("linux-big73", plan.tested)
        self.assertNotIn("linux-big", plan.tested)
        self.assertEqual(plan.promote["linux-big"], "1:7.3-3")
        self.assertEqual(plan.promote["linux-big-zfs"], "1:7.3-3")
        self.assertEqual(plan.waiting, [])

    def test_metapackages_alone_need_no_vm(self):
        plan = plan_for(
            {
                "linux-big": ("1:7.3-3", ["linux-big73"]),
                "linux-big-nvidia": ("1:7.3-3", ["linux-big=1:7.3-3", "nvidia-utils"]),
            }
        )
        self.assertEqual(plan.tested, {})
        self.assertEqual(
            plan.promote, {"linux-big": "1:7.3-3", "linux-big-nvidia": "1:7.3-3"}
        )

    def test_metapackage_waits_for_what_stable_lacks(self):
        plan = plan_for(
            {
                "linux-big-lts-zfs": ("7.3-2", ["linux-big73-zfs"]),
                "linux-big": ("1:7.5-1", ["linux-big75"]),
                "linux-big-zfs": ("1:7.5-1", ["linux-big=1:7.5-1", "linux-big75-zfs"]),
                "linux-big-lts-nvidia": ("7.3-2", ["linux-big73-nvidia=620.70.06-1"]),
            }
        )
        self.assertEqual(plan.promote, {"linux-big-lts-zfs": "7.3-2"})
        self.assertEqual(
            plan.waiting,
            [
                "linux-big needs linux-big75",
                "linux-big-lts-nvidia needs linux-big73-nvidia=620.70.06-1",
                "linux-big-zfs needs linux-big75-zfs",
            ],
        )

    def test_metapackage_waits_to_keep_stable_whole(self):
        stable = STABLE | {
            "linux-big": ("1:7.3-3", ["linux-big73"]),
            "linux-big-zfs": ("1:7.3-3", ["linux-big=1:7.3-3", "linux-big73-zfs"]),
        }
        testing = {
            "linux-big": ("1:7.4-1", ["linux-big74"]),
            "linux-big-zfs": ("1:7.4-1", ["linux-big=1:7.4-1", "linux-big74-zfs"]),
        }
        plan = gate.make_plan(database("testing", testing), database("stable", stable))
        assert plan is not None
        self.assertEqual(plan.promote, {})
        self.assertEqual(
            plan.waiting,
            [
                "linux-big would leave linux-big-zfs without linux-big=1:7.3-3",
                "linux-big-zfs needs linux-big74-zfs",
            ],
        )

    def test_older_than_stable_moves_nothing(self):
        testing = database("testing", {"linux-big73-zfs": ("2.4.3-7030801", [])})
        self.assertIsNone(gate.make_plan(testing, database("stable", STABLE)))

    def test_dependency_satisfied(self):
        available = {"linux-big73": "7.3.9-1", "linux-big": "1:7.3-3"}
        for dependency, expected in (
            ("linux-big73", True),
            ("linux-big73=7.3.9-1", True),
            ("linux-big73=7.3.8-1", False),
            ("linux-big73=7.3.9", True),
            ("linux-big73=7.3.8", False),
            ("linux-big=1:7.3-3", True),
            ("linux-big=1:7.3", True),
            ("linux-big=7.3", False),
            ("linux-big73>=7.3.8-1", False),
            ("linux-big74", False),
        ):
            with self.subTest(dependency):
                self.assertIs(gate.satisfied(dependency, available), expected)

    def test_missing_meta_stops(self):
        stable = {
            name: value
            for name, value in STABLE.items()
            if not name.startswith("linux-big-lts")
        }
        with self.assertRaises(gate.GateError):
            gate.make_plan(database("testing", {}), database("stable", stable))


class Main(unittest.TestCase):
    """What a run boots and what it asks stable to take."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        token = root / "token"
        token.write_text("rmt_x\n")
        self.boots = []
        self.moved = []
        self.failure = None
        self.manjaro = {"nvidia-utils": "620.70.06-1"}
        for name, value in (
            ("fetch_manjaro", lambda _url: b""),
            ("read_database", lambda _data: self.manjaro),
            ("STATE", root / "state"),
            ("TOKEN", token),
            ("run_gate", self.boot),
            ("promote", self.promote),
            ("notify", lambda *_: None),
        ):
            patcher = mock.patch.object(gate, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def boot(self, plan):
        self.boots.append(plan.kernel.version)
        return self.failure

    def promote(self, packages, token):
        self.moved.append(packages)
        return {"status": "moved"}

    def run_once(self, testing, stable=STABLE):
        repos = {"testing": testing, "stable": stable}
        with (
            mock.patch.object(gate, "read_repo", lambda b: database(b, repos[b])),
            mock.patch.object(gate.sys, "stdout", io.StringIO()),
            mock.patch.object(gate.sys, "stderr", io.StringIO()),
        ):
            return gate.main()

    def test_metapackages_alone_move_without_boot(self):
        self.assertEqual(self.run_once({"linux-big": ("1:7.3-3", ["linux-big73"])}), 0)
        self.assertEqual(self.boots, [])
        self.assertEqual(self.moved, [{"linux-big": "1:7.3-3"}])

    def test_kernel_metapackages_wait_for_old_drivers(self):
        testing = {
            "linux-big": ("1:7.3-3", ["linux-big73"]),
            "linux-big-lts": ("7.3-2", ["linux-big73"]),
            "linux-big-lts-zfs": ("7.3-2", ["linux-big73-zfs", "linux-big-lts=7.3-2"]),
        }
        self.manjaro = {"nvidia-470xx-utils": "470.256.02-23"}
        self.assertEqual(self.run_once(testing), 0)
        self.assertEqual(self.moved, [])
        self.manjaro = {"nvidia-utils": "620.70.06-1"}
        self.assertEqual(self.run_once(testing), 0)
        self.assertEqual(self.moved, [{name: v for name, (v, _) in testing.items()}])

    def test_held_metapackage_does_not_release_the_other(self):
        stable = STABLE | {
            "linux-big": ("1:7.3-2", ["linux-big73"]),
            "linux-big-extra": ("1-1", ["linux-big=1:7.3-2"]),
            "linux-big74-headers": ("7.4.1-1", []),
        }
        testing = {
            "linux-big": ("1:7.3-3", ["linux-big73"]),
            "linux-big-extra": ("1-2", ["linux-big=1:7.3-3", "linux-big-lts=7.3-1"]),
            "linux-big-lts": ("7.4-1", ["linux-big74"]),
        }
        self.manjaro = {"nvidia-470xx-utils": "470.256.02-23"}
        self.assertEqual(self.run_once(testing, stable), 0)
        self.assertEqual(self.moved, [])

    def test_series_moves_without_held_metapackages(self):
        series = {
            "linux-big73": ("7.3.9-1", []),
            "linux-big73-headers": ("7.3.9-1", []),
            "linux-big73-zfs": ("2.4.4-7030901", []),
            "linux-big73-nvidia": ("620.70.06-7030901", []),
        }
        testing = series | {"linux-big-lts": ("7.3-2", ["linux-big73"])}
        unreachable = mock.Mock(side_effect=urllib.error.URLError("no route"))
        not_a_database = mock.Mock(return_value=b"<html>")
        for fetch in (unreachable, not_a_database):
            self.moved = []
            with (
                self.subTest(fetch=fetch),
                mock.patch.object(gate, "fetch_manjaro", fetch),
                mock.patch.object(gate, "read_database", watch_manjaro.read_database),
            ):
                self.assertEqual(self.run_once(testing), 0)
                self.assertEqual(
                    self.moved, [{name: v for name, (v, _) in series.items()}]
                )

    def test_failed_kernel_lets_metapackages_through(self):
        kernel = {
            "linux-big73": ("7.3.9-1", []),
            "linux-big73-headers": ("7.3.9-1", []),
            "linux-big73-zfs": ("2.4.4-7030901", []),
            "linux-big73-nvidia": ("620.70.06-7030901", []),
        }
        self.failure = "3-check\nFAIL zfs"
        self.assertEqual(
            self.run_once(kernel | {"linux-big": ("1:7.3-3", ["linux-big73"])}), 1
        )
        self.assertEqual(
            self.run_once(kernel | {"linux-big": ("1:7.3-4", ["linux-big73"])}), 1
        )
        self.assertEqual(self.boots, ["7.3.9-1"])
        self.assertEqual(
            self.moved, [{"linux-big": "1:7.3-3"}, {"linux-big": "1:7.3-4"}]
        )

    def test_long_term_series_change_boots_first(self):
        stable = STABLE | {"linux-big74-headers": ("7.4.1-1", [])}
        self.assertEqual(
            self.run_once({"linux-big-lts": ("7.4-1", ["linux-big74"])}, stable), 0
        )
        self.assertEqual(self.boots, ["7.4.1-1"])
        self.assertEqual(self.moved, [{"linux-big-lts": "7.4-1"}])


class Console(unittest.TestCase):
    def test_reads_gate_lines_after_console_noise(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory, "boot.log")
            log.write_bytes(
                b"[  OK  ] Started x.\r\n\x1b[0mP+q6E616D65\\GATE: boot kernel=7.3.9-1-big\r\n"
                b"GATE: boot secureboot=SecureBoot enabled \r\nGATE: script rc=0\r\nGATE: end\r\n"
            )
            lines = gate.gate_lines(log)
        self.assertEqual(
            lines,
            [
                "boot kernel=7.3.9-1-big",
                "boot secureboot=SecureBoot enabled",
                "script rc=0",
                "end",
            ],
        )
        self.assertEqual(
            gate.missing_lines(
                lines, ["script rc=0", "boot lockdown=none [integrity]"]
            ),
            ["boot lockdown=none [integrity]"],
        )


class Promote(unittest.TestCase):
    def test_polls_status_url_until_done(self):
        replies = [
            (202, {"status": "running", "status_url": f"{gate.PROMOTE}/abc"}),
            (200, {"status": "moved"}),
        ]
        requests = []

        def answer(request):
            requests.append(request)
            return replies.pop(0)

        with (
            mock.patch.object(gate, "request_json", answer),
            mock.patch.object(gate.time, "sleep"),
        ):
            self.assertEqual(
                gate.promote({"linux-big73": "7.3.9-1"}, "rmt_x")["status"], "moved"
            )
        self.assertEqual(
            [r.full_url for r in requests], [gate.PROMOTE, f"{gate.PROMOTE}/abc"]
        )
        self.assertEqual(requests[1].get_header("Authorization"), "Bearer rmt_x")

    def test_token_never_sent_elsewhere(self):
        requests = []

        def answer(request):
            requests.append(request.full_url)
            if len(requests) > 1:
                raise AssertionError(f"token sent to {request.full_url}")
            return 202, {
                "status": "running",
                "status_url": "https://repo-adm.biglinux.com.br.example/x",
            }

        with (
            mock.patch.object(gate, "request_json", answer),
            mock.patch.object(gate.time, "sleep"),
            self.assertRaises(gate.GateError),
        ):
            gate.promote({"linux-big73": "7.3.9-1"}, "rmt_x")
        self.assertEqual(requests, [gate.PROMOTE])

    def test_refusal_stops(self):
        with mock.patch.object(
            gate, "request_json", lambda _: (409, {"status": "refused"})
        ):
            with self.assertRaises(gate.GateError):
                gate.promote({"linux-big73": "7.3.9-1"}, "rmt_x")


class Notify(unittest.TestCase):
    """A failure reaches Telegram once, and the token reaches nothing else."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.config, state = root / "config", root / "state"
        self.config.mkdir()
        state.mkdir()
        for name, value in (("CONFIG", self.config), ("STATE", state)):
            patcher = mock.patch.object(gate, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sent = []

    def configure(self):
        (self.config / "telegram-token").write_text("123:secret\n")
        (self.config / "telegram-chat").write_text("-100200\n")

    def send(self, title, detail="", answer=(200, {"ok": True}), logs=None):
        def reply(request):
            self.sent.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer

        stderr = io.StringIO()
        with (
            mock.patch.object(gate, "request_json", reply),
            mock.patch.object(gate.sys, "stderr", stderr),
        ):
            gate.notify(title, detail, logs)
        return stderr.getvalue()

    def test_unconfigured_sends_nothing(self):
        self.assertIn("not configured", self.send("linux-big73 failed"))
        self.assertEqual(self.sent, [])

    def test_same_failure_sent_once(self):
        self.configure()
        self.send("linux-big73 7.3.9-1 failed")
        self.send("linux-big73 7.3.9-1 failed")
        self.send("linux-big73 7.3.9-2 failed")
        self.assertEqual(len(self.sent), 2)
        request = self.sent[0]
        self.assertEqual(request.full_url, f"{gate.TELEGRAM}/bot123:secret/sendMessage")
        body = json.loads(request.data)
        self.assertEqual(body["chat_id"], "-100200")
        self.assertIn("<b>linux-big73 7.3.9-1 failed</b>", body["text"])
        self.assertEqual(body["parse_mode"], "HTML")

    def test_failure_copyable_and_escaped(self):
        self.configure()
        self.send(
            "linux-big73 7.3.9-1 failed",
            "3-check\nFAIL evdi: <unknown> & more",
            logs=Path("/state/logs"),
        )
        text = json.loads(self.sent[0].data)["text"]
        self.assertIn("<pre>3-check\nFAIL evdi: &lt;unknown&gt; &amp; more</pre>", text)
        self.assertIn("<code>/state/logs</code>", text)

    def test_unsent_notice_retried_and_token_hidden(self):
        self.configure()
        refused = self.send("failed", answer=(401, {"description": "Unauthorized"}))
        down = self.send("failed", answer=urllib.error.URLError("no route"))
        self.send("failed")
        self.assertEqual(len(self.sent), 3)
        for output in (refused, down):
            self.assertIn("telegram:", output)
            self.assertNotIn("secret", output)

    def test_long_failure_fits_one_message(self):
        self.configure()
        self.send("linux-big73 failed", "<" * 10000)
        text = json.loads(self.sent[0].data)["text"]
        shown = html.unescape(re.sub(r"<[^>]+>", "", text))
        self.assertEqual(len(shown.encode("utf-16-le")) // 2, gate.TELEGRAM_LIMIT)
        self.assertTrue(text.endswith("\N{HORIZONTAL ELLIPSIS}</pre>"))

    def test_wide_characters_fit_one_message(self):
        self.configure()
        self.send("linux-big73 failed", "\N{LARGE RED CIRCLE}" * 5000)
        text = json.loads(self.sent[0].data)["text"]
        shown = html.unescape(re.sub(r"<[^>]+>", "", text))
        self.assertLessEqual(len(shown.encode("utf-16-le")) // 2, gate.TELEGRAM_LIMIT)
        self.assertTrue(text.endswith("\N{HORIZONTAL ELLIPSIS}</pre>"))


if __name__ == "__main__":
    unittest.main()
