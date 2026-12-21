"""Offline workload tests, using synthetic times, driver output, and tuner messages."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from sdrtrunk_transcriber import workload as w


def monitor(tmp_path):
    limits = SimpleNamespace(enabled=True, gpu=True, log_path="demo.log", cpu_percent=90, gpu_percent=95,
                             min_free_mb=1024, min_vram_mb=512)
    return w.Workload(SimpleNamespace(base_dir=tmp_path, workload=limits))


def test_sample_reads_recent_warnings_and_recovers(tmp_path, monkeypatch):
    m = monitor(tmp_path)
    now = datetime(2026, 1, 1, 14, 10).timestamp()
    monkeypatch.setattr(w.time, "time", lambda: now)
    monkeypatch.setattr(w, "system_times", lambda: (50, 100))
    monkeypatch.setattr(w, "memory", lambda: (4096, 8192))
    monkeypatch.setattr(w, "gpu_stats", lambda: [])
    m._sample()
    assert not m.status()["log_available"] and not m.defer("recaps")
    (tmp_path / "demo.log").write_text(
        "20260101 140900.100 Tuner is dropping samples - approximately [15000] samples (100 ms, 1%)\n"
        "20260101 140955.200 Tuner is dropping samples - approximately [3000] samples (30 ms, 1%)\n"
        "20260101 140956.700 Dispatcher queue is full, consumer is not keeping up - dropped [7] elements\n"
        "20260101 140958.800 Dispatcher queue is full, consumer is not keeping up - dropped [3] elements\n")
    m._sample()
    assert m.status()["queue_drops"] == 10 and m.status()["drops_ms"] == 30
    assert m.defer("summaries")
    now += 61
    assert m.status()["stale"] and not m.defer("summaries")
    m._sample()
    assert m.defer("summaries")
    m._sample()
    assert not m.defer("summaries")
    m.live_busy = lambda: True
    assert m.defer("second_look")
    m.enabled = False
    assert not m.defer("second_look")


def test_two_gpus_and_no_driver(tmp_path, monkeypatch):
    m = monitor(tmp_path)
    monkeypatch.setattr(w.shutil, "which", lambda _: "fake")
    def query(argv, **kw):
        assert kw["timeout"] == 3 and argv[0] == "fake"
        return SimpleNamespace(returncode=0, stdout="0, A, [N/A], 16, 8192\n1, B, 98, 6000, 8192\n")
    monkeypatch.setattr(w.subprocess, "run", query)
    cards = w.gpu_stats()
    assert len(cards) == 2 and cards[0]["percent"] is None
    assert not m._pressure(None, None, cards, None, None)
    assert m._pressure(None, None, cards, None, None) == ["GPU 1 busy"]
    cards[0]["used_mb"] = 8100
    assert "GPU 0 low VRAM" in m._pressure(None, None, cards, None, None)
    monkeypatch.setattr(w.shutil, "which", lambda _: None)
    assert w.gpu_stats() == []


def test_cpu_and_memory_without_gpu(tmp_path, monkeypatch):
    m = monitor(tmp_path)
    m.settings.gpu = False
    times = iter([(5, 100), (10, 200), (19, 300), (100, 400)])
    monkeypatch.setattr(w, "system_times", lambda: next(times))
    monkeypatch.setattr(w, "memory", lambda: (3072, 8192))
    monkeypatch.setattr(w, "gpu_stats", lambda: pytest.fail("disabled"))
    m._sample()
    assert m.status()["cpu_percent"] is None
    m._sample()
    assert not m.defer("recaps")
    m._sample()
    assert m.status()["cpu_percent"] == 91 and m.defer("recaps")
    monkeypatch.setattr(w, "memory", lambda: (256, 8192))
    m._sample()
    assert m.status()["reasons"] == ["Low available RAM"]
    assert m.stop()


def test_minor_loss_exception_and_bounded_diagnostics(tmp_path, monkeypatch):
    m = monitor(tmp_path)
    now = datetime(2026, 1, 1, 14, 10).timestamp()
    monkeypatch.setattr(w.time, "time", lambda: now)
    monkeypatch.setattr(w, "system_times", lambda: None)
    monkeypatch.setattr(w, "memory", lambda: (2048, 8192))
    monkeypatch.setattr(w, "gpu_stats", lambda: [])
    monkeypatch.setattr(w, "gc_pauses", lambda _: [(now-15, 2.2), (now-310, 99)])
    m._history.append((now-20, 77, 1800, 17))
    line = ("20260101 140955.200 Tuner [Demo 1] is dropping samples (42 ms, 1%) "
            "over the last 200 seconds. Longest buffer gap: 51 ms. USB error count delta: 3.\n")
    path = tmp_path / "demo.log"
    path.write_text(line)
    m._sample()
    m._sample()
    assert not m.defer("summaries") and m.defer("second_look")
    assert m.status()["loss_reports"] == [
        dict(tuner="Demo 1", at=now-5, loss_ms=42, window_s=200, gap_ms=51, usb_errors=3,
             cpu_peak=77, free_min_mb=1800, wake_lag_ms=17, gc_peak_ms=2.2)]
    m.live_busy = lambda: True
    assert m.defer("summaries")
    m.live_busy = None
    path.write_text(line + line.replace("Demo 1", "Demo 2"))
    m._sample()
    assert m.defer("summaries")
    path.write_text(line.replace("42 ms", "100 ms"))
    m._sample()
    assert m.defer("summaries")
    path.write_text(line + "20260101 140955.200 queue is full dropped [1] elements\n")
    m._sample()
    assert m.defer("summaries")


def test_gc_tail_matches_completed_pauses(tmp_path):
    path = tmp_path / "gc.log"
    assert w.gc_pauses(path) == []
    path.write_text("[bad] Pause 5ms\n[2026-01-01T00:00:00.000+0000][gc] GC(1) Pause Young 3.125ms\n")
    assert w.gc_pauses(path) == [(1767225600, 3.125)]
