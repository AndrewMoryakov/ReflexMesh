"""End-to-end checks for the Windows agent: engine, then the web interface, with a scripted stand-in model.

Real here: Chrome (headless), Browser Use, the guarded tools, the Job Object cleanup, the local site, the
HTTP server, SSE, the confirmation round trip. Replaced: only the language model.
Usage: flow_tests.py [--shots DIR]   (--shots also saves screenshots of the interface)
"""
import asyncio
import http.client
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_llm  # noqa: E402
import rm_engine  # noqa: E402
import rm_server  # noqa: E402
from demo_visible import Site  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   -> {str(detail)[:200]}"), flush=True)


def site_url(site):
    return f"http://127.0.0.1:{site.server_address[1]}/"


# ---------------------------------------------------------------- engine
def engine_run(plan, site, work, *, trust=False, answer=False, minutes=2.0, stop=None, on_ask=None, control=None):
    emitted, asked = [], []
    fake_llm.install(plan, site_url(site))

    async def ask(request):
        asked.append(request)
        if on_ask:
            on_ask(request)
        return answer

    cfg = {"trust": trust, "headless": True, "fresh": True, "runs": str(work / "runs"), "max_minutes": minutes,
           "max_steps": 25}
    before = len(site.requests)
    report = asyncio.run(rm_engine.run_task("scenario", "dummy-key", cfg, emit=emitted.append, ask=ask,
                                            stop=stop or threading.Event(), control=control))
    closed = next((e for e in emitted if e["type"] == "browser_closed"), {})
    return report, emitted, asked, len(site.requests) - before, closed


def engine_tests(site, work):
    report, emitted, asked, added, closed = engine_run(fake_llm.FORM, site, work, answer=False)
    check("E1 denied: server saw 0 requests", added == 0, added)
    check("E1 denied: exactly one question asked, with a screenshot file",
          len(asked) == 1 and asked[0]["screenshot"] and (Path(report["run_folder"]) / asked[0]["screenshot"]).is_file(), asked)
    check("E1 denied: event says not allowed", any(e["type"] == "confirm_result" and e["allowed"] is False for e in emitted))
    check("E1 no browser left", closed.get("left_running") is False and closed.get("processes", 0) > 0, closed)

    report, emitted, asked, added, closed = engine_run(fake_llm.FORM, site, work, answer=True)
    check("E2 allowed once: server saw exactly 1 request", added == 1, added)
    check("E2 allowed once: report says verified_independently=false", report["verified_independently"] is False)

    report, emitted, asked, added, closed = engine_run(fake_llm.FORM, site, work, trust=True)
    check("E3 full trust: no question asked, 1 request", len(asked) == 0 and added == 1, (len(asked), added))
    check("E3 full trust: decision journaled", any(e["type"] == "note" and e["kind"] == "trusted" for e in emitted))

    twice = fake_llm.FORM[:-1] + [("click", "Send"), ("done", {"text": "done", "success": True})]
    control = {}

    def flip(request):
        control["gate"].trust = True  # the user switches full trust on while the agent is running

    report, emitted, asked, added, closed = engine_run(twice, site, work, answer=False, on_ask=flip, control=control)
    check("E4 trust switched on mid-run: asked once, then the second click went through",
          len(asked) == 1 and added == 1, (len(asked), added))

    report, emitted, asked, added, closed = engine_run(fake_llm.WAITING, site, work, trust=True, minutes=0.15)
    check("E5 time limit stops the run", report["exit"] == 2 and any(e.get("kind") == "stop" for e in emitted), report.get("exit"))
    check("E5 no browser left", closed.get("left_running") is False, closed)

    stop = threading.Event()
    threading.Timer(12, stop.set).start()
    report, emitted, asked, added, closed = engine_run(fake_llm.WAITING, site, work, trust=True, stop=stop)
    check("E6 stop event cancels the run", report["exit"] == 2 and any(e.get("kind") == "stop" for e in emitted), report.get("exit"))
    check("E6 no browser left", closed.get("left_running") is False, closed)


