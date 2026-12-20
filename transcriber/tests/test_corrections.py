"""Learned corrections from the Edit button, and the junk filter for made-up text."""

from fastapi.testclient import TestClient

from sdrtrunk_transcriber.backends import Backend, Transcript
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.backends import Segment
from sdrtrunk_transcriber.corrections import CorrectionBook, learn_pairs
from sdrtrunk_transcriber.junk import drop_trailing_stock, remove_junk
from sdrtrunk_transcriber.server import create_app
from sdrtrunk_transcriber.worker import load_vocabulary

from test_service import CALL, make_mp3, post, sdrtrunk_body


# ---- learning from an edit

def test_replaced_words_are_learned():
    assert learn_pairs("Engine 2311 responding to never mind street", "Engine 2311 responding to Nevin Street") \
        == [("never mind", "Nevin")]
    assert learn_pairs("Medic 20 81 on location", "Medic 2081 on location") == [("20 81", "2081")]


def test_one_off_edits_are_not_learned():
    # Added or removed words, capitals only, lone numbers, everyday words, long rewrites
    assert learn_pairs("Engine 12 responding", "Engine 12 is responding") == []
    assert learn_pairs("engine 12 responding", "Engine 12 responding") == []
    assert learn_pairs("Engine 12 responding", "Engine 14 responding") == []
    assert learn_pairs("the car is on the left", "a car is on the left") == []
    assert learn_pairs("one two three four five six", "seven eight nine ten eleven twelve") == []


def test_learned_corrections_apply_to_later_calls(tmp_path):
    path = tmp_path / "corrections.csv"
    book = CorrectionBook(path)
    learned = book.learn("Units respond to never mind street", "Units respond to Nevin Street")
    assert [(r["heard"], r["correct"], r["count"], r["source"]) for r in learned] == [
        ("never mind", "Nevin", "1", "seen once")]
    assert path.exists()
    # Made once, it waits: not applied, not a hint.
    assert CorrectionBook(path).normalize("Medic 20, Never Mind Street") == "Medic 20, Never Mind Street"
    assert CorrectionBook(path).prompt_terms() == []

    learned = book.learn("Engine on never mind street", "Engine on Nevin Street")
    assert [(r["count"], r["source"]) for r in learned] == [("2", "learned")]
    fresh = CorrectionBook(path)
    assert fresh.items()[0].count == 2
    assert fresh.normalize("Medic 20, Never Mind Street and Ninth") == "Medic 20, Nevin Street and Ninth"
    # Whole words only
    assert fresh.normalize("whenever mindful") == "whenever mindful"
    assert fresh.prompt_terms() == ["Nevin"]

    assert book.forget("never mind", "Nevin")
    assert CorrectionBook(path).normalize("never mind") == "never mind"


def test_one_off_fix_does_not_spread_to_other_calls(tmp_path):
    """E2 A7: a word fixed once in one call (here "bravo" really was "Brady" in that call only) used to
    change "bravo" in every later call on every talkgroup."""
    path = tmp_path / "corrections.csv"
    book = CorrectionBook(path)
    book.learn("Officer bravo on scene", "Officer Brady on scene")
    for label in ("Easton PD", "Fire Dispatch"):
        assert book.normalize("Unit bravo 12 responding", label) == "Unit bravo 12 responding"
    assert book.prompt_terms() == []
    # Undo removes the waiting row as well.
    assert book.forget("bravo", "Brady")
    assert book.items() == []


def test_same_fix_twice_in_one_edit_counts_once(tmp_path):
    """Review finding F2: one edit that fixes the same words twice in a call is still one time, so it
    waits like any other first fix (and the page shows it once)."""
    path = tmp_path / "corrections.csv"
    book = CorrectionBook(path)
    learned = book.learn("never mind said never mind", "Nevin said Nevin")
    assert [(r["heard"], r["correct"], r["count"], r["source"]) for r in learned] == [
        ("never mind", "Nevin", "1", "seen once")]
    assert CorrectionBook(path).normalize("never mind") == "never mind"
    # Differences in capitals are the same fix too.
    learned = book.learn("Never Mind and never mind", "Nevin and nevin")
    assert [(r["count"], r["source"]) for r in learned] == [("2", "learned")]
    assert CorrectionBook(path).normalize("never mind") == "Nevin"


