"""Workbench composition: no real services or credentials required."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from reflexmesh.workbench import core
from reflexmesh.runtime.browser_attachment import BrowserAttachment, SessionGrant


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.chrome = self.root / "chrome.exe"
        self.chrome.write_bytes(b"fixture")
        self.settings = core.Settings(chrome=str(self.chrome))

    def test_child_environment_does_not_inherit_keys_or_disable_sandbox(self):
        env = core.child_env("new", base={"OPENROUTER_API_KEY": "old", "TYPESAFE_API_KEY": "old2",
                                         "s1_model": "old", "REFLEXMESH_CHROME_NO_SANDBOX": "1",
                                         "OTHER": "keep", "ANONYMIZED_TELEMETRY": "true"})
        self.assertEqual(env["OPENROUTER_API_KEY"], "new")
        self.assertNotIn("TYPESAFE_API_KEY", env)
        self.assertNotIn("REFLEXMESH_CHROME_NO_SANDBOX", env)
        self.assertNotIn("s1_model", env)
        self.assertEqual(env["OTHER"], "keep")
        self.assertEqual(env["ANONYMIZED_TELEMETRY"], "false")
        self.assertEqual(env["BROWSER_USE_CLOUD_SYNC"], "false")

    def test_local_provider_no_remote_endpoint(self):
        self.assertEqual(core.Settings("laya", "", "http://127.0.0.1:8791", str(self.chrome)).validated().provider_args(),
                         ["--action-provider", "laya", "--decisions-url", "http://127.0.0.1:8791"])
        for url in ("http://example.org:8791", "https://127.0.0.1:8791", "http://127.0.0.1:8791/?x", "http://127.0.0.1"):
            with self.subTest(url=url), self.assertRaises(core.WorkbenchError):
                core.Settings("laya", "", url, str(self.chrome)).validated()
        with self.assertRaises(core.WorkbenchError):
            core.Settings("chat", chrome=str(self.chrome)).validated()

    def test_settings_storage_session_only_and_protected(self):
        path = self.root / "settings.json"
        core.save_settings(path, self.settings, "secret", False)
        self.assertNotIn("secret", path.read_text())
        self.assertEqual(core.load_settings(path, core.Settings()), (self.settings, "", False))
        with patch.object(core, "_dpapi", side_effect=lambda value, decrypt=False: b"secret" if decrypt else b"encrypted"):
            core.save_settings(path, self.settings, "secret", True)
            self.assertNotIn("secret", path.read_text())
            self.assertEqual(core.load_settings(path, core.Settings()), (self.settings, "secret", True))
            core.save_settings(path, self.settings, "secret", False)
        self.assertNotIn("protected_key", path.read_text())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_real_dpapi_roundtrip(self):
        data = b"dummy-key"
        protected = core._dpapi(data)
        self.assertNotEqual(protected, data)
        self.assertEqual(core._dpapi(protected, True), data)

    def test_attached_service_requires_consent_and_no_launch_flags(self):
        att = BrowserAttachment("http://127.0.0.1:9222", "a" * 32)
        with self.assertRaises(core.WorkbenchError):
            core.service_args(self.settings, self.root, attachment=att)
        with self.assertRaises(core.WorkbenchError):
            core.service_args(self.settings, self.root, attachment=BrowserAttachment(att.endpoint, att.target_id, True))
        grant = SessionGrant(frozenset({"https://example.test"}), frozenset({"click"}),
                             "ws://127.0.0.1:9222/devtools/browser/abcd", time.monotonic() + 60)
        args = core.service_args(self.settings, self.root,
                                 attachment=BrowserAttachment(att.endpoint, att.target_id, True, grant),
                                 ledger=self.root / "requests.sqlite3")
        self.assertIn("--attach-origin", args)
        self.assertIn("https://example.test", args)
        self.assertIn(grant.browser_ws, args)
        self.assertIn("--request-ledger", args)
        self.assertIn("--allow-attached-model", args)
        self.assertIn(att.target_id, args)
        self.assertNotIn("--chrome", args)
        self.assertNotIn("--headed", args)
        self.assertNotIn("--no-sandbox", args)
        fresh = core.service_args(self.settings, self.root)
        self.assertIn("--headed", fresh)
        self.assertNotIn("--attach-cdp", fresh)

    def test_approval_mode_is_explicit_and_never_a_saved_setting(self):
        default = core.service_args(self.settings, self.root)
        self.assertEqual(default[default.index("--approval-mode") + 1], "ask")
        basic = core.service_args(self.settings, self.root, approval_mode="basic")
        self.assertEqual(basic[basic.index("--approval-mode") + 1], "basic")
        with self.assertRaises(core.WorkbenchError):
            core.service_args(self.settings, self.root, approval_mode="trust_all")

    def test_history_only_returns_result_metadata(self):
        path = self.root / "sessions" / "session" / "chain-test" / "attempt-1"
        path.mkdir(parents=True)
        (path / "result.json").write_text(json.dumps({
            "schema_version": "browser-result/0.1", "task_id": "test", "attempt_status": "incomplete",
            "stop_reason": "verification_unknown", "verification": [{"status": "pass"}, {"status": "unknown"}],
            "outputs": [{"value": "private text"}], "handoff": {"continuation": {"token": "private token"}}
        }), encoding="utf-8")
        rows = core.session_history(self.root / "sessions")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["checks"], 1)
        self.assertEqual(rows[0]["total"], 2)
        self.assertNotIn("private", str(rows))

    def test_tab_selection_refuses_multiple_pages_and_non_http(self):
        ws = "ws://127.0.0.1:9222/devtools/browser/abcd-ef"
        valid = {"type": "page", "id": "a" * 32, "url": "https://example.test/secret?token=hidden"}
        with patch.object(core, "active_port", return_value=(9222, ws)), patch.object(core.BrowserAttachment, "resolve", return_value=ws):
            for pages in ([valid, valid], [dict(valid, url="about:blank")], []):
                with self.subTest(pages=pages), patch.object(core, "_discovery", return_value=pages), self.assertRaises(core.WorkbenchError):
                    core.select_tab(self.root, True)
            flyout = {"type": "page", "id": "b" * 32, "url": "edge://downloads/hub"}
            for pages in ([valid], [flyout, valid]):
                with self.subTest(pages=pages), patch.object(core, "_discovery", return_value=pages):
                    att, origin = core.select_tab(self.root, True)
                    self.assertEqual(origin, "https://example.test")
                    self.assertEqual(att.target_id, valid["id"])

    def test_attachment_gate_invalidated_by_new_browser_or_build(self):
        (self.root / "manifest.json").write_text("build A")
        marker = self.root / "acceptance.json"
        identity = core.acceptance_identity(self.root, str(self.chrome))
        self.assertFalse(core.checks_passed(marker, self.root, str(self.chrome)))
        core.record_checks(marker, self.root, str(self.chrome), identity)
        self.assertTrue(core.checks_passed(marker, self.root, str(self.chrome)))
        self.chrome.write_bytes(b"updated fixture")
        self.assertFalse(core.checks_passed(marker, self.root, str(self.chrome)))
        with self.assertRaises(core.WorkbenchError):
            core.record_checks(marker, self.root, str(self.chrome), identity)
        core.record_checks(marker, self.root, str(self.chrome), core.acceptance_identity(self.root, str(self.chrome)))
        (self.root / "manifest.json").write_text("build B")
        self.assertFalse(core.checks_passed(marker, self.root, str(self.chrome)))

    def test_full_integrity_before_and_after_acceptance(self):
        from reflexmesh.workbench.bundle_integrity import create_bundle_metadata

        bundle = self.root / "app"
        runner = bundle / "acceptance" / "run_checks.py"
        runner.parent.mkdir(parents=True)
        runner.write_text("test")
        payload = bundle / "runtime.dat"
        payload.write_bytes(b"one")
        identity = create_bundle_metadata(bundle, {
            "source_commit": "a" * 40, "platform": "windows-x64",
            "python": "3.13.1", "systemone_harness_commit": "b" * 40,
            "browser_use_commit": "c" * 40, "bundled_browser": True,
            "packages": [],
        })
        expected = identity["manifest_sha256"]
        result = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(core.subprocess, "run", return_value=result) as run:
            core.run_checks(bundle, str(self.chrome), expected_manifest_sha256=expected)
            self.assertIn("-B", run.call_args.args[0])
        payload.write_bytes(b"two")
        with patch.object(core.subprocess, "run") as run:
            with self.assertRaisesRegex(core.WorkbenchError, "целостность"):
                core.run_checks(bundle, str(self.chrome), expected_manifest_sha256=expected)
            run.assert_not_called()
        payload.write_bytes(b"one")

        def mutate(*args, **kwargs):
            payload.write_bytes(b"two")
            return result
        with patch.object(core.subprocess, "run", side_effect=mutate):
            with self.assertRaisesRegex(core.WorkbenchError, "целостность"):
                core.run_checks(bundle, str(self.chrome), expected_manifest_sha256=expected)

    def test_cli_client_passes_task_via_stdin_and_no_keys(self):
        with patch.object(core.subprocess, "run", return_value=subprocess.CompletedProcess([], 4, b'{"attempt_status":"incomplete"}', b"")) as run:
            result = core.cli_request(self.root, "submit", raw=b"private-task")
        args, kw = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(result["attempt_status"], "incomplete")
        self.assertNotIn("private-task", args)
        self.assertEqual(kw["input"], b"private-task")
        self.assertNotIn("OPENROUTER_API_KEY", kw["env"])

    def test_browser_discovery_prefers_installed(self):
        installed = self.root / "Google" / "Chrome" / "Application" / "chrome.exe"
        installed.parent.mkdir(parents=True)
        installed.touch()
        bundled = self.root / "browsers" / "chromium-123" / "chrome-win64" / "chrome.exe"
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        self.assertEqual(core.find_browser(self.root, {"PROGRAMFILES": str(self.root)}), str(installed))
        self.assertEqual(core.find_browser(self.root, {}), str(bundled))

    def test_task_uses_existing_contract(self):
        repo = Path(__file__).resolve().parents[1]
        raw, task = core.task_preview(repo / "experiments" / "v06" / "tasks" / "order-note-verified.json")
        self.assertEqual(json.loads(raw)["task_id"], task.task_id)
        bad = self.root / "invalid.json"
        bad.write_text('{"schema_version":"browser-task/0.1","goal":"anything"}')
        with self.assertRaises(core.WorkbenchError):
            core.task_preview(bad)

    def test_acceptance_runner_rejects_skipped_synthetic_tests(self):
        import importlib.util
        runner = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "run_checks.py"
        spec = importlib.util.spec_from_file_location("workbench_acceptance", runner)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        class Skips(unittest.TestCase):
            @unittest.skip("not run")
            def test_skip(self):
                pass
        with patch.object(unittest.defaultTestLoader, "loadTestsFromNames", return_value=unittest.defaultTestLoader.loadTestsFromTestCase(Skips)):
            self.assertFalse(module.run(["fixture"]))


if __name__ == "__main__":
    unittest.main()
