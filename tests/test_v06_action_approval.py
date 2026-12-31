"""Deterministic Workbench approval gates; no model, account, network or browser."""
import asyncio
import multiprocessing as mp
import threading
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from reflexmesh.adapters.system_one.browser_adapter import (
    GenericBrowserAdapter, PreparedBrowserAction, Target, _guard_watchdogs, _guarded_session_class)
from reflexmesh.contracts.browser import BrowserTask
from reflexmesh.runtime.action_approval import ActionIntent, ApprovalBroker, digest
from reflexmesh.runtime.browser_run import BrowserControlledEnvironment, AttemptTask, Journal
from reflexmesh.runtime.browser_service import SessionService
from reflexmesh.runtime.runner import AttemptGate, RuntimeStop, SkippedAction
from reflexmesh.text.slots import PreparedTextCommand, SlotRegistry
from v06_samples import task_dict

KEY = "a" * 64
CTX = mp.get_context("spawn")
ORIGIN = "http://127.0.0.1:8770"


def intent(*, binding="exact", rule="rule", basic=False, operation="click"):
    return ActionIntent(operation, binding, rule, basic,
                        {"operation": operation, "page": ORIGIN, "target": "private target",
                         "task_id": "test", "value": "private payload"})


def wait_pending(broker):
    until = time.monotonic() + 3
    while time.monotonic() < until:
        pending = broker.operator_status()["pending"]
        if pending:
            return pending[0]
        time.sleep(.01)
    raise AssertionError("no pending approval")


class Gate:
    def __init__(self):
        self.cancelled = False
        self.limit = 10

    def remaining(self):
        if self.cancelled:
            raise RuntimeStop("cancel_requested")
        return self.limit


class Approvals(unittest.TestCase):
    def test_operator_channel_not_agent_status_or_task(self):
        b = ApprovalBroker("ask", KEY)
        core = SimpleNamespace(approvals=b, chains={}, running={})
        service = SessionService(core, "unused")
        gate = Gate()
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(b.authorize, intent(), gate)
            p = wait_pending(b)
            for op in ("operator_status", "operator_decide", "operator_clear"):
                self.assertEqual(service.handle({"op": op, "id": p["id"], "decision": "once"})["error"]["code"],
                                 "operator_authority_required")
            self.assertNotIn("private", str(service.handle({"op": "status"})))
            self.assertNotIn(p["id"], str(service.handle({"op": "status"})))
            self.assertEqual(service.handle({"op": "operator_status", "operator_key": KEY})["pending"][0]["id"], p["id"])
            self.assertTrue(service.handle({"op": "operator_decide", "operator_key": KEY, "id": p["id"], "decision": "once"})["accepted"])
            self.assertFalse(b.decide(p["id"], "once"))
            permit = future.result(timeout=3)
            commit = Mock(return_value=1)
            self.assertEqual(b.commit(permit, intent(), commit), 1)
            with self.assertRaisesRegex(RuntimeStop, "approval_revoked"):
                b.commit(permit, intent(), commit)
            commit.assert_called_once()

    def test_always_exact_rule_only_and_reset(self):
        b = ApprovalBroker("ask", KEY)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(b.authorize, intent(), Gate())
            p = wait_pending(b)
            self.assertTrue(b.decide(p["id"], "always"))
            permit = future.result(timeout=3)
            # Merely approving does not install an automatic rule before dispatch.
            self.assertEqual(b.operator_status()["remembered"], 0)
            b.commit(permit, intent(), lambda: 1)
            self.assertEqual(b.operator_status()["remembered"], 1)
            changed_observation = intent(binding="new observation")
            auto = b.authorize(changed_observation, Gate())
            self.assertEqual(auto.source, "remembered")
            b.clear()
            with self.assertRaisesRegex(RuntimeStop, "approval_revoked"):
                b.commit(auto, changed_observation, Mock())
            for rule in ("different field", "rule"):
                future = pool.submit(b.authorize, intent(rule=rule), Gate())
                self.assertTrue(b.decide(wait_pending(b)["id"], "deny"))
                with self.assertRaisesRegex(RuntimeStop, "approval_denied"):
                    future.result(timeout=3)

    def test_basic_and_risky_requires_once(self):
        b = ApprovalBroker("basic", KEY)
        self.assertEqual(b.authorize(intent(basic=True), Gate()).source, "basic")
        for op in ("wait", "scroll"):
            self.assertEqual(b.authorize(intent(operation=op), Gate()).source, "read")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(b.authorize, intent(rule=None), Gate())
            p = wait_pending(b)
            self.assertFalse(p["can_remember"])
            self.assertFalse(b.decide(p["id"], "always"))
            self.assertTrue(b.decide(p["id"], "once"))
            self.assertEqual(future.result(timeout=3).source, "once")

    def test_timeout_cancel_and_shutdown_discard_pending(self):
        for operation, reason in (("timeout", "approval_expired"), ("cancel", "cancel_requested"),
                                  ("shutdown", "approval_revoked")):
            b = ApprovalBroker("ask", KEY)
            g = Gate()
            if operation == "timeout":
                g.limit = .15
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(b.authorize, intent(), g)
                p = wait_pending(b)
                if operation == "cancel":
                    g.cancelled = True
                if operation == "shutdown":
                    b.clear(close=True)
                with self.assertRaisesRegex(RuntimeStop, reason):
                    future.result(timeout=3)
                self.assertFalse(b.decide(p["id"], "once"))
                self.assertEqual(b.public_status()["waiting"], 0)

    def test_changed_binding_or_failed_gate_never_installs_rule(self):
        for changed in (True, False):
            b = ApprovalBroker("ask", KEY)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(b.authorize, intent(), Gate())
                self.assertTrue(b.decide(wait_pending(b)["id"], "always"))
                permit = future.result(timeout=3)
                commit = Mock(side_effect=RuntimeStop("policy_denied"))
                with self.assertRaises(RuntimeStop):
                    b.commit(permit, intent(binding="changed" if changed else "exact"), commit)
                self.assertEqual(commit.call_count, 0 if changed else 1)
                self.assertEqual(b.operator_status()["remembered"], 0)


