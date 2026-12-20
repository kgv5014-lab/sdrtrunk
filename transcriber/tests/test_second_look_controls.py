"""Second look controls without a restart: on/off kept over config.toml, Run now, Pause tonight, the status,
the /api/second-look addresses (never for guests), the call log's status line and the tray's Second look menu.

Whisper is the stand-in of test_second_look.py, the calls are invented, everything is in a temporary folder.
The tray's functions are tested in tests/tray_second_look.ps1 with a stand-in for the transcriber; the tray
itself is never started.
"""

import http.server
import json
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import LIVE_PORTS
from sdrtrunk_transcriber import live, second_look, share
from sdrtrunk_transcriber.config import Config, load_config
from sdrtrunk_transcriber.second_look import SWITCH_FILE, Refused, SecondLook, clock_time
from sdrtrunk_transcriber.selfcheck import UNSURE
from sdrtrunk_transcriber.server import create_app
from test_second_look import (BASE, Hindsight, codebook, placebook, server_config,  # noqa: F401
                              setup, unsure_call_with_neighbours)

ROOT = Path(__file__).resolve().parents[1]


def tomorrow(hour: int, days: int = 1) -> float:
    """Tomorrow (or days from today) at hour:00 sharp."""
    return (datetime.now().replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=days)).timestamp()


class Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


def ready(config):
    """Calls of any age are candidates, and the second look is on in config.toml."""
    config.second_look.enabled = True
    config.second_look.min_age_minutes = 0
    config.second_look.max_age_hours = 100


def another_unsure_call(db, config) -> int:
    shutil.copy(config.data_path / "calls" / "1.wav", config.data_path / "calls" / "5.wav")
    when = int(time.time()) - 1800
    call_id = db.insert_call({**BASE, "talkgroup": "50000", "received_at": when, "call_time": when,
                              "audio_path": "calls/5.wav"})
    db.update_call(call_id, status="done", transcript="Engine 9711 to Zebulon Street", confidence=-1.1,
                   check_status=UNSURE, check_notes="Whisper unsure")
    return call_id


def careful_tries(backend) -> int:
    return sum(1 for _prompt, careful in backend.prompts if careful)


# ---- on/off

def test_on_off_is_kept_over_config_and_survives_a_new_second_look(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    assert look.switched() == (False, "config")
    status = look.set_on(True)
    assert (status["on"], status["why"], status["config_on"]) == (True, "override", False)
    saved = json.loads((config.data_path / SWITCH_FILE).read_text(encoding="utf-8"))
    assert saved["on"] is True and "delete this file" in saved["note"]
    # A restart (a new SecondLook) keeps it.
    again = SecondLook(config, db, worker)
    assert again.switched() == (True, "override")
    again.set_on(False)
    config.second_look.enabled = True
    assert SecondLook(config, db, worker).switched() == (False, "override")     # the switch wins
    # Deleting the file goes back to config.toml; a file that can't be read is left out.
    (config.data_path / SWITCH_FILE).unlink()
    assert SecondLook(config, db, worker).switched() == (True, "config")
    (config.data_path / SWITCH_FILE).write_text("not json", encoding="utf-8")
    assert SecondLook(config, db, worker).switched() == (True, "config")


def test_a_switch_file_in_another_encoding_is_not_set_and_kills_nothing(setup):
    """T32 recheck N1: Notepad's "Unicode" save (UTF-16) or stray bytes must not stop the second look:
    the file counts as not set (config.toml decides) and every control still answers. UTF-8 with a BOM
    (Notepad's "UTF-8 with BOM") is read as written."""
    config, db, worker, backend, call_id = setup
    config.second_look.enabled = True
    path = config.data_path / SWITCH_FILE
    path.write_text('{"on": false}', encoding="utf-16")
    look = SecondLook(config, db, worker)
    assert look.switched() == (True, "config")
    assert look.status()["on"] is True
    look.start()
    try:
        time.sleep(0.3)
        assert look._thread.is_alive()
        assert look.set_on(False)["on"] is False                  # a control rewrites it as UTF-8
        assert look.switched() == (False, "override")
    finally:
        look.stop()
    path.write_bytes(b"\xef\xbb\xbf" + b'{"on": false}')
    assert SecondLook(config, db, worker).switched() == (False, "override")
    path.write_bytes(b"\xff\xfe\x00garbage")
    assert SecondLook(config, db, worker).switched() == (True, "config")


def test_reads_and_changes_of_the_switch_never_collide(setup):
    """The loop and the page read the switch file while a click changes it. On Windows a file open for
    reading can't be replaced, and one being replaced can't be opened: neither may fail, and a read never
    falls back to config.toml meanwhile."""
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker)
    look.set_on(True)
    errors, reads, done = [], [], threading.Event()

    def reader():
        try:
            while not done.is_set():
                reads.append(look.switched())
                look.paused_until()
        except Exception as e:      # noqa: BLE001 - reported below
            errors.append(e)

    readers = [threading.Thread(target=reader) for _ in range(2)]
    for t in readers:
        t.start()
    try:
        for i in range(400):
            look._write_switch(on=True, paused_until=None if i % 2 else int(time.time()) + 3600)
    except Exception as e:          # noqa: BLE001
        errors.append(e)
    finally:
        done.set()
        for t in readers:
            t.join()
    assert not errors
    assert reads and set(reads) == {(True, "override")}


