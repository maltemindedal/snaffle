"""Check build evidence, skip reporting and the loopback CLI drive."""

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from importlib.metadata import version
from pathlib import Path

from tests._isolation import setUpModule  # noqa: F401
from tests._verify import report_skips

VERIFY = Path(".agents/skills/verify-snaffle/scripts/verify.sh")


class TestBuildEvidence(unittest.TestCase):
    """Keep earlier builds intact and identify the files under test."""

    @unittest.skipIf(sys.platform == "win32", "the verifier runs in Bash")
    def test_build_steps_preserve_an_existing_distribution(self) -> None:
        """A reused evidence path must fail before touching old files or logs."""
        for step in ("test", "all", "ci", "lowest-direct", "highest"):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                dist = root / "dist"
                dist.mkdir()
                previous = dist / "previous.whl"
                previous.write_bytes(b"keep")
                log = root / "sync.stdout"
                log.write_bytes(b"previous run")
                uv = root / "uv"
                uv.write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
                uv.chmod(0o700)
                result = subprocess.run(
                    [VERIFY, step],
                    env=dict(
                        os.environ,
                        VERIFY_ARTIFACTS=directory,
                        PATH=directory + os.pathsep + os.environ["PATH"],
                    ),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 1)
                self.assertTrue(previous.exists())
                self.assertEqual(previous.read_bytes(), b"keep")
                self.assertEqual(log.read_bytes(), b"previous run")
                self.assertIn("VERIFY_ARTIFACTS", result.stdout)

    def test_build_record_identifies_both_files_and_the_environment(self) -> None:
        """Record the exact artifacts and installed versions without local paths."""
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory) / "dist"
            dist.mkdir()
            wheel = dist / "example.whl"
            source = dist / "example.tar.gz"
            wheel.write_bytes(b"wheel")
            source.write_bytes(b"source")
            subprocess.run(
                [sys.executable, "-I", VERIFY.with_name("record.py"), wheel, source],
                check=True,
            )
            text = (dist.parent / "build.json").read_text(encoding="utf-8")
            record = json.loads(text)
            self.assertNotIn(directory, text)
            self.assertEqual(
                record["commit"],
                subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True
                ).strip(),
            )
            self.assertEqual(record["packages"]["requests"], version("requests"))
            self.assertEqual(record["packages"]["snaffle"], version("snaffle"))
            self.assertEqual(
                record["sha256"],
                {
                    wheel.name: hashlib.sha256(b"wheel").hexdigest(),
                    source.name: hashlib.sha256(b"source").hexdigest(),
                },
            )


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