def test_rows_from_before_the_rule_keep_working(tmp_path):
    """Rows the page learned before (source "learned", count 1) and hand-made rows apply as before; a
    "seen once" row applies once its count is 2 or more, also when set by hand."""
    path = tmp_path / "corrections.csv"
    path.write_text("heard,correct,talkgroup,hint,count,source\r\n"
                    "never mind,Nevin,,yes,1,learned\r\n"
                    "palmer town ship,Palmer Township,,yes,,\r\n"
                    "free mans burg,Freemansburg,,yes,1,seen once\r\n"
                    "for kes,Forks,,yes,2,seen once\r\n", encoding="utf-8")
    book = CorrectionBook(path)
    text = "never mind and palmer town ship and free mans burg and for kes"
    assert book.normalize(text) == "Nevin and Palmer Township and free mans burg and Forks"
    assert sorted(book.prompt_terms()) == ["Forks", "Nevin", "Palmer Township"]
    # A second fix of a learned row only counts it again.
    book.learn("go to never mind", "go to Nevin")
    row = next(c for c in CorrectionBook(path).items() if c.heard == "never mind")
    assert (row.count, row.source) == (2, "learned")
    # And the waiting one is used after its second fix.
    book.learn("in free mans burg", "in Freemansburg")
    assert CorrectionBook(path).normalize("free mans burg") == "Freemansburg"


def test_hand_made_rows_and_talkgroup_scope(tmp_path):
    path = tmp_path / "corrections.csv"
    path.write_text("heard,correct,talkgroup,hint,count,source\n"
                    "palmer town ship,Palmer Township,,yes,,\n"
                    "station 20,Station 20,Easton,no,,\n", encoding="utf-8")
    book = CorrectionBook(path)
    assert book.normalize("Palmer town ship fire") == "Palmer Township fire"
    assert book.normalize("go to station 20", "Easton Fire") == "go to Station 20"
    assert book.normalize("go to station 20", "Bethlehem Fire") == "go to station 20"
    assert book.prompt_terms() == ["Palmer Township"]


def test_sample_vocabulary_is_ignored(tmp_path):
    path = tmp_path / "vocabulary.txt"
    path.write_text("# comment\nDispatch\nEngine 12\nMedic 4\nBattalion 1\n10-4\nMain Street\n", encoding="utf-8")
    assert load_vocabulary(path) == []
    path.write_text("Dispatch\nMedic 2081\n", encoding="utf-8")
    assert load_vocabulary(path) == ["Dispatch", "Medic 2081"]


# ---- junk filter, with real transcripts from the call log

def test_low_confidence_stock_phrase_is_dropped():
    assert remove_junk("Thank you.", -0.82, []) == ("", ["stock phrase"])
    assert remove_junk("Thank you very much.", -0.9, [])[0] == ""
    # Confident, or part of a real message: kept
    assert remove_junk("Thank you.", -0.3, [])[0] == "Thank you."
    assert remove_junk("10-4, thank you.", -0.9, [])[0] == "10-4, thank you."


def test_made_up_thank_you_after_real_speech_is_dropped():
    """E2 A16: Whisper tacks "Thank you." on the squelch tail of a real call, as its own last segment,
    and marks it unlikely."""
    speech = Segment(" Engine 2311 responding to Main Street.", -0.35, 0.02)
    for tail in (Segment(" Thank you.", -1.05, 0.1),      # low confidence
                 Segment(" Thank you.", -0.4, 0.85),      # likely no speech
                 Segment(" Bye-bye.", -0.9, None),
                 Segment(" you", -1.4, 0.3)):
        kept, dropped = drop_trailing_stock([speech, tail], -0.7, 0.6)
        assert (kept, dropped) == ([speech], True), tail


