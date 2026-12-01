"""A threaded stdlib HTTP server for the bundled sites, bound to 127.0.0.1 only."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from errand.sites.pages import Request, Response, Session, route

_COOKIE = "errand_sid"


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_HEAD(self) -> None:
        self._handle("GET", body=False)

    def _handle(self, method: str, body: bool = True) -> None:
        parts = urlsplit(self.path)
        form: dict[str, str] = {}
        if method == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = dict(parse_qsl(raw, keep_blank_values=True))
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        sid = cookie[_COOKIE].value if _COOKIE in cookie else ""
        new_sid = ""
        with self.server.lock:
            session = self.server.sessions.get(sid)
            if session is None:
                new_sid = secrets.token_hex(8)
                session = self.server.sessions.setdefault(new_sid, Session())
            request = Request(
                method=method,
                path=parts.path,
                query=dict(parse_qsl(parts.query, keep_blank_values=True)),
                form=form,
                session=session,
            )
            response = route(request)
        self._send(response, new_sid, body)

    def _send(self, response: Response, new_sid: str, body: bool) -> None:
        payload = response.body.encode()
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if new_sid:
            self.send_header("Set-Cookie", f"{_COOKIE}={new_sid}; Path=/; HttpOnly; SameSite=Lax")
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return  # keep test and eval output clean


@contextmanager
def serve_sites(port: int = 0) -> Iterator[str]:
    """Serve the sites on 127.0.0.1 in a background thread and yield the base URL."""
    server = _Server(port)
    thread = threading.Thread(target=server.serve_forever, name="errand-sites", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def serve_forever(port: int) -> None:
    server = _Server(port)
    print(f"Serving the practice sites at http://127.0.0.1:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
