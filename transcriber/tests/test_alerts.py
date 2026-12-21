"""Phone alerts: what sends one, and the addresses the ntfy phone app reads them from."""

import hashlib
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
import requests
from fastapi.testclient import TestClient

from sdrtrunk_transcriber import alerts
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.server import create_app

from test_incidents import GEO, Radio
from test_service import CALL, make_mp3, post, sdrtrunk_body

BASE_URL = "https://desktop.tail1234.ts.net"


class FakeSession:
    """Takes every post and answers it the way Bark and ntfy.sh do when all is well."""
    status_code = 200
    text = '{"code":200,"message":"success","timestamp":1766200000}'

    def __init__(self):
        self.posts = []
        self.bark = []

    def post(self, url, data=None, headers=None, timeout=None):
        if "day.app" in url:
            self.bark.append((url, data))
        else:
            self.posts.append((url, headers))
        return self

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def session(monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(alerts.requests, "Session", lambda: session)
    return session


@pytest.fixture
def wakeups(session):
    return session.posts


def make_config(tmp_path, **alert_settings):
    (tmp_path / "places-geo.json").write_text(json.dumps(GEO), encoding="utf-8")
    config = Config()
    config.base_dir = tmp_path
    config.map.online_lookup = False
    config.alerts.enabled = True
    config.alerts.base_url = BASE_URL
    config.alerts.tfr_check = False
    for name, value in alert_settings.items():
        setattr(config.alerts, name, value)
    return config


def lines(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines()]


def test_the_ntfy_app_can_read_alerts_and_the_iphone_is_woken(tmp_path, wakeups):
    client = TestClient(create_app(make_config(tmp_path), backend_factory=lambda _c: Radio([])))
    with client:
        auth = client.get("/sdrtrunk-alerts/auth")
        first = client.app.state.alerter.send("test", "Test alert", "one", tags=["white_check_mark"])
        second = client.app.state.alerter.send("test", "Test alert", "two")
        client.app.state.alerter.flush()
        everything = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1, "since": "all"}))
        newer = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1, "since": first["id"]}))
        one = client.get("/sdrtrunk-alerts/json", params={"poll": 1, "id": first["id"]}).json()
        # Sending a test alert is only allowed from the PC itself; the test client isn't.
        assert client.post("/api/alerts/test").status_code == 403

    assert auth.json() == {"success": True}
    assert [m["message"] for m in everything] == ["one", "two"]
    assert [m["id"] for m in newer] == [second["id"]]
    assert one["id"] == first["id"] and one["event"] == "message" and one["topic"] == "sdrtrunk-alerts"
    assert one["tags"] == ["white_check_mark"] and isinstance(one["time"], int)
    # What a self-hosted ntfy server sends upstream: the hash of the topic's address, and only the id.
    topic_hash = hashlib.sha256(f"{BASE_URL}/sdrtrunk-alerts".encode()).hexdigest()
    assert wakeups == [(f"https://ntfy.sh/{topic_hash}", {"X-Poll-ID": first["id"]}),
                       (f"https://ntfy.sh/{topic_hash}", {"X-Poll-ID": second["id"]})]


