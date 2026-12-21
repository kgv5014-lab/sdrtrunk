"""Second look: unsure calls run through Whisper again at night with hints from the calls around them.

Whisper and Ollama are stand-ins, the calls are invented, everything is in a temporary folder, no model is
loaded and no thread is left running.
"""

import json
import math
import shutil
import sqlite3
import threading
import time
import tomllib
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdrtrunk_transcriber import audio
from sdrtrunk_transcriber.backends import Backend, Transcript
from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config, _apply, load_config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.hints import LearnedHints
from sdrtrunk_transcriber.places import PlaceBook
from sdrtrunk_transcriber.second_look import (PASS, SecondLook, decide, echoes, hindsight_terms, keeps_names,
                                              page_view, undo, with_incident, with_previous)
from sdrtrunk_transcriber.selfcheck import FIXED, UNSURE
from sdrtrunk_transcriber.server import create_app
from sdrtrunk_transcriber.worker import PROMPT_LIMIT, TranscriptionWorker

ROOT = Path(__file__).resolve().parents[1]
GARBLED = Transcript("Engine 9711 to Zebulon Street", -1.1)
CLEAN = Transcript("Engine 2011 to Northampton Street", -0.4)
PLACES_EXTRA = "Northampton Street,street,Easton,,yes,80,,manual\n"
CODES = ("type,code,meaning,applies_to,prompt,source\n"
         "station,20,Easton,fire,,\n"
         "unit-suffix,11-19,Engine,fire,,\n")