def test_real_thank_you_and_other_calls_are_unchanged():
    speech = Segment(" Engine 2311 responding to Main Street.", -0.35, 0.02)
    sure = Segment(" Thank you.", -0.3, 0.05)
    unchanged = [
        [speech, sure],                                          # a dispatcher really said it
        [speech, Segment(" Thank you.", None, None)],            # nothing to go on (whisper.cpp)
        [Segment(" Thank you.", -1.2, 0.2)],                     # the whole call: remove_junk decides
        [Segment(" Thank you.", -1.2, 0.2), Segment(" Bye.", -1.1, 0.3)],
        [Segment(" Thank you.", -1.2, 0.2), speech],             # not the last segment
        [speech, Segment(" 10-4, thank you.", -1.2, 0.2)],       # more than the stock phrase
        [speech, Segment(" Never.", -1.2, 0.2)],                 # may be a misheard Nevin
        [speech],
        [],
    ]
    for segments in unchanged:
        kept, dropped = drop_trailing_stock(segments, -0.7, 0.6)
        assert kept == segments and dropped is False, segments
    # Only the last one goes; an earlier unsure "thanks" stays.
    early = Segment(" Thanks.", -1.3, 0.1)
    assert drop_trailing_stock([speech, early, Segment(" Thank you.", -1.0, 0.1)], -0.7, 0.6) == (
        [speech, early], True)


def test_clean_segments_drops_an_unlikely_trailing_thank_you():
    """E2 A16 wired (T29): the backends' segment cleanup drops a "Thank you." Whisper tacked on after real
    speech and marked unlikely, and keeps one it was sure of."""
    from sdrtrunk_transcriber.backends import STOCK_PHRASE_LOGPROB, clean_segments
    assert STOCK_PHRASE_LOGPROB == Config().transcription.stock_phrase_logprob == -0.7
    speech = Segment(" Engine 2311 responding to Main Street.", -0.35, 0.02)
    unsure = clean_segments([speech, Segment(" Thank you.", -1.05, 0.1)], 0.6, -1.0)
    assert unsure.text == "Engine 2311 responding to Main Street." and unsure.confidence == -0.35
    # Likely no speech but not under log_prob_threshold, so Whisper's own silence rule kept it.
    assert clean_segments([speech, Segment(" Bye.", -0.5, 0.8)], 0.6, -1.0).text == \
        "Engine 2311 responding to Main Street."
    sure = clean_segments([speech, Segment(" Thank you.", -0.3, 0.05)], 0.6, -1.0)
    assert sure.text == "Engine 2311 responding to Main Street. Thank you." and sure.confidence == -0.325
    # The threshold given wins over the default; a whole call of "Thank you." is left to remove_junk.
    assert clean_segments([speech, Segment(" Thank you.", -1.05, 0.1)], 0.6, -1.0, -1.2).text.endswith("Thank you.")
    assert clean_segments([Segment(" Thank you.", -0.9, 0.1)], 0.6, -1.0).text == "Thank you."


def test_both_backends_drop_the_trailing_thank_you(monkeypatch):
    """faster-whisper and whisper.cpp both pass [transcription] stock_phrase_logprob to the cleanup."""
    import sys
    import types

    import numpy as np

    from sdrtrunk_transcriber import backends

    said = [(" Medic 4581 on scene.", -0.3, 0.02), (" Thank you.", -0.9, 0.1)]

    class FakeModel:
        def __init__(self, model, **kwargs):
            pass

        def transcribe(self, samples, **kwargs):
            return iter([types.SimpleNamespace(text=t, avg_logprob=p, no_speech_prob=n) for t, p, n in said]), None

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"text": "".join(t for t, _, _ in said),
                    "segments": [{"text": t, "avg_logprob": p, "no_speech_prob": n} for t, p, n in said]}

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    samples = np.zeros(16000, dtype=np.float32)
    for name in ("faster-whisper", "whisper-cpp"):
        config = Config()
        config.transcription.backend = name
        backend = backends.create_backend(config)
        if name == "whisper-cpp":
            backend._session = types.SimpleNamespace(post=lambda *a, **k: FakeResponse())
        assert backend.transcribe(samples, "").text == "Medic 4581 on scene.", name
        # A lower setting keeps it: -0.9 is not under -1.0.
        config.transcription.stock_phrase_logprob = -1.0
        assert backend.transcribe(samples, "").text == "Medic 4581 on scene. Thank you.", name


