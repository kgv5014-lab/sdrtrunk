"""Map rebuilds are cheap and rare: only the last [map] rebuild_days are placed again, a second request keeps
the progress of the first, the catch-up rests while Whisper is busy, and clearing the map leaves the search
index alone."""

import json
import sqlite3
import threading
import time

from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import MAP_VERSION, Database
from sdrtrunk_transcriber.incidents import MapWorker

from test_incidents import GEO, gaz, log_call  # noqa: F401  (gaz is a fixture)
from test_shutdown import Streets

DAY = 86400
FIRE = "Engine 41 respond North 3rd and Northampton for a structure fire"
CRASH = "Respond Route 22 at Freemansburg Ave for an MVA"


def make_worker(tmp_path, gazetteer, days=30):
    config = Config()
    config.base_dir = tmp_path
    config.map.online_lookup = False
    config.map.rebuild_days = days
    return MapWorker(config, Database(tmp_path / "calls.db"), gazetteer, None)


def drain(worker):
    """Places what the rebuild left to place, as the worker thread would."""
    while worker._backlog:
        worker.process(worker._backlog.popleft())


def test_a_rebuild_places_only_the_recent_calls_again(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    old = log_call(db, FIRE, now - 60 * DAY)
    recent = log_call(db, CRASH, now - 2 * DAY)
    worker.process(old)
    worker.process(recent)
    [crash_before, fire_before] = db.incidents(hidden=True)
    assert db.get_call(old)["map_status"] == db.get_call(recent)["map_status"] == "placed"
    for incident in (crash_before, fire_before):
        db.store_summary({"kind": "incident", "ref_id": incident["id"], "basis": "x", "summary": "s", "made_at": 1})

    assert worker.rebuild() == "started"
    # The old incident and its call are left as they were; the recent one is placed again.
    assert list(worker._backlog) == [recent]
    assert db.get_call(old)["map_status"] == "placed" and db.get_call(recent)["map_status"] is None
    assert [i["id"] for i in db.incidents(hidden=True)] == [fire_before["id"]]
    # The old incident keeps its summary; the one placed again gets a new one.
    assert db.get_summary("incident", fire_before["id"]) is not None
    assert db.get_summary("incident", crash_before["id"]) is None
    assert worker.progress.get("map")["total"] == 1

    drain(worker)
    after = db.incidents(hidden=True)
    assert sorted(i["label"] for i in after) == sorted([fire_before["label"], crash_before["label"]])
    assert next(i for i in after if i["label"] == fire_before["label"])["id"] == fire_before["id"]

    # 0 days: everything, as before.
    worker.config.map.rebuild_days = 0
    worker.rebuild()
    assert list(worker._backlog) == [old, recent]


def test_an_incident_going_at_the_cutoff_is_placed_again_whole(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    cutoff = int(time.time()) - 30 * DAY
    before = log_call(db, FIRE, cutoff - 600)
    during = log_call(db, "Engine 41 on location North 3rd and Northampton, working fire", cutoff + 600)
    earlier = log_call(db, CRASH, cutoff - 3 * 3600)
    for call_id in (earlier, before, during):
        worker.process(call_id)
    assert len(db.incidents(hidden=True)) == 2

    assert db.clear_map(cutoff) == cutoff - 600
    assert db.calls_to_map() == [before, during]
    [kept] = db.incidents(hidden=True)
    assert [c["id"] for c in kept["calls"]] == [earlier]
    for call_id in db.calls_to_map():
        worker.process(call_id)
    fire = next(i for i in db.incidents(hidden=True) if i["id"] != kept["id"])
    assert [c["id"] for c in fire["calls"]] == [before, during]


def test_a_second_rebuild_request_keeps_the_progress_made(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    ids = [log_call(db, FIRE if i % 2 else CRASH, now - DAY + i * 7200) for i in range(6)]
    for call_id in ids:
        worker.process(call_id)

    assert worker.rebuild() == "started"
    for _ in range(3):                                  # half way through
        worker.process(worker._backlog.popleft())
    placed = [db.get_call(c)["map_status"] for c in ids[:3]]
    assert None not in placed

    # Asked again with the same street list (fetch-places.bat run twice): it goes on where it was.
    assert worker.rebuild() == "running"
    assert list(worker._backlog) == ids[3:]
    assert [db.get_call(c)["map_status"] for c in ids[:3]] == placed
    assert worker.progress.get("map")["total"] == 6       # the same catch-up job, not a new one

    # A new street list since it began: that one starts over.
    geo = tmp_path / "places-geo.json"
    geo.write_text(json.dumps(GEO) + " ", encoding="utf-8")
    assert gaz.reload_if_changed()
    assert worker.rebuild() == "started"
    assert list(worker._backlog) == ids

    # Once finished, a request is a new rebuild.
    drain(worker)
    worker._rebuilding = False      # the worker thread notes the end (not running in this test)
    assert worker.rebuild() == "started"


def test_a_running_worker_finishes_a_rebuild_then_takes_a_new_one(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    worker.backlog_rest = 0
    db = worker.db
    now = int(time.time())
    ids = [log_call(db, CRASH, now - DAY + i * 7200) for i in range(3)]
    worker.start()
    try:
        assert worker.wait_idle()
        assert worker.rebuild() == "started"
        assert worker.wait_idle()
        assert worker._rebuilding is False
        assert [db.get_call(c)["map_status"] for c in ids] == ["placed"] * 3
        assert worker.rebuild() == "started"
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    assert len(db.incidents(hidden=True)) == 3


def test_the_catch_up_rests_while_whisper_is_busy_and_new_calls_go_first(tmp_path):
    from test_shutdown import log_calls, make_config
    db = Database(tmp_path / "calls.db")
    backlog = log_calls(db, 3)
    new = log_calls(db, 1, status="queued")[0]
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    worker.backlog_rest = 0
    worker.busy_pause_s = 0.6
    asked = []
    worker.busy = lambda: asked.append(1) or True
    done, first = [], threading.Event()

    def process(call_id):
        done.append((call_id, time.monotonic()))
        db.set_map_status(call_id, "placed")
        first.set()

    worker.process = process
    worker.start()
    try:
        assert first.wait(5)
        db.update_call(new, status="done", transcript="Engine 5 on location")
        submitted = time.monotonic()
        worker.submit(new)
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    order = [c for c, _ in done]
    times = dict(done)
    # The new call was placed during the rest, before the next call of the catch-up, and at once.
    assert order == [backlog[0], new, backlog[1], backlog[2]]
    assert times[new] - submitted < 0.4
    # Each call of the catch-up waited out the pause after the one before it.
    assert times[backlog[1]] - times[backlog[0]] >= 0.55
    assert times[backlog[2]] - times[backlog[1]] >= 0.55
    assert asked


def test_the_catch_up_rests_as_long_as_each_call_took(tmp_path):
    from test_shutdown import log_calls, make_config
    db = Database(tmp_path / "calls.db")
    backlog = log_calls(db, 3)
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    worker.busy = lambda: False
    done = []

    def process(call_id):
        time.sleep(0.25)
        done.append(time.monotonic())
        db.set_map_status(call_id, "placed")

    worker.process = process
    worker.start()
    try:
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    assert len(done) == len(backlog)
    # 0.25 s of work, then 0.25 s of rest, before the next one's 0.25 s.
    assert done[1] - done[0] >= 0.45 and done[2] - done[1] >= 0.45


def test_whisper_waiting_is_read_from_the_call_log(tmp_path):
    from test_shutdown import log_calls
    db = Database(tmp_path / "calls.db")
    log_calls(db, 2)
    assert db.transcriptions_waiting() is False
    log_calls(db, 1, status="queued")
    assert db.transcriptions_waiting() is True


def fts_segments(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*), SUM(LENGTH(block)) FROM calls_fts_data").fetchone()
    finally:
        conn.close()


def test_clearing_the_map_leaves_the_search_index_alone(tmp_path):
    from test_shutdown import log_calls
    path = tmp_path / "calls.db"
    db = Database(path)
    ids = log_calls(db, 30)
    for call_id in ids:
        db.set_map_status(call_id, "none")
    db.close()
    index = fts_segments(path)

    db = Database(path)
    db.clear_map()
    db.clear_map(int(time.time()) - DAY)
    assert db.calls_to_map() == ids
    db.close()
    assert fts_segments(path) == index          # not one call re-indexed

    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO calls_fts(calls_fts, rank) VALUES ('integrity-check', 1)")    # raises if not
    conn.close()
    db = Database(path)
    assert [c["id"] for c in db.search("Engine 7")] == [ids[7]]
    # The indexed text still follows a fixed transcript.
    db.update_call(ids[7], transcript="Ladder 9 on location")
    assert db.search("Engine 7") == [] and [c["id"] for c in db.search("Ladder")] == [ids[7]]
    db.close()


def test_an_older_call_log_gets_the_narrower_search_trigger(tmp_path):
    from test_shutdown import log_calls
    path = tmp_path / "calls.db"
    db = Database(path)
    ids = log_calls(db, 3)
    db.close()
    conn = sqlite3.connect(path)
    conn.executescript(
        "DROP TRIGGER calls_au; "
        "CREATE TRIGGER calls_au AFTER UPDATE ON calls BEGIN "
        "INSERT INTO calls_fts(calls_fts, rowid, transcript, talkgroup_label, talker_alias) "
        "VALUES ('delete', old.id, old.transcript, old.talkgroup_label, old.talker_alias); "
        "INSERT INTO calls_fts(rowid, transcript, talkgroup_label, talker_alias) "
        "VALUES (new.id, new.transcript, new.talkgroup_label, new.talker_alias); END;")
    conn.close()

    db = Database(path)
    db.close()
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'calls_au'").fetchone()[0]
    conn.close()
    assert "UPDATE OF transcript, talkgroup_label, talker_alias" in sql
    index = fts_segments(path)
    db = Database(path)
    for call_id in ids:
        db.set_map_status(call_id, "placed")
    db.clear_map()
    db.close()
    assert fts_segments(path) == index


def test_the_search_index_is_written_only_when_the_text_changes(tmp_path):
    from test_shutdown import log_calls
    path = tmp_path / "calls.db"
    db = Database(path)
    ids = log_calls(db, 10)
    db.close()
    index = fts_segments(path)

    db = Database(path)
    for call_id in ids:
        # Status, speaker, aviation and map updates, and the same text written again.
        db.update_call(call_id, status="done", error=None, speaker_kind="dispatch", air=None)
        db.set_map_status(call_id, "placed")
        call = db.get_call(call_id)
        db.update_call(call_id, transcript=call["transcript"], talkgroup_label=call["talkgroup_label"],
                       talker_alias=call["talker_alias"], corrected_at=int(time.time()))
    db.close()
    assert fts_segments(path) == index          # not one call re-indexed

    db = Database(path)
    db.update_call(ids[3], transcript="Truck 12 on location")
    db.update_call(ids[4], talker_alias="BATT CHIEF")
    db.close()
    assert fts_segments(path) != index
    db = Database(path)
    assert [c["id"] for c in db.search("Truck")] == [ids[3]]
    assert db.search("Engine 3") == []
    assert [c["id"] for c in db.search("Engine 5")] == [ids[5]]
    assert [c["id"] for c in db.search("CHIEF")] == [ids[4]]
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO calls_fts(calls_fts, rank) VALUES ('integrity-check', 1)")    # raises if not
    conn.close()


def test_a_call_log_with_the_trigger_of_t11_gets_the_same_text_check(tmp_path):
    from test_shutdown import log_calls
    path = tmp_path / "calls.db"
    db = Database(path)
    ids = log_calls(db, 3)
    db.close()
    conn = sqlite3.connect(path)
    conn.executescript(
        "DROP TRIGGER calls_au; "
        "CREATE TRIGGER calls_au AFTER UPDATE OF transcript, talkgroup_label, talker_alias ON calls BEGIN "
        "INSERT INTO calls_fts(calls_fts, rowid, transcript, talkgroup_label, talker_alias) "
        "VALUES ('delete', old.id, old.transcript, old.talkgroup_label, old.talker_alias); "
        "INSERT INTO calls_fts(rowid, transcript, talkgroup_label, talker_alias) "
        "VALUES (new.id, new.transcript, new.talkgroup_label, new.talker_alias); END;")
    conn.close()

    Database(path).close()
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'calls_au'").fetchone()[0]
    conn.close()
    assert "WHEN old.transcript IS NOT new.transcript" in sql
    index = fts_segments(path)
    db = Database(path)
    db.update_call(ids[0], transcript="Engine 0 on location")
    db.close()
    assert fts_segments(path) == index


def test_an_update_to_the_map_rebuilds_only_the_recent_calls_once(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    old = log_call(db, FIRE, now - 90 * DAY)
    recent = log_call(db, CRASH, now - DAY)
    worker.process(old)
    worker.process(recent)
    [_, fire] = db.incidents(hidden=True)
    db.close()
    conn = sqlite3.connect(tmp_path / "calls.db")
    conn.execute(f"PRAGMA user_version = {MAP_VERSION - 1}")
    conn.commit()
    conn.close()

    # Opening the call log changes nothing yet: the map worker does it, for the recent calls only.
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    assert db.map_outdated() and len(db.incidents(hidden=True)) == 2
    worker.backlog_rest = 0
    worker.start()
    try:
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    assert not db.map_outdated()
    incidents = db.incidents(hidden=True)
    assert len(incidents) == 2 and fire["id"] in [i["id"] for i in incidents]
    assert db.get_call(recent)["map_status"] == "placed"
    db.close()

    db = Database(tmp_path / "calls.db")
    assert not db.map_outdated()                # only once
    db.close()


def test_a_new_call_log_needs_no_rebuild(tmp_path):
    db = Database(tmp_path / "calls.db")
    assert not db.map_outdated()
    db.close()


# ---- review of T11: the window goes first, placement stays in order, no race


def run_backlog(worker):
    """Places the backlog, then the older calls, as the worker thread does, in this thread."""
    while worker._backlog or worker._older:
        stream, calls = ("backlog", worker._backlog) if worker._backlog else ("older", worker._older)
        generation = worker._generation
        worker._doing = stream
        worker._place(calls.popleft(), stream, generation)
        worker._finish(stream, generation)
        worker._doing = None


def log_at(db, t, transcript="Engine 1 on location"):
    call_id = db.insert_call({"call_time": t, "received_at": t, "talkgroup": "1",
                              "talkgroup_label": "Fire Dispatch", "audio_path": "x.mp3"})
    db.update_call(call_id, status="done", transcript=transcript)
    return call_id


def test_calls_never_placed_from_before_the_window_wait_for_the_recent_ones(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    # Left with no map status by an earlier full rebuild: older than the window, and lower ids.
    leftovers = [log_at(db, now - (100 - i) * DAY) for i in range(5)]
    placed = log_call(db, CRASH, now - 5 * DAY)
    worker.process(placed)
    waiting = log_at(db, now - 2 * DAY)
    assert not db.map_outdated()

    # At start (nothing outdated): the recent ones first, the older ones after them.
    worker._load_backlog()
    assert list(worker._backlog) == [waiting] and list(worker._older) == leftovers
    assert worker.progress.get("map")["total"] == 1       # fetch-places.bat waits for these only
    assert worker.progress.get("map-older")["total"] == 5

    # A rebuild puts the window first again.
    assert worker.rebuild() == "started"
    assert list(worker._backlog) == [placed, waiting] and list(worker._older) == leftovers
    assert db.incidents(hidden=True) == []


def test_the_worker_places_the_window_before_older_calls(tmp_path):
    from test_shutdown import make_config
    db = Database(tmp_path / "calls.db")
    now = int(time.time())
    old = [log_at(db, now - 90 * DAY + i) for i in range(3)]
    recent = [log_at(db, now - 3600 + i) for i in range(3)]
    worker = MapWorker(make_config(tmp_path), db, Streets(), None)
    worker.backlog_rest = 0
    worker.busy = lambda: False
    order = []
    worker.process = lambda call_id: (order.append(call_id), db.set_map_status(call_id, "none"))
    worker.start()
    try:
        assert worker.wait_idle()
    finally:
        assert worker.stop()
    assert order == recent + old
    assert db.calls_to_map() == []


def test_a_new_call_placed_ahead_of_the_backlog_is_looked_at_again_after_it(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    dispatch = log_call(db, "Engine 41 respond to Route 22 at Freemansburg Ave for an MVA", now - 600)
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", now - 300)
    worker._load_backlog()                              # e.g. left by the update restart
    assert list(worker._backlog) == [dispatch, on_scene]

    # New, and placed during the backlog's rest: its incident isn't there yet.
    update = log_call(db, "Engine 41 to County, we have one patient, no entrapment", now)
    worker._place(update, None)
    assert db.get_call(update)["map_status"] == "none"

    run_backlog(worker)
    [incident] = db.incidents(hidden=True)
    assert [c["id"] for c in incident["calls"]] == [dispatch, on_scene, update]
    assert db.get_call(update)["map_status"] == "follow-up"
    assert worker._rebuilding is False and not worker._revisit


def test_new_calls_during_a_rebuild_dont_change_what_older_calls_join(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    dispatch = log_call(db, "Engine 41 respond to Route 22 at Freemansburg Ave for an MVA", now - 2 * DAY)
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", now - 2 * DAY + 300)
    worker.process(dispatch)
    worker.process(on_scene)
    assert db.get_call(on_scene)["map_status"] == "follow-up"

    assert worker.rebuild() == "started"
    # Engine 41 is sent somewhere else now, between two backlog calls.
    fire = log_call(db, "Engine 41 respond to North 3rd and Northampton for a structure fire", now)
    gen = worker._generation
    worker._place(worker._backlog.popleft(), "backlog", gen)
    worker._place(fire, None)
    run_backlog(worker)

    assert db.get_call(on_scene)["map_status"] == "follow-up"
    crash = next(i for i in db.incidents(hidden=True) if i["nature"] == "MVA")
    assert [c["id"] for c in crash["calls"]] == [dispatch, on_scene]
    # Once done, new calls know what the backlog heard, and what they heard themselves stays.
    assert worker._released["engine 41"][0] == now


def test_a_second_request_while_the_worker_runs_carries_on(tmp_path, monkeypatch):
    from test_shutdown import log_calls, make_config
    db = Database(tmp_path / "calls.db")
    log_calls(db, 60)
    streets = Streets()
    streets._stamp = 1
    worker = MapWorker(make_config(tmp_path), db, streets, None)
    worker.backlog_rest = 0
    # Asking whether Whisper is busy takes a moment (it waits for the call log), between two calls.
    worker.busy = lambda: time.sleep(0.02) or False

    def process(call_id):
        time.sleep(0.003)
        db.set_map_status(call_id, "none")

    worker.process = process
    slow = db.calls_to_map

    def calls_to_map(**kw):
        time.sleep(0.3)         # a scan of a big call log; the worker finishes calls meanwhile
        return slow(**kw)

    worker.start()
    try:
        time.sleep(0.1)
        monkeypatch.setattr(db, "calls_to_map", calls_to_map)
        streets._stamp = 2                              # a new street list
        assert worker.rebuild() == "started"
        assert worker._rebuilding
        assert worker.rebuild() == "running"            # the same list again
        assert worker.wait_idle()
        assert worker._rebuilding is False
    finally:
        assert worker.stop()


# ---- second review of T11


MVA = "Engine 41 respond to Route 22 at Freemansburg Ave for an MVA"


def statuses(db, *ids):
    return [db.get_call(c)["map_status"] for c in ids]


def test_a_call_looked_at_again_hears_what_the_new_calls_heard(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    crash = log_call(db, MVA, now - 600)
    worker._load_backlog()
    assert list(worker._backlog) == [crash]
    # New calls while the backlog waits: Engine 41 is sent to a fire, clears from it, then talks.
    fire = log_call(db, "Engine 41 respond North 3rd and Northampton for a structure fire", now - 60)
    available = log_call(db, "Engine 41 available", now - 30)
    later = log_call(db, "Engine 41 on location", now)
    for call_id in (fire, available, later):
        worker._place(call_id)
    assert worker._revisit == {later}

    run_backlog(worker)
    # As in time order: the unit had cleared from the fire, so its next call joins neither incident.
    assert statuses(db, crash, fire, available, later) == ["placed", "placed", "follow-up", "none"]
    by_nature = {i["nature"]: [c["id"] for c in i["calls"]] for i in db.incidents(hidden=True)}
    assert by_nature == {"MVA": [crash], "Structure fire": [fire, available]}
    assert worker._heard == {"live": [], "backlog": []}


def test_calls_waiting_to_be_looked_at_again_survive_a_restart(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    crash = log_call(db, MVA, now - 600)
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", now - 300)
    worker._load_backlog()
    update = log_call(db, "Engine 41 to County, we have one patient, no entrapment", now)
    worker._place(update)
    assert worker._revisit == {update}
    assert worker.stop()
    assert db.get_call(update)["map_status"] is None        # the next start looks at it

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [crash, on_scene, update]
    run_backlog(worker)
    [incident] = worker.db.incidents(hidden=True)
    assert [c["id"] for c in incident["calls"]] == [crash, on_scene, update]


def test_never_placed_calls_across_the_window_line_end_up_together(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    cut = int(time.time()) - 30 * DAY
    crash = log_call(db, MVA, cut - 300)                    # just before the line: an older call
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", cut + 120)
    unrelated = log_call(db, "Engine 7 available", cut + 5 * 3600)
    worker._load_backlog()
    assert list(worker._backlog) == [on_scene, unrelated] and list(worker._older) == [crash]

    run_backlog(worker)
    assert statuses(db, crash, on_scene) == ["placed", "follow-up"]
    [incident] = db.incidents(hidden=True)
    assert [c["id"] for c in incident["calls"]] == [crash, on_scene]
    assert worker._edge is None and worker._heard == {"live": [], "backlog": []}


def test_a_restart_before_the_older_calls_are_done_keeps_the_calls_at_the_line(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    cut = int(time.time()) - 30 * DAY
    crash = log_call(db, MVA, cut - 300)
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", cut + 120)
    worker._load_backlog()
    worker._place(worker._backlog.popleft(), "backlog", worker._generation)
    assert db.get_call(on_scene)["map_status"] == "none"
    assert worker.stop()
    # Back to not looked at: the next start places it in time order, after the crash.
    assert db.calls_to_map() == [crash, on_scene]


def test_the_backlog_scan_uses_its_own_index(tmp_path):
    import sqlite3
    db = Database(tmp_path / "calls.db")
    db.close()
    conn = sqlite3.connect(tmp_path / "calls.db")
    for where in ("call_time >= 1", "call_time < 1"):
        plan = " ".join(row[-1] for row in conn.execute(
            f"EXPLAIN QUERY PLAN SELECT id FROM calls WHERE status = 'done' AND map_status IS NULL AND {where} "
            "ORDER BY id"))
        assert "calls_unmapped" in plan, plan
    conn.close()


# ---- T12: restarts while the map is placed again give the same map as placing the calls in time order


def outcome(db, ids):
    """Each call's map status, and the calls of each incident."""
    return ({c: db.get_call(c)["map_status"] for c in ids},
            sorted([c["id"] for c in i["calls"]] for i in db.incidents(hidden=True)))


def in_time_order(tmp_path, gazetteer, db, ids):
    """outcome() when the same calls (every call of the log, by id) are placed one by one in time order, in a
    call log of their own."""
    folder = tmp_path / "in-time-order"
    folder.mkdir()
    worker = make_worker(folder, gazetteer)
    calls = [db.get_call(c) for c in ids]
    for call in calls:
        assert log_call(worker.db, call["transcript"], call["call_time"], call["talker_alias"],
                        call["talkgroup_label"]) == call["id"]
    for call in sorted(calls, key=lambda c: (c["call_time"], c["id"])):
        worker.process(call["id"])
    return outcome(worker.db, ids)


def test_a_call_looked_at_again_after_a_restart_hears_the_calls_placed_before_it(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    crash = log_call(db, MVA, now - 600)
    worker._load_backlog()
    # New calls while the backlog waits: Engine 41 is sent to a fire, clears from it, then talks.
    fire = log_call(db, "Engine 41 respond North 3rd and Northampton for a structure fire", now - 60)
    available = log_call(db, "Engine 41 available", now - 30)
    later = log_call(db, "Engine 41 on location", now)
    for call_id in (fire, available, later):
        worker._place(call_id)
    assert worker._revisit == {later}
    # The transcriber restarts before the backlog is done: the call waits in the call log.
    assert worker.stop()
    assert statuses(db, later) == [None]

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [crash, later]
    run_backlog(worker)
    ids = [crash, fire, available, later]
    # The unit had cleared from the fire (a call placed before the restart), so its next call joins nothing.
    assert statuses(worker.db, later) == ["none"]
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)


def test_a_restart_in_the_middle_of_the_backlog_keeps_what_the_placed_calls_said(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    t = int(time.time()) - 2 * DAY
    crash = log_call(db, MVA, t)
    available = log_call(db, "Engine 41 available", t + 300)
    later = log_call(db, "Engine 41 on location", t + 600)
    worker._load_backlog()
    generation = worker._generation
    for _ in range(2):
        worker._place(worker._backlog.popleft(), "backlog", generation)
    assert worker.stop()

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [later]
    run_backlog(worker)
    ids = [crash, available, later]
    assert statuses(worker.db, *ids) == ["placed", "follow-up", "none"]
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)


def test_a_restart_in_the_middle_of_the_older_calls_keeps_what_the_placed_calls_said(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    t = int(time.time()) - 45 * DAY         # never placed, from before the window
    crash = log_call(db, MVA, t)
    available = log_call(db, "Engine 41 available", t + 300)
    later = log_call(db, "Engine 41 on location", t + 600)
    worker._load_backlog()
    assert list(worker._backlog) == [] and list(worker._older) == [crash, available, later]
    generation = worker._generation
    for _ in range(2):
        worker._place(worker._older.popleft(), "older", generation)
    assert worker.stop()

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._older) == [later]
    run_backlog(worker)
    ids = [crash, available, later]
    assert statuses(worker.db, *ids) == ["placed", "follow-up", "none"]
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)


def test_a_long_backlog_hears_the_call_log_once_and_matches_time_order(tmp_path, gaz):
    # Several units and channels over a few hours, with a restart after every few calls: each run hears the
    # call log only from where it last heard it (_hear_log), and the map is the same as in time order.
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    t = int(time.time()) - 3 * DAY
    script = [(0, MVA), (240, "Engine 41 on location, two cars"), (600, "Engine 41 available"),
              (900, "Engine 41 on location"), (1500, FIRE), (1800, "Engine 41 on location, smoke showing"),
              (2400, "Medic 7 respond Route 22 at Freemansburg Ave"), (2700, "Medic 7 on location"),
              (4000, "Engine 41 available"), (4300, "Engine 41 on location"), (6000, "Medic 7 available"),
              (6200, "Medic 7 on location")]
    ids = [log_call(db, text, t + offset) for offset, text in script]
    runs = []
    while True:
        worker = make_worker(tmp_path, gaz)
        worker._load_backlog()
        if not worker._backlog:
            break
        heard, between = [], worker.db.placed_calls_between
        worker.db.placed_calls_between = lambda a, b, heard=heard, between=between: (
            heard.append((a, b)) or between(a, b))
        generation = worker._generation
        for _ in range(min(3, len(worker._backlog))):
            worker._place(worker._backlog.popleft(), "backlog", generation)
        assert worker.stop()
        runs.append(heard)
    assert len(runs) == 4
    for heard in runs:
        # The first call of a run looks back over the whole join span; each next one only from the call before.
        assert heard[0][1] - heard[0][0] == worker._span()
        assert all(a == b_before for (_, b_before), (a, _) in zip(heard, heard[1:]))
    assert outcome(db, ids) == in_time_order(tmp_path, gaz, db, ids)


def place_at_the_line(db, worker, cut):
    """Engine 41 sent to a crash just after the window line, available, then on location again: placed, in time
    order, by an earlier run."""
    ids = [log_call(db, MVA, cut + 600), log_call(db, "Engine 41 available", cut + 900),
           log_call(db, "Engine 41 on location", cut + 1200)]
    for call_id in ids:
        worker.process(call_id)
    assert statuses(db, *ids) == ["placed", "follow-up", "none"]
    return ids


def test_the_window_line_check_leaves_calls_an_earlier_run_placed(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    cut = int(time.time()) - 30 * DAY
    ids = place_at_the_line(db, worker, cut)
    # One old call never placed (its transcript fixed by hand just before a restart, say).
    old = log_call(db, "Engine 7 available", cut - 50 * DAY)

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [] and list(worker._older) == [old]
    assert worker._edge is None         # nothing that old changes what the calls at the line join
    run_backlog(worker)
    ids.append(old)
    assert statuses(worker.db, ids[2]) == ["none"]
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)


def test_a_restart_with_older_calls_left_leaves_calls_an_earlier_run_placed(tmp_path, gaz):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    cut = int(time.time()) - 30 * DAY
    ids = place_at_the_line(db, worker, cut)
    old = log_call(db, "Engine 7 available", cut - 300)     # never placed, just before the line

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [] and list(worker._older) == [old] and worker._edge is not None
    assert worker.stop()
    # This run placed nothing at the line, so nothing there is to be looked at again.
    assert statuses(db, ids[2]) == ["none"]

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [] and list(worker._older) == [old]
    run_backlog(worker)
    ids.append(old)
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)


def test_calls_waiting_to_be_looked_at_again_survive_a_stop_that_gives_up_waiting(tmp_path, gaz, caplog):
    worker = make_worker(tmp_path, gaz)
    db = worker.db
    now = int(time.time())
    crash = log_call(db, MVA, now - 600)
    on_scene = log_call(db, "Engine 41 on location, two cars, one rollover", now - 300)
    worker._load_backlog()
    update = log_call(db, "Engine 41 to County, we have one patient, no entrapment", now - 60)
    worker._place(update)
    assert worker._revisit == {update}

    # A new call is in hand (a slow online lookup, say) when the transcriber stops, and outlasts the wait.
    slow = log_call(db, "Medic 7 on location", now)
    place, started, release = worker.process, threading.Event(), threading.Event()

    def process(call_id):
        if call_id == slow:
            started.set()
            assert release.wait(10)
        place(call_id)

    worker.process = process
    worker._rest_until = time.monotonic() + 60          # the backlog waits out its rest
    worker.start()
    worker.submit(slow)
    assert started.wait(5)
    try:
        assert worker.stop(timeout=0.2) is False
    finally:
        release.set()
    worker._thread.join(5)
    assert not worker._thread.is_alive()
    # Left for the next start by the worker once the call in hand was done, before the call log is closed.
    assert statuses(db, update) == [None]
    db.close()
    assert [r for r in caplog.records if r.levelno >= 40] == []

    worker = make_worker(tmp_path, gaz)
    worker._load_backlog()
    assert list(worker._backlog) == [crash, on_scene, update]
    run_backlog(worker)
    ids = [crash, on_scene, update, slow]
    assert statuses(worker.db, update) == ["follow-up"]
    assert outcome(worker.db, ids) == in_time_order(tmp_path, gaz, worker.db, ids)
