"""Local web interface for the ReflexMesh Windows agent.

  start_ui.bat            opens http://127.0.0.1:<port>/ in your normal browser

Security: the server listens on 127.0.0.1 only. Every request needs the one-time token (first visit sets an
HttpOnly SameSite=Strict cookie), the Host and Origin headers must be this server, and every POST must be
JSON. A page in another tab of your browser therefore cannot start or approve anything. The API key lives in
memory only. For access from another machine use an SSH tunnel (ssh -L), never a wider bind.
"""
import argparse
import asyncio
import http.server
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rm_engine  # noqa: E402
import rm_secrets  # noqa: E402

RUN_ID = re.compile(r"^\d{8}-\d{6}$")
RUN_FILE = re.compile(r"^(final\.png|confirm-\d+\.png|report\.json|steps\.jsonl|task\.txt)$")
CONFIRM_TIMEOUT = 600
HOLD_TIMEOUT = 900


class Busy(Exception):
    pass


class Hub:
    """State shared by the HTTP threads and the one worker thread that runs the agent."""

    def __init__(self, runs_dir):
        self.runs_dir = Path(runs_dir)
        self.lock = threading.Lock()
        self.events, self.subscribers = [], []
        self.state = "idle"
        self.stop = threading.Event()
        self.control = {}
        self.pending = {}
        self.hold_event = threading.Event()
        self.session_key = ""
        self.api_base = rm_engine.DEFAULTS["api_base"]
        self.key, self.key_source = "", "none"
        self.refresh_key()

    # ---- the API key: typed for this session > saved (DPAPI) > OPENROUTER_API_KEY. Never logged, never returned.
    def refresh_key(self):
        if self.session_key:
            self.key, self.key_source = self.session_key, "session"
        else:
            self.key, self.key_source = rm_secrets.resolve()

    def key_info(self):
        return {"set": bool(self.key), "source": self.key_source, "tail": rm_secrets.tail(self.key),
                "can_remember": rm_secrets.available()[0]}

    def set_key(self, key, remember):
        """Accept the key for this session; also save it when asked and possible. Returns (remembered, warning)."""
        problem = rm_secrets.format_problem(key)
        if problem:
            raise ValueError(problem)
        remembered, warning = False, ""
        if remember:
            try:
                rm_secrets.save(key)
                remembered = True
            except OSError:
                warning = ("Ключ принят на эту сессию, но сохранить его зашифрованным не удалось: "
                           "в этой сессии Windows шифрование недоступно. Ничего не записано на диск.")
        self.session_key = key
        self.refresh_key()
        return remembered, warning

    def clear_key(self):
        self.session_key = ""
        rm_secrets.delete()
        self.refresh_key()

    def check_key(self):
        """Ask OpenRouter whether the current key is accepted. The answer never contains the key."""
        if not self.key:
            return {"ok": False, "status": None, "message": "ключ не задан"}
        request = urllib.request.Request(self.api_base.rstrip("/") + "/key",
                                         headers={"Authorization": f"Bearer {self.key}", "User-Agent": "reflexmesh-agent/0.1"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return {"ok": True, "status": response.status, "message": "OpenRouter принял ключ"}
        except urllib.error.HTTPError as exc:
            message = {401: "OpenRouter отклонил ключ: он неверный или отозван",
                       403: "ответ 403: сеть закрыта для вашего региона либо у ключа нет прав"}.get(
                exc.code, f"OpenRouter ответил HTTP {exc.code}")
            return {"ok": False, "status": exc.code, "message": message}
        except OSError as exc:
            return {"ok": False, "status": None, "message": f"нет связи с OpenRouter ({type(exc).__name__})"}

    def emit(self, event):
        with self.lock:
            event = {"seq": len(self.events) + 1, "time": time.time(), **event}
            self.events.append(event)
            subscribers = list(self.subscribers)
        for q in subscribers:
            q.put(event)

    def start(self, task, cfg):
        with self.lock:
            if self.state != "idle":
                raise Busy()
            self.state = "running"
            self.events, self.pending, self.control = [], {}, {}
            self.stop, self.hold_event = threading.Event(), threading.Event()
        threading.Thread(target=self._work, args=(task, cfg), daemon=True).start()

    def _work(self, task, cfg):
        async def ask(request):
            slot = {"event": threading.Event(), "allowed": False}
            self.pending[request["id"]] = slot
            answered = await asyncio.to_thread(slot["event"].wait, CONFIRM_TIMEOUT)
            self.pending.pop(request["id"], None)
            return bool(answered and slot["allowed"])

        async def hold():
            if self.stop.is_set():
                return
            self.emit({"type": "holding"})
            await asyncio.to_thread(self.hold_event.wait, HOLD_TIMEOUT)

        try:
            asyncio.run(rm_engine.run_task(task, self.key, cfg, emit=self.emit, ask=ask, hold=hold,
                                           stop=self.stop, control=self.control))
        except Exception as exc:
            self.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            with self.lock:
                self.state = "idle"
            self.emit({"type": "idle"})

    def confirm(self, request_id, allow):
        slot = self.pending.get(request_id)
        if slot is None:
            return False
        slot["allowed"] = bool(allow)
        slot["event"].set()
        return True

    def cancel(self):
        self.stop.set()
        for slot in list(self.pending.values()):
            slot["allowed"] = False
            slot["event"].set()
        self.hold_event.set()

    def history(self, limit=30):
        rows = []
        folders = sorted((p for p in self.runs_dir.glob("*") if RUN_ID.match(p.name)), reverse=True)[:limit]
        for folder in folders:
            try:
                report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
            except Exception:
                report = {}
            rows.append({"run_id": folder.name, "task": report.get("task") or _read(folder / "task.txt"),
                         "exit": report.get("exit"), "finished": report.get("finished"),
                         "seconds": report.get("seconds")})
        return rows


def _read(path):
    try:
        return path.read_text(encoding="utf-8")[:300]
    except Exception:
        return ""


def make_handler(hub, token, port, ui_html):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # request lines can contain the token
            pass

        def _send(self, code, body=b"", kind="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in extra:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            if self.headers.get("Host", "") not in allowed_hosts:
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin not in allowed_origins:
                return False
            cookie = self.headers.get("Cookie", "")
            given = next((c.split("=", 1)[1] for c in (x.strip() for x in cookie.split(";")) if c.startswith("rm_token=")), "")
            return secrets.compare_digest(given, token)

        def _json_body(self):
            if "application/json" not in self.headers.get("Content-Type", ""):
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
                return json.loads(self.rfile.read(min(length, 65536)).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return None

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._send(421, {"error": "wrong host"})
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/" and "t" in query:
                if secrets.compare_digest(query["t"][0], token):
                    cookie = f"rm_token={token}; HttpOnly; SameSite=Strict; Path=/"
                    return self._send(302, b"", "text/plain", [("Set-Cookie", cookie), ("Location", "/")])
                return self._send(403, "bad token", "text/plain")
            if not self._authed():
                return self._send(401, "Open the link printed by start_ui.bat (it carries a one-time token).", "text/plain")
            if parsed.path == "/":
                return self._send(200, ui_html, "text/html; charset=utf-8")
            if parsed.path == "/api/state":
                return self._send(200, {"state": hub.state, "has_key": bool(hub.key), "key": hub.key_info(),
                                        "defaults": rm_engine.DEFAULTS, "pending": [{"id": k} for k in hub.pending]})
            if parsed.path == "/api/network":
                problem = rm_engine.preflight(hub.api_base)
                return self._send(200, {"ok": problem is None, "message": problem or "reachable",
                                        "blocked": bool(problem and "HTTP 403" in problem)})
            if parsed.path == "/api/runs":
                return self._send(200, hub.history())
            match = re.match(r"^/api/runs/([^/]+)/([^/]+)$", parsed.path)
            if match and RUN_ID.match(match.group(1)) and RUN_FILE.match(match.group(2)):
                path = hub.runs_dir / match.group(1) / match.group(2)
                if path.is_file():
                    kind = "image/png" if path.suffix == ".png" else "text/plain; charset=utf-8"
                    return self._send(200, path.read_bytes(), kind)
                return self._send(404, {"error": "not found"})
            if parsed.path == "/api/events":
                return self._events()
            return self._send(404, {"error": "not found"})

        def _events(self):
            q = queue.Queue()
            with hub.lock:
                backlog = list(hub.events)
                hub.subscribers.append(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                for event in backlog:
                    self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        event = q.get(timeout=15)
                        self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except (OSError, ValueError):
                pass
            finally:
                with hub.lock:
                    if q in hub.subscribers:
                        hub.subscribers.remove(q)

        def do_POST(self):
            if not self._authed():
                return self._send(403, {"error": "forbidden"})
            body = self._json_body()
            if body is None:
                return self._send(400, {"error": "JSON body required"})
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/run":
                task = str(body.get("task", "")).strip()
                if not task:
                    return self._send(400, {"error": "task is empty"})
                if not hub.key:
                    return self._send(400, {"error": "no API key: paste it in the page or set OPENROUTER_API_KEY"})
                domains = body.get("allow_domain") or []
                if isinstance(domains, str):
                    domains = [d.strip() for d in re.split(r"[,\s]+", domains) if d.strip()]
                cfg = {"trust": bool(body.get("trust")), "fresh": bool(body.get("fresh")),
                       "model": str(body.get("model") or rm_engine.DEFAULT_MODEL),
                       "max_steps": max(1, min(int(body.get("max_steps") or 30), 200)),
                       "max_minutes": max(0.5, min(float(body.get("max_minutes") or 15), 120)),
                       "allow_domain": domains or None, "headless": bool(body.get("headless")),
                       "runs": str(hub.runs_dir)}
                try:
                    hub.start(task, cfg)
                except Busy:
                    return self._send(409, {"error": "a task is already running"})
                return self._send(200, {"ok": True})
            if path == "/api/confirm":
                return self._send(200, {"ok": hub.confirm(str(body.get("id", "")), body.get("allow"))})
            if path == "/api/cancel":
                hub.cancel()
                return self._send(200, {"ok": True})
            if path == "/api/trust":
                gate = hub.control.get("gate")
                if gate is not None:
                    gate.trust = bool(body.get("trust"))
                    hub.emit({"type": "note", "kind": "trust", "trust": gate.trust, "message":
                              "full trust mode ON: no more confirmations" if gate.trust else "full trust mode OFF", "url": ""})
                return self._send(200, {"ok": gate is not None})
            if path == "/api/close":
                hub.hold_event.set()
                return self._send(200, {"ok": True})
            if path == "/api/key":
                try:
                    remembered, warning = hub.set_key(str(body.get("key", "")), bool(body.get("remember")))
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, {"ok": True, "key": hub.key_info(), "remembered": remembered, "warning": warning})
            if path == "/api/key/clear":
                hub.clear_key()
                return self._send(200, {"ok": True, "key": hub.key_info()})
            if path == "/api/key/check":
                return self._send(200, hub.check_key())
            return self._send(404, {"error": "not found"})

    return Handler


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # A browser closing a tab or a keep-alive connection is normal, not a traceback.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def pick_port(wanted):
    """The wanted port if free, else any free one (the handler must know the final port for its Host check)."""
    for candidate in (wanted, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise SystemExit("no free local port")


def main():
    parser = argparse.ArgumentParser(description="Local web interface for the ReflexMesh Windows agent.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs", default=rm_engine.DEFAULTS["runs"])
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    args = parser.parse_args()
    hub = Hub(args.runs)
    hub.runs_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    ui_html = (HERE / "rm_ui.html").read_text(encoding="utf-8")
    port = pick_port(args.port)
    server = Server(("127.0.0.1", port), make_handler(hub, token, port, ui_html))
    url = f"http://127.0.0.1:{port}/?t={token}"
    print(f"ReflexMesh agent UI: {url}\n(this link carries a one-time token; keep it private. Ctrl+C stops the server.)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.cancel()
        server.server_close()


if __name__ == "__main__":
    main()