def write_places(path: Path):
    shutil.copy(ROOT / "places.example.csv", path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(PLACES_EXTRA)


@pytest.fixture
def placebook(tmp_path):
    write_places(tmp_path / "places.csv")
    return PlaceBook(tmp_path / "places.csv")


@pytest.fixture
def codebook(tmp_path):
    (tmp_path / "codes.csv").write_text(CODES, encoding="utf-8")
    return CodeBook(tmp_path / "codes.csv")


class Hindsight(Backend):
    """Garbled unless a careful try's prompt names Engine 2011 (a hint only a later call gives)."""
    name = "fake"
    careful_retry = True

    def __init__(self, good=CLEAN):
        self.good = good
        self.prompts = []
        self.on_careful = None     # called inside a careful try (a hand fix or a live call meanwhile)

    def transcribe(self, samples, prompt, careful=False):
        self.prompts.append((prompt, careful))
        if careful and self.on_careful:
            self.on_careful()
        return self.good if "Engine 2011" in (prompt or "") and careful else GARBLED


class FakeOllama:
    def __init__(self, pick):
        self.pick = pick
        self.asked = []

    def ask(self, prompt, schema, system=None):
        self.asked.append(prompt)
        if self.pick is None:
            raise ConnectionError("refused")
        return {"pick": self.pick, "reason": "matches the next call"}


def wobble(seconds=4.0):
    """A wobbling tone, so the tone remover leaves it as "speech"."""
    rate = audio.WHISPER_RATE
    t = np.arange(int(seconds * rate)) / rate
    return (0.3 * np.sin(2 * math.pi * (300 + 200 * np.sin(2 * math.pi * 3 * t)) * t)).astype(np.float32)


BASE = {"talkgroup": "10000", "talkgroup_label": "Fire Dispatch", "talkgroup_group": "Fire"}


def unsure_call_with_neighbours(db: Database, data: Path, now: int, start_worker) -> int:
    """An unsure call (both live tries garbled), a call just before it and one a minute later that says the
    street clearly and was placed on the map."""
    (data / "calls").mkdir(parents=True, exist_ok=True)
    (data / "calls" / "1.wav").write_bytes(audio.to_wav_bytes(wobble()))
    call_id = db.insert_call({**BASE, "received_at": now, "call_time": now, "audio_path": "calls/1.wav"})
    start_worker(call_id)
    assert db.get_call(call_id)["check_status"] == UNSURE
    earlier = db.insert_call({**BASE, "received_at": now - 60, "call_time": now - 60, "audio_path": "calls/0.wav"})
    db.update_call(earlier, status="done", transcript="Station 20 respond, Fire Dispatch copy")
    later = db.insert_call({**BASE, "received_at": now + 60, "call_time": now + 60, "audio_path": "calls/2.wav"})
    db.update_call(later, status="done", transcript="Engine 2011 on location, Northampton Street")
    db.add_call_place({"call_id": later, "incident_id": None, "kind": "address", "heard": "Northampton Street",
                       "label": "100 Northampton Street, Easton", "lat": 40.69, "lon": -75.21, "precision": "street"})
    return call_id


@pytest.fixture
def setup(tmp_path, placebook, codebook):
    config = Config()
    config.base_dir = tmp_path
    config.data_path.mkdir(parents=True)
    db = Database(config.data_path / "calls.db")
    backend = Hindsight()
    worker = TranscriptionWorker(config, db, lambda _c: backend, codebook, placebook)

    def start(_call_id):
        worker.start()
        assert worker.wait_idle()

    call_id = unsure_call_with_neighbours(db, config.data_path, int(time.time()) - 3600, start)
    yield config, db, worker, backend, call_id
    assert worker.stop()
    db.close()


def second_look_rows(db, call_id):
    return [v for v in db.versions(call_id) if v["pass"] == PASS]


# ---- pure functions

def test_hindsight_terms_nearest_last():
    call = {"call_time": 1000}
    around = [
        {"call_time": 100, "transcript": "Medic 2081 responding", "places": "5 Oak Lane, Easton"},
        {"call_time": 1060, "transcript": "Engine 2011 on location", "places": "100 Northampton Street, Easton"},
    ]
    terms = hindsight_terms(call, around, 200)
    assert terms[-2:] == ["Northampton Street", "Engine 2011"]
    assert terms.index("Oak Lane") < terms.index("Northampton Street")
    # Too little room: the furthest calls' terms go first.
    assert hindsight_terms(call, around, 32) == ["Northampton Street", "Engine 2011"]


def test_with_previous_keeps_the_last_words_whole():
    terms = [f"Street {i}" for i in range(200)]
    prompt = with_previous(terms, "County, Engine 2011 responding to Northampton Street")
    assert prompt.endswith("County, Engine 2011 responding to Northampton Street")
    assert len(prompt) <= PROMPT_LIMIT
    assert with_previous([], "copy") == "copy"


def test_second_look_adds_the_incidents_calls():
    around = [{"id": 5, "call_time": 100, "transcript": "copy", "talker_alias": None, "places": None}]
    incident = [
        {"id": 7, "call_time": 50, "transcript": "Engine 2011 to 1234 Main Street", "talker_alias": None,
         "label": "1234 Main Street, Easton"},
        {"id": 7, "call_time": 50, "transcript": "Engine 2011 to 1234 Main Street", "talker_alias": None,
         "label": "Main Street & 3rd Street, Easton"},
        {"id": 9, "call_time": 120, "transcript": "on scene", "talker_alias": None, "label": None},
    ]
    merged = with_incident(around, incident, call_id=9)
    assert [c["id"] for c in merged] == [7, 5]
    assert merged[0]["places"] == "1234 Main Street, Easton|Main Street & 3rd Street, Easton"


def test_decide():
    current = {"text": "a", "problems": ["x", "y"], "confidence": -1.0}
    same = {"text": "b", "problems": ["x", "z"], "confidence": -0.98}
    surer = {"text": "b", "problems": ["x", "z"], "confidence": -0.5}
    better = {"text": "c", "problems": [], "confidence": -0.9}
    # Without Ollama the careful retry's own rule: fewer problems, or as few and Whisper clearly surer.
    assert decide(current, [same], None) is None
    assert decide(current, [surer], None) is surer
    assert decide(current, [same, better], None) is better
    # Ollama may pick a version with as few problems; 1 is the call log's own.
    assert decide(current, [same], 2) is same
    assert decide(current, [same], 1) is None
    assert decide(current, [same], 7) is None
    # Ollama picking a tie needs Whisper at least as sure.
    current = {"text": "a", "problems": ["x"], "confidence": -0.5}
    assert decide(current, [{"text": "b", "problems": ["y"], "confidence": -0.9}], 2) is None


def test_a_try_that_drops_the_unknown_street_does_not_win(placebook, codebook):
    """E2 A13 (T21): a try must not win by leaving out a misheard street, nor a known one, with or without
    Ollama."""
    from sdrtrunk_transcriber.selfcheck import SelfCheck
    check = SelfCheck(Config(), placebook, codebook)
    fire = ("Fire Dispatch", "Fire")
    first = "Engine 2011 to Zebulon Street"
    current = {"text": first, "confidence": -0.9, "problems": check.problems(first, -0.9, 4.0, *fire)}
    assert current["problems"] == ["Whisper unsure", 'unknown street "Zebulon Street"']
    dropped = {"text": "Engine 2011 to the scene", "confidence": -0.3, "problems": []}
    assert not keeps_names(current, dropped)
    assert decide(current, [dropped], None) is None
    assert decide(current, [dropped], 2) is None
    # Heard as a street the list knows: a real fix.
    fixed = {"text": "Engine 2011 to Northampton Street", "confidence": -0.4, "problems": []}
    assert keeps_names(current, fixed) and decide(current, [dropped, fixed], None) is fixed
    # A known street left out never wins either.
    known = "Engine 9711 to Northampton Street"
    current = {"text": known, "confidence": -1.1, "problems": check.problems(known, -1.1, 4.0, *fire)}
    assert decide(current, [{"text": "Engine 2011 to the scene", "confidence": -0.2, "problems": []}], 2) is None


def test_echoes_of_the_calls_around():
    before = "Bath fire, 253 West Main Street in Bath for a smoky smell from the basement"
    assert echoes("County, 253 West Main Street in Bath", "County, Southampton County", [before])
    # Words the call log's version already had don't count, nor short names.
    assert not echoes("Engine 2011, 253 West Main Street", "253 West Main Street", [before])
    assert not echoes("Engine 2011 to West Main", "Engine 9711 to Zebulon", [before])


def test_window_wraps_past_midnight():
    config = Config()
    look = SecondLook(config, None, None)
    assert look.in_window(datetime(2026, 11, 21, 2))
    assert not look.in_window(datetime(2026, 11, 21, 5))
    assert not look.in_window(datetime(2026, 11, 21, 0, 59))
    config.second_look.start_hour, config.second_look.end_hour = 23, 3
    assert look.in_window(datetime(2026, 11, 21, 23)) and look.in_window(datetime(2026, 11, 21, 0))
    assert not look.in_window(datetime(2026, 11, 21, 12))


def test_page_view_leaves_out_what_undo_puts_back():
    note = {"at": 1, "changed": True, "how": "hints from the calls around", "picked_by": "ollama", "reason": "r",
            "after": "new", "before": {"transcript": "old", "confidence": -1.0}}
    assert page_view(json.dumps(note)) == {"changed": True, "how": "hints from the calls around",
                                           "picked_by": "ollama", "reason": "r", "before_text": "old",
                                           "undone": None}
    assert page_view(None) is None and page_view("not json") is None and page_view("[1]") is None
    assert page_view(json.dumps({"at": 1, "changed": False}))["before_text"] is None


# ---- one call

def test_hint_from_a_later_call_fixes_it(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    changed = []
    look.on_changed = changed.append
    outcome = look.look(call_id)
    assert outcome["changed"] and outcome["how"] == "hints from the calls around"
    call = db.get_call(call_id)
    assert call["transcript"] == "Engine 2011 to Northampton Street"
    assert call["transcript_raw"] == "Engine 2011 to Northampton Street" and call["confidence"] == -0.4
    assert call["check_status"] == FIXED and call["check_notes"] is None
    # first_transcript is the live retry's alone (E2 A4 counts live retries by it).
    assert call["first_transcript"] is None
    note = json.loads(call["second_look"])
    assert note["changed"] and note["picked_by"] == "checks" and note["after"] == call["transcript"]
    assert note["before"]["transcript"] == "Engine 9711 to Zebulon Street"
    assert changed == [call_id]
    # Both tries kept, the chosen one marked.
    rows = second_look_rows(db, call_id)
    assert [r["how"] for r in rows] == ["hints from the calls around", "with the call before"]
    assert [r["kept"] for r in rows] == [1, 0]
    assert rows[0]["transcript"] == "Engine 2011 to Northampton Street" and rows[0]["problems"] is None
    # The "with the call before" try ended with the call before's words.
    assert backend.prompts[-1][0].endswith("Station 20 respond, Fire Dispatch copy")
    # Not looked at twice.
    assert db.second_look_candidates(0, int(time.time()), 10) == []


def test_learned_hints_are_not_counted_again_for_the_old_call(setup, monkeypatch):
    """Review F1: asked about the old call's time, LearnedHints counted the call log again (seconds each time)
    and once more for the next live call. The look uses the count made for now, and the hour's incidents of
    the old call's time."""
    config, db, worker, backend, call_id = setup
    now = int(time.time())
    for i in range(3):
        heard = db.insert_call({**BASE, "received_at": now - 600 - i, "call_time": now - 600 - i,
                                "audio_path": f"calls/m{i}.wav"})
        db.update_call(heard, status="done", transcript="Medic 2081 responding")
    learned = LearnedHints(config.data_path / "calls.db", config.hints)
    counted, asked = [], []
    build, active = learned._build_history, learned.active
    monkeypatch.setattr(learned, "_build_history", lambda when: counted.append(when) or build(when))
    monkeypatch.setattr(learned, "active", lambda when: asked.append(when) or active(when))
    worker.hints = learned
    context = (BASE["talkgroup_label"], BASE["talkgroup_group"])

    assert "Medic 2081" in worker.prompt_terms(*context, call={**BASE, "id": None, "call_time": time.time()})
    assert len(counted) == 1
    backend.prompts.clear()
    assert SecondLook(config, db, worker).look(call_id)["changed"]
    assert len(counted) == 1
    # Both tries still had the learned hints, and the incidents of the hour before the old call.
    assert len(backend.prompts) == 2 and all("Medic 2081" in prompt for prompt, _ in backend.prompts)
    assert db.get_call(call_id)["call_time"] in asked
    # The next live call finds the count still fresh.
    worker.prompt_terms(*context, call={**BASE, "id": None, "call_time": time.time()})
    assert len(counted) == 1


def test_a_count_made_by_the_look_stays_fresh_for_the_next_live_call(setup, monkeypatch):
    """Recheck N1: the look counted for the clock's time (a float), so a live call that started a few seconds
    before it (call_time in whole seconds) looked older than the count and counted again (4-9 s on the real
    call log). The look counts for the start of the newest call seen."""
    config, db, worker, backend, call_id = setup
    now = int(time.time())
    for i in range(3):
        heard = db.insert_call({**BASE, "received_at": now - 600 - i, "call_time": now - 600 - i,
                                "audio_path": f"calls/m{i}.wav"})
        db.update_call(heard, status="done", transcript="Medic 2081 responding")
    # A live call comes in (no learned hints yet, so nothing is counted for it).
    newest = db.insert_call({**BASE, "received_at": now - 30, "call_time": now - 30, "audio_path": "calls/1.wav"})
    worker.submit(newest)
    assert worker.wait_idle()
    worker.last_call_at = 0.0     # the radio has been quiet since
    learned = LearnedHints(config.data_path / "calls.db", config.hints)
    counted = []
    build = learned._build_history
    monkeypatch.setattr(learned, "_build_history", lambda when: counted.append(when) or build(when))
    worker.hints = learned
    context = (BASE["talkgroup_label"], BASE["talkgroup_group"])

    # Nothing counted yet: the look counts, for the newest call's start.
    assert SecondLook(config, db, worker).look(call_id)["changed"]
    assert counted == [now - 30]
    # A live call that started a few seconds before now finds that count fresh.
    terms = worker.prompt_terms(*context, call={**BASE, "id": None, "call_time": now - 5})
    assert "Medic 2081" in terms
    assert counted == [now - 30]


def test_the_look_counts_for_the_clock_before_any_call(setup, monkeypatch):
    config, db, worker, backend, call_id = setup
    learned = LearnedHints(config.data_path / "calls.db", config.hints)
    counted = []
    build = learned._build_history
    monkeypatch.setattr(learned, "_build_history", lambda when: counted.append(when) or build(when))
    worker.hints = learned
    before = time.time()
    worker._learned({**BASE, "call_time": int(before) - 3600}, later=True)
    assert len(counted) == 1 and counted[0] >= before


def test_learned_hints_off_gives_the_look_none(setup):
    config, db, worker, backend, call_id = setup
    config.hints.enabled = False
    worker.hints = LearnedHints(config.data_path / "calls.db", config.hints)
    assert worker._learned({**BASE, "call_time": time.time()}, later=True) == []


def test_undo_puts_everything_back(setup):
    config, db, worker, backend, call_id = setup
    was = db.get_call(call_id)
    SecondLook(config, db, worker).look(call_id)
    assert undo(db, call_id) == "undone"
    call = db.get_call(call_id)
    for column in ("transcript", "transcript_raw", "confidence", "check_status", "check_notes", "address_fix",
                   "first_transcript"):
        assert call[column] == was[column], column
    assert call["check_status"] == UNSURE
    note = json.loads(call["second_look"])
    assert note["undone"] and not note["changed"] and "before" not in note
    assert undo(db, call_id) == "nothing"
    # An undone call is never looked at again.
    assert db.second_look_candidates(0, int(time.time()), 10) == []


def test_undo_never_overwrites_a_hand_fix(setup):
    config, db, worker, backend, call_id = setup
    SecondLook(config, db, worker).look(call_id)
    db.update_call(call_id, transcript="Engine 2011 to Northampton St, by hand", corrected_at=int(time.time()))
    assert undo(db, call_id) == "changed since"
    assert db.get_call(call_id)["transcript"] == "Engine 2011 to Northampton St, by hand"
    assert undo(db, 999) == "nothing"


def test_ollama_can_keep_the_call_log_version(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    look.ollama = FakeOllama(1)
    outcome = look.look(call_id)
    assert not outcome["changed"] and outcome["picked"] == 1
    assert "Engine 2011 on location, Northampton Street" in look.ollama.asked[0]
    call = db.get_call(call_id)
    assert call["transcript"] == "Engine 9711 to Zebulon Street"
    note = json.loads(call["second_look"])
    assert note == {"at": note["at"], "changed": False}
    # The tries are kept all the same, none of them chosen.
    assert [r["kept"] for r in second_look_rows(db, call_id)] == [0, 0]


def test_ollama_picks_and_says_why(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    look.ollama = FakeOllama(2)
    assert look.look(call_id)["changed"]
    note = json.loads(db.get_call(call_id)["second_look"])
    assert note["picked_by"] == "ollama" and note["reason"] == "matches the next call"


def test_ollama_down_falls_back_to_the_checks(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    look.ollama = FakeOllama(None)
    assert look.look(call_id)["changed"]
    assert json.loads(db.get_call(call_id)["second_look"])["picked_by"] == "checks"


def test_fixed_by_hand_meanwhile_is_left_alone(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    backend.on_careful = lambda: db.update_call(call_id, transcript="Engine 2011 to Northampton St",
                                                corrected_at=int(time.time()))
    outcome = look.look(call_id)
    assert not outcome["changed"]
    call = db.get_call(call_id)
    assert call["transcript"] == "Engine 2011 to Northampton St" and call["second_look"] is None


def test_a_copy_of_the_next_call_is_never_used(setup):
    config, db, worker, backend, call_id = setup
    # Whisper writes out the later call's words, which pass every check.
    backend.good = Transcript("Engine 2011 on location, Northampton Street", -0.3)
    look = SecondLook(config, db, worker)
    look.ollama = FakeOllama(2)
    outcome = look.look(call_id)
    assert not outcome["changed"]
    assert look.ollama.asked == []
    assert db.get_call(call_id)["transcript"] == "Engine 9711 to Zebulon Street"


def test_preview_writes_nothing(setup):
    config, db, worker, backend, call_id = setup
    total = db._conn.total_changes
    outcome = SecondLook(config, db, worker).look(call_id, save=False)
    assert outcome["changed"] and outcome["after"] == "Engine 2011 to Northampton Street"
    assert db._conn.total_changes == total
    assert db.get_call(call_id)["second_look"] is None and second_look_rows(db, call_id) == []


# ---- the night loop

def night_clock(hour=2):
    return datetime.now().replace(hour=hour, minute=0, second=0).timestamp() + 86400


def test_run_once_only_in_the_window(setup):
    config, db, worker, backend, call_id = setup
    config.second_look.enabled = True
    config.second_look.min_age_minutes = 0
    config.second_look.max_age_hours = 100
    day = night_clock(14)
    look = SecondLook(config, db, worker, clock=lambda: day)
    assert not look.run_once()
    assert db.get_call(call_id)["second_look"] is None
    night = night_clock(2)
    look.clock = lambda: night
    assert look.run_once()
    assert db.get_call(call_id)["second_look"]
    assert not look.run_once()  # nothing left


def test_max_calls_a_night(setup):
    config, db, worker, backend, call_id = setup
    config.second_look.enabled = True
    config.second_look.min_age_minutes = 0
    config.second_look.max_age_hours = 100
    config.second_look.max_calls = 0
    night = night_clock(2)
    assert not SecondLook(config, db, worker, clock=lambda: night).run_once()
    assert db.get_call(call_id)["second_look"] is None


def test_gives_way_to_live_calls(setup):
    config, db, worker, backend, call_id = setup
    config.second_look.enabled = True
    config.second_look.min_age_minutes = 0
    config.second_look.max_age_hours = 100
    night = night_clock(2)
    look = SecondLook(config, db, worker, clock=lambda: night)
    # A call came in just now: the radio isn't quiet.
    worker.last_call_at = time.monotonic()
    assert not look.run_once()
    worker.last_call_at = 0.0
    # A call in hand.
    worker._busy = True
    assert not look.run_once()
    worker._busy = False
    assert db.get_call(call_id)["second_look"] is None

    # A live call arrives during the first try: the look stops before its second try, writes nothing and
    # isn't counted; the call is looked at again later.
    shutil.copy(config.data_path / "calls" / "1.wav", config.data_path / "calls" / "3.wav")
    live = db.insert_call({**BASE, "talkgroup": "30000", "received_at": int(night), "call_time": int(night),
                           "audio_path": "calls/3.wav"})

    def live_call():
        backend.on_careful = None
        worker.submit(live)

    backend.on_careful = live_call
    assert not look.run_once()
    assert worker.wait_idle()
    assert db.get_call(live)["status"] == "done"
    assert db.get_call(call_id)["second_look"] is None and second_look_rows(db, call_id) == []
    assert look._done_tonight == 0
    config.second_look.quiet_seconds = 0
    assert look.run_once()
    assert json.loads(db.get_call(call_id)["second_look"])["changed"]
    assert look._done_tonight == 1


def test_one_whisper_run_at_a_time(setup):
    """A live call that comes in while the second look is inside Whisper waits for that try to end."""
    config, db, worker, backend, call_id = setup
    running, most, order = [0], [0], []
    inside, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    real = backend.transcribe

    def counted(samples, prompt, careful=False):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        try:
            if threading.current_thread().name == "second-look-test":
                inside.set()
                release.wait(10)
            return real(samples, prompt, careful=careful)
        finally:
            with lock:
                running[0] -= 1
                order.append(threading.current_thread().name)

    backend.transcribe = counted
    look = SecondLook(config, db, worker)
    shutil.copy(config.data_path / "calls" / "1.wav", config.data_path / "calls" / "4.wav")
    live = db.insert_call({**BASE, "talkgroup": "40000", "received_at": int(time.time()),
                           "call_time": int(time.time()), "audio_path": "calls/4.wav"})
    thread = threading.Thread(target=look.look, args=(call_id,), name="second-look-test")
    thread.start()
    try:
        assert inside.wait(10)
        worker.submit(live)
        time.sleep(0.3)
        assert db.get_call(live)["status"] == "processing"    # waiting for Whisper
    finally:
        release.set()
        thread.join(10)
    assert worker.wait_idle()
    assert most[0] == 1
    assert order[0] == "second-look-test" and "transcriber" in order[1:]
    assert db.get_call(live)["status"] == "done"


def test_needs_the_self_check_and_careful_retries(tmp_path, placebook, codebook):
    class NoCareful(Backend):
        name = "fake"

        def transcribe(self, samples, prompt):
            return GARBLED

    for backend, self_check in ((NoCareful(), True), (Hindsight(), False)):
        folder = tmp_path / f"{type(backend).__name__}-{self_check}"
        config = Config()
        config.base_dir = folder
        config.self_check.enabled = self_check
        config.second_look.enabled = True
        config.second_look.min_age_minutes = 0
        config.second_look.max_age_hours = 100
        (config.data_path / "calls").mkdir(parents=True)
        db = Database(config.data_path / "calls.db")
        worker = TranscriptionWorker(config, db, lambda _c, b=backend: b, codebook, placebook)
        (config.data_path / "calls" / "1.wav").write_bytes(audio.to_wav_bytes(wobble()))
        call_id = db.insert_call({**BASE, "received_at": int(time.time()) - 3600,
                                  "call_time": int(time.time()) - 3600, "audio_path": "calls/1.wav"})
        worker.start()
        assert worker.wait_idle()
        db.update_call(call_id, check_status=UNSURE)
        night = night_clock(2)
        look = SecondLook(config, db, worker, clock=lambda: night)
        assert not look.run_once()
        assert db.get_call(call_id)["second_look"] is None
        assert worker.stop()
        db.close()


def test_thread_starts_and_stops(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    assert look.stop()          # never started
    look = SecondLook(config, db, worker)
    look.start()
    assert look._thread.is_alive()
    assert look.stop(5)
    assert not look._thread.is_alive()


# ---- the database

def test_old_call_logs_get_the_column_and_table(tmp_path):
    path = tmp_path / "calls.db"
    db = Database(path)
    call_id = db.insert_call({**BASE, "received_at": 1, "call_time": 1, "audio_path": "a.wav"})
    db.update_call(call_id, status="done", transcript="Engine 2011 on location")
    db.close()
    # A call log from before the second look.
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE call_versions")
    conn.execute("ALTER TABLE calls DROP COLUMN second_look")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.get_call(call_id)["transcript"] == "Engine 2011 on location"
    assert db.get_call(call_id)["second_look"] is None
    db.add_versions(call_id, "live", [{"how": "first try", "transcript": "a", "transcript_raw": "a",
                                       "confidence": -1.0, "problems": "Whisper unsure", "kept": False}], when=5)
    assert db.versions(call_id) == [{"id": 1, "call_id": call_id, "made_at": 5, "pass": "live", "how": "first try",
                                     "transcript": "a", "transcript_raw": "a", "confidence": -1.0,
                                     "problems": "Whisper unsure", "kept": 0}]
    db.close()
    # Opened again: nothing added twice, nothing lost.
    db = Database(path)
    assert len(db.versions(call_id)) == 1
    db.close()


def test_candidates_leave_out_what_they_must(tmp_path):
    db = Database(tmp_path / "calls.db")

    def unsure(**values):
        call_id = db.insert_call({**BASE, "received_at": 100, "call_time": values.pop("call_time", 100),
                                  "audio_path": "a.wav"})
        db.update_call(call_id, **{"status": "done", "transcript": "Engine 9711", "check_status": UNSURE, **values})
        return call_id

    first = unsure(call_time=90)
    wanted = unsure()
    unsure(corrected_at=200)
    unsure(air="aviation")
    unsure(audio_deleted_at=200)
    unsure(second_look='{"changed": false}')
    unsure(check_status=FIXED)
    unsure(check_status="ok")
    unsure(transcript="")
    unsure(status="failed")
    unsure(call_time=10)
    unsure(call_time=500)
    assert db.second_look_candidates(50, 200, 10) == [first, wanted]
    assert db.second_look_candidates(50, 200, 1) == [first]
    db.close()


def test_calls_around_with_place_labels(tmp_path):
    db = Database(tmp_path / "calls.db")
    ids = []
    for when, text, tg in ((100, "a", "1"), (150, "b", "1"), (160, "", "1"), (170, "c", "2"), (900, "d", "1"),
                           (200, "e", "1")):
        call_id = db.insert_call({**BASE, "talkgroup": tg, "received_at": when, "call_time": when,
                                  "audio_path": "a.wav"})
        db.update_call(call_id, status="done", transcript=text)
        ids.append(call_id)
    for label in ("1 Main Street, Easton", "Main Street & 3rd Street, Easton"):
        db.add_call_place({"call_id": ids[1], "incident_id": None, "kind": "address", "heard": "main",
                           "label": label, "lat": 40.6, "lon": -75.2, "precision": "street"})
    around = db.calls_around("1", 150, 60, 60, ids[1])
    assert [c["id"] for c in around] == [ids[0], ids[5]]
    around = db.calls_around("1", 120, 60, 60, ids[0])
    assert around == [{"id": ids[1], "call_time": 150, "transcript": "b", "talker_alias": None,
                       "places": "1 Main Street, Easton|Main Street & 3rd Street, Easton"}]
    db.close()


def test_update_call_if(tmp_path):
    db = Database(tmp_path / "calls.db")
    call_id = db.insert_call({**BASE, "received_at": 1, "call_time": 1, "audio_path": "a.wav"})
    db.update_call(call_id, status="done", transcript="old")
    assert not db.update_call_if(call_id, "other", transcript="new")
    assert db.update_call_if(call_id, "old", transcript="new")
    db.update_call(call_id, corrected_at=5)
    assert not db.update_call_if(call_id, "new", transcript="newer")
    assert db.get_call(call_id)["transcript"] == "new"
    db.close()


# ---- config

def test_config_section(tmp_path):
    assert Config().second_look.enabled is False
    keys = {"enabled": "true", "start_hour": "23", "end_hour": "3", "max_calls": "50", "min_age_minutes": "10",
            "max_age_hours": "12", "neighbor_minutes": "5", "previous_minutes": "1", "hint_chars": "150",
            "context_calls": "2", "quiet_seconds": "20", "ollama": "false", "ollama_timeout_s": "30.0"}
    path = tmp_path / "config.toml"
    path.write_text("[second_look]\n" + "".join(f"{k} = {v}\n" for k, v in keys.items()), encoding="utf-8")
    s = load_config(path).second_look
    assert (s.enabled, s.start_hour, s.end_hour, s.max_calls, s.quiet_seconds, s.ollama) == (True, 23, 3, 50, 20, False)
    path.write_text("[second_look]\nnight_owl = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="night_owl"):
        load_config(path)
    # The example config has every key, and it is off there.
    with open(ROOT / "config.example.toml", "rb") as f:
        example = tomllib.load(f)["second_look"]
    assert set(example) == set(keys) and example["enabled"] is False
    section = Config().second_look
    _apply(section, example, "second_look")
    assert section.max_calls == 300 and (section.start_hour, section.end_hour) == (1, 5)


# ---- the server and the call log page

def server_config(tmp_path, enabled: bool) -> Config:
    config = Config()
    config.base_dir = tmp_path
    config.map.online_lookup = False
    config.second_look.enabled = enabled
    config.recordings.max_age_days = 0
    config.recordings.max_total_gb = 0
    write_places(tmp_path / "places.csv")
    (tmp_path / "codes.csv").write_text(CODES, encoding="utf-8")
    return config


def test_off_by_default_in_the_server(tmp_path):
    """Off in config.toml it is still there (its loop idle), so the tray and the call log can switch it on."""
    config = server_config(tmp_path, enabled=False)
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        look = client.app.state.second_look
        assert look is not None and look._thread.is_alive()
        status = client.get("/api/second-look").json()
        assert (status["on"], status["why"], status["state"]) == (False, "config", "off")
    assert not look._thread.is_alive()


def test_not_there_without_the_self_check(tmp_path):
    config = server_config(tmp_path, enabled=True)
    config.self_check.enabled = False
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        assert client.app.state.second_look is None
        status = client.get("/api/second-look").json()
        assert status["available"] is False and not status["can_run"] and "self-check" in status["line"]
        refused = client.post("/api/second-look/run")
        assert refused.status_code == 409 and "self-check" in refused.json()["detail"]


def test_on_in_the_server_starts_and_stops(tmp_path):
    config = server_config(tmp_path, enabled=True)
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        look = client.app.state.second_look
        assert look is not None and look._thread.is_alive()
    assert not look._thread.is_alive()


def test_call_log_shows_it_and_undo_works(tmp_path):
    config = server_config(tmp_path, enabled=False)
    config.second_look.quiet_seconds = 0
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        app = client.app
        db = app.state.db

        def transcribe(call_id):
            app.state.worker.submit(call_id)
            assert app.state.worker.wait_idle()

        call_id = unsure_call_with_neighbours(db, config.data_path, int(time.time()) - 3600, transcribe)
        before = client.get("/api/calls").json()
        shown = next(c for c in before if c["id"] == call_id)
        assert shown["transcript"] == "Engine 9711 to Zebulon Street" and shown["second_look"] is None

        # The second look's write makes the next answer fresh (T20 keeps answers until anything changes).
        look = SecondLook(config, db, app.state.worker)
        assert look.look(call_id)["changed"]
        shown = next(c for c in client.get("/api/calls").json() if c["id"] == call_id)
        assert "Engine 2011" in shown["transcript"]
        assert shown["second_look"] == {"changed": True, "how": "hints from the calls around", "picked_by": "checks",
                                        "reason": None, "before_text": "Engine 9711 to Zebulon Street",
                                        "undone": None}

        response = client.post(f"/api/calls/{call_id}/second-look/undo")
        assert response.status_code == 200
        result = response.json()
        assert result["id"] == call_id and result["call"]["transcript"] == "Engine 9711 to Zebulon Street"
        assert result["call"]["second_look"]["undone"] and not result["call"]["second_look"]["changed"]
        assert "codes" in result["call"]
        # ...and Undo too.
        shown = next(c for c in client.get("/api/calls").json() if c["id"] == call_id)
        assert shown["transcript"] == "Engine 9711 to Zebulon Street" and shown["second_look"]["undone"]

        again = client.post(f"/api/calls/{call_id}/second-look/undo")
        assert again.status_code == 409 and again.json()["detail"] == "Nothing to undo"
        assert client.post("/api/calls/99999/second-look/undo").status_code == 404


class FakeMap:
    def __init__(self):
        self.submitted = []

    def submit(self, call_id):
        self.submitted.append(call_id)


def test_undo_and_the_map(tmp_path):
    """Review F2: after an Undo, a call the map couldn't place is looked at again from the old text; a call
    already on the map stays where it is (README: Not an incident under the call on the map takes it off)."""
    config = server_config(tmp_path, enabled=False)
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        db = client.app.state.db
        fake = client.app.state.map_worker = FakeMap()
        ids = {}
        for status in ("none", "placed"):
            call_id = db.insert_call({**BASE, "received_at": 1, "call_time": 1, "audio_path": "calls/x.wav"})
            note = {"at": 1, "changed": True, "how": "hints from the calls around", "picked_by": "checks",
                    "reason": None, "after": "night text",
                    "before": {"transcript": "old text", "transcript_raw": "old text", "confidence": -1.0,
                               "check_status": UNSURE, "check_notes": "Whisper unsure", "address_fix": None}}
            db.update_call(call_id, status="done", transcript="night text", second_look=json.dumps(note))
            db.set_map_status(call_id, status)
            ids[status] = call_id
            assert client.post(f"/api/calls/{call_id}/second-look/undo").status_code == 200
            assert db.get_call(call_id)["transcript"] == "old text"
        assert fake.submitted == [ids["none"]] and db.get_call(ids["none"])["map_status"] is None
        assert db.get_call(ids["placed"])["map_status"] == "placed"


def test_undo_after_a_hand_fix_is_refused(tmp_path):
    config = server_config(tmp_path, enabled=False)
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        db = client.app.state.db
        call_id = db.insert_call({**BASE, "received_at": 1, "call_time": 1, "audio_path": "calls/x.wav"})
        note = {"at": 1, "changed": True, "how": "hints from the calls around", "picked_by": "checks",
                "reason": None, "after": "night text",
                "before": {"transcript": "old text", "transcript_raw": "old text", "confidence": -1.0,
                           "check_status": UNSURE, "check_notes": "Whisper unsure", "address_fix": None}}
        db.update_call(call_id, status="done", transcript="night text", second_look=json.dumps(note))
        fixed = client.post(f"/api/calls/{call_id}/transcript", json={"text": "hand text", "learn": False})
        assert fixed.status_code == 200
        refused = client.post(f"/api/calls/{call_id}/second-look/undo")
        assert refused.status_code == 409
        assert refused.json()["detail"] == "Fixed by hand since the second look; nothing was changed"
        assert db.get_call(call_id)["transcript"] == "hand text"
