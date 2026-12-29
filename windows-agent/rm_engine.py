"""Engine: run one task in a visible Chrome with Browser Use. No user interface of its own.

The CLI (rm_agent.py) and the web UI (rm_server.py) are both thin callers. They supply:
  emit(event)       called for everything that happens (thread-safe on the caller's side)
  ask(request)      awaitable returning True/False: may the agent do this irreversible thing?
  hold()            optional awaitable: keep the browser open until the user is done looking
  stop              threading.Event: set it to cancel
  control           dict the engine fills with {"gate": Gate} so a caller can switch trust mode mid-run
"""
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from spike_win import Job, alive  # noqa: E402 - Job Object wrapper measured in the spike

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DEFAULT_MODEL = "anthropic/claude-sonnet-4.5"
API_BASE = "https://openrouter.ai/api/v1"

RISKY_EN = re.compile(r"\b(send|submit|pay|purchas|buy|order|check ?out|confirm|delet|remov|eras|publish|post|"
                      r"tweet|transfer|withdraw|book|reserv|subscrib|unsubscrib|sign ?up|register|apply|donat|"
                      r"place|accept|agree|authorize|grant)", re.I)
RISKY_RU = re.compile(r"(отправ|оплат|купи|заказ|подтверд|удал|опублик|перевод|оформ|забронир|подпис|"
                      r"регистр|пожертв|принять|соглас|разреш)", re.I)


def describe_node(node):
    """Everything about an element a human would read before clicking it."""
    parts = []
    attrs = getattr(node, "attributes", None) or {}
    for key in ("aria-label", "title", "value", "name", "id", "type", "href", "placeholder", "alt", "role"):
        if attrs.get(key):
            parts.append(str(attrs[key]))
    try:
        text = node.get_all_children_text()
        if text:
            parts.append(str(text))
    except Exception:
        pass
    return " ".join(parts)[:300]


def human_label(node):
    """What a person would call the element: its visible text, else its accessible name."""
    try:
        text = " ".join(str(node.get_all_children_text() or "").split())
    except Exception:
        text = ""
    if text:
        return text[:80]
    attrs = getattr(node, "attributes", None) or {}
    for key in ("aria-label", "title", "value", "alt", "placeholder", "name", "id"):
        if attrs.get(key):
            return str(attrs[key])[:80]
    return ""


class Gate:
    """Decides whether an action needs the user's permission, and asks. Heuristic, not a guarantee."""

    def __init__(self, trust, confirm, journal):
        self.trust, self.confirm, self.journal = trust, confirm, journal

    async def assess(self, name, params, session):
        if name == "evaluate":
            return "run JavaScript code on the page"
        if name == "upload_file":
            return "upload a file from this computer"
        if name == "send_keys":
            keys = str(params.get("keys", ""))
            return f"press {keys!r} (this can submit a form)" if re.search(r"enter|return", keys, re.I) else None
        if name == "click":
            index = params.get("index")
            try:
                node = await session.get_element_by_index(index)
            except Exception:
                node = None
            label = describe_node(node) if node is not None else ""
            attrs = (getattr(node, "attributes", None) or {}) if node is not None else {}
            submit = attrs.get("type") == "submit"
            if submit or RISKY_EN.search(label) or RISKY_RU.search(label):
                name_shown = human_label(node) or f"element {index}"
                return f"click '{name_shown}'" + (" (a submit button)" if submit else "")
        return None

    async def ask(self, reason, url, session):
        if self.trust:
            self.journal("trusted", reason, url)
            return True
        shot = None
        try:
            data = await session.take_screenshot()
            shot = bytes(data) if isinstance(data, (bytes, bytearray)) else None
        except Exception:
            pass
        allowed = await self.confirm(reason, url, shot)
        return allowed


