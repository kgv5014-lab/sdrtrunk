"""The network guard in conftest.py: no test reaches the live transcriber (127.0.0.1:3000) or the internet."""

import http.server
import socket
import threading
import urllib.request

import pytest
import requests

from conftest import NetworkBlocked
from sdrtrunk_transcriber import fetch_places


def provoked(guard, expected: str):
    """The block was on purpose: check it was recorded, then forget it so the test doesn't fail at teardown."""
    assert guard.blocked and expected in guard.blocked[-1]
    guard.blocked.clear()


def test_socket_connect_to_the_live_transcriber_is_blocked(network_guard):
    with socket.socket() as s, pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000"):
        s.connect(("127.0.0.1", 3000))
    with socket.socket() as s, pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000"):
        s.connect_ex(("127.0.0.1", 3000))
    with pytest.raises(NetworkBlocked, match=r"localhost:11434"):
        socket.create_connection(("localhost", 11434), timeout=1)
    provoked(network_guard, "11434")


def test_urlopen_and_requests_are_blocked(network_guard):
    with pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000"):
        urllib.request.urlopen("http://127.0.0.1:3000/api/map/rebuild", data=b"", timeout=1)
    with pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000"):
        requests.get("http://127.0.0.1:3000/api/status", timeout=1)
    with pytest.raises(NetworkBlocked, match=r"example\.com"):
        socket.getaddrinfo("example.com", 443)
    provoked(network_guard, "example.com")


def test_the_map_rebuild_that_used_to_escape_is_not_swallowed(network_guard):
    # ask_map_rebuild treats an OSError as "the transcriber isn't running"; the guard's error isn't one.
    with pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000/api/map/rebuild|127\.0\.0\.1:3000"):
        fetch_places.ask_map_rebuild(None)
    provoked(network_guard, "127.0.0.1:3000")


def test_a_swallowed_attempt_is_still_recorded(network_guard):
    try:
        socket.create_connection(("127.0.0.1", 3000), timeout=1)
    except Exception:
        pass  # like a background thread with a broad except
    assert any("127.0.0.1:3000" in b for b in network_guard.blocked)  # teardown would fail the test on this
    network_guard.blocked.clear()


def stand_in_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_own_local_server_needs_the_marker(network_guard):
    server = stand_in_server()
    try:
        with pytest.raises(NetworkBlocked):
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    network_guard.blocked.clear()


@pytest.mark.allow_local_server
def test_marker_allows_only_the_tests_own_server(network_guard):
    server = stand_in_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=5) as reply:
            assert reply.read() == b"ok"
        with pytest.raises(NetworkBlocked, match=r"127\.0\.0\.1:3000"):
            urllib.request.urlopen("http://127.0.0.1:3000/", timeout=1)
        with socket.socket() as s, pytest.raises(NetworkBlocked, match=r"10\.0\.0\.1"):
            s.connect(("10.0.0.1", server.server_port))
    finally:
        server.shutdown()
        server.server_close()
    network_guard.blocked.clear()
