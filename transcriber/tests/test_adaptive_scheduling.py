"""Admission tests with synthetic radio calls and stand-in models. No hardware sampling."""
import threading
from datetime import datetime

import pytest

from sdrtrunk_transcriber import recaps
from sdrtrunk_transcriber.config import Config
from sdrtrunk_transcriber.db import Database
from sdrtrunk_transcriber.scheduling import background_slot
from sdrtrunk_transcriber.second_look import SecondLook
from sdrtrunk_transcriber.summaries import Summarizer
from test_second_look import setup, codebook, placebook  # noqa: F401
from test_second_look_controls import Clock, ready, tomorrow


class Pressure:
    def __init__(self):
        self.enabled = True
        self.background_lock = threading.Lock()
        self.checked = threading.Event()
        self.busy = True

    def defer(self, kind):
        self.checked.set()
        return self.busy


def test_background_model_users_are_serialized_even_after_failure():
    pressure = Pressure()
    pressure.busy = False
    with pytest.raises(RuntimeError):
        with background_slot(pressure, "summaries") as accepted:
            assert accepted
            with background_slot(pressure, "recaps") as concurrent:
                assert not concurrent
            raise RuntimeError("failed inference")
    assert not pressure.background_lock.locked()
    pressure.enabled = False
    with pressure.background_lock, background_slot(pressure, "second_look") as allowed:
        assert allowed


def test_summaries_hold_pending_work_and_resume_in_priority_order(tmp_path):
    db = Database(tmp_path / "calls.db")
    summaries = Summarizer(Config(), db)
    pressure = summaries.workload = Pressure()
    history = []
    summaries.summarize_call = lambda ref: history.append(("call", ref))
    summaries.summarize_incident = lambda ref: history.append(("incident", ref))
    summaries._schedule("call", 1, 0)
    summaries.start()
    try:
        assert pressure.checked.wait(3)
        assert summaries.queue_size() == 1 and not history
        summaries._schedule("incident", 2, 0)
        pressure.busy = False
        assert summaries.wait_idle(5)
        assert history == [("incident", 2), ("call", 1)]
        pressure.checked.clear()
        pressure.busy = True
        summaries._schedule("call", 3, 0)
        assert pressure.checked.wait(3)
    finally:
        assert summaries.stop(3)
        db.close()
    assert len(history) == 2


def test_scheduled_recap_retries_its_original_slot(tmp_path):
    db = Database(tmp_path / "calls.db")
    try:
        maker = recaps.RecapMaker(Config(), db)
        pressure = maker.workload = Pressure()
        slot = datetime(2026, 11, 2, 19, 0).timestamp()
        assert maker.make_due(slot + recaps.SETTLE_S + 2) is None
        assert pressure.checked.is_set() and not db.recaps()
        pressure.busy = False
        assert maker.make_due(slot + recaps.SETTLE_S + 65)["end"] == slot
        assert maker.make_due(slot + recaps.SETTLE_S + 125) is None
    finally:
        db.close()


def test_manual_second_look_retains_pass_and_counts_only_completed_work(setup):
    config, db, worker, backend, call_id = setup
    ready(config)
    look = SecondLook(config, db, worker, clock=Clock(tomorrow(14)))
    pressure = look.workload = Pressure()
    look.run_now()
    assert look._step() == "waiting"
    pressure.busy = False
    with pressure.background_lock:
        assert look._step() == "waiting"
    assert look.status()["by_hand"] and look.status()["tonight"]["looked"] == 0
    assert not db.get_call(call_id)["second_look"]
    assert look._step() == "looked"
    assert look.status()["tonight"]["changed"] == 1
    assert not pressure.background_lock.locked()
