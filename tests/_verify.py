"""Run unittest discovery for verify.sh and report each skipped check."""

import sys
import unittest


def report_skips(result: unittest.TestResult) -> bool:
    """Print skipped cases and check the locked environment.

    Args:
        result (unittest.TestResult): Outcome of the suite.

    Returns:
        bool: False if a speedups check skipped.
    """
    required_skipped = False
    for test, reason in result.skipped:
        print(f"SKIP {test.id()}: {reason}", file=sys.stderr)
        if ".TestSpeedupsExtra." in test.id():
            required_skipped = True
    if required_skipped:
        print("Run uv sync --locked --group dev --extra speedups", file=sys.stderr)
    return not required_skipped


if __name__ == "__main__":
    outcome = unittest.main(module=None, exit=False).result
    allowed = report_skips(outcome)
    sys.exit(not (allowed and outcome.wasSuccessful() and outcome.testsRun))