def build_tools(gate):
    from browser_use import Tools
    from browser_use.agent.views import ActionResult

    class GuardedTools(Tools):
        async def act(self, action, browser_session, *args, **kwargs):
            data = action.model_dump(exclude_unset=True)
            name, params = next(iter(data.items())) if data else ("", {})
            reason = await gate.assess(name, params or {}, browser_session)
            if reason:
                try:
                    url = await browser_session.get_current_page_url()
                except Exception:
                    url = "?"
                if not await gate.ask(reason, url, browser_session):
                    return ActionResult(error=f"BLOCKED by the user: {reason}. Do not retry this action. "
                                              "Use done() to say what remains and why you stopped.")
            return await super().act(action, browser_session, *args, **kwargs)

    return GuardedTools()


def preflight(api_base):
    """None when the model endpoint is reachable from this network, else a human-readable problem."""
    try:
        request = urllib.request.Request(api_base.rstrip("/") + "/models", headers={"User-Agent": "reflexmesh-agent/0.1"})
        urllib.request.urlopen(request, timeout=15).close()
        return None
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return (f"{api_base} answered HTTP 403: this network is blocked from the model provider. "
                    "Turn on your VPN / route this machine's traffic abroad, or use another OpenAI-compatible "
                    "endpoint (API base).")
        return None  # Other statuses (401 without a key, etc.) mean the endpoint is reachable.
    except OSError as exc:
        return f"cannot reach {api_base}: {exc}"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_cdp(port, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


DEFAULTS = {"trust": False, "model": DEFAULT_MODEL, "api_base": API_BASE, "max_steps": 30, "max_minutes": 15.0,
            "allow_domain": None, "fresh": False, "headless": False,
            "profile": str(HERE / "agent-profile"), "runs": str(HERE / "runs")}


async def run_task(task, key, cfg, *, emit, ask, hold=None, stop=None, control=None):
    """Run one task. Returns the report dict (also written to <run folder>/report.json)."""
    from browser_use import Agent, BrowserProfile, BrowserSession
    from browser_use.llm import ChatOpenRouter

    cfg = {**DEFAULTS, **cfg}
    stop = stop or threading.Event()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = Path(cfg["runs"]) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "task.txt").write_text(task, encoding="utf-8")
    cancel_file = run_dir / "cancel"
    steps_file = run_dir / "steps.jsonl"
    counter = {"confirm": 0}

    def record(entry):
        with steps_file.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"t": time.time(), **entry}, ensure_ascii=False, default=str) + "\n")

    def journal(kind, detail, url=""):
        record({"kind": kind, "detail": detail, "url": url})
        emit({"type": "note", "kind": kind, "message": detail, "url": url})

    async def confirm(reason, url, shot):
        counter["confirm"] += 1
        number = counter["confirm"]
        name = None
        if shot:
            name = f"confirm-{number}.png"
            (run_dir / name).write_bytes(shot)
        request = {"id": f"{run_id}-{number}", "reason": reason, "url": url, "screenshot": name}
        emit({"type": "confirm_request", **request})
        allowed = bool(await ask(request))
        record({"kind": "allowed" if allowed else "denied", "detail": reason, "url": url})
        emit({"type": "confirm_result", "id": request["id"], "allowed": allowed})
        return allowed

    gate = Gate(cfg["trust"], confirm, journal)
    if control is not None:
        control["gate"] = gate
        control["run_id"] = run_id
        control["run_dir"] = str(run_dir)
    started = time.monotonic()
    deadline = started + float(cfg["max_minutes"]) * 60

    async def should_stop():
        if stop.is_set() or cancel_file.exists():
            journal("stop", "cancelled by the user")
            return True
        if time.monotonic() > deadline:
            journal("stop", f"time limit of {cfg['max_minutes']} min reached")
            return True
        return False

    def on_step(state, output, n):
        try:
            actions = [a.model_dump(exclude_unset=True) for a in output.action]
        except Exception:
            actions = []
        entry = {"kind": "step", "n": n, "url": getattr(state, "url", ""), "goal": getattr(output, "next_goal", ""),
                 "previous": getattr(output, "evaluation_previous_goal", ""), "actions": actions}
        record(entry)
        emit({"type": "step", **{k: v for k, v in entry.items() if k != "kind"}})

    headless = bool(cfg["headless"])
    profile_dir = (Path(tempfile.mkdtemp(prefix="agent-profile-", dir=str(HERE))) if cfg["fresh"]
                   else Path(cfg["profile"]))
    profile_dir.mkdir(parents=True, exist_ok=True)
    port = free_port()
    command = [CHROME, f"--remote-debugging-port={port}", f"--user-data-dir={profile_dir}", "--no-first-run",
               "--no-default-browser-check", "--window-size=1280,860", "--window-position=60,40", "about:blank"]
    if headless:
        command.insert(1, "--headless=new")
    emit({"type": "run_started", "run_id": run_id, "run_folder": str(run_dir), "task": task, "model": cfg["model"],
          "trust": cfg["trust"], "max_steps": cfg["max_steps"], "max_minutes": cfg["max_minutes"],
          "profile": "temporary" if cfg["fresh"] else str(profile_dir)})
    job = Job()
    chrome = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    job.assign(chrome.pid)
    report = {"task": task, "model": cfg["model"], "trust_mode_at_start": cfg["trust"], "run_id": run_id,
              "run_folder": str(run_dir), "verified_independently": False}
    session = None
    try:
        if not wait_cdp(port, 30):
            raise RuntimeError("Chrome did not open its debug port")
        profile = BrowserProfile(headless=headless, demo_mode=not headless, keep_alive=True,
                                 allowed_domains=cfg["allow_domain"] or None)
        session = BrowserSession(cdp_url=f"http://127.0.0.1:{port}", browser_profile=profile)
        llm = ChatOpenRouter(model=cfg["model"], api_key=key, base_url=cfg["api_base"])
        agent = Agent(task=task, llm=llm, browser_session=session, tools=build_tools(gate), use_vision=True,
                      register_new_step_callback=on_step, register_should_stop_callback=should_stop,
                      max_failures=3, demo_mode=not headless, calculate_cost=False, use_judge=False)
        emit({"type": "note", "kind": "info", "message": "agent started - watch the Chrome window", "url": ""})
        history = await agent.run(max_steps=int(cfg["max_steps"]))
        done = bool(history.is_done())
        report.update({"finished": done, "agent_says_success": history.is_successful(),
                       "final_result": history.final_result(), "steps": history.number_of_steps(),
                       "urls": [u for u in history.urls() if u], "errors": [str(e) for e in history.errors() if e]})
        try:
            shot = await session.take_screenshot()
            if isinstance(shot, (bytes, bytearray)):
                (run_dir / "final.png").write_bytes(shot)
                report["final_screenshot"] = "final.png"
        except Exception as exc:
            report["final_screenshot_error"] = f"{type(exc).__name__}: {exc}"
        report["exit"] = 0 if done and history.is_successful() else (1 if done else 2)
    except KeyboardInterrupt:
        report.update(exit=2, note="interrupted")
    except Exception as exc:
        report.update(error=f"{type(exc).__name__}: {exc}", exit=4)
    finally:
        report["seconds"] = round(time.monotonic() - started, 1)
        report["trust_mode_at_end"] = gate.trust
        (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        emit({"type": "result", "report": report})
        if hold is not None and report.get("exit") != 4:
            try:
                await hold()
            except Exception:
                pass
        if session is not None:
            try:
                await asyncio.wait_for(session.stop(), timeout=10)
            except Exception:
                pass
        members = job.pids()
        job.terminate()
        limit = time.monotonic() + 15
        while time.monotonic() < limit and any(alive(pid) for pid in members):
            time.sleep(0.02)
        left = any(alive(pid) for pid in members)
        job.close()
        if cfg["fresh"]:
            shutil.rmtree(profile_dir, ignore_errors=True)
        emit({"type": "browser_closed", "processes": len(members), "left_running": left})
    return report