def test_junk_docstring_matches_what_runs():
    """Review finding F4: the module docstring counts its patterns right and says where the trailing rule
    runs, so nobody reads it wrong."""
    import re

    from sdrtrunk_transcriber import junk
    doc = junk.__doc__
    count = {"three": 3, "four": 4, "five": 5, "six": 6}[re.search(r"(\w+) patterns", doc).group(1).lower()]
    assert count == sum(1 for line in doc.splitlines() if line.startswith("- "))
    assert "not used yet" not in " ".join(doc.split()).lower()
    assert "backends.clean_segments" in doc
    loop = "10-27, 10-4, 10-6, " + ", ".join(["10-4"] * 22) + ","
    assert remove_junk(loop, -0.5, []) == ("10-27, 10-4, 10-6, 10-4.", ["loop"])
    assert remove_junk("11-8, 10-4, Main Street, 11-8, 10-4, Main Street, 11-8, 10-4, Main Street,", -0.5, [])[0] \
        == "11-8, 10-4, Main Street."
    assert remove_junk("20-Ladder 1, " + ", ".join(["10-7"] * 20) + ", 10", -0.5, [])[0] == "20-Ladder 1, 10-7."
    # Said twice is normal radio talk
    assert remove_junk("10-4, 10-4.", -0.5, [])[0] == "10-4, 10-4."


def test_counting_runs_are_dropped():
    text = "Dispatch, Engine 12, 1, 10, 11, 11, 12, 13, 14, 14, 14, 15, 16, 16, 17, 18, 19, 20."
    cleaned, removed = remove_junk(text, -0.9, [])
    assert cleaned == "Dispatch, Engine 12."
    assert "counting" in removed


def test_hint_list_echo_is_dropped():
    prompt = ["Route 22", "Nazareth", "10-4", "10-23", "Medic 2081", "Engine 2311"]
    cleaned, removed = remove_junk("Medic 2081, Engine 2311, 10-4, 10-23, Nazareth.", -0.6, prompt)
    assert cleaned == "Medic 2081, Engine 2311, 10-4, 10-23, Nazareth."  # not in hint-list order
    cleaned, removed = remove_junk("Okay, Nazareth, 10-4, 10-23, Medic 2081, on scene.", -0.6, prompt)
    assert cleaned == "Okay, on scene." and removed == ["hint echo"]


def test_units_heard_lately_read_in_hint_order_are_no_echo():
    """T27 review F1: the hint list holds the units heard lately on the talkgroup (talkers), in the order
    they talked. A dispatcher reading three of them out is real speech, not an echo of the prompt."""
    prompt = ["Route 22", "Nazareth", "10-4", "10-23", "Medic 2081", "1746", "1750", "1783", "Engine 2311"]
    talkers = ["1746", "1750", "1783"]
    text = "Copy, 1746, 1750, 1783, respond to Route 22."
    assert remove_junk(text, -0.6, prompt) == ("Copy, respond to Route 22.", ["hint echo"])  # before T29
    assert remove_junk(text, -0.6, prompt, not_echo=talkers) == (text, [])
    # The talkers' signs are not hint terms at all here: next to other terms they neither count nor
    # join a run, so a unit and two codes stay.
    text = "10-23, Medic 2081, 1746, 1750 clear."
    assert remove_junk(text, -0.6, prompt, not_echo=talkers) == (text, [])
    # A real echo of the other kinds is still removed, exactly as before.
    echo = "Okay, Nazareth, 10-4, 10-23, Medic 2081, on scene."
    assert remove_junk(echo, -0.6, prompt, not_echo=talkers) == remove_junk(echo, -0.6, prompt) == \
        ("Okay, on scene.", ["hint echo"])
    # The other terms keep their places in the list: Medic 2081 to Engine 2311 is still too far a step.
    far = "Okay, 10-4, 10-23, Medic 2081, Engine 2311, on scene."
    assert remove_junk(far, -0.6, prompt, not_echo=talkers) == ("Okay, Engine 2311, on scene.", ["hint echo"])


