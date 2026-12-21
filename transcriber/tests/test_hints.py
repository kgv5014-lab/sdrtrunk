"""Whisper hints learned from the call log, and the hint list's shares."""

import logging

from sdrtrunk_transcriber.backends import Transcript
from sdrtrunk_transcriber.codes import CodeBook
from sdrtrunk_transcriber.config import Config, HintsConfig
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.junk import remove_junk
from sdrtrunk_transcriber.hints import (PROMPT_CHARS, SHARES, LearnedHints, call_sign, fit, place_names, share_out,
                                        shares, unit_names, written)
from sdrtrunk_transcriber.speakers import SCHEMA as SPEAKERS_SCHEMA, SpeakerBook, learned_signs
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
    assert held.kept == held.offered == {"places": 8, "codes": 10, "corrections": 5, "learned": 5, "talkers": 0,
                                         "vocabulary": 6}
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


# Hints from the talker (T27). Radio IDs, aliases and call signs are invented.
TALKER_TG = "11007"


def add_talk(db, when, source="0", alias=None, talkgroup=TALKER_TG):
    call_id = db.insert_call({"call_time": when, "received_at": when, "talkgroup": talkgroup,
                              "talkgroup_label": "Co PD S1 Patch", "source": source, "talker_alias": alias,
                              "audio_path": "x.mp3"})
    return db.get_call(call_id)


def learn(db, source, sign):
    with db._lock:
        db._conn.executescript(SPEAKERS_SCHEMA)
        db._conn.execute("INSERT INTO radio_units (source, unit, shown, times, last_seen) VALUES (?, ?, ?, 2, ?)",
                         (source, sign.replace("-", ""), sign, NOW))
        db._conn.commit()


def test_which_aliases_are_call_signs():
    for alias in ("1783", "17-81", "Medic 27", "Engine 2011", "46"):
        assert call_sign(alias, "1117083"), alias
    for alias in ("County", "Dispatch", "Northampton County", "1117083", "10-4", "", None, "13:46"):
        assert not call_sign(alias, "1117083"), alias
    # An alias that is only the radio ID is no call sign, however short.
    assert not call_sign("4021", "4021")


def test_the_talking_unit_comes_from_its_alias_or_its_learned_sign(tmp_path):
    db = Database(tmp_path / "calls.db")
    learn(db, "1117090", "17-90")
    hints = LearnedHints(tmp_path / "calls.db", HintsConfig())
    # Each call on a talkgroup of its own, so only the talker counts.
    # The From column's "1783 (1117083)": alias 1783, radio ID 1117083.
    assert hints.talkers(add_talk(db, NOW, "1117083", "1783", talkgroup="1")) == ["1783"]
    # A name or the radio ID as alias: the sign speakers.py learned for the radio ID.
    assert hints.talkers(add_talk(db, NOW, "1117090", "County", talkgroup="2")) == ["17-90"]
    assert hints.talkers(add_talk(db, NOW, "1117090", "1117090", talkgroup="3")) == ["17-90"]
    assert hints.talkers(add_talk(db, NOW, "1117090", None, talkgroup="4")) == ["17-90"]
    # Nothing learned for the radio ID and no call-sign alias, or radio ID 0 and no alias: nothing.
    assert hints.talkers(add_talk(db, NOW, "1117099", "Dispatch", talkgroup="5")) == []
    assert hints.talkers(add_talk(db, NOW, "0", None, talkgroup="6")) == []
    assert hints.talkers(add_talk(db, NOW, "", "County", talkgroup="7")) == []
    # Off with the other learned hints, and nothing without a call.
    off = LearnedHints(tmp_path / "calls.db", HintsConfig(enabled=False))
    assert off.talkers(add_talk(db, NOW, "1117083", "1783", talkgroup="8")) == []
    assert hints.talkers(None) == []
    # No call log yet: the alias still counts.
    assert LearnedHints(tmp_path / "missing.db", HintsConfig()).talkers(
        {"source": "1117083", "talker_alias": "1783", "talkgroup": TALKER_TG, "call_time": NOW}) == ["1783"]


