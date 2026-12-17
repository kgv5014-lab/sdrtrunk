"""Incident history: a lasting copy of every incident on the map, for the heat map page (/history)
and the CSV download.

The incidents table is cleared whenever the map is rebuilt (after the street list changes or an update
changes how calls are placed), then filled again from the transcripts. The history table is not cleared.
Each row is keyed by the incident's first call, which is the same before and after a rebuild, so a
rebuild updates rows instead of adding them twice. A row goes away only when its calls became part of
another incident, or when its first call was taken off the map by hand. Incidents that came off the
map by themselves as an accidental dial or no emergency stay, marked with why (shown with "Show removed").

Each minute only the incidents written since the last look are compared (Database.follow notes them),
and every incident once an hour, in case a change came some way that isn't noted.
"""

import csv
import io
import logging
import threading
import time

from .db import Database
from .incidents import services_of
from .summaries import OUTCOMES

log = logging.getLogger(__name__)

SYNC_SECONDS = 60
FULL_SYNC_SECONDS = 3600
TYPES = ("fire", "ems", "police", "mva", "other")


def incident_type(nature: str | None, category: str | None) -> str:
    """What the map colors and filters by: MVA first, since crashes go to every agency."""
    return "mva" if nature == "MVA" else category or "other"


def _fingerprint(row: dict) -> tuple:
    return (row["incident_id"], row["first_time"], row["last_time"], round(row["lat"], 6), round(row["lon"], 6),
            row["label"], row["category"], row["nature"], int(row["hidden"] or 0), row["calls"],
            row.get("dismissed"), row.get("outcome"))


def _pick(snapshots: list[dict]) -> dict:
    """The incident a history row stands for when more than one starts with the same call (a call that
    ended up in two incidents): the one with the most calls, then the oldest. Always the same one, so the
    row isn't written over by each in turn."""
    return max(snapshots, key=lambda s: (len(s["call_ids"]), -s["id"]))


class HistoryKeeper:
    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_sync = 0.0
        # What was written since the last sync; the first sync looks at everything.
        self._incidents = db.follow("incidents")
        self._calls = db.follow("map_calls")
        self._full_at = 0.0

    def start(self):
        self._thread = threading.Thread(target=self._run, name="incident-history", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10) -> bool:
        """True once the thread has ended."""
        self._stop.set()
        if self._thread is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Incident history: still busy %g s after being asked to stop", timeout)
            return False
        return True

    def _run(self):
        while not self._stop.is_set():
            try:
                self.sync()
            except Exception:
                log.exception("Incident history: could not save")
            self._stop.wait(SYNC_SECONDS)

    def sync_if_stale(self, seconds: float = 10):
        if time.time() - self.last_sync > seconds:
            self.sync()

    def sync(self, full: bool = False) -> dict:
        """Copies new and changed incidents into the history: those written since the last sync, or every
        one (full, the first time, after a map rebuild, and hourly). Returns counts, for the log and tests."""
        with self._lock:
            started = time.time()
            incident_ids, every_incident = self._incidents.take()
            call_ids, every_call = self._calls.take()
            full = full or every_incident or every_call or started - self._full_at >= FULL_SYNC_SECONDS
            try:
                counts = self._sync(None if full else (incident_ids, call_ids))
            except Exception:
                self._full_at = 0.0         # what was taken is looked at again next time, with the rest
                raise
            if full:
                self._full_at = started
            self.last_sync = time.time()
        if counts["saved"] or counts["gone"]:
            log.info("Incident history: %d saved, %d merged or removed", counts["saved"], counts["gone"])
        return counts

    def _sync(self, written: tuple[set[int], set[int]] | None) -> dict:
        """written: the incidents and the calls written since the last sync, or None for everything.
        Only history rows whose first call is among `looked_at` are compared; every incident holding one
        of those calls is loaded, so the result is the same as comparing everything."""
        now = int(time.time())
        if written is None:
            looked_at = None
            snapshots = self.db.incident_snapshots()
            index = self.db.history_index()
        else:
            incident_ids, call_ids = written
            if not incident_ids and not call_ids:
                return {"saved": 0, "gone": 0, "detached": 0}
            looked_at = set(call_ids)
            for snap in self.db.incident_snapshots(incident_ids=incident_ids):
                looked_at.update(snap["call_ids"])
            # Rows of those incidents too: the call they started with may have moved elsewhere.
            index = self.db.history_index(first_call_ids=looked_at, incident_ids=incident_ids)
            looked_at.update(index)
            snapshots = self.db.incident_snapshots(holding=looked_at)
        owner: dict[int, int] = {}          # call id -> first call of the incident it is in now
        starting: dict[int, list[dict]] = {}
        for snap in snapshots:
            first = snap["call_ids"][0]
            for call_id in snap["call_ids"]:
                owner[call_id] = first
            if looked_at is None or first in looked_at:
                starting.setdefault(first, []).append(snap)
        picked = [_pick(group) for group in starting.values()]
        changed = []
        outcomes = {i: s.get("outcome") for i, s in self.db.summaries("incident", [s["id"] for s in picked]).items()}
        for snap in picked:
            ids = snap["call_ids"]
            first = ids[0]
            row = {"first_call_id": first, "incident_id": snap["id"], "first_time": snap["first_time"],
                   "last_time": snap["last_time"], "lat": snap["lat"], "lon": snap["lon"],
                   "label": snap["label"], "type": incident_type(snap["nature"], snap["category"]),
                   "category": snap["category"], "nature": snap["nature"], "calls": len(ids),
                   "call_ids": ",".join(map(str, ids)), "hidden": int(snap["hidden"] or 0),
                   "dismissed": snap.get("dismissed"), "updated_at": now}
            old = index.get(first)
            # A rebuild clears summaries; the outcome already saved stays until a new one is written.
            row["outcome"] = outcomes.get(snap["id"]) or (old or {}).get("outcome")
            if old is None or _fingerprint(old) != _fingerprint(row):
                changed.append(row)
        if changed:
            calls = {c["id"]: c for c in self.db.calls_for_services(
                [int(c) for row in changed for c in row["call_ids"].split(",")])}
            for row in changed:
                row["services"] = ",".join(services_of(
                    [calls[int(c)] for c in row["call_ids"].split(",") if int(c) in calls]))
        live = {snap["call_ids"][0] for snap in snapshots}
        # Rows whose first call is now in another incident: that incident's row covers them.
        gone = [first for first in index if first not in live and first in owner]
        orphans = [first for first in index if first not in live and first not in owner]
        statuses = self.db.map_statuses(orphans) if orphans else {}
        gone += [first for first in orphans if statuses.get(first) == "removed"]
        # The rest stay: the map is being rebuilt, or the incident fell off the map some other way.
        detached = [first for first in orphans
                    if statuses.get(first) != "removed" and index[first]["incident_id"] is not None]
        if changed or gone or detached:
            self.db.save_history(changed, gone, detached)
        return {"saved": len(changed), "gone": len(gone), "detached": len(detached)}


CSV_COLUMNS = ("start", "end", "type", "nature", "address", "latitude", "longitude", "services", "calls",
               "removed_from_map", "outcome", "first_call_id")


def _local(t: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")     # Excel on Windows
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([_local(row["first_time"]), _local(row["last_time"]), row["type"], row["nature"] or "",
                         row["label"] or "", f"{row['lat']:.6f}", f"{row['lon']:.6f}",
                         (row["services"] or "").replace(",", " "), row["calls"],
                         (row.get("dismissed") or "yes") if row["hidden"] else "",
                         OUTCOMES.get(row.get("outcome") or "", ""),
                         row["first_call_id"]])
    return out.getvalue()
