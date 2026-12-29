"""Run the existing verified demo task through the CLI against an isolated fixture."""
import argparse
import importlib.util
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from reflexmesh.cli import main as cli

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--action-provider", choices=("jev", "chat", "laya"), required=True)
    parser.add_argument("--model")
    parser.add_argument("--decisions-url")
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("workbench_demo", ROOT / "experiments" / "v06" / "site" / "server.py")
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            origin = f"http://127.0.0.1:{server.server_port}"
            task = json.loads((ROOT / "experiments" / "v06" / "tasks" / "order-note-verified.json").read_text(encoding="utf-8"))
            task["start_url"], task["allowed_origins"] = origin + "/orders", [origin]
            taskfile = Path(tmp) / "task.json"
            taskfile.write_text(json.dumps(task), encoding="utf-8")
            checks = Path(tmp) / "checks.json"
            checks.write_text(json.dumps({"checks": {"order_desk.note_saved_once": {"kind": "order_desk", "url": origin}}}), encoding="utf-8")
            cmd = ["browser", "run", "--input", str(taskfile), "--checks", str(checks), "--output-dir", args.output_dir,
                   "--chrome", args.chrome, "--headed", "--action-provider", args.action_provider]
            if args.model:
                cmd += ["--model", args.model]
            if args.decisions_url:
                cmd += ["--decisions-url", args.decisions_url]
            return cli(cmd)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
