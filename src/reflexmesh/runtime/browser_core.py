"""Handoff and continuation in the same browser session (V0.6 section 10, M3).

`BrowserCore` is the embedding surface of section 14: `execute(task)`, `resume(continuation)`, `cancel(chain_id)`.
A chain is one task across its attempts. It owns what must outlive an attempt: the shared budget (one deadline from
the chain's start, steps and model calls counted across attempts), the browser session, the effect registry (every
action of every attempt, and the repeat guard's memory), confirmed constraint failures, the claims of registered
checks, the owner epoch and the one continuation token that is outstanding.

An attempt that asks for help ends `incomplete/needs_handoff` and keeps that status forever. If its session can be
handed over (no driver-level unknown effect, nothing in flight, handoffs left), the chain keeps the browser open and
issues a one-time token with a lease (60 s by default, never past the deadline). When the lease runs out the browser
is closed and the token is dead. `resume` redeems the token and starts a new linked attempt in the same session with a
new owner epoch and a fresh observation; the old attempt's gate is terminal, so its environment cannot dispatch.

Two continuation modes:
  * `jev`: a new attempt runs the ordinary loop, optionally on a new task revision (same task, nothing wider);
  * `llm`: the caller proposes one action at a time from the fresh finite options (`BrowserProgress`), at most five
    per handoff, each through the same admission and gate; then `return_to_jev` or `stop`.

A one-shot CLI process holds no session between calls, so it never advertises resume (section 14).
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import secrets
import threading
import time
import uuid
from pathlib import Path

from reflexmesh.contracts.browser import BrowserTask, validate_json_payload
from reflexmesh.contracts.task import ValidationError

LEASE_SECONDS = 60.0
ASSIST_STEPS = 5


def _error(code: str, **detail) -> dict:
    return {"schema_version": "browser-error/0.1", "error": {"code": code, **detail}}


def accept_revision(old: BrowserTask, new: BrowserTask) -> str | None:
    """None when `new` may continue `old`'s chain (section 14), else the reason it may not."""
    if new.task_id != old.task_id:
        return "different_task"
    if new.revision <= old.revision:
        return "revision_not_newer"
    if not new.permissions <= old.permissions or not set(new.allowed_origins) <= set(old.allowed_origins):
        return "authority_widened"
    a, b = old.limits, new.limits
    if (b.wall_seconds > a.wall_seconds or b.max_steps > a.max_steps or b.max_model_calls > a.max_model_calls or
            b.max_handoffs > a.max_handoffs):
        return "budget_widened"
    before = {s.reference: s for s in old.slots}
    for slot in new.slots:
        kept = before.get(slot.reference)
        # An old reference never points at a new value: a changed value needs a new version.
        if kept is not None and (kept.value != slot.value or kept.sensitivity != slot.sensitivity or
                                 kept.fields != slot.fields):
            return "slot_reference_redirected"
    return None