def test_units_heard_lately_on_the_talkgroup_follow(tmp_path):
    db = Database(tmp_path / "calls.db")
    learn(db, "1117046", "17-46")
    add_talk(db, NOW - 20 * 60, "1117050", "1750")              # too long ago
    add_talk(db, NOW - 8 * 60, "1117046", None)                 # learned sign only
    add_talk(db, NOW - 6 * 60, "0", "Medic 27")                 # alias without a radio ID
    add_talk(db, NOW - 5 * 60, "1117060", "1760", talkgroup="11002")   # another talkgroup
    add_talk(db, NOW - 4 * 60, "0", None)                       # nothing to go on
    add_talk(db, NOW - 3 * 60, "1117083", "1783")               # the talker itself, earlier: once
    add_talk(db, NOW - 2 * 60, "1117081", "County")             # a name, nothing learned: left out
    add_talk(db, NOW - 60, "1117046", None)                     # heard again: once, as its newest
    add_talk(db, NOW + 60, "1117070", "1770")                   # after the call
    call = add_talk(db, NOW, "1117083", "1783")
    hints = LearnedHints(tmp_path / "calls.db", HintsConfig())
    # Least important first, like the other lists: the talker last, then the newest unit heard.
    assert hints.talkers(call) == ["Medic 27", "17-46", "1783"]
    # A call with radio ID 0 and no alias still gets the talkgroup's recent units.
    assert hints.talkers(add_talk(db, NOW, "0", None)) == ["Medic 27", "17-46", "1783"]
    # A quiet talkgroup: nothing.
    assert hints.talkers(add_talk(db, NOW, "0", None, talkgroup="11099")) == []


def test_at_most_a_few_recent_talkers(tmp_path):
    db = Database(tmp_path / "calls.db")
    for i in range(20):
        add_talk(db, NOW - 300 + i, f"11171{i:02d}", f"17{i + 10}")
    terms = LearnedHints(tmp_path / "calls.db", HintsConfig()).talkers(add_talk(db, NOW, "1117083", "1783"))
    assert terms == ["1723", "1724", "1725", "1726", "1727", "1728", "1729", "1783"]


def test_units_codes_csv_knows_are_written_its_way(tmp_path):
    path = tmp_path / "codes.csv"
    path.write_text("type,code,meaning,applies_to,prompt\n"
                    "unit-suffix,81-89,Ambulance,ems,\n"
                    "station,17,Bushkill Fire,fire-ems,\n"
                    "police-esn,27,Palmer Twp PD,police,\n", encoding="utf-8")
    book = CodeBook(path)
    assert written("17-81", book, ("Norco Ops 1", None)) == "1781"
    assert written("17 81", book, ("Norco Ops 1", None)) == "1781"
    assert written("27-4", book, ("Co PD S1 Patch", None)) == "274"
    # Not a unit codes.csv knows (station 55), or no codes list: as heard.
    assert written("55-81", book, ("Norco Ops 1", None)) == "55-81"
    assert written("17-81") == "17-81"
    assert written("medic 27") == "Medic 27" and written("ems 15") == "EMS 15"
    assert written("ENGINE 12") == "Engine 12" and written("EMS 15") == "EMS 15"
    assert written("Medic 27", book) == "Medic 27"

    db = Database(tmp_path / "calls.db")
    learn(db, "1117081", "17-81")
    call = add_talk(db, NOW, "1117081", None)
    call["talkgroup_label"] = "Norco Ops 1"
    assert LearnedHints(tmp_path / "calls.db", HintsConfig()).talkers(call, book) == ["1781"]


def test_learned_signs_only_reads(tmp_path):
    db = Database(tmp_path / "calls.db")
    # Before speakers.py made its table: nothing, no error.
    assert learned_signs(db._conn, ["1117083"]) == {}
    learn(db, "1117083", "17-83")
    assert learned_signs(db._conn, ["1117083", " 1117083 ", "0", "", None, "1117099"]) == {"1117083": "17-83"}
    assert SpeakerBook(db)._learned("1117083") == "17-83"


