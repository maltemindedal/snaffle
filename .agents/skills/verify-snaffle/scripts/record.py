"""Record the build inputs and the environment that tested the wheel."""

import hashlib
import json
import platform
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path


def _git(*args: str) -> str:
    """Read Git metadata without including checkout paths in the record."""
    return subprocess.check_output(["git", *args], text=True).strip()


def _record(wheel: Path, source: Path) -> None:
    """Identify both distributions while the wheel environment still exists."""
    commit = _git("rev-parse", "HEAD")
    record = {
        "commit": commit,
        "tags": _git("tag", "--points-at", commit).splitlines(),
        "dirty": bool(_git("status", "--porcelain")),
        "python": platform.python_version(),
        "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
        "packages": {package.name: package.version for package in distributions()},
        "sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (wheel, source)
        },
    }
    with (wheel.parent.parent / "build.json").open("x", encoding="utf-8") as output:
        json.dump(record, output, indent=2, sort_keys=True)
        output.write("\n")


if __name__ == "__main__":
    _record(Path(sys.argv[1]), Path(sys.argv[2]))
