"""Calls lost between SDRTrunk and the transcriber (T19): SDRTrunk's uploader kept idle connections 30 s, uvicorn
closed them after 5 s, and a call sent just as one closed was lost. Now the web server keeps connections longer than
the uploader does, and SDRTrunk sends a call once more when a connection drops before any answer; a call that did
arrive the first time is then not logged twice.

Invented calls, a fake Whisper backend, everything in tmp_path; no network."""

import logging
import socket
import sys

import pytest
import uvicorn
from fastapi.testclient import TestClient

from sdrtrunk_transcriber import __main__ as entry
from sdrtrunk_transcriber import server
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.server import SUCCESS_REPLY, create_app
from test_service import BOUNDARY, CALL, FakeBackend, make_mp3, post, sdrtrunk_body

# Java's HttpClient (SDRTrunk's uploader) closes a connection idle this long (jdk.httpclient.keepalive.timeout).
JAVA_CLIENT_IDLE_SECONDS = 30


@pytest.fixture
def make_client(tmp_path):
    def factory(**client_options):
        config = Config()
        config.base_dir = tmp_path
        config.map.online_lookup = False
        app = create_app(config, backend_factory=lambda _config: FakeBackend())
        return TestClient(app, **client_options)
    return factory


def _calls(client):
    assert client.app.state.worker.wait_idle()
    return client.get("/api/calls").json()


def post_again(client, body: bytes):
    """SDRTrunk's second try (UploadRetry.java): the same upload, marked as a retry."""
    return client.post("/api/call-upload", content=body, headers={
        "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
        "User-Agent": "sdrtrunk",
        "X-Upload-Retry": "1",
    })


def test_a_call_sent_again_is_logged_once(make_client, caplog):
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    client = make_client()
    with client, caplog.at_level(logging.INFO):
        first = post(client, body)
        again = post_again(client, body)
        calls = _calls(client)

    assert first.status_code == again.status_code == 200
    assert SUCCESS_REPLY in first.text and SUCCESS_REPLY in again.text   # SDRTrunk counts the retry as sent
    assert len(calls) == 1
    assert f"Call {calls[0]['id']} came again from SDRTrunk (TG 1203); kept the first copy" in caplog.text


def test_a_retry_whose_first_try_never_arrived_is_logged(make_client):
    client = make_client()
    with client:
        response = post_again(client, sdrtrunk_body(CALL, make_mp3(1.0)))
        calls = _calls(client)

    assert response.status_code == 200 and SUCCESS_REPLY in response.text
    assert len(calls) == 1


def test_only_a_marked_retry_is_checked(make_client):
    """A first try is always logged, even one that looks like an earlier call."""
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    client = make_client()
    with client:
        post(client, body)
        post(client, body)
        calls = _calls(client)

    assert len(calls) == 2


def test_retries_of_other_calls_are_all_logged(make_client):
    audio = make_mp3(1.0)
    client = make_client()
    with client:
        post(client, sdrtrunk_body(CALL, audio))
        post_again(client, sdrtrunk_body(CALL, make_mp3(1.5)))                              # other audio
        post_again(client, sdrtrunk_body({**CALL, "dateTime": "1792656900"}, audio))       # other time
        post_again(client, sdrtrunk_body({**CALL, "talkgroup": "1204"}, audio))            # other talkgroup
        post_again(client, sdrtrunk_body({**CALL, "source": "4521005"}, audio))            # other radio
        post_again(client, sdrtrunk_body(CALL, audio, audio_name="20261022_081500.mp3"))   # other recording
        calls = _calls(client)

    assert len(calls) == 6


def test_a_copy_that_was_not_stored_can_be_sent_again(make_client, monkeypatch):
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    client = make_client(raise_server_exceptions=False)
    with client:
        db = client.app.state.db
        real_insert = db.insert_call
        failures = []

        def insert_once_fails(call):
            if not failures:
                failures.append(call)
                raise RuntimeError("database is locked")
            return real_insert(call)

        monkeypatch.setattr(db, "insert_call", insert_once_fails)
        first = post(client, body)
        again = post_again(client, body)
        calls = _calls(client)

    assert first.status_code == 500
    assert again.status_code == 200 and SUCCESS_REPLY in again.text
    assert len(calls) == 1


def test_calls_older_than_ten_minutes_are_forgotten(make_client):
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    client = make_client()
    with client:
        post(client, body)
        seen = client.app.state.recent_uploads
        assert len(seen) == 1
        for fingerprint, (noted, call_id, retry) in list(seen.items()):
            seen[fingerprint] = (noted - 601, call_id, retry)           # as if it came 10 minutes ago
        post(client, sdrtrunk_body({**CALL, "dateTime": "1792656900"}, make_mp3(1.0)))
        assert len(seen) == 1                                  # the old one dropped, only the new one kept
        post_again(client, body)                               # no longer known: logged
        calls = _calls(client)

    assert len(calls) == 3


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.mark.allow_local_server
def test_web_server_outlasts_the_uploaders_idle_connections_and_has_no_access_log(tmp_path, monkeypatch):
    port = _free_port()
    config = tmp_path / "config.toml"
    config.write_text(f'[server]\nhost = "127.0.0.1"\nport = {port}\ndata_dir = "{(tmp_path / "data").as_posix()}"'
                      f'\n\n[listen]\nenabled = false\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["sdrtrunk_transcriber", "--config", str(config)])
    monkeypatch.setattr(entry, "log_to_file", lambda: None)
    monkeypatch.setattr(entry, "add_nvidia_dll_dirs", lambda: None)
    seen = {}

    async def app(scope, receive, send):              # a stand-in for the real app: no Whisper, no call log
        if scope["type"] == "lifespan":
            while (await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})

    class OneLook(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            seen["config"] = self.config
            self.should_exit = True

    monkeypatch.setattr(server, "create_app", lambda _config: app)
    monkeypatch.setattr(uvicorn, "Server", OneLook)
    entry.main()

    assert seen["config"].timeout_keep_alive == entry.KEEP_ALIVE_SECONDS > JAVA_CLIENT_IDLE_SECONDS
    assert seen["config"].access_log is False


def test_old_client_retry_before_original(make_client):
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    with make_client() as client:
        post_again(client, body)
        post(client, body)
        assert len(_calls(client)) == 1


@pytest.mark.parametrize("retry_first", [False, True])
def test_upload_id_survives_restart(make_client, retry_first, tmp_path):
    from uuid import uuid4
    body = sdrtrunk_body(CALL, make_mp3(1.0))
    upload_id = str(uuid4())

    def send(client, key, retry):
        headers = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}", "X-Upload-Id": key}
        if retry:
            headers["X-Upload-Retry"] = "1"
        assert client.post("/api/call-upload", content=body, headers=headers).status_code == 200

    with make_client() as client:
        send(client, upload_id, retry_first)
        assert len(_calls(client)) == 1
    with make_client() as client:
        send(client, upload_id, not retry_first)
        send(client, str(uuid4()), False)
        assert len(_calls(client)) == 2
        assert len(list(tmp_path.rglob("*.mp3"))) == 2