def test_the_talkers_share_is_given_back_when_there_are_none():
    assert sum(SHARES.values()) == PROMPT_CHARS == sum(shares(False).values())
    # Without talkers the shares are T5's.
    assert shares(False) == {"places": 160, "codes": 60, "corrections": 80, "learned": 110, "talkers": 0,
                             "vocabulary": 190}
    # The lists of T5, cut as they were then (kept counts from master's hints.py, 2026-12-19).
    for lists, limit, kept in [
            (dict(places=streets(25), codes=codes(15), corrections=fixes(21), learned=units(12),
                  vocabulary=vocabulary(36)), 600,
             {"places": 10, "codes": 9, "corrections": 6, "learned": 9, "vocabulary": 26}),
            (dict(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                  vocabulary=vocabulary(120)), 300,
             {"places": 5, "codes": 5, "corrections": 3, "learned": 4, "vocabulary": 12}),
            (dict(places=streets(250), codes=codes(400), corrections=fixes(900), learned=units(150),
                  vocabulary=vocabulary(2000)), 600,
             {"places": 10, "codes": 7, "corrections": 6, "learned": 9, "vocabulary": 20})]:
        held = share_out(**lists, limit=limit)
        assert held.kept == {**kept, "talkers": 0}
        assert held.terms == [t for kind in ("places", "codes", "corrections", "learned", "vocabulary")
                              for t in lists[kind][len(lists[kind]) - kept[kind]:]]
        assert "talkers" not in held.summary()


def test_talkers_keep_their_share_in_a_full_list():
    talkers = ["Medic 27", "1746", "1750", "1760", "1770", "1783"]
    held = share_out(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                     vocabulary=vocabulary(120), talkers=talkers)
    assert len(", ".join(held.terms)) <= 600
    assert held.kept["talkers"] == 6
    # Right before the vocabulary, the talker last of them.
    at = held.terms.index("1783")
    assert held.terms[at - 5:at + 1] == talkers and held.terms[at + 1].startswith("Tac ")
    assert " talkers 6 vocab " in held.summary()
    # A long talkers list is cut to its share like the others, keeping the talker.
    many = [f"Engine {200 + i}" for i in range(30)] + ["1783"]
    held = share_out(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                     vocabulary=vocabulary(120), talkers=many)
    assert len(", ".join(held.terms)) <= 600
    assert "1783" in held.terms and 0 < held.kept["talkers"] < 31
    assert f"talkers {held.kept['talkers']}/31" in held.summary()


def test_the_service_puts_the_talker_in_the_hint_list(tmp_path, caplog):
    config = Config()
    config.base_dir = tmp_path
    (tmp_path / "vocabulary.txt").write_text("\n".join(vocabulary(120)) + "\n", encoding="utf-8")
    db = Database(tmp_path / "calls.db")
    learn(db, "1117046", "1746")
    add_talk(db, NOW - 120, "1117046", None)
    worker = TranscriptionWorker(config, db, None, CodeBook(None), hints=LearnedHints(tmp_path / "calls.db", config.hints))
    call = add_talk(db, NOW, "1117083", "1783")
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.hints"):
        terms = worker.prompt_terms("Co PD S1 Patch", None, call=call)
    assert len(", ".join(terms)) <= 600
    at = terms.index("1783")
    assert terms[at - 1] == "1746" and terms[at + 1].startswith("Tac ")
    line = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and r.getMessage().startswith("Call ")][-1]
    assert line.startswith(f"Call {call['id']} hints ") and " talkers 2 vocab " in line

    # Radio ID 0, no alias, on a talkgroup with nobody heard lately: exactly the list without talkers.
    quiet = add_talk(db, NOW, "0", None, talkgroup="11099")
    before = share_out(worker.placebook.prompt_terms("Co PD S1 Patch", None), worker.codebook.prompt_terms(),
                       worker.corrections.prompt_terms(), worker.hints.terms("11099", NOW), worker.vocabulary,
                       limit=600)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sdrtrunk_transcriber.hints"):
        assert worker.prompt_terms("Co PD S1 Patch", None, call=quiet) == before.terms
    assert caplog.records[-1].getMessage() == f"Call {quiet['id']} {before.summary()}"
    assert "talkers" not in before.summary()


