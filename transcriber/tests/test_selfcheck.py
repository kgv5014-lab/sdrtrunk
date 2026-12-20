"""Self-check: spotting garbled transcripts and keeping the better of two Whisper tries."""

import math
import shutil
import sqlite3
import time
from pathlib import Path

import numpy as np
import pytest

from sdrtrunk_transcriber import audio
from sdrtrunk_transcriber.backends import Backend, Transcript
from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.places import PlaceBook
from sdrtrunk_transcriber.selfcheck import (FIXED, OK, RETRY_MAX_TEMPERATURE, UNSURE, SelfCheck, better,
                                            capped_temperatures, loop_words, names, same_name)
from sdrtrunk_transcriber.worker import TranscriptionWorker

ROOT = Path(__file__).resolve().parents[1]
FIRE = ("Fire Dispatch", "Fire")


@pytest.fixture
def placebook(tmp_path):
    path = tmp_path / "places.csv"
    shutil.copy(ROOT / "places.example.csv", path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write("Northampton Street,street,Easton,,yes,80,,manual\n"
                "Nevin Avenue,street,Palmer Township,,,30,,manual\n"
                "Oak Lane,street,Easton,,,10,,manual\n")
    return PlaceBook(path)


@pytest.fixture
def codebook(tmp_path):
    path = tmp_path / "codes.csv"
    path.write_text("type,code,meaning,applies_to,prompt,source\n"
                    "station,20,Easton,fire,,\n"
                    "station,45,Palmer,fire,,\n"
                    "unit-suffix,11-19,Engine,fire,,\n"
                    "unit-suffix,81-89,Ambulance,ems,,\n", encoding="utf-8")
    return CodeBook(path)


@pytest.fixture
def checker(placebook, codebook):
    return SelfCheck(Config(), placebook, codebook)


def test_unknown_streets(placebook):
    assert placebook.unknown_streets("Engine 2011 to Northampton Street and Nevin Ave.") == []
    assert placebook.unknown_streets("crash at Northbampton Street near Oak Lane") == ["Northbampton Street"]
    # Everyday words that end in a street word are not street names.
    assert placebook.unknown_streets("we'll drive over, on the way, same road, Main Road") == []
    assert placebook.unknown_streets("I'll Drive") == ["I'll Drive"]
    assert PlaceBook(None).unknown_streets("Northbampton Street") == []


def test_unknown_units(codebook):
    assert codebook.unknown_units("Engine 2011 and Medic 4581 responding, Station 45", *FIRE) == []
    assert codebook.unknown_units("Engine 9711 responding", *FIRE) == ["Engine 9711"]
    # A station that exists but a unit number that is no unit type.
    assert codebook.unknown_units("Ladder 2077 on location", *FIRE) == ["Ladder 2077"]
    assert codebook.unknown_units("Station 77", *FIRE) == ["Station 77"]
    # Police talkgroups number cars differently; short numbers are left alone.
    assert codebook.unknown_units("Engine 9711", "Easton PD", "Police") == []
    assert codebook.unknown_units("Engine 9 and Medic 4", *FIRE) == []


def test_loop_words():
    assert loop_words("Engine 2011 on location") is None
    assert loop_words("go go go go") == "go"
    assert loop_words("copy that copy that copy that, thanks") == "copy that"
    assert loop_words("10-4, 10-4") is None


def test_problems(checker):
    assert checker.problems("Engine 2011 on location, Northampton Street", -0.3, 4.0, *FIRE) == []
    assert checker.problems("", -2.0, 4.0, *FIRE) == []
    assert checker.problems("Engine 9711 at Northbampton Street", -1.2, 4.0, *FIRE) == [
        "Whisper unsure", 'unknown street "Northbampton Street"', 'unknown unit "Engine 9711"']
    many = " ".join(["word"] * 12)
    assert "too many words for the call's length" in checker.problems("a b c d e f g h i j k l", -0.2, 1.5, *FIRE)
    assert "too few words for the call's length" in checker.problems("okay", -0.2, 20.0, *FIRE)
    assert '"word" repeats' in checker.problems(many, -0.2, 6.0, *FIRE)


def test_better():
    assert better(("Northbampton Street", -1.0, ["Whisper unsure", 'unknown street "Northbampton Street"']),
                  ("Northampton Street", -0.9, []))
    assert not better(("Northampton Street", -0.3, []), ("Northampton Street", -0.29, []))
    assert better(("x y", -1.2, ["unsure"]), ("x z", -0.9, ["unsure"]))
    # A blank second try never replaces words.
    assert not better(("Engine 9711", -1.2, ["a", "b"]), ("", None, []))


def test_names():
    assert names("Engine 2011 to Northampton Street, Medic 4581 at Zebulon St.") == {
        (("engine", "2011"), None), (("northampton",), "street"), (("medic", "4581"), None),
        (("zebulon",), "street")}
    # Everyday words ending in a street word, and short numbers, are no names.
    assert names("on the way, same road, Engine 9 and Medic 4") == set()
    assert names("") == set() and names(None) == set()


def test_retry_that_leaves_out_a_known_name_never_wins(checker):
    """The bug (E2 A13): the first try names a street and a unit the lists know plus one they don't; the
    retry drops the known street and is surer. Fewer problems used to win."""
    first = "Engine 2011 to Northampton Street for Zebulon Street"
    retry = "Engine 2011 to for the street"
    p1 = checker.problems(first, -0.9, 4.0, *FIRE)
    p2 = checker.problems(retry, -0.5, 4.0, *FIRE)
    assert p1 == ["Whisper unsure", 'unknown street "Zebulon Street"'] and p2 == []
    assert not better((first, -0.9, p1), (retry, -0.5, p2))
    # Leaving out the known unit loses the same way.
    retry = "Northampton Street for the street"
    assert not better((first, -0.9, p1), (retry, -0.2, checker.problems(retry, -0.2, 4.0, *FIRE)))
    # So does swapping a known street for another known one: which one was said can't be told.
    retry = "Engine 2011 to Nevin Avenue for Zebulon Street"
    assert not better((first, -0.9, p1), (retry, -0.2, checker.problems(retry, -0.2, 4.0, *FIRE)))


def test_retry_that_only_leaves_out_a_misheard_name_is_not_a_fix(checker):
    first = "Engine 2011 to Zebulon Street"
    p1 = checker.problems(first, -0.5, 4.0, *FIRE)
    assert p1 == ['unknown street "Zebulon Street"']
    # The street just gone: leaving a misheard street out is not fixing it, so the first try stays even
    # when the retry is surer (review finding F1), and even when it also clears "Whisper unsure".
    assert not better((first, -0.5, p1), ("Engine 2011 to the street", -0.5, []))
    assert not better((first, -0.5, p1), ("Engine 2011 to the scene", -0.3, []))
    unsure = ["Whisper unsure", *p1]
    assert not better((first, -0.9, unsure), ("Engine 2011 to the scene", -0.3, []))
    # A misheard unit left out is no fix either.
    first9711 = "Engine 9711 to Northampton Street"
    assert not better((first9711, -0.9, checker.problems(first9711, -0.9, 4.0, *FIRE)),
                      ("Engine to Northampton Street", -0.2, []))
    # A retry that hears it as a street the list knows is a real fix (also next to another known one).
    retry = "Engine 2011 to Nevin Avenue for Northampton Street"
    assert better(("Engine 2011 to Zebulon Street for Northampton Street", -0.5, p1),
                  (retry, -0.5, checker.problems(retry, -0.5, 4.0, *FIRE)))
    fixed = "Engine 2011 to Northampton Street"
    assert better((first, -0.5, p1), (fixed, -0.5, checker.problems(fixed, -0.5, 4.0, *FIRE)))
    # A unit heard right on the retry is a fix as well.
    first, fixed = "Engine 9711 responding", "Engine 2011 responding"
    assert better((first, -0.5, checker.problems(first, -0.5, 4.0, *FIRE)),
                  (fixed, -0.5, checker.problems(fixed, -0.5, 4.0, *FIRE)))


def test_retry_that_trades_a_misheard_street_for_a_unit_is_not_a_fix(checker):
    """T21 recheck R1: a misheard street left out is no fix even when the retry gains a new unit or
    station somewhere else in the call; a lost street needs a street in its place, a lost unit a unit."""
    first = "Engine 2011 to Zebulon Street"
    p1 = checker.problems(first, -0.5, 4.0, *FIRE)
    assert p1 == ['unknown street "Zebulon Street"']
    for retry in ("Engine 2011 to the scene, Medic 4581 responding",
                  "Engine 2011 from Station 45 to the scene",
                  "Engine 2011 and Engine 4511 to the scene, Medic 4581 too"):
        p2 = checker.problems(retry, -0.3, 4.0, *FIRE)
        assert p2 == [], retry
        assert not better((first, -0.5, p1), (retry, -0.3, p2)), retry
    # A misheard unit left out while a new street turns up: the unit is still lost.
    first = "Engine 9711 to the scene"
    p1 = checker.problems(first, -0.5, 4.0, *FIRE)
    assert p1 == ['unknown unit "Engine 9711"']
    retry = "to the scene on Northampton Street"
    assert not better((first, -0.5, p1), (retry, -0.3, checker.problems(retry, -0.3, 4.0, *FIRE)))
    # Heard right as its own kind, with a new name of the other kind besides: still a fix.
    first = "Engine 2011 to Zebulon Street"
    retry = "Engine 2011 to Northampton Street, Medic 4581 responding"
    assert better((first, -0.5, checker.problems(first, -0.5, 4.0, *FIRE)),
                  (retry, -0.5, checker.problems(retry, -0.5, 4.0, *FIRE)))
    first, retry = "Engine 9711 to the scene", "Engine 2011 to the scene on Northampton Street"
    assert better((first, -0.5, checker.problems(first, -0.5, 4.0, *FIRE)),
                  (retry, -0.5, checker.problems(retry, -0.5, 4.0, *FIRE)))


def test_same_street_written_differently_is_not_lost(checker):
    """Review finding F3: the same known street must match across tries however the words around it or
    the street word are written, or a better retry could never win."""
    assert same_name((("copy", "northampton"), "street"), (("northampton",), "street"))
    assert not same_name((("north", "walnut"), "street"), (("south", "walnut"), "street"))
    assert not same_name((("walnut",), "street"), (("walnut",), "avenue"))
    assert not same_name((("engine", "2011"), None), (("engine", "2012"), None))
    unsure = ["Whisper unsure"]
    assert better(("Copy Northampton Street", -0.9, unsure), ("Copy, Northampton Street", -0.3, []))
    assert better(("Copy, Northampton Street", -0.9, unsure), ("Copy Northampton Street", -0.3, []))
    assert better(("Engine 2011 to Northampton St.", -0.9, unsure),
                  ("Engine 2011 to Northampton Street", -0.3, []))
    # A different known street with the same last word is still a swap, and still loses.
    first = "Engine 2011 to North Northampton Street"
    assert checker.problems(first, -0.9, 4.0, *FIRE) == unsure
    assert not better((first, -0.9, unsure), ("Engine 2011 to South Northampton Street", -0.3, []))


def test_retry_still_wins_the_old_ways(checker):
    # A loop cut down to one copy of the unit is not "leaving out" the unit.
    first = "Engine 2011, Engine 2011, Engine 2011, Engine 2011 on location"
    retry = "Engine 2011 on location"
    p1 = checker.problems(first, -0.6, 4.0, *FIRE)
    assert p1 == ['"engine 2011" repeats']
    assert better((first, -0.6, p1), (retry, -0.4, checker.problems(retry, -0.4, 4.0, *FIRE)))
    # A street misheard twice is one problem, and a retry that hears it right both times wins.
    first = "Zebulon Street and Zebulon Street"
    retry = "Northampton Street and Northampton Street"
    p1 = checker.problems(first, -0.5, 4.0, *FIRE)
    assert better((first, -0.5, p1), (retry, -0.5, checker.problems(retry, -0.5, 4.0, *FIRE)))
    # Calls without streets or units compare as before: fewer problems, else surer by more than 0.05.
    assert better(("copy that", -1.2, ["Whisper unsure"]), ("copy that, thanks", -0.5, []))
    assert not better(("copy that", -0.5, []), ("copy, that", -0.47, []))


def test_retry_temperatures_capped(placebook, codebook):
    assert capped_temperatures([0.0, 0.2, 0.4, 0.6, 0.8]) == [0.0, 0.2, 0.4]
    assert capped_temperatures([0.0, 0.3]) == [0.0, 0.3]
    assert capped_temperatures([0.9]) == [0.0] and capped_temperatures([]) == [0.0]
    config = Config()
    assert max(config.self_check.retry_temperatures) > RETRY_MAX_TEMPERATURE  # the old default
    SelfCheck(config, placebook, codebook)
    # The backend reads the careful retry's steps from the same setting.
    assert config.self_check.retry_temperatures == [0.0, 0.2, 0.4]
    config.self_check.retry_temperatures = [0.0, 0.2]
    SelfCheck(config, placebook, codebook)
    assert config.self_check.retry_temperatures == [0.0, 0.2]


class FakeOllama:
    def __init__(self, garbled):
        self.garbled = garbled
        self.asked = []

    def ask(self, prompt, schema, system=None):
        self.asked.append(prompt)
        if self.garbled is None:
            raise ConnectionError("refused")
        return {"garbled": self.garbled, "reason": "nonsense words"}


def test_ollama_second_opinion(checker):
    checker.ollama = FakeOllama(True)
    text = "Engine 2011 the wobble gronk went on the pass at the place"
    assert checker.ask_ollama(text, -0.6, "Fire Dispatch") == "AI: nonsense words"
    # Whisper was sure enough, or too few words: not asked.
    assert checker.ask_ollama(text, -0.2, "Fire Dispatch") is None
    assert checker.ask_ollama("Engine 2011 copy", -0.6, "Fire Dispatch") is None
    assert len(checker.ollama.asked) == 1

    checker.ollama = FakeOllama(None)
    assert checker.ask_ollama(text, -0.6, "Fire Dispatch") is None
    # Left alone for a while after it failed.
    assert checker.ask_ollama(text, -0.6, "Fire Dispatch") is None
    assert len(checker.ollama.asked) == 1


def test_ollama_only_with_summaries_on(placebook, codebook):
    assert SelfCheck(Config(), placebook, codebook).ollama is None
    config = Config()
    config.summaries.enabled = True
    assert SelfCheck(config, placebook, codebook).ollama is not None


class TwoTries(Backend):
    """First try garbled, the careful try clean (or whatever is given)."""
    name = "fake"
    careful_retry = True

    def __init__(self, first, careful):
        self.first, self.careful = first, careful
        self.calls = []

    def transcribe(self, samples, prompt, careful=False):
        self.calls.append(careful)
        return self.careful if careful else self.first


def run_call(tmp_path, placebook, codebook, backend, **self_check):
    config = Config()
    config.base_dir = tmp_path
    for key, value in self_check.items():
        setattr(config.self_check, key, value)
    rate = audio.WHISPER_RATE
    seconds = 4.0
    t = np.arange(int(seconds * rate)) / rate
    # A wobbling tone, so the tone remover leaves it as "speech".
    samples = (0.3 * np.sin(2 * math.pi * (300 + 200 * np.sin(2 * math.pi * 3 * t)) * t)).astype(np.float32)
    (tmp_path / "data" / "calls").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "calls" / "1.wav").write_bytes(audio.to_wav_bytes(samples))
    db = Database(tmp_path / "data" / "calls.db")
    call_id = db.insert_call({"call_time": int(time.time()), "received_at": int(time.time()), "talkgroup": "10000",
                              "talkgroup_label": "Fire Dispatch", "talkgroup_group": "Fire",
                              "audio_path": "calls/1.wav"})
    worker = TranscriptionWorker(config, db, lambda _c: backend, codebook, placebook)
    worker.start()
    assert worker.wait_idle()
    worker.stop()
    return db.get_call(call_id)


