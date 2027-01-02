"""Generic Browser Use adapter for sites with no prepared scenario (V0.6, M1).

It sits on SystemOneHarness's `BrowserEnvironment` (text observation, indexed controls,
`Tools.act`) and adds what the runtime needs to treat a page it has never seen as an
admission problem: every offered option is bound to the DOM node, frame and document it came
from, and is re-checked against a fresh capture immediately before it is dispatched.

Nothing here knows a site. There is no `data-reflex-id`, no path whitelist and no scenario:
controls come from the page's own accessibility tree.

Boundaries this module does NOT claim: Browser Use's internal behavior inside one
`Tools.act` (it may retry), focus, drag and drop, closed shadow DOM, canvas, or what a server
did with a request. Those stay `unknown` in the result.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from reflexmesh.adapters.system_one.redaction import SecretRedactor
from reflexmesh.contracts.browser import BrowserTask, READ_OPERATIONS, canonical_origin
from reflexmesh.runtime.runner import RuntimeStop
from reflexmesh.runtime.browser_attachment import AttachmentLease, BrowserAttachment
from reflexmesh.text.slots import PreparedTextCommand, SlotRegistry

BLANK_URLS = ("", "about:blank")
BLANK_RETRIES, BLANK_WAIT = 6, 0.5
PROFILE_PREFIX = "browser-use-user-data-dir-reflexmesh-"
MAX_ELEMENTS = 200
READ_LIMIT = 2000   # how many nodes the harness labels; `within_limit` then keeps MAX_ELEMENTS of them
# Listed by Browser Use, but on their own the cells and rows of a data table do nothing.
PASSIVE_ROLES = frozenset({"cell", "gridcell", "row", "columnheader", "rowheader"})
PASSIVE_TAGS = frozenset({"td", "th", "tr"})
MAX_TEXT_CHARS = 8000
KILLED_CALL_SECONDS = 2.0   # each call into the driver after the watchdog stopped it
ATTACH_DETACH_SECONDS = 7.0  # Browser Use stop also drains its event bus (up to 5 s)
MAX_NAME = 80
TEXT_INPUT_TYPES_EXCLUDED = {"checkbox", "radio", "button", "submit", "reset", "file", "image", "range", "color",
                             "hidden"}
KIND_OPERATION = {"elements": "click", "text_fields": "type_text", "options": "select_option",
                  "tabs": "switch_tab"}
ACTION_KIND = {"click": ("elements", "element"), "type_text": ("text_fields", "field"),
               "select_option": ("options", "option"), "switch_tab": ("tabs", "tab")}
CAPABILITIES = {
    "navigate": True, "click": True, "type_text": True, "select_option": True, "scroll": True,
    "go_back": True, "switch_tab": True, "wait": True,
    # A capability is claimed only after an integration probe shows it (F11, tests in test_v06_browser_real):
    # content of a frame of the page's own origin and of an open shadow root is offered and acted on exactly;
    # a frame of another origin is not offered at all. press_key and focus_region are not probed.
    "press_key": False, "focus_region": False,
    "frames": True, "cross_origin_frames": False, "open_shadow_dom": True,
}

ACTION_SPACE = {
    "instructions": (
        "You operate a web page toward a goal. Each step you see the page's visible text with its "
        "controls numbered, and you choose one action: click a control, type one of the supplied values "
        "into a field, pick a dropdown option, scroll, switch tab, or go back. Take controls in the "
        "order the page presents them and submit only after every field is set. Finish when the page "
        "shows the goal is done. Escalate when nothing offered can move it forward."),
    "actions": {
        "click": {"description": "Click one numbered control: a link, button, checkbox, tab or option.",
                  "risk": "write",
                  "params": {"element": {"from": "elements", "instructions": "Which control to click?"}}},
        "type_text": {"description": "Type one of the supplied values into a text field, replacing what is there.",
                      "risk": "write",
                      "params": {"field": {"from": "text_fields", "instructions": "Which field to type into?"},
                                 "value": {"from": "text_values",
                                           "instructions": "Which supplied value belongs in it?"}}},
        "select_option": {"description": "Choose an option in a dropdown.", "risk": "write",
                          "params": {"option": {"from": "options", "instructions": "Which option, in which dropdown?"}}},
        "go_back": {"description": "Go back to the previous page.", "risk": "write",
                    "params": {"to": {"from": "history", "instructions": "Back to which page?"}}},
        "scroll": {"description": "Scroll the page one screen.", "risk": "read",
                   "params": {"direction": {"choices": {"down": "further down the page", "up": "back up"},
                                            "instructions": "Which way?"}}},
        "switch_tab": {"description": "Bring another open tab to the front.", "risk": "read",
                       "params": {"tab": {"from": "tabs", "instructions": "Which tab?"}}},
        "wait": {"description": "Wait a second for the page to settle.", "risk": "read"},
    },
}


def browser_action_space(permissions) -> "ActionSpace":
    """The SOH action space limited to what the task grants; the model cannot choose what it was not shown."""
    import copy

    from systemone_harness.actions import ActionSpace

    spec = copy.deepcopy(ACTION_SPACE)
    spec["actions"] = {name: action for name, action in spec["actions"].items() if name in permissions}
    return ActionSpace.from_dict(spec)


def chrome_version(path: str) -> str | None:
    if os.name == "nt":
        # Windows Chrome ignores --version and starts a browser (in the user's session: a window of their own
        # Chrome). The installer keeps each version's files in a directory named by it, next to chrome.exe.
        versions = [d.name for d in Path(path).parent.glob("*.*.*.*") if (d / "chrome.dll").exists()]
        if not versions:
            return None
        newest = max(versions, key=lambda v: tuple(int(x) if x.isdigit() else -1 for x in v.split(".")))
        return f"{Path(path).stem} {newest} (install directory)"
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


@dataclass(frozen=True)
class Target:
    """What one offered option meant when it was offered. Frozen: admission compares, never edits."""

    kind: str
    key: str
    operation: str
    index: int | None = None
    backend_node_id: int | None = None
    target_id: str | None = None
    frame_id: str | None = None
    signature: tuple = ()
    role: str = ""
    name: str = ""
    destination: str | None = None
    option_text: str | None = None
    tab_id: str | None = None
    request: tuple | None = None   # (METHOD, path) a click sends: a link's href, or a submit button's form
    form_destination: str | None = None
    field_name: str = ""           # a text field's full accessible name: slot `fields` are matched against it, not `name`
    frame_ref: str | None = None   # the frame whose document holds the node, None for the page's own document
    frame_loader: str | None = None   # that frame's document when observed


@dataclass(frozen=True, slots=True)
class PreparedBrowserAction:
    """One admission result supplies both the public descriptor and the private driver command."""

    action: str
    operation: str
    risk: str
    observation_id: int
    ref: str
    _parameters: tuple[tuple[str, str], ...] = field(repr=False)
    target: Target | None = None
    destination: str | None = None
    _text: PreparedTextCommand | None = field(default=None, repr=False)

    @property
    def slot_ref(self) -> str | None:
        return None if self._text is None else self._text.reference

    def descriptor(self) -> dict:
        info = {"operation": self.operation, "risk": self.risk, "observation_id": self.observation_id,
                "option_ref": self.ref}
        if self.target is not None:
            info["target"] = {"role": self.target.role, "name": self.target.name}
        if self.destination is not None:
            info["destination"] = self.destination
        if self.slot_ref is not None:
            info["slot_ref"] = self.slot_ref
        if self.target is not None and self.target.request is not None:
            info["request"] = {"method": self.target.request[0], "path": self.target.request[1]}
        return info


_INDEX_MARK = re.compile(r"\*?\[\d+\]")


def essential_text(text: str) -> str:
    """Page text without Browser Use's per-capture element numbers and new-element marks."""
    lines = (" ".join(_INDEX_MARK.sub("", line).split()) for line in str(text or "").splitlines())
    return "\n".join(line for line in lines if line and line != "*")


DOCUMENT_NODE, DOCUMENT_FRAGMENT_NODE = 9, 11


def _node_kind(node) -> int:
    kind = getattr(node, "node_type", None)
    try:
        return int(getattr(kind, "value", kind))
    except (TypeError, ValueError):
        return -1


