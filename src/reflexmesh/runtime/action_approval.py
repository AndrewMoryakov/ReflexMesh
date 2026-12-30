"""Operator approvals for the Workbench service, separate from agent task authority.

No disk credentials, model decisions, or task-supplied risk labels. A permit is
consumed by the same controlled environment that will commit the dispatch.
This is a user-intent fence, not a Javascript/network or same-user OS sandbox.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from reflexmesh.runtime.runner import RuntimeStop

MODES = ("ask", "basic")
APPROVAL_SECONDS = 120.0
MAX_RULES = 256
MAX_PENDING = 32


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class ActionIntent:
    operation: str
    binding: str                    # exact live command/observation state
    rule: str | None                 # scoped, exact repeat rule, never a wildcard
    basic: bool
    detail: dict = field(repr=False) # private operator display; never journal this object


@dataclass
class _Pending:
    intent: ActionIntent
    expires: float
    decision: str | None = None


@dataclass
class _Permit:
    binding: str
    rule: str | None
    generation: int
    expires: float
    source: str
    used: bool = False


class ApprovalBroker:
    def __init__(self, mode: str, operator_key: str, *, expires_at=float("inf")):
        if mode not in MODES or type(operator_key) is not str or not re.fullmatch(r"[a-f0-9]{64}", operator_key):
            raise ValueError("invalid operator approval configuration")
        bytes.fromhex(operator_key)
        self.mode = mode
        self._key = operator_key
        self._condition = threading.Condition()
        self._pending: dict[str, _Pending] = {}
        self._rules: set[str] = set()
        self._generation = 0
        self._closed = False
        self._expires = expires_at

    def authenticates(self, key) -> bool:
        return type(key) is str and len(key) == 64 and key.isascii() and hmac.compare_digest(self._key, key)

    def public_status(self) -> dict:
        with self._condition:
            return {"mode": self.mode, "waiting": sum(p.decision is None and time.monotonic() < p.expires
                                                       for p in self._pending.values())}

    def operator_status(self) -> dict:
        with self._condition:
            now = time.monotonic()
            return {"mode": self.mode, "remembered": len(self._rules), "pending": [
                {"id": key, "seconds": max(0, int(p.expires - now)), "can_remember": p.intent.rule is not None,
                 **p.intent.detail}
                for key, p in self._pending.items() if p.decision is None and p.expires > now]}

    def decide(self, request_id, decision) -> bool:
        if type(request_id) is not str or type(decision) is not str or decision not in ("once", "always", "deny"):
            return False
        with self._condition:
            p = self._pending.get(request_id)
            if (self._closed or p is None or p.decision is not None or time.monotonic() >= p.expires or
                    (decision == "always" and (p.intent.rule is None or
                                                (p.intent.rule not in self._rules and len(self._rules) >= MAX_RULES)))):
                return False
            p.decision = decision
            self._condition.notify_all()
            return True

    def clear(self, *, close=False):
        """Revoke remembered permissions AND every outstanding permit, including automatic ones."""
        with self._condition:
            self._generation += 1
            self._rules.clear()
            self._closed |= close
            self._condition.notify_all()

    def authorize(self, intent: ActionIntent, gate) -> _Permit:
        remaining = gate.remaining()  # raises on cancel/terminal/deadline
        expires = min(self._expires, time.monotonic() + min(APPROVAL_SECONDS, remaining if remaining is not None else APPROVAL_SECONDS))
        with self._condition:
            generation = self._generation
            if self._closed or time.monotonic() >= expires:
                raise RuntimeStop("approval_expired")
            source = ("read" if intent.operation in ("wait", "scroll") else
                      "remembered" if intent.rule is not None and intent.rule in self._rules else
                      "basic" if self.mode == "basic" and intent.basic else None)
            if source:
                return _Permit(intent.binding, intent.rule, generation, expires, source)
            if len(self._pending) >= MAX_PENDING:
                raise RuntimeStop("approval_queue_full")
            key = secrets.token_hex(16)
            p = self._pending[key] = _Pending(intent, expires)
            try:
                while True:
                    gate.remaining()
                    if self._closed or generation != self._generation:
                        raise RuntimeStop("approval_revoked")
                    if time.monotonic() >= expires:
                        raise RuntimeStop("approval_expired")
                    if p.decision == "deny":
                        raise RuntimeStop("approval_denied")
                    if p.decision is not None:
                        return _Permit(intent.binding, intent.rule, generation, expires, p.decision)
                    self._condition.wait(timeout=min(0.2, max(0.0, expires - time.monotonic())))
            finally:
                self._pending.pop(key, None)

    def commit(self, permit: _Permit, intent: ActionIntent, commit):
        """Serialize revocation and one-use consent with dispatch admission, not network effects."""
        with self._condition:
            if (self._closed or permit.used or permit.generation != self._generation or
                    intent.binding != permit.binding or intent.rule != permit.rule):
                raise RuntimeStop("approval_revoked")
            if time.monotonic() >= permit.expires:
                raise RuntimeStop("approval_expired")
            permit.used = True
            result = commit()  # gate rechecks deadline, cancellation, live permission revision
            if permit.source == "always" and permit.rule is not None and len(self._rules) < MAX_RULES:
                self._rules.add(permit.rule)
            return result