def test_a_sign_heard_once_is_not_hinted_and_alias_zero_is_no_sign(tmp_path):
    """T27 review F2, F3: a call sign speakers.py learned from one call isn't fed back to Whisper yet (one
    mishearing could make itself stick); an alias of "0" (no radio ID) is not a call sign."""
    db = Database(tmp_path / "calls.db")
    with db._lock:
        db._conn.executescript(SPEAKERS_SCHEMA)
        db._conn.execute("INSERT INTO radio_units (source, unit, shown, times, last_seen) VALUES (?, ?, ?, 1, ?)",
                         ("1117083", "1783", "17-83", NOW))
        db._conn.commit()
    assert learned_signs(db._conn, ["1117083"], min_times=2) == {}
    assert learned_signs(db._conn, ["1117083"]) == {"1117083": "17-83"}
    assert SpeakerBook(db)._learned("1117083") == "17-83"   # labels still use it, as before
    assert not call_sign("0", "") and not call_sign("000", None) and call_sign("1783", "")


def test_the_hint_list_knows_its_talkers():
    """T29: share_out says which kept terms came from the talkers list, cut or not, so the junk filter can
    leave them alone. A term another list offered too is a talker's all the same (T29 recheck N1)."""
    held = share_out(places=["Northampton Street"], codes=["10-4"], learned=["Medic 27"],
                     talkers=["1746", "Medic 27", "1783"])
    assert held.terms == ["Northampton Street", "10-4", "1746", "Medic 27", "1783"]
    assert held.terms.talkers == {"1746", "medic 27", "1783"}
    held = share_out(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                     vocabulary=vocabulary(120), talkers=[f"Engine {200 + i}" for i in range(30)] + ["1783"])
    assert held.terms.talkers == {t.lower() for t in held.terms if t.startswith("Engine 2") or t == "1783"}
    assert "1783" in held.terms.talkers and "engine 200" not in held.terms.talkers   # cut: not in the list
    assert share_out(places=["Northampton Street"]).terms.talkers == frozenset()


def test_a_talker_that_is_also_vocabulary_is_no_echo_either():
    """T29 recheck N1 (undoing review F1): Medic 7 talked lately and is in the vocabulary too. It is a
    talker's sign all the same, so it breaks the run: Medic 5 and Medic 9 alone are no echo, and the call is
    kept. Before talker hints (a plain list) the three were cut. Losing a real list of units is worse than
    leaving an occasional echoed hint in the text."""
    held = share_out(vocabulary=["Medic 5", "Medic 7", "Medic 9"], talkers=["Medic 7"])
    assert held.terms.talkers == {"medic 7"}
    text = "Medic 5, Medic 7, Medic 9."
    assert remove_junk(text, -0.3, held.terms, not_echo=held.terms.talkers) == (text, [])
    assert remove_junk(text, -0.3, ["Medic 5", "Medic 7", "Medic 9"]) == ("", ["hint echo"])
    # Nothing but those, in hint order, with Whisper known to be unsure: still the whole-call echo (F2).
    assert remove_junk(text, -0.9, held.terms, not_echo=held.terms.talkers) == ("", ["hint echo"])
    # Cut to fit: the same, a talker another kind offered too is a talker here.
    held = share_out(places=streets(25), codes=codes(40), corrections=fixes(60), learned=units(12),
                     vocabulary=vocabulary(120) + ["Medic 7"], talkers=["1746", "Medic 7"])
    assert "Medic 7" in held.terms and "1746" in held.terms
    assert {"medic 7", "1746"} <= held.terms.talkers


