"""Device acceptance using the existing real browser tests, not a second demo runtime."""
import argparse
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent / "tests"
sys.path.insert(0, str(TESTS))
DEMO = "test_v06_browser_real.GenericPath.test_completed_needs_every_criterion_constraint_and_effect"
ATTACH = [
    "test_v06_browser_real.GenericPath.test_attach_to_running_chromium_keeps_tab_and_profile",
    "test_v06_browser_real.GenericPath.test_attach_to_authenticated_fixture_and_download_statement",
]


def run(names):
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(names))
    return result.wasSuccessful() and not result.skipped and result.testsRun == len(names)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, choices=(1, 3), default=3)
    args = parser.parse_args()
    if not run([DEMO]):
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from service_smoke import run as service_smoke
    service_smoke()
    for _ in range(args.repeat):
        if not run(ATTACH):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