# ---------------------------------------------------------------- web
class Web:
    def __init__(self, work):
        self.hub = rm_server.Hub(work / "webruns")
        self.hub.runs_dir.mkdir(parents=True, exist_ok=True)
        self.hub.key = "dummy-key"
        self.token = "test-token-" + str(int(time.time()))
        self.port = rm_server.pick_port(0)
        self.ui = (HERE / "rm_ui.html").read_text(encoding="utf-8")
        self.server = rm_server.Server(("127.0.0.1", self.port), rm_server.make_handler(self.hub, self.token, self.port, self.ui))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.events, self._stop = [], False
        threading.Thread(target=self._sse, daemon=True).start()

    def request(self, method, path, body=None, *, cookie=True, host=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if cookie:
            h["Cookie"] = f"rm_token={self.token}"
        payload = raw
        if body is not None:
            h["Content-Type"] = "application/json"
            payload = json.dumps(body)
        h.update(headers or {})
        conn.request(method, path, payload, h)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, dict(response.getheaders()), data

    def _sse(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
        conn.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{self.port}", "Cookie": f"rm_token={self.token}"})
        response = conn.getresponse()
        while not self._stop:
            line = response.fp.readline()
            if not line:
                break
            if line.startswith(b"data: "):
                self.events.append(json.loads(line[6:].decode("utf-8")))

    def wait_for(self, kind, seconds=120, since=0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for event in self.events[since:]:
                if event["type"] == kind:
                    return event
            time.sleep(0.1)
        return None

    def run(self, **body):
        base = {"task": "scenario", "headless": True, "fresh": True, "max_minutes": 2, "max_steps": 25}
        return self.request("POST", "/api/run", {**base, **body})


def web_tests(site, work, shots):
    web = Web(work)
    port = web.port
    # --- who may talk to the server
    check("W1 no cookie -> 401", web.request("GET", "/api/state", cookie=False)[0] == 401)
    check("W2 wrong Host header (DNS rebinding) -> 421", web.request("GET", "/api/state", host="evil.example")[0] == 421)
    check("W3 POST that is not JSON -> 400", web.request("POST", "/api/run", raw="task=x", headers={"Content-Type": "text/plain"})[0] == 400)
    check("W4 POST from a foreign Origin -> 403", web.request("POST", "/api/run", {"task": "x"}, headers={"Origin": "http://evil.example"})[0] == 403)
    check("W5 POST without the cookie -> 403", web.request("POST", "/api/run", {"task": "x"}, cookie=False)[0] == 403)
    check("W6a wrong token -> 403", web.request("GET", "/?t=wrong", cookie=False)[0] == 403)
    status, headers, _ = web.request("GET", f"/?t={web.token}", cookie=False)
    cookie = headers.get("Set-Cookie", "")
    check("W6b right token -> 302 + HttpOnly SameSite=Strict cookie", status == 302 and "HttpOnly" in cookie and "SameSite=Strict" in cookie, (status, cookie))
    status, _, body = web.request("GET", "/")
    check("W6c page served to the cookie holder", status == 200 and b"ReflexMesh agent" in body, status)
    check("W7 path traversal in run files -> 404", web.request("GET", "/api/runs/..%2f..%2fwindows/report.json")[0] == 404)
    web.hub.key = ""
    check("W8 no API key -> 400", web.run()[0] == 400)
    web.hub.key = "dummy-key"
    check("W9 empty task -> 400", web.run(task="  ")[0] == 400)
    check("W10 unknown confirmation id is refused", json.loads(web.request("POST", "/api/confirm", {"id": "nope", "allow": True})[2])["ok"] is False)

    # --- a run with a confirmation that the user allows
    fake_llm.install(fake_llm.FORM, site_url(site))
    mark, before = len(web.events), len(site.requests)
    check("W11 run accepted", web.run()[0] == 200)
    check("W12 a second run while busy -> 409", web.run()[0] == 409)
    ask = web.wait_for("confirm_request", 120, mark)
    check("W13 confirmation request arrives over SSE with a screenshot", ask is not None and ask.get("screenshot"), ask)
    if ask:
        status, headers, body = web.request("GET", f"/api/runs/{ask['id'][:15]}/{ask['screenshot']}")
        check("W14 the screenshot is served as a PNG", status == 200 and body[:4] == b"\x89PNG", (status, body[:8]))
        check("W15 nothing was sent before the user answered", len(site.requests) == before)
        check("W16 confirm accepted", json.loads(web.request("POST", "/api/confirm", {"id": ask["id"], "allow": True})[2])["ok"] is True)
    result = web.wait_for("result", 120, mark)
    check("W17 result event, marked as not independently verified", result is not None and result["report"]["verified_independently"] is False, result)
    check("W18 the form went out exactly once", len(site.requests) - before == 1, len(site.requests) - before)
    check("W19 browser stays open until the user closes it", web.wait_for("holding", 30, mark) is not None)
    web.request("POST", "/api/close", {})
    closed = web.wait_for("browser_closed", 60, mark)
    check("W20 browser removed after Close, none left", closed is not None and closed["left_running"] is False and closed["processes"] > 0, closed)
    check("W21 idle again", web.wait_for("idle", 30, mark) is not None and json.loads(web.request("GET", "/api/state")[2])["state"] == "idle")
    history = json.loads(web.request("GET", "/api/runs")[2])
    check("W22 history lists the run", len(history) >= 1 and history[0]["exit"] == 0, history[:1])
    status, _, body = web.request("GET", f"/api/runs/{history[0]['run_id']}/report.json")
    check("W23 report.json served", status == 200 and json.loads(body)["run_id"] == history[0]["run_id"], status)

    # --- the user says no
    fake_llm.install(fake_llm.FORM, site_url(site))
    mark, before = len(web.events), len(site.requests)
    web.run()
    ask = web.wait_for("confirm_request", 120, mark)
    if ask:
        web.request("POST", "/api/confirm", {"id": ask["id"], "allow": False})
    web.wait_for("result", 120, mark)
    web.request("POST", "/api/close", {})
    web.wait_for("idle", 60, mark)
    check("W24 blocked by the user: server saw 0 requests", len(site.requests) - before == 0, len(site.requests) - before)

    # --- trust switched on and a cancel, during a run
    fake_llm.install(fake_llm.WAITING, site_url(site))
    mark = len(web.events)
    web.run(trust=False)
    web.wait_for("run_started", 60, mark)
    time.sleep(3)
    check("W25 trust switched on during a run is reported", json.loads(web.request("POST", "/api/trust", {"trust": True})[2])["ok"] is True
          and web.wait_for("note", 10, mark) is not None)
    web.request("POST", "/api/cancel", {})
    check("W26 cancel ends the run and frees the server", web.wait_for("idle", 90, mark) is not None)
    stop_note = [e for e in web.events[mark:] if e["type"] == "note" and e.get("kind") == "stop"]
    check("W27 the cancel is journaled", len(stop_note) >= 1, [e["type"] for e in web.events[mark:]][-6:])

    if shots:
        screenshots(web, site, Path(shots))
    web._stop = True
    web.server.shutdown()


def screenshots(web, site, out):
    from playwright.sync_api import sync_playwright
    out.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{web.port}/"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies([{"name": "rm_token", "value": web.token, "url": base}])
        page = context.new_page()
        page.goto(base)
        page.wait_for_timeout(2500)
        page.screenshot(path=str(out / "ui-1-idle.png"))
        check("U1 the hidden attribute really hides the 'browser stays open' banner at load",
              not page.is_visible("#holding"), "holding banner visible")
        check("U1b the key section is always visible (it is no longer hidden once a key is set)", page.is_visible("#key-box"))
        fake_llm.install(fake_llm.FORM, site_url(site))
        page.fill("#task", "Заполни форму обратной связи тестовыми данными и отправь её")
        page.click("#start")
        page.wait_for_selector("#confirm[open]", timeout=120000)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "ui-2-confirm.png"))
        reason = page.inner_text("#c-reason")
        check("U2 the confirmation names the button by its text, not its attributes",
              "Send" in reason and "submit Send" not in reason, reason)
        check("U3 the confirmation shows a screenshot of the page", page.is_visible("#c-img"))
        check("U4 Block has the focus by default (safe default)", page.evaluate("document.activeElement.id") == "c-block",
              page.evaluate("document.activeElement.id"))
        page.click("#c-allow")
        page.wait_for_selector("#holding:not([hidden])", timeout=120000)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "ui-3-result.png"), full_page=True)
        check("U5 the result is labelled as not independently verified", "независимо не проверено" in page.inner_text("#result"))
        check("U6 the holding banner is visible while the browser is held open", page.is_visible("#holding"))
        page.click("#close-browser")
        page.wait_for_function("document.getElementById('start').disabled === false", timeout=60000)
        page.set_viewport_size({"width": 420, "height": 900})
        page.wait_for_timeout(500)
        page.screenshot(path=str(out / "ui-4-narrow.png"), full_page=True)
        check("U7 no sideways scroll on a narrow screen",
              page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"),
              page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]"))
        check("U8 the holding banner is hidden again after Close", not page.is_visible("#holding"))
        browser.close()
    print("screenshots saved to", out, flush=True)


def main():
    shots = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
    work = Path(tempfile.mkdtemp(prefix="flowtest-", dir=str(HERE)))
    site = Site()
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        engine_tests(site, work)
        web_tests(site, work, shots)
    finally:
        site.shutdown()
    failed = [name for name, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; FAILED: {failed}" if failed else ""), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