def test_talkers_that_are_also_learned_units_read_in_order_are_kept():
    """T29 recheck N1: on a fire/EMS talkgroup the units on the air are often learned units as well.
    Dispatch reading them out in the order they talked, with Whisper fairly sure, keeps them all."""
    units_on_air = ["Medic 27", "Engine 12", "Ladder 5"]
    held = share_out(places=["Elm Road"], codes=["10-4"], learned=units_on_air, talkers=units_on_air)
    assert held.terms == ["Elm Road", "10-4", "Medic 27", "Engine 12", "Ladder 5"]
    assert held.terms.talkers == {"medic 27", "engine 12", "ladder 5"}
    text = "Medic 27, Engine 12, Ladder 5, respond to Elm Road."
    assert remove_junk(text, -0.2, held.terms, not_echo=held.terms.talkers) == (text, [])
    # Unsure, but the call says more than the units: kept too.
    assert remove_junk(text, -0.9, held.terms, not_echo=held.terms.talkers) == (text, [])
    # Without the talkers (a plain list) the three were cut as an echo.
    assert remove_junk(text, -0.2, list(held.terms)) == ("respond to Elm Road.", ["hint echo"])


def test_the_service_keeps_units_read_out_in_hint_order(tmp_path):
    """T27 review F1: three units heard lately on the talkgroup, read out by dispatch in the order they
    talked, are kept; three vocabulary terms in hint-list order are still an echo."""
    config = Config()
    config.base_dir = tmp_path
    (tmp_path / "vocabulary.txt").write_text("Tac 1\nTac 2\nTac 3\n", encoding="utf-8")
    db = Database(tmp_path / "calls.db")
    add_talk(db, NOW - 180, "1117046", "1746")
    add_talk(db, NOW - 120, "1117050", "1750")
    worker = TranscriptionWorker(config, db, None, CodeBook(None), hints=LearnedHints(tmp_path / "calls.db", config.hints))
    call = add_talk(db, NOW, "1117083", "1783")
    terms = worker.prompt_terms("Co PD S1 Patch", None, call=call)
    assert terms[-6:] == ["1746", "1750", "1783", "Tac 1", "Tac 2", "Tac 3"]
    assert terms.talkers == {"1746", "1750", "1783"}
    context = ("Co PD S1 Patch", None)
    text, junk = worker._finish(Transcript("Copy, 1746, 1750, 1783, meet at the lot.", -0.5), terms, call, context)
    assert text == "Copy, 1746, 1750, 1783, meet at the lot." and junk == []
    text, junk = worker._finish(Transcript("Copy, Tac 1, Tac 2, Tac 3, meet at the lot.", -0.5), terms, call, context)
    assert text == "Copy, meet at the lot." and junk == ["hint echo"]
    # Without the talkers' list (a plain list of the same terms) the units were cut as an echo.
    text, junk = worker._finish(Transcript("Copy, 1746, 1750, 1783, meet at the lot.", -0.5), list(terms), call,
                                context)
    assert text == "Copy, meet at the lot." and junk == ["hint echo"]


def test_live_history_refresh_never_blocks_or_uses_future_hints(tmp_path, monkeypatch):
    import threading
    from sdrtrunk_transcriber.hints import LiveHints

    hints = LiveHints(tmp_path / "calls.db", HintsConfig())
    started, release = threading.Event(), threading.Event()
    scans = []

    def slow_scan(when):
        scans.append(when)
        started.set()
        assert release.wait(5)
        return {"places": {"": ["Main Street"]}, "units": {}}

    monkeypatch.setattr(hints, "_build_history", slow_scan)
    try:
        assert hints.history(NOW)["places"] == {}
        assert started.wait(2)
        assert hints.history(NOW + 1)["places"] == {}
        release.set()
        hints._refresh.join(2)
        assert hints.history(NOW)["places"][""] == ["Main Street"]
        assert hints.history(NOW - 1)["places"] == {}
        assert scans == [NOW]

        release.clear()
        started.clear()
        later = NOW + hints.config.refresh_minutes * 60
        assert hints.history(later)["places"][""] == ["Main Street"]
        assert started.wait(2)
        assert hints.history(later + 1)["places"][""] == ["Main Street"]
    finally:
        release.set()
        assert hints.stop()
    hints.history(later + 86400)
    assert scans == [NOW, later]