def enclosing(node) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(frames, shadow roots) a node sits in, nearest first: the ids of the frames whose documents hold it and the
    modes of the shadow roots on the way. Browser Use leaves `frame_id` empty on a frame's content and sets it only on
    the frame's own element and its document's root, so the chain of parents is what tells (probe of 2026-11-07)."""
    frames, shadows = [], []
    current = node.parent_node
    while current is not None:
        kind = _node_kind(current)
        if kind == DOCUMENT_FRAGMENT_NODE and current.shadow_root_type is not None:
            shadows.append(str(getattr(current.shadow_root_type, "value", current.shadow_root_type)).lower())
        elif kind == DOCUMENT_NODE:
            host = current.parent_node
            if host is not None and str(host.node_name or "").upper() in ("IFRAME", "FRAME"):
                frames.append(str(host.frame_id or ""))
        current = current.parent_node
    return tuple(frames), tuple(shadows)


def form_request(node, page_url: str) -> tuple | None:
    """(METHOD, path) a submit button sends, read from its form in the DOM snapshot; None when it is not a
    plain form submit (a script handler may send anything, and that stays unknown)."""
    found = form_submission(node, page_url)
    return (found[0], urlsplit(found[1]).path) if found else None


def form_submission(node, page_url: str) -> tuple | None:
    """(METHOD, absolute URL) of the same submit."""
    tag = str(node.tag_name or "").lower()
    attrs = node.attributes or {}
    kind = str(attrs.get("type") or ("submit" if tag == "button" else "")).lower()
    if tag not in ("button", "input") or kind not in ("submit", "image") or attrs.get("form"):
        return None
    form = node.parent_node
    while form is not None and str(form.tag_name or "").lower() != "form":
        if _node_kind(form) in (DOCUMENT_NODE, DOCUMENT_FRAGMENT_NODE):
            return None   # a form never owns a button across a frame's document or a shadow root
        form = form.parent_node
    if form is None:
        return None
    fattrs = form.attributes or {}
    method = str(attrs.get("formmethod") or fattrs.get("method") or "get").upper()
    action = attrs.get("formaction") or fattrs.get("action") or page_url
    return method, urljoin(page_url, action)


def _bare_cell(node) -> bool:
    """A table cell or row with nothing that says it can be acted on."""
    tag = str(getattr(node, "tag_name", "") or "").lower()
    role = str(getattr(getattr(node, "ax_node", None), "role", "") or "").lower()
    if role not in PASSIVE_ROLES and not (tag in PASSIVE_TAGS and role in ("", "none", "generic")):
        return False
    attrs = getattr(node, "attributes", None) or {}
    if str(attrs.get("role") or "").lower() not in ("", *PASSIVE_ROLES):   # a cell declared to be a button, say
        return False
    if "onclick" in attrs or "tabindex" in attrs or str(attrs.get("contenteditable", "false")).lower() != "false":
        return False
    if getattr(node, "has_js_click_listener", False):
        return False
    return getattr(getattr(node, "snapshot_node", None), "cursor_style", None) != "pointer"


def within_limit(candidates: dict, nodes: dict, limit: int = MAX_ELEMENTS) -> dict:
    """The harness lists nodes in page order and table cells and rows count like buttons, so on a long table the
    controls after them were never offered, and scrolling did not help while they stayed on screen. Past the limit
    bare cells and rows go last; up to the limit nothing changes. Page order is kept."""
    elements = candidates.get("elements") or {}
    if len(elements) <= limit:
        return candidates
    fields = candidates.get("text_fields") or {}
    # stable sort: page order inside each group
    ranked = sorted(elements, key=lambda key: key not in fields and _bare_cell(nodes.get(int(key))))
    kept = set(ranked[:limit])
    result = dict(candidates)
    result["elements"] = {key: label for key, label in elements.items() if key in kept}
    if "text_fields" in result:
        result["text_fields"] = {key: label for key, label in result["text_fields"].items()
                                 if key in kept or key not in elements}
    return result


def action_identity(prepared: "PreparedBrowserAction") -> str:
    target = prepared.target
    if target is None:
        return f"{prepared.operation}:{prepared.ref}"      # wait, scroll:up|down
    parts = [prepared.operation, target.role, target.name, target.option_text or "", target.destination or "",
             prepared.slot_ref or ""]
    return json.dumps(parts, ensure_ascii=False)


def _guard_watchdogs(session):
    """Pinned Browser Use registers these names before connection/startup.
    No automatic acceptance of confirm dialogs, replacement tabs or corrective
    browser navigation outside the controlled gate. Keep pre-navigation checks.
    Refuse to start if the reviewed registration contract no longer matches.
    """
    remove = {
        "TabCreatedEvent": {"PopupsWatchdog.on_TabCreatedEvent",
                            "SecurityWatchdog.on_TabCreatedEvent",
                            "AboutBlankWatchdog.on_TabCreatedEvent"},
        "TabClosedEvent": {"AboutBlankWatchdog.on_TabClosedEvent"},
        "NavigationCompleteEvent": {"SecurityWatchdog.on_NavigationCompleteEvent"},
    }
    handlers = session.event_bus.handlers
    matches = []
    for event, names in remove.items():
        current = handlers.get(event, [])
        found = [h for h in current if getattr(h, "__name__", "") in names]
        if len(found) != len(names) or {h.__name__ for h in found} != names:
            raise RuntimeStop("adapter_contract_unsupported")
        matches.append((current, found))
    for current, found in matches:
        for handler in found:
            current.remove(handler)


def _guarded_session_class(base, *, attached: bool, target_id=None, origin_allowed=None):
    """The pinned backend has its own recovery and focus mechanisms beyond
    watchdogs. A managed session must not restore authority after loss.

    For a fresh, owned browser its initial blank page is part of approved
    startup. Subsequent switches require an explicit committed switch command.
    For an attachment even startup may not replace, navigate or select a
    different page. Install the per-instance SessionManager guard before
    upstream starts its asynchronous CDP monitoring, not after connection.
    """
    attached_target = target_id

    class GuardedSession(base):
        def _authority_lost(self):
            object.__setattr__(self, "_rm_authority_failed", True)

        def require_authority(self):
            from websockets.protocol import State

            ws = getattr(getattr(self, "_cdp_client_root", None), "ws", None)
            if (self.__dict__.get("_rm_authority_failed") or
                    (self.__dict__.get("_rm_connected") and
                     (not self.agent_focus_target_id or ws is None or ws.state is not State.OPEN or
                      (attached and self.agent_focus_target_id != target_id)))):
                self._authority_lost()
                raise RuntimeStop("attachment_changed" if attached else "executor_unavailable")

        def __setattr__(self, name, value):
            if name == "session_manager" and value is not None:
                from browser_use.browser.session_manager import SessionManager

                if type(value) is not SessionManager:
                    raise RuntimeStop("adapter_contract_unsupported")

                async def lost_focus(crashed_target_id):
                    # SessionManager normally creates or activates a different
                    # page directly, *without* a BrowserSession event.
                    self._authority_lost()

                value._recover_agent_focus = lost_focus
                original_targets = value.get_all_page_targets

                def startup_targets():
                    pages = original_targets()
                    if attached and self.__dict__.get("_rm_connecting"):
                        if (len(pages) != 1 or pages[0].target_id != target_id or
                                origin_allowed is None or not origin_allowed(pages[0].url)):
                            self._authority_lost()
                            self.require_authority()
                    return pages

                value.get_all_page_targets = startup_targets
            super().__setattr__(name, value)

        async def attach_all_watchdogs(self):
            if self._watchdogs_attached:
                return
            await super().attach_all_watchdogs()
            _guard_watchdogs(self)

        async def connect(self, cdp_url=None):
            # One startup only. A stale/lost connection cannot become a
            # second implicit admission of the browser.
            self.require_authority()
            if self.__dict__.get("_rm_connection_attempted"):
                self._authority_lost()
                self.require_authority()
            object.__setattr__(self, "_rm_connection_attempted", True)
            object.__setattr__(self, "_rm_connecting", True)
            try:
                result = await super().connect(cdp_url=cdp_url)
                object.__setattr__(self, "_rm_connected", True)
                self.require_authority()
                return result
            except BaseException:
                self._authority_lost()
                raise
            finally:
                object.__setattr__(self, "_rm_connecting", False)

        def _attach_ws_drop_callback(self):
            # Do not call upstream's reconnect scheduler.
            root = self._cdp_client_root
            task = getattr(root, "_message_handler_task", None)
            if task is None:
                raise RuntimeStop("adapter_contract_unsupported")

            def lost(future):
                if not future.cancelled():
                    future.exception()  # consume exception; no raw backend diagnostic
                if not self._intentional_stop:
                    self._authority_lost()

            if task.done():
                lost(task)
                self.require_authority()
            else:
                task.add_done_callback(lost)

        async def _auto_reconnect(self, max_attempts=3):
            self._authority_lost()

        async def reconnect(self):
            self._authority_lost()
            self.require_authority()

        async def get_or_create_cdp_session(self, target_id=None, focus=True):
            self.require_authority()
            # Focus can only change at initial setup and during the approved
            # switch below. Other low-level reads may use iframe CDP sessions.
            current = self.agent_focus_target_id
            selected = target_id
            if focus and selected is not None and selected != current:
                if not (self.__dict__.get("_rm_connecting") or
                        selected == self.__dict__.get("_rm_switch_target")):
                    raise RuntimeStop("policy_denied")
            if attached and selected is not None:
                # The only authorized page is the startup target. Focusless
                # same-origin iframe reads retain the upstream CDP path.
                target = self.session_manager.get_target(selected)
                if (selected != attached_target and
                        (focus or not target or target.target_type != "iframe")):
                    raise RuntimeStop("attachment_changed")
            result = await super().get_or_create_cdp_session(target_id=selected, focus=focus)
            self.require_authority()
            return result

        async def on_TabClosedEvent(self, event):
            # Do not call BrowserSession's switch-to-recent/blank-tab path.
            if not self.agent_focus_target_id or event.target_id == self.agent_focus_target_id:
                self._authority_lost()

        async def on_TabCreatedEvent(self, event):
            # A page may create another tab itself, but BrowserSession must
            # not switch to it or apply viewport changes on it in the background.
            if attached and event.target_id != target_id:
                self._authority_lost()

        async def on_CloseTabEvent(self, event):
            raise RuntimeStop("policy_denied")

        async def on_SwitchTabEvent(self, event):
            # The pinned Tools.click may dispatch this automatically. Only
            # switch_approved (called by our committed explicit command)
            # may invoke the base handler.
            raise RuntimeStop("policy_denied")

        async def switch_approved(self, approved_target):
            from browser_use.browser.events import SwitchTabEvent

            self.require_authority()
            if attached or not approved_target or approved_target == self.agent_focus_target_id:
                raise RuntimeStop("policy_denied")
            target = self.session_manager.get_target(approved_target)
            if target is None or origin_allowed is None or not origin_allowed(target.url):
                raise RuntimeStop("stale_target")
            object.__setattr__(self, "_rm_switch_target", approved_target)
            try:
                result = await super().on_SwitchTabEvent(SwitchTabEvent(target_id=approved_target))
                self.require_authority()
                return result
            finally:
                object.__setattr__(self, "_rm_switch_target", None)

        async def on_AgentFocusChangedEvent(self, event):
            self.require_authority()
            # Legitimate explicit switch and navigation already set focus
            # before publishing this event. Never accept a reassignment.
            if event.target_id != self.agent_focus_target_id:
                raise RuntimeStop("policy_denied")
            return await super().on_AgentFocusChangedEvent(event)

        async def on_NavigateToUrlEvent(self, event):
            self.require_authority()
            if event.new_tab:
                raise RuntimeStop("policy_denied")
            return await super().on_NavigateToUrlEvent(event)

        async def _close_extension_options_pages(self):
            # Browser Use may close unrelated extension tabs after navigation.
            # Extensions are disabled for the managed browser.
            return None

        async def stop(self):
            if not attached:
                return await super().stop()
            # Upstream reset clears its reference even if client.stop raised.
            # Capture the actual WebSocket before reset and demand CLOSED, not
            # just a cleared Python field. Restore Chromium's default download
            # policy (the previous CDP override is not queryable).
            from websockets.protocol import State

            self._intentional_stop = True
            root = self._cdp_client_root
            ws = getattr(root, "ws", None)
            restore_failed = root is not None and (ws is None or ws.state is not State.OPEN)
            if root is not None and ws is not None and ws.state is State.OPEN:
                try:
                    await asyncio.wait_for(root.send.Browser.setDownloadBehavior(
                        params={"behavior": "default", "eventsEnabled": False}), timeout=2.0)
                except Exception:
                    restore_failed = True
            await super().stop()
            if (restore_failed or self._cdp_client_root is not None or
                    (root is not None and (ws is None or ws.state is not State.CLOSED))):
                raise RuntimeStop("attachment_detach_unverified")

    return GuardedSession


def _backend_class():
    """SOH's BrowserEnvironment with the browser profile pinned down for a controlled run."""
    from systemone_harness.envs.browser import BrowserEnvironment

    class ControlledBackend(BrowserEnvironment):
        def __init__(self, *, profile_options: dict, operator_approvals=False,
                     attachment_target=None, origin_allowed=None, **kwargs):
            super().__init__(**kwargs)
            self.profile_options = dict(profile_options)
            self.operator_approvals = operator_approvals
            self.attachment_target = attachment_target
            self.origin_allowed = origin_allowed

        async def _start(self):
            if self._session is not None:
                return
            from browser_use import Tools
            from browser_use.browser import BrowserProfile, BrowserSession

            session_class = (_guarded_session_class(BrowserSession, attached=bool(self.cdp_url),
                                                   target_id=self.attachment_target, origin_allowed=self.origin_allowed)
                             if self.cdp_url or self.operator_approvals else BrowserSession)
            if self.cdp_url:
                # Explicitly borrowed browser: do not restore/save its storage, grant
                # permissions, launch a process or take ownership of a profile.
                # Browser Use 0.13.10's validator turns explicit None into a
                # temporary profile; that would enable StorageStateWatchdog.
                # Construct using scratch we own, then remove the profile
                # reference before any startup event (pydantic assignment
                # would create another directory). Never point it at Chrome's
                # real profile. BrowserSession itself reconstructs the profile.
                with tempfile.TemporaryDirectory(prefix=PROFILE_PREFIX) as scratch:
                    profile = BrowserProfile(cdp_url=self.cdp_url, is_local=False, keep_alive=True,
                                             permissions=[], storage_state=None, user_data_dir=scratch, no_viewport=True,
                                             **self.profile_options)
                    self._session = session_class(browser_profile=profile, cdp_url=self.cdp_url, is_local=False)
                    resolved = self._session.browser_profile
                    object.__setattr__(resolved, "user_data_dir", None)
                    if (resolved.user_data_dir is not None or resolved.storage_state is not None or
                            resolved.permissions or not resolved.keep_alive or self._session.is_local):
                        raise RuntimeStop("adapter_contract_unsupported")
            else:
                profile = BrowserProfile(headless=self.headless, executable_path=self.executable_path,
                                         user_data_dir=self.user_data_dir, **self.profile_options)
                self._session = session_class(browser_profile=profile)
            await self._session.start()
            self._tools = Tools()
            self._action_model = self._tools.registry.create_action_model()

    return ControlledBackend


