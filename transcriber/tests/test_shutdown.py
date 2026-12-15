"""Shutting down: each worker finishes the work in hand and stops, what was still waiting stays in the call log
for the next start, and nothing touches the call log after it is closed."""

import logging
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from sdrtrunk_transcriber import incidents
from sdrtrunk_transcriber.aircraft import AircraftWatch
from sdrtrunk_transcriber.alerts import Alerter
from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.incidents import MapWorker
from sdrtrunk_transcriber.recordings import RecordingCleanup
from sdrtrunk_transcriber.server import create_app
from sdrtrunk_transcriber.worker import TranscriptionWorker

CALLS = 25      # over progress.MIN_ITEMS, so the catch-up job shows


class Streets:
    """A street list that is there and never changes."""
    loaded = True

    def reload_if_changed(self):
        pass


def make_config(tmp_path):
    config = Config()
    config.base_dir = tmp_path
    config.map.online_lookup = False
    return config


def log_calls(db, n, status="done"):
    t = int(time.time()) - 3600
    ids = []
    for i in range(n):
        call_id = db.insert_call({"call_time": t + i, "received_at": t + i, "talkgroup": "1",
                                  "talkgroup_label": "Fire Dispatch", "audio_path": f"calls/{i}.mp3"})
        if status != "queued":
            db.update_call(call_id, status=status, transcript=f"Engine {i} on location")
        ids.append(call_id)
    return ids


