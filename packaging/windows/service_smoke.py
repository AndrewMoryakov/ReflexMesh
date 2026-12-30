"""Installed-path IPC smoke: same client/service that the Workbench uses."""
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from reflexmesh.workbench import core

ROOT = Path(__file__).resolve().parent


def run():
    chrome = os.environ.get("REFLEXMESH_CHROME")
    if not chrome or not Path(chrome).is_file():
        raise RuntimeError("Missing selected browser")
    spec = importlib.util.spec_from_file_location("workbench_service_fixture", ROOT / "experiments" / "v06" / "site" / "server.py")
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            origin = f"http://127.0.0.1:{server.server_port}"
            taskpath = ROOT / "experiments" / "v06" / "tasks"
            task = json.loads((taskpath / "order-note-verified.json").read_text(encoding="utf-8"))
            task["start_url"], task["allowed_origins"] = origin + "/orders", [origin]
            checks = directory / "checks.json"
            checks.write_text(json.dumps({"checks": {"order_desk.note_saved_once": {"kind": "order_desk", "url": origin}}}), encoding="utf-8")
            args = [str(core.console_python()), "-I", "-m", "reflexmesh", "browser", "serve",
                    "--socket", str(directory / "service.addr"), "--state-dir", str(directory),
                    "--action-provider", "script", "--script", str(taskpath / "order-note.script.json"),
                    "--checks", str(checks), "--chrome", chrome]
            from reflexmesh.runtime.windows_job import SupervisedProcess
            process = SupervisedProcess.launch(args, env=core.child_env(),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                core.wait_service(process, directory)
                result = core.cli_request(directory, "submit", raw=json.dumps(task).encode(), timeout=150)
                assert result.get("attempt_status") == "completed", (result.get("attempt_status"), result.get("stop_reason"))
                assert all(row["status"] == "pass" for row in result["verification"])
                assert core.cli_request(directory, "status").get("chains")
                duplicate = core.cli_request(directory, "submit", raw=json.dumps(task).encode(), timeout=20)
                assert duplicate["error"]["code"] == "task_already_admitted", duplicate
                assert site.NOTES == {"125": ["Перезвонить завтра"]}
                print("Installed session service: verified synthetic task.")
            finally:
                if process.poll() is None:
                    try:
                        core.cli_request(directory, "shutdown")
                        assert process.wait(timeout=20) == 0
                    except (core.WorkbenchError, subprocess.TimeoutExpired):
                        process.job.close()  # only this disposable test service tree
                        process.wait(timeout=10)
                        raise
    finally:
        server.shutdown()
        server.server_close()
