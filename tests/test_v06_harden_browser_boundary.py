"""M3 hardening regressions: actual SOH compiler/encoder and pinned Browser Use
session methods, synthetic browser state and mocked CDP only. No account,
real browser, LLM request, or network access.
"""
import asyncio
import importlib.util
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote, quote_plus

from reflexmesh.adapters.system_one.browser_adapter import (
    GenericBrowserAdapter, MAX_TEXT_CHARS, _guarded_session_class, browser_action_space,
)
from reflexmesh.adapters.system_one.decision_providers import LabelScriptProvider, ValidatingProvider
from reflexmesh.adapters.system_one.redaction import SecretRedactor
from reflexmesh.contracts.browser import BrowserTask
from reflexmesh.runtime.runner import RuntimeStop
from v06_samples import task_dict


SECRET = "fixture секрет/42"
ORIGIN = "http://127.0.0.1:8770"
PAGE = ORIGIN + "/orders"
TAB = "A" * 32
OTHER_TAB = "B" * 32


def sample_task(secret=SECRET):
    data = task_dict()
    data["text_slots"][1].update(value=secret, sensitivity="secret")
    return BrowserTask.from_dict(data)


def node(name, *, tag="select", frame="main", index=3):
    return SimpleNamespace(
        frame_id=frame, node_name=tag.upper(), tag_name=tag, parent_node=None,
        attributes={}, ax_node=SimpleNamespace(name=name, role=tag), is_visible=True,
        backend_node_id=index, target_id=TAB,
    )


class RedactionBoundary(unittest.TestCase):
    def test_marker_cannot_contain_or_reconstruct_any_known_secret(self):
        values = ["secret", "█", "fixture", "p[secret]q"]
        redact = SecretRedactor(values)
        text = redact.text("pfixtureq secret █")
        self.assertFalse(any(value in text for value in values))
        self.assertEqual(redact.text(text), text)