# The street fixer already corrects near misses like "Northbampton", so this one is far off.
GARBLED = Transcript("Engine 9711 to Zebulon Street", -1.1)
CLEAN = Transcript("Engine 2011 to Northampton Street", -0.4)


def test_careful_retry_replaces_a_garbled_transcript(tmp_path, placebook, codebook):
    backend = TwoTries(GARBLED, CLEAN)
    call = run_call(tmp_path, placebook, codebook, backend)
    assert backend.calls == [False, True]
    assert call["transcript"] == "Engine 2011 to Northampton Street"
    assert call["transcript_raw"] == "Engine 2011 to Northampton Street"
    assert call["confidence"] == -0.4
    assert call["check_status"] == FIXED
    assert call["check_notes"] is None
    assert call["first_transcript"] == "Engine 9711 to Zebulon Street"


def test_retry_that_drops_the_street_is_thrown_away(tmp_path, placebook, codebook):
    """End to end: the first try has a unit it got wrong and a street it got right; the surer retry leaves
    the street out. The first try is kept and still marked unsure."""
    first = Transcript("Engine 9711 to Northampton Street", -1.1)
    backend = TwoTries(first, Transcript("Engine 2011 to the scene", -0.3))
    call = run_call(tmp_path, placebook, codebook, backend)
    assert backend.calls == [False, True]
    assert call["transcript"] == "Engine 9711 to Northampton Street"
    assert call["check_status"] == UNSURE
    assert call["first_transcript"] is None