def test_big_incidents_and_chosen_stations_alert(tmp_path, wakeups):
    config = make_config(tmp_path, stations=["Station 4"])
    radio = Radio([
        "Station 4 Engine, respond North Third and Northampton for a structure fire, smoke showing.",
        "Engine 41 on location, North 3rd and Northampton, working fire.",
        "Medic 49 responding Main and Center in Nazareth for a fall.",
        "Crash on Route 22 at Freemansburg Ave, two cars, airbags deployed.",
    ])
    now = int(time.time())
    client = TestClient(create_app(config, backend_factory=lambda _c: radio))
    with client:
        client.post("/api/page", json={"dateTime": now - 30, "toneA": 349.0, "toneB": 832.5, "label": "Station 4"})
        client.post("/api/page", json={"dateTime": now - 25, "toneA": 349.0, "toneB": 832.5, "label": "Station 4"})
        client.post("/api/page", json={"dateTime": now - 20, "toneA": 500.0, "toneB": 900.0, "label": "Station 9"})
        for offset in (0, 60, 120, 180):
            post(client, sdrtrunk_body({**CALL, "dateTime": str(now - 200 + offset)}, make_mp3(2.0)))
        assert client.app.state.worker.wait_idle()
        assert client.app.state.map_worker.wait_idle()
        client.app.state.alerter.flush()
        sent = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1}))

    assert [m["title"] for m in sent][:2] == ["Tone-out: Station 4", "Structure fire"]
    page, fire, crash = sent
    assert crash["title"] in ("MVA", "Vehicle crash")
    assert "349 / 832.5 Hz" in page["message"]
    assert fire["message"].startswith("North 3rd Street & Northampton Street, Easton\nStation 4 Engine")
    assert fire["tags"] == ["fire"] and fire["click"] == f"{BASE_URL}/map" and fire["priority"] == 4
    assert crash["tags"] == ["car"] and "Route 22" in crash["message"]
    assert len(wakeups) == 3


def test_old_calls_do_not_alert(tmp_path, wakeups):
    config = make_config(tmp_path)
    radio = Radio(["Crash on Route 22 at Freemansburg Ave."])
    client = TestClient(create_app(config, backend_factory=lambda _c: radio))
    with client:
        post(client, sdrtrunk_body({**CALL, "dateTime": str(int(time.time()) - 3600)}, make_mp3(2.0)))
        assert client.app.state.worker.wait_idle()
        assert client.app.state.map_worker.wait_idle()
        incidents = client.get("/api/incidents", params={"since": 0}).json()
        sent = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1}))
    assert len(incidents) == 1 and sent == [] and wakeups == []


def test_no_alert_addresses_when_turned_off(tmp_path):
    config = make_config(tmp_path, enabled=False)
    client = TestClient(create_app(config, backend_factory=lambda _c: Radio([])))
    with client:
        assert client.get("/sdrtrunk-alerts/json").status_code == 404


def test_topic_must_be_a_plain_name(tmp_path):
    config = make_config(tmp_path, topic="my alerts/../x")
    with pytest.raises(ValueError):
        with TestClient(create_app(config, backend_factory=lambda _c: Radio([]))):
            pass


def test_a_follow_up_call_that_makes_it_an_mva_alerts(tmp_path, wakeups):
    config = make_config(tmp_path)
    radio = Radio([
        "Medic 49 responding Main and Center in Nazareth for a fall.",
        "Medic 49 on location, it's a rollover, two cars.",
    ])
    now = int(time.time())
    client = TestClient(create_app(config, backend_factory=lambda _c: radio))
    with client:
        for offset in (0, 60):
            post(client, sdrtrunk_body({**CALL, "dateTime": str(now - 120 + offset)}, make_mp3(2.0)))
        assert client.app.state.worker.wait_idle()
        assert client.app.state.map_worker.wait_idle()
        sent = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1}))

    assert [m["title"] for m in sent] == ["MVA"]
    assert sent[0]["message"].startswith("Main Street & Center Street, Nazareth\nMedic 49 on location")


def bark_decrypt(ciphertext: str, iv: str, key: str, mode: str) -> dict:
    """What the Bark app does with an encrypted push."""
    import base64
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    data = base64.b64decode(ciphertext)
    if mode == "GCM":
        plain = AESGCM(key.encode()).decrypt(iv.encode(), data, None)
    else:
        decryptor = Cipher(algorithms.AES(key.encode()), modes.CBC(iv.encode())).decryptor()
        unpadder = padding.PKCS7(128).unpadder()
        plain = unpadder.update(decryptor.update(data) + decryptor.finalize()) + unpadder.finalize()
    return json.loads(plain)


