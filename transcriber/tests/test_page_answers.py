"""The call log's synchronous setting, and pages that ask the server less (E1 P8, P15).

Every open call log, map and aviation page asks every 5-10 seconds. An unchanged answer is now kept and sent
again after one tiny query, and a changed one is made with a few batched queries instead of one per call or
per incident. The answers stay byte for byte what the old code made: the old code is kept here as the
reference. All data is invented.
"""

import json
import os
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from sdrtrunk_transcriber import summaries
from sdrtrunk_transcriber.aircraft import incident_helicopters
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.incidents import highlights, services_of
from sdrtrunk_transcriber.server import _Json, create_app
from sdrtrunk_transcriber.summaries import attach as attach_summary, attach_updates, incident_basis

from test_service import FakeBackend

CODES = "type,code,meaning,applies_to,prompt\nten-code,10-4,Acknowledged,all,\nten-code,10-8,In service,all,\n"
WORDS = ["Engine 41 10-4 structure fire smoke showing", "Medic 49 10-8", "Car 12 traffic stop Route 22",
         "Ladder 4 on location working fire", "", "Rescue 2 vehicle accident with injuries"]


# ---- the old code, word for word, as the reference

OLD_INCIDENT_CALLS = (
    "SELECT p.kind, p.heard, p.label, p.lat, p.lon, p.precision, c.id, c.call_time, c.talkgroup, "
    "c.talkgroup_label, c.talkgroup_group, c.talker_alias, c.source, c.speaker, c.speaker_kind, c.speaker_how, "
    "c.transcript, c.duration_s "
    "FROM call_places p JOIN calls c ON c.id = p.call_id WHERE p.incident_id = ? "
    "ORDER BY c.call_time")


def old_db_incidents(db, since=None, until=None, hidden=False, limit=300):
    incidents = db.incident_rows(since, until, hidden, limit)
    with db._lock:
        for incident in incidents:
            incident["calls"] = [dict(r) for r in db._conn.execute(OLD_INCIDENT_CALLS, (incident["id"],))]
    return incidents


def old_calls_answer(app, q="", talkgroup="", source="", before_id=None, limit=100):
    db, codebook = app.state.db, app.state.codebook
    calls = db.search(q, talkgroup, source, before_id, limit)
    for call in calls:
        call["aircraft"] = json.loads(call["aircraft"]) if call.get("aircraft") else []
    for call in calls:
        call["codes"] = codebook.annotate(call["transcript"], call["talkgroup_label"],
                                          call["talkgroup_group"], call_time=call.get("call_time"))
    if app.state.map_worker:
        for call in calls:
            call["incident_id"] = db.incident_of_call(call["id"])
    if app.state.summarizer:
        found = db.summaries("call", [call["id"] for call in calls])
        for call in calls:
            attach_summary(found, call)
    return _Json(calls).body


def old_incidents_answer(app, config, since=None, until=None, hidden=False, limit=300):
    db, codebook = app.state.db, app.state.codebook
    incidents = old_db_incidents(db, since, until, hidden, limit)
    for incident in incidents:
        for call in incident["calls"]:
            call["codes"] = codebook.annotate(call["transcript"], call["talkgroup_label"],
                                              call["talkgroup_group"], call_time=call.get("call_time"))
            call["highlights"] = highlights(call["transcript"])
        incident["type"] = "mva" if incident["nature"] == "MVA" else incident["category"] or "other"
        incident["services"] = services_of(incident["calls"])
        incident["pages"] = db.pages(incident["first_time"] - 600, incident["first_time"] + 60, limit=10)
    helicopters = incident_helicopters(db, [incident["id"] for incident in incidents], config.aircraft.learn_landings)
    for incident in incidents:
        incident["helicopters"] = helicopters.get(incident["id"], [])
    if app.state.summarizer:
        found = db.summaries("incident", [incident["id"] for incident in incidents])
        updates = db.incident_updates([incident["id"] for incident in incidents])
        for incident in incidents:
            attach_updates(updates, incident)
            calls = sorted({c["id"]: c for c in incident["calls"] if c["transcript"]}.values(),
                           key=lambda c: (c["call_time"], c["id"]))
            attach_summary(found, incident, incident_basis(calls))
    return _Json(incidents).body


