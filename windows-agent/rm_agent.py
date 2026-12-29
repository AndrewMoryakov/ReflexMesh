"""ReflexMesh agent for Windows, command line. For the web interface use start_ui.bat instead.

  run_task.bat "open example.com and tell me the page title"
  run_task.bat                      (asks what to do)
  run_task_trust.bat "..."          (full trust: no confirmations)

A visible Chrome (own persistent profile, inside a Windows Job Object) is driven by Browser Use and an
OpenRouter model. Before an irreversible action a pop-up asks you, unless --trust. Cancel with Ctrl+C or an
empty file named `cancel` in the run folder. The result is what the agent CLAIMS; nothing verifies it.
"""
import argparse
import asyncio
import ctypes
import getpass
import os
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import rm_engine  # noqa: E402
import rm_secrets  # noqa: E402

STOP = threading.Event()


def say(text):
    print(f"[{datetime.now():%H:%M:%S}] {text}", flush=True)


def emit(event):
    kind = event["type"]
    if kind == "run_started":
        say(f"run folder: {event['run_folder']}")
        say("to cancel: Ctrl+C here, or create an empty file named 'cancel' in that folder")
    elif kind == "step":
        say(f"step {event['n']}: {event['goal']}")
    elif kind == "note":
        say(f"{event['kind'].upper()}: {event['message']}")
    elif kind == "result":
        report = event["report"]
        say("=" * 60)
        say("RESULT (what the agent CLAIMS; not verified independently):")
        print(report.get("final_result") or f"(no final answer; see {report['run_folder']})", flush=True)
        say(f"steps: {report.get('steps', '?')}, time: {report['seconds']}s, report: {report['run_folder']}\\report.json")
    elif kind == "browser_closed":
        say(f"browser removed ({event['processes']} processes), left running: {event['left_running']}")


async def ask(request):
    """A pop-up on this desktop; with no desktop to ask on, the answer is no."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    text = (f"The agent wants to:\n\n{request['reason']}\n\nPage: {request['url']}\n\n"
            "Yes = allow this once\nNo = block it")
    flags = 0x4 | 0x20 | 0x40000 | 0x10000  # YESNO | QUESTION | TOPMOST | SETFOREGROUND
    answer = await asyncio.to_thread(ctypes.windll.user32.MessageBoxW, None, text,
                                     "ReflexMesh - confirm an irreversible action", flags)
    return answer == 6


async def hold():
    if sys.stdin and sys.stdin.isatty() and not STOP.is_set():
        say("The browser stays open so you can check the result. Press Enter here to close it...")
        try:
            await asyncio.wait_for(asyncio.to_thread(input), timeout=600)
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser(description="Give the agent any task; a visible Chrome carries it out.")
    parser.add_argument("task", nargs="*", help="the task in your own words (asked for when omitted)")
    parser.add_argument("--task-file", help="read the task from a UTF-8 text file")
    parser.add_argument("--trust", action="store_true", help="full trust: never ask before irreversible actions")
    parser.add_argument("--model", default=os.environ.get("RM_MODEL", rm_engine.DEFAULT_MODEL))
    parser.add_argument("--api-base", default=os.environ.get("RM_API_BASE", rm_engine.API_BASE))
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--max-minutes", type=float, default=15.0)
    parser.add_argument("--allow-domain", action="append", help="restrict browsing to this domain (repeatable)")
    parser.add_argument("--fresh", action="store_true", help="use a throwaway profile instead of the agent profile")
    parser.add_argument("--profile", default=rm_engine.DEFAULTS["profile"])
    parser.add_argument("--runs", default=rm_engine.DEFAULTS["runs"])
    parser.add_argument("--skip-preflight", action="store_true")
    parser.add_argument("--headless", action="store_true", help="no window (diagnostics over SSH only)")
    args = parser.parse_args()

    task = Path(args.task_file).read_text(encoding="utf-8").strip() if args.task_file else " ".join(args.task).strip()
    if not task:
        task = input("What should the agent do? > ").strip()
    if not task:
        print("No task given.")
        return 2
    key, source = rm_secrets.resolve()
    if not key:
        key = getpass.getpass("OpenRouter API key (not stored, typing is hidden): ").strip()
    if not key:
        print("No API key. Save one in the web interface (start_ui.bat, 'remember on this computer'), "
              "or set OPENROUTER_API_KEY.")
        return 3
    if not args.skip_preflight:
        problem = rm_engine.preflight(args.api_base)
        if problem:
            print("Cannot start:", problem)
            return 3
    if not Path(rm_engine.CHROME).exists():
        print(f"Chrome not found at {rm_engine.CHROME}")
        return 3
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    cfg = {"trust": args.trust, "model": args.model, "api_base": args.api_base, "max_steps": args.max_steps,
           "max_minutes": args.max_minutes, "allow_domain": args.allow_domain, "fresh": args.fresh,
           "profile": args.profile, "runs": args.runs, "headless": args.headless}
    report = asyncio.run(rm_engine.run_task(task, key, cfg, emit=emit, ask=ask, hold=hold, stop=STOP))
    return report.get("exit", 4)


if __name__ == "__main__":
    sys.exit(main())
