"""Street names in several towns: picking the town from a cross street, the units sent or a tone-out,
and saying so (or that it is a guess) on the map."""

import copy
import json

import pytest

from sdrtrunk_transcriber.addresses import Gazetteer
from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.incidents import MapWorker, split_heard

from test_incidents import GEO, line, way

TOWNS = copy.deepcopy(GEO)
# Broad Street crosses Main Street only in Nazareth.
TOWNS["ways"].append(way("Broad Street", "Nazareth", line(40.735, -75.315, 40.745, -75.315)))


@pytest.fixture
def gaz(tmp_path):
    (tmp_path / "places-geo.json").write_text(json.dumps(TOWNS), encoding="utf-8")
    (tmp_path / "places.csv").write_text("name,kind,municipality,spoken,prompt,rank,osm_id,source\n", encoding="utf-8")
    return Gazetteer(tmp_path / "places-geo.json", tmp_path / "places.csv")


@pytest.fixture
def worker(tmp_path, gaz):
    codes = tmp_path / "codes.csv"
    codes.write_text("type,code,meaning,applies_to,prompt,source\n"
                     "station,10,Bethlehem Fire/EMS,fire-ems,,\n"
                     "station,50,Nazareth Fire/EMS,fire-ems,,\n"
                     "station,49,Northampton Regional EMS,fire-ems,,\n", encoding="utf-8")
    w = MapWorker(Config(), Database(tmp_path / "calls.db"), gaz, None)
    w.codebook = CodeBook(codes)
    return w


def test_unsettled_street_lists_its_towns(gaz):
    found = gaz.find("Respond to 120 Main Street for a fall victim")
    assert found.label == "120 Main Street"
    assert found.candidates == ["Bethlehem", "Nazareth"]
    assert found.town_how is None


def test_cross_street_picks_the_town(gaz):
    found = gaz.find("Respond to 120 Main Street, cross of Broad Street, for a fall victim")
    assert found.label == "120 Main Street, Nazareth"
    assert found.candidates == []
    assert found.town_how == "cross street Broad Street"


def test_said_town_wins_over_clues(gaz):
    found = gaz.find("120 Main Street in Bethlehem", clues={"nazareth": "Engine 5011"})
    assert found.label == "120 Main Street, Bethlehem"


def test_unit_clue_picks_the_town(gaz):
    found = gaz.find("120 Main Street for a fall", clues={"bethlehem": "Engine 1011"})
    assert found.label == "120 Main Street, Bethlehem"
    assert found.town_how == "Engine 1011"
    # A clue for a town the street isn't in changes nothing.
    assert gaz.find("120 Main Street", clues={"easton": "Engine 2011"}).candidates == ["Bethlehem", "Nazareth"]


def test_unit_clue_picks_the_crossing(gaz):
    assert len(gaz.find("Main and Center for a fall").points) == 2
    found = gaz.find("Main and Center for a fall", clues={"nazareth": "Medic 5081"})
    assert len(found.points) == 1 and found.candidates == []
    assert found.town_how == "Medic 5081"


def test_town_clues_from_units_and_tone_outs(worker):
    call = {"id": 1, "call_time": 10_000, "transcript": "Engine 5011, Medic 1081, 120 Main Street",
            "talker_alias": None, "talkgroup_label": "Fire Dispatch", "talkgroup_group": "Fire"}
    assert worker.town_clues(call) == {"nazareth": "Engine 5011", "bethlehem": "Medic 1081"}
    # A bare number right before the street is the house number, not a unit; one elsewhere is a unit.
    call["transcript"] = "County, 5011, 1012, Main Street for a fall"
    assert worker.town_clues(call) == {"nazareth": "unit 5011"}
    # A regional EMS name says no town worth trusting beyond its own words; Northampton is not on this map.
    call["transcript"] = "Medic 4981, 120 Main Street"
    assert worker.town_clues(call) == {}

    worker.db.insert_page({"page_time": 9_950, "received_at": 9_950, "tone_a": 600.0, "tone_b": 800.0,
                           "label": "Fire 10"})
    call["transcript"] = "120 Main Street for a fall"
    assert worker.town_clues(call) == {"bethlehem": "tone-out Fire 10"}
    # A tone-out just before a police call is for something else.
    call["talkgroup_label"], call["talkgroup_group"] = "Bethlehem PD", "Police"
    assert worker.town_clues(call) == {}


def test_town_notes(worker, gaz):
    found = gaz.find("Respond to 120 Main Street for a fall")
    assert worker.town_note(found, None) == "Main Street is in Bethlehem, Nazareth; town not known"
    assert worker.town_note(found, (40.740, -75.305)) == "guessed Nazareth; Main Street is also in Bethlehem"
    found = gaz.find("120 Main Street, cross of Broad Street")
    assert worker.town_note(found, (40.740, -75.315)) == "town from cross street Broad Street"
    assert worker.town_note(gaz.find("120 Main Street in Nazareth"), None) is None


