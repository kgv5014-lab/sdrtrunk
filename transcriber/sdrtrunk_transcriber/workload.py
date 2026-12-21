"""Sample bounded system counters off the live call path. Only background jobs consult this gate."""
import csv
import ctypes
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

log = logging.getLogger(__name__)
INTERVAL = 10
LOG_BYTES = 128 * 1024


def default_log():
    """Match tools/drop-report's Java Preferences lookup on Windows."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\JavaSoft\Prefs\io\github\dsheirer\preference\directory") as key:
            for name, suffix in (("logs", ""), ("root", "logs")):
                try:
                    value = winreg.QueryValueEx(key, "directory.application." + name)[0]
                    # WindowsPreferences escapes capitals and slashes with a slash.
                    return Path(re.sub(r"/(.)", r"\1", value), suffix, "sdrtrunk_app.log")
                except OSError:
                    continue
    except (ImportError, OSError):
        pass
    return Path.home() / "SDRTrunk" / "logs" / "sdrtrunk_app.log"


def recent_drops(path, now):
    """Warnings logged within 60 seconds. Actual loss windows can be longer due to throttling."""
    try:
        with path.open("rb") as f:
            offset = max(0, f.seek(0, 2) - LOG_BYTES)
            f.seek(offset)
            lines = f.read(LOG_BYTES).splitlines()
    except OSError:
        return None, None
    drops = rejects = 0
    for line in lines:
        if b"is dropping samples" not in line and b"queue is full" not in line:
            continue
        try:
            age = now - datetime.strptime(line[:15].decode("ascii"), "%Y%m%d %H%M%S").timestamp()
        except (ValueError, OSError, OverflowError):
            continue
        if not 0 <= age < 60:
            continue
        if m := re.search(rb"is dropping samples.*?\((\d{1,12}) ms,", line):
            drops += int(m[1])
        if m := re.search(rb"queue is full.*?dropped \[(\d{1,12})\] elements", line):
            rejects += int(m[1])
    return drops, rejects


def system_times():
    if os.name != "nt":
        return None
    idle, kernel, user = (ctypes.c_uint64() for _ in range(3))
    if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return idle.value, kernel.value + user.value  # kernel includes idle
    return None


def memory():
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("other", ctypes.c_uint64 * 5)]

        status = Status(ctypes.sizeof(Status))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available // 1048576, status.total // 1048576
    return None, None


def gpu_stats():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        result = subprocess.run([exe, "--query-gpu=index,name,utilization.gpu,memory.used,memory.total",
                                 "--format=csv,noheader,nounits"], capture_output=True, text=True,
                                timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            return []
        rows = csv.reader(result.stdout.splitlines(), skipinitialspace=True)
        devices = []
        for row in rows:
            if len(row) != 5 or not row[0].isdigit():
                continue
            load, used, total = (int(x) if x.isdigit() else None for x in row[2:])
            devices.append(dict(index=int(row[0]), name=row[1], percent=load, used_mb=used, total_mb=total))
        return devices
    except (OSError, ValueError, csv.Error, subprocess.TimeoutExpired):
        return []


class Workload:
    """One producer publishes a complete new snapshot each interval. Readers never wait for probes."""
    def __init__(self, config):
        self.settings = config.workload
        self.enabled = self.settings.enabled
        self.live_busy = None
        self.background_lock = threading.Lock()
        self._path = config.base_dir / self.settings.log_path if self.settings.log_path else None
        self._close = threading.Event()
        self._thread = None
        self._previous = None
        self._hot = set()
        self._cool = 0
        self._snapshot = dict(sampled_at=None, cpu_percent=None, free_mb=None, total_mb=None,
                              gpus=[], drops_ms=None, queue_drops=None, log_available=False, reasons=[])

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="workload-monitor", daemon=True)
            self._thread.start()

    def stop(self):
        self._close.set()
        if self._thread:
            self._thread.join(timeout=5)
        return not self._thread or not self._thread.is_alive()

    def _run(self):
        while not self._close.is_set():
            try:
                self._sample()
            except Exception:
                log.exception("System health sample unavailable")
            self._close.wait(INTERVAL)

    def _sample(self):
        current = system_times()
        previous, self._previous = self._previous, current
        cpu = None
        if previous and current and current[1] > previous[1]:
            busy = 1 - (current[0] - previous[0]) / (current[1] - previous[1])
            cpu = round(100 * min(1, max(0, busy)), 1)
        free, total = memory()
        gpus = gpu_stats() if self.settings.gpu else []
        now = time.time()
        if self._path is None:
            self._path = default_log()
        drops, rejects = recent_drops(self._path, now)
        reasons = self._pressure(cpu, free, gpus, drops, rejects)
        self._snapshot = dict(sampled_at=now, cpu_percent=cpu, free_mb=free, total_mb=total, gpus=gpus,
                              drops_ms=drops, queue_drops=rejects, log_available=drops is not None, reasons=reasons)

    def _pressure(self, cpu, free, gpus, drops, rejects):
        limits = self.settings
        immediate, hot = [], set()
        if drops:
            immediate.append("Tuner sample loss")
        if rejects:
            immediate.append("DSP queue overflow")
        if free is not None and free < limits.min_free_mb:
            immediate.append("Low available RAM")
        if cpu is not None and cpu >= limits.cpu_percent:
            hot.add("High CPU usage")
        for gpu in gpus:
            card = "GPU " + str(gpu["index"])
            if gpu["percent"] is not None and gpu["percent"] >= limits.gpu_percent:
                hot.add(card + " busy")
            used, total = gpu["used_mb"], gpu["total_mb"]
            if used is not None and total and total - used < limits.min_vram_mb:
                immediate.append(card + " low VRAM")
        reasons = immediate + sorted(self._hot & hot)
        self._hot = hot
        if reasons:
            self._cool = 2
        elif self._cool:
            if not hot:
                self._cool -= 1
            if self._cool:
                reasons = ["Waiting for stable load"]
        return reasons

    def status(self):
        snap = self._snapshot
        stale = snap["sampled_at"] is None or time.time() - snap["sampled_at"] > INTERVAL * 4
        reasons = [] if stale else list(snap["reasons"])
        if self.enabled and self.live_busy and self.live_busy():
            reasons.append("Live calls waiting")
        return {**snap, "enabled": self.enabled, "deferred": self.enabled and bool(reasons),
                "reasons": reasons, "stale": stale}

    def defer(self, kind):
        return self.enabled and self.status()["deferred"]
