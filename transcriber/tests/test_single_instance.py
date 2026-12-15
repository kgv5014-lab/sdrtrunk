"""A second copy of the transcriber says it is already running and stops before it loads Whisper, opens the call
log or starts a worker (two copies on one call log did the work twice, 2026-12-15).

Only OS-chosen free loopback ports, held by the test; no model, no real call log; everything in tmp_path."""

import logging
import os
import socket
import subprocess
import sys

import pytest
import uvicorn

from sdrtrunk_transcriber import __main__ as entry
from sdrtrunk_transcriber import backends, server


def _held_port():
    """A loopback port this test listens on, as the running transcriber would."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock, sock.getsockname()[1]


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start(tmp_path, monkeypatch, port):
    data = tmp_path / "data"
    config = tmp_path / "config.toml"
    config.write_text(f'[server]\nhost = "127.0.0.1"\nport = {port}\ndata_dir = "{data.as_posix()}"\n\n'
                      f'[listen]\nenabled = false\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["sdrtrunk_transcriber", "--config", str(config)])
    monkeypatch.setattr(entry, "log_to_file", lambda: None)       # transcriber.log is the program folder's
    monkeypatch.setattr(entry, "add_nvidia_dll_dirs", lambda: None)
    return data


def test_second_copy_says_so_and_stops_before_anything_heavy(tmp_path, monkeypatch, caplog):
    holder, port = _held_port()
    data = _start(tmp_path, monkeypatch, port)

    def must_not_run(*args, **kwargs):
        raise AssertionError("loaded while another copy is running")

    monkeypatch.setattr(server, "create_app", must_not_run)
    monkeypatch.setattr(backends, "create_backend", must_not_run)
    monkeypatch.setattr(uvicorn.Server, "run", must_not_run)
    try:
        with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as stopped:
            entry.main()
    finally:
        holder.close()

    assert stopped.value.code == entry.ALREADY_RUNNING_EXIT != 0
    assert f"The transcriber is already running (port {port}). This window can be closed." in caplog.text
    assert not (data / "calls.db").exists()
    assert not data.exists()


def test_a_copy_still_starting_counts_as_running():
    """The first copy holds the port from its first second (bound, not yet listening while Whisper loads), so a
    second one started meanwhile is turned away too."""
    first = entry.claim_port("127.0.0.1", 0)
    try:
        port = first[0].getsockname()[1]
        assert entry.claim_port("127.0.0.1", port) is None
    finally:
        for sock in first:
            sock.close()
    again = entry.claim_port("127.0.0.1", port)      # let go: free again
    assert again is not None
    for sock in again:
        sock.close()


def test_a_copy_still_starting_can_be_found_by_the_watchdog():
    """A copy that hangs while loading Whisper still holds the port; it listens from the start, so netstat lists
    it as LISTENING under its own process id and the watchdog's port-holder lookup can stop it."""
    claimed = entry.claim_port("127.0.0.1", 0)
    try:
        port = claimed[0].getsockname()[1]
        assert all(sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) for sock in claimed)
        if sys.platform == "win32":
            from sdrtrunk_transcriber.watchdog import NO_WINDOW, listening_pids
            netstat = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                     creationflags=NO_WINDOW, timeout=60).stdout
            assert os.getpid() in listening_pids(netstat, port)
    finally:
        for sock in claimed:
            sock.close()


def test_other_port_trouble_is_not_taken_for_a_running_copy(monkeypatch):
    def refused(self, address):
        raise PermissionError(13, "access denied")

    monkeypatch.setattr(socket.socket, "bind", refused)
    with pytest.raises(OSError):
        entry.claim_port("127.0.0.1", 0)


@pytest.mark.allow_local_server
def test_normal_start_serves_on_the_port_it_claimed(tmp_path, monkeypatch, caplog):
    port = _free_port()
    _start(tmp_path, monkeypatch, port)
    made, seen = [], {}

    async def app(scope, receive, send):              # a stand-in for the real app: no Whisper, no call log
        if scope["type"] == "lifespan":
            while (message := await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})

    def create_app(config):
        made.append(config)
        return app

    class OneLook(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            seen["ports"] = [s.getsockname()[1] for s in sockets]
            probe = socket.create_connection(("127.0.0.1", port), timeout=5)   # listening for real
            probe.close()
            self.should_exit = True

    monkeypatch.setattr(server, "create_app", create_app)
    monkeypatch.setattr(uvicorn, "Server", OneLook)
    with caplog.at_level(logging.INFO):
        entry.main()                                   # no SystemExit: a normal start and stop

    assert len(made) == 1 and made[0].server.port == port
    assert seen["ports"] == [port]
    assert "already running" not in caplog.text