def test_a_call_of_nothing_but_the_talkers_signs_is_an_echo_when_whisper_was_unsure():
    """T29 review F2: on noise Whisper may write out the talkers' part of its prompt and nothing else.
    That call is dropped when Whisper's confidence is known and under the stock-phrase rule's bar; with any
    other word in it, with Whisper confident, or with no confidence at all, the units are kept."""
    prompt = ["Route 22", "10-4", "1746", "1750", "1783", "Engine 2311"]
    talkers = ["1746", "1750", "1783"]
    assert remove_junk("1746, 1750, 1783.", -0.9, prompt, not_echo=talkers) == ("", ["hint echo"])
    # T29 recheck N2: only when Whisper is known to be unsure. No confidence (whisper.cpp may give none):
    # kept, though a stock phrase with no confidence is still dropped.
    assert remove_junk("1746, 1750, 1783.", None, prompt, not_echo=talkers) == ("1746, 1750, 1783.", [])
    assert remove_junk("Thank you.", None, prompt, not_echo=talkers) == ("", ["stock phrase"])
    # The bar is the stock-phrase setting: just under it dropped, at it kept, and a lower setting wins.
    assert remove_junk("1746, 1750, 1783.", -0.71, prompt, not_echo=talkers) == ("", ["hint echo"])
    assert remove_junk("1746, 1750, 1783.", -0.7, prompt, not_echo=talkers) == ("1746, 1750, 1783.", [])
    assert remove_junk("1746, 1750, 1783.", -0.9, prompt, -1.0, not_echo=talkers) == ("1746, 1750, 1783.", [])
    # A talker run that reaches into the other kinds counts too: 1783 then Engine 2311 is the next term.
    assert remove_junk("1750, 1783, Engine 2311.", -0.9, prompt, not_echo=talkers) == ("", ["hint echo"])
    # Confident: a dispatcher reading out the units, kept.
    assert remove_junk("1746, 1750, 1783.", -0.3, prompt, not_echo=talkers) == ("1746, 1750, 1783.", [])
    # Unsure, but with words of its own: kept.
    text = "1746, 1750, 1783, respond."
    assert remove_junk(text, -0.9, prompt, not_echo=talkers) == (text, [])
    # Not in hint order, or too short for a run: kept.
    assert remove_junk("1783, 1746, 1750.", -0.9, prompt, not_echo=talkers) == ("1783, 1746, 1750.", [])
    assert remove_junk("1746, 1750.", -0.9, prompt, not_echo=talkers) == ("1746, 1750.", [])


# ---- the Edit button end to end

class FixedBackend(Backend):
    name = "fake"

    def __init__(self, text):
        self.text, self.prompts = text, []

    def transcribe(self, samples, prompt):
        self.prompts.append(prompt)
        return Transcript(self.text, -0.3)


