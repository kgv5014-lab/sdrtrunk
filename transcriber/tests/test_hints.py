"""Whisper hints learned from the call log, and the hint list's shares."""

import logging

from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config, HintsConfig
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.hints import LearnedHints, fit, place_names, share_out, unit_names
from sdrtrunk_transcriber.worker import TranscriptionWorker, prompt_terms

NOW = 1_800_000_000


def add_call(db, when, talkgroup="11002", transcript="", label=None, incident_id=None):
    call_id = db.insert_call({"call_time": when, "received_at": when, "talkgroup": talkgroup,
                              "talkgroup_label": f"TG {talkgroup}", "audio_path": "x.mp3"})
    db.update_call(call_id, status="done", transcript=transcript)
    if label:
        db.add_call_place({"call_id": call_id, "incident_id": incident_id, "kind": "address", "label": label})
    return call_id


def incident(db, when, hidden=False):
    incident_id = db.create_incident({"first_time": when, "last_time": when, "lat": 40.69, "lon": -75.21})
    if hidden:
        db.update_incident(incident_id, hidden=1)
    return incident_id


def test_place_and_unit_names():
    assert place_names("1234 Northampton Street, Easton") == ["Northampton Street"]
    assert place_names("1200 block of Main Street") == ["Main Street"]
    assert place_names("Main Street & 3rd Street, Wilson") == ["Main Street", "3rd Street"]
    assert place_names("Wawa, Palmer Township") == ["Wawa"]
    assert place_names(None) == []
    assert unit_names("Medic 2081 and Engine 4-1 on location, car 5, QRS 2091") == \
        ["Engine 41", "Medic 2081", "QRS 2091"]
    assert unit_names("EMS 2081 transporting") == ["Medic 2081"]


def test_fit_keeps_the_first_terms_that_fit():
    assert fit(["Main Street", "main street", "Oak Lane", "Northampton Street"], 24) == ["Main Street", "Oak Lane"]


def test_live_incident_streets_and_units_come_last(tmp_path):
    db = Database(tmp_path / "calls.db")
    old = incident(db, NOW - 3 * 3600)
    add_call(db, NOW - 3 * 3600, transcript="Engine 2311 respond", label="12 Old Road, Easton", incident_id=old)
    hidden = incident(db, NOW - 600, hidden=True)
    add_call(db, NOW - 600, transcript="Medic 9981", label="5 Hidden Lane, Easton", incident_id=hidden)
    live = incident(db, NOW - 900)
    add_call(db, NOW - 900, transcript="Medic 2081 respond to Northampton Street",
             label="1234 Northampton Street, Easton", incident_id=live)
    # After the call being transcribed: not known yet.
    add_call(db, NOW + 60, transcript="Ladder 2031", label="9 Future Avenue, Easton", incident_id=live)

    hints = LearnedHints(tmp_path / "calls.db", HintsConfig())
    terms = hints.terms("11002", NOW)
    assert terms[-2:] == ["Medic 2081", "Northampton Street"]
    for absent in ("Old Road", "Engine 2311", "Hidden Lane", "Medic 9981", "Future Avenue", "Ladder 2031"):
        assert absent not in terms
    assert "Northampton Street" not in hints.terms("11002", NOW, live=False)


def test_most_heard_per_talkgroup_then_everywhere(tmp_path):
    db = Database(tmp_path / "calls.db")
    for n in range(4):
        add_call(db, NOW - 86400 * (n + 2), talkgroup="11002", label="1 Freemansburg Avenue, Bethlehem")
        add_call(db, NOW - 86400 * (n + 2), talkgroup="10000", transcript="Engine 2011 responding")
    for n in range(2):
        # Heard too few times to count.
        add_call(db, NOW - 86400 * (n + 2), talkgroup="11002", label="1 Rare Road, Bethlehem")
    for n in range(5):
        # Older than history_days.
        add_call(db, NOW - 86400 * 40, talkgroup="11002", label="1 Gone Street, Bethlehem")

    hints = LearnedHints(tmp_path / "calls.db", HintsConfig())
    terms = hints.terms("11002", NOW)
    assert terms == ["Engine 2011", "Freemansburg Avenue"]
    # Another talkgroup's own names are weighed more than the county-wide ones.
    assert hints.terms("10000", NOW) == ["Freemansburg Avenue", "Engine 2011"]
    assert hints.terms("99999", NOW) == ["Engine 2011", "Freemansburg Avenue"]