class TaskChain:
    def __init__(self, task: BrowserTask, out_dir: Path | None, lease_seconds: float):
        self.chain_id = uuid.uuid4().hex
        self.session_id = uuid.uuid4().hex
        self.task = task
        self.root_limits = task.limits  # original contract, not the effective allowance after revision
        self.started = time.monotonic()
        self.out_dir = out_dir / f"chain-{self.chain_id}" if out_dir is not None else None   # one folder per chain
        self.lease_seconds = lease_seconds
        self.lock = threading.RLock()
        self.used = {"steps": 0, "model_calls": 0}
        self.handoffs_used = 0
        self.owner_epoch = 0
        self.attempts: list[str] = []
        self.session = None                 # only an idle, quiescent GenericBrowserAdapter from a handoff
        self._parked_attempt: str | None = None
        self._retained_downloads: dict[str, Path] = {}
        self._finalization_written = False
        self.carry: dict | None = None      # the repeat guard's memory (section 9: chain-scoped)
        self.actions: list[dict] = []       # every earlier attempt's action rows: the effect registry
        self.failed_constraints: dict = {}  # a confirmed constraint failure stays in the chain (section 11)
        self.claimed: list = []
        self.assist = None                  # the LLM-assisted attempt awaiting a proposal, if any
        self.runs: list = []                # every attempt object, in order (their gates stay terminal)
        self.closed = False
        self._token_hash: str | None = None
        self._token_attempt: str | None = None
        self._token_deadline: float | None = None
        self._timer: threading.Timer | None = None
        self._generation = 0                # which token a lease timer belongs to

    # ── budget ──
    @property
    def effective_limits(self):
        # Revisions can only narrow the total allowance from the original chain start.
        return self.task.limits

    def deadline(self) -> float:
        return self.started + self.effective_limits.wall_seconds

    def remaining_limits(self):
        with self.lock:
            r = self.effective_limits
            return dataclasses.replace(r, max_steps=max(0, r.max_steps - self.used["steps"]),
                                       max_model_calls=max(0, r.max_model_calls - self.used["model_calls"]),
                                       max_handoffs=max(0, r.max_handoffs - self.handoffs_used))

    def remaining(self) -> dict:
        with self.lock:
            limits = self.remaining_limits()
            return {"steps": limits.max_steps, "model_calls": limits.max_model_calls,
                    "wall_seconds": round(max(0.0, self.deadline() - time.monotonic()), 3),
                    "handoffs": limits.max_handoffs}

    def continuation_budget(self, task: BrowserTask, *, active_usage=None, model_needed=False) -> str | None:
        """Check prospective cumulative limits before consuming the current token."""
        limits = task.limits
        active_usage = active_usage or {}
        if time.monotonic() >= self.started + limits.wall_seconds:
            return "deadline"
        if self.handoffs_used >= limits.max_handoffs:
            return "handoff_limit"
        if self.used["steps"] + active_usage.get("steps", 0) >= limits.max_steps:
            return "step_limit"
        calls = self.used["model_calls"] + active_usage.get("model_calls", 0)
        if calls > limits.max_model_calls or (model_needed and calls == limits.max_model_calls):
            return "model_call_limit"
        return None

    def take_session(self):
        """Transfer only the parked adapter; a closed chain cannot silently create a replacement."""
        from reflexmesh.runtime.runner import RuntimeStop
        with self.lock:
            if self.closed or (self.attempts and self.session is None):
                raise RuntimeStop("cancel_requested" if self.closed else "attachment_changed")
            session, self.session = self.session, None
            self._parked_attempt = None
            return session

    def park_session(self, adapter, attempt_id: str) -> tuple[str, float]:
        """Called only at an accepted quiescent handoff, under the chain lock."""
        with self.lock:
            if self.closed or self.session is not None:
                raise RuntimeError("session_not_parkable")
            self.session = adapter
            self._parked_attempt = attempt_id
            if (getattr(adapter, "attachment", None) is not None and
                    getattr(adapter, "download_dir", None) is not None):
                self._retained_downloads[attempt_id] = adapter.download_dir.resolve()
            return self.issue_token(attempt_id)

    def finalize_downloads(self, adapter, closing_attempt: str, reason: str) -> None:
        """Publish a separate receipt only for a closed chain and a verified, idle detach."""
        from reflexmesh.runtime.browser_download import write_chain_finalization
        from reflexmesh.runtime.browser_download import DownloadEvidenceError
        with self.lock:
            if (not self.closed or self.session is not None or self._finalization_written or
                    self.out_dir is None or not self._retained_downloads or adapter is None or
                    getattr(adapter, "attachment", None) is None or
                    getattr(adapter, "closed", False) is not True or
                    getattr(adapter, "detach_verified", False) is not True or
                    getattr(adapter, "_killed", True) is not False or
                    getattr(adapter, "download_dir", None) is None):
                return
            folder = adapter.download_dir.resolve()
            if any(path != folder for path in self._retained_downloads.values()):
                return
            try:
                write_chain_finalization(self.out_dir, self.chain_id, self.session_id, folder,
                                         tuple(self._retained_downloads), closing_attempt, reason)
            except (OSError, DownloadEvidenceError):
                return  # no valid receipt, hence no new evidence; never infer success
            self._finalization_written = True

    def parent(self) -> str | None:
        return self.attempts[-1] if self.attempts else None

    # ── token and lease ──
    def issue_token(self, attempt_id: str) -> tuple[str, float]:
        """One outstanding token, bound to this chain, its session, the attempt and the next owner epoch."""
        with self.lock:
            token = secrets.token_urlsafe(24)
            self._token_hash = hashlib.sha256(token.encode()).hexdigest()
            self._token_attempt = attempt_id
            lease = min(self.lease_seconds, max(0.0, self.deadline() - time.monotonic()))
            self._token_deadline = time.monotonic() + lease
            if self._timer is not None:
                self._timer.cancel()
            self._generation += 1
            # A timer that already fired and waits for the lock must not kill a token issued after it.
            self._timer = threading.Timer(lease, self.expire, args=(self._generation,))
            self._timer.daemon = True
            self._timer.start()
            return token, lease

    def redeem(self, token: object, parent_attempt_id: object, *, new_owner: bool = True) -> str | None:
        """Spend the token once; None when it was valid. A second use, a foreign chain or a late one fails."""
        with self.lock:
            if self.closed:
                return "chain_closed"
            if (type(token) is not str or self._token_hash is None or
                    not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self._token_hash)):
                return "token_invalid"
            if parent_attempt_id != self._token_attempt:
                return "token_invalid"
            if time.monotonic() > (self._token_deadline or 0):
                return "token_expired"
            self._token_hash = self._token_attempt = None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if new_owner:
                self.owner_epoch += 1
            return None

    def expire(self, generation: int | None = None) -> None:
        """The lease ran out with nobody resuming: the session is closed, not left open for anyone."""
        with self.lock:
            if self._token_hash is None or self.closed or (generation is not None and generation != self._generation):
                return
            self._token_hash = self._token_attempt = None
            assist, self.assist = self.assist, None
        if assist is not None:
            assist.assist_abandon("lease_expired")
        self.close("lease_expired")

    def close(self, reason: str = "chain_closed") -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._token_hash = self._token_attempt = None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            session, self.session = self.session, None
            parked, self._parked_attempt = self._parked_attempt, None
            claimed, self.claimed = self.claimed, []
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
            else:
                # The adapter was parked only after the previous attempt's gate was sealed
                # and the worker had stopped. Active adapters never pass through here.
                if parked is not None:
                    self.finalize_downloads(session, parked, reason)
        for check in claimed:
            try:
                check.release(timeout=1.0)
            except Exception:
                pass

    # ── after each attempt ──
    def record(self, attempt_id: str, snapshot: dict | None, actions: list[dict], constraints: list[dict]) -> None:
        with self.lock:
            self.attempts.append(attempt_id)
            if snapshot:
                self.used["steps"] += int(snapshot.get("steps") or 0)
                self.used["model_calls"] += int(snapshot.get("model_calls") or 0)
            self.actions.extend(dict(row, attempt_id=attempt_id) for row in actions)
            for row in constraints:
                if row.get("status") == "fail" and row["id"] not in self.failed_constraints:
                    self.failed_constraints[row["id"]] = dict(row)


