"""Checks for API key management: storage, the web endpoints, leaks, and the page.

A stand-in OpenRouter (stdlib) answers GET /api/v1/key and /api/v1/models. Real: DPAPI, the HTTP server, Chrome.
Usage: key_tests.py [--shots DIR]
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_llm  # noqa: E402
import flow_tests  # noqa: E402
import rm_secrets  # noqa: E402
import rm_server  # noqa: E402
from demo_visible import Site  # noqa: E402
from flow_tests import check  # noqa: E402

GOOD = "sk-or-v1-" + "g" * 40
BAD = "sk-or-v1-" + "b" * 40
OTHER = "sk-or-v1-" + "o" * 40
ENVKEY = "sk-or-v1-" + "e" * 40
LABEL_SECRET = "labelsecretpart"


class FakeOpenRouter(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.Handler)
        self.mode = "normal"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.server.mode == "blocked":
                return self._reply(403, {"error": "blocked"})
            if self.path.endswith("/models"):
                return self._reply(200, {"data": []})
            if self.path.endswith("/key"):
                if self.headers.get("Authorization") == f"Bearer {GOOD}":
                    return self._reply(200, {"data": {"label": f"sk-or-v1-{LABEL_SECRET}", "usage": 0}})
                return self._reply(401, {"error": "invalid"})
            return self._reply(404, {})

        def _reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server_address[1]}/api/v1"


class RecordingWeb(flow_tests.Web):
    """Remembers every response body so leaks can be searched for at the end."""
    bodies = []

    def request(self, *args, **kwargs):
        status, headers, data = super().request(*args, **kwargs)
        RecordingWeb.bodies.append(data)
        return status, headers, data


def api(web, path, body=None, **kw):
    status, _, data = web.request("POST" if body is not None else "GET", path, body, **kw)
    try:
        return status, json.loads(data)
    except ValueError:
        return status, {}


SKIPPED = []


def stand_in_crypto():
    """Reversible stand-in with an integrity check, so storage LOGIC is tested in any session."""
    import base64
    import hashlib

    def protect(data):
        return b"FAKE1" + hashlib.sha256(data).digest()[:8] + base64.b64encode(bytes(b ^ 0x5A for b in data))

    def unprotect(blob):
        try:
            if not blob.startswith(b"FAKE1"):
                raise ValueError
            mac, body = blob[5:13], base64.b64decode(blob[13:], validate=True)
            data = bytes(b ^ 0x5A for b in body)
            if hashlib.sha256(data).digest()[:8] != mac:
                raise ValueError
            return data
        except Exception:
            raise OSError(13, "bad blob") from None

    return protect, unprotect


def storage_logic_tests(work):
    default = rm_secrets.default_key_file({"LOCALAPPDATA": r"C:\Users\someone\AppData\Local"})
    check("K0 the default key file is in the user's profile",
          str(default).replace("/", "\\").lower().endswith(r"appdata\local\reflexmesh\openrouter.key.dpapi"), default)
    check("K0b the default key file is not inside the project folder",
          rm_secrets.HERE not in rm_secrets.default_key_file().parents and rm_secrets.HERE not in rm_secrets.KEY_FILE.parents,
          rm_secrets.KEY_FILE)
    check("K0c without LOCALAPPDATA it still falls back to the profile, not the project",
          rm_secrets.HERE not in rm_secrets.default_key_file({}).parents, rm_secrets.default_key_file({}))
    real = rm_secrets.protect, rm_secrets.unprotect
    rm_secrets.protect, rm_secrets.unprotect = stand_in_crypto()
    rm_secrets._available = None
    rm_secrets.KEY_FILE = work / "secrets" / "openrouter.key.dpapi"
    os.environ.pop("OPENROUTER_API_KEY", None)
    check("K1 nothing saved at the start", rm_secrets.load() is None)
    rm_secrets.save(GOOD)
    check("K2 saved key reads back", rm_secrets.load() == GOOD)
    raw = rm_secrets.KEY_FILE.read_bytes()
    check("K3 the file does not contain the key, its tail or its prefix in clear",
          GOOD.encode() not in raw and GOOD[-12:].encode() not in raw and b"sk-or-v1" not in raw, raw[:40])
    check("K3b no temporary file is left behind", not rm_secrets.KEY_FILE.with_suffix(".tmp").exists())
    tampered = bytearray(raw)
    tampered[len(tampered) // 2] ^= 0xFF
    rm_secrets.KEY_FILE.write_bytes(bytes(tampered))
    check("K4 a damaged file yields no key, not an exception", rm_secrets.load() is None)
    problems = [rm_secrets.format_problem(v) for v in ("", "   ", "sk or v1 abcdefghijkl", GOOD + "\n", "ключ-на-русском-1234",
                                                       "short", "x" * 500)]
    check("K6 malformed keys are refused with a reason", all(problems), problems)
    check("K7 a well-formed key is accepted", rm_secrets.format_problem(GOOD) is None)
    raised = False
    try:
        rm_secrets.save("bad key")
    except ValueError:
        raised = True
    check("K8 save() refuses a malformed key", raised and not rm_secrets.KEY_FILE.with_suffix(".tmp").exists())
    rm_secrets.delete()
    rm_secrets.delete()
    check("K9 delete is idempotent and removes the file", not rm_secrets.KEY_FILE.exists())
    rm_secrets.save(OTHER)
    check("K10 saved key beats the environment", rm_secrets.resolve({"OPENROUTER_API_KEY": ENVKEY}) == (OTHER, "saved"))
    rm_secrets.delete()
    check("K11 the environment is used when nothing is saved", rm_secrets.resolve({"OPENROUTER_API_KEY": ENVKEY}) == (ENVKEY, "env"))
    check("K12 nothing anywhere -> none", rm_secrets.resolve({}) == ("", "none"))
    check("K13 tail shows only the last four characters", rm_secrets.tail(GOOD) == "…gggg" and rm_secrets.tail("short") == "")
    return real


def dpapi_tests(work, real):
    """The real Windows encryption. Skipped (not passed) when this session cannot use DPAPI."""
    rm_secrets.protect, rm_secrets.unprotect = real
    rm_secrets._available = None
    ok, why = rm_secrets.available()
    if not ok:
        SKIPPED.append(f"DPAPI checks ({why}): run  rm_secrets.py --selftest  in your own Windows session")
        print(f"SKIP  real DPAPI checks: not available in this session ({why})", flush=True)
        return
    rm_secrets.KEY_FILE = work / "secrets" / "real.dpapi"
    rm_secrets.save(GOOD)
    raw = rm_secrets.KEY_FILE.read_bytes()
    check("D1 DPAPI round trip", rm_secrets.load() == GOOD)
    check("D2 DPAPI file is not plaintext", GOOD.encode() not in raw and b"sk-or-v1" not in raw)
    damaged = bytearray(raw)
    damaged[len(damaged) // 2] ^= 0xFF
    rm_secrets.KEY_FILE.write_bytes(bytes(damaged))
    check("D3 DPAPI: a damaged file yields no key", rm_secrets.load() is None)
    original = rm_secrets.ENTROPY
    rm_secrets.ENTROPY = b"someone else"
    blob = rm_secrets.protect(GOOD.encode())
    rm_secrets.ENTROPY = original
    rm_secrets.KEY_FILE.write_bytes(blob)
    check("D4 DPAPI: a blob made with different entropy is refused", rm_secrets.load() is None)
    rm_secrets.delete()


def web_tests(work, shots):
    rm_secrets.protect, rm_secrets.unprotect = stand_in_crypto()
    rm_secrets._available = None
    rm_secrets.KEY_FILE = work / "secrets" / "web.dpapi"
    fake = FakeOpenRouter()
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    site = Site()
    threading.Thread(target=site.serve_forever, daemon=True).start()
    web = RecordingWeb(work)
    web.hub.api_base = fake.base
    web.hub.session_key = ""
    web.hub.refresh_key()
    state = lambda: api(web, "/api/state")[1]  # noqa: E731

    info = state()["key"]
    check("KW1 no key at the start; remembering is possible", {k: info[k] for k in ("set", "source", "tail")} ==
          {"set": False, "source": "none", "tail": ""} and info["can_remember"] is True, info)
    check("KW2 an empty key is refused", api(web, "/api/key", {"key": ""})[0] == 400)
    check("KW3 a key with spaces is refused with a reason", api(web, "/api/key", {"key": "sk or v1 abcdefghijklmnop"})[1].get("error"))
    check("KW4 a run without a key is refused", api(web, "/api/run", {"task": "x"})[0] == 400)

    status, body = api(web, "/api/key", {"key": GOOD, "remember": False})
    check("KW5 a session key is accepted and reported with its last four characters",
          status == 200 and {k: body["key"][k] for k in ("set", "source", "tail")} ==
          {"set": True, "source": "session", "tail": "…gggg"}, body)
    check("KW6 'remember' unchecked writes nothing to disk", not rm_secrets.KEY_FILE.exists())
    status, body = api(web, "/api/key/check", {})
    check("KW7 check: OpenRouter accepts the key", body.get("ok") is True and "принял" in body.get("message", ""), body)
    check("KW8 check never echoes the key or the provider's key label", GOOD not in json.dumps(body) and LABEL_SECRET not in json.dumps(body))
    web.hub.session_key = BAD
    web.hub.refresh_key()
    status, body = api(web, "/api/key/check", {})
    check("KW9 check: a rejected key says so", body.get("ok") is False and body.get("status") == 401 and "отклонил" in body.get("message", ""), body)
    fake.mode = "blocked"
    status, body = api(web, "/api/key/check", {})
    check("KW10 check: a blocked network says 403, not 'bad key'", body.get("status") == 403 and "403" in body.get("message", ""), body)
    fake.mode = "normal"
    saved_base, web.hub.api_base = web.hub.api_base, "http://127.0.0.1:9/api/v1"
    status, body = api(web, "/api/key/check", {})
    check("KW11 check: an unreachable provider is reported as such", body.get("ok") is False and body.get("status") is None, body)
    web.hub.api_base = saved_base

    status, body = api(web, "/api/key", {"key": GOOD, "remember": True})
    check("KW12 'remember' stores an encrypted file", status == 200 and rm_secrets.KEY_FILE.is_file()
          and GOOD.encode() not in rm_secrets.KEY_FILE.read_bytes())
    restarted = rm_server.Hub(work / "webruns2")
    check("KW12b the response says it was remembered", status == 200 and body.get("remembered") is True and not body.get("warning"), body)
    check("KW13 after a restart the saved key is found without typing it",
          restarted.key == GOOD and restarted.key_source == "saved", restarted.key_source)

    os.environ["OPENROUTER_API_KEY"] = ENVKEY
    web.hub.session_key = ""
    web.hub.refresh_key()
    check("KW14 saved key beats the environment variable", web.hub.key == GOOD and web.hub.key_source == "saved")
    api(web, "/api/key", {"key": OTHER, "remember": False})
    check("KW15 a session key beats the saved one", web.hub.key == OTHER and web.hub.key_source == "session")
    body = api(web, "/api/key/clear", {})[1]
    check("KW16 Forget removes the session key and the saved file, and says what remains",
          not rm_secrets.KEY_FILE.exists() and body["key"]["source"] == "env" and body["key"]["set"], body)
    os.environ.pop("OPENROUTER_API_KEY")
    body = api(web, "/api/key/clear", {})[1]
    check("KW17 with nothing left the key is unset", body["key"]["set"] is False, body)

    check("KW18 key endpoints need the cookie", api(web, "/api/key", {"key": GOOD}, cookie=False)[0] == 403)
    check("KW19 key endpoints refuse a foreign Origin",
          api(web, "/api/key/clear", {}, headers={"Origin": "http://evil.example"})[0] == 403)

    # When the encryption is not available the key still works for the session, nothing is written, and the user is told.
    def broken(_data):
        raise OSError(5, "access denied")

    working = rm_secrets.protect
    rm_secrets.protect = broken
    api(web, "/api/key/clear", {})
    status, body = api(web, "/api/key", {"key": GOOD, "remember": True})
    check("KW22 encryption unavailable: key accepted for the session, not remembered, warning shown",
          status == 200 and body["remembered"] is False and body["warning"] and body["key"]["source"] == "session"
          and not rm_secrets.KEY_FILE.exists(), body)
    rm_secrets.protect = working

    # A whole run with a key set: it must not appear in any response, event, report or run file.
    api(web, "/api/key", {"key": GOOD, "remember": False})
    fake_llm.install(fake_llm.FORM, f"http://127.0.0.1:{site.server_address[1]}/")
    mark = len(web.events)
    api(web, "/api/run", {"task": "send the form", "trust": True, "headless": True, "fresh": True, "max_minutes": 2})
    web.wait_for("result", 120, mark)
    web.request("POST", "/api/close", {})
    web.wait_for("idle", 60, mark)
    state()
    api(web, "/api/runs")
    blobs = [b.decode("utf-8", "replace") for b in RecordingWeb.bodies]
    blobs += [json.dumps(e, ensure_ascii=False) for e in web.events]
    for path in (work / "webruns").rglob("*"):
        if path.is_file() and path.suffix in (".json", ".jsonl", ".txt"):
            blobs.append(path.read_text(encoding="utf-8", errors="replace"))
    check("KW20 the key is in no response, event, report or run file", not any(GOOD in b or OTHER in b for b in blobs),
          [i for i, b in enumerate(blobs) if GOOD in b][:3])
    check("KW21 a run with the key set completed (the key reached the engine)", any(e["type"] == "result" for e in web.events[mark:]))

    if shots:
        page_tests(web, Path(shots))
    web._stop = True
    web.server.shutdown()
    fake.shutdown()
    site.shutdown()


def page_tests(web, out):
    from playwright.sync_api import sync_playwright
    out.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{web.port}/"
    api(web, "/api/key/clear", {})
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies([{"name": "rm_token", "value": web.token, "url": base}])
        page = context.new_page()
        page.goto(base)
        page.wait_for_timeout(1500)
        check("KU0 full trust does not stay switched on after a run that used it", not page.is_checked("#trust"),
              "the trust checkbox is still checked")
        check("KU1 key section is visible with no key set", page.is_visible("#key-box") and "Не задан" in page.inner_text("#key-status"))
        check("KU2 Forget is disabled when there is nothing to forget", page.is_disabled("#forget-key"))
        page.click("#save-key")
        check("KU3 saving nothing asks for a key", "Вставьте ключ" in page.inner_text("#key-msg"), page.inner_text("#key-msg"))
        page.fill("#key", GOOD)
        page.check("#key-show")
        check("KU4 'show' reveals the typed key", page.evaluate("document.getElementById('key').type") == "text")
        page.uncheck("#key-show")
        check("KU5 hiding it again", page.evaluate("document.getElementById('key').type") == "password")
        page.uncheck("#key-remember")
        page.click("#save-key")
        page.wait_for_function("document.getElementById('key-status').textContent.includes('на эту сессию')", timeout=10000)
        check("KU6 saved for the session: status and header badge show only the tail",
              "gggg" in page.inner_text("#key-status") and "gggg" in page.inner_text("#b-key") and GOOD not in page.content(),
              page.inner_text("#key-status"))
        check("KU7 the input is emptied after saving", page.input_value("#key") == "")
        page.click("#check-key")
        page.wait_for_function("document.getElementById('key-msg').textContent.includes('принял')", timeout=20000)
        check("KU8 Check reports that OpenRouter accepted the key", page.evaluate("document.getElementById('key-msg').className").endswith("ok"))
        page.fill("#key", OTHER)
        page.check("#key-remember")
        page.press("#key", "Enter")
        page.wait_for_function("document.getElementById('key-status').textContent.includes('на компьютере') || document.getElementById('key-status').textContent.includes('сессию')", timeout=10000)
        check("KU9 Enter saves, 'remember' writes the encrypted file", rm_secrets.KEY_FILE.is_file())
        page.screenshot(path=str(out / "ui-5-key.png"))
        page.once("dialog", lambda d: d.accept())
        page.click("#forget-key")
        page.wait_for_function("document.getElementById('key-status').textContent.includes('Не задан')", timeout=10000)
        check("KU10 Forget clears the key, the file and the badge", not rm_secrets.KEY_FILE.exists() and "не задан" in page.inner_text("#b-key"))
        rm_secrets._available = (False, "test")
        page.reload()
        page.wait_for_timeout(1500)
        check("KU11 when remembering is impossible the box is disabled and says why",
              page.is_disabled("#key-remember") and "недоступно" in page.inner_text("#remember-note"), page.inner_text("#remember-note"))
        rm_secrets._available = None
        browser.close()


def main():
    shots = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
    work = Path(tempfile.mkdtemp(prefix="keytest-", dir=str(HERE)))
    real = storage_logic_tests(work)
    dpapi_tests(work, real)
    web_tests(work, shots)
    failed = [name for name, ok in flow_tests.RESULTS if not ok]
    print(f"\n{len(flow_tests.RESULTS) - len(failed)}/{len(flow_tests.RESULTS)} checks passed"
          + (f"; FAILED: {failed}" if failed else "") + (f"; SKIPPED: {SKIPPED}" if SKIPPED else ""), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