def test_history_is_counted_again_after_refresh(tmp_path):
    db = Database(tmp_path / "calls.db")
    hints = LearnedHints(tmp_path / "calls.db", HintsConfig())
    assert hints.terms("11002", NOW) == []
    for _ in range(3):
        add_call(db, NOW + 10, label="1 Nevin Street, Wilson")
    assert hints.terms("11002", NOW + 60) == []
    assert hints.terms("11002", NOW + 31 * 60) == ["Nevin Street"]


def test_room_and_off_switch(tmp_path):
    db = Database(tmp_path / "calls.db")
    for name in ("Alpha Street", "Bravo Street", "Charlie Street", "Delta Street"):
        for _ in range(3):
            add_call(db, NOW - 3600 * 5, label=f"1 {name}")
    hints = LearnedHints(tmp_path / "calls.db", HintsConfig(prompt_chars=30))
    assert len(", ".join(hints.terms("11002", NOW))) <= 30
    assert LearnedHints(tmp_path / "calls.db", HintsConfig(enabled=False)).terms("11002", NOW) == []
    assert LearnedHints(tmp_path / "missing.db", HintsConfig()).terms("11002", NOW) == []


def test_prompt_keeps_vocabulary_and_drops_duplicates(tmp_path):
    assert prompt_terms(["Main Street", "Oak Lane"], ["main street"], ["Tac 1"]) == ["Oak Lane", "main street", "Tac 1"]

    db = Database(tmp_path / "calls.db")
    live = incident(db, NOW - 300)
    add_call(db, NOW - 300, transcript="Medic 2081 respond", label="1234 Northampton Street, Easton",
             incident_id=live)
    config = Config()
    config.base_dir = tmp_path
    (tmp_path / "vocabulary.txt").write_text("Tac 1\nNorco Ops 1\n", encoding="utf-8")
    worker = TranscriptionWorker(config, db, None, CodeBook(None), hints=LearnedHints(tmp_path / "calls.db", config.hints))
    terms = worker.prompt_terms("TG 11002", None, call={"talkgroup": "11002", "call_time": NOW})
    assert terms[-4:] == ["Medic 2081", "Northampton Street", "Tac 1", "Norco Ops 1"]
    assert worker.prompt_terms("TG 11002", None)[-2:] == ["Tac 1", "Norco Ops 1"]


# The hint list's shares (share_out). All lists are invented: streets "Aster 1 Lane", codes "10-1",
# corrections "Fixword 1", units "Engine 101", vocabulary "Tac 1".
def streets(n):
    return [f"Aster {i} Lane" for i in range(n)]


def codes(n):
    return [f"10-{i}" for i in range(n)]


def fixes(n):
    return [f"Fixword {i}" for i in range(n)]


def units(n):
    return [f"Engine {100 + i}" for i in range(n)]


def vocabulary(n):
    return [f"Tac {i}" for i in range(n)]


def places_in(terms):
    return [t for t in terms if t.startswith("Aster ")]


