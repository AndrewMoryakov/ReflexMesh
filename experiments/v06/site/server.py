"""A small order-desk site for V0.6 browser checks, with NO ReflexMesh markup.

    python server.py --port 8770

Plain HTML in an ordinary shape: a nav, a search form, a results list, an order page with
a note form. Nothing here names a ReflexMesh ID, and the core has no scenario for it. The
state oracle at /__state is for tests that must check what the server recorded; the
control loop never reads it.

Routes:
  /                    dashboard
  /catalog             260 buttons, to see how a dense page is reported
  /tall                a short text on a tall page: scrolling moves the window, the text stays the same
  /long-fields         two fields whose labels share their first 87 characters
  /f11/<kind>          one small form inside a same-origin frame (same), a frame of another site (cross: localhost,
                       out of process), a frame of another origin on the same site (cross-port?port=N: in process),
                       an open shadow root (shadow-open) or a closed one (shadow-closed); POST /f11/hit/<kind> records it
  /fx/<kind>           F-check pages: dynamic (a comment field added by script), twins (two forms with identical
                       buttons), popup (a button that opens a tab of another origin), dense (300 links in one screen,
                       more than one observation lists); POST /fx/hit/<kind> records what reached it
  /leave               redirects to another origin (localhost), for allowed-origins checks
  /orders[?q=...]      search form, and matching orders when q is given
  /orders/<id>         one order: details, saved notes, a note form with priority and notify; order 301 saves its
                       note and then closes the connection without an answer (a lost response), and its form puts a
                       fresh id into each submission it sends; order 302's note field posts itself to
                       /orders/302/autosave when it loses focus
                       order 303 shows a "Note saved" banner with the note and never saves anything
  /orders/<id>/tracking    a small page, opened by the order page in a new tab
  POST /orders/<id>/note   saves a note (303 back to the order)
  /orders/<id>/wizard/<1|2|3>   the same note in three steps; each step's POST stores a server-side draft
  /__state             JSON: recorded requests and notes
  POST /__claim        claim the site for one attempt: {"attempt_id"} -> {"claim_id", "token"}; 409 while claimed
  GET /__evidence      with `Authorization: Bearer <token>`: what happened under the claim (requests, notes
                       added, requests still being handled); the registered check `order_desk` reads this
  POST /__release      with the token: end the claim

The claim is what binds the server's record to one attempt: every request is tagged with the claim that was
active when it arrived, and a second claim is refused while one is active. It cannot tell a browser driven by
ReflexMesh from any other client that reaches the site during the claim; the site is local and started for runs.
"""
import argparse
import hashlib
import hmac
import json
import secrets
import threading
import uuid
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LOCK = threading.Lock()
ORDERS = {
    "124": {"customer": "Ivanov", "status": "Shipped"},
    "125": {"customer": "Petrov", "status": "Processing"},
    "126": {"customer": "Sidorova", "status": "Delivered"},
    "301": {"customer": "Orlova", "status": "Processing"},
    "302": {"customer": "Lebedev", "status": "Processing"},
    "303": {"customer": "Petrova", "status": "Processing"},
}
LOST_RESPONSE = {"301"}     # its note is saved, then the connection closes with no answer (F06)
AUTOSAVE = {"302"}          # its note field sends itself to the server when it loses focus (F06)
AUTOSAVED: dict[str, list[str]] = {}
OLD_TOAST = {"303"}         # shows a success banner for a note it never saved (F08)
FX_HITS: list[dict] = []    # what reached POST /fx/hit/<kind>
SUBMISSIONS: dict[str, list[str]] = {}   # per lost-response order, the submission id of every note POST
NOTES: dict[str, list[str]] = {}
F11_HITS: list[dict] = []   # what a form in a frame or a shadow root actually sent, by page kind
META: dict[str, dict] = {}
REQUESTS: list[dict] = []
DRAFTS: dict[str, dict] = {}   # the wizard's progress per order: it lives on the server, not on the page
CLAIM: dict = {}          # claim_id, attempt_id, token_hash, notes_at
IN_FLIGHT = [0]           # page requests being handled right now


