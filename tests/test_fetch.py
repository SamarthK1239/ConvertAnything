import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import new_job

from convertanything import fetch
from convertanything.config import ConversionError
from convertanything.converters.base import Options
from convertanything.converters.html import prepare


@pytest.fixture
def webpage(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/private")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if self.path == "/compressed":
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(b"<h1>Static page</h1><p>Fetched sentinel.</p>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()

    def connect(connection):
        connection.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        connection.sock.settimeout(connection.timeout)
        connection.sock.connect(server.server_address)

    def resolve(host, port, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                ("127.0.0.1" if host == "127.0.0.1" else "93.184.215.14", port),
            )
        ]

    monkeypatch.setattr(fetch.PinnedConnection, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    try:
        yield "http://example.test"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_static_page_and_redirect_boundary(settings, webpage):
    _, ctx = new_job(settings, "html-epub")
    fetcher = fetch.Fetcher(ctx)
    content, content_type, url = fetcher.get(webpage, 1000)
    assert b"Fetched sentinel" in content and content_type == "text/html"
    assert url == webpage
    with pytest.raises(ConversionError, match="public"):
        fetcher.get(webpage + "/redirect", 1000)


def test_fetch_limits_and_compression(settings, webpage):
    _, ctx = new_job(settings, "html-epub")
    with pytest.raises(ConversionError, match="download limit"):
        fetch.Fetcher(ctx).get(webpage, 5)
    with pytest.raises(ConversionError, match="Compressed"):
        fetch.Fetcher(ctx).get(webpage + "/compressed", 1000)
    fetcher = fetch.Fetcher(ctx)
    fetcher.started -= settings.fetch_seconds + 1
    with pytest.raises(ConversionError, match="time limit"):
        fetcher.get(webpage, 1000)


def test_url_html_preparation(settings, webpage):
    _, ctx = new_job(settings, "html-epub")
    path = prepare(ctx.root / "source", Options(url=webpage), ctx)
    assert "Fetched sentinel" in path.read_text()
    assert webpage in path.read_text()


def test_pinned_connection_does_not_resolve_again(monkeypatch):
    calls = []
    sentinel = object()

    def connect(address, timeout):
        calls.append((address, timeout))
        return sentinel

    monkeypatch.setattr(socket, "create_connection", connect)
    connection = fetch.PinnedConnection("example.test", 80, "93.184.215.14", False, 10)
    connection.connect()
    assert connection.sock is sentinel
    assert calls == [(("93.184.215.14", 80), 10)]
