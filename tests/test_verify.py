"""Check the local gate's skip reporting and loopback CLI drive."""

import io
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from tests._isolation import setUpModule  # noqa: F401
from tests._verify import report_skips

VERIFY = Path(".agents/skills/verify-snaffle/scripts/verify.sh")


@unittest.skipIf(sys.platform == "win32", "the verifier runs in Bash")
class TestCLIDrive(unittest.TestCase):
    """Run the same console script as the local gate with a dead HTTP proxy."""

    def test_requests_stay_on_loopback(self) -> None:
        """The drive must reach its own server even with no proxy bypass."""
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            env = dict(
                os.environ,
                VERIFY_ARTIFACTS=directory,
                HTTP_PROXY="http://127.0.0.1:1",
                http_proxy="http://127.0.0.1:1",
                NO_PROXY="",
                no_proxy="",
            )
            result = subprocess.run(
                [VERIFY, "cli"], env=env, capture_output=True, text=True, timeout=60
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            port = int((artifacts / "server.port").read_text(encoding="ascii"))
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 0)
            log = (artifacts / "server.log").read_text(encoding="utf-8")
            self.assertIn('"GET /hello.txt HTTP/1.1" 200', log)
            self.assertIn('"GET /missing HTTP/1.1" 404', log)
            self.assertIn('"POST /items HTTP/1.1" 201', log)

    def test_cleanup_ignores_pid_files(self) -> None:
        """Neither standalone cleanup nor a failed doctor owns a server."""
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            pid_file = artifacts / "server.pid"
            uv = artifacts / "uv"
            uv.write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
            uv.chmod(0o700)
            env = dict(
                os.environ,
                VERIFY_ARTIFACTS=directory,
                PATH=directory + os.pathsep + os.environ["PATH"],
            )
            for step, code in (("cleanup", 0), ("all", 1), ("ci", 1)):
                with (
                    self.subTest(step=step),
                    subprocess.Popen(["sleep", "60"]) as other,
                ):
                    try:
                        pid_file.write_text(f"{other.pid}\n", encoding="ascii")
                        result = subprocess.run(
                            [VERIFY, step], env=env, capture_output=True, text=True
                        )
                        self.assertEqual(result.returncode, code, result.stdout)
                        if step != "cleanup":
                            self.assertIn("doctor failed", result.stdout)
                            self.assertFalse((artifacts / "unittest.cmd").exists())
                        self.assertIsNone(
                            other.poll(), "signalled an unrelated process"
                        )
                        self.assertTrue(pid_file.exists())
                    finally:
                        other.terminate()

            pid_file.write_text("invalid\n", encoding="ascii")
            subprocess.run(
                [VERIFY, "cleanup"], env=env, capture_output=True, check=True
            )
            self.assertTrue(pid_file.exists())
            self.assertEqual(pid_file.read_text(encoding="ascii"), "invalid\n")


class TestSkipReporting(unittest.TestCase):
    """Only the locked gate requires the optional speedups."""

    def test_missing_speedups_fail_the_gate(self) -> None:
        """A missing codec must not silently drop the wire check."""

        class TestSpeedupsExtra(unittest.TestCase):
            @unittest.skip("missing Brotli")
            def test_encodings(self) -> None:
                pass

        result = unittest.TestResult()
        TestSpeedupsExtra("test_encodings").run(result)
        with redirect_stderr(io.StringIO()) as output:
            self.assertFalse(report_skips(result))

        self.assertIn("TestSpeedupsExtra.test_encodings", output.getvalue())
        self.assertIn("missing Brotli", output.getvalue())

    def test_platform_skips_are_visible_but_allowed(self) -> None:
        """A platform skip keeps its reason and the name of the test."""
        result = unittest.TestResult()
        result.addSkip(self, "requires POSIX")
        with redirect_stderr(io.StringIO()) as output:
            self.assertTrue(report_skips(result))

        self.assertEqual(output.getvalue(), f"SKIP {self.id()}: requires POSIX\n")