class Control(unittest.TestCase):
    def setUp(self):
        self.task = BrowserTask.from_dict(task_dict())
        view = AttemptTask(self.task, "a" * 32)
        self.gate = AttemptGate(CTX, view, time.monotonic(), slot_registry=SlotRegistry.from_task(view))
        self.journal = Journal(self.task, view.run_id, None, "script")
        self.broker = ApprovalBroker("ask", KEY)
        self.adapter = Mock()
        self.target = Target("elements", "1", "click", role="button", name="Submit", request=("POST", "/save"))
        self.adapter.prepare.return_value = PreparedBrowserAction("click", "click", "write", 1, "1:elements:1",
                                                                   (("element", "1"),), self.target)
        self.adapter.state_key.return_value = "state"
        self.adapter.mutation_key.return_value = "mutation"
        self.binding = "exact"
        self.adapter.approval_intent.side_effect = lambda *a: intent(binding=self.binding, rule=None)
        self.adapter.execute_prepared.return_value = SimpleNamespace(ok=True)
        self.env = BrowserControlledEnvironment(self.adapter, self.gate, self.journal, self.task,
                                                 approvals=self.broker, approval_scope="session")
        self.gate.reserve_step()
        self.env.observed_revision = self.gate.revision()

    def execute(self):
        return self.env.execute("click", {"element": "1"})

    def test_deny_never_dispatches_and_once_dispatches_exactly_one(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.execute)
            p = wait_pending(self.broker)
            self.assertEqual(self.gate.snapshot()["dispatches"], 0)
            self.assertTrue(self.broker.decide(p["id"], "deny"))
            with self.assertRaisesRegex(RuntimeStop, "approval_denied"):
                future.result(timeout=3)
            self.adapter.execute_prepared.assert_not_called()
            self.assertEqual(self.gate.snapshot()["dispatches"], 0)
            future = pool.submit(self.execute)
            self.assertTrue(self.broker.decide(wait_pending(self.broker)["id"], "once"))
            self.assertTrue(future.result(timeout=3).ok)
            self.adapter.execute_prepared.assert_called_once()
            self.assertEqual(self.gate.snapshot()["dispatches"], 1)
            self.assertIsInstance(self.execute(), SkippedAction)
            self.adapter.execute_prepared.assert_called_once()
            self.assertNotIn("private payload", str(self.journal.records))

    def test_stale_after_approval_never_retargets(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.execute)
            p = wait_pending(self.broker)
            self.binding = "other target"
            self.assertTrue(self.broker.decide(p["id"], "once"))
            self.assertIsInstance(future.result(timeout=3), SkippedAction)
            self.adapter.execute_prepared.assert_not_called()
            self.assertEqual(self.gate.snapshot()["dispatches"], 0)

    def test_revoked_permission_while_waiting_does_not_dispatch(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.execute)
            p = wait_pending(self.broker)
            self.gate.revoke("click")
            self.assertTrue(self.broker.decide(p["id"], "once"))
            # The live revision may be stale or revoked; either way there is no dispatch.
            try:
                self.assertIsInstance(future.result(timeout=3), SkippedAction)
            except RuntimeStop as exc:
                self.assertIn(exc.reason, ("policy_denied", "stale_policy"))
            self.adapter.execute_prepared.assert_not_called()
            self.assertEqual(self.gate.snapshot()["dispatches"], 0)

    def test_bootstrap_and_verifier_navigation_do_not_bypass_approval(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.env.reset, self.task.goal)
            p = wait_pending(self.broker)
            self.assertEqual(p["operation"], "navigate")
            self.assertTrue(self.broker.decide(p["id"], "deny"))
            with self.assertRaisesRegex(RuntimeStop, "approval_denied"):
                future.result(timeout=3)
            self.adapter.reset.assert_not_called()
            self.adapter.report = {"url": ORIGIN + "/orders"}
            self.adapter.reopen_intent.return_value = intent(operation="navigate", rule=None)
            future = pool.submit(self.env.reopen)
            self.assertTrue(self.broker.decide(wait_pending(self.broker)["id"], "deny"))
            self.assertFalse(future.result(timeout=3))
            self.adapter.reopen.assert_not_called()
            self.assertEqual(self.gate.snapshot()["dispatches"], 0)


