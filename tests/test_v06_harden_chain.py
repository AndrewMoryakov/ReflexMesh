"""M3 package A regression proofs, with local state and fake detach (no model, account or browser)."""
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reflexmesh.contracts.browser import BrowserTask
from reflexmesh.runtime.browser_core import BrowserCore, TaskChain
from reflexmesh.runtime.browser_download import (
    FINALIZATION_NAME, DownloadEvidenceError, inspect_download,
)
from reflexmesh.runtime.browser_run import BrowserRun, Journal
from reflexmesh.runtime.request_ledger import RequestLedger
from reflexmesh.runtime.runner import RuntimeStop
from v06_samples import task_dict


def task(revision=1, **limits):
    raw = task_dict(revision=revision)
    raw["limits"].update(limits)
    return raw


def core(out_dir=None, ledger=None, kind="jev"):
    return BrowserCore(chrome=None, provider_factory=lambda: (Mock(), "test", None),
                       action_provider=kind, out_dir=out_dir, ledger=ledger)


class IdleAdapter:
    """Explicit test double for the already stopped worker's attached adapter."""
    def __init__(self, folder=None, *, detached=True, fail_close=False):
        self.attachment = object() if folder is not None else None
        self.download_dir = folder
        self.closed = False
        self.detach_verified = False
        self._killed = False
        self.detached = detached
        self.fail_close = fail_close
        self.closes = 0

    def close(self):
        self.closes += 1
        self.closed = True
        self.detach_verified = self.detached
        if self.fail_close:
            raise OSError("fake failure")


PARENT = "a" * 32


def park(c, raw=None, adapter=None, *, steps=5, calls=1, handoffs=0):
    chain = TaskChain(BrowserTask.from_dict(raw or task()), c.out_dir, 60)
    c.chains[chain.chain_id] = chain
    chain.record(PARENT, {"steps": steps, "model_calls": calls}, [], [])
    chain.handoffs_used = handoffs
    token, _ = chain.park_session(adapter or IdleAdapter(), PARENT)
    continuation = {"operation": "start", "mode": "jev", "parent_attempt_id": PARENT, "token": token}
    return chain, continuation