def test_a_switch_file_held_by_another_program(setup, monkeypatch, caplog):
    """Another program holding the file (a virus scanner): reads go by what it said before, with one warning;
    a change it keeps refusing is a Refused (a 409 with words), not an error. A file that is not JSON warns
    again each time it turns bad, not only the first time."""
    config, db, worker, backend, call_id = setup
    monkeypatch.setattr(second_look, "SWITCH_RETRY_S", 0)
    look = SecondLook(config, db, worker)
    look.set_on(True)
    path = config.data_path / SWITCH_FILE
    real_read, real_replace = Path.read_text, Path.replace
    held = {"read": False, "replace": False}

    def read_text(self, *a, **k):
        if held["read"] and self == path:
            raise PermissionError(13, "Access is denied")
        return real_read(self, *a, **k)

    def replace(self, target):
        if held["replace"] and Path(target) == path:
            raise PermissionError(13, "Access is denied")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "replace", replace)
    caplog.set_level("WARNING", logger=second_look.log.name)

    held["read"] = True
    assert look.switched() == (True, "override") and look.switched() == (True, "override")
    assert sum("can't be opened just now" in r.getMessage() for r in caplog.records) == 1
    held["read"] = False

    held["replace"] = True
    with pytest.raises(Refused, match="Couldn't save"):
        look.set_on(False)
    held["replace"] = False
    assert look.switched() == (True, "override")
    look.set_on(False)
    assert look.switched() == (False, "override")

    caplog.clear()
    path.write_text("not json", encoding="utf-8")
    assert look.switched() == (False, "config")
    look.set_on(True)
    path.write_text("[1, 2]", encoding="utf-8")
    assert look.switched() == (False, "config")
    assert sum("can't be read" in r.getMessage() for r in caplog.records) == 2


