"""Regression gates for operator scope, durable admission and service shutdown.
No actual model, account or browser is needed for these invariants.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from reflexmesh.contracts.browser import BrowserTask
from reflexmesh.runtime.browser_attachment import BrowserAttachment, SessionGrant
from reflexmesh.runtime.browser_core import BrowserCore, TaskChain
from reflexmesh.runtime.browser_service import SessionService
from reflexmesh.runtime.request_ledger import RequestLedger
from reflexmesh.runtime.runner import RuntimeStop
from reflexmesh.runtime.windows_job import SupervisedProcess
from v06_samples import task_dict

ORIGIN = "http://127.0.0.1:8770"
WS = "ws://127.0.0.1:9222/devtools/browser/abcd"
TARGET = "a" * 32


def task(**changes):
    return BrowserTask.from_dict(task_dict(permissions=["click"], **changes))


def attachment(*, expired=False):
    return BrowserAttachment("http://127.0.0.1:9222", TARGET, True,
                             SessionGrant(frozenset({ORIGIN}), frozenset({"click"}), WS,
                                          time.monotonic() + (-1 if expired else 120)))


def core(ledger=None, att=None):
    return BrowserCore(chrome=None, provider_factory=Mock(), action_provider="jev", ledger=ledger, attachment=att)


class SessionSafety(unittest.TestCase):
    def test_operator_scope_cannot_be_widened_by_task(self):
        c = core(att=attachment())
        for t in (task(start_url="https://other.example", allowed_origins=["https://other.example"]),
                  BrowserTask.from_dict(task_dict(permissions=["click", "type_text"]))):
            with patch.object(c, "_attempt") as attempt:
                self.assertEqual(c.execute(t)["error"]["code"], "session_grant_scope_denied")
                attempt.assert_not_called()
        self.assertEqual(c.chains, {})

    def test_expired_grant_and_missing_grant_refuse_before_attempt(self):
        for att, code in ((attachment(expired=True), "session_grant_expired"),
                          (BrowserAttachment("http://127.0.0.1:9222", TARGET, True), "session_grant_required")):
            c = core(att=att)
            self.assertEqual(c.execute(task())["error"]["code"], code)
            c.provider_factory.assert_not_called()

    def test_browser_identity_and_origin_are_pinned_after_consent(self):
        att = attachment()
        pages = [{"type": "page", "id": TARGET, "url": ORIGIN + "/account"}]
        with patch.object(BrowserAttachment, "_get", side_effect=[{"webSocketDebuggerUrl": WS + "1"}, pages]):
            with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
                att.resolve({ORIGIN})
        with patch.object(BrowserAttachment, "_get") as get:
            with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
                att.resolve({"https://other.example"})
            get.assert_not_called()

    def test_selected_model_consent_does_not_authorize_assisting_model(self):
        c = core(att=attachment())
        chain = TaskChain(task(), None, 60)
        chain.attempts.append("parent")
        c.chains[chain.chain_id] = chain
        result = c.resume({"operation": "start", "mode": "llm", "parent_attempt_id": "parent"})
        self.assertEqual(result["error"]["code"], "attached_model_observations_not_authorized")

    def test_two_services_and_restart_cannot_repeat_logical_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "admission.sqlite"
            one, two = core(RequestLedger(path)), core(RequestLedger(path))
            barrier = threading.Barrier(2)
            effects = []
            def effect(chain, _task):
                effects.append(chain.chain_id)
                return {"attempt_status": "completed"}
            one._attempt = two._attempt = effect
            def deliver(c):
                barrier.wait(timeout=5)
                return c.execute(task())
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(deliver, [one, two]))
            self.assertEqual(len(effects), 1)
            refused = next(r for r in results if "error" in r)
            self.assertEqual(refused["error"]["code"], "task_already_admitted")
            three = core(RequestLedger(path))
            self.assertEqual(three.execute(task(revision=2))["error"]["chain_id"], effects[0])
            self.assertEqual(three.chains, {})

    def test_lost_response_and_crash_leave_admission_tombstone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "admission.sqlite"
            one = core(RequestLedger(path))
            with patch.object(one, "_attempt", side_effect=RuntimeError("crash")):
                with self.assertRaises(RuntimeError):
                    one.execute(task())
            retry = core(RequestLedger(path)).execute(task())
            self.assertEqual(retry["error"]["code"], "task_already_admitted")
            self.assertEqual(retry["error"]["state"], "admitted_unknown")

    def test_ledger_failure_blocks_dispatch(self):
        ledger = Mock()
        ledger.claim.side_effect = OSError("disk full")
        c = core(ledger)
        self.assertEqual(c.execute(task())["error"]["code"], "admission_ledger_unavailable")
        self.assertFalse(c.chains)

    def test_shutdown_fences_already_connected_caller(self):
        c = core()
        svc = SessionService(c, "unused")
        svc._begin_shutdown()
        with patch.object(c, "_attempt") as attempt:
            self.assertEqual(svc.handle({"op": "execute", "task": task_dict()})["error"]["code"], "service_stopping")
            self.assertEqual(c.execute(task())["error"]["code"], "service_stopping")
            self.assertEqual(svc.handle({"op": "resume"})["error"]["code"], "service_stopping")
            attempt.assert_not_called()

    def test_supervisor_does_not_release_bootstrap_on_assignment_failure(self):
        job, process = Mock(), Mock()
        job.assign.side_effect = OSError("denied")
        with patch("reflexmesh.runtime.windows_job.WindowsJob", return_value=job), \
                patch("reflexmesh.runtime.windows_job.subprocess.Popen", return_value=process):
            with self.assertRaises(OSError):
                SupervisedProcess.launch(["python"])
        process.stdin.write.assert_not_called()
        process.terminate.assert_called_once()
        job.close.assert_called_once()


@unittest.skipUnless(os.name == "nt", "native Windows Job Object")
class WindowsJobAcceptance(unittest.TestCase):
    def test_job_closes_descendant_even_when_service_dies(self):
        import psutil
        from reflexmesh.runtime.windows_job import WindowsJob
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "child.txt"
            # Child runs no work until explicitly released; equivalent to serve --wait-supervisor.
            script = ("import sys, subprocess, time; from pathlib import Path; "
                      "assert sys.stdin.readline() == 'start\\n'; "
                      "p=subprocess.Popen([sys.executable,'-B','-c','import time; time.sleep(120)']); "
                      "Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(120)")
            job = WindowsJob()
            proc = subprocess.Popen([sys.executable, "-B", "-c", script, str(output)], stdin=subprocess.PIPE)
            child = None
            try:
                job.assign(proc.pid)
                proc.stdin.write(b"start\n")
                proc.stdin.close()
                deadline = time.monotonic() + 10
                while not output.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                child = psutil.Process(int(output.read_text()))
                proc.kill()
                proc.wait(timeout=5)
                self.assertTrue(child.is_running())
                job.close()
                child.wait(timeout=10)
                self.assertFalse(child.is_running())
            finally:
                job.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
