"""Shared test setup: no test may reach the network.

The live transcriber runs on this same PC at 127.0.0.1:3000 (Ollama on 11434, whisper-server on 8080). A test that
forgets a mock used to talk to them for real: fetch_places.main() once asked the live server to place every call on
the map again (a day of CPU next to the radio). So for the whole run:

- socket.socket.connect / connect_ex / sendto, socket.create_connection, socket.getaddrinfo (for anything but
  loopback names) and urllib.request.urlopen raise NetworkBlocked, naming the host and port;
- NetworkBlocked is not an OSError, so code that reads a refused connection as "not running" can't swallow it;
  and an attempt that still gets swallowed somewhere (a background thread, a broad except) fails the test at
  teardown anyway.

A test that starts its own local stand-in server (http.server on port 0) carries @pytest.mark.allow_local_server.
That lets it connect to loopback ports a socket of this test process is listening on, and nothing else: never the
live system's ports, even if this process somehow listened on one. The socket pair asyncio builds for itself on
Windows (a loopback connect inside socket.socketpair) is internal plumbing and always allowed.
"""

import ipaddress
import socket
import threading
import urllib.parse
import urllib.request

import pytest

# The live system's own services on this PC (transcriber, its public port, whisper-server, the shared map, Ollama):
# out of reach for every test, opt-out or not.
LIVE_PORTS = frozenset({3000, 3001, 8080, 8443, 11434})


class NetworkBlocked(RuntimeError):
    """A test tried to reach the network. Deliberately not an OSError (see the module docstring)."""


_REAL = {
    "connect": socket.socket.connect,
    "connect_ex": socket.socket.connect_ex,
    "sendto": socket.socket.sendto,
    "listen": socket.socket.listen,
    "create_connection": socket.create_connection,
    "getaddrinfo": socket.getaddrinfo,
    "socketpair": socket.socketpair,
    "urlopen": urllib.request.urlopen,
}


class _Guard:
    def __init__(self):
        self.local = threading.local()   # .in_socketpair while socket.socketpair() runs on this thread
        self.own_ports = set()           # loopback ports a socket of this process listens on
        self.blocked = []                # what was refused during the current test
        self.item = None                 # the running test, for its allow_local_server marker

    def allows_local_server(self) -> bool:
        return self.item is not None and self.item.get_closest_marker("allow_local_server") is not None

    def check(self, host, port, how: str):
        if getattr(self.local, "in_socketpair", False):
            return
        if (port is not None and port not in LIVE_PORTS and port in self.own_ports and _is_loopback(host)
                and self.allows_local_server()):
            return
        where = f"{host}:{port}" if port is not None else f"{host}"
        message = (f"test tried to reach the network: {how} {where}. Tests must not touch the live transcriber "
                   f"(127.0.0.1:3000), Ollama, whisper-server or the internet; mock the call. A test with its own "
                   f"stand-in server on port 0 can use @pytest.mark.allow_local_server.")
        self.blocked.append(f"{how} {where} (thread {threading.current_thread().name})")
        raise NetworkBlocked(message)


GUARD = _Guard()


def _is_loopback(host) -> bool:
    if not isinstance(host, str):
        return False
    if host.lower() in ("localhost", "localhost."):
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _split(address):
    if isinstance(address, tuple) and len(address) >= 2:
        return address[0], address[1]
    return address, None


def _connect(self, address):
    GUARD.check(*_split(address), "socket connect to")
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    GUARD.check(*_split(address), "socket connect_ex to")
    return _REAL["connect_ex"](self, address)


def _sendto(self, data, *args):
    GUARD.check(*_split(args[-1] if args else None), "socket sendto")
    return _REAL["sendto"](self, data, *args)


def _listen(self, *args):
    result = _REAL["listen"](self, *args)
    if not getattr(GUARD.local, "in_socketpair", False):
        try:
            host, port = _split(self.getsockname())
        except OSError:
            return result
        if _is_loopback(host) and isinstance(port, int):
            GUARD.own_ports.add(port)
    return result


def _create_connection(address, *args, **kwargs):
    GUARD.check(*_split(address), "socket.create_connection to")
    return _REAL["create_connection"](address, *args, **kwargs)


def _getaddrinfo(host, port, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name and not _is_loopback(name):
        GUARD.check(name, port, "name lookup (getaddrinfo) of")
    return _REAL["getaddrinfo"](host, port, *args, **kwargs)


def _socketpair(*args, **kwargs):
    GUARD.local.in_socketpair = True
    try:
        return _REAL["socketpair"](*args, **kwargs)
    finally:
        GUARD.local.in_socketpair = False


def _urlopen(url, *args, **kwargs):
    full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    parts = urllib.parse.urlsplit(full)
    if parts.scheme not in ("file", "data"):
        port = parts.port or {"http": 80, "https": 443, "ftp": 21}.get(parts.scheme)
        GUARD.check(parts.hostname or full, port, "urllib.request.urlopen of")
    return _REAL["urlopen"](url, *args, **kwargs)


def _install():
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.socket.sendto = _sendto
    socket.socket.listen = _listen
    socket.create_connection = _create_connection
    socket.getaddrinfo = _getaddrinfo
    socket.socketpair = _socketpair
    urllib.request.urlopen = _urlopen


def _uninstall():
    socket.socket.connect = _REAL["connect"]
    socket.socket.connect_ex = _REAL["connect_ex"]
    socket.socket.sendto = _REAL["sendto"]
    socket.socket.listen = _REAL["listen"]
    socket.create_connection = _REAL["create_connection"]
    socket.getaddrinfo = _REAL["getaddrinfo"]
    socket.socketpair = _REAL["socketpair"]
    urllib.request.urlopen = _REAL["urlopen"]


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "allow_local_server: the test runs its own stand-in server on a loopback port it opened itself "
                   "(port 0); connections to that port are allowed, the live system's ports never")
    # Installed for the whole run, not per test, so background threads a test leaves behind stay blocked too.
    _install()


def pytest_unconfigure(config):
    _uninstall()


@pytest.fixture(autouse=True)
def network_guard(request):
    """Blocks the network for every test (see the module docstring). A test that requests it by name can look at
    .blocked, and must empty it if it provoked a block on purpose."""
    GUARD.item = request.node
    GUARD.blocked.clear()
    GUARD.own_ports.clear()   # a stand-in server is started by the test (or its fixtures) after this
    yield GUARD
    GUARD.item = None
    if GUARD.blocked:
        found = "; ".join(GUARD.blocked)
        GUARD.blocked.clear()
        pytest.fail(f"the test tried to reach the network (blocked): {found}", pytrace=False)


@pytest.fixture(autouse=True)
def no_live_monitor(monkeypatch):
    from sdrtrunk_transcriber.workload import Workload
    monkeypatch.setattr(Workload, "start", lambda self: None)