def test_edit_saves_learns_and_fixes_later_calls(tmp_path):
    config = Config()
    config.base_dir = tmp_path
    backend = FixedBackend("Engine 2311 to never mind street")
    with TestClient(create_app(config, backend_factory=lambda _c: backend)) as client:
        post(client, sdrtrunk_body(CALL, make_mp3(3.0)))
        assert client.app.state.worker.wait_idle()
        call = client.get("/api/calls").json()[0]
        assert call["transcript"] == "Engine 2311 to never mind street"

        reply = client.post(f"/api/calls/{call['id']}/transcript", json={"text": "Engine 2311 to Nevin Street"})
        assert reply.status_code == 200
        assert [(r["heard"], r["correct"]) for r in reply.json()["learned"]] == [("never mind", "Nevin")]
        saved = client.get("/api/calls").json()[0]
        assert saved["transcript"] == "Engine 2311 to Nevin Street"
        assert saved["corrected_at"]
        assert client.get("/api/calls?q=Nevin").json()[0]["id"] == call["id"]

        # Fixed once, the next call with the same mistake is left as Whisper wrote it ...
        post(client, sdrtrunk_body(CALL, make_mp3(3.0)))
        assert client.app.state.worker.wait_idle()
        second = client.get("/api/calls").json()[0]
        assert second["transcript"] == "Engine 2311 to never mind street"
        assert not backend.prompts[-1].endswith("Nevin")
        # ... and fixed again, it is learned
        reply = client.post(f"/api/calls/{second['id']}/transcript", json={"text": "Engine 2311 to Nevin Street"})
        assert [(r["count"], r["source"]) for r in reply.json()["learned"]] == [("2", "learned")]

        # The next call with the same mistake comes out fixed, and Whisper is given the spelling
        post(client, sdrtrunk_body(CALL, make_mp3(3.0)))
        assert client.app.state.worker.wait_idle()
        # Only the misheard words are learned; "street" was heard right and keeps Whisper's capitals
        assert client.get("/api/calls").json()[0]["transcript"] == "Engine 2311 to Nevin street"
        # Right before the unit talking (the upload's talker alias, hints.py talkers), which comes last here.
        assert backend.prompts[-1].split(", ")[-2:] == ["Nevin", "Engine 12"]

        assert client.get("/api/corrections").json()[0]["heard"] == "never mind"
        assert client.post("/api/corrections/forget", json={"heard": "never mind", "correct": "Nevin"}).status_code == 200
        assert client.get("/api/corrections").json() == []
        assert client.post("/api/calls/999/transcript", json={"text": "x"}).status_code == 404
        assert client.post(f"/api/calls/{call['id']}/transcript", json={"nope": 1}).status_code == 400
    assert (tmp_path / "corrections.csv").read_text(encoding="utf-8-sig").startswith("heard,correct")


def test_foreign_script_is_removed():
    # Real transcripts from the call log
    assert remove_junk("Engine 12,なしの11, 10-24.", -1.9, [])[0] == "Engine 12, 11, 10-24."
    assert remove_junk("We have up toとう 18-E2.", -2.0, [])[0] == "We have up to 18-E2."
    assert remove_junk("워널브롿, 인보 heights, 20-7, MS4", -3.6, []) == ("", ["foreign script"])
    # Accented Latin letters, curly quotes and dashes are fine
    assert remove_junk("St. Luke’s café — 10-4.", -0.3, []) == ("St. Luke’s café — 10-4.", [])
    # Off when the language isn't English
    assert remove_junk("Engine 12,なしの11.", -1.9, [], english_only=False)[0] == "Engine 12,なしの11."


def test_whisper_is_kept_from_writing_other_scripts():
    from sdrtrunk_transcriber.backends import non_english_tokens

    pieces = [" the", " Engine", " 10", "-4", " café", "’", " Из", "国", "�", " ف", "<|endoftext|>"]

    class Tokenizer:
        def token_to_id(self, token):
            return pieces.index(token)

        def decode(self, ids):
            return "".join(pieces[i] for i in ids)

    assert non_english_tokens(Tokenizer()) == [-1, 6, 7, 8, 9]

    class Broken:
        def token_to_id(self, token):
            raise RuntimeError("no tokenizer")

    assert non_english_tokens(Broken()) is None