class GenericBrowserAdapter:
    """SystemOneHarness `Environment` plus the prepared-command protocol, for any DOM site."""

    def __init__(self, task: BrowserTask, *, chrome: str | None, profile_dir: str | None = None,
                 sandbox: bool = True, headless: bool = True, attachment: BrowserAttachment | None = None,
                 download_parent: Path | None = None, operator_approvals: bool = False):
        self.task = task
        self._secrets = SecretRedactor(slot.value for slot in task.slots if slot.sensitivity == "secret")
        self.chrome, self.sandbox, self.headless = chrome, sandbox, headless
        self.attachment = attachment
        self._attachment_lock = threading.RLock()
        self._attachment_ws: str | None = None
        self._attachment_lease: AttachmentLease | None = None
        self.detach_verified = False
        self._download_parent = download_parent
        self._operator_approvals = operator_approvals
        self.download_dir: Path | None = None
        if attachment is not None and (profile_dir is not None or chrome is not None):
            raise ValueError("attached browser does not accept a profile or executable")
        self._own_profile = attachment is None and profile_dir is None
        # Browser Use 0.13.10 copies any other Chrome profile into /tmp and never removes the copy.
        # This marker in the directory name is what makes it use (and leave) the directory as given.
        self.profile_dir = None if attachment is not None else (profile_dir or tempfile.mkdtemp(prefix=PROFILE_PREFIX))
        if self.profile_dir is not None:
            os.chmod(self.profile_dir, 0o700)
        self.backend = None
        self._allowed = frozenset(task.allowed_origins)
        self._registry: SlotRegistry | None = None
        self._sink = None
        self._table: dict[tuple[str, str], Target] = {}
        self._observation_id = 0
        self._over_limit = False   # the last capture had more elements than an observation lists
        self._doc: dict = {}
        self.report: dict = {}
        self._pending_effect: dict | None = None
        self.effect_report: dict | None = None
        self.closed = False
        self._killed = False      # set by the watchdog: the driver did not answer and its processes were ended
        # Ownership witness (V0.6 section 11, scope: the session this attempt launched): who the browser is,
        # and who was connected to its debugging port each time we looked.
        self.session: dict | None = None
        self.controllers = {"samples": 0, "own_seen": 0, "foreign_pids": [], "unattributed": 0,
                            "session_changed": False, "errors": 0}

    # ── binding ──
    def bind_runtime(self, registry: SlotRegistry, sink) -> None:
        if type(registry) is not SlotRegistry or not callable(getattr(sink, "handoff", None)):
            raise RuntimeStop("adapter_contract_unsupported")
        self._registry, self._sink = registry, sink

    def rebind_task(self, task: BrowserTask) -> None:
        """A continued session serves the chain's current revision: its slots and its (never wider) origins."""
        self.task = task
        self._secrets.update(slot.value for slot in task.slots if slot.sensitivity == "secret")
        self._allowed = frozenset(task.allowed_origins)
        if self.backend is not None:
            self.backend.start_url = task.start_url
            self.backend.text_chars = MAX_TEXT_CHARS + self._secrets.max_length
            if self.attachment is not None and getattr(self.backend, "_session", None) is not None:
                self.backend._session.browser_profile.allowed_domains = sorted(self._allowed)

    def capabilities(self) -> dict:
        return {**CAPABILITIES, **({"switch_tab": False} if self.attachment is not None else {})}

    # ── lifecycle ──
    def _ensure_backend(self):
        if self.closed or self._killed:
            raise RuntimeStop("attachment_changed" if self.attachment is not None else "executor_unavailable")
        if self.backend is None:
            if self.attachment is not None:
                with self._attachment_lock:
                    if self.closed or self._killed:
                        raise RuntimeStop("attachment_changed")
                    self._attachment_lease = AttachmentLease(self.attachment.port)
                self._attachment_ws = self.attachment.resolve(self._allowed)
                # Fresh private directory for native downloads; never clear
                # it, even after detach or failure. The operator verifies files.
                self.download_dir = Path(tempfile.mkdtemp(prefix="downloads-", dir=self._download_parent))
            options = {"chromium_sandbox": self.sandbox, "enable_default_extensions": False,
                       "highlight_elements": False, "captcha_solver": False, "auto_download_pdfs": False,
                       "allowed_domains": sorted(self._allowed),
                       # Out-of-process frames of other sites are not read at all; content of any other-origin frame is
                       # also dropped in `observe`, which is the rule (an other-origin frame of the same site is in-process).
                       "cross_origin_iframes": False}
            if self._operator_approvals:
                options["permissions"] = []
            if self.attachment is not None:
                # Attached BrowserProfile supplies permissions=[] explicitly.
                options.pop("permissions", None)
                options["downloads_path"] = str(self.download_dir.resolve())
            # The backend's own text map holds labels, never values: a value reaches the page
            # only through the prepared, witnessed text command.
            with self._attachment_lock:
                if self.closed or self._killed:
                    raise RuntimeStop("attachment_changed" if self.attachment is not None else "executor_unavailable")
                self.backend = _backend_class()(
                    profile_options=options, operator_approvals=self._operator_approvals, headless=self.headless, executable_path=self.chrome, cdp_url=self._attachment_ws,
                    start_url=None if self.attachment is not None else self.task.start_url, user_data_dir=self.profile_dir,
                    attachment_target=self.attachment.target_id if self.attachment else None,
                    origin_allowed=self._origin_allowed,
                    text_chars=MAX_TEXT_CHARS + self._secrets.max_length, max_elements=READ_LIMIT,
                    text_values={s.reference: s.reference for s in self.task.slots})
        return self.backend

    def reset(self, goal: str) -> None:
        """First navigation. The caller has already passed it through the dispatch gate."""
        if self.attachment is not None:
            raise RuntimeStop("attachment_restart_unsupported")
        backend = self._ensure_backend()
        backend._run(backend._start())
        actual = str(backend._session.browser_profile.user_data_dir)
        if os.path.realpath(actual) != os.path.realpath(self.profile_dir):
            # Cleanup removes the directory we made; a different one in use would be left behind.
            raise RuntimeStop("adapter_contract_unsupported")
        if self.session is None:   # a restart keeps the facts of the first look, so a new browser would be noticed
            self._record_session()
        backend.reset(goal)

    def close(self) -> None:
        with self._attachment_lock:
            if self.closed:
                return
            self.closed = True
        if self.attachment is not None:
            self._detach()
            return
        try:
            if self.backend is not None and self._killed:
                # After the watchdog the driver's loop may still be stuck in the call that hung, and its close would
                # queue behind it (up to the call bound and a 5 s join). The processes are already gone: stop the loop.
                self.backend._loop.call_soon_threadsafe(self.backend._loop.stop)
            elif self.backend is not None:
                self.backend.close()
        finally:
            if self._own_profile:
                shutil.rmtree(self.profile_dir, ignore_errors=True)

    def _detach(self) -> None:
        """Detach only our connection. Never signal, kill, or delete the owner's browser.

        If the CDP client cannot be shown stopped, keep the lease until this
        process exits. This quarantines an uncertain detach inside a service.
        """
        backend = self.backend
        if backend is None:
            self.detach_verified = True
        else:
            try:
                session = getattr(backend, "_session", None)
                if session is not None:
                    future = asyncio.run_coroutine_threadsafe(session.stop(), backend._loop)
                    try:
                        future.result(timeout=KILLED_CALL_SECONDS if self._killed else ATTACH_DETACH_SECONDS)
                    except Exception:
                        future.cancel()
                        raise
                    if getattr(session, "_cdp_client_root", None) is not None:
                        return
                    backend._session = None
                self.detach_verified = not self._killed
            except Exception:
                self.detach_verified = False
            finally:
                backend._loop.call_soon_threadsafe(backend._loop.stop)
                backend._thread.join(KILLED_CALL_SECONDS)
                if backend._thread.is_alive():
                    self.detach_verified = False
                elif self.detach_verified and not backend._loop.is_closed():
                    backend._loop.close()
        if self.detach_verified and self._attachment_lease is not None:
            self._attachment_lease.release()
            self._attachment_lease = None

    def _check_attachment(self) -> None:
        session = getattr(self.backend, "_session", None)
        require = getattr(session, "require_authority", None)
        if callable(require):
            require()
        if self.attachment is None:
            return
        if self.closed or self._killed or self._attachment_ws is None:
            raise RuntimeStop("attachment_changed")
        self.attachment.resolve(self._allowed, expected_ws=self._attachment_ws)
        session = getattr(self.backend, "_session", None)
        if session is not None and (session.agent_focus_target_id != self.attachment.target_id or
                                    str(session.cdp_url) != self._attachment_ws):
            raise RuntimeStop("attachment_changed")

    def kill(self) -> None:
        """Best-effort hard stop used by the watchdog when the driver does not answer.

        Browser Use handles its events one at a time, so its own stop waits behind the call that hangs (a
        navigation that never loads waited 30 minutes in M5). The caller also ends the browser's processes;
        here every later call into the driver's loop gets a short bound, so the final look and the close
        cannot each wait the backend's default of 120 s."""
        # An attachment may still be in discovery while cancellation arrives.
        # Prevent a later backend start even if there is no backend yet.
        if self.attachment is not None:
            with self._attachment_lock:
                self._killed = True
                self.detach_verified = False
        backend = self.backend
        if backend is None:
            return
        self._killed = True
        backend.timeout = KILLED_CALL_SECONDS
        session = getattr(backend, "_session", None)
        if session is None or (self.attachment is not None and self.closed):
            return
        try:   # asked, not awaited: a borrowed session is only disconnected
            operation = session.stop() if self.attachment is not None else session.kill()
            asyncio.run_coroutine_threadsafe(operation, backend._loop)
        except Exception:
            pass

    # ── observation ──
    async def _capture(self):
        backend = self.backend
        self._check_attachment()
        if self.attachment is not None:
            # First start is an attachment, not a navigation. Refuse changes
            # before asking the backend to capture any page content.
            self._check_attachment()
            await backend._start()
            self._check_attachment()
        obs = await backend._observe()
        session = backend._session
        state = await session.get_browser_state_summary(include_screenshot=False, cached=True)
        nodes = await session.get_selector_map()
        read = obs.candidates
        obs.candidates = within_limit(read, nodes)
        self._over_limit = obs.candidates is not read
        settings = (obs.fields or {}).get("set")
        if self._over_limit and settings:
            obs.fields["set"] = settings[:MAX_ELEMENTS]   # the harness now names values past the limit too
        cdp = await session.get_or_create_cdp_session()
        tree = await cdp.cdp_client.send.Page.getFrameTree(session_id=cdp.session_id)
        frame = tree["frameTree"]["frame"]
        frames: dict[str, dict] = {}

        def walk(branch):
            info = branch.get("frame") or {}
            if info.get("id"):
                frames[info["id"]] = {"url": str(info.get("url") or ""), "loader": info.get("loaderId")}
            for child in branch.get("childFrames") or []:
                walk(child)

        walk(tree["frameTree"])
        history = await cdp.cdp_client.send.Page.getNavigationHistory(session_id=cdp.session_id)
        entries = history.get("entries") or []
        at = history.get("currentIndex", 0)
        previous = entries[at - 1].get("url") if at and at - 1 < len(entries) else None
        doc = {"frame_id": frame.get("id"), "loader_id": frame.get("loaderId"), "target_id": cdp.target_id,
               "url": state.url, "previous_url": previous, "frames": frames}
        self._check_attachment()
        if self.attachment is not None:
            if doc["target_id"] != self.attachment.target_id or not self._origin_allowed(str(doc["url"] or "")):
                raise RuntimeStop("attachment_changed")
        return obs, state, nodes, doc

    def _origin_allowed(self, url: str) -> bool:
        return canonical_origin(url) in self._allowed

    @staticmethod
    def _field_name(node) -> str:
        """The whole accessible name. `_signature` cuts names to MAX_NAME for identity and display; a slot's `fields`
        accept up to 200 characters, and matching a cut name would hide a field with a longer name and let a slot fit
        another field that shares the first MAX_NAME characters (review of PR #14)."""
        return str(getattr(getattr(node, "ax_node", None), "name", None) or "").strip()

    @staticmethod
    def _signature(node) -> tuple:
        attrs = node.attributes or {}
        ax = getattr(node, "ax_node", None)
        disabled = "disabled" in attrs or str(attrs.get("aria-disabled", "")).lower() == "true"
        href = attrs.get("href") or ""
        return (str(node.tag_name or "").lower(), str(getattr(ax, "role", None) or "").lower(),
                str(getattr(ax, "name", None) or "").strip()[:MAX_NAME], str(attrs.get("type") or "").lower(),
                bool(disabled), urlsplit(href).path if href else "", bool(node.is_visible is not False))

    def _scrub(self, text):
        """Filter every known current/previous secret in model-visible text."""
        return self._secrets.text(text)

    def _record_session(self) -> None:
        """The browser this attempt launched: its process (a child of this one) and its debugging port."""
        session = self.backend._session
        process = getattr(getattr(session, "_local_browser_watchdog", None), "_subprocess", None)
        try:
            port = urlsplit(str(session.cdp_url or "")).port
        except ValueError:
            port = None
        facts = {"pid": None, "port": port, "child_of_runtime": False, "created": None, "profile_verified": True}
        try:
            if process is not None:
                facts.update(pid=process.pid, child_of_runtime=process.ppid() == os.getpid(),
                             created=process.create_time())
        except Exception:
            pass
        self.session = facts

    def _sample_controllers(self) -> None:
        """Who holds a connection to the browser's debugging port right now. CDP has no authentication, so any
        local process could attach; a client that is not this process is a second controller."""
        import psutil

        facts, seen = self.session, self.controllers
        if not facts or not facts.get("port"):
            return
        seen["samples"] += 1
        try:
            process = psutil.Process(facts["pid"])
            if process.create_time() != facts["created"]:
                seen["session_changed"] = True
        except Exception:
            seen["session_changed"] = True
        try:
            connections = psutil.net_connections(kind="tcp")
        except Exception:
            seen["errors"] += 1
            return
        mine = os.getpid()
        for conn in connections:
            if conn.status != psutil.CONN_ESTABLISHED or not conn.raddr or conn.raddr.port != facts["port"]:
                continue
            if conn.raddr.ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                continue
            if conn.pid is None:
                seen["unattributed"] += 1          # another user's socket: its owner is not visible to us
            elif conn.pid == mine:
                seen["own_seen"] += 1
            elif conn.pid not in seen["foreign_pids"]:
                seen["foreign_pids"].append(conn.pid)

    def observe(self):
        self._ensure_backend()
        self._sample_controllers()
        obs, state, nodes, doc = self.backend._run(self._capture())
        # A window that has just opened shows about:blank until its page arrives; that is not a
        # policy question. Give it a moment, then report it as the empty page it is.
        for _ in range(BLANK_RETRIES):
            if str(doc["url"] or "") not in BLANK_URLS:
                break
            time.sleep(BLANK_WAIT)
            obs, state, nodes, doc = self.backend._run(self._capture())
        self._doc = doc
        url = str(doc["url"] or "")
        blank = url in BLANK_URLS
        if url.startswith("chrome-error:"):
            raise RuntimeStop("navigation_failed")
        if not blank and not self._origin_allowed(url):
            raise RuntimeStop("policy_denied")
        self._observation_id += 1
        oid = self._observation_id
        granted = self.task.permissions
        main_frame, main_origin = doc["frame_id"], canonical_origin(url)
        usable, skipped_frames, disabled, frames_not_offered = {}, 0, 0, 0
        for index, node in nodes.items():
            if node.frame_id and main_frame and node.frame_id != main_frame:
                # A frame's own element or its document's root: a container, not content. A frame of another origin
                # is counted here: one of another site is out of process and not read at all, so no node of it shows.
                if str(node.node_name or "").upper() in ("IFRAME", "FRAME"):
                    child = doc["frames"].get(node.frame_id)
                    if child is None or canonical_origin(child["url"]) != main_origin:
                        frames_not_offered += 1
                continue
            frames_of, _ = enclosing(node)
            if any((doc["frames"].get(f) is None or canonical_origin(doc["frames"][f]["url"]) != main_origin)
                   for f in frames_of):
                # Content of a frame is offered only when every frame around it holds a document of the page's own
                # origin (`cross_origin_frames: False`). A frame of another origin received a typed value and the
                # form that sent it while the page's origin was the only one allowed (probe of 2026-11-07).
                skipped_frames += 1
                continue
            sig = self._signature(node)
            if not sig[6]:
                continue
            if sig[4]:
                disabled += 1
                continue
            usable[str(index)] = (node, sig, frames_of)
        field_keys = set(obs.candidates.get("text_fields") or {})
        select_keys = {key.partition(":")[0] for key in (obs.candidates.get("options") or {})}
        select_keys |= {k for k, (node, _, _) in usable.items() if str(node.tag_name or "").lower() == "select"}
        table: dict[tuple[str, str], Target] = {}
        elements, fields, options, tabs = {}, {}, {}, {}
        without_slot: list[str] = []

        def base_of(frames_of) -> str:
            """Links and forms resolve against the document that holds them, a frame's own when in a frame."""
            return doc["frames"][frames_of[0]]["url"] if frames_of else url

        def target(kind, key, node, sig, frames_of, **extra):
            attrs = node.attributes or {}
            href = attrs.get("href")
            destination = urljoin(base_of(frames_of), href) if href and kind == "elements" else None
            request = None
            submission = form_submission(node, base_of(frames_of)) if kind == "elements" else None
            if kind == "elements":
                request = ("GET", urlsplit(destination).path) if destination else form_request(node, base_of(frames_of))
            nearest = frames_of[0] if frames_of else None
            return Target(kind=kind, key=key, operation=KIND_OPERATION[kind], index=int(key.partition(":")[0]),
                          backend_node_id=node.backend_node_id, target_id=node.target_id, frame_id=node.frame_id,
                          signature=sig, role=sig[1] or sig[0], name=sig[2], destination=destination,
                          request=request, form_destination=submission[1] if submission else None, field_name=self._field_name(node) if kind == "text_fields" else "",
                          frame_ref=nearest, frame_loader=doc["frames"][nearest]["loader"] if nearest else None, **extra)

        if "click" in granted:
            for key, label in (obs.candidates.get("elements") or {}).items():
                if key in usable and key not in field_keys and key not in select_keys:
                    node, sig, frames_of = usable[key]
                    submits = form_submission(node, base_of(frames_of))
                    if submits and not self._origin_allowed(submits[1]):
                        continue   # a form sending to another origin is no option: the request would leave first
                    entry = target("elements", key, node, sig, frames_of)
                    where = urlsplit(entry.destination).path if entry.destination else ""
                    elements[key] = self._scrub(label + (f" → {where}" if where else ""))
                    table[("elements", key)] = entry
        if "type_text" in granted:
            for key, label in (obs.candidates.get("text_fields") or {}).items():
                if key in usable:
                    node, sig, frames_of = usable[key]
                    if not any(slot.fits(self._field_name(node)) for slot in self.task.slots):
                        without_slot.append(self._scrub(self._field_name(node))[:MAX_NAME])   # nothing may go there: no question for the model
                        continue
                    fields[key] = self._scrub(label)
                    table[("text_fields", key)] = target("text_fields", key, node, sig, frames_of)
        if "select_option" in granted:
            raw_options = obs.candidates.get("options") or {}
            for ordinal, (raw_key, label) in enumerate(raw_options.items()):
                index, _, text = raw_key.partition(":")
                if index in usable:
                    node, sig, frames_of = usable[index]
                    key = raw_key
                    # A dropdown's upstream option key includes its literal
                    # text. Keep that text private; use a collision-free
                    # local ref for sensitive choices, never a secret digest.
                    if self._secrets.contains(key):
                        key = f"{index}:@{ordinal}"
                        while key in raw_options or key in options:
                            key += "@"
                        if self._secrets.contains(key):
                            # e.g. a very short secret coinciding with the
                            # numeric control id. Do not send an unsafe ref.
                            continue
                    options[key] = self._scrub(label)
                    table[("options", key)] = target("options", key, node, sig, frames_of, option_text=text)
        if "switch_tab" in granted and self.attachment is None:
            suffixes = [str(getattr(tab, "target_id", "") or "")[-4:] for tab in state.tabs or []]
            for tab in state.tabs or []:
                tab_id = str(getattr(tab, "target_id", "") or "")
                short = tab_id[-4:]
                if (short and suffixes.count(short) == 1 and not self._secrets.contains(short)
                        and tab_id != doc["target_id"] and self._origin_allowed(str(tab.url or ""))):
                    tabs[short] = self._scrub(str(getattr(tab, "title", "") or tab.url or short))[:MAX_NAME]
                    table[("tabs", short)] = Target(kind="tabs", key=short, operation="switch_tab",
                                                    target_id=tab_id, tab_id=tab_id, name=tabs[short])
        history = {}
        if "go_back" in granted and doc.get("previous_url") and self._origin_allowed(doc["previous_url"]):
            history = {"back": urlsplit(doc["previous_url"]).path or "/"}
            table[("history", "back")] = Target(kind="history", key="back", operation="go_back",
                                                name=history["back"], destination=doc["previous_url"])

        candidates = {}
        if elements:
            candidates["elements"] = elements
        if fields and self._registry is not None:
            candidates["text_fields"] = fields
            candidates["text_values"] = {
                slot.reference: (f"{slot.reference}: {self._scrub(slot.value)[:200]}" if slot.sensitivity == "normal"
                                 else f"{slot.reference}: (secret value, not shown)")
                for slot in self.task.slots
                if any(slot.fits(table[("text_fields", key)].field_name) for key in fields)}
        if options:
            candidates["options"] = options
        if tabs:
            candidates["tabs"] = tabs
        if history:
            candidates["history"] = history
        self._table = table

        # Upstream raw DOM text can include frame content omitted from the
        # admitted controls (same-site, different-origin in-process iframe).
        # Never pass that representation if any frame origin is different or
        # unproven. Retain the filtered control labels and mark partial coverage.
        foreign_frame = any(canonical_origin(frame.get("url") or "") != main_origin
                            for ident, frame in doc["frames"].items() if ident != main_frame)
        omit_summary = bool(foreign_frame or skipped_frames or frames_not_offered)
        if omit_summary:
            obs.text = "\n".join(f"{kind} {key}: {label}" for kind, choices in candidates.items()
                                 if kind != "text_values" for key, label in choices.items())
        # The backend gives at most MAX_TEXT_CHARS plus a bounded
        # lookahead (longest encoded secret) of the body, so known matches
        # intersecting our prefix cannot be clipped before redaction.
        text_cut = len(obs.text) > MAX_TEXT_CHARS
        if text_cut:
            obs.text = self._secrets.prefix(obs.text, MAX_TEXT_CHARS)[:MAX_TEXT_CHARS] + " …"
            settings = (obs.fields or {}).get("set")
            if settings and not omit_summary:
                obs.text += "\nSet so far: " + self._scrub("; ".join(settings)) + "."
        else:
            obs.text = self._scrub(obs.text)
        considered = set(elements) | set(fields) | {k.partition(":")[0] for k in options}
        unreachable = [k for k in usable if k not in considered and k not in select_keys]
        # The scroll offset lives in `page_info`; the summary's own pixels_* attributes stay 0
        # (SystemOneHarness reads those and so never reports content outside the window).
        info = getattr(state, "page_info", None)
        below, above = int(getattr(info, "pixels_below", 0) or 0), int(getattr(info, "pixels_above", 0) or 0)
        reasons = []
        # A kept node can still be withheld below (a field no slot fits), so the count alone is not proof.
        if unreachable and (self._over_limit or len(considered) >= MAX_ELEMENTS):
            reasons.append("control_limit")
        if text_cut:
            reasons.append("text_truncated")
        if blank:
            reasons.append("blank_page")
        if omit_summary:
            reasons.append("frame_content_not_offered")
        if below:
            reasons.append("more_content_below")
        if above:
            reasons.append("more_content_above")
        coverage = {"status": "partial" if reasons else "complete", "reasons": reasons,
                    "controls_total": len(nodes), "controls_offered": len(considered),
                    "controls_not_offered": len(unreachable), "disabled_omitted": disabled,
                    "frame_nodes_omitted": skipped_frames, "frames_not_offered": frames_not_offered,
                    "next_window": "scroll" if (below or above) else None}
        obs.candidates = self._secrets.data(candidates, reject_keys=True)
        obs.text = self._scrub(obs.text)
        # No observation id here: SystemOneHarness hashes these fields to notice an action repeated on an
        # unchanged state, and a fresh id every step would make every state look new (V0.6 section 8).
        # The scroll offset is state too: a page whose text does not change as it scrolls (the whole text is read,
        # new items load only near the bottom) is a different view after each scroll. SystemOneHarness hashes
        # these fields for its own "same action on the same state" stop, so the offset belongs here as well.
        obs.fields = self._secrets.data({"url": url, "title": str(state.title or ""), "controls": len(considered),
                      "tabs": len(tabs) + 1, "coverage": coverage, "scroll_y": above})
        self.report = {
            "observation_id": oid, "url": url, "coverage": coverage,
            "text_chars": len(obs.text), "options": {kind: len(values) for kind, values in candidates.items()
                                                      if kind != "text_values"},
            "option_list": [{"ref": f"{oid}:{kind}:{key}", "operation": KIND_OPERATION.get(kind, "go_back"),
                             "role": entry.role, "name": self._scrub(
                                 self._field_name(usable[str(entry.index)][0])
                                 if str(entry.index) in usable else entry.name)[:MAX_NAME],
                             **({"slot_refs": [slot.reference for slot in self.task.slots if slot.fits(entry.field_name)]}
                                if kind == "text_fields" else {})}
                            for (kind, key), entry in table.items()],
            "fields_without_slot": without_slot,
            "signature": self._page_signature(obs, self._scrub(url)), "scroll_y": above}
        if self._pending_effect is not None:
            self.effect_report = self._assess_effect(self._pending_effect, nodes)
            self._pending_effect = None
        return obs

    # ── verification (V0.6 section 11) ──
    def inspect(self, anchor: str, field_name: str) -> dict | None:
        """Run the verifier's read-only probe in the main frame. The result holds page text: it goes to
        the verifier, not to the journal."""
        from reflexmesh.verification.page_verifier import PROBE

        async def probe():
            self._check_attachment()
            cdp = await self.backend._session.get_or_create_cdp_session()
            expression = f"({PROBE})({json.dumps(anchor)}, {json.dumps(field_name)})"
            answer = await cdp.cdp_client.send.Runtime.evaluate(
                params={"expression": expression, "returnByValue": True}, session_id=cdp.session_id)
            return (answer.get("result") or {}).get("value")

        if self.backend is None:
            return None
        return self.backend._run(probe())

    def document_id(self) -> str | None:
        """The loader of the document last observed: a new one means the document was opened again."""
        return self._doc.get("loader_id")

    def reopen(self) -> None:
        """Open the observed document again (a GET of its URL; a form is never resubmitted). The caller has
        passed it through the dispatch gate."""
        backend = self.backend
        self._check_attachment()
        backend._run(backend._session.navigate_to(str(self.report["url"])))
        backend._run(asyncio.sleep(1.0))

    @staticmethod
    def _page_signature(obs, url: str) -> str:
        """The essential state (V0.6 section 8): URL, visible text and the values set so far. Browser Use
        renumbers every control on every capture and marks new ones with `*`; neither is a new state."""
        return hashlib.sha256((url + "\n" + essential_text(obs.text)).encode("utf-8", "replace")).hexdigest()[:16]

    def _assess_effect(self, pending: dict, nodes) -> dict:
        """What the page shows after the action. A UI observation, never a server effect."""
        report = {"action_id": pending["action_id"], "operation": pending["operation"], "source": "ui_observation",
                  "url_changed": self.report["url"] != pending["url"],
                  "content_changed": self.report["signature"] != pending["signature"],
                  "server_effect": "unknown"}
        if pending["operation"] == "type_text":
            node = next((n for n in nodes.values() if n.backend_node_id == pending.get("backend_node_id")), None)
            expected = self._registry.resolve(pending["slot_ref"])._value if self._registry else None
            shown = str((node.attributes or {}).get("value", "")) if node is not None else None
            report["field_present"] = node is not None
            report["field_shows_slot_value"] = (shown == expected) if shown is not None and expected is not None else None
        return report

    # ── admission ──
    def _stale(self):
        raise RuntimeStop("stale_target")

    def _find(self, nodes, entry: Target):
        for index, node in nodes.items():
            if node.backend_node_id == entry.backend_node_id and node.target_id == entry.target_id:
                return str(index), node
        return None, None

    def prepare(self, action: str, params: dict) -> PreparedBrowserAction:
        """Admit against the table of the last observation, re-check the live page, resolve once."""
        if type(action) is not str or type(params) is not dict:
            raise RuntimeStop("invalid_action")
        captured = dict(params)
        operation = action
        self._check_attachment()
        if operation not in self.task.permissions or not self.capabilities().get(operation):
            raise RuntimeStop("policy_denied")
        if any(type(v) is not str for v in captured.values()):
            raise RuntimeStop("invalid_action")
        risk = "read" if operation in READ_OPERATIONS else "write"
        oid = self._observation_id
        if operation == "wait":
            self._exact(captured, set())
            return PreparedBrowserAction(action, operation, risk, oid, "wait", ())
        if operation == "scroll":
            self._exact(captured, {"direction"})
            if captured["direction"] not in ("up", "down"):
                raise RuntimeStop("invalid_action")
            return PreparedBrowserAction(action, operation, risk, oid, f"scroll:{captured['direction']}",
                                         tuple(captured.items()))
        if operation == "go_back":
            self._exact(captured, {"to"})
            entry = self._table.get(("history", captured["to"]))
            if entry is None:
                raise RuntimeStop("invalid_action")
            _, _, _, doc = self.backend._run(self._capture())
            if doc["loader_id"] != self._doc.get("loader_id") or doc["previous_url"] != entry.destination:
                self._stale()
            return PreparedBrowserAction(action, operation, risk, oid, "history:back", (("to", "back"),),
                                         entry, entry.destination)
        kind, name = ACTION_KIND[operation]
        expected_keys = {name, "value"} if operation == "type_text" else {name}
        self._exact(captured, expected_keys)
        entry = self._table.get((kind, captured[name]))
        if entry is None:
            raise RuntimeStop("invalid_action")
        if entry.destination is not None and not self._origin_allowed(entry.destination):
            raise RuntimeStop("policy_denied")
        text = None
        if operation == "type_text":
            if self._registry is None or self._sink is None:
                raise RuntimeStop("adapter_contract_unsupported")
            try:
                resolved = self._registry.resolve(captured["value"])
            except ValueError:
                raise RuntimeStop("invalid_action") from None
            if not next(slot for slot in self.task.slots if slot.reference == captured["value"]).fits(entry.field_name):
                raise RuntimeStop("slot_field_mismatch")
        fresh_obs, state, nodes, doc = self.backend._run(self._capture())
        if operation == "switch_tab":
            # What matters is the destination tab, not the page in front (which may be blank).
            tab = next((t for t in state.tabs or [] if str(getattr(t, "target_id", "")) == entry.tab_id), None)
            if tab is None or not self._origin_allowed(str(tab.url or "")):
                self._stale()
            params_fresh = (("tab", entry.key),)
        else:
            if doc["loader_id"] != self._doc.get("loader_id") or doc["frame_id"] != self._doc.get("frame_id") \
                    or not self._origin_allowed(str(doc["url"] or "")):
                self._stale()
            index, node = self._find(nodes, entry)
            if node is None or self._signature(node) != entry.signature:
                self._stale()
            if entry.frame_ref is not None:
                # The main document's loader says nothing about a frame's: the frame must still hold the document
                # the target was observed in (F02). A reloaded frame also renews its nodes, so this is a second guard.
                fresh = doc["frames"].get(entry.frame_ref)
                if fresh is None or fresh["loader"] != entry.frame_loader:
                    self._stale()
            if operation == "select_option":
                raw_choice = f"{index}:{entry.option_text}"
                if raw_choice not in (fresh_obs.candidates.get("options") or {}):
                    self._stale()
                params_fresh = (("option", raw_choice),)
            elif operation == "type_text":
                # The signature cuts names to MAX_NAME, so a label changed after the first 80 characters passes it; the
                # slot was allowed for the name observed, and a field renamed since is not that field (review of #14).
                if self._field_name(node) != entry.field_name:
                    self._stale()
                params_fresh = (("field", index), ("value", captured["value"]))
                text = PreparedTextCommand(int(index), resolved)
            else:
                params_fresh = (("element", index),)
        return PreparedBrowserAction(action, operation, risk, oid, f"{oid}:{kind}:{entry.key}", params_fresh,
                                     entry, entry.destination, text)

    @staticmethod
    def _exact(params: dict, keys: set) -> None:
        if set(params) != keys:
            raise RuntimeStop("invalid_action")

    # ── execution ──
    def _approval_capture(self):
        """Read the current page; do not extend the last observation's authority."""
        self._check_attachment()
        obs, state, nodes, doc = self.backend._run(self._capture())
        if (not self._origin_allowed(str(doc.get("url") or "")) or
                any(doc.get(key) != self._doc.get(key) for key in ("url", "target_id", "loader_id", "frame_id"))):
            self._stale()
        return obs, state, nodes, doc

    def approval_intent(self, prepared: PreparedBrowserAction, scope: str):
        from reflexmesh.runtime.action_approval import ActionIntent, digest

        operation = prepared.operation
        page = str(self.report.get("url") or "")
        detail = {"operation": operation, "page": page, "task_id": self.task.task_id, "goal": self.task.goal,
                  "target": "", "destination": "", "reason": "unknown_effect"}
        if operation in ("wait", "scroll"):
            self._check_attachment()
            return ActionIntent(operation, digest(scope, page, prepared.observation_id, prepared.ref),
                                None, True, self._secrets.data(detail))
        obs, state, nodes, doc = self._approval_capture()
        entry = prepared.target
        rule = None
        basic = False
        actual = None
        if entry is None:
            self._stale()
        if operation == "go_back":
            if doc.get("previous_url") != entry.destination:
                self._stale()
            detail.update(target="Back", destination=entry.destination or "", reason="history_may_resubmit")
        elif operation == "switch_tab":
            tab = next((t for t in state.tabs or [] if str(getattr(t, "target_id", "")) == entry.tab_id), None)
            if tab is None or not self._origin_allowed(str(tab.url or "")):
                self._stale()
            detail.update(target=entry.name, destination=str(tab.url), reason="new_tab")
        else:
            index, node = self._find(nodes, entry)
            if node is None or self._signature(node) != entry.signature:
                self._stale()
            if entry.frame_ref is not None:
                frame = doc["frames"].get(entry.frame_ref) or {}
                if frame.get("loader") != entry.frame_loader or canonical_origin(frame.get("url")) != canonical_origin(page):
                    self._stale()
            base = doc["frames"][entry.frame_ref]["url"] if entry.frame_ref else page
            attrs = dict(node.attributes or {})
            href = urljoin(base, attrs["href"]) if attrs.get("href") and operation == "click" else None
            submit = form_submission(node, base) if operation == "click" else None
            request = ("GET", urlsplit(href).path) if href else (submit[0], urlsplit(submit[1]).path) if submit else None
            if href != entry.destination or request != entry.request or (submit[1] if submit else None) != entry.form_destination:
                self._stale()
            if submit and not self._origin_allowed(submit[1]):
                raise RuntimeStop("policy_denied")
            if href and not self._origin_allowed(href):
                raise RuntimeStop("policy_denied")
            params = dict(prepared._parameters)
            expected = (params.get("option", "").partition(":")[0] if operation == "select_option"
                        else params.get("field") if operation == "type_text" else params.get("element"))
            if index != expected:
                self._stale()
            if operation == "select_option" and f"{index}:{entry.option_text}" not in (obs.candidates.get("options") or {}):
                self._stale()
            # Exact observed node and full destination, including parameters. Neither labels nor the model
            # alone can make a button a routine action. Parent attributes include form/handler context.
            ancestry = []
            parent = node.parent_node
            in_form = False
            while parent is not None and len(ancestry) < 64:
                tag = str(parent.tag_name or "").lower()
                in_form |= tag == "form"
                ancestry.append((tag, dict(parent.attributes or {})))
                parent = parent.parent_node
            full_name = self._field_name(node)
            actual = (entry.backend_node_id, entry.target_id, entry.frame_ref, entry.frame_loader,
                      entry.signature, attrs, ancestry, full_name, href, submit, entry.option_text)
            slot = next((x for x in self.task.slots if x.reference == prepared.slot_ref), None)
            if operation == "type_text" and (slot is None or full_name != entry.field_name or
                                             prepared._text is None or prepared._text._value != slot.value):
                self._stale()
            detail.update(target=full_name or entry.name or entry.role,
                          destination=href or (submit[1] if submit else ""),
                          **({"method": request[0]} if request else {}),
                          **({"option": entry.option_text} if entry.option_text is not None else {}))
            if slot is not None:
                detail.update(slot_ref=slot.reference, value=slot.value if slot.sensitivity == "normal" else None,
                              secret=slot.sensitivity != "normal")
                actual = (*actual, slot.reference, slot.sensitivity, digest(slot.value))
            # Positive structural allowlist, plus a conservative hint veto (not a semantic proof).
            # Javascript listeners and even GET can still have side effects. Workbench discloses this.
            hints = " ".join((full_name, href or "", str(attrs.get("id", "")), str(attrs.get("name", "")),
                              str(attrs.get("autocomplete", "")))).lower()
            sensitive_hint = re.search(
                r"delete|remove|destroy|payment|checkout|transfer|purchase|refund|withdraw|reset|revoke|disable|cancel|sign(?:out|ature)|logout|"
                r"password|passwd|otp|one.time|credit.card|confirm|submit|unsubscribe|"
                r"удал|оплат|плат[её]ж|перев[ое]д|купить|подпис|отправ|подтверд|парол|код.?подтвер|выход|отмен|сброс|отозв",
                unquote(hints))
            inline_handlers = any(str(k).lower().startswith("on") for _, a in ancestry for k in a) or any(
                str(k).lower().startswith("on") for k in attrs)
            ordinary_link = False
            if operation == "click" and href:
                parts = urlsplit(href)
                ordinary_link = (entry.signature[0] == "a" and entry.role in ("a", "link") and
                                 canonical_origin(href) == canonical_origin(page) and not parts.query and
                                 not parts.fragment and parts.username is None and parts.password is None and
                                 "download" not in attrs and not any("method" in str(k).lower() for k in attrs) and
                                 attrs.get("target", "_self") in ("", "_self") and
                                 not submit and not in_form and not entry.frame_ref and parent is None and
                                 not sensitive_hint and not inline_handlers)
            if ordinary_link:
                basic = True
                detail["reason"] = "ordinary_link"
            # Exact non-secret field/slot may be remembered after individual operator review.
            # Not automatic in basic mode: input can autosave. Credentials and unknown fields cannot be remembered.
            ordinary_field = (operation == "type_text" and slot is not None and slot.sensitivity == "normal" and
                              entry.signature[0] in ("input", "textarea") and
                              entry.signature[3] in ("", "text", "search", "email", "tel", "url", "number") and
                              attrs.get("autocomplete", "") in ("", "off") and not entry.frame_ref and
                              not sensitive_hint and not inline_handlers and parent is None)
            ordinary_select = (operation == "select_option" and entry.signature[0] == "select" and
                               entry.option_text is not None and "multiple" not in attrs and
                               not entry.frame_ref and not sensitive_hint and not inline_handlers and parent is None)
            if ordinary_field:
                detail["reason"] = "normal_field_may_autosave"
                if entry.signature[3] == "search" and entry.role == "searchbox":
                    basic = True
                    detail["reason"] = "search_field"
            if ordinary_select:
                detail["reason"] = "selection_may_autosave"
            if ordinary_link or ordinary_field or ordinary_select:
                rule = digest(scope, page, doc["target_id"], doc["loader_id"], operation, actual,
                              essential_text(obs.text) if ordinary_field or ordinary_select else None)
            if submit:
                detail["reason"] = "form_submission"
            elif slot is not None and slot.sensitivity != "normal":
                detail["reason"] = "secret_input"
        # Current observation identity, exact discovered command, full visible state and interactive
        # attributes. Changes since operator approval invalidate it; no page content leaves the process.
        controls = sorted((str(i), getattr(n, "backend_node_id", None), self._signature(n),
                           dict(n.attributes or {})) for i, n in nodes.items())
        binding = digest(scope, prepared.observation_id, prepared.ref, prepared.operation,
                         prepared._parameters, doc, actual, essential_text(obs.text), controls,
                         detail.get("destination"))
        return ActionIntent(operation, binding, rule, basic, self._secrets.data(detail))

    def reopen_intent(self, scope: str):
        from reflexmesh.runtime.action_approval import ActionIntent, digest

        obs, _, nodes, doc = self._approval_capture()
        page = str(self.report["url"])
        return ActionIntent("navigate", digest(scope, "reopen", doc, essential_text(obs.text),
                                               sorted((str(i), self._signature(n), dict(n.attributes or {}))
                                                      for i, n in nodes.items())),
                            None, False, self._secrets.data({"operation": "navigate", "page": page, "destination": page,
                                          "task_id": self.task.task_id, "goal": self.task.goal, "target": "Reopen",
                                          "reason": "reopen_may_have_effect"}))

    def execute_prepared(self, prepared: PreparedBrowserAction, action_id: int):
        if type(prepared) is not PreparedBrowserAction:
            raise RuntimeStop("adapter_contract_unsupported")
        self._check_attachment()
        self._pending_effect = {"action_id": action_id, "operation": prepared.operation,
                                "url": self.report.get("url"), "signature": self.report.get("signature"),
                                "slot_ref": prepared.slot_ref,
                                "backend_node_id": prepared.target.backend_node_id if prepared.target else None}
        if prepared.action == "type_text":
            from reflexmesh.adapters.system_one.text_dispatch import dispatch_text

            if prepared._text is None or self._sink is None:
                raise RuntimeStop("adapter_contract_unsupported")
            result = dispatch_text(self.backend, prepared._text, action_id, self._sink)
            result.text = self._scrub(result.text)
            return result
        if prepared._text is not None:
            raise RuntimeStop("adapter_contract_unsupported")
        params = dict(prepared._parameters)
        if prepared.action == "go_back":
            params = {}
        # Explicit committed switch: use the frozen full target identity,
        # not Browser Use's suffix-based lookup or auto-switch event.
        switch = getattr(getattr(self.backend, "_session", None), "switch_approved", None)
        if prepared.action == "switch_tab" and callable(switch):
            from systemone_harness.environment import Result

            self.backend._run(switch(prepared.target.tab_id))
            return Result(text="Switched to the approved tab.")
        result = self.backend.execute(prepared.action, params)
        text = result.text
        if callable(switch) and prepared.action == "click":
            # Pinned Tools.click's automatic switch helper reports success
            # even if its event was rejected (raise_if_any=False). Do not
            # let the controller's history claim that a denied switch ran.
            text = re.sub(r"Automatically switched to new tab(?: \(tab_id: [^)]*\))?\.",
                          "A new tab may have opened; observe and switch explicitly.", text)
        result.text = self._scrub(text)
        return result

    def state_key(self, prepared: PreparedBrowserAction) -> str:
        """Identity of "this action on this page state", for the repeat check: the same target on
        an unchanged page is a repeat, the same button on a page that moved on is not. The target is
        named by what it is (role, name, option, destination, slot), never by Browser Use's index.

        A scroll is keyed by where the window is as well: the signature has no scroll offset, so on a page whose
        text stays the same (M5 `quotes-scroll`) every second scroll down looked like a repeat. A scroll that did
        not move the window (the end of the page) keeps its key and is still refused."""
        key = f"{action_identity(prepared)}@{self.report.get('signature', '')}"
        if prepared.operation == "scroll":
            key += f"@y{self.report.get('scroll_y', 0)}"
        return key

    def mutation_key(self, prepared: PreparedBrowserAction) -> str:
        """Identity of "this change on this document", for unknown-effect repeats (V0.6 section 9). A
        write changes what the page shows (a saved note appears in the list), so the page state is not
        the key: the same Save on the same order is the same operation however the page moved on."""
        parts = urlsplit(str(self.report.get("url") or ""))
        # The query can carry typed values (`?q=...`) and the journal keeps only paths: it goes in as a digest.
        query = hashlib.sha256(self._scrub(parts.query).encode()).hexdigest()[:12] if parts.query else ""
        return f"{action_identity(prepared)}@{parts.scheme}://{parts.netloc}{parts.path}?{query}"