@pytest.mark.parametrize("key,mode", [("k" * 32, "GCM"), ("0123456789abcdef", "CBC"), ("x" * 24, "GCM")])
def test_bark_pushes_are_encrypted_for_the_phone(tmp_path, session, key, mode):
    config = make_config(tmp_path, bark_key="DeviceKey123", bark_encryption_key=key, bark_encryption_mode=mode)
    client = TestClient(create_app(config, backend_factory=lambda _c: Radio([])))
    with client:
        client.app.state.alerter.send("incident", "MVA", "Route 22 & Freemansburg Avenue", priority=4,
                                      click=f"{BASE_URL}/map")
        client.app.state.alerter.flush()

    [(url, form)] = session.bark
    assert url == "https://api.day.app/DeviceKey123"
    assert set(form) == {"ciphertext", "iv"} and "Route 22" not in form["ciphertext"]
    assert len(form["iv"]) == (12 if mode == "GCM" else 16)
    assert bark_decrypt(form["ciphertext"], form["iv"], key, mode) == {
        "title": "MVA", "body": "Route 22 & Freemansburg Avenue", "group": "SDRTrunk", "level": "timeSensitive",
        "url": f"{BASE_URL}/map"}


def test_bark_without_encryption_and_without_ntfy(tmp_path, session):
    config = make_config(tmp_path, bark_key="DeviceKey123", base_url="")
    client = TestClient(create_app(config, backend_factory=lambda _c: Radio([])))
    with client:
        client.app.state.alerter.send("test", "Test alert", "hello")
        client.app.state.alerter.flush()
    assert session.bark == [("https://api.day.app/DeviceKey123",
                             {"title": "Test alert", "body": "hello", "group": "SDRTrunk", "level": "active"})]
    assert session.posts == []


def test_bark_key_length_is_checked(tmp_path):
    config = make_config(tmp_path, bark_key="DeviceKey123", bark_encryption_key="short")
    with pytest.raises(ValueError):
        with TestClient(create_app(config, backend_factory=lambda _c: Radio([]))):
            pass


def test_any_call_in_a_watch_zone_alerts(tmp_path, wakeups):
    config = make_config(tmp_path, incidents=[], zones=[
        {"name": "Downtown", "lat": 40.6915, "lon": -75.21, "radius_miles": 0.5, "prefix": "DRONE LAUNCH REQUESTED"},
        {"name": "Wilson", "lat": 40.6805, "lon": -75.24, "radius_miles": 0.5, "prefix": "DRONE LAUNCH REQUESTED"},
    ])
    radio = Radio([
        "Engine 41 respond North Third and Northampton for a fall.",
        "Engine 41 on location North 3rd and Northampton.",
        "Medic 49 respond Main and Center in Nazareth for a fall.",
        "Ambulance 22 respond Short Lane for a lift assist.",
        "Ambulance 23 respond Northampton Street for a lift assist.",
    ])
    now = int(time.time())
    client = TestClient(create_app(config, backend_factory=lambda _c: radio))
    with client:
        for offset in range(5):
            post(client, sdrtrunk_body({**CALL, "dateTime": str(now - 300 + 60 * offset)}, make_mp3(2.0)))
            assert client.app.state.worker.wait_idle()
            assert client.app.state.map_worker.wait_idle()
        sent = lines(client.get("/sdrtrunk-alerts/json", params={"poll": 1}))

    # Once for the incident downtown, though two calls were placed there; nothing for Nazareth or for a
    # long road that only passes through a zone; and a short road wholly inside the other zone.
    assert [m["title"] for m in sent] == ["DRONE LAUNCH REQUESTED - Fall",
                                          "DRONE LAUNCH REQUESTED - Call near Wilson"]
    downtown, wilson = sent
    assert downtown["message"].startswith("North 3rd Street & Northampton Street, Easton (0.0 mi away)\nEngine 41")
    assert downtown["priority"] == 5
    assert wilson["message"].startswith("Short Lane, Wilson\nAmbulance 22")


def test_watch_zones_are_checked(tmp_path):
    config = make_config(tmp_path, zones=[{"name": "Home", "radius_miles": 0.5}])
    with pytest.raises(ValueError):
        with TestClient(create_app(config, backend_factory=lambda _c: Radio([]))):
            pass


