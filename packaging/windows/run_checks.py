"""Device acceptance using the existing real browser tests, not a second demo runtime."""
import argparse
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent / "tests"
sys.path.insert(0, str(TESTS))
DEMO = "test_v06_browser_real.GenericPath.test_completed_needs_every_criterion_constraint_and_effect"
SAFETY = [
    "test_v06_session_safety.SessionSafety.test_operator_scope_cannot_be_widened_by_task",
    "test_v06_session_safety.SessionSafety.test_expired_grant_and_missing_grant_refuse_before_attempt",
    "test_v06_session_safety.SessionSafety.test_browser_identity_and_origin_are_pinned_after_consent",
    "test_v06_session_safety.SessionSafety.test_selected_model_consent_does_not_authorize_assisting_model",
    "test_v06_session_safety.SessionSafety.test_two_services_and_restart_cannot_repeat_logical_task",
    "test_v06_session_safety.SessionSafety.test_lost_response_and_crash_leave_admission_tombstone",
    "test_v06_session_safety.SessionSafety.test_ledger_failure_blocks_dispatch",
    "test_v06_session_safety.SessionSafety.test_shutdown_fences_already_connected_caller",
    "test_v06_session_safety.SessionSafety.test_supervisor_does_not_release_bootstrap_on_assignment_failure",
    "test_v06_session_safety.WindowsJobAcceptance.test_job_closes_descendant_even_when_service_dies",
]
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
    if not run(SAFETY) or not run([DEMO]):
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
