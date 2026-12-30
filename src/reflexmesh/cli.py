"""JSON CLI for routing only. JevRouter is opt-in; no executor is invoked."""
import argparse
import json
import sys
from pathlib import Path

from reflexmesh.contracts.task import Task, ValidationError
from reflexmesh.routing.stub import route_task
from reflexmesh.routing.jev_router import route_task as jev_route, validate_config

MAX_INPUT_BYTES = 64 * 1024


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValidationError(message)


def unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("duplicate JSON object key")
        result[key] = value
    return result


def reject_constant(value: str) -> None:
    raise ValidationError("non-finite JSON number is not supported")


def read_task(path: str) -> Task:
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    else:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValidationError("input exceeds 64 KiB")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_constant=reject_constant)
    return Task.from_dict(data)


def main(argv: list[str] | None = None) -> int:
    parser = Parser(prog="reflexmesh", description="Routing only: explicit stub or local JevRouter")
    parser.add_argument("--version", action="version", version="reflexmesh 0.2.0")
    sub = parser.add_subparsers(dest="command", required=True)
    route = sub.add_parser("route", help="select a route using an explicit fixed-order stub")
    route.add_argument("--input", default="-", metavar="FILE", help="JSON file or - for stdin")
    route.add_argument("--provider", choices=("stub", "jevrouter"), default="stub")
    route.add_argument("--jev-url", default="http://127.0.0.1:8787")
    route.add_argument("--timeout", type=float, default=30.0, help="socket I/O timeout in seconds")
    route.add_argument("--allow-demo", action="store_true", help="explicitly accept upstream demo responses")
    route.add_argument("--no-none-candidate", action="store_true",
                       help="do not offer the NONE refusal candidate to JevRouter (pre-ADR-0003 behaviour)")
    run = sub.add_parser("run", help="execute one bounded browser subtask")
    run.add_argument("--input", default="-", metavar="FILE")
    run.add_argument("--output-dir", required=True, metavar="DIR")
    run.add_argument("--routing-provider", choices=("stub", "jevrouter"), required=True,
                     help="JevRouter internal calls are unmetered; max_model_calls caps local provider requests only")
    run.add_argument("--action-provider", choices=("script", "jev"), required=True)
    run.add_argument("--script", metavar="FILE")
    run.add_argument("--chrome", metavar="FILE", help="explicit Chromium/Chrome executable")
    run.add_argument("--jev-url", default="http://127.0.0.1:8787")
    run.add_argument("--timeout", type=float, default=30.0,
                     help="router socket I/O timeout; total task time is limits.wall_seconds")
    run.add_argument("--no-limits", action="store_true",
                     help="explicitly disable task time, step and model-call budgets; cancellation remains active")
    run.add_argument("--faults", metavar="FILE", help="acceptance fault injection (JSON), validated against the task's limits")
    run.add_argument("--attempt-id", metavar="HEX32", help="attempt ID chosen by a Task API caller")
    run.add_argument("--chain", metavar="FILE", help="link to a parent attempt (JSON); set by the Task API")
    run.add_argument("--control-dir", metavar="DIR", help="cancellation handshake directory; set by the Task API")
    browser = sub.add_parser("browser", help="V0.6 browser core: a bounded task on any DOM site")
    browser_sub = browser.add_subparsers(dest="browser_command", required=True)
    brun = browser_sub.add_parser("run", help="execute one browser-task/0.1 attempt")
    brun.add_argument("--input", default="-", metavar="FILE")
    brun.add_argument("--output-dir", required=True, metavar="DIR")
    brun.add_argument("--action-provider", choices=("script", "jev", "laya", "chat"), required=True,
                      help="script plays fixed steps against the offered options (mechanics only); jev calls the real "
                           "provider; laya asks a local laya-browser server (--decisions-url) in its training format; "
                           "chat has an ordinary LLM named by --model choose from the same options")
    brun.add_argument("--script", metavar="FILE", help="JSON list of steps for the script provider")
    brun.add_argument("--model", metavar="NAME", help="Jev model name; the provider key comes from the environment")
    brun.add_argument("--decisions-url", metavar="URL",
                      help="base URL of the decisions endpoint instead of the provider's own (https, or http on loopback); "
                           "for stand-ins and proxies, recorded in the result")
    brun.add_argument("--chrome", metavar="FILE", help="Chromium executable (or REFLEXMESH_CHROME)")
    brun.add_argument("--no-sandbox", action="store_true",
                      help="start Chromium without its sandbox (or REFLEXMESH_CHROME_NO_SANDBOX=1); recorded in the result")
    brun.add_argument("--headed", action="store_true",
                      help="show the browser window (default: headless); recorded in the result")
    brun.add_argument("--attempt-id", metavar="HEX32")
    brun.add_argument("--checks", metavar="FILE",
                      help="the service's registered checks (JSON); a task's registered_check can name only these")
    bserve = browser_sub.add_parser("serve", help="session service: keeps browser sessions open across a handoff so "
                                                  "an attempt can be resumed (Unix socket; a named pipe on Windows)")
    bserve.add_argument("--socket", required=True, metavar="PATH", help="Unix socket to listen on (created 0600); on Windows, the address file "
                                                                    "of a named pipe")
    bserve.add_argument("--state-dir", required=True, metavar="DIR", help="where each chain's attempts are written")
    bserve.add_argument("--action-provider", choices=("script", "jev", "laya", "chat"), required=True)
    bserve.add_argument("--script", metavar="FILE", help="script provider: a list of steps, or one list per attempt")
    bserve.add_argument("--model", metavar="NAME")
    bserve.add_argument("--decisions-url", metavar="URL")
    bserve.add_argument("--checks", metavar="FILE", help="the service's registered checks (JSON)")
    bserve.add_argument("--chrome", metavar="FILE", help="Chromium executable (or REFLEXMESH_CHROME)")
    bserve.add_argument("--no-sandbox", action="store_true")
    bserve.add_argument("--headed", action="store_true", help="show the browser windows (default: headless)")
    bserve.add_argument("--lease-seconds", type=float, default=60.0,
                        help="how long a handed-over session waits for resume (capped by the task deadline)")
    for attach_parser in (brun, bserve):
        attach_parser.add_argument("--attach-cdp", metavar="URL", help="borrow an existing dedicated, single-tab browser at http://127.0.0.1:PORT")
        attach_parser.add_argument("--attach-target", metavar="ID", help="full page target ID from /json/list; required with --attach-cdp")
        attach_parser.add_argument("--allow-attached-model", action="store_true",
                            help="explicitly permit sending authenticated page observations to the selected decision provider")
    bserve.add_argument("--attach-origin", action="append", default=[], help="operator-approved canonical origin (repeatable)")
    bserve.add_argument("--attach-permission", action="append", default=[], help="operator-approved operation (repeatable)")
    bserve.add_argument("--attach-browser-ws", help="browser identity from the operator's discovery")
    bserve.add_argument("--attach-grant-seconds", type=float, default=3600, help="grant lifetime, at most one hour")
    bserve.add_argument("--request-ledger", metavar="FILE", help="durable task admission ledger; default state-dir/requests.sqlite3")
    bserve.add_argument("--approval-mode", choices=("ask", "basic"), help="operator approvals; requires supervised Workbench bootstrap")
    bserve.add_argument("--wait-supervisor", action="store_true", help=argparse.SUPPRESS)
    for name, text in (("submit", "send a browser-task/0.1 to a running service"),
                       ("resume", "send a continuation (token, parent_attempt_id, operation, mode, ...)"),
                       ("cancel", "cancel a chain"), ("status", "list the service's chains"),
                       ("shutdown", "close every session and stop the service")):
        client = browser_sub.add_parser(name, help=text)
        client.add_argument("--socket", required=True, metavar="PATH")
        if name in ("submit", "resume"):
            client.add_argument("--input", default="-", metavar="FILE")
        if name == "cancel":
            client.add_argument("--chain-id", required=True)
    bdownload = browser_sub.add_parser("inspect-download", help="observe a named local file after a one-shot attach run")
    bdownload.add_argument("--run-dir", required=True, metavar="DIR")
    bdownload.add_argument("--file", required=True, metavar="NAME", help="one exact downloaded filename, not a path")
    bdownload.add_argument("--sha256", metavar="HEX", help="optional trusted expected digest (not a document identity check)")
    bdownload.add_argument("--wait-seconds", type=float, default=10.0, help="bounded stability wait, 0.2–30 seconds")
    bview = browser_sub.add_parser("view", help="read-only local page: who decided each step, what, and how long it took")
    bview.add_argument("--run-dir", required=True, metavar="DIR", help="a run's output directory (may be still running)")
    bview.add_argument("--port", type=int, default=8780, help="loopback port; 0 picks a free one")
    mcp = sub.add_parser("mcp", help="serve the Task API over MCP (stdio)")
    mcp.add_argument("--state-dir", required=True, metavar="DIR")
    mcp.add_argument("--chrome", metavar="FILE", help="Chromium executable for browser attempts")
    mcp.add_argument("--jev-url", default="http://127.0.0.1:8787")
    mcp.add_argument("--max-concurrent", type=int, default=1)
    mcp.add_argument("--allow-faults", action="store_true", help="accept acceptance fault barriers (test use only)")
    try:
        args = parser.parse_args(argv)
        if args.command == "run":
            from reflexmesh.runtime.cli import run_execution
            return run_execution(args)
        if args.command == "browser" and args.browser_command == "inspect-download":
            from reflexmesh.runtime.browser_download import run_inspect_download
            return run_inspect_download(args)
        if args.command == "browser" and args.browser_command == "view":
            from reflexmesh.runtime.browser_view import serve as serve_view
            return serve_view(args)
        if args.command == "browser" and args.browser_command == "serve":
            from reflexmesh.runtime.browser_cli import serve_browser
            return serve_browser(args)
        if args.command == "browser" and args.browser_command in ("submit", "resume", "cancel", "status", "shutdown"):
            from reflexmesh.runtime.browser_cli import call_service
            return call_service(args)
        if args.command == "browser":
            from reflexmesh.runtime.browser_cli import run_browser
            return run_browser(args)
        if args.command == "mcp":
            from reflexmesh.api.mcp_server import serve
            return serve(args)
        if args.provider == "stub" and (args.allow_demo or args.no_none_candidate
                                        or args.jev_url != "http://127.0.0.1:8787" or args.timeout != 30.0):
            raise ValidationError("JevRouter options require --provider jevrouter")
        if args.provider == "jevrouter":
            validate_config(args.jev_url, args.timeout)
        task = read_task(args.input)
        decision = (jev_route(task, endpoint=args.jev_url, timeout=args.timeout, allow_demo=args.allow_demo,
                              none_candidate=not args.no_none_candidate)
                    if args.provider == "jevrouter" else route_task(task).to_dict())
    except OSError:
        error = {"code": "input_read_error", "message": "Unable to read task input"}
    except (ValidationError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        # Decoder diagnostics can contain input; do not echo the task into errors.
        message = str(exc) if isinstance(exc, ValidationError) else "Invalid JSON or UTF-8 input"
        error = {"code": "invalid_input", "message": message}
    else:
        # ASCII escaping preserves all Unicode values even on non-UTF-8 terminals.
        print(json.dumps(decision, ensure_ascii=True))
        return {"selected": 0, "abstained": 3, "needs_confirmation": 4, "failed": 5}[decision["status"]]
    print(json.dumps({"error": error}, ensure_ascii=True), file=sys.stderr)
    return 2
