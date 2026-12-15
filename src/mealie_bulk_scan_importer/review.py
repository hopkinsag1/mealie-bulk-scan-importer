"""The review page: a small web server on this computer only, so recipes can be checked next to their scans.

Everything the page shows is read from, and saved to, the files described in store.py.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import store
from .store import UserError

MAX_BODY = 1024 * 1024
PAGE_FILE = "review_page.html"


# ---------------------------------------------------------------- what the page shows

def _files(run: store.Run, names: list[str], known: set[str]) -> list[dict]:
    return [{"name": n, "pdf": n.lower().endswith(".pdf"), "page": run.page_path(n).exists()}
            for n in names if n in known]


def build_data(run: store.Run) -> dict:
    scans, others = [], []
    names = [p.name for p in run.scans()]
    known = set(names)
    uploaded = store.uploaded_recipes(run)
    for name in names:
        try:
            reading = run.reading(name)
            entries = run.review(name) if reading else []
        except UserError as exc:
            others.append({"name": name, "reason": f"Could not be opened: {exc}", "files": _files(run, [name], known)})
            continue
        if reading is None:
            others.append({"name": name, "reason": "Not read yet. Run extract first.", "files": []})
            continue
        if reading.get("page_type") == "merged":
            continue
        files = _files(run, reading.get("files") or [name], known)
        kind = reading.get("page_type")
        if "error" in reading:
            others.append({"name": name, "reason": f"Error while reading: {reading['error']}", "files": files})
        elif kind == "not_recipe":
            note = reading.get("page_note") or ""
            others.append({"name": name, "reason": "Not a recipe. " + note, "files": files})
        elif kind == "unreadable":
            note = reading.get("page_note") or ""
            others.append({"name": name, "reason": "Could not be read. " + note, "files": files})
        elif not entries:
            others.append({"name": name, "reason": "No recipe was found on this scan.", "files": files})
        else:
            scans.append({
                "name": name, "files": files, "page_note": reading.get("page_note") or "",
                "recipes": [{"idx": i, "status": e["status"], "edited": e["edited"], "recipe": e["recipe"],
                             "flagged": store.flagged(e["recipe"]), "uploaded": (name, i) in uploaded}
                            for i, e in enumerate(entries)]})
    return {"tag": run.tag, "cookbook": run.cookbook, "scans": scans, "others": others}


def _json_for_page(data) -> str:
    """JSON that is safe inside a script tag: no character in it can end the tag or start a comment."""
    text = json.dumps(data, ensure_ascii=False)
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"),
                          ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(char, escaped)
    return text


def render_page(run: store.Run, nonce: str) -> bytes:
    template = resources.files(__package__).joinpath(PAGE_FILE).read_text(encoding="utf-8")
    # The data goes in last, so nothing in a recipe can be mistaken for a placeholder.
    html = template.replace("__NONCE__", nonce).replace("__DATA__", _json_for_page(build_data(run)))
    return html.encode("utf-8")


def approve_all(run: store.Run) -> list[dict]:
    """Approve recipes that are still pending and have no flags. Return what was approved."""
    approved = []
    for scan in run.scans():
        try:
            entries = run.review(scan.name)
            for idx, entry in enumerate(entries):
                if entry["status"] == store.PENDING and not store.flagged(entry["recipe"]):
                    run.save_review(scan.name, idx, status=store.APPROVED)
                    approved.append({"scan": scan.name, "idx": idx})
        except UserError:
            continue
    return approved


# ---------------------------------------------------------------- the server

class _Handler(BaseHTTPRequestHandler):
    server_version = "RecipeReview"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002
        pass

    # ---- sending
    def _send(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", *,
              nonce: str = "", cookie: str = "", location: str = "") -> None:
        scripts = f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; " if nonce else ""
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy",
                         f"default-src 'none'; {scripts}img-src 'self'; connect-src 'self'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _fail(self, status: int, message: str) -> None:
        self._json(status, {"error": message})
        self._read_off()

    def _read_off(self) -> None:
        """Take in what the browser is still sending. Closing with data unread can lose the answer."""
        left, stop = 2 * MAX_BODY, time.monotonic() + 2
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1)
            while left > 0 and time.monotonic() < stop:
                data = self.connection.recv(65536)
                if not data:
                    break
                left -= len(data)
        except OSError:
            pass

    # ---- checks
    def _token_ok(self, query_token: str | None) -> bool:
        server = self.server
        offered = [query_token or ""]
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == server.cookie_name:
                offered.append(value)
        return any(hmac.compare_digest(o.encode("utf-8"), server.token.encode("utf-8")) for o in offered if o)

    def _gate(self, query_token: str | None, *, post: bool) -> bool:
        host = self.headers.get("Host", "")
        if host not in self.server.hosts:
            self._fail(403, "Wrong address. Use the link printed in the terminal.")
            return False
        if not self._token_ok(query_token):
            self._fail(403, "Not allowed. Use the link printed in the terminal.")
            return False
        if post:
            if self.headers.get("Origin") != f"http://{host}":
                self._fail(403, "Request from another site refused.")
                return False
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._fail(415, "Send JSON.")
                return False
        return True

    def _read_body(self):
        raw = self.headers.get("Content-Length")
        if raw is None:
            self._fail(411, "Content-Length is needed.")
            return None
        if not raw.isascii() or not raw.isdecimal():
            self._fail(400, "Content-Length is not valid.")
            return None
        size = int(raw)
        if size > MAX_BODY:
            self._fail(413, "That is too much data.")
            return None
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._fail(400, "That is not valid JSON.")
            return None
        if not isinstance(body, dict):
            self._fail(400, "Expected a JSON object.")
            return None
        return body

    # ---- routes
    def do_GET(self):  # noqa: N802
        parts = urlsplit(self.path)
        query = parse_qs(parts.query).get("t", [None])[0]
        if not self._gate(query, post=False):
            return
        run = self.server.run
        route = parts.path
        if route == "/":
            if query:
                # Move the token out of the address bar and into a cookie.
                cookie = f"{self.server.cookie_name}={self.server.token}; Path=/; HttpOnly; SameSite=Strict"
                self._send(303, cookie=cookie, location="/")
                return
            nonce = secrets.token_urlsafe(16)
            self._send(200, render_page(run, nonce), "text/html; charset=utf-8", nonce=nonce)
        elif route == "/data":
            self._json(200, build_data(run))
        elif route == "/ping":
            self._json(200, {"ok": True})
        elif route.startswith("/page/"):
            name = unquote(route[len("/page/"):])
            if name not in {p.name for p in run.scans()}:
                self._fail(404, "Not found.")
                return
            try:
                data = run.page_path(name).read_bytes()
            except OSError:
                self._fail(404, "Not found.")
                return
            self._send(200, data, "image/jpeg")
        else:
            self._fail(404, "Not found.")

    def do_POST(self):  # noqa: N802
        route = urlsplit(self.path).path
        if not self._gate(None, post=True):
            return
        if route not in ("/save", "/approve-all"):
            self._fail(404, "Not found.")
            return
        body = self._read_body()
        if body is None:
            return
        run = self.server.run
        try:
            if route == "/approve-all":
                with self.server.approve_lock:
                    self._json(200, {"approved": approve_all(run)})
                return
            scan, idx, status, recipe = body.get("scan"), body.get("idx"), body.get("status"), body.get("recipe")
            if not isinstance(scan, str) or scan not in {p.name for p in run.scans()}:
                raise UserError("That scan is not in this folder.")
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise UserError("Which recipe?")
            if status is not None and not isinstance(status, str):
                raise UserError("Unknown status.")
            entry = run.save_review(scan, idx, status=status, recipe=recipe, reset=body.get("reset") is True)
            self._json(200, {"entry": entry})
        except UserError as exc:
            self._fail(400, str(exc))

    def _other(self):
        self._fail(404, "Not found.")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _other


class _Server(ThreadingHTTPServer):
    # On Windows this option lets a second program take over a port that is in use. Elsewhere it only
    # allows a quick restart.
    allow_reuse_address = os.name != "nt"


def make_server(run: store.Run, *, port: int = 0, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """A server that only this computer can reach. Returns it and the link to open."""
    try:
        server = _Server(("127.0.0.1", port), _Handler)
    except OSError as exc:
        raise UserError(f"Could not start the review page on port {port}: {exc}") from None
    real_port = server.server_address[1]
    server.run = run
    server.token = token or secrets.token_urlsafe(24)
    # Cookies are shared between ports on one host, so the port is part of the name.
    server.cookie_name = f"review_{real_port}"
    server.hosts = {f"127.0.0.1:{real_port}", f"localhost:{real_port}"}
    server.approve_lock = threading.Lock()
    return server, f"http://127.0.0.1:{real_port}/?t={quote(server.token, safe='')}"


def serve(run: store.Run, *, port: int = 0, open_browser: bool = True, say=print) -> None:
    server, url = make_server(run, port=port)
    say(f"Review page: {url}")
    say("Keep this window open while you review. Press Ctrl+C when you are done.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        say("")
        say("Review stopped. Your edits are saved. The next step is `upload`.")
    finally:
        server.server_close()