class Holds:
    """Stands in for the work on one call: the first call waits until released."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.done = []

    def __call__(self, call_id, mark):
        if not self.done and not self.started.is_set():
            self.started.set()
            assert self.release.wait(10)
        mark(call_id)
        self.done.append(call_id)

    def release_soon(self, seconds=0.3):
        threading.Timer(seconds, self.release.set).start()


def errors(caplog):
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_map_worker_stops_after_the_call_in_hand_and_leaves_the_rest(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    db = Database(tmp_path / "calls.db")
    ids = log_calls(db, CALLS)
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    hold = Holds()
    worker.process = lambda call_id: hold(call_id, lambda c: db.set_map_status(c, "placed"))
    worker.start()
    assert hold.started.wait(5)
    assert worker.progress.jobs()[0]["total"] == CALLS

    hold.release_soon()
    assert worker.stop(timeout=5)
    assert not worker._thread.is_alive()
    # Only the call in hand was finished; the others wait in the call log for the next start.
    assert hold.done == [ids[0]]
    assert db.calls_to_map() == ids[1:]
    # The catch-up bar doesn't stay up for calls nobody is working on.
    assert worker.progress.jobs() == []
    assert worker.queue_size() == 0

    db.close()
    worker.submit(ids[1])       # e.g. a late hand-off: nothing is there to take it
    time.sleep(0.2)
    assert hold.done == [ids[0]]
    assert errors(caplog) == []
    assert "calls left for the next start" in caplog.text

    # The next start places the rest.
    db = Database(tmp_path / "calls.db")
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    placed = []
    worker.process = lambda call_id: (placed.append(call_id), db.set_map_status(call_id, "placed"))
    worker.start()
    try:
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    assert placed == ids[1:]
    db.close()


def test_map_worker_reports_a_call_that_outlasts_the_stop(tmp_path, caplog):
    db = Database(tmp_path / "calls.db")
    log_calls(db, 2)
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    hold = Holds()
    worker.process = lambda call_id: hold(call_id, lambda c: None)
    worker.start()
    assert hold.started.wait(5)
    try:
        assert worker.stop(timeout=0.2) is False
        assert "Incident map: still busy" in caplog.text
    finally:
        hold.release.set()
    worker._thread.join(5)
    assert len(hold.done) == 1
    db.close()


def test_map_worker_never_started_stops_at_once(tmp_path):
    db = Database(tmp_path / "calls.db")
    assert MapWorker(make_config(tmp_path), db, Streets(), None).stop()
    db.close()


def test_whisper_worker_stops_after_the_call_in_hand_and_leaves_the_rest(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    config = make_config(tmp_path)
    config.data_path.mkdir(parents=True, exist_ok=True)
    db = Database(config.data_path / "calls.db")
    waited = log_calls(db, CALLS, status="queued")         # left by the last run
    worker = TranscriptionWorker(config, db, lambda _c: None, CodeBook(None))
    hold = Holds()
    worker._process = lambda call_id: hold(call_id, lambda c: db.update_call(c, status="done"))
    worker.start()
    assert hold.started.wait(5)
    new = log_calls(db, 3, status="queued")
    for call_id in new:
        worker.submit(call_id)
    assert worker.progress.jobs()[0]["total"] == CALLS

    hold.release_soon()
    assert worker.stop(timeout=5)
    assert not worker._thread.is_alive()
    assert hold.done == [waited[0]]
    # Still queued in the call log, so the next start transcribes them.
    assert db.pending_ids() == waited[1:] + new
    assert worker.progress.jobs() == []
    assert worker.queue_size() == 0

    db.close()
    time.sleep(0.2)
    assert errors(caplog) == []
    assert "27 calls left for the next start" in caplog.text


def test_aircraft_watch_waits_for_the_poll_in_hand(tmp_path):
    config = make_config(tmp_path)
    db = Database(tmp_path / "calls.db")
    polling = threading.Event()

    class SlowSession:
        def get(self, url, timeout):
            polling.set()
            time.sleep(0.3)
            raise OSError("no ADS-B here")

    watch = AircraftWatch(config, db, session=SlowSession())
    assert watch.stop()             # never started
    watch = AircraftWatch(config, db, session=SlowSession())
    watch.start()
    assert polling.wait(5)
    assert watch.stop(timeout=5)
    assert not watch._thread.is_alive()
    db.close()


def test_recordings_cleanup_waits_and_stops_a_pass_early(tmp_path):
    config = make_config(tmp_path)
    config.recordings.max_age_days = 1
    db = Database(tmp_path / "calls.db")
    cleanup = RecordingCleanup(config, db)
    assert cleanup.stop()           # never started
    cleanup = RecordingCleanup(config, db)
    cleanup.start()
    assert cleanup.stop(timeout=5)
    assert not cleanup._thread.is_alive()
    db.close()


def test_recordings_pass_stops_when_asked(tmp_path):
    config = make_config(tmp_path)
    config.recordings.max_age_days = 1
    db = Database(tmp_path / "calls.db")
    old = time.time() - 10 * 86400
    for i in range(3):
        path = tmp_path / "data" / "calls" / f"{i}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        call_id = db.insert_call({"call_time": int(old), "received_at": int(old), "talkgroup": "1",
                                  "audio_path": f"calls/{i}.mp3"})
        db.update_call(call_id, status="done")
        db.set_map_status(call_id, "placed")
    cleanup = RecordingCleanup(config, db)
    cleanup._stop.set()
    assert cleanup.run_once() == (0, 0)
    db.close()


def test_phone_alerts_after_stop_are_skipped_quietly(tmp_path, caplog):
    db = Database(tmp_path / "calls.db")
    alerter = Alerter(make_config(tmp_path), db)
    assert alerter.stop()
    alerter._submit(lambda: None)
    assert errors(caplog) == []
    db.close()


def test_shutdown_closes_the_call_log_once_every_worker_ended(tmp_path, caplog):
    client = TestClient(create_app(make_config(tmp_path), backend_factory=lambda _c: None))
    with client:
        db = client.app.state.db
    with pytest.raises(sqlite3.ProgrammingError):
        db.calls_to_map()
    assert errors(caplog) == []


def test_shutdown_leaves_the_call_log_open_for_a_busy_worker(tmp_path, caplog, monkeypatch):
    real_stop = incidents.MapWorker.stop

    def busy(self, timeout=10):
        real_stop(self, timeout)
        return False

    monkeypatch.setattr(incidents.MapWorker, "stop", busy)
    client = TestClient(create_app(make_config(tmp_path), backend_factory=lambda _c: None))
    with client:
        db = client.app.state.db
    assert db.calls_to_map() == []      # still open
    assert "Leaving the call log open" in caplog.text
    db.close()
