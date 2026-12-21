import json
import shutil
import subprocess

import pytest

from sdrtrunk_transcriber import audio, webapp
from sdrtrunk_transcriber.accuracy import timed_words
from sdrtrunk_transcriber.backends import Segment, Transcript, clean_segments
from test_service import CALL, FakeBackend, make_client, make_mp3, post, sdrtrunk_body


def test_word_time_on_original_and_removed_segments():
    seg = Segment("test", -0.7, 0.1, (("test", 2., 2.3, .45),))
    result = clean_segments([Segment("you", -.8, .1, (("you", 0, .1, .1),)), seg], .6, -1)
    assert result.words == seg.words
    rate = audio.WHISPER_RATE
    word, = timed_words(result.words, [(rate, 2 * rate)], 5)
    assert word["start"] == pytest.approx(3 - audio.TONE_GAP_S, abs=.001)
    assert word["probability"] == .45


def test_dashboard_health_and_word_review(make_client):
    class Timed(FakeBackend):
        def transcribe(self, samples, prompt):
            return Transcript("Testing radio", -.4, (("Testing", 0, .4, .53), ("radio", .5, .8, .93)))
    client, _ = make_client(backend=Timed())
    with client:
        assert client.get("/api/health").json()["stale"]
        assert "Transcript review" in client.get("/accuracy").text
        assert post(client, sdrtrunk_body(CALL, make_mp3(2))).status_code == 200
        assert client.app.state.worker.wait_idle()
        record, = client.get("/api/accuracy").json()["timed"]
        assert record["words"][0]["probability"] == .53
        db = client.app.state.db
        db.update_call(record["id"], transcript_raw="different")
        assert not client.get("/api/accuracy").json()["timed"]


def test_human_feedback_and_repeated_terms(make_client):
    client, _ = make_client()
    with client:
        db = client.app.state.db
        for i in range(4):
            key = db.insert_call(dict(call_time=1000+i, received_at=1000+i, audio_path="test.mp3",
                                      talkgroup="1", talkgroup_label="Test"))
            db.update_call(key, transcript="station one respond anywhere", status="done")
            if i < 2:
                db.update_call(key, transcript="station one respond Westville", corrected_at=2000)
        db.update_call(key, second_look=json.dumps({"changed":True,"before":{"transcript":"earlier"}}))
        api = f"/api/accuracy/{key}/"
        assert client.post(api+"better").status_code == 200
        data = client.get("/api/accuracy").json()
        assert data["suggestions"] == [{"term":"westville","count":2}]
        assert data["patterns"][0]["count"] == 4
        assert data["votes"] == {"better":1}
        assert client.post(api+"same").status_code == 200
        assert client.get("/api/accuracy").json()["votes"] == {"same":1}
        assert client.post(api+"clear").status_code == 200
        assert not client.get("/api/accuracy").json()["votes"]
        db.update_call(key, corrected_at=3000)
        assert client.post(api+"better").status_code == 409
        assert client.post(api+"invalid").status_code == 400


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_review_js():
    script = webapp.page("accuracy.html").split("<script>")[1].split("</script>")[0]
    subprocess.run(["node", "--check"], input=script.encode(), check=True)