def test_config_toml_is_never_rewritten(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[second_look]\nenabled = false\n", encoding="utf-8")
    before = path.read_bytes()
    config = load_config(path)
    config.base_dir = tmp_path
    look = SecondLook(config, None, SimpleNamespace(selfcheck=None, backend=None))
    look.set_on(True)
    look.pause()
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["config.toml", SWITCH_FILE]


def test_off_stops_a_pass_after_the_try_in_hand(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    look = SecondLook(config, db, worker, clock=Clock(tomorrow(14)))
    look.run_now()
    tries = careful_tries(backend)
    backend.on_careful = lambda: (setattr(backend, "on_careful", None), look.set_on(False))
    assert look._step() == "waiting"
    # Only the try in hand: no second try, nothing written, not counted.
    assert careful_tries(backend) == tries + 1
    assert db.get_call(call_id)["second_look"] is None and look._done_tonight == 0
    status = look.status()
    assert status["state"] == "off" and not status["by_hand"] and status["last_pass"]["end"] == "switched off"
    assert look._step() == "off"
    with pytest.raises(Refused, match="switched off"):
        look.run_now()


# ---- Run now

def test_run_now_outside_the_night_hours(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    clock = Clock(tomorrow(14))
    look = SecondLook(config, db, worker, clock=clock)
    assert look._step() == "outside hours"
    status = look.status()
    assert status["state"] == "outside hours" and status["can_run"] and status["next_start"] == tomorrow(1, days=2)
    assert status["line"] == "Second look on (config.toml): next pass at 1:00 AM"
    status = look.run_now()
    assert status["by_hand"] and status["state"] == "starting" and not status["can_run"]
    assert status["line"] == "Second look on (config.toml): run now: starting"
    assert look._step() == "looked"
    assert json.loads(db.get_call(call_id)["second_look"])["changed"]
    # Nothing left: the pass ends by itself.
    assert look._step() == "none left"
    status = look.status()
    assert not status["by_hand"] and status["state"] == "outside hours"
    last = status["last_pass"]
    assert (last["kind"], last["looked"], last["changed"], last["end"]) == ("run now", 1, 1, "no calls left")
    assert last["started"] == clock() and last["ended"] == clock()
    assert status["tonight"] == {"looked": 1, "changed": 1, "most": 300}
    assert status["line"].endswith(". Last pass 2:00 PM: 1 looked at, 1 changed")
    assert set(status) == {"available", "on", "why", "config_on", "state", "by_hand", "paused_until", "in_hours",
                           "hours", "next_start", "tonight", "last_pass", "can_run", "line"}
    with pytest.raises(Refused, match="No calls marked still unsure"):
        look.run_now()


def test_run_now_gives_way_like_the_night(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    clock = Clock(tomorrow(14))
    look = SecondLook(config, db, worker, clock=clock)
    look.run_now()
    worker.last_call_at = time.monotonic()      # a call just came in
    assert look._step() == "waiting"
    status = look.status()
    assert status["state"] == "waiting" and status["by_hand"] and "run now: waiting" in status["line"]
    worker.last_call_at = 0.0
    worker._busy = True                         # a call in hand
    assert look._step() == "waiting"
    worker._busy = False

    # A live call arriving during the first try: no second try, nothing written or counted, and the pass
    # carries on once the radio is quiet.
    shutil.copy(config.data_path / "calls" / "1.wav", config.data_path / "calls" / "3.wav")
    live_call = db.insert_call({**BASE, "talkgroup": "30000", "received_at": int(time.time()),
                                "call_time": int(time.time()), "audio_path": "calls/3.wav"})

    def comes_in():
        backend.on_careful = None
        worker.submit(live_call)

    backend.on_careful = comes_in
    assert look._step() == "waiting"
    assert worker.wait_idle()
    assert db.get_call(live_call)["status"] == "done"
    assert db.get_call(call_id)["second_look"] is None and look._done_tonight == 0 and look._by_hand
    config.second_look.quiet_seconds = 0
    assert look._step() == "looked"
    assert json.loads(db.get_call(call_id)["second_look"])["changed"]


def test_run_now_refused(setup):
    config, db, worker, backend, call_id = setup
    look = SecondLook(config, db, worker, clock=Clock(tomorrow(14)))
    with pytest.raises(Refused, match="switched off"):
        look.run_now()
    ready(config)
    config.second_look.max_calls = 0
    with pytest.raises(Refused, match="the most for one night"):
        look.run_now()
    config.second_look.max_calls = 300
    config.second_look.min_age_minutes = 10 ** 6
    with pytest.raises(Refused, match="No calls marked still unsure"):
        look.run_now()
    assert not look._by_hand and look.status()["last_pass"] is None
    worker.selfcheck = None
    with pytest.raises(Refused, match="self-check"):
        look.run_now()


def test_the_nightly_cap_counts_run_now_too(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    config.second_look.max_calls = 1
    second = another_unsure_call(db, config)
    clock = Clock(tomorrow(14))
    look = SecondLook(config, db, worker, clock=clock)
    look.run_now()
    assert look._step() == "looked"
    # The cap ends the run now...
    assert look._step() == "cap" and not look._by_hand
    assert look.status()["last_pass"]["end"] == "the most for one night reached"
    # ...and that night's hours (2:00 the next morning belongs to the same night).
    clock.now = tomorrow(2, days=2)
    assert look._step() == "cap"
    status = look.status()
    assert status["state"] == "cap" and not status["can_run"] and "done for tonight (1 calls" in status["line"]
    with pytest.raises(Refused, match="the most for one night"):
        look.run_now()
    assert db.get_call(second)["second_look"] is None
    # Noon starts the next night's count.
    clock.now = tomorrow(12, days=2)
    look.run_now()
    assert look._step() == "looked"
    assert db.get_call(second)["second_look"]


def test_a_night_pass_is_reported(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    clock = Clock(tomorrow(2))
    look = SecondLook(config, db, worker, clock=clock)
    status = look.status()
    assert status["in_hours"] and status["state"] == "starting" and not status["can_run"]
    assert status["next_start"] is None
    assert look.run_once()
    assert look._step() == "none left"
    assert look.status()["state"] == "none left"
    last = look.status()["last_pass"]
    assert (last["kind"], last["looked"], last["ended"]) == ("night", 1, None)
    clock.now = tomorrow(6)       # the hours are over
    assert look._step() == "outside hours"
    last = look.status()["last_pass"]
    assert last["ended"] == clock() and last["end"] == "night hours over"


# ---- Pause tonight

def test_pause_lasts_until_the_next_nights_start():
    look = SecondLook(Config(), None, None)

    def at(day, hour, minute=0):
        return datetime(2026, 12, day, hour, minute).timestamp()

    assert look.pause_end(at(20, 2)) == at(21, 1)          # during the night: the rest of it
    assert look.pause_end(at(21, 0, 30)) == at(22, 1)      # just before it starts: that night
    assert look.pause_end(at(20, 14)) == at(22, 1)         # in the day: the coming night
    assert look.pause_end(at(21, 5)) == at(23, 1)          # once the hours are over, the coming night
    look.settings.start_hour, look.settings.end_hour = 23, 3
    assert look.pause_end(at(20, 23, 30)) == at(21, 23)
    assert look.pause_end(at(21, 1)) == at(21, 23)
    assert look.pause_end(at(20, 22)) == at(21, 23)


def test_pause_tonight(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    clock = Clock(tomorrow(2))
    look = SecondLook(config, db, worker, clock=clock)
    status = look.pause()
    until = tomorrow(1, days=2)
    assert status["state"] == "paused" and status["paused_until"] == until and status["can_run"]
    assert status["line"] == "Second look on (config.toml): paused until 1:00 AM"
    assert not look.run_once()
    assert db.get_call(call_id)["second_look"] is None
    # Kept over a restart.
    assert SecondLook(config, db, worker, clock=clock).paused_until() == until
    # Resume ends it (and a file holding nothing else goes).
    assert look.resume()["state"] != "paused"
    assert not (config.data_path / SWITCH_FILE).exists()
    look.pause()
    # The next night it goes on by itself.
    clock.now = until
    assert look.run_once()


def test_run_now_ends_a_pause(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    clock = Clock(tomorrow(14))
    look = SecondLook(config, db, worker, clock=clock)
    look.pause()
    assert look.run_now()["state"] == "starting"
    assert look.paused_until() is None
    assert look._step() == "looked"


def test_pause_stops_a_run_now_after_the_try_in_hand(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    look = SecondLook(config, db, worker, clock=Clock(tomorrow(14)))
    look.run_now()
    tries = careful_tries(backend)
    backend.on_careful = lambda: (setattr(backend, "on_careful", None), look.pause())
    assert look._step() == "waiting"
    assert careful_tries(backend) == tries + 1
    assert db.get_call(call_id)["second_look"] is None and look._done_tonight == 0
    status = look.status()
    assert status["state"] == "paused" and not status["by_hand"] and status["last_pass"]["end"] == "paused"
    assert look._step() == "paused"


def test_clock_time():
    assert clock_time(datetime(2026, 12, 20, 0, 5).timestamp()) == "12:05 AM"
    assert clock_time(datetime(2026, 12, 20, 13, 0).timestamp()) == "1:00 PM"


# ---- the transcriber's addresses

def test_controls_on_the_running_transcriber(tmp_path, monkeypatch):
    """Each control works on the running transcriber, Run now wakes its loop, and on/off holds after a restart."""
    config = server_config(tmp_path, enabled=False)
    config.second_look.quiet_seconds = 0
    # No night hours, so only Run now looks at anything (whatever time the test runs).
    config.second_look.start_hour = config.second_look.end_hour = 3
    config.second_look.min_age_minutes = 0
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        app = client.app
        db = app.state.db

        def transcribe(call_id):
            app.state.worker.submit(call_id)
            assert app.state.worker.wait_idle()

        call_id = unsure_call_with_neighbours(db, config.data_path, int(time.time()) - 3600, transcribe)
        status = client.get("/api/second-look").json()
        assert (status["on"], status["why"], status["state"], status["can_run"]) == (False, "config", "off", False)
        refused = client.post("/api/second-look/run")
        assert refused.status_code == 409 and refused.json()["detail"].startswith("The second look is switched off")

        on = client.post("/api/second-look/on")
        assert on.status_code == 200 and (on.json()["on"], on.json()["why"]) == (True, "override")
        assert on.json()["can_run"]
        started = client.post("/api/second-look/run")
        assert started.status_code == 200 and started.json()["by_hand"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and client.get("/api/second-look").json()["by_hand"]:
            time.sleep(0.1)
        status = client.get("/api/second-look").json()
        assert not status["by_hand"] and status["last_pass"]["looked"] == 1
        assert json.loads(db.get_call(call_id)["second_look"])["changed"]
        # The call log answer shows the change (the status is a separate address, not in its cached answer).
        shown = next(c for c in client.get("/api/calls").json() if c["id"] == call_id)
        assert shown["second_look"]["changed"]
        again = client.post("/api/second-look/run")
        assert again.status_code == 409 and "No calls" in again.json()["detail"]

        assert client.post("/api/second-look/pause").json()["state"] == "paused"
        assert client.post("/api/second-look/resume").json()["state"] != "paused"
        off = client.post("/api/second-look/off").json()
        assert (off["on"], off["why"], off["state"]) == (False, "override", "off")
        assert client.post("/api/second-look/explode").status_code == 404
        assert client.get("/api/second-look/on").status_code in (404, 405)
    # A restart keeps the switch.
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        status = client.get("/api/second-look").json()
        assert (status["on"], status["why"]) == (False, "override")
        # A switch file another program keeps open: a short answer (409) for the tray and the page, not an error.
        monkeypatch.setattr(second_look, "SWITCH_RETRY_S", 0)
        real_replace = Path.replace

        def held(self, target):
            if Path(target).name == SWITCH_FILE:
                raise PermissionError(13, "Access is denied")
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", held)
        refused = client.post("/api/second-look/on")
        assert refused.status_code == 409 and refused.json()["detail"].startswith("Couldn't save")
        status = client.get("/api/second-look").json()
        assert (status["on"], status["why"]) == (False, "override")


def test_guests_on_the_share_link_cannot_reach_the_controls(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "SCRYPT_N", 2 ** 10)
    monkeypatch.setattr(share, "WRONG_DELAY_S", 0)
    config = server_config(tmp_path, enabled=False)
    data = config.data_path
    share.set_password(data, "correct-horse-battery")
    with TestClient(create_app(config, backend_factory=lambda _c: Hindsight())) as client:
        gate = share.ShareGate(live.create_public_app(client.app, data), client.app, data)
        guest = TestClient(gate, base_url="https://testserver", follow_redirects=False)
        prefix = f"/g/{share.read_path(data)}"
        signed = guest.post(f"{prefix}/login", data={"password": "correct-horse-battery"},
                            headers={"X-Forwarded-For": "203.0.113.5"})
        assert signed.status_code == 303
        assert guest.get(prefix + "/api/calls").status_code == 200     # signed in
        assert guest.get(prefix + "/api/second-look").status_code == 404
        for action in ("on", "off", "run", "pause", "resume"):
            assert guest.post(f"{prefix}/api/second-look/{action}").status_code == 405, action
            assert guest.get(f"{prefix}/api/second-look/{action}").status_code == 404, action
            assert guest.get(f"{prefix}/api/calls/1/../../api/second-look/{action}").status_code == 404, action
        # The public listen port doesn't have them either.
        assert guest.get("/api/second-look").status_code == 404
        assert guest.post("/api/second-look/on").status_code in (404, 405)
        assert not (data / SWITCH_FILE).exists()
        assert client.get("/api/second-look").json()["on"] is False


def test_the_call_log_page_has_the_status_line_for_ken_only():
    page = (ROOT / "sdrtrunk_transcriber" / "web" / "index.html").read_text(encoding="utf-8")
    assert '<div id="second-look" class="admin" hidden>' in page
    assert "fetch('api/second-look')" in page and "fetch('api/second-look/run', { method: 'POST' })" in page
    # Guests never ask for it, and it refreshes with the page (tick).
    body = page.split("async function refreshSecondLook()")[1]
    assert body.lstrip(" {\n").startswith("if (GUEST) return;")
    assert "await refreshSecondLook();" in page.split("async function tick()")[1]


# ---- the tray (tray.ps1, Windows PowerShell 5.1 and PowerShell 7)

TRAY = ROOT / "tray.ps1"
TRAY_TEST = ROOT / "tests" / "tray_second_look.ps1"
SHELLS = ("powershell.exe", "pwsh")


def shell_or_skip(name: str) -> str:
    exe = shutil.which(name)
    if not exe:
        pytest.skip(f"{name} is not installed")
    return exe


@pytest.mark.parametrize("shell", SHELLS)
def test_tray_parses(shell):
    command = ("$t = $null; $e = $null; "
               f"[void][System.Management.Automation.Language.Parser]::ParseFile('{TRAY}', [ref]$t, [ref]$e); "
               "'errors ' + $e.Count; $e | ForEach-Object { $_.Message }")
    result = subprocess.run([shell_or_skip(shell), "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=300)
    assert result.stdout.strip().splitlines()[0] == "errors 0", result.stdout + result.stderr


class StandIn(http.server.BaseHTTPRequestHandler):
    """The transcriber's second-look addresses, as the tray test asks them."""

    def _answer(self, code: int, data: dict):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/second-look":
            self._answer(200, {"available": True, "on": True, "state": "off", "can_run": False, "line": "stand-in"})
        else:
            self._answer(404, {"detail": "Not Found"})

    def do_POST(self):
        if self.path == "/api/second-look/run":
            self._answer(409, {"detail": "Switched off here"})
        else:
            self._answer(404, {"detail": "Not Found"})

    def log_message(self, *args):
        pass


@pytest.mark.allow_local_server
@pytest.mark.parametrize("shell", SHELLS)
def test_tray_second_look_functions(shell):
    """tests/tray_second_look.ps1: stand-ins for the transcriber, plus one real request each way to a
    stand-in server on 127.0.0.1 started here (never the live transcriber's port)."""
    exe = shell_or_skip(shell)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    port = server.server_address[1]
    assert port not in LIVE_PORTS
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                 str(TRAY_TEST), "-ServerPort", str(port)],
                                capture_output=True, text=True, timeout=300)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().splitlines()[-1] == "passed 27"