class BrowserCore:
    """Embedding API: execute, resume, cancel. Results are `browser-result/0.1`, `browser-progress/0.1`, or
    `browser-error/0.1` when a continuation is refused (nothing ran)."""

    def __init__(self, *, chrome: str | None, provider_factory, action_provider: str, out_dir: Path | None = None,
                 sandbox: bool = True, headless: bool = True, checks: dict | None = None,
                 lease_seconds: float = LEASE_SECONDS, final_probe=None, format_retries: int = 0, attachment=None, ledger=None, approvals=None):
        self.attachment = attachment
        self.approvals = approvals
        self.chrome, self.provider_factory, self.action_provider = chrome, provider_factory, action_provider
        self.format_retries = format_retries
        self.final_probe = final_probe
        self.out_dir = Path(out_dir) if out_dir else None
        self.sandbox, self.headless = sandbox, headless
        self.checks = dict(checks or {})
        self.lease_seconds = lease_seconds
        self.chains: dict[str, TaskChain] = {}
        self.running: dict[str, object] = {}
        self.ledger = ledger
        self._admission_lock = threading.RLock()
        self._stopping = False
        self._admitted = {}


    def _run(self, chain: TaskChain, task: BrowserTask, provider: str):
        from reflexmesh.runtime.browser_run import BrowserRun

        seq = len(chain.attempts) + 1
        out = chain.out_dir / f"attempt-{seq}" if chain.out_dir else None
        run = BrowserRun(task, chrome=self.chrome, provider_factory=self.provider_factory, action_provider=provider,
                         out_dir=out, sandbox=self.sandbox, headless=self.headless, checks=self.checks, chain=chain,
                         format_retries=self.format_retries, attachment=self.attachment, approvals=self.approvals)
        run.final_probe = self.final_probe
        chain.runs.append(run)
        return run

    def execute(self, task: BrowserTask) -> dict:
        with self._admission_lock:
            if self._stopping:
                return _error("service_stopping")
            if self.attachment is not None:
                if self.attachment.grant is None:
                    return _error("session_grant_required")
                problem = self.attachment.grant.check(task)
                if problem:
                    return _error(problem)
            chain = TaskChain(task, self.out_dir, self.lease_seconds)
            previous = self._admitted.get(task.task_id)
            if previous is None and self.ledger is not None:
                try:
                    previous = self.ledger.claim(task.task_id, task.revision, chain.chain_id)
                except Exception:
                    return _error("admission_ledger_unavailable")
            if previous is not None:
                return _error("task_already_admitted", **previous)
            self._admitted[task.task_id] = dict(revision=task.revision, chain_id=chain.chain_id,
                                                state="admitted_unknown")
            self.chains[chain.chain_id] = chain
        result = self._attempt(chain, task)
        if self.ledger is not None:
            try:
                self.ledger.returned(task.task_id, chain.chain_id)
            except Exception:
                # The durable admission remains; fail closed on every replay.
                pass
        with self._admission_lock:
            self._admitted[task.task_id]["state"] = "response_recorded"
        return result

    def _attempt(self, chain: TaskChain, task: BrowserTask, restart: bool = False) -> dict:
        with self._admission_lock:
            if self._stopping or chain.closed:
                chain.close()
                return _error("service_stopping" if self._stopping else "chain_closed",
                              chain_id=chain.chain_id, session_id=chain.session_id, revision=task.revision)
            run = self._run(chain, task, self.action_provider)
            run.restart = restart
            self.running[chain.chain_id] = run
        try:
            return run.run()
        except BaseException:
            # An admitted continuation spent its token before preflight. If
            # preflight or result persistence raises, release any parked
            # session rather than leaving an unleased live connection.
            run.cancel()
            chain.close("attempt_error")
            raise
        finally:
            with self._admission_lock:
                self.running.pop(chain.chain_id, None)

    def stop_admission(self) -> None:
        with self._admission_lock:
            self._stopping = True
            if self.approvals is not None:
                self.approvals.clear(close=True)
            for run in list(self.running.values()):
                run.cancel()
            for chain in list(self.chains.values()):
                assist = chain.assist
                if assist is not None:
                    assist.cancel()

    def reserve_assist_call(self, attempt_id: str) -> bool:
        """Metered LLM assistance (section 12): one request of the assisting caller, reserved on the chain's model-call
        counter before it is sent, as every Jev request is. False when the budget is spent or no assistance with that
        attempt is running: the caller must not send the request then. The request itself stays the caller's; this
        only counts it (review of PR #15: the M5 assistant's calls were not counted)."""
        from reflexmesh.runtime.runner import RuntimeStop

        chain = next((c for c in list(self.chains.values())
                      if getattr(c.assist, "attempt_id", None) == attempt_id), None)
        if chain is None:
            return False
        with chain.lock:
            assist = chain.assist
            if (chain.closed or assist is None or assist.attempt_id != attempt_id or
                    chain._token_hash is None or chain._token_attempt != attempt_id):
                return False
            try:
                assist.gate.reserve_call()
            except RuntimeStop:
                return False
            assist.journal.emit("assist_call_reserved")
            return True

    def resume(self, continuation: dict) -> dict:
        if self._stopping:
            return _error("service_stopping")
        if type(continuation) is not dict:
            return _error("invalid_continuation")
        try:
            validate_json_payload(continuation)
        except ValidationError:
            return _error("invalid_continuation")
        parent_id = continuation.get("parent_attempt_id")
        if type(parent_id) is not str:
            return _error("token_invalid")
        chain = next((c for c in list(self.chains.values()) if c.parent() == parent_id or
                      getattr(c.assist, "attempt_id", None) == parent_id), None)
        if chain is None:
            return _error("token_invalid")
        operation, mode = continuation.get("operation"), continuation.get("mode")
        if operation not in ("start", "step", "return_to_jev", "stop"):
            return _error("invalid_continuation")
        restart = continuation.get("restart", False)
        if type(restart) is not bool or (restart and operation != "start"):
            return _error("invalid_continuation")
        if self.attachment is not None:
            if restart:
                return _error("attachment_restart_unsupported")
            # A selected decision provider is not consent for an arbitrary assisting caller.
            if mode == "llm":
                return _error("attached_model_observations_not_authorized")
        # The task revision, effective budget, owner epoch and token consumption are one
        # transition. A competing resume/cancel cannot apply a stale revision to a newer owner.
        with chain.lock:
            assisting = chain.assist
            if operation in ("step", "return_to_jev", "stop") and assisting is None:
                return _error("not_assisting")
            if operation == "start" and assisting is not None:
                return _error("assisting")
            task = chain.task
            if operation == "start" and continuation.get("task") is not None:
                try:
                    task = BrowserTask.from_dict(continuation["task"])
                except (ValidationError, ValueError, TypeError):
                    return _error("invalid_revision")
                reason = accept_revision(chain.task, task)
                if reason:
                    return _error("revision_refused", reason=reason)
            if self.attachment is not None and self.attachment.grant is not None:
                problem = self.attachment.grant.check(task)
                if problem:
                    return _error(problem)
            if operation == "start" and chain.session is None:
                return _error("session_closed")
            if operation == "start" and mode not in ("jev", "llm"):
                return _error("invalid_continuation")
            if operation in ("start", "return_to_jev"):
                active_usage = None
                if operation == "return_to_jev":
                    try:
                        active_usage = assisting.gate.snapshot()
                    except Exception:
                        return _error("budget_unavailable")
                problem = chain.continuation_budget(
                    task, active_usage=active_usage,
                    model_needed=(mode != "llm" or operation == "return_to_jev")
                    and self.action_provider in ("jev", "laya", "chat"))
                if problem:
                    return _error(problem)
            problem = chain.redeem(continuation.get("token"), continuation.get("parent_attempt_id"),
                                   new_owner=operation == "start")
            if problem:
                return _error(problem)
            if operation == "start":
                chain.task = task
                chain.handoffs_used += 1
        if operation == "step":
            return assisting.assist_step(continuation.get("proposal"))
        if operation == "stop":
            return assisting.assist_end("assistance_stopped")
        if operation == "return_to_jev":
            handed = assisting.assist_end("assistance_returned")
            if handed.get("attempt_status") != "incomplete" or chain.session is None:
                return handed
            # The return is a handoff of its own (section 10): it spends one and starts a Jev attempt.
            if not (handed.get("handoff") or {}).get("continuation", {}).get("allowed"):
                return handed
            with chain.lock:
                # The assisted attempt was just recorded. Re-check the actual
                # remaining allowance before redeeming its fresh transfer token.
                problem = chain.continuation_budget(chain.task,
                                                    model_needed=self.action_provider in ("jev", "laya", "chat"))
                if problem:
                    return handed  # keep the new handoff token (or terminal reason), not an orphaned session
                problem = chain.redeem(handed["handoff"]["continuation"]["token"], handed["attempt_id"])
                if problem:
                    return _error(problem)
                chain.handoffs_used += 1
            return self._attempt(chain, chain.task)
        # start
        if mode == "llm":
            with self._admission_lock:
                if self._stopping or chain.closed:
                    return _error("service_stopping" if self._stopping else "chain_closed")
                run = self._run(chain, task, "llm")
                run.restart = restart
                chain.assist = run
            try:
                return run.start_assist()
            except BaseException:
                run.cancel()
                with chain.lock:
                    if chain.assist is run:
                        chain.assist = None
                chain.close("attempt_error")
                raise
        return self._attempt(chain, task, restart)

    def cancel(self, chain_id: str) -> dict:
        with self._admission_lock:
            chain = self.chains.get(chain_id)
            if chain is None:
                return {"chain_id": chain_id, "accepted": False, "reason": "unknown_chain"}
            run = self.running.get(chain_id)
            if run is not None:
                run.cancel()
            with chain.lock:
                assist = chain.assist
                # Only a waiting, leased assistance may be finalized by the
                # cancelling thread. A consumed token means a step/end is
                # already in progress; its caller owns the terminal result.
                waiting = (assist is not None and chain._token_hash is not None and
                           chain._token_attempt == assist.attempt_id)
                if assist is not None:
                    assist.cancel()
                    if waiting:
                        chain.assist = None
                        chain._token_hash = chain._token_attempt = None
                # Serialize chain closure against the next _attempt registration.
                chain.close("cancel_requested")
        if waiting and getattr(assist, "gate", None) is not None:
            assist.assist_abandon("cancel_requested")
        return {"chain_id": chain_id, "accepted": True}

    def close(self) -> None:
        self.stop_admission()
        for chain in list(self.chains.values()):
            self.cancel(chain.chain_id)