def test_place_names_keep_their_share_when_the_other_kinds_are_large():
    lists = dict(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                 vocabulary=vocabulary(120))
    # Before the shares: cut from the front only, so not one street reached Whisper.
    assert places_in(prompt_terms(*lists.values())) == []

    held = share_out(**lists)
    assert len(", ".join(held.terms)) <= 600
    # 160 of 600 characters: 10 streets of 13 characters plus ", ", the most important (the end) kept.
    assert held.kept["places"] == 10
    assert places_in(held.terms) == streets(25)[-10:]
    for kind in ("codes", "corrections", "learned", "vocabulary"):
        assert 0 < held.kept[kind] < held.offered[kind]
    # The end of each list is what is kept: the most used codes and corrections, the user's last terms.
    assert held.terms[-1] == "Tac 119" and "Fixword 59" in held.terms and "10-39" in held.terms

    # However much the others grow, the streets keep the same share.
    bigger = share_out(**{**lists, "codes": codes(400), "corrections": fixes(900), "vocabulary": vocabulary(2000)})
    assert places_in(bigger.terms) == places_in(held.terms)


def test_nothing_is_cut_when_the_lists_fit():
    # Normal sizes, about 330 characters in all: the list is the same as before the shares. A learned
    # street that is also a big road is there once, where it was before: in the later list, as spelled there.
    lists = dict(places=streets(8), codes=codes(10), corrections=fixes(5), learned=units(4) + ["aster 3 lane"],
                 vocabulary=vocabulary(6))
    held = share_out(**lists)
    assert held.terms == prompt_terms(*lists.values())
    assert held.terms == [t for terms in lists.values() for t in terms if t != "Aster 3 Lane"]
    assert held.kept == held.offered == {"places": 8, "codes": 10, "corrections": 5, "learned": 5, "vocabulary": 6}
    assert "/" not in held.summary()


def test_a_list_that_fits_is_the_same_as_before_even_past_a_share():
    # Everything fits (about 420 characters), but the vocabulary is past its own share of 190. A term in
    # both the corrections and the early vocabulary is still where it was before the shares (in the
    # vocabulary, spelled as there), and the order is the same as before.
    lists = dict(places=streets(3), corrections=["brindle pike", "Fixword 1"],
                 vocabulary=["Brindle Pike"] + vocabulary(45))
    held = share_out(**lists)
    assert len(", ".join(held.terms)) < 600
    assert held.terms == prompt_terms(*lists.values())
    # The corrections' "brindle pike" is gone, so "Fixword 1" is right before the vocabulary's spelling.
    assert held.terms[held.terms.index("Fixword 1") + 1] == "Brindle Pike" and "brindle pike" not in held.terms
    assert held.kept == held.offered


def test_room_a_kind_leaves_goes_to_the_others():
    # Only streets: they fill the whole list, as before.
    alone = share_out(places=streets(60))
    assert alone.terms == prompt_terms(streets(60)) and alone.kept["places"] == 40
    # Few codes and no vocabulary: the room they leave goes to the corrections, which come later in the
    # list (6 in their own share, 30 more), and the streets keep their 10.
    held = share_out(places=streets(60), codes=codes(3), corrections=fixes(60))
    assert (held.kept["places"], held.kept["codes"], held.kept["corrections"]) == (10, 3, 36)
    assert len(", ".join(held.terms)) == 598
    # Few corrections too: the streets get the rest.
    held = share_out(places=streets(60), codes=codes(3), corrections=fixes(3))
    assert (held.kept["places"], held.kept["codes"], held.kept["corrections"]) == (36, 3, 3)


def test_a_term_in_two_lists_is_kept_in_the_later_one():
    held = share_out(places=["Main Street", "Oak Lane"], learned=["main street"], vocabulary=["Tac 1"])
    assert held.terms == ["Oak Lane", "main street", "Tac 1"]
    # Both street names reached the list, so nothing of the places was cut.
    assert held.offered["places"] == held.kept["places"] == 2 and held.kept["learned"] == 1


def test_a_smaller_limit_scales_the_shares():
    held = share_out(places=streets(25), codes=codes(40), corrections=fixes(60), vocabulary=vocabulary(120), limit=300)
    assert len(", ".join(held.terms)) <= 300
    assert held.kept["places"] == 80 // 15