def test_retry_that_leaves_out_a_misheard_street_is_thrown_away(tmp_path, placebook, codebook):
    """End to end (review finding F1): the first try is flagged only for a street the list doesn't know;
    the surer retry leaves the street out. That is no fix, so the first try stays, marked unsure."""
    first = Transcript("Engine 2011 to Zebulon Street", -0.5)
    backend = TwoTries(first, Transcript("Engine 2011 to the scene", -0.3))
    call = run_call(tmp_path, placebook, codebook, backend)
    assert backend.calls == [False, True]
    assert call["transcript"] == "Engine 2011 to Zebulon Street"
    assert call["check_status"] == UNSURE
    assert "Zebulon" in call["check_notes"]
    assert call["first_transcript"] is None


def test_retry_that_trades_a_misheard_street_for_a_unit_is_thrown_away(tmp_path, placebook, codebook):
    """End to end (T21 recheck R1): the surer retry leaves the misheard street out and names a new unit."""
    first = Transcript("Engine 2011 to Zebulon Street", -0.5)
    backend = TwoTries(first, Transcript("Engine 2011 to the scene, Medic 4581 responding", -0.3))
    call = run_call(tmp_path, placebook, codebook, backend)
    assert backend.calls == [False, True]
    assert call["transcript"] == "Engine 2011 to Zebulon Street"
    assert call["check_status"] == UNSURE
    assert call["first_transcript"] is None


