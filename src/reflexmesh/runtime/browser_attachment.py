"""Operator-owned Chromium connection. No profile, credential or cookie copying.

Only a numeric loopback HTTP discovery endpoint and an explicit page target are
accepted. The pinned Browser Use connects at browser scope, so a dedicated
single-page instance is required (not a shared multi-tab personal browser).
"""
from __future__ import annotations

import http.client
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from reflexmesh.contracts.browser import canonical_origin, PERMISSIONS
from reflexmesh.runtime.runner import RuntimeStop

MAX_DISCOVERY_BYTES = 256 * 1024
# Browser UI that is listed as a "page" target but is not a tab. Edge opens its download
# flyout after a download. Exact addresses only: any other second page still stops the attempt,
# and the adapter separately refuses a change of the focused target.
BROWSER_UI_PAGES = frozenset({"edge://downloads/hub"})


def tab_pages(targets: list) -> list:
    """Page targets of a CDP discovery list that count as tabs."""
    return [t for t in targets if t.get("type") == "page" and t.get("url") not in BROWSER_UI_PAGES]


@dataclass(frozen=True)
class SessionGrant:
    """Operator authority, not a task's self-declared scope. Process-local lifetime."""
    origins: frozenset[str]
    permissions: frozenset[str]
    browser_ws: str
    expires_at: float

    def __post_init__(self):
        if (type(self.origins) is not frozenset or not self.origins or
                any(type(o) is not str or canonical_origin(o) != o for o in self.origins) or
                type(self.permissions) is not frozenset or not self.permissions <= PERMISSIONS - {"switch_tab"} or
                type(self.browser_ws) is not str or
                not isinstance(self.expires_at, (int, float)) or not 0 < self.expires_at < float("inf")):
            raise ValueError("invalid session grant")

    def check(self, task):
        if time.monotonic() >= self.expires_at:
            return "session_grant_expired"
        if not set(task.allowed_origins) <= self.origins or not task.permissions <= self.permissions:
            return "session_grant_scope_denied"
        return None


@dataclass(frozen=True)
class BrowserAttachment:
    endpoint: str
    target_id: str
    allow_model_observations: bool = False
    grant: SessionGrant | None = None
    port: int = field(init=False)

    def __post_init__(self):
        if type(self.endpoint) is not str or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/?", self.endpoint):
            raise ValueError("attach endpoint must be http://127.0.0.1:PORT")
        port = urlsplit(self.endpoint).port
        if port is None or not 1 <= port <= 65535:
            raise ValueError("attach port is invalid")
        if type(self.target_id) is not str or not re.fullmatch(r"[a-fA-F0-9]{32}", self.target_id):
            raise ValueError("attach target must be a full Chromium page target ID")
        if type(self.allow_model_observations) is not bool:
            raise ValueError("invalid observation consent")
        if self.grant is not None and (not isinstance(self.grant, SessionGrant) or not re.fullmatch(
                rf"ws://127\.0\.0\.1:{port}/devtools/browser/[a-fA-F0-9-]+", self.grant.browser_ws)):
            raise ValueError("grant browser identity must belong to the selected endpoint")
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "endpoint", f"http://127.0.0.1:{port}")

    def _get(self, path: str):
        # No environment proxy, redirect, arbitrary host, or response body in errors.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2.0)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("discovery status")
            body = response.read(MAX_DISCOVERY_BYTES + 1)
            if len(body) > MAX_DISCOVERY_BYTES:
                raise ValueError("discovery response limit")
            return json.loads(body)
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            raise RuntimeStop("attachment_unavailable") from None
        finally:
            conn.close()

    def resolve(self, origins, *, expected_ws: str | None = None) -> str:
        if self.grant is not None:
            if time.monotonic() >= self.grant.expires_at:
                raise RuntimeStop("session_grant_expired")
            if not set(origins) <= self.grant.origins:
                raise RuntimeStop("policy_denied")
            if expected_ws is not None and expected_ws != self.grant.browser_ws:
                raise RuntimeStop("attachment_changed")
            expected_ws = self.grant.browser_ws
        version = self._get("/json/version")
        ws = version.get("webSocketDebuggerUrl") if type(version) is dict else None
        # Never follow a discovery response outside the exact chosen local endpoint.
        pattern = rf"ws://127\.0\.0\.1:{self.port}/devtools/browser/[a-fA-F0-9-]+"
        if type(ws) is not str or not re.fullmatch(pattern, ws):
            raise RuntimeStop("attachment_unavailable")
        if expected_ws is not None and ws != expected_ws:
            raise RuntimeStop("attachment_changed")
        targets = self._get("/json/list")
        if type(targets) is not list or any(type(t) is not dict for t in targets):
            raise RuntimeStop("attachment_unavailable")
        pages = tab_pages(targets)
        if len(pages) != 1 or pages[0].get("id") != self.target_id:
            raise RuntimeStop("attachment_scope_changed")
        url = pages[0].get("url")
        if type(url) is not str or canonical_origin(url) not in origins:
            raise RuntimeStop("policy_denied")
        return ws


class AttachmentLease:
    """An OS lock per endpoint, across ReflexMesh processes of the same user.

    Do not unlink the lock file (another process may already have its inode
    open). A failed/uncertain detach intentionally keeps the process's lock.
    OS releases it when the owning process exits.
    """

    def __init__(self, port: int):
        self._fd: int | None = None
        home = Path.home() / ".reflexmesh" / "attachment-locks"
        try:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(home / f"cdp-{port}.lock",
                         os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                if os.name == "nt":
                    import msvcrt
                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"\x00")
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise RuntimeStop("attachment_busy") from None
            self._fd = fd
        except OSError:
            raise RuntimeStop("attachment_unavailable") from None

    def release(self):
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
