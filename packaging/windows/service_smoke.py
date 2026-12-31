"""Installed-path IPC smoke: same client/service that the Workbench uses."""
import importlib.util
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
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
            args = [str(core.console_python()), "-I", "-B", "-m", "reflexmesh", "browser", "serve",
                    "--socket", str(directory / "service.addr"), "--state-dir", str(directory),
                    "--action-provider", "script", "--script", str(taskpath / "order-note.script.json"),
                    "--checks", str(checks), "--chrome", chrome, "--approval-mode", "ask"]
            from reflexmesh.runtime.windows_job import SupervisedProcess
            from reflexmesh.runtime.browser_service import call
            operator_key = secrets.token_hex(32)
            process = SupervisedProcess.launch(args, operator_key=operator_key, env=core.child_env(),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                core.wait_service(process, directory)
                def execute(task, *, deny):
                    # Only this disposable synthetic site: the test, not an ordinary caller, plays the operator.
                    seen, denied, approved = set(), False, False
                    with ThreadPoolExecutor(1) as pool:
                        future = pool.submit(core.cli_request, directory, "submit",
                                             raw=json.dumps(task).encode(), timeout=150)
                        try:
                            while not future.done():
                                status = core.operator_request(directory, operator_key, "operator_status")
                                for pending in status["pending"]:
                                    if pending["id"] in seen:
                                        continue
                                    seen.add(pending["id"])
                                    assert pending["task_id"] == task["task_id"]
                                    is_post = pending.get("method") == "POST"
                                    if is_post:
                                        assert not site.NOTES, site.NOTES
                                        assert not pending["can_remember"], pending["operation"]
                                        # Even a caller with a leaked pending ID cannot approve it.
                                        refused = call(directory / "service.addr",
                                                       {"op": "operator_decide", "id": pending["id"], "decision": "once"})
                                        assert refused["error"]["code"] == "operator_authority_required"
                                        denied, approved = deny, not deny
                                    decision = "deny" if deny and is_post else "once"
                                    assert core.operator_request(directory, operator_key, "operator_decide",
                                                                 id=pending["id"], decision=decision)["accepted"]
                                time.sleep(.1)
                            result = future.result()
                            assert seen and (denied if deny else approved), result.get("stop_reason")
                            return result
                        except BaseException:
                            # Make sure a failed assertion does not leave a waiting runtime blocked indefinitely.
                            for chain in core.cli_request(directory, "status").get("chains", []):
                                if chain.get("running"):
                                    core.cli_request(directory, "cancel", chain_id=chain["chain_id"])
                            raise
                refused_task = dict(task, task_id=task["task_id"] + "-denied")
                refused = execute(refused_task, deny=True)
                assert refused.get("stop_reason") == "approval_denied", refused.get("stop_reason")
                assert not site.NOTES, site.NOTES
                result = execute(task, deny=False)
                assert result.get("attempt_status") == "completed", (result.get("attempt_status"), result.get("stop_reason"))
                assert all(row["status"] == "pass" for row in result["verification"])
                assert core.cli_request(directory, "status").get("chains")
                duplicate = core.cli_request(directory, "submit", raw=json.dumps(task).encode(), timeout=20)
                assert duplicate["error"]["code"] == "task_already_admitted", duplicate
                assert site.NOTES == {"125": ["Перезвонить завтра"]}
                print("Installed session service: denial caused zero writes; one approved save verified.")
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