@unittest.skipUnless(importlib.util.find_spec("systemone_harness"), "pinned SOH not installed")
class SecretBoundary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.task = sample_task()
        self.adapter = GenericBrowserAdapter(self.task, chrome=None, profile_dir=self.temp.name)
        self.url = PAGE + "/" + quote(SECRET, safe="") + "?secret=" + quote_plus(SECRET)
        self.raw_options = {f"3:{SECRET}": f"Dropdown option: {SECRET}", "3:ordinary": "Dropdown: ordinary"}
        self.raw_text = f"URL: {self.url}\nTitle: {SECRET}\nselected {SECRET}"
        self.frames = {"main": {"url": self.url, "loader": "loader"}}
        self.nodes = {3: node("Dropdown")}
        self.adapter._ensure_backend = lambda: None
        self.adapter._sample_controllers = lambda: None
        self.adapter._capture = self.capture
        self.adapter.backend = SimpleNamespace(_run=lambda result: result)

    def capture(self):
        from systemone_harness.environment import Observation

        obs = Observation(text=self.raw_text, fields={}, candidates={"options": dict(self.raw_options)})
        state = SimpleNamespace(title=SECRET, tabs=[], page_info=None)
        return obs, state, dict(self.nodes), {
            "url": self.url, "target_id": TAB, "frame_id": "main", "loader_id": "loader",
            "previous_url": PAGE + "/" + quote(SECRET, safe=""), "frames": self.frames,
        }

    def assert_no_secret(self, value):
        raw = json.dumps(value, ensure_ascii=False)
        for representation in (SECRET, quote(SECRET, safe=""), quote_plus(SECRET)):
            self.assertNotIn(representation, raw)

    def test_observation_compiler_encoder_and_provider_boundary(self):
        from systemone_harness.encoder import StateEncoder

        obs = self.adapter.observe()
        self.assert_no_secret([obs.text, obs.fields, obs.candidates, self.adapter.report["option_list"]])
        self.assertEqual(self.adapter.report["url"], self.url)  # local driver retains exact destination
        key = next(k for k in obs.candidates["options"] if k != "3:ordinary")
        self.assertNotEqual(key, f"3:{SECRET}")
        compiled = browser_action_space(self.task.permissions).compile(obs.candidates)
        enc = StateEncoder().encode(f"Open {SECRET}", obs, [], memory={"last": quote(SECRET, safe="")})
        # Test the *last* provider boundary independently of early observation
        # masking. Caller goals and carried history need masking as well.
        enc.state["history"] = [f"prior response: {SECRET}"]
        wire = Mock(wraps=LabelScriptProvider([{"action": "select_option", "option": "Dropdown option"}]))
        provider = ValidatingProvider(wire, secrets=[SECRET])
        decision = provider.decide(enc.state, compiled.questions)
        wire.decide.assert_called_once()
        state, questions = wire.decide.call_args.args
        self.assert_no_secret([state, questions])
        self.assertEqual(decision.answers["select_option__option"]["choice"], key)
        prepared = self.adapter.prepare("select_option", {"option": key})
        self.assertEqual(dict(prepared._parameters)["option"], f"3:{SECRET}")
        self.raw_options.pop(f"3:{SECRET}")
        with self.assertRaisesRegex(RuntimeStop, "stale_target"):
            self.adapter.prepare("select_option", {"option": key})

    def test_previous_revision_secret_cannot_reappear(self):
        data = task_dict(revision=2)
        data["text_slots"][1].update(value="new value", version=2)
        data["criteria"][0]["args"]["expected_slot_ref"] = "note@2"
        self.adapter.rebind_task(BrowserTask.from_dict(data))
        obs = self.adapter.observe()
        self.assert_no_secret([obs.text, obs.fields, obs.candidates])

    def test_secret_split_at_raw_text_cutoff(self):
        self.raw_text = "p" * (MAX_TEXT_CHARS - 3) + SECRET + "z" * 100
        obs = self.adapter.observe()
        self.assertNotIn(SECRET[:3], obs.text)
        self.assertIn("text_truncated", obs.fields["coverage"]["reasons"])

    def test_foreign_frame_raw_summary_is_not_model_context(self):
        marker = "foreign-frame-private-marker"
        self.raw_text += "\n" + marker
        self.frames["foreign"] = {"url": ORIGIN.replace("8770", "8771"), "loader": "foreign"}
        self.nodes[4] = node(marker, tag="button", frame="foreign", index=4)
        obs = self.adapter.observe()
        self.assertNotIn(marker, json.dumps([obs.text, obs.fields, obs.candidates]))
        self.assertIn("frame_content_not_offered", obs.fields["coverage"]["reasons"])
        self.assertEqual(obs.fields["coverage"]["status"], "partial")
        self.assertIn("3:ordinary", obs.candidates["options"])

    def test_conflicting_structural_secret_never_reaches_transport(self):
        provider = ValidatingProvider(Mock(), secrets=["choice"])
        with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
            provider.decide({"goal": "test"}, {"q": {"type": "choice", "criteria": {"a": "x"}}})
        provider.inner.decide.assert_not_called()
        provider = ValidatingProvider(Mock(), secrets=[SECRET])
        with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
            provider.decide({"goal": "test"}, {"q": {"type": "choice", "criteria": {SECRET: "x"}}})
        provider.inner.decide.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec("browser_use"), "pinned Browser Use not installed")