class Classification(unittest.TestCase):
    def build(self, *, href="/catalog", tag="a", role="link", name="Catalog", attrs=None, operation="click"):
        task = BrowserTask.from_dict(task_dict())
        profile = tempfile.TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        a = GenericBrowserAdapter(task, chrome=None, profile_dir=profile.name)
        a.report = {"url": ORIGIN + "/orders", "observation_id": 1}
        a._doc = {"url": a.report["url"], "loader_id": "loader", "frame_id": "frame", "target_id": "tab",
                  "frames": {}, "previous_url": None}
        attrs = dict(attrs or {})
        if href:
            attrs["href"] = href
        node = SimpleNamespace(tag_name=tag, attributes=attrs, ax_node=SimpleNamespace(name=name, role=role),
                               backend_node_id=9, target_id="tab", frame_id="frame", parent_node=None, is_visible=True)
        destination = ORIGIN + href if href else None
        target = Target("elements", "1", operation, index=1, backend_node_id=9, target_id="tab",
                        frame_id="frame", signature=a._signature(node), role=role, name=name,
                        destination=destination, request=("GET", href.partition("?")[0]) if href else None,
                        field_name=name)
        text = PreparedTextCommand(1, SlotRegistry(task, "attempt").resolve("note@1")) if operation == "type_text" else None
        params = (("field", "1"), ("value", "note@1")) if text else (("element", "1"),)
        prepared = PreparedBrowserAction(operation, operation, "write", 1, "1:elements:1", params, target, destination, text)
        a.backend = SimpleNamespace(_run=lambda result: result)
        a._capture = lambda: (SimpleNamespace(text="Page", candidates={}), SimpleNamespace(tabs=[]), {1: node}, dict(a._doc))
        return a, prepared, node

    def test_basic_links_only_with_positive_structure_and_no_sensitive_hints(self):
        a, p, node = self.build()
        first = a.approval_intent(p, "scope")
        self.assertTrue(first.basic)
        self.assertIsNotNone(first.rule)
        self.assertNotEqual(first.rule, a.approval_intent(p, "other scope").rule)
        for kwargs in ({"href": "/delete"}, {"href": "/catalog?q=x"}, {"attrs": {"download": ""}},
                       {"attrs": {"onclick": "submit()"}}, {"attrs": {"target": "_blank"}},
                       {"tag": "button", "role": "button"}, {"href": None, "tag": "button", "role": "button"}):
            with self.subTest(kwargs=kwargs):
                a, p, _ = self.build(**kwargs)
                proposed = a.approval_intent(p, "scope")
                self.assertFalse(proposed.basic)
                self.assertIsNone(proposed.rule)

    def test_changed_href_even_same_path_becomes_stale(self):
        a, p, node = self.build()
        node.attributes["href"] = "/catalog?confirm=true"
        with self.assertRaisesRegex(RuntimeStop, "stale_target"):
            a.approval_intent(p, "scope")

    def test_sensitive_inputs_are_never_always_or_basic(self):
        for field_type, name in (("password", "Password"), ("text", "Код подтверждения"), ("text", "Credit card")):
            a, p, _ = self.build(href=None, tag="input", role="textbox", name=name,
                                  attrs={"type": field_type}, operation="type_text")
            proposed = a.approval_intent(p, "scope")
            self.assertFalse(proposed.basic)
            self.assertIsNone(proposed.rule)
        a, p, _ = self.build(href=None, tag="input", role="textbox", name="Note",
                              attrs={"type": "text"}, operation="type_text")
        proposed = a.approval_intent(p, "scope")
        self.assertFalse(proposed.basic)
        self.assertIsNotNone(proposed.rule)
        self.assertNotEqual(proposed.rule, a.approval_intent(p, "another browser").rule)


