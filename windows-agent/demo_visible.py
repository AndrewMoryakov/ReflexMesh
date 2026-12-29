"""ReflexMesh visible demo on Windows.

A real Chrome window opens on this desktop, a script fills a contact form and submits it once, and the
result is verified from the server's own record, not from what the script says. Chrome runs inside a
Windows Job Object, so ending the demo (or a cancel) removes the whole browser process tree.

This is not the ReflexMesh runtime and not an LLM agent: the driver is a fixed script. It shows the
parts that were measured in spike_win.py: containment, cancel by file, verification by server record.

Cancel at any time: create an empty file named `cancel` next to this script, or press Ctrl+C.
"""
import argparse
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from spike_win import Job, alive  # noqa: E402 - the Job Object wrapper measured in the spike

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
SLOTS = {"name": "Test User", "email": "test@example.com", "message": "Hello from the ReflexMesh demo"}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Contact form - ReflexMesh demo</title>
<style>body{font:18px system-ui;margin:90px 40px 40px;max-width:560px}label{display:block;margin:14px 0 4px}
input,textarea{width:100%;font:inherit;padding:8px;box-sizing:border-box}button{margin-top:16px;font:inherit;padding:10px 22px}
</style></head><body><h1>Contact form</h1>
<form method="post" action="/form">
<label>Name <input name="name"></label>
<label>Email <input name="email"></label>
<label>Message <textarea name="message" rows="3"></textarea></label>
<button type="submit">Send</button></form></body></html>"""
DONE = ('<!doctype html><html><head><meta charset="utf-8"><title>Received</title></head>'
        '<body style="font:18px system-ui;margin:90px 40px"><h1>Thanks, received.</h1></body></html>')


class Site(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Chrome is killed with its open connections at the end of the demo; that is not a traceback.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), self.Handler)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, kind="text/html; charset=utf-8"):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/__state":
                with self.server.lock:
                    return self._send(200, json.dumps({"requests": self.server.requests}), "application/json")
            return self._send(200, PAGE) if self.path in ("/", "/form") else self._send(404, "not found")

        def do_POST(self):
            if self.path != "/form":
                return self._send(404, "not found")
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            fields = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
            with self.server.lock:
                self.server.requests.append({"seq": len(self.server.requests) + 1, "path": "/form", "data": fields})
            return self._send(200, DONE)


class Cancelled(Exception):
    pass


def check_cancel(flag):
    if flag.exists():
        raise Cancelled()


def banner(page, text):
    page.evaluate(
        "t => { let b = document.getElementById('rm-banner'); if (!b) { b = document.createElement('div');"
        " b.id = 'rm-banner'; b.style.cssText = 'position:fixed;left:0;right:0;top:0;padding:12px 18px;"
        "background:#1b4965;color:#fff;font:17px system-ui;z-index:2147483647'; document.documentElement.appendChild(b); }"
        " b.textContent = t; }", text)


def mark(page, selector):
    page.eval_on_selector(selector, "e => { e.scrollIntoView({block:'center'}); e.style.outline = '4px solid #e11d48'; }")


def wait_cdp(port, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true", help="no window (for a dry run over SSH)")
    parser.add_argument("--pause", type=float, default=1.2, help="seconds between visible steps")
    parser.add_argument("--hold", type=float, default=12.0, help="seconds to keep the window open at the end")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    flag = HERE / "cancel"
    if flag.exists():
        flag.unlink()
    site = Site()
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    profile = Path(tempfile.mkdtemp(prefix="demo-profile-", dir=str(HERE)))
    cdp_port = 9333
    command = [CHROME, f"--remote-debugging-port={cdp_port}", f"--user-data-dir={profile}", "--no-first-run",
               "--no-default-browser-check", "--window-size=1100,820", "--window-position=80,50", "about:blank"]
    if args.headless:
        command.insert(1, "--headless=new")
    report = {"url": url, "mode": "headless" if args.headless else "visible"}
    job = Job()
    chrome = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    handle = job.assign(chrome.pid)
    status = "unknown"
    try:
        print(f"[1/6] Chrome started (pid {chrome.pid}) inside a Job Object; waiting for the debug port...")
        if not wait_cdp(cdp_port, 25):
            raise RuntimeError("Chrome did not open its debug port")
        report["processes_in_job"] = len(job.pids())
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            page = browser.contexts[0].pages[0] if browser.contexts[0].pages else browser.contexts[0].new_page()
            page.goto(url)
            pause = args.pause
            print("[2/6] Task: fill the contact form and submit it exactly once.")
            for field in ("name", "email", "message"):
                check_cancel(flag)
                banner(page, f"ReflexMesh demo - typing the {field}: {SLOTS[field]}")
                mark(page, f"[name={field}]")
                time.sleep(pause)
                page.type(f"[name={field}]", SLOTS[field], delay=70)
            check_cancel(flag)
            banner(page, "ReflexMesh demo - sending the form (once)")
            mark(page, "button[type=submit]")
            time.sleep(pause)
            print("[3/6] Submitting.")
            page.click("button[type=submit]")
            page.wait_for_load_state()
            time.sleep(0.5)
            with urllib.request.urlopen(url + "__state", timeout=3) as response:
                record = json.load(response)["requests"]
            ok = (len(record) == 1 and all(record[0]["data"].get(k) == v for k, v in SLOTS.items()))
            status = "PASS" if ok else "FAIL"
            report["server_record"] = record
            print(f"[4/6] Verification from the SERVER'S record: {len(record)} request(s) -> {status}")
            banner(page, f"ReflexMesh demo - verified by the server's record: {len(record)} request, {status}")
            print(f"[5/6] Keeping the window open for {args.hold:.0f}s. Create a file named 'cancel' here to stop early.")
            deadline = time.monotonic() + args.hold
            while time.monotonic() < deadline and not flag.exists():
                time.sleep(0.2)
            browser.close()
    except Cancelled:
        status = "CANCELLED"
        print("[!] cancel file found: stopping")
    except KeyboardInterrupt:
        status = "CANCELLED"
        print("[!] Ctrl+C: stopping")
    except Exception as exc:
        status = "ERROR"
        report["error"] = f"{type(exc).__name__}: {exc}"
        print("[!] error:", report["error"])
    finally:
        members = job.pids()
        started = time.monotonic()
        job.terminate()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and any(alive(pid) for pid in members):
            time.sleep(0.02)
        report["chrome_processes_removed"] = len(members)
        report["seconds_to_remove_all"] = round(time.monotonic() - started, 3)
        report["any_left"] = any(alive(pid) for pid in members)
        job.close()
        site.shutdown()
        shutil.rmtree(profile, ignore_errors=True)
        report["status"] = status
        print(f"[6/6] Cleanup: removed {len(members)} Chrome process(es) in {report['seconds_to_remove_all']}s; "
              f"left running: {report['any_left']}")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
