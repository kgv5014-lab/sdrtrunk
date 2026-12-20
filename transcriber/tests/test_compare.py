"""The before/after compare report."""

from fastapi.testclient import TestClient

from sdrtrunk_transcriber.compare import compare, report, word_error_rate
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.server import create_app

from test_corrections import FixedBackend
from test_service import CALL, make_mp3, post, sdrtrunk_body


def test_word_error_rate():
    assert word_error_rate("Engine 2311 to Nevin Street", "engine 2311 to nevin street.") == 0.0
    assert word_error_rate("Engine 2311 to Nevin Street", "Engine 2311 to never mind street") == 0.4
    assert word_error_rate("", "") == 0.0


def test_compare_scores_against_hand_fixes(tmp_path):
    config = Config()
    config.base_dir = tmp_path
    backend = FixedBackend("Engine 2311 to never mind street, thank you, thank you, thank you, thank you")
    with TestClient(create_app(config, backend_factory=lambda _c: backend)) as client:
        for _ in range(3):
            post(client, sdrtrunk_body(CALL, make_mp3(3.0)))
        assert client.app.state.worker.wait_idle()
        # The same fix on two calls: a fix is used from the second time it is made.
        fixed = client.get("/api/calls").json()[-2:]
        for call in fixed:
            client.post(f"/api/calls/{call['id']}/transcript", json={"text": "Engine 2311 to Nevin Street"})

    rows, summary = compare(config, backend, 10)
    assert summary["calls"] == 3 and summary["fixed"] == 2
    assert rows[0]["fixed"] and rows[0]["call"]["id"] in {call["id"] for call in fixed}
    assert rows[0]["before"] == "Engine 2311 to never mind street, thank you, thank you, thank you, thank you"
    assert rows[0]["after"] == "Engine 2311 to Nevin street, thank you."
    assert summary["after_wer"] < summary["before_wer"]
    page = report(rows, summary, "fake")
    assert "words wrong: before" in page and "Nevin" in page


def test_compare_hints_runs_with_and_without_learned_hints(tmp_path):
    config = Config()
    config.base_dir = tmp_path
    backend = FixedBackend("Engine 2311 on location")
    with TestClient(create_app(config, backend_factory=lambda _c: backend)) as client:
        for _ in range(2):
            post(client, sdrtrunk_body(CALL, make_mp3(3.0)))
        assert client.app.state.worker.wait_idle()

    prompts = []
    original = backend.transcribe
    backend.transcribe = lambda samples, prompt: prompts.append(prompt) or original(samples, prompt)
    rows, summary = compare(config, backend, 10, hints=True)
    assert summary["calls"] == 2 and summary["hints"]
    # Engine 2311 was heard only twice before, under min_count, so the learned hints add only the talker
    # (T29): the test call's alias ENGINE 12 is its call sign. No other lists, so that is all there is.
    assert prompts == ["", "Engine 12", "", "Engine 12"]
    assert "without learned hints" in report(rows, summary, "fake")


def test_compare_hints_scores_the_units_heard_lately(tmp_path):
    """T29: compare-hints gives each call the talkers it had at its time, the unit talking and the units
    heard on its talkgroup in the minutes before, like the service (worker.prompt_terms)."""
    config = Config()
    config.base_dir = tmp_path
    backend = FixedBackend("Copy, 1746, 1750, 1783, meet at the lot.")
    with TestClient(create_app(config, backend_factory=lambda _c: backend)) as client:
        for when, source, alias in ((1792656700, "1117046", "1746"), (1792656760, "1117050", "1750"),
                                    (1792656843, "1117083", "1783")):
            post(client, sdrtrunk_body({**CALL, "dateTime": str(when), "source": source, "talkerAlias": alias},
                                       make_mp3(2.0)))
        assert client.app.state.worker.wait_idle()
        saved = client.get("/api/calls").json()
    # The service kept the units read out (no hint echo) and so does compare.
    assert {c["transcript"] for c in saved} == {"Copy, 1746, 1750, 1783, meet at the lot."}

    prompts = []
    original = backend.transcribe
    backend.transcribe = lambda samples, prompt: prompts.append(prompt) or original(samples, prompt)
    rows, _summary = compare(config, backend, 10, hints=True)
    newest = rows[0]
    assert newest["call"]["talker_alias"] == "1783"
    # Newest call first: without learned hints, then with them, the units heard lately and the talker last.
    assert not {"1746", "1750", "1783"} & set(prompts[0].split(", "))
    assert prompts[1].split(", ")[-3:] == ["1746", "1750", "1783"]
    assert newest["after"] == "Copy, 1746, 1750, 1783, meet at the lot."