def test_worse_retry_is_thrown_away(tmp_path, placebook, codebook):
    backend = TwoTries(GARBLED, Transcript("", None))
    call = run_call(tmp_path, placebook, codebook, backend)
    assert call["transcript"] == "Engine 9711 to Zebulon Street"
    assert call["check_status"] == UNSURE
    assert "Zebulon" in call["check_notes"] and "Engine 9711" in call["check_notes"]
    assert call["first_transcript"] is None


def test_clean_call_runs_once(tmp_path, placebook, codebook):
    backend = TwoTries(CLEAN, GARBLED)
    call = run_call(tmp_path, placebook, codebook, backend)
    assert backend.calls == [False]
    assert call["check_status"] == OK


def test_retry_off_only_marks(tmp_path, placebook, codebook):
    backend = TwoTries(GARBLED, CLEAN)
    call = run_call(tmp_path, placebook, codebook, backend, retry=False)
    assert backend.calls == [False]
    assert call["check_status"] == UNSURE


def test_self_check_off(tmp_path, placebook, codebook):
    backend = TwoTries(GARBLED, CLEAN)
    call = run_call(tmp_path, placebook, codebook, backend, enabled=False)
    assert backend.calls == [False]
    assert call["check_status"] is None


# Both versions of every careful retry are kept (E2 A4), in call_versions.