def test_a_road_named_in_another_town_is_not_in_the_zone(tmp_path):
    from sdrtrunk_transcriber.addresses import Gazetteer
    from sdrtrunk_transcriber.zones import ZoneWatch, read_zones
    make_config(tmp_path)
    watch = ZoneWatch(read_zones([{"name": "Wilson", "lat": 40.6805, "lon": -75.24}]),
                      Gazetteer(tmp_path / "places-geo.json", None))
    assert watch.check({"transcript": "Respond Short Lane for a fall."}, None)[1] == "Short Lane, Wilson"
    assert watch.check({"transcript": "Respond Short Lane in Easton for a fall."}, None) is None


def test_a_landmark_in_the_zone_alerts(tmp_path):
    from sdrtrunk_transcriber.addresses import Gazetteer
    from sdrtrunk_transcriber.zones import ZoneWatch, read_zones
    make_config(tmp_path)
    gazetteer = Gazetteer(tmp_path / "places-geo.json", None)
    near = ZoneWatch(read_zones([{"name": "Hospital", "lat": 40.692, "lon": -75.229}]), gazetteer)
    far = ZoneWatch(read_zones([{"name": "Wilson", "lat": 40.6805, "lon": -75.24}]), gazetteer)
    assert near.check({"transcript": "Medic 2 respond Easton Hospital lobby."}, None)[1] == "Easton Hospital, Easton"
    assert near.check({"transcript": "Medic 2 transporting one to Easton Hospital."}, None) is None
    assert far.check({"transcript": "Medic 2 respond Easton Hospital lobby."}, None) is None


def test_bark_levels_by_kind(tmp_path, session):
    config = make_config(tmp_path, bark_key="DeviceKey123", base_url="")
    client = TestClient(create_app(config, backend_factory=lambda _c: Radio([])))
    with client:
        alerter = client.app.state.alerter
        alerter.send("zone", "DRONE LAUNCH REQUESTED - MVA", "x", priority=5)
        alerter.send("incident", "MVA", "x", priority=4)
        alerter.send("aircraft", "Medevac landing", "x", priority=4)
        alerter.send("aviation", "121.5 emergency", "x", priority=5)
        alerter.flush()
    assert [form["level"] for _url, form in session.bark] == ["critical", "timeSensitive", "active", "active"]


def test_a_zone_leaves_out_excluded_addresses(tmp_path):
    from sdrtrunk_transcriber.addresses import Gazetteer
    from sdrtrunk_transcriber.zones import ZoneWatch, read_zones
    make_config(tmp_path)
    watch = ZoneWatch(read_zones([{"name": "Wilson", "lat": 40.6805, "lon": -75.24,
                                   "exclude": ["4100 Freemansburg Ave", "4098 Freemansburg Avenue"]}]),
                      Gazetteer(tmp_path / "places-geo.json", None))
    near = {"id": 1, "lat": 40.681, "lon": -75.24}
    call = {"transcript": "Medical call."}
    assert watch.check(call, {**near, "label": "4100 Freemansburg Avenue, Bethlehem Township"}) is None
    assert watch.check(call, {**near, "label": "4098 Freemansburg Avenue"}) is None
    assert watch.check(call, {**near, "label": "41 Freemansburg Avenue"}) is not None
    assert watch.check(call, {**near, "label": "4100 Main Street"}) is not None
    with pytest.raises(ValueError):
        read_zones([{"name": "Wilson", "lat": 40.6805, "lon": -75.24, "exclude": [4100]}])


# ---- what Bark and ntfy.sh answered, in the log

DEVICE_KEY = "InventedDeviceKey42"
ENCRYPTION_KEY = "InventedEncryptionKey0123456789x"   # 32 characters, as Bark's AES256 wants


