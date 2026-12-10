"""What lts_gate decides from the repositories and from the VM's console.

Run from the repository root: python3 -m unittest discover -s lts-gate
"""

import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import lts_gate as gate  # noqa: E402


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

    def test_missing_meta_stops(self):
        stable = {
            name: value
            for name, value in STABLE.items()
            if not name.startswith("linux-big-lts")
        }
        with self.assertRaises(gate.GateError):
            gate.make_plan(database("testing", {}), database("stable", stable))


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


if __name__ == "__main__":
    unittest.main()
