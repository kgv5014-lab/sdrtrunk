"""Synthetic Pennsylvania traffic events. No account or network necessary."""

import requests

from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.traffic import Traffic511
from test_traffic import FakeSession, NOW, Reply

EVENT = {"eventID": 1, "incidentLocLatLong": "40.63,-75.37", "eventType": "crash",
         "facility": "Test Route", "laneStatus": "closed", "isHazmat": "F", "detourInEffect": "T"}


class Official(FakeSession):
    def __init__(self):
        super().__init__()
        self.responses = {
            "liveEvents": [EVENT, dict(EVENT, eventID=2, actualDateTimeOpened="2026-10-01 12:00:00"),
                           dict(EVENT, eventID=3, incidentLocLatLong="30, -100")],
            "plannedEvents": [{"EventID": 4, "FromLocLatLong": "40.63, -75.37", "EventType": "roadwork"}],
            "winterConditions": [{"roadSectionID": 2, "condition": "Wet", "toLocLatLong": "40.63,-75.37"}],
        }
        self.account_calls = []

    def get(self, url, **kwargs):
        if url.startswith("https://eventsdata.dot.pa.gov/"):
            assert kwargs["auth"] == ("example", "fake-secret")
            assert kwargs["allow_redirects"] is False
            method = url.rsplit("/", 1)[1]
            self.account_calls.append(method)
            data = self.responses[method]
            if isinstance(data, Exception):
                raise data
            response = Reply({"values": data})
            response.status_code = data if isinstance(data, int) else 200
            return response
        assert "auth" not in kwargs
        return super().get(url, **kwargs)


def official(monkeypatch):
    monkeypatch.setenv("SDRTRUNK_RCRS_USER", "example")
    monkeypatch.setenv("SDRTRUNK_RCRS_PASSWORD", "fake-secret")
    config = Config()
    config.traffic.rcrs = True
    session = Official()
    return Traffic511(config, session), session


def test_official_layers_are_distinct_and_camera_credentials_not_shared(monkeypatch):
    traffic, session = official(monkeypatch)
    traffic.poll(NOW)
    event, = traffic.events()
    assert event["id"] == "1" and event["kind"] == "closure"
    assert event["detour"] and not event["hazmat"]
    extra = traffic.additional()
    assert extra["source"] == "RCRS" and traffic.public_events() == []
    assert extra["winter"][0]["type"] == "Wet"
    assert extra["planned"][0]["kind"] == "roadwork"
    assert traffic.cameras() and traffic.image(7001)
    assert not any("Incident" in path for path in session.calls)


def test_partial_outage_retains_freshness_and_falls_back(monkeypatch, caplog):
    traffic, session = official(monkeypatch)
    traffic.poll(NOW)
    session.responses["liveEvents"] = requests.Timeout("fake-secret")
    session.responses["winterConditions"] = "invalid"
    traffic.poll(NOW + 180)
    extra = traffic.additional()
    assert extra["source"] == "511PA" and traffic.public_events()
    assert extra["feeds"]["winterConditions"]["updated"] == NOW and extra["winter"]
    assert extra["feeds"]["plannedEvents"]["updated"] == NOW + 180
    assert "fake-secret" not in str(extra) + caplog.text
    session.responses["liveEvents"] = []
    traffic.poll(NOW + 360)
    assert traffic.events() == [] and traffic.additional()["source"] == "RCRS"


def test_bad_auth_not_retried_and_no_redirect_followed(monkeypatch):
    traffic, session = official(monkeypatch)
    session.responses["liveEvents"] = 401
    traffic.poll(NOW)
    traffic.poll(NOW + 180)
    assert session.account_calls == ["liveEvents"]
    assert traffic.public_events() and "authentication" in traffic.additional()["feeds"]["liveEvents"]["error"]
