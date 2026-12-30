"""Borrowed browser lifecycle: deterministic tests, no accounts or model calls."""
import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from reflexmesh.adapters.system_one.browser_adapter import GenericBrowserAdapter
from reflexmesh.contracts.browser import BrowserTask
from reflexmesh.runtime.browser_attachment import AttachmentLease, BrowserAttachment
from reflexmesh.runtime.browser_cli import attachment_setup, provider_setup
from reflexmesh.runtime.browser_core import BrowserCore
from reflexmesh.runtime.browser_run import BrowserRun
from reflexmesh.runtime.runner import RuntimeStop
from v06_samples import task_dict

TARGET = "A" * 32
WS = "ws://127.0.0.1:9222/devtools/browser/abcdef-1234"
ORIGIN = "http://127.0.0.1:8770"


def spec(allow=False):
    return BrowserAttachment("http://127.0.0.1:9222", TARGET, allow)


def page(target=TARGET, url=ORIGIN + "/open"):
    return {"type": "page", "id": target, "url": url}


def discover(attachment, pages, ws=WS, **kwargs):
    with patch.object(BrowserAttachment, "_get", side_effect=[{"webSocketDebuggerUrl": ws}, pages]):
        return attachment.resolve({ORIGIN}, **kwargs)


class Discovery(unittest.TestCase):
    def test_explicit_loopback_endpoint_only(self):
        for endpoint in ("http://localhost:9222", "http://192.168.0.1:9222", "http://127.0.0.1:9222/path",
                         "ws://127.0.0.1:9222", "http://127.0.0.1:9222?x=y", "http://127.0.0.1:0",
                         "http://127.0.0.1:9222@evil.org", "http://127.0.0.1:99999", "http://127.0.0.1:9222\n"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                BrowserAttachment(endpoint, TARGET)
        with self.assertRaises(ValueError):
            BrowserAttachment(spec().endpoint, TARGET[-4:])

    def test_one_existing_page_no_retarget(self):
        self.assertEqual(discover(spec(), [page()]), WS)
        for pages in ([], [page("B" * 32)], [page(), page("B" * 32)], [page(), None]):
            with self.subTest(pages=pages), self.assertRaises(RuntimeStop):
                discover(spec(), pages)
        with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
            discover(spec(), [page(url="https://other.example")])

    def test_edge_download_flyout_is_not_a_second_tab(self):
        # Edge lists its own download flyout as a "page" target right after a download.
        flyout = page("B" * 32, "edge://downloads/hub")
        self.assertEqual(discover(spec(), [flyout, page()]), WS)
        # Nothing else is exempt, and the flyout never stands in for the chosen tab.
        other = "C" * 32
        for pages in ([flyout], [flyout, page(other)], [page(), flyout, page(other)],
                      [page(), page(other, "edge://settings/")], [page(), page(other, "about:blank")]):
            with self.subTest(pages=pages), self.assertRaisesRegex(RuntimeStop, "attachment_scope_changed"):
                discover(spec(), pages)

    def test_browser_identity_and_redirects(self):
        for ws in ("ws://external.example:9222/devtools/browser/123",
                   "ws://127.0.0.1:9223/devtools/browser/123",
                   "ws://127.0.0.1:9222/devtools/page/123"):
            with self.assertRaisesRegex(RuntimeStop, "attachment_unavailable"):
                discover(spec(), [page()], ws=ws)
        with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
            discover(spec(), [page()], expected_ws=WS + "2")
        with patch("reflexmesh.runtime.browser_attachment.http.client.HTTPConnection") as conn:
            conn.return_value.getresponse.return_value.status = 302
            with self.assertRaisesRegex(RuntimeStop, "attachment_unavailable"):
                spec()._get("/json/list")
            conn.assert_called_once_with("127.0.0.1", 9222, timeout=2.0)

    def test_exclusive_lease_released_and_reacquired(self):
        with tempfile.TemporaryDirectory() as home, patch("pathlib.Path.home", return_value=Path(home)):
            one = AttachmentLease(9222)
            try:
                with self.assertRaisesRegex(RuntimeStop, "attachment_busy"):
                    AttachmentLease(9222)
            finally:
                one.release()
            two = AttachmentLease(9222)
            two.release()


class FakeBackend:
    """Actual event loop, fake borrowed session whose stop is observable."""
    def __init__(self, **kwargs):
        self.args = kwargs
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self.stop_count = 0
        self.kill_count = 0
        self._session = SimpleNamespace(agent_focus_target_id=TARGET, cdp_url=WS, _cdp_client_root=object(),
                                       stop=self.stop, kill=self.kill)

    async def stop(self):
        self.stop_count += 1
        self._session._cdp_client_root = None

    async def kill(self):
        self.kill_count += 1


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.task = BrowserTask.from_dict(task_dict())
        self.downloads = tempfile.TemporaryDirectory()
        self.addCleanup(self.downloads.cleanup)
        self.adapter = GenericBrowserAdapter(self.task, chrome=None, attachment=spec(),
                                             download_parent=Path(self.downloads.name))
        self.addCleanup(self.adapter.close)

    def test_attach_never_creates_profile_or_navigates(self):
        self.assertIsNone(self.adapter.profile_dir)
        self.assertFalse(self.adapter.capabilities()["switch_tab"])
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease") as lease, \
                patch.object(BrowserAttachment, "resolve", return_value=WS), \
                patch("reflexmesh.adapters.system_one.browser_adapter._backend_class", return_value=FakeBackend):
            backend = self.adapter._ensure_backend()
            self.assertEqual(backend.args["cdp_url"], WS)
            self.assertIsNone(backend.args["start_url"])
            self.assertIsNone(backend.args["user_data_dir"])
            self.assertEqual(Path(backend.args["profile_options"]["downloads_path"]), self.adapter.download_dir)
            downloaded = self.adapter.download_dir / "sample.pdf"
            downloaded.write_bytes(b"test export")
            self.adapter._check_attachment()
            with self.assertRaisesRegex(RuntimeStop, "attachment_restart_unsupported"):
                self.adapter.reset("goal")
            self.adapter.close()
            self.assertEqual(backend.stop_count, 1)
            self.assertEqual(backend.kill_count, 0)
            self.assertTrue(self.adapter.detach_verified)
            self.assertEqual(downloaded.read_bytes(), b"test export")
            lease.return_value.release.assert_called_once()

    def test_watchdog_before_backend_creation_blocks_later_attach(self):
        self.adapter.kill()
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease") as lease:
            with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
                self.adapter._ensure_backend()
            lease.assert_not_called()

    def test_watchdog_never_kills_operator_browser(self):
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease") as lease, \
                patch.object(BrowserAttachment, "resolve", return_value=WS), \
                patch("reflexmesh.adapters.system_one.browser_adapter._backend_class", return_value=FakeBackend):
            backend = self.adapter._ensure_backend()
            self.adapter.kill()
            self.adapter.close()
            self.assertGreaterEqual(backend.stop_count, 1)
            self.assertEqual(backend.kill_count, 0)
            self.assertFalse(self.adapter.detach_verified)
            lease.return_value.release.assert_not_called()
            backend._loop.close()

    def test_changed_focus_stops_before_observation_or_dispatch(self):
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease"), \
                patch.object(BrowserAttachment, "resolve", return_value=WS), \
                patch("reflexmesh.adapters.system_one.browser_adapter._backend_class", return_value=FakeBackend):
            backend = self.adapter._ensure_backend()
            backend._session.agent_focus_target_id = "B" * 32
            with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
                self.adapter.prepare("wait", {})
            self.adapter.close()

    def test_failed_detach_quarantines_lease(self):
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease") as lease, \
                patch.object(BrowserAttachment, "resolve", return_value=WS), \
                patch("reflexmesh.adapters.system_one.browser_adapter._backend_class", return_value=FakeBackend):
            backend = self.adapter._ensure_backend()
            async def failed():
                raise RuntimeError("fake lost connection")
            backend._session.stop = failed
            self.adapter.close()
            self.assertFalse(self.adapter.detach_verified)
            backend._loop.close()   # fake only: no external CDP connection
            lease.return_value.release.assert_not_called()
            self.assertEqual(backend.kill_count, 0)

    def test_failed_discovery_releases_unconnected_lease(self):
        with patch("reflexmesh.adapters.system_one.browser_adapter.AttachmentLease") as lease, \
                patch.object(BrowserAttachment, "resolve", side_effect=RuntimeStop("attachment_scope_changed")), \
                patch("reflexmesh.adapters.system_one.browser_adapter._backend_class") as factory:
            with self.assertRaisesRegex(RuntimeStop, "attachment_scope_changed"):
                self.adapter._ensure_backend()
            factory.assert_not_called()
            self.adapter.close()
            lease.return_value.release.assert_called_once()

    def test_runtime_has_no_profile_cleanup_or_false_ownership(self):
        run = BrowserRun(self.task, chrome=None, provider_factory=Mock(), action_provider="script", attachment=spec())
        run.adapter = self.adapter
        with patch("reflexmesh.runtime.browser_run.processes_using", side_effect=AssertionError), \
                patch("reflexmesh.runtime.browser_run.shutil.rmtree", side_effect=AssertionError), \
                patch("reflexmesh.runtime.browser_run._kill", side_effect=AssertionError):
            cleanup = run._cleanup()
            run._await_browser_exit()
        self.assertEqual(cleanup["status"], "detached")
        self.assertFalse(cleanup["profile_removed"])
        self.assertEqual(run._ownership_row()["status"], "unknown")
        check = Mock()
        run._claimed = [check]
        self.assertIsNone(run._settle_registered({"worker_stopped": True}))
        check.evidence.assert_not_called()

    def test_runtime_initial_reset_does_not_dispatch_navigation(self):
        run = BrowserRun(self.task, chrome=None, provider_factory=Mock(), action_provider="script", attachment=spec())
        # Real gate/controlled environment, no actual provider/browser.
        provider = Mock()
        run.provider_factory = lambda: (provider, "script:test", None)
        with patch.object(run, "_preflight", return_value=None):
            self.assertIsNone(run._begin())
        self.addCleanup(run.journal.close)
        self.addCleanup(run.slot_evidence.close)
        controlled = run._environment()
        self.addCleanup(run.adapter.close)
        controlled.reset("goal")
        self.assertEqual(run.gate.snapshot()["dispatches"], 0)
        self.assertIsNone(run.adapter.backend)

    def test_model_requires_explicit_authorization_before_provider(self):
        provider = Mock()
        run = BrowserRun(self.task, chrome=None, provider_factory=provider, action_provider="jev", attachment=spec())
        self.assertEqual(run.run()["detail"]["detail"], "attached_model_observations_not_authorized")
        provider.assert_not_called()


class EntryPoints(unittest.TestCase):
    def test_attachment_flags_are_explicit_and_not_launch_flags(self):
        flags = dict(attach_cdp=spec().endpoint, attach_target=TARGET, allow_attached_model=False,
                     action_provider="script", chrome=None, no_sandbox=False, headed=False)
        self.assertEqual(attachment_setup(SimpleNamespace(**flags)), spec())
        for update in ({"attach_target": None}, {"chrome": "chrome.exe"}, {"headed": True},
                       {"no_sandbox": True}, {"action_provider": "chat"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                attachment_setup(SimpleNamespace(**{**flags, **update}))
        self.assertTrue(attachment_setup(SimpleNamespace(**{**flags, "action_provider": "jev",
                                                            "allow_attached_model": True})).allow_model_observations)

    def test_public_cli_dispatches_run_and_serve_not_last_parser(self):
        from reflexmesh.cli import main

        common = ["--action-provider", "script", "--script", "steps.json",
                  "--attach-cdp", spec().endpoint, "--attach-target", TARGET]
        for args, handler in (
            (["browser", "run", "--input", "task.json", "--output-dir", "run"] + common, "run_browser"),
            (["browser", "serve", "--socket", "svc", "--state-dir", "state"] + common, "serve_browser"),
        ):
            with self.subTest(handler=handler), patch("reflexmesh.runtime.browser_cli." + handler, return_value=19) as call:
                if handler == "serve_browser":
                    args += ["--attach-origin", ORIGIN, "--attach-browser-ws", WS, "--attach-permission", "click"]
                self.assertEqual(main(args), 19)
                att = attachment_setup(call.call_args.args[0])
                if handler == "serve_browser":
                    self.assertEqual(att.grant.origins, frozenset({ORIGIN}))
                    self.assertEqual(att.grant.browser_ws, WS)
                else:
                    self.assertEqual(att, spec())

    def test_attached_script_does_not_guess_a_missing_click_target(self):
        from reflexmesh.adapters.system_one.decision_providers import answers_for_step, ScriptMismatch
        questions = {
            "next_action": {"type": "choice", "criteria": {"click": "click one element"}},
            "click__element": {"type": "choice", "criteria": {"42": "Delete information", "51": "Download"}},
        }
        for names in ({"42": "Delete information", "51": "Download"}, {"42": "Delete information"}):
            questions["click__element"]["criteria"] = names
            with self.assertRaisesRegex(ScriptMismatch, "missing explicit parameter"):
                answers_for_step({"action": "click"}, questions, require_explicit_parameters=True)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "steps.json"
            path.write_text('[{"action":"click"}]', encoding="utf-8")
            args = SimpleNamespace(action_provider="script", model=None, script=str(path), attach_cdp=spec().endpoint)
            factory, _ = provider_setup(args)
            self.assertTrue(factory()[0].require_explicit_parameters)

    def test_service_reuses_operator_config_not_task_input(self):
        core = BrowserCore(chrome=None, provider_factory=Mock(), action_provider="script", attachment=spec())
        from reflexmesh.runtime.browser_core import TaskChain
        task = BrowserTask.from_dict(task_dict())
        chain = TaskChain(task, None, 60)
        core.chains[chain.chain_id] = chain
        chain.attempts.append("parent")
        self.assertEqual(core._run(chain, task, "script").attachment, core.attachment)
        self.assertEqual(core.resume({"parent_attempt_id": "parent", "operation": "start", "mode": "jev",
                                      "restart": True})["error"]["code"], "attachment_restart_unsupported")
        self.assertEqual(core.resume({"parent_attempt_id": "parent", "operation": "start",
                                      "mode": "llm"})["error"]["code"], "attached_model_observations_not_authorized")


if __name__ == "__main__":
    unittest.main()