# ---- an invented call log

def fill(db: Database, start: int):
    """60 calls two days old (some at the same second), 8 incidents (calls placed twice, by address and cross
    street), tone-outs at the same second and more than 10 near one incident, summaries, notes, a medevac
    landing, aviation calls."""
    for i in range(60):
        air = "aviation" if i % 10 == 9 else ("medevac" if i == 15 else None)
        call_id = db.insert_call({
            "call_time": start + (i // 3) * 40, "received_at": start + (i // 3) * 40 + 2, "system_id": "11",
            "system_label": "County P25", "talkgroup": str(1200 + i % 4),
            "talkgroup_label": ["Fire Dispatch", "EMS Dispatch", "Police 1", "Fireground 2"][i % 4],
            "talkgroup_group": ["Fire", "EMS", "Police", "Fire"][i % 4], "source": str(4500000 + i % 7),
            "talker_alias": f"UNIT {i % 5}" if i % 2 else None,
            "frequency": 121500000 if i == 19 else 851262500, "patches": "[]",
            "audio_path": f"calls/2026/01/01/{i:03d}.mp3", "air": air})
        db.update_call(call_id, status="done", transcript=WORDS[i % len(WORDS)] or None, duration_s=2.5 + i % 4,
                       map_status="placed" if i % 3 else "none",
                       aircraft=json.dumps([{"hex": "a1b2c3", "name": "N123AB"}]) if air else None)
    for n in range(8):
        first = start + n * 280
        incident_id = db.create_incident({
            "first_time": first, "last_time": first + 200, "lat": 40.6 + n / 100, "lon": -75.3, "label": f"{n} Main St",
            "category": ["fire", "ems", "police", None][n % 4], "nature": ["Structure fire", "Fall", None, "MVA"][n % 4]})
        if n == 5:
            db.update_incident(incident_id, hidden=1)
        for k in range(7):
            call_id = 1 + n * 7 + k
            db.add_call_place({"call_id": call_id, "incident_id": incident_id, "kind": "address",
                               "heard": f"{n} main", "label": f"{n} Main St", "lat": 40.6, "lon": -75.3,
                               "precision": "address"})
            if k % 3 == 0:
                db.add_call_place({"call_id": call_id, "incident_id": incident_id, "kind": "intersection",
                                   "heard": "main and center", "label": "Main & Center", "lat": 40.61,
                                   "lon": -75.31, "precision": "intersection"})
        db.store_summary({"kind": "incident", "ref_id": incident_id, "basis": "x" if n % 2 else "y",
                          "summary": f"Incident {n}.", "tags": "working fire", "status": "active", "model": "m",
                          "made_at": first + 300, "ms": 10, "last_call_id": None, "outcome": "cleared"})
        db.add_incident_update({"incident_id": incident_id, "time": first + 100, "note": "Second alarm",
                                "status": "active", "made_at": first + 300})
    for p in range(30):
        db.insert_page({"page_time": float(start - 300 + (p // 2) * 30), "received_at": start, "tone_a": 349.0,
                        "tone_b": 832.5, "tone_a_seconds": 1.0, "label": f"Station {p % 6}",
                        "system_label": "County", "site": "1", "channel": "Fire", "frequency": 154000000})
    db.save_helicopter({"hex": "a1b2c3", "reg": "N123AB", "flight": "LIFE2", "operator": "Hospital",
                        "type": "EC35", "kind": "medevac", "first_seen": start, "last_seen": start})
    db.add_helicopter_landing({"hex": "a1b2c3", "landing_time": start + 250, "name": "Life Flight 2",
                               "place": None, "incident_id": 1, "miles": 0.4})
    for call_id in (2, 7, 30):
        db.store_summary({"kind": "call", "ref_id": call_id, "basis": "b", "summary": f"Call {call_id}.",
                          "tags": "traffic", "status": None, "model": "m", "made_at": start, "ms": 5})


class NoOllama:
    def post(self, *args, **kwargs):
        raise RuntimeError("no Ollama in tests")


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setattr(summaries.requests, "Session", lambda: NoOllama())
    (tmp_path / "codes.csv").write_text(CODES, encoding="utf-8")
    config = Config()
    config.base_dir = tmp_path
    config.map.online_lookup = False
    config.summaries.enabled = True
    config.recordings.max_age_days = 0
    config.recordings.max_total_gb = 0
    start = int(time.time()) - 2 * 86400 - 7200
    config.data_path.mkdir(parents=True, exist_ok=True)
    db = Database(config.data_path / "calls.db")
    fill(db, start)
    db.close()
    client = TestClient(create_app(config, backend_factory=lambda _c: FakeBackend()))
    with client:
        app = client.app
        assert app.state.worker.wait_idle() and app.state.map_worker.wait_idle()
        # The history keeper's first look at every incident, then no more writes in the background.
        deadline = time.time() + 30
        while app.state.history.last_sync == 0 and time.time() < deadline:
            time.sleep(0.05)
        assert app.state.history.stop()
        yield client, config, start


class Queries:
    """The statements the web requests run (FastAPI runs them on its worker threads), and those the old code
    run here on the test's own thread makes. Not the transcriber's background threads."""

    def __init__(self, db):
        self.seen = []
        self.test_thread = threading.current_thread()
        db._conn.set_trace_callback(self._trace)

    def _trace(self, statement):
        thread = threading.current_thread()
        if thread is self.test_thread or thread.name.startswith("AnyIO worker thread"):
            self.seen.append(statement)

    def count(self, fn):
        self.seen.clear()
        result = fn()
        return result, len(self.seen)


# ---- synchronous=NORMAL

def test_every_connection_saves_with_synchronous_normal(tmp_path):
    db = Database(tmp_path / "calls.db")
    assert db._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db._conn.execute("PRAGMA synchronous").fetchone()[0] == 1   # NORMAL (FULL is 2)
    db.close()
    # Opened again (a setting of the connection, not of the file).
    again = Database(tmp_path / "calls.db")
    assert again._conn.execute("PRAGMA synchronous").fetchone()[0] == 1
    again.close()


def test_the_running_transcriber_saves_with_synchronous_normal(app_client):
    client, _, _ = app_client
    assert client.app.state.db._conn.execute("PRAGMA synchronous").fetchone()[0] == 1


# ---- batched queries give what one query per item gave

def test_batched_reads_match_one_query_per_item(tmp_path):
    db = Database(tmp_path / "calls.db")
    start = 1_780_000_000
    fill(db, start)
    old = old_db_incidents(db, hidden=True)
    assert db.incidents(hidden=True) == old
    assert any(len({c["call_time"] for c in i["calls"]}) < len(i["calls"]) for i in old)   # ties were tested
    ids = list(range(1, 75))
    assert db.incidents_of_calls(ids) == {i: db.incident_of_call(i) for i in ids if db.incident_of_call(i)}
    times = [i["first_time"] for i in old] + [start - 10_000]
    around = db.pages_around(times, 600, 60, limit=10)
    for t in times:
        assert around.get(t, []) == db.pages(t - 600, t + 60, limit=10)
    assert max(len(v) for v in around.values()) == 10      # the limit cut a window short
    db.close()


# ---- answers: identical, and cheap while nothing changed

def test_answers_are_identical_to_the_old_code(app_client):
    client, config, start = app_client
    app = client.app
    for params in ({}, {"limit": 50}, {"q": "fire"}, {"talkgroup": "1201"}, {"before_id": 40}):
        assert client.get("/api/calls", params=params).content == old_calls_answer(app, **params)
    for params in ({"since": start - 3600}, {"since": start - 3600, "hidden": True}, {},
                   {"since": start, "until": start + 900, "limit": 2}):
        assert client.get("/api/incidents", params=params).content == old_incidents_answer(app, config, **params)
    aviation = client.get("/api/aviation/calls").json()
    assert aviation["calls"] and any(c["emergency"] for c in aviation["calls"])
    assert client.get("/api/pages", params={"since": start - 600}).json() == \
        json.loads(json.dumps(app.state.db.pages(start - 600)))
    # Asked again, the kept answers are the same bytes.
    assert client.get("/api/calls").content == old_calls_answer(app)
    assert client.get("/api/incidents", params={"hidden": True}).content == \
        old_incidents_answer(app, config, hidden=True)


def test_an_unchanged_refresh_runs_one_tiny_query(app_client):
    client, config, start = app_client
    queries = Queries(client.app.state.db)
    since = start - 3600

    # What each page asks on every refresh: the call log (calls, pages, status), the map (incidents, its
    # side feed of calls and pages), the aviation page.
    def refresh(moved=0):
        return [client.get("/api/calls", params={"limit": 100}), client.get("/api/pages", params={"limit": 500}),
                client.get("/api/status"), client.get("/api/incidents", params={"since": since + moved}),
                client.get("/api/calls", params={"limit": 50}), client.get("/api/aviation/calls")]

    first, made = queries.count(refresh)
    again, unchanged = queries.count(refresh)
    # The map's "last hour" asks with a start a few seconds later each time.
    moved, moved_count = queries.count(lambda: refresh(moved=10))
    app, db = client.app, client.app.state.db

    def old_refresh():
        return [old_calls_answer(app, limit=100), db.pages(limit=500), db.status_counts(),
                old_incidents_answer(app, config, since=since), old_calls_answer(app, limit=50),
                db.search("", "", "", None, 100, aviation=True)]

    old, old_count = queries.count(old_refresh)
    print(f"\nqueries per refresh of these pages: old code {old_count} every time; now {made} when made, "
          f"{unchanged} unchanged, {moved_count} with the map's start moved")
    assert [r.content for r in again] == [r.content for r in first]
    assert [r.content for r in moved] == [r.content for r in first]
    assert [first[0].content, first[3].content, first[4].content] == [old[0], old[3], old[4]]
    assert unchanged == 6                     # one PRAGMA data_version per request
    assert moved_count == 7                   # plus the map's list of incident ids
    # Made: calls 3 (search, incidents of the calls, summaries) twice, pages 1, status 1, aviation 1,
    # incidents 6 (rows, calls, tone-outs, helicopters, summaries, notes), and the 6 PRAGMAs.
    assert made == 21
    assert old_count > 100                    # one query per call and per incident
    etag = first[3].headers["etag"]
    not_sent, count = queries.count(lambda: client.get("/api/incidents", params={"since": since},
                                                         headers={"If-None-Match": etag}))
    assert not_sent.status_code == 304 and count == 1


def test_any_change_is_answered_fresh(app_client):
    client, config, start = app_client
    app = client.app
    db = app.state.db
    before = client.get("/api/calls").json()
    incidents = client.get("/api/incidents", params={"since": start - 3600}).content

    # A write through the transcriber (a fixed transcript).
    db.update_call(before[0]["id"], transcript="Engine 41 10-8 back in service")
    after = client.get("/api/calls").json()
    assert after[0]["transcript"] == "Engine 41 10-8 back in service"
    assert client.get("/api/calls").content == old_calls_answer(app)

    # A write by another program (its own connection to the same file).
    other = sqlite3.connect(config.data_path / "calls.db")
    other.execute("UPDATE incidents SET label = 'Somewhere Else' WHERE id = 1")
    other.commit()
    other.close()
    changed = client.get("/api/incidents", params={"since": start - 3600})
    assert changed.content != incidents and b"Somewhere Else" in changed.content
    assert changed.content == old_incidents_answer(app, config, since=start - 3600)

    # codes.csv edited: the code labels of old calls follow.
    labels = [c["codes"] for c in client.get("/api/calls").json()]
    codes = config.codes_path
    codes.write_text(CODES.replace("Acknowledged", "Message received"), encoding="utf-8")
    later = time.time() + 5
    os.utime(codes, (later, later))
    relabelled = client.get("/api/calls")
    assert [c["codes"] for c in relabelled.json()] != labels
    assert b"Message received" in relabelled.content
    assert relabelled.content == old_calls_answer(app)


def test_status_counts_are_kept_until_a_call_changes(app_client):
    client, _, _ = app_client
    queries = Queries(client.app.state.db)
    first, made = queries.count(lambda: client.get("/api/status").json())
    again, unchanged = queries.count(lambda: client.get("/api/status").json())
    assert first["calls"] == again["calls"] == {"done": 60}
    assert (made, unchanged) == (2, 1)
    client.app.state.db.update_call(1, status="failed")
    assert client.get("/api/status").json()["calls"] == {"done": 59, "failed": 1}
