"""Device acceptance using the existing real browser tests, not a second demo runtime."""
import argparse
import os
import sys
import unittest
from pathlib import Path

# Child Python processes must not mutate the installed payload.
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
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
APPROVALS = [
    "test_v06_action_approval.Approvals.test_operator_channel_not_agent_status_or_task",
    "test_v06_action_approval.Approvals.test_always_exact_rule_only_and_reset",
    "test_v06_action_approval.Approvals.test_basic_and_risky_requires_once",
    "test_v06_action_approval.Approvals.test_timeout_cancel_and_shutdown_discard_pending",
    "test_v06_action_approval.Approvals.test_changed_binding_or_failed_gate_never_installs_rule",
    "test_v06_action_approval.Control.test_deny_never_dispatches_and_once_dispatches_exactly_one",
    "test_v06_action_approval.Control.test_stale_after_approval_never_retargets",
    "test_v06_action_approval.Control.test_revoked_permission_while_waiting_does_not_dispatch",
    "test_v06_action_approval.Control.test_bootstrap_and_verifier_navigation_do_not_bypass_approval",
    "test_v06_action_approval.Classification.test_basic_links_only_with_positive_structure_and_no_sensitive_hints",
    "test_v06_action_approval.Classification.test_changed_href_even_same_path_becomes_stale",
    "test_v06_action_approval.Classification.test_sensitive_inputs_are_never_always_or_basic",
    "test_v06_action_approval.Watchdogs.test_guard_does_not_allow_auto_confirm_or_corrective_navigation",
    "test_v06_action_approval.Watchdogs.test_detach_checks_actual_socket_and_default_download_policy",
    "test_v06_browser_download.DownloadObservation.test_detached_handoff_uses_only_own_chain_downloads",
]
ATTACH = [
    "test_v06_browser_real.GenericPath.test_attach_to_running_chromium_keeps_tab_and_profile",
    "test_v06_browser_real.GenericPath.test_attach_to_authenticated_fixture_and_download_statement",
    "test_v06_browser_real.GenericPath.test_retained_attached_export_is_inspectable_after_chain_cancel",
]
HARDENING = [
    "test_v06_harden_ipc",
    "test_v06_harden_chain",
    "test_v06_harden_browser_boundary",
    "test_windows_bundle_integrity",
]


def run(names):
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(names))
    return result.wasSuccessful() and not result.skipped and result.testsRun == len(names)


def run_hardening():
    # Each module is mandatory in the installed bundle; empty/missing/skipped
    # suites cannot certify the runtime hardening candidate.
    for name in HARDENING:
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        expected = suite.countTestCases()
        if not expected:
            return False
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful() or result.skipped or result.testsRun != expected:
            return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, choices=(1, 3), default=3)
    args = parser.parse_args()
    if not run(SAFETY) or not run(APPROVALS) or not run_hardening() or not run([DEMO,
        "test_v06_browser_real.GenericPath.test_operator_approval_does_not_auto_accept_javascript_confirm"]):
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