class Watchdogs(unittest.TestCase):
    def test_guard_does_not_allow_auto_confirm_or_corrective_navigation(self):
        names = {
            "TabCreatedEvent": ["PopupsWatchdog.on_TabCreatedEvent", "SecurityWatchdog.on_TabCreatedEvent",
                                "AboutBlankWatchdog.on_TabCreatedEvent", "DownloadsWatchdog.on_TabCreatedEvent"],
            "TabClosedEvent": ["AboutBlankWatchdog.on_TabClosedEvent", "BrowserSession.on_TabClosedEvent"],
            "NavigationCompleteEvent": ["SecurityWatchdog.on_NavigationCompleteEvent"],
            "NavigateToUrlEvent": ["SecurityWatchdog.on_NavigateToUrlEvent"],
        }
        def handler(name):
            def event():
                pass
            event.__name__ = name
            return event
        handlers = {event: [handler(name) for name in values] for event, values in names.items()}
        s = SimpleNamespace(event_bus=SimpleNamespace(handlers=handlers))
        _guard_watchdogs(s)
        self.assertEqual([x.__name__ for x in handlers["TabCreatedEvent"]], ["DownloadsWatchdog.on_TabCreatedEvent"])
        self.assertEqual([x.__name__ for x in handlers["NavigateToUrlEvent"]], ["SecurityWatchdog.on_NavigateToUrlEvent"])
        self.assertEqual(handlers["NavigationCompleteEvent"], [])
        with self.assertRaisesRegex(RuntimeStop, "adapter_contract_unsupported"):
            _guard_watchdogs(s)

    def test_detach_checks_actual_socket_and_default_download_policy(self):
        from websockets.protocol import State

        class Base:
            def __init__(self, *, close_socket=True, restore_fails=False):
                self.ws = SimpleNamespace(state=State.OPEN)
                self._cdp_client_root = SimpleNamespace(ws=self.ws, send=SimpleNamespace(
                    Browser=SimpleNamespace(setDownloadBehavior=AsyncMock(
                        side_effect=OSError() if restore_fails else None))))
                self.restore = self._cdp_client_root.send.Browser.setDownloadBehavior
                self.close_socket = close_socket

            async def stop(self):
                # The upstream function can swallow stop failure and clear this field anyway.
                if self.close_socket:
                    self.ws.state = State.CLOSED
                self._cdp_client_root = None

        session = _guarded_session_class(Base, attached=True)
        s = session()
        asyncio.run(s.stop())
        s.restore.assert_awaited_once_with(params={"behavior": "default", "eventsEnabled": False})
        for options in ({"close_socket": False}, {"restore_fails": True}):
            s = session(**options)
            with self.assertRaisesRegex(RuntimeStop, "attachment_detach_unverified"):
                asyncio.run(s.stop())
            self.assertIsNone(s._cdp_client_root)


if __name__ == "__main__":
    unittest.main()