class ChainHardening(unittest.TestCase):
    def test_narrowed_revision_changes_the_actual_attempt_gate_and_chain_deadline(self):
        c = core()
        self.addCleanup(c.close)
        chain, cont = park(c)
        revision = task(2, max_steps=6, max_model_calls=2, wall_seconds=10, max_handoffs=1)

        def attempt(ch, accepted, restart):
            run = c._run(ch, accepted, "jev")
            with patch.object(run, "_preflight", return_value=None):
                self.assertIsNone(run._begin())
            self.addCleanup(run.journal.close)
            self.addCleanup(run.slot_evidence.close)
            self.assertEqual(ch.task.revision, 2)
            self.assertEqual(run.gate.deadline, ch.started + 10)
            self.assertEqual(ch.deadline(), run.gate.deadline)
            self.assertEqual(run.gate.max_steps, 1)
            self.assertEqual(run.gate.max_calls, 1)
            self.assertEqual(run.view.limits.max_handoffs, 0)
            self.assertEqual(ch.remaining()["handoffs"], 0)
            run.gate.reserve_step()
            run.gate.reserve_call()
            with self.assertRaisesRegex(RuntimeStop, "step_limit"):
                run.gate.reserve_step()
            with self.assertRaisesRegex(RuntimeStop, "model_call_limit"):
                run.gate.reserve_call()
            self.assertEqual(ch.used, {"steps": 5, "model_calls": 1})
            return {"success": True}
        with patch.object(c, "_attempt", side_effect=attempt):
            self.assertEqual(c.resume({**cont, "task": revision}), {"success": True})
        self.assertEqual(chain.handoffs_used, 1)
        self.assertLessEqual(chain.remaining()["wall_seconds"], 10)

    def test_impossible_revision_does_not_spend_token_or_change_authority(self):
        c = core(kind="script")
        self.addCleanup(c.close)
        chain, cont = park(c, steps=5, calls=3, handoffs=1)
        chain.started -= 2
        for changes, reason in [
            ({"max_steps": 5}, "step_limit"),
            ({"max_model_calls": 2}, "model_call_limit"),
            ({"max_handoffs": 1}, "handoff_limit"),
            ({"wall_seconds": 1}, "deadline"),
        ]:
            with self.subTest(changes=changes):
                with patch.object(c, "_attempt") as attempt:
                    out = c.resume({**cont, "task": task(2, **changes)})
                    self.assertEqual(out["error"]["code"], reason)
                    attempt.assert_not_called()
                self.assertEqual(chain.task.revision, 1)
                self.assertEqual(chain.owner_epoch, 0)
                self.assertEqual(chain.handoffs_used, 1)
        # Exact consumed model allowance is permissible for a deterministic script.
        with patch.object(c, "_attempt", return_value={"accepted": True}):
            self.assertEqual(c.resume({**cont, "task": task(2, max_model_calls=3)}), {"accepted": True})
        self.assertEqual(chain.remaining()["model_calls"], 0)

    def test_competing_revisions_cannot_overwrite_the_winning_token_owner(self):
        c = core()
        self.addCleanup(c.close)
        chain, cont = park(c)
        barrier = threading.Barrier(2)
        def deliver(revision):
            barrier.wait(timeout=5)
            return c.resume({**cont, "task": revision})
        with patch.object(c, "_attempt", side_effect=lambda ch, accepted, _: {"accepted": accepted.revision}) as attempt:
            with ThreadPoolExecutor(2) as workers:
                results = list(workers.map(deliver, [task(2, max_steps=10), task(3, max_steps=11)]))
            self.assertEqual(attempt.call_count, 1)
        winning = next(x["accepted"] for x in results if "accepted" in x)
        self.assertEqual(chain.task.revision, winning)
        self.assertEqual(chain.owner_epoch, 1)
        self.assertEqual(chain.handoffs_used, 1)

    def test_refusal_identity_matches_durable_admission_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            ledger = RequestLedger(out / "ledger.sqlite")
            c = core(out, ledger)
            self.addCleanup(c.close)
            accepted = BrowserTask.from_dict(task())
            with patch.object(BrowserRun, "_preflight", return_value="fixture_unavailable"):
                first = c.execute(accepted)
            chain = c.chains[first["chain_id"]]
            self.assertEqual(first["session_id"], chain.session_id)
            self.assertIsNone(first["parent_attempt_id"])
            self.assertEqual(chain.attempts, [first["attempt_id"]])
            self.assertEqual(json.loads((chain.out_dir / "attempt-1" / "result.json").read_text()), first)
            duplicate = core(out, ledger).execute(accepted)
            self.assertEqual(duplicate["error"]["chain_id"], first["chain_id"])
            self.assertEqual(duplicate["error"]["code"], "task_already_admitted")

    def test_closed_chain_cannot_reopen_browser_when_worker_starts_late(self):
        c = core()
        self.addCleanup(c.close)
        chain, _ = park(c)
        chain.close()
        with self.assertRaisesRegex(RuntimeStop, "cancel_requested"):
            chain.take_session()

    def test_cancel_only_abandons_an_idle_assistance_not_an_active_step(self):
        for active in (False, True):
            with self.subTest(active=active):
                c = core()
                self.addCleanup(c.close)
                ch = TaskChain(BrowserTask.from_dict(task()), None, 60)
                c.chains[ch.chain_id] = ch
                assist = Mock(attempt_id=PARENT)
                ch.assist = assist
                token, _ = ch.issue_token(PARENT)
                if active:
                    self.assertIsNone(ch.redeem(token, PARENT, new_owner=False))
                    self.assertFalse(c.reserve_assist_call(PARENT))
                    assist.gate.reserve_call.assert_not_called()
                else:
                    self.assertTrue(c.reserve_assist_call(PARENT))
                    assist.gate.reserve_call.assert_called_once()
                c.cancel(ch.chain_id)
                assist.cancel.assert_called_once()
                if active:
                    assist.assist_abandon.assert_not_called()
                else:
                    assist.assist_abandon.assert_called_once_with("cancel_requested")

    def test_model_boundary_redacts_previous_revision_secret(self):
        # The old revision's slot is no longer present but its value can still
        # appear on the retained page or in SOH history.
        secret = "OLD-SENTINEL-123"
        raw = task()
        raw["text_slots"].append({"id": "password", "version": 1, "value": secret, "sensitivity": "secret"})
        c = core()
        self.addCleanup(c.close)
        ch = TaskChain(BrowserTask.from_dict(raw), None, 60)
        c.chains[ch.chain_id] = ch
        c._run(ch, ch.task, "jev")
        ch.task = BrowserTask.from_dict(task(2))
        provider = Mock()
        provider.decide.return_value = SimpleNamespace(
            answers={"next_action": {"type": "choice", "choice": "escalate", "confidence": 1.0}},
            model="mock", usage={}, request_id=None, latency_ms=0, raw={})
        c.provider_factory = lambda: (provider, "test", None)
        run = c._run(ch, ch.task, "jev")
        with patch.object(run, "_preflight", return_value=None):
            self.assertIsNone(run._begin())
        self.addCleanup(run.journal.close)
        self.addCleanup(run.slot_evidence.close)
        # No optional SOH package is needed to inspect this call boundary;
        # answer-shape validation has its own pinned-provider tests.
        with patch.object(run.provider.inner, "_validate"):
            run.provider.decide({"observation": {"url": "https://example.test/" + secret}},
                                {"next_action": {"type": "choice", "criteria": {"escalate": "Escalate"}}})
        self.assertNotIn(secret, str(provider.decide.call_args))
        self.assertEqual(ch.task.revision, 2)

    def test_historical_and_encoded_secrets_do_not_enter_handoff_page(self):
        secret = "sentinel / пароль"
        t = BrowserTask.from_dict(task())
        journal = Journal(t, PARENT, None, "script", secrets=[secret])
        self.addCleanup(journal.close)
        report = {"observation_id": 1,
                  "url": "http://127.0.0.1:8770/sentinel%20%2F%20%D0%BF%D0%B0%D1%80%D0%BE%D0%BB%D1%8C",
                  "coverage": {}, "text_chars": 0, "options": {}, "signature": "shape", "option_list": []}
        journal.observed(report, None)
        self.assertNotIn("sentinel", journal.last_observation["page"])
        self.assertNotIn("sentinel", str(journal.records))
        self.assertIn("page", journal.last_observation)