def versions_of(tmp_path, call):
    db = Database(tmp_path / "data" / "calls.db")
    try:
        return [{k: v[k] for k in ("pass", "how", "transcript", "transcript_raw", "confidence", "problems", "kept")}
                for v in db.versions(call["id"])]
    finally:
        db.close()


def test_retry_that_wins_keeps_the_first_try(tmp_path, placebook, codebook):
    call = run_call(tmp_path, placebook, codebook, TwoTries(GARBLED, CLEAN))
    assert call["transcript"] == "Engine 2011 to Northampton Street"
    assert versions_of(tmp_path, call) == [
        {"pass": "live", "how": "first try", "transcript": "Engine 9711 to Zebulon Street",
         "transcript_raw": "Engine 9711 to Zebulon Street", "confidence": -1.1,
         "problems": 'Whisper unsure; unknown street "Zebulon Street"; unknown unit "Engine 9711"', "kept": 0},
        {"pass": "live", "how": "careful retry", "transcript": "Engine 2011 to Northampton Street",
         "transcript_raw": "Engine 2011 to Northampton Street", "confidence": -0.4, "problems": None, "kept": 1}]


def test_retry_that_loses_is_kept_too(tmp_path, placebook, codebook):
    first = Transcript("Engine 9711 to Northampton Street", -1.1)
    call = run_call(tmp_path, placebook, codebook, TwoTries(first, Transcript("Engine 2011 to the scene", -0.3)))
    # The call log is as before.
    assert call["transcript"] == "Engine 9711 to Northampton Street" and call["first_transcript"] is None
    kept = versions_of(tmp_path, call)
    assert [(v["how"], v["kept"]) for v in kept] == [("first try", 1), ("careful retry", 0)]
    assert kept[1]["transcript"] == "Engine 2011 to the scene" and kept[1]["confidence"] == -0.3
    assert kept[1]["problems"] is None


def test_no_versions_without_a_retry(tmp_path, placebook, codebook):
    call = run_call(tmp_path / "clean", placebook, codebook, TwoTries(CLEAN, GARBLED))
    assert versions_of(tmp_path / "clean", call) == []
    call = run_call(tmp_path / "off", placebook, codebook, TwoTries(GARBLED, CLEAN), retry=False)
    assert versions_of(tmp_path / "off", call) == []


def test_call_is_saved_when_keeping_versions_fails(tmp_path, placebook, codebook, monkeypatch):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(Database, "add_versions", broken)
    call = run_call(tmp_path, placebook, codebook, TwoTries(GARBLED, CLEAN))
    assert call["status"] == "done" and call["transcript"] == "Engine 2011 to Northampton Street"