class PinnedSessionBoundary(unittest.IsolatedAsyncioTestCase):
    async def session(self, *, attached):
        from browser_use.browser import BrowserProfile, BrowserSession
        from browser_use.browser.session_manager import SessionManager
        from websockets.protocol import State

        with tempfile.TemporaryDirectory() as temp:
            cls = _guarded_session_class(BrowserSession, attached=attached, target_id=TAB,
                                         origin_allowed=lambda url: url.startswith(ORIGIN + "/"))
            session = cls(browser_profile=BrowserProfile(user_data_dir=temp, no_viewport=True))
        manager = SessionManager(session)
        session.session_manager = manager
        session.agent_focus_target_id = TAB
        manager._targets[TAB] = SimpleNamespace(target_type="page", target_id=TAB, url=PAGE)
        manager._targets[OTHER_TAB] = SimpleNamespace(target_type="page", target_id=OTHER_TAB, url=PAGE + "/other")
        send = SimpleNamespace(Target=SimpleNamespace(createTarget=AsyncMock(), activateTarget=AsyncMock()),
                               Runtime=SimpleNamespace(runIfWaitingForDebugger=AsyncMock()))
        root = SimpleNamespace(send=send, ws=SimpleNamespace(state=State.OPEN))
        session._cdp_client_root = root
        # Explicit switch exercises real BrowserSession.on_SwitchTabEvent and
        # get_or_create_cdp_session; only CDP transport and dispatch are mocked.
        cdp = SimpleNamespace(cdp_client=root, session_id="session")
        manager._get_session_for_target = Mock(return_value=cdp)
        manager.validate_session = AsyncMock(return_value=True)
        object.__setattr__(session, "_rm_connected", True)
        return session, manager, send

    async def test_real_pinned_handler_registration(self):
        session, _, _ = await self.session(attached=True)
        await session.attach_all_watchdogs()
        for event in ("TabClosedEvent", "SwitchTabEvent", "TabCreatedEvent", "AgentFocusChangedEvent"):
            handlers = session.event_bus.handlers[event]
            self.assertTrue(any(f"GuardedSession.on_{event}" == h.__name__ for h in handlers),
                            [h.__name__ for h in handlers])
        self.assertNotIn("AboutBlankWatchdog.on_TabClosedEvent",
                         [h.__name__ for h in session.event_bus.handlers["TabClosedEvent"]])

    async def test_recovery_closure_and_reconnect_never_create_or_activate(self):
        from browser_use.browser.events import SwitchTabEvent, TabClosedEvent
        for attached in (False, True):
            with self.subTest(attached=attached):
                session, manager, send = await self.session(attached=attached)
                with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
                    await session.on_SwitchTabEvent(SwitchTabEvent(target_id=None))
                with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
                    await session.on_SwitchTabEvent(SwitchTabEvent(target_id=OTHER_TAB))
                await session.on_TabClosedEvent(TabClosedEvent(target_id=TAB))
                await manager._recover_agent_focus(TAB)
                await session._auto_reconnect()
                with self.assertRaises(RuntimeStop):
                    await session.reconnect()
                with self.assertRaises(RuntimeStop):
                    session.require_authority()
                send.Target.createTarget.assert_not_called()
                send.Target.activateTarget.assert_not_called()

    async def test_owned_explicit_switch_uses_exact_approved_target(self):
        from browser_use.browser.events import SwitchTabEvent
        session, manager, send = await self.session(attached=False)
        with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
            await session.on_SwitchTabEvent(SwitchTabEvent(target_id=OTHER_TAB))
        object.__setattr__(session, "event_bus", SimpleNamespace(dispatch=AsyncMock()))
        self.assertEqual(await session.switch_approved(OTHER_TAB), OTHER_TAB)
        send.Target.activateTarget.assert_awaited_once_with(params={"targetId": OTHER_TAB})
        send.Target.createTarget.assert_not_called()
        self.assertEqual(session.agent_focus_target_id, OTHER_TAB)
        with self.assertRaisesRegex(RuntimeStop, "policy_denied"):
            await session.get_or_create_cdp_session(target_id=TAB, focus=True)

    async def test_attached_startup_refuses_missing_or_foreign_targets(self):
        for kind in ("missing", "extra", "wrong-origin", "wrong-target"):
            with self.subTest(kind=kind):
                session, manager, send = await self.session(attached=True)
                object.__setattr__(session, "_rm_connecting", True)
                object.__setattr__(session, "_rm_connected", False)
                if kind != "extra":
                    manager._targets.pop(OTHER_TAB)
                if kind == "missing":
                    manager._targets.clear()
                elif kind == "wrong-origin":
                    manager._targets[TAB].url = "chrome://newtab/"
                elif kind == "wrong-target":
                    manager._targets[TAB].target_id = OTHER_TAB
                with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
                    manager.get_all_page_targets()
                send.Target.createTarget.assert_not_called()
                send.Target.activateTarget.assert_not_called()

    async def test_socket_loss_latches_authority_even_if_socket_reappears(self):
        from websockets.protocol import State
        session, _, send = await self.session(attached=True)
        future = asyncio.get_running_loop().create_future()
        session._cdp_client_root._message_handler_task = future
        session._attach_ws_drop_callback()
        session._cdp_client_root.ws.state = State.CLOSED
        future.set_result(None)
        await asyncio.sleep(0)
        session._cdp_client_root.ws.state = State.OPEN
        with self.assertRaisesRegex(RuntimeStop, "attachment_changed"):
            session.require_authority()
        send.Target.createTarget.assert_not_called()
        send.Target.activateTarget.assert_not_called()