class RetainedDownloadFinalization(unittest.TestCase):
    def fixture(self, *, detached=True, fail_close=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        c = core(Path(tmp.name).resolve())
        self.addCleanup(c.close)
        chain = TaskChain(BrowserTask.from_dict(task()), c.out_dir, 60)
        c.chains[chain.chain_id] = chain
        folder = chain.out_dir / "downloads-fixture"
        folder.mkdir(parents=True)
        adapter = IdleAdapter(folder, detached=detached, fail_close=fail_close)
        (folder / "statement.pdf").write_bytes(b"%PDF-1.7\nfixture\n%%EOF\n")
        chain.record(PARENT, {"steps": 1, "model_calls": 1}, [], [])
        token, _ = chain.park_session(adapter, PARENT)
        attempt = chain.out_dir / "attempt-1"
        attempt.mkdir()
        result = {"schema_version": "browser-result/0.1", "attempt_id": PARENT,
                  "chain_id": chain.chain_id, "session_id": chain.session_id,
                  "attempt_status": "incomplete", "components": {"session_mode": "attached"},
                  "cleanup": {"status": "retained", "browser_owned": False, "download_scope": "chain",
                              "download_dir": str(folder), "download_chain_id": chain.chain_id,
                              "download_session_id": chain.session_id}}
        path = attempt / "result.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        continuation = {"operation": "start", "mode": "jev", "parent_attempt_id": PARENT, "token": token}
        return c, chain, adapter, attempt, continuation, path.read_bytes()

    def test_cancel_and_expiry_finalize_quiescent_files_without_rewriting_attempt(self):
        for close in (lambda c, ch: c.cancel(ch.chain_id), lambda c, ch: ch.expire()):
            with self.subTest(close=close):
                c, ch, adapter, attempt, cont, previous = self.fixture()
                with self.assertRaisesRegex(DownloadEvidenceError, "not_detached"):
                    inspect_download(attempt, "statement.pdf", wait_seconds=.3)
                close(c, ch)
                evidence = inspect_download(attempt, "statement.pdf", wait_seconds=.3)
                self.assertEqual(evidence["detach_evidence"], "chain_finalization")
                self.assertEqual(evidence["attempt_status"], "incomplete")
                self.assertEqual(evidence["document_identity"], "unknown")
                self.assertEqual(evidence["server_effect"], "unknown")
                self.assertEqual((attempt / "result.json").read_bytes(), previous)
                self.assertEqual(adapter.closes, 1)
                receipt = ch.out_dir / FINALIZATION_NAME
                old = receipt.read_bytes()
                c.cancel(ch.chain_id)
                self.assertEqual(receipt.read_bytes(), old)
                self.assertEqual(adapter.closes, 1)
                self.assertIn("error", c.resume(cont))

    def test_preflight_refusal_after_handoff_preserves_parent_and_finalizes_old_download(self):
        c, ch, adapter, attempt, cont, previous = self.fixture()
        with patch.object(BrowserRun, "_preflight", return_value="fixture_unavailable"):
            result = c.resume({**cont, "task": task(2)})
        self.assertEqual((result["chain_id"], result["session_id"], result["parent_attempt_id"]),
                         (ch.chain_id, ch.session_id, PARENT))
        self.assertEqual(ch.attempts, [PARENT, result["attempt_id"]])
        self.assertEqual(result["attempt_status"], "blocked")
        self.assertEqual(inspect_download(attempt, "statement.pdf", wait_seconds=.3)["detach_evidence"],
                         "chain_finalization")
        self.assertEqual((attempt / "result.json").read_bytes(), previous)

    def test_unexpected_continuation_exception_closes_parked_session(self):
        c, ch, adapter, attempt, cont, _ = self.fixture()
        with patch.object(BrowserRun, "_begin", side_effect=RuntimeError("fixture failure")):
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                c.resume(cont)
        self.assertTrue(ch.closed)
        self.assertEqual(adapter.closes, 1)
        self.assertEqual(inspect_download(attempt, "statement.pdf", wait_seconds=.3)["detach_evidence"],
                         "chain_finalization")

    def test_uncertain_detach_or_active_session_cannot_authorize_download(self):
        for kwargs in ({"detached": False}, {"fail_close": True}, {}):
            with self.subTest(kwargs=kwargs):
                c, ch, adapter, attempt, _, _ = self.fixture(**kwargs)
                if not kwargs:
                    # An active attempt has moved the adapter away from the idle
                    # chain, so cancel must not fabricate a receipt even if the
                    # adapter later reports detachment without a quiescence proof.
                    self.assertIs(ch.take_session(), adapter)
                    adapter.close()
                c.cancel(ch.chain_id)
                self.assertFalse((ch.out_dir / FINALIZATION_NAME).exists())
                with self.assertRaisesRegex(DownloadEvidenceError, "not_detached"):
                    inspect_download(attempt, "statement.pdf", wait_seconds=.3)

    def test_receipt_must_match_chain_session_directory_and_attempt(self):
        c, ch, adapter, attempt, _, _ = self.fixture()
        c.cancel(ch.chain_id)
        receipt_path = ch.out_dir / FINALIZATION_NAME
        valid = json.loads(receipt_path.read_text())
        for field, value in [("chain_id", "b" * 32), ("session_id", "b" * 32),
                             ("download_dir", str(ch.out_dir / "downloads-other")),
                             ("retained_attempt_ids", ["b" * 32]), ("status", "unknown")]:
            with self.subTest(field=field):
                receipt_path.write_text(json.dumps({**valid, field: value}), encoding="utf-8")
                with self.assertRaisesRegex(DownloadEvidenceError, "not_detached"):
                    inspect_download(attempt, "statement.pdf", wait_seconds=.3)
        receipt_path.write_text(json.dumps(valid), encoding="utf-8")
        self.assertEqual(inspect_download(attempt, "statement.pdf", wait_seconds=.3)["file_status"],
                         "observed_stable")