class StandIn(BaseHTTPRequestHandler):
    """Bark's server and ntfy.sh on 127.0.0.1: records each post and gives the answer the test set."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.posts.append((self.path, parse_qs(body)))
        if self.server.delay:
            time.sleep(self.server.delay)
        answer = self.server.body.encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args):
        pass


class StandInServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass            # the client gave up (a timeout test): nothing to answer


@pytest.fixture
def stand_in():
    server = StandInServer(("127.0.0.1", 0), StandIn)
    server.status, server.delay, server.posts = 200, 0, []
    server.body = json.dumps({"code": 200, "message": "success", "timestamp": 1766200000})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


class NoCallLog:
    def add_alert(self, alert):
        pass


def alerter_for(tmp_path, address: str) -> alerts.Alerter:
    """An Alerter sending to `address` for both Bark and the wake-up, with Bark's encryption on."""
    config = make_config(tmp_path, bark_key=DEVICE_KEY, bark_encryption_key=ENCRYPTION_KEY,
                         bark_server=address, wakeup_url=address)
    session = requests.Session()
    session.trust_env = False       # no proxy from the environment, even for 127.0.0.1
    return alerts.Alerter(config, NoCallLog(), session=session)


def send_one(alerter, caplog) -> tuple[str, list[logging.LogRecord]]:
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.alerts"):
        alert = alerter.send("zone", "DRONE LAUNCH REQUESTED - MVA", "Route 22 & Freemansburg Avenue", priority=5)
        alerter.flush()
    alerter.stop()
    records = [r for r in caplog.records if r.name == "sdrtrunk_transcriber.alerts"]
    return alert["id"], records


def assert_no_secret(records, *more):
    topic_hash = alerts.wakeup_topic(BASE_URL, "sdrtrunk-alerts")
    text = "\n".join(r.getMessage() for r in records)
    for secret in (DEVICE_KEY, ENCRYPTION_KEY, topic_hash, "sdrtrunk-alerts", *more):
        assert secret not in text


@pytest.mark.allow_local_server
def test_each_alert_logs_what_bark_and_ntfy_answered(tmp_path, stand_in, caplog):
    address = f"http://127.0.0.1:{stand_in.server_port}"
    alert_id, records = send_one(alerter_for(tmp_path, address), caplog)

    # The wake-up first, then Bark, each with what it answered, both naming the alert.
    [phone, wake, bark] = [r.getMessage() for r in records]
    assert phone.startswith("Phone alert: DRONE LAUNCH REQUESTED - MVA: ") and f"[zone alert {alert_id}]" in phone
    assert wake.startswith(f"Phone alerts: ntfy wake-up for zone alert {alert_id} sent via 127.0.0.1 (HTTP 200, ")
    assert bark.startswith(f"Phone alerts: Bark took zone alert {alert_id} (code 200, ")
    assert all(r.levelno == logging.INFO for r in records)
    # The posts really went out, the Bark one encrypted, and nothing secret reached the log.
    [(wake_path, _), (bark_path, form)] = stand_in.posts
    assert bark_path == f"/{DEVICE_KEY}" and set(form) == {"ciphertext", "iv"}
    assert_no_secret(records, form["ciphertext"][0])


@pytest.mark.allow_local_server
def test_a_watchdog_push_logs_bark_answer_too(stand_in, caplog):
    settings = Config().alerts
    settings.bark_key, settings.bark_server = DEVICE_KEY, f"http://127.0.0.1:{stand_in.server_port}"
    session = requests.Session()
    session.trust_env = False
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.alerts"):
        assert alerts.bark_push(settings, "SDRTrunk restarted", "It froze.", session=session)
    [line] = [r.getMessage() for r in caplog.records]
    assert line.startswith("Phone alerts: Bark took push 'SDRTrunk restarted' (code 200, ")
    assert_no_secret(caplog.records)


