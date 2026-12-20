"""Test the package's public API and lazy attribute resolution."""

from __future__ import annotations

import subprocess
import sys
import unittest
from importlib.metadata import metadata, version

from tests._isolation import setUpModule  # noqa: F401

import snaffle


class TestPublicAPI(unittest.TestCase):
    """Test cases for what `import snaffle` exposes."""

    def test_every_name_in_all_resolves(self) -> None:
        """Test `__all__` is honest: each entry is actually reachable."""
        for name in snaffle.__all__:
            with self.subTest(name=name):
                self.assertIsNotNone(getattr(snaffle, name))

    def test_http_client_resolves_lazily(self) -> None:
        """Test the PEP 562 hook returns the real class."""
        from snaffle.http_client import HTTPClient

        self.assertIs(snaffle.HTTPClient, HTTPClient)

    def test_version_comes_from_installed_metadata(self) -> None:
        """Test `__version__` is not a second, hand-maintained copy."""
        self.assertEqual(snaffle.__version__, version("snaffle"))

    def test_installed_python_requirement(self) -> None:
        """The installer must reject Python 3.10 even outside the checkout."""
        package = metadata("snaffle")
        self.assertEqual(package["Requires-Python"], ">=3.11")
        classifiers = package.get_all("Classifier", [])
        self.assertIn("Programming Language :: Python :: 3.11", classifiers)
        self.assertNotIn("Programming Language :: Python :: 3.10", classifiers)

    def test_unknown_attribute_raises_attribute_error(self) -> None:
        """Test the lazy hook still reports genuinely missing names."""
        with self.assertRaises(AttributeError):
            snaffle.does_not_exist  # noqa: B018

    def test_import_does_not_pull_in_requests(self) -> None:
        """Importing the package should load neither Requests nor tqdm."""
        probe = (
            "import sys, snaffle; "
            "sys.exit('requests' in sys.modules or 'tqdm' in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True
        )
        self.assertEqual(
            result.returncode, 0, f"unexpected import on the package path: {result}"
        )


if __name__ == "__main__":
    unittest.main()