def test_one_short_log_line_per_call(caplog):
    held = share_out(places=streets(25), codes=codes(3), corrections=fixes(60), learned=units(2),
                     vocabulary=vocabulary(120))
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.hints"):
        held.log(528001)
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1
    assert lines[0] == (f"Call 528001 hints {len(', '.join(held.terms))}: places 10/25 codes 3 "
                        f"fixes {held.kept['corrections']}/60 learned 2 vocab {held.kept['vocabulary']}/120")
    # A kind that offered nothing is left out.
    assert share_out(places=streets(2), vocabulary=vocabulary(2)).summary() == "hints 40: places 2 vocab 2"
    # The terms themselves only at DEBUG.
    assert "Aster" not in lines[0]
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="sdrtrunk_transcriber.hints"):
        held.log(528001)
    assert "Aster 24 Lane" in caplog.records[-1].getMessage()


def test_the_service_logs_one_hint_line_per_county_call(tmp_path, caplog):
    # Through the worker, as the live service builds each call's hint list: one line for a county call
    # with an id, none for an air call (its own short list) and none for a call without an id.
    config = Config()
    config.base_dir = tmp_path
    (tmp_path / "vocabulary.txt").write_text("Tac 1\nNorco Ops 1\n", encoding="utf-8")
    worker = TranscriptionWorker(config, Database(tmp_path / "calls.db"), None, CodeBook(None))
    assert worker.is_air({"talkgroup": "9102", "talkgroup_label": "ABE Tower"})
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.hints"):
        terms = worker.prompt_terms("TG 11002", None, call={"id": 7, "talkgroup": "11002", "call_time": NOW})
        worker.prompt_terms(None, None, call={"id": 8, "talkgroup": "9102", "talkgroup_label": "ABE Tower",
                                              "call_time": NOW})
        worker.prompt_terms("TG 11002", None, call={"talkgroup": "11002", "call_time": NOW})
        worker.prompt_terms("TG 11002", None)
    lines = [r.getMessage() for r in caplog.records
             if r.name == "sdrtrunk_transcriber.hints" and r.levelno == logging.INFO]
    assert lines == [f"Call 7 hints {len(', '.join(terms))}: vocab 2"]


def test_a_term_cut_from_vocabulary_still_comes_from_its_own_list():
    # A code and a correction that are also the first lines of vocabulary.txt, at live-like sizes: the
    # vocabulary keeps only its last lines, so they must come from the codes and the corrections.
    held = share_out(places=streets(24), codes=codes(14) + ["Signal 9"], corrections=fixes(15) + ["Brindle Pike"],
                     vocabulary=["signal 9", "brindle pike"] + [f"Unitname {i:02d}" for i in range(34)])
    lowered = [t.lower() for t in held.terms]
    assert "signal 9" in lowered and "brindle pike" in lowered
    assert len(lowered) == len(set(lowered)) and len(", ".join(held.terms)) <= 600
    # Every code the user has is counted, and the one in both lists counts as kept.
    assert held.offered["codes"] == 15 and held.offered["corrections"] == 16
    assert held.terms[held.kept["places"] + held.kept["codes"] - 1] == "Signal 9"
    assert held.kept["vocabulary"] < 36


def test_a_term_kept_in_vocabulary_leaves_room_in_its_own_list():
    # The code is in the part of the vocabulary that is kept: it is there once, and the codes' own share
    # goes to the codes before it.
    held = share_out(codes=codes(40), vocabulary=vocabulary(199) + ["10-39"])
    assert held.terms.count("10-39") == 1 and held.terms[-1] == "10-39"
    in_list = [t for t in held.terms if t.startswith("10-")]
    assert in_list[:-1] == codes(39)[-(len(in_list) - 1):] and held.kept["codes"] == len(in_list) > 8


def test_the_log_line_is_short():
    # The longest it gets: a 7-digit call number and every kind cut, with 3-digit counts.
    held = share_out(places=streets(250), codes=codes(400), corrections=fixes(900), learned=units(150),
                     vocabulary=vocabulary(2000))
    assert len(f"Call 1234567 {held.summary()}") <= 90