@pytest.mark.allow_local_server
@pytest.mark.parametrize("status,body,bark_says,wake_says", [
    # Bark's server took the post but Apple or the device key didn't: HTTP 200, another code.
    (200, {"code": 400, "message": f"failed to get device token: {DEVICE_KEY} not found"},
     "did not take zone alert {id}: code 400",
     "ntfy wake-up for zone alert {id} sent via 127.0.0.1 (HTTP 200, "),
    (200, "<html>Down for maintenance</html>",
     "answered zone alert {id} with HTTP 200 but not the expected answer",
     "ntfy wake-up for zone alert {id} sent via 127.0.0.1 (HTTP 200, "),
    (500, {"code": 500, "message": "push failed: APNs said BadDeviceToken"},
     "sending zone alert {id} to Bark at 127.0.0.1 failed (HTTP 500, ",
     "the iPhone wake-up ping for zone alert {id} via 127.0.0.1 failed (HTTP 500, "),
])
def test_bark_or_ntfy_not_taking_an_alert_is_a_warning(tmp_path, stand_in, caplog, status, body, bark_says,
                                                        wake_says):
    stand_in.status, stand_in.body = status, body if isinstance(body, str) else json.dumps(body)
    alert_id, records = send_one(alerter_for(tmp_path, f"http://127.0.0.1:{stand_in.server_port}"), caplog)

    [phone, wake, bark] = records
    assert wake_says.format(id=alert_id) in wake.getMessage()
    assert wake.levelno == (logging.INFO if status == 200 else logging.WARNING)
    assert bark.levelno == logging.WARNING and bark.getMessage().startswith("Phone alerts: ")
    assert bark_says.format(id=alert_id) in bark.getMessage()
    assert_no_secret(records)


@pytest.mark.allow_local_server
def test_no_answer_at_all_is_a_warning(tmp_path, stand_in, caplog, monkeypatch):
    monkeypatch.setattr(alerts, "TIMEOUT_S", 0.3)
    stand_in.delay = 1.0
    alert_id, records = send_one(alerter_for(tmp_path, f"http://127.0.0.1:{stand_in.server_port}"), caplog)

    [phone, wake, bark] = records
    assert wake.levelno == bark.levelno == logging.WARNING
    assert wake.getMessage().startswith(f"Phone alerts: the iPhone wake-up ping for zone alert {alert_id} via "
                                        "127.0.0.1 failed (ReadTimeout)")
    assert bark.getMessage().startswith(f"Phone alerts: sending zone alert {alert_id} to Bark at 127.0.0.1 failed "
                                        "(ReadTimeout)")
    assert_no_secret(records)


class UnreachableSession:
    """What requests raises when nothing answers: the error names the whole address, key or topic included."""

    def post(self, url, data=None, headers=None, timeout=None):
        path = url.split("/", 3)[3]
        raise requests.ConnectionError(f"HTTPSConnectionPool(host='api.day.app', port=443): Max retries exceeded "
                                       f"with url: /{path} (Caused by NameResolutionError: {url})")


def test_a_server_that_is_not_there_is_a_warning_without_the_key(tmp_path, caplog):
    config = make_config(tmp_path, bark_key=DEVICE_KEY, bark_encryption_key=ENCRYPTION_KEY)
    alert_id, records = send_one(alerts.Alerter(config, NoCallLog(), session=UnreachableSession()), caplog)

    [phone, wake, bark] = records
    assert wake.levelno == bark.levelno == logging.WARNING
    assert f"zone alert {alert_id} via ntfy.sh failed (ConnectionError)" in wake.getMessage()
    assert f"zone alert {alert_id} to Bark at api.day.app failed (ConnectionError)" in bark.getMessage()
    assert "Max retries exceeded" not in bark.getMessage()
    assert_no_secret(records)


def test_bad_provider_addresses_are_reported(tmp_path, caplog):
    _, records = send_one(alerter_for(tmp_path, "https://[invalid"), caplog)
    assert len(records) == 3
    for record in records[1:]:
        assert "invalid server failed (ValueError)" in record.getMessage()
    assert_no_secret(records)


@pytest.mark.allow_local_server
@pytest.mark.parametrize("body", ["echo-secret", '{"code":"echo-secret"}',
                                  '{"code":400,"message":"echo-secret"}'])
def test_bark_replies_never_echo_payload(tmp_path, stand_in, caplog, body):
    stand_in.status, stand_in.body = 200, body
    _, records = send_one(alerter_for(tmp_path, f"http://127.0.0.1:{stand_in.server_port}"), caplog)
    assert records[-1].levelno == logging.WARNING
    assert_no_secret(records, "echo-secret")
