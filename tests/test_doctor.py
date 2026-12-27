import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import doctor  # noqa: E402
import vsession_lib  # noqa: E402


class DoctorLookCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.reports = []

        def fake_report(status, name, detail):
            self.reports.append((status, name, detail))

        self.patches = [
            mock.patch.object(doctor, "SCRIPT_DIR", self.dir),
            mock.patch.object(doctor, "LOOK_OUT", self.dir / "look.jpg"),
            mock.patch.object(doctor, "report", side_effect=fake_report),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_script(self, name, executable=True):
        path = self.dir / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
        path.chmod(0o755 if executable else 0o644)
        return path

    def test_look_and_shot_are_required_binaries(self):
        self.assertIn("shot.py", doctor.REQUIRED)
        self.assertIn("look.py", doctor.REQUIRED)

    def test_missing_shot_or_look_reports_fail_and_skips_spectacle(self):
        for missing in ("shot.py", "look.py"):
            with self.subTest(missing=missing):
                self.reports.clear()
                for name in ("shot.py", "look.py"):
                    (self.dir / name).unlink(missing_ok=True)
                other = "look.py" if missing == "shot.py" else "shot.py"
                self._make_script(other, executable=True)
                with mock.patch.object(
                    doctor, "run_cmd", side_effect=AssertionError("ran")
                ):
                    doctor.check_look_and_spectacle()
                self.assertEqual(
                    self.reports[0][0:2], ("FAIL", "look-desktop"))
                self.assertIn(missing, self.reports[0][2])
                self.assertEqual(
                    self.reports[1][0:2], ("WARN", "spectacle-check"))
                self.assertIn("skipped", self.reports[1][2])

    def test_non_executable_shot_or_look_reports_fail(self):
        for bad in ("shot.py", "look.py"):
            with self.subTest(bad=bad):
                self.reports.clear()
                self._make_script("shot.py", executable=(bad != "shot.py"))
                self._make_script("look.py", executable=(bad != "look.py"))
                with mock.patch.object(
                    doctor, "run_cmd", side_effect=AssertionError("ran")
                ):
                    doctor.check_look_and_spectacle()
                self.assertEqual(
                    self.reports[0][0:2], ("FAIL", "look-desktop"))
                self.assertIn(bad, self.reports[0][2])
                self.assertEqual(
                    self.reports[1][0:2], ("WARN", "spectacle-check"))

    def test_executable_look_and_shot_runs_desktop_check(self):
        self._make_script("shot.py", executable=True)
        look = self._make_script("look.py", executable=True)
        out = self.dir / "look.jpg"

        def fake_run(cmd, timeout, env=None):
            self.assertEqual(cmd[0], str(look))
            out.write_bytes(b"jpeg")
            return (0, "full=100x50\n", "", 0.1, 1.0, None)

        with mock.patch.object(doctor, "run_cmd", side_effect=fake_run), \
                mock.patch.object(doctor, "proc_args", return_value=[]):
            doctor.check_look_and_spectacle()
        self.assertEqual(self.reports[0][0:2], ("PASS", "look-desktop"))
        self.assertIn("full=100x50", self.reports[0][2])
        self.assertEqual(
            self.reports[1][0:2], ("PASS", "spectacle-check"))


class DoctorBinariesCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.reports = []

        def fake_report(status, name, detail):
            self.reports.append((status, name, detail))

        self.patches = [
            mock.patch.object(doctor, "SCRIPT_DIR", self.dir),
            mock.patch.object(doctor, "REQUIRED", ["shot.py", "look.py"]),
            mock.patch.object(doctor, "OPTIONAL", []),
            mock.patch.object(doctor, "report", side_effect=fake_report),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_required(self, executable=True):
        for name in doctor.REQUIRED:
            path = self.dir / name
            path.write_text("#!/bin/sh\n", encoding="ascii")
            path.chmod(0o755 if executable else 0o644)

    def test_missing_required_shot_or_look_reports_fail(self):
        for missing in ("shot.py", "look.py"):
            with self.subTest(missing=missing):
                self.reports.clear()
                self._make_required(executable=True)
                (self.dir / missing).unlink()
                doctor.check_binaries()
                self.assertEqual(self.reports[0][0:2], ("FAIL", "binaries"))
                self.assertIn("%s=missing" % missing, self.reports[0][2])

    def test_non_executable_required_shot_or_look_reports_fail(self):
        for bad in ("shot.py", "look.py"):
            with self.subTest(bad=bad):
                self.reports.clear()
                self._make_required(executable=True)
                (self.dir / bad).chmod(0o644)
                doctor.check_binaries()
                self.assertEqual(self.reports[0][0:2], ("FAIL", "binaries"))
                self.assertIn(
                    "%s=not-executable" % bad, self.reports[0][2])

    def test_all_required_executable_reports_pass(self):
        self._make_required(executable=True)
        doctor.check_binaries()
        self.assertEqual(self.reports[0][0:2], ("PASS", "binaries"))
        self.assertIn("all 2 required", self.reports[0][2])


class DoctorVirtualSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.reports = []

        def fake_report(status, name, detail):
            self.reports.append((status, name, detail))

        self.patches = [
            mock.patch.object(doctor, "SCRIPT_DIR", self.dir),
            mock.patch.object(doctor, "OPTIONAL", []),
            mock.patch.object(doctor, "report", side_effect=fake_report),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_required_includes_vsession(self):
        self.assertIn("vsession.py", doctor.REQUIRED)

    def test_missing_vsession_reports_fail_through_binary_check(self):
        for name in doctor.REQUIRED:
            if name == "vsession.py":
                continue
            path = self.dir / name
            path.write_text("#!/bin/sh\n", encoding="ascii")
            path.chmod(0o755)
        doctor.check_binaries()
        self.assertEqual(self.reports[0][0:2], ("FAIL", "binaries"))
        self.assertIn("vsession.py=missing", self.reports[0][2])

    def test_session_target_reports_virtual_and_real(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            doctor.check_session_target()
        self.assertEqual(
            self.reports,
            [("PASS", "session_target", "target=real")],
        )

        self.reports.clear()
        with mock.patch.dict(
                os.environ, {vsession_lib.MARKER: "agent-1"}, clear=True):
            with mock.patch.object(doctor.vsession_lib, "STATE_ROOT", self.dir):
                doctor.check_session_target()
                state_dir = vsession_lib.session_dir("agent-1", self.dir)
                self.assertEqual(
                    self.reports,
                    [(
                        "PASS",
                        "session_target",
                        "target=virtual session=agent-1 state_dir=%s"
                        % state_dir,
                    )],
                )

    def test_session_target_invalid_or_empty_marker_does_not_crash(self):
        for marker in ("", "  ", "bad/session\nname"):
            with self.subTest(marker=marker):
                self.reports.clear()
                with mock.patch.dict(
                        os.environ, {vsession_lib.MARKER: marker},
                        clear=True):
                    with mock.patch.object(
                            doctor.vsession_lib, "STATE_ROOT", self.dir):
                        doctor.check_session_target()
                self.assertEqual(len(self.reports), 1)
                self.assertEqual(self.reports[0][0], "PASS")
                self.assertEqual(self.reports[0][1], "session_target")


if __name__ == "__main__":
    unittest.main()