# ---- Added with T22b (rebuilt on current code): what the parked tests did not pin down.

ONE_TOWN = ["Engine 4 respond to North Third and Northampton for a structure fire",
            "Crash on Route 22 at Freemansburg Ave, two cars",
            "respond 1234 Northampton Street for a fall",
            "respond 12 Short Lane in Wilson",
            "Medic 2081 respond to Easton Hospital",
            "Northampton Street between North 3rd and 4th"]


@pytest.mark.parametrize("text", ONE_TOWN)
def test_streets_in_one_town_are_found_as_before(gaz, text):
    asked = []
    plain = gaz.find(text)
    with_clues = gaz.find(text, "Bethlehem PD", lambda found: asked.append(found) or {"nazareth": "Engine 5011"})
    assert plain is not None and plain.candidates == [] and plain.town_how is None
    assert with_clues == gaz.find(text, "Bethlehem PD")
    assert asked == []          # nothing is gathered for a street in one town


def log_call(db, transcript, t, talkgroup="Fire Dispatch", group="Fire"):
    call_id = db.insert_call({"call_time": t, "received_at": t, "talkgroup": talkgroup, "talkgroup_label": talkgroup,
                              "talkgroup_group": group, "audio_path": "x.mp3"})
    db.update_call(call_id, status="done", transcript=transcript)
    return call_id


def places(db, call_id):
    with db._lock:
        return [dict(r) for r in db._conn.execute("SELECT * FROM call_places WHERE call_id = ?", (call_id,))]


def test_the_map_places_a_unit_clue_and_notes_it(worker):
    t = 1_800_000_000
    call_id = log_call(worker.db, "Engine 5011 respond to 120 Main Street for a fall", t)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["label"] == "120 Main Street, Nazareth" and place["precision"] == "street"
    assert split_heard(place["heard"]) == ("120 main st", "town from Engine 5011")
    # Shown on the map page with the incident's calls.
    [incident] = worker.db.incidents()
    assert split_heard(incident["calls"][0]["heard"])[1] == "town from Engine 5011"


def test_unsettled_street_is_noted_and_not_placed(worker):
    call_id = log_call(worker.db, "Respond to 120 Main Street for a fall", 1_800_000_000)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["lat"] is None and place["label"] == "120 Main Street"
    assert split_heard(place["heard"])[1] == "Main Street is in Bethlehem, Nazareth; town not known"


def test_single_town_places_keep_their_heard_words(worker):
    call_id = log_call(worker.db, "Respond 12 Short Lane in Wilson for a fall", 1_800_000_000)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["heard"] == "12 short ln"


def test_the_rest_of_the_dispatch_gives_the_clue(worker):
    t = 1_800_000_000
    log_call(worker.db, "Station 10, Engine 1011, Medic 1081", t)
    log_call(worker.db, "Engine 5011 clear", t + 5, talkgroup="Fire Ops")        # another talkgroup
    call_id = log_call(worker.db, "Respond to 120 Main Street for a fall", t + 20)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["label"] == "120 Main Street, Bethlehem"
    assert split_heard(place["heard"])[1] == "town from Engine 1011"


def test_clues_for_two_of_the_towns_settle_nothing(gaz):
    found = gaz.find("120 Main Street", clues={"bethlehem": "Engine 1011", "nazareth": "Engine 5011"})
    assert found.candidates == ["Bethlehem", "Nazareth"] and found.town_how is None


def test_police_cars_by_their_department(tmp_path, gaz):
    codes = tmp_path / "police.csv"
    codes.write_text("type,code,meaning,applies_to,prompt,source\n"
                     "police-esn,50,Nazareth Police,police,,\n"
                     "station,50,Bethlehem Fire,fire-ems,,\n", encoding="utf-8")
    w = MapWorker(Config(), Database(tmp_path / "calls.db"), gaz, None)
    w.codebook = CodeBook(codes)
    call = {"id": 1, "call_time": 10_000, "transcript": "5012, 120 Main Street for a disturbance",
            "talker_alias": None, "talkgroup_label": "County PD", "talkgroup_group": "Police"}
    assert w.town_clues(call) == {"nazareth": "unit 5012"}
    # An engine is a fire unit even when police dispatch names it.
    call["transcript"] = "Engine 5011 is on the way"
    assert w.town_clues(call) == {"bethlehem": "Engine 5011"}


def test_a_recent_incident_on_that_street(worker):
    t = 1_800_000_000
    worker.process(log_call(worker.db, "Engine 5011 respond to 120 Main Street for a fall", t))
    call = worker.db.get_call(log_call(worker.db, "Medic, use caution at 120 Main Street", t + 300,
                                       talkgroup="EMS Ops", group="EMS"))
    found = worker.gazetteer.find(call["transcript"])
    assert worker.clues_for(call, found) == {"nazareth": "incident at 120 Main Street, Nazareth"}
    # A unit of the call itself beats it.
    call["transcript"] = "Medic 1081, 120 Main Street"
    assert worker.clues_for(call, found) == {"bethlehem": "Medic 1081"}