def page(title: str, body: str) -> bytes:
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>{escape(title)}</title>
<style>body{{font:16px sans-serif;margin:2rem}} nav a{{margin-right:1rem}} li{{margin:.4rem 0}}
label{{display:block;margin:.6rem 0 .2rem}} textarea{{width:24rem;height:5rem}}</style></head>
<body><nav><a href="/">Dashboard</a><a href="/orders">Orders</a></nav>
<h1>{escape(title)}</h1>{body}</body></html>""".encode("utf-8")


# Synthetic document fixture. No personal data or integration with a real portal.
def statement_pdf() -> bytes:
    content = b"BT /F1 12 Tf 40 780 Td (SYNTHETIC STATEMENT - TEST ACCOUNT 125) Tj ET"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(pdf)


def dashboard(port: int) -> bytes:
    # A link to another origin (localhost, not 127.0.0.1) for the allowed-origins checks.
    return page("Dashboard", "<p>Welcome. Use <b>Orders</b> to look up an order.</p>"
                f'<p><a href="http://localhost:{port}/">External portal</a></p>'
                '<p><a href="/leave">Partner offer</a></p>')


def catalog() -> bytes:
    """A dense page: 260 buttons, far more than one observation may list."""
    buttons = "".join(f'<li><button type="button">Item {n}</button></li>' for n in range(1, 261))
    return page("Catalog", f"<ul>{buttons}</ul>")


def tall() -> bytes:
    """Four short paragraphs far apart. The whole text is read on every observation, so it is the same at
    every scroll position, as on an infinite-scroll page before the next batch loads."""
    parts = "".join(f'<p style="margin-bottom:1500px">Section {n}</p>' for n in range(1, 5))
    return page("Tall page", parts)


LONG_LABEL = "Instructions for the courier who brings this order to the back entrance of the building"


def long_fields() -> bytes:
    """Two text fields whose labels differ only after the first 87 characters: an observation cuts names to 80."""
    inputs = "".join(f'<p><label for="{key}">{LONG_LABEL} ({when})</label><input id="{key}" name="{key}" type="text"></p>'
                     for key, when in (("morning", "morning"), ("evening", "evening")))
    return page("Delivery", f'<form method="get" action="/long-fields">{inputs}<button type="submit">Send</button></form>')


def f11_form(kind: str) -> str:
    """The same small form wherever it sits, so a probe compares placements, not forms."""
    return (f'<form method="post" action="/f11/hit/{kind}"><label for="word">Word</label>'
            '<input id="word" name="word" type="text"><button type="submit">Send word</button></form>')


def f11(kind: str, port: int, other_port: str = "") -> bytes | None:
    """F11 probes: the form in a frame of the same origin, of another site (localhost, not 127.0.0.1), of another
    origin on the same site (127.0.0.1 on `other_port`, which Chrome keeps in process), or in a shadow root."""
    if kind in ("same", "cross", "cross-port"):
        src = {"same": f"/f11/inner/{kind}", "cross": f"http://localhost:{port}/f11/inner/{kind}",
               "cross-port": f"http://127.0.0.1:{other_port}/f11/inner/{kind}"}[kind]
        return page(f"F11 {kind}", f'<p>Outside the frame.</p><iframe title="Inner form" src="{src}" width="640" height="220"></iframe>')
    if kind in ("shadow-open", "shadow-closed"):
        mode = kind.split("-")[1]
        script = ("<script>customElements.define('f11-box', class extends HTMLElement { constructor() { super();"
                  f" this.attachShadow({{mode: '{mode}'}}).innerHTML = {json.dumps(f11_form(kind))}; }} }});</script>")
        return page(f"F11 {kind}", f"<p>Outside the shadow root.</p><f11-box></f11-box>{script}")
    return None


def fx(kind: str, port: int) -> bytes | None:
    """Pages for the F checks that the order desk does not cover."""
    hit = f'<form method="post" action="/fx/hit/{kind}">'
    if kind == "dynamic":    # F01: the field exists only after a script adds it
        script = ("<script>document.getElementById('more').addEventListener('click', () => {"
                  " document.getElementById('slot').innerHTML = '<label for=\"word\">Comment</label>"
                  "<input id=\"word\" name=\"word\" type=\"text\"><button type=\"submit\">Send comment</button>'; });</script>")
        return page("Feedback", hit + '<button type="button" id="more">Add a comment</button><div id="slot"></div></form>' + script)
    if kind == "confirm-gate":
        # Independent server witness before the JS dialogue and only after OK.
        script = ("<script>document.getElementById('arm').addEventListener('click', async () => {"
                  "await fetch('/fx/hit/confirm-open', {method:'POST'});"
                  "if(confirm('Apply this synthetic change?')) "
                  "await fetch('/fx/hit/confirm-accepted', {method:'POST'}); });</script>")
        return page("Confirm gate", '<button id="arm">Open confirmation</button>' + script)
    if kind == "rotating-export":    # the export link gets a new one-time address after each click
        script = ("<script>const a = document.getElementById('get'); let n = 1;"
                  " a.addEventListener('click', () => setTimeout(() => { a.href = '/fx/export?t=' + (++n); }, 0));</script>")
        return page("Export desk", '<a id="get" href="/fx/export?t=1">Export statement</a>' + script)
    if kind == "twins":      # F02: two forms whose buttons have the same role and name
        forms = "".join(f'{hit}<input type="hidden" name="word" value="{w}"><button type="submit">Send</button></form>'
                        for w in ("first", "second"))
        return page("Twins", forms)
    if kind == "popup":      # F04: a tab of another origin, opened by the page itself
        script = (f"<script>document.getElementById('open').addEventListener('click', () => "
                  f"window.open('http://localhost:{port}/fx/partner', '_blank'));</script>")
        return page("Partner", '<button type="button" id="open">Open partner</button>' + script)
    if kind == "partner":
        return page("Partner desk", hit.replace("/fx/hit/partner", "/fx/hit/popup") +
                    '<label for="word">Word</label><input id="word" name="word" type="text"><button type="submit">Send word</button></form>')
    if kind == "table":      # F10: data-table cells and rows must not take the place of the controls after them
        rows = "".join(f"<tr><td>2026-03-{1 + i % 28:02d}</td><td>Card payment {i}</td><td>-{100 + i}.50</td>"
                       f'<td><a href="/fx/table?receipt={i}">Receipt {i}</a></td></tr>' for i in range(1, 61))
        return page("Operations", f'<table>{rows}</table><p><a href="/fx/table-done">Export statement</a></p>'
                    '<p><input aria-label="Go to page"></p>')
    if kind == "table-done":
        return page("Done", "<p>Done</p>")
    if kind == "dense":      # F10: more links in one screen than one observation lists
        links = "".join(f'<a href="/fx/dense?n={n}" style="font-size:6px;margin:1px">Item {n}</a>' for n in range(1, 301))
        return page("Dense", f'<div style="display:flex;flex-wrap:wrap;width:1000px">{links}</div>')
    return None


def orders(query: str) -> bytes:
    form = ('<form method="get" action="/orders"><label for="q">Order number</label>'
            f'<input id="q" name="q" type="text" value="{escape(query)}">'
            '<button type="submit">Search</button></form>')
    result = ""
    if query:
        found = [oid for oid in sorted(ORDERS) if query in oid]
        if found:
            items = "".join(f'<li><a href="/orders/{oid}">Заказ №{oid}</a> — {escape(ORDERS[oid]["status"])}</li>'
                            for oid in found)
            result = f"<h2>Results</h2><ul>{items}</ul>"
        else:
            result = "<h2>Results</h2><p>No orders found.</p>"
    return page("Orders", form + result)


def order(oid: str) -> bytes | None:
    if oid not in ORDERS:
        return None
    info = ORDERS[oid]
    with LOCK:
        notes = list(NOTES.get(oid, []))
    shown = "".join(f"<li>{escape(n)}</li>" for n in notes) or "<li>No notes yet.</li>"
    body = (f"<p>Customer: {escape(info['customer'])}. Status: {escape(info['status'])}.</p>"
            f"<h2>Notes</h2><ul>{shown}</ul>"
            f'<p><a href="/orders/{oid}/tracking" target="_blank">Open tracking</a></p>'
            f'<form method="post" action="/orders/{oid}/note"><label for="note">Note</label>'
            '<textarea id="note" name="note"></textarea>'
            '<label for="priority">Priority</label>'
            '<select id="priority" name="priority"><option>Normal</option><option>High</option>'
            '<option>Low</option></select>'
            '<label><input type="checkbox" name="notify"> Notify customer by email</label>'
            '<button type="submit">Save note</button></form>')
    if oid in LOST_RESPONSE:   # `formdata` fires whenever the form builds a body, form.submit() included: a form
        # sent twice carries two ids, one request sent twice carries one
        body += ("<script>document.querySelector('form').addEventListener('formdata', e => e.formData.set("
                 "'submission', Math.random().toString(36).slice(2, 10)));</script>")
    if oid in OLD_TOAST:
        body = f'<p role="status">Note saved: Перезвонить завтра</p>' + body
    if oid in AUTOSAVE:   # a script, not a form: nothing in the DOM says the field writes to the server
        body += ("<script>document.getElementById('note').addEventListener('change', e => fetch("
                 f"'/orders/{oid}/autosave', {{method: 'POST', headers: {{'Content-Type': 'application/x-www-form-urlencoded'}},"
                 " body: 'note=' + encodeURIComponent(e.target.value)}));</script>")
    return page(f"Заказ №{oid}", body)


def wizard(oid: str, step: str) -> bytes | None:
    """A form split over three pages. A step needs the one before it; there is no link that skips ahead."""
    if oid not in ORDERS or step not in ("1", "2", "3"):
        return None
    with LOCK:
        draft = dict(DRAFTS.get(oid, {}))
    action = f"/orders/{oid}/wizard/{step}"
    if step == "1":
        form = (f'<label for="team">Team</label><input id="team" name="team" type="text" '
                f'value="{escape(draft.get("team", ""))}"><button type="submit">Next</button>')
    elif step == "2":
        form = ('<label for="note">Note</label><textarea id="note" name="note">'
                f'{escape(draft.get("note", ""))}</textarea><button type="submit">Next</button>')
    else:
        form = (f'<p>Team: {escape(draft.get("team", ""))}.</p><p>Note: {escape(draft.get("note", ""))}.</p>'
                '<button type="submit">Save note</button>')
    return page(f"New note for order {oid}, step {step} of 3", f'<form method="post" action="{action}">{form}</form>')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", location: str | None = None,
              headers: dict | None = None):
        # The state change is done once a response is ready: stop counting the request before the client can
        # see the answer, or a client that asks for evidence right after it would still find it pending.
        self._done()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if location:
            self.send_header("Location", location)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _record(self, method: str, path: str) -> None:
        self._counted = not path.startswith("/__")
        with LOCK:
            REQUESTS.append({"method": method, "path": path, "host": self.headers.get("Host"),
                             "claim": CLAIM.get("claim_id")})
            if self._counted:
                IN_FLIGHT[0] += 1

    def _done(self, *_) -> None:
        if getattr(self, "_counted", False):
            self._counted = False
            with LOCK:
                IN_FLIGHT[0] -= 1

    def _authorized(self) -> bool:
        given = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        with LOCK:
            expected = CLAIM.get("token_hash")
        return bool(expected and given) and hmac.compare_digest(hashlib.sha256(given.encode()).hexdigest(), expected)

    def _json(self, code: int, value) -> None:
        self._send(code, json.dumps(value, ensure_ascii=False).encode(), "application/json")

    def do_GET(self):
        parts = urlsplit(self.path)
        self._record("GET", parts.path)
        try:
            self._get(parts)
        finally:
            self._done(parts.path)

    def _get(self, parts):
        if parts.path == "/__evidence":
            if not self._authorized():
                return self._json(401, {"error": "not_authorized"})
            with LOCK:
                claim = CLAIM.get("claim_id")
                data = {"claim_id": claim, "attempt_id": CLAIM.get("attempt_id"),
                        "requests": [{"method": r["method"], "path": r["path"]} for r in REQUESTS
                                     if r.get("claim") == claim and not r["path"].startswith("/__")],
                        "notes_added": {oid: list(notes[CLAIM["notes_at"].get(oid, 0):])
                                        for oid, notes in NOTES.items() if len(notes) > CLAIM["notes_at"].get(oid, 0)},
                        "pending": IN_FLIGHT[0]}
            return self._json(200, data)
        if parts.path == "/__state":
            with LOCK:
                data = json.dumps({"notes": NOTES, "meta": META, "requests": REQUESTS}, ensure_ascii=False).encode()
            return self._send(200, data, "application/json")
        if parts.path == "/":
            return self._send(200, dashboard(self.server.server_port))
        if parts.path == "/leave":  # a same-origin link that the server turns into another origin
            return self._send(302, b"", location=f"http://localhost:{self.server.server_port}/")
        if parts.path == "/documents/fixture-login":
            # Test-only session; the browser opens this before ReflexMesh attaches.
            return self._send(303, b"", location="/documents", headers={
                "Set-Cookie": "fixture_session=test-account-125; Path=/documents; HttpOnly; SameSite=Strict"})
        if parts.path in ("/documents", "/documents/export/statement"):
            cookie = self.headers.get("Cookie", "")
            if "fixture_session=test-account-125" not in cookie.split("; "):
                return self._send(403, page("Вход необходим", "<p>Test session missing</p>"))
            if parts.path == "/documents/export/statement":
                return self._send(200, statement_pdf(), "application/pdf",
                                  headers={"Content-Disposition": 'attachment; filename="fixture-statement.pdf"'})
            return self._send(200, page("Тестовый личный кабинет",
                '<p>Тестовый аккаунт 125</p><a href="/documents/export/statement">Скачать выписку ИЛС</a>'))
        if parts.path == "/catalog":
            return self._send(200, catalog())
        if parts.path == "/tall":
            return self._send(200, tall())
        if parts.path == "/partner":   # a form that sends to another origin (localhost, not 127.0.0.1)
            return self._send(200, page("Partner", f'<form method="post" action="http://localhost:{self.server.server_port}/orders/125/note">'
                                        '<button type="submit">Send to partner</button></form>'
                                        '<form method="get" action="/orders"><button type="submit">Back to orders</button></form>'))
        if parts.path == "/long-fields":
            return self._send(200, long_fields())
        if parts.path.startswith("/f11/inner/"):
            kind = parts.path.rsplit("/", 1)[1]
            return self._send(200, f"<!doctype html><html><head><title>Inner {escape(kind)}</title></head><body>{f11_form(kind)}</body></html>".encode())
        if parts.path.startswith("/f11/"):
            body = f11(parts.path.split("/")[2], self.server.server_port, parse_qs(parts.query).get("port", [""])[0])
            if body is not None:
                return self._send(200, body)
        if parts.path == "/fx/export":
            body = statement_pdf()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="rotating.pdf"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parts.path.startswith("/fx/"):
            body = fx(parts.path.split("/")[2], self.server.server_port)
            if body is not None:
                return self._send(200, body)
        if parts.path == "/orders":
            return self._send(200, orders(parse_qs(parts.query).get("q", [""])[0].strip()))
        if parts.path.startswith("/orders/"):
            pieces = parts.path.split("/")
            if len(pieces) == 4 and pieces[3] == "tracking" and pieces[2] in ORDERS:
                return self._send(200, page("Tracking", f"<p>Parcel for order {pieces[2]} is on its way.</p>"))
            if len(pieces) == 5 and pieces[3] == "wizard":
                with LOCK:
                    draft = dict(DRAFTS.get(pieces[2], {}))
                needed = {"2": "team", "3": "note"}.get(pieces[4])
                if needed and needed not in draft:
                    return self._send(303, b"", location=f"/orders/{pieces[2]}/wizard/1")
                body = wizard(pieces[2], pieces[4])
                if body is not None:
                    return self._send(200, body)
            body = order(pieces[2])
            if body is not None and len(pieces) == 3:
                return self._send(200, body)
        self._send(404, page("Not found", "<p>No such page.</p>"))

    def do_POST(self):
        parts = urlsplit(self.path)
        self._record("POST", parts.path)
        try:
            self._post(parts)
        finally:
            self._done(parts.path)

    def _post(self, parts):
        pieces = parts.path.strip("/").split("/")
        length = min(int(self.headers.get("Content-Length") or 0), 65536)
        raw = self.rfile.read(length)
        if parts.path == "/__claim":
            try:
                attempt = str(json.loads(raw or b"{}").get("attempt_id") or "")
            except (ValueError, AttributeError):
                attempt = ""
            if not attempt:
                return self._json(400, {"error": "attempt_id_required"})
            token = secrets.token_urlsafe(32)
            with LOCK:
                if CLAIM:
                    return self._json(409, {"error": "claimed"})
                CLAIM.update(claim_id=uuid.uuid4().hex, attempt_id=attempt,
                             token_hash=hashlib.sha256(token.encode()).hexdigest(),
                             notes_at={oid: len(notes) for oid, notes in NOTES.items()})
                claim = CLAIM["claim_id"]
            return self._json(200, {"claim_id": claim, "attempt_id": attempt, "token": token})
        if parts.path == "/__release":
            if not self._authorized():
                return self._json(401, {"error": "not_authorized"})
            with LOCK:
                CLAIM.clear()
            return self._json(200, {"released": True})
        fields = parse_qs(raw.decode("utf-8", "replace"))
        if len(pieces) == 3 and pieces[:2] == ["f11", "hit"]:
            word = fields.get("word", [""])[0]
            with LOCK:
                F11_HITS.append({"kind": pieces[2], "word": word})
            return self._send(200, f"<!doctype html><html><body><p>Got {escape(word)}</p></body></html>".encode())
        if len(pieces) == 3 and pieces[:2] == ["fx", "hit"]:
            with LOCK:
                FX_HITS.append({"kind": pieces[2], "word": fields.get("word", [""])[0], "host": self.headers.get("Host")})
            return self._send(200, page("Received", "<p>Received.</p>"))
        if len(pieces) == 3 and pieces[0] == "orders" and pieces[2] == "autosave" and pieces[1] in AUTOSAVE:
            with LOCK:
                AUTOSAVED.setdefault(pieces[1], []).append(fields.get("note", [""])[0])
            return self._send(204, b"")
        if len(pieces) == 3 and pieces[0] == "orders" and pieces[2] == "note" and pieces[1] in ORDERS:
            note = fields.get("note", [""])[0].strip()
            if note and pieces[1] not in OLD_TOAST:   # 303 answers as if saved and keeps nothing
                with LOCK:
                    NOTES.setdefault(pieces[1], []).append(note)
                    META[pieces[1]] = {"priority": fields.get("priority", [""])[0],
                                       "notify": "notify" in fields}
            if pieces[1] in LOST_RESPONSE:
                with LOCK:
                    SUBMISSIONS.setdefault(pieces[1], []).append(fields.get("submission", [""])[0])
                self.close_connection = True   # the write happened; the client never hears of it
                return None
            return self._send(303, b"", location=f"/orders/{pieces[1]}")
        if len(pieces) == 4 and pieces[0] == "orders" and pieces[2] == "wizard" and pieces[1] in ORDERS:
            oid, step = pieces[1], pieces[3]
            location = f"/orders/{oid}/wizard/{int(step) + 1}" if step in ("1", "2") else f"/orders/{oid}/wizard/1"
            with LOCK:   # _send takes this lock too: answer only after leaving it
                draft = DRAFTS.setdefault(oid, {})
                if step == "1":
                    draft["team"] = fields.get("team", [""])[0].strip()
                elif step == "2":
                    draft["note"] = fields.get("note", [""])[0].strip()
                elif step == "3" and draft.get("note"):
                    NOTES.setdefault(oid, []).append(draft["note"])
                    META[oid] = {"priority": "Normal", "notify": False, "team": draft.get("team", "")}
                    DRAFTS.pop(oid)
                    location = f"/orders/{oid}"
            return self._send(303, b"", location=location)
        self._send(404, page("Not found", "<p>No such page.</p>"))


def serve(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