def test_station_and_call_sign_lookups(tmp_path):
    codes = tmp_path / "codes.csv"
    codes.write_text("type,code,meaning,applies_to,prompt,source\n"
                     "station,5,Easton Fire,fire,,\n"
                     "unit-suffix,11-19,Engine,fire,,\n"
                     "police-esn,27,Palmer Township Police,police,,\n", encoding="utf-8")
    book = CodeBook(codes)
    assert book.station_name(5) == book.station_name("05") == "Easton Fire"
    assert book.home_of("0511") == "Easton Fire"
    assert book.home_of("0581") is None            # 81 is no unit type in this list
    assert book.home_of("2741", police=True) == "Palmer Township Police"
    assert book.home_of("511") is None


def test_town_named(gaz):
    assert gaz.town_named("Nazareth Fire/EMS") == "nazareth"
    assert gaz.town_named("Palmer Fire") == "palmer twp"
    assert gaz.town_named("Bethlehem Township Volunteer Fire") == "bethlehem twp"
    assert gaz.town_named("Bethlehem / Easton Rescue") is None
    assert gaz.town_named("Suburban EMS") is None


# ---- Review fixes: what the calls before on the talkgroup may and may not say.

def test_an_earlier_dispatch_does_not_cancel_the_calls_own_unit(worker):
    t = 1_800_000_000
    worker.process(log_call(worker.db, "Medic 1081 respond to 12 Short Lane in Wilson for a fall", t))
    call_id = log_call(worker.db, "Engine 5011 respond to 120 Main Street for a fall", t + 40)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["label"] == "120 Main Street, Nazareth"
    assert split_heard(place["heard"])[1] == "town from Engine 5011"


def test_own_unit_is_used_alone_when_it_settles_the_town(worker):
    t = 1_800_000_000
    log_call(worker.db, "Medic 1081 en route", t)                   # names no place, a Bethlehem unit
    call = worker.db.get_call(log_call(worker.db, "Engine 5011 respond to 120 Main Street", t + 30))
    found = worker.gazetteer.find(call["transcript"])
    assert worker.clues_for(call, found) == {"nazareth": "Engine 5011"}


def test_an_earlier_dispatch_to_another_place_gives_no_clue(worker):
    t = 1_800_000_000
    worker.process(log_call(worker.db, "Medic 1081 respond to 12 Short Lane in Wilson for a fall", t))
    call_id = log_call(worker.db, "Respond to 120 Main Street for a fall", t + 20)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["label"] == "120 Main Street" and place["lat"] is None
    assert split_heard(place["heard"])[1] == "Main Street is in Bethlehem, Nazareth; town not known"


def test_an_earlier_dispatch_to_the_same_street_still_counts(worker):
    t = 1_800_000_000
    worker.process(log_call(worker.db, "Station 10, Engine 1011, respond to 120 Main Street", t))
    call_id = log_call(worker.db, "Again, 120 Main Street for a fall", t + 20)
    worker.process(call_id)
    [place] = places(worker.db, call_id)
    assert place["label"] == "120 Main Street, Bethlehem"


def test_an_earlier_call_on_an_incident_elsewhere_is_skipped(worker):
    t = 1_800_000_000
    worker.process(log_call(worker.db, "Medic 1081 respond to 12 Short Lane in Wilson for a fall", t,
                            talkgroup="EMS Dispatch", group="EMS"))
    on_scene = log_call(worker.db, "Medic 1081 on scene", t + 300)
    worker.process(on_scene)
    assert worker.db.incident_of_call(on_scene) is not None         # joined the Wilson call
    call = worker.db.get_call(log_call(worker.db, "Respond to 120 Main Street for a fall", t + 320))
    found = worker.gazetteer.find(call["transcript"])
    assert worker.clues_for(call, found) == {}


def test_earlier_police_calls_keep_their_talkgroup_group(tmp_path, gaz):
    codes = tmp_path / "police.csv"
    codes.write_text("type,code,meaning,applies_to,prompt,source\n"
                     "police-esn,50,Bethlehem Police,police,,\n"
                     "station,50,Nazareth Fire/EMS,fire-ems,,\n", encoding="utf-8")
    w = MapWorker(Config(), Database(tmp_path / "calls.db"), gaz, None)
    w.codebook = CodeBook(codes)
    t = 1_800_000_000
    log_call(w.db, "Car 5012 en route", t, talkgroup="East Side Dispatch", group="Police")
    call_id = log_call(w.db, "Respond to 120 Main Street for a disturbance", t + 20,
                       talkgroup="East Side Dispatch", group="Police")
    w.process(call_id)
    [place] = places(w.db, call_id)
    assert place["label"] == "120 Main Street, Bethlehem"
    assert split_heard(place["heard"])[1] == "town from Car 5012"
