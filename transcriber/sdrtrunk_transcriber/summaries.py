"""Short summaries and tags for incidents and long calls, written by a local Ollama model.

Ollama (https://ollama.com) runs a language model on this PC; nothing is sent anywhere else. Each
incident is summarized again a little while after a call joins it, so a burst of calls is read
together. Summaries are kept in their own table and never change how calls are grouped.
"""

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime

import requests

from .config import Config
from .scheduling import background_slot
from .db import Database
from .progress import Progress

log = logging.getLogger(__name__)

# Name of the catch-up job in progress.py (/api/progress).
BACKLOG_JOB = "summaries"

# Tags the model picks from, so the same thing is always tagged the same way.
TAGS = (
    "injuries", "entrapment", "fatality", "transport", "refusal", "cardiac", "breathing", "unconscious",
    "fall", "overdose", "psych", "fire showing", "smoke", "working fire", "alarm", "gas leak", "hazmat",
    "wires down", "road blocked", "traffic", "water rescue", "rescue", "mutual aid", "police needed",
    "weapon", "domestic", "pursuit", "DUI", "theft", "disturbance", "welfare check", "canceled",
    "under control", "cleared",
)
STATUSES = ("active", "under control", "cleared", "canceled", "unknown")
# How an incident ended, for the map and heat map filters. Keys are stored; values are what Ken sees.
OUTCOMES = {
    "transported": "Transported",
    "refused": "Refused / no transport",
    "canceled": "Cancelled",
    "under control": "Fire out / under control",
    "cleared": "Units cleared",
    "unknown": "Still going / unknown",
}

INCIDENT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string", "enum": list(TAGS)}},
        "status": {"type": "string", "enum": list(STATUSES)},
        "outcome": {"type": "string", "enum": list(OUTCOMES)},
    },
    "required": ["summary", "tags", "status", "outcome"],
}
# A later pass also says what changed, for the incident's update notes.
INCIDENT_UPDATE_SCHEMA = {
    "type": "object",
    "properties": {**INCIDENT_SCHEMA["properties"], "update": {"type": "string"}},
    "required": ["summary", "tags", "status", "outcome", "update"],
}
CALL_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string", "enum": list(TAGS)}},
    },
    "required": ["summary", "tags"],
}

SYSTEM = (
    "You summarize public safety radio traffic (fire, EMS, police) from Northampton and Lehigh County, "
    "Pennsylvania. The transcripts come from speech recognition and contain mistakes, unit numbers and "
    "10-codes. Write plain English for someone who did not hear the calls. Use only what the calls say: "
    "never invent addresses, units, injuries or outcomes. If something is unclear, leave it out. "
    "Answer in JSON."
)

OUTCOME_ASK = (
    "Set \"outcome\" to how the incident ended: transported (a patient was taken to a hospital or flown "
    "out), refused (the patient refused or there was no transport), canceled (canceled, recalled or nothing "
    "found before units did anything), under control (fire out, knocked down or under control), cleared "
    "(units cleared or went back in service with none of those), or unknown (still going, or the calls "
    "don't say)."
)

INCIDENT_PROMPT = (
    "These radio calls are about one incident{place}{what}.\n{pages}\n{calls}\n\n"
    "Write \"summary\": one or two short sentences, at most {words} words, saying what happened, where, "
    "which units responded and the latest status. Pick \"tags\" that the calls clearly support (none is "
    "fine). Set \"status\" from the latest calls: active, under control, cleared, canceled, or unknown.\n"
    + OUTCOME_ASK
)

INCIDENT_UPDATE_PROMPT = (
    "These radio calls are about one incident{place}{what}.\n{pages}{helicopters}\n"
    "Summary so far ({clock}): {previous} Status: {status}.\n\n"
    "Calls (the ones marked NEW came after that summary):\n{calls}\n\n"
    "Write \"summary\": one or two short sentences, at most {words} words, saying what happened, where, "
    "which units responded and the latest status. Pick \"tags\" that the calls clearly support (none is "
    "fine). Set \"status\" from the latest calls: active, under control, cleared, canceled, or unknown.\n"
    + OUTCOME_ASK + "\n"
    "Write \"update\": if the NEW calls change the incident in an important way, one short line of at most "
    "12 words saying what changed, for example \"Second alarm called.\", \"Fire knocked down.\", "
    "\"Patient transported to St. Luke's Anderson.\", \"Entrapment, extrication under way.\", "
    "\"Medevac requested.\", \"Road closed both directions.\", \"Units cleared.\" or \"Call canceled.\". "
    "Only say what the NEW calls say. Leave \"update\" empty (\"\") when they are routine, like units "
    "acknowledging, responding or asking to repeat."
)

CALL_PROMPT = (
    "One radio call on {talkgroup} at {clock}{who}:\n{transcript}\n\n"
    "Write \"summary\": one short sentence, at most 20 words, saying what this call is about. "
    "Pick \"tags\" that the call clearly supports (none is fine)."
)

# Update notes the model sometimes writes when nothing really changed.
NOTHING_NEW = re.compile(r"^\W*(none|n/?a|no (new|further|significant|important|major)\b|nothing\b|"
                         r"(units? )?(continue|continues|continuing|remain|remains|still)\b|same\b)", re.I)
UPDATE_WORDS = 15
# When the model leaves the note empty but the status moved on, this says so.
STATUS_NOTES = {"under control": "Under control.", "cleared": "Units cleared.", "canceled": "Call canceled."}

# How long to wait before trying again after Ollama could not be reached or had no model yet.
RETRY_S = 60


class NotReady(Exception):
    """Ollama can't summarize yet (not running, model still downloading); worth trying again later."""


def basis_of(*parts) -> str:
    """A short fingerprint of what a summary was made from; a new call or new wording changes it."""
    return hashlib.sha1("\x1f".join("" if p is None else str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def incident_basis(calls: list[dict]) -> str:
    return basis_of(*(f"{c['id']}:{c['transcript'] or ''}" for c in calls))


def call_basis(call: dict) -> str:
    return basis_of(call["transcript"])


def word_count(text: str | None) -> int:
    return len((text or "").split())


def clean_tags(tags) -> list[str]:
    seen = []
    for tag in tags if isinstance(tags, list) else []:
        if tag in TAGS and tag not in seen:
            seen.append(tag)
    return seen


def clip_words(text: str, words: int) -> str:
    """Models sometimes run long; keep the summary to roughly the asked length."""
    parts = " ".join(str(text or "").split()).split(" ")
    if len(parts) <= words + 10:
        return " ".join(parts)
    return " ".join(parts[:words + 10]).rstrip(",;:") + "…"


class OllamaClient:
    def __init__(self, url: str, model: str, timeout_s: float, keep_alive: str, session=None, num_ctx: int = 0):
        self.url = url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.timeout_s = timeout_s
        # Ollama takes a number of seconds (-1 = keep loaded) or a duration such as "30m".
        try:
            self.keep_alive = int(keep_alive)
        except ValueError:
            self.keep_alive = keep_alive
        self.session = session or requests.Session()

    def ask(self, prompt: str, schema: dict, system: str = SYSTEM) -> dict:
        options = {"temperature": 0.2}
        if self.num_ctx > 0:
            options["num_ctx"] = self.num_ctx
        response = self.session.post(f"{self.url}/api/chat", timeout=self.timeout_s, json={
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "format": schema,
            "stream": False,
            "keep_alive": self.keep_alive,
            # Qwen 3.5 thinks out loud before answering unless told not to, which is slow and adds nothing
            # to a short summary. Models that can't think ignore it.
            "think": False,
            "options": options,
        })
        if response.status_code == 404 and "not found" in response.text:
            raise NotReady(f"Ollama has no model {self.model} yet (still downloading? start-ollama.bat gets it)")
        response.raise_for_status()
        answer = json.loads(response.json()["message"]["content"])
        if not isinstance(answer, dict):
            raise ValueError("Ollama did not answer with a JSON object")
        return answer


class Summarizer:
    def __init__(self, config: Config, db: Database, session=None):
        self.config = config
        self.workload = None  # Shared admission policy attached by the server before start().
        self.settings = config.summaries
        self.db = db
        self.client = OllamaClient(self.settings.url, self.settings.model, self.settings.timeout_s,
                                   self.settings.keep_alive, session, self.settings.num_ctx)
        # (kind, id) -> when it is due (time.monotonic()).
        self._pending: dict[tuple[str, int], float] = {}
        self._queued_at = {}
        self._finished = {}  # monotonic seconds -> jobs cleared in the last five minutes
        self._started_at = time.monotonic()
        self._paused_at = None
        self._paused_s = 0.0
        self._busy = 0
        self._cond = threading.Condition()
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="summaries", daemon=True)
        # Incidents and calls summarized after a restart (progress.py; the server shares one).
        self.progress = Progress()
        # Whether Ollama answered last time; only a change is logged, so a stopped Ollama doesn't fill the log.
        self.reachable = None
        self.last_error = None
        self._not_ready = False

    # ---- what other parts of the service call

    def start(self):
        since = int(time.time()) - self.settings.backlog_hours * 3600
        backlog = [("incident", i) for i in self.db.incidents_needing_summary(since)]
        if self.settings.call_min_words > 0:
            backlog += [("call", c) for c in self.db.calls_needing_summary(since, self.settings.call_min_words)]
        self.progress.start(BACKLOG_JOB, "Catching up on summaries", backlog)
        for kind, ref_id in backlog:
            self._schedule(kind, ref_id, 0)
        self._thread.start()

    def stop(self, timeout: float = 10) -> bool:
        """Starts no new summary; True once the thread has ended (one Ollama is writing can take longer).
        Summaries left are written after the next start (incidents_needing_summary)."""
        with self._cond:
            self._stopping = True
            self._cond.notify()
        if self._thread.ident is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Summaries: still busy %g s after being asked to stop", timeout)
            return False
        return True

    def incident_changed(self, incident_id: int):
        """A call joined, left or moved within an incident."""
        self._schedule("incident", incident_id, self.settings.delay_s)

    def call_done(self, call_id: int):
        """A call was transcribed."""
        if self.settings.call_min_words > 0:
            self._schedule("call", call_id, 0)

    def queue_size(self) -> int:
        with self._cond:
            return len(self._pending)

    def _end_pause(self, now):
        if self._paused_at is not None:
            self._paused_s += now - self._paused_at
            self._paused_at = None

    def _record_done(self, now):
        second = int(now)
        self._finished[second] = self._finished.get(second, 0) + 1
        while self._finished and next(iter(self._finished)) <= second - 300:
            del self._finished[next(iter(self._finished))]

    def queue_stats(self):
        with self._cond:
            now = time.monotonic()
            ready = sum(at <= now for at in self._pending.values())
            age = now - min(self._queued_at.values(), default=now)
            paused = self._paused_at is not None
            held = self._paused_s + (now - self._paused_at if paused else 0)
            done = sum(n for t, n in self._finished.items() if t > int(now) - 300)
            span = min(300, now - self._started_at)
            rate = done * 60 / span if span >= 10 else None
            eta = round(ready * 60 / rate) if rate and ready and not paused else None
            return dict(pending=len(self._pending), ready=ready, oldest_s=int(age), paused=paused,
                        paused_s=int(held), jobs_per_min=round(rate, 2) if rate is not None else None,
                        catchup_s=eta)

    def wait_idle(self, timeout: float = 30) -> bool:
        """Test helper: waits until nothing is waiting or being summarized."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._cond:
                if not self._pending and not self._busy:
                    return True
            time.sleep(0.05)
        return False

    # ---- the worker thread

    def _schedule(self, kind: str, ref_id: int, delay_s: float, queued_at=None):
        with self._cond:
            # Already waiting: keep the earlier time, so a busy incident still gets summarized. A call
            # that arrives meanwhile is picked up then, or schedules another pass afterwards.
            now = time.monotonic()
            self._pending.setdefault((kind, ref_id), now + delay_s)
            key = (kind, ref_id)
            self._queued_at[key] = min(self._queued_at.get(key, now), now if queued_at is None else queued_at)
            self._cond.notify()

    def _next(self) -> tuple[tuple[str, int], float, float] | None:
        with self._cond:
            while not self._stopping:
                now = time.monotonic()
                due = [key for key, at in self._pending.items() if at <= now]
                if due:
                    # Incidents before single calls, oldest first.
                    key = min(due, key=lambda k: (k[0] != "incident", self._pending[k]))
                    due_at = self._pending.pop(key)
                    self._busy += 1
                    return key, due_at, self._queued_at.pop(key)
                self._cond.wait(min(self._pending.values()) - now if self._pending else None)
            return None

    def _run(self):
        while True:
            pending = self._next()
            if pending is None:
                return
            key, due_at, queued_at = pending
            kind, ref_id = key
            try:
                with background_slot(self.workload, "summaries") as admitted:
                    if not admitted:
                        # Keep the original due time and leave progress untouched. A busy incident
                        # may have been scheduled again in the short gap since _next().
                        with self._cond:
                            self._pending[key] = due_at
                            self._queued_at[key] = queued_at
                            if self._paused_at is None:
                                self._paused_at = time.monotonic()
                            self._cond.wait_for(lambda: self._stopping, timeout=1.0)
                        continue
                    with self._cond:
                        self._end_pause(time.monotonic())
                    if kind == "incident":
                        self.summarize_incident(ref_id)
                    else:
                        self.summarize_call(ref_id)
                with self._cond:
                    self._record_done(time.monotonic())
                self._set_reachable(True)
                self.progress.step(BACKLOG_JOB, key)
            except requests.ConnectionError:
                self._set_reachable(False, f"Ollama is not reachable at {self.settings.url}; is start-ollama.bat running?")
                self._schedule(kind, ref_id, RETRY_S, queued_at)
            except requests.Timeout:
                self._set_reachable(False, f"Ollama took longer than {self.settings.timeout_s:.0f} s; is it on the GPU?")
                self._schedule(kind, ref_id, RETRY_S, queued_at)
            except NotReady as e:
                self._set_reachable(False, str(e))
                self._schedule(kind, ref_id, RETRY_S, queued_at)
            except Exception as e:
                self.last_error = str(e)[:300]
                log.warning("Summaries: %s %d failed: %s", kind, ref_id, e)
                self.progress.step(BACKLOG_JOB, key)
            finally:
                with self._cond:
                    self._busy -= 1

    def _set_reachable(self, ok: bool, problem: str | None = None):
        if ok:
            if self.reachable is not True:
                log.info("Summaries: using Ollama at %s with %s", self.settings.url, self.settings.model)
            if self._not_ready:
                self.last_error = None
            self._not_ready = False
        else:
            # Each new problem is logged once, not once per waiting incident.
            if problem != self.last_error:
                log.warning("Summaries: %s Trying again every minute.", problem)
            self.last_error = problem
            self._not_ready = True
        self.reachable = ok

    # ---- writing summaries

    def summarize_incident(self, incident_id: int):
        incident = self.db.get_incident(incident_id)
        if incident is None:
            # Merged away or the map was rebuilt.
            self.db.delete_summary("incident", incident_id)
            return
        calls = self.db.incident_calls_for_summary(incident_id)
        calls = [c for c in calls if c["transcript"]]
        if not calls:
            return
        basis = incident_basis(calls)
        stored = self.db.get_summary("incident", incident_id)
        if stored and stored["basis"] == basis and stored.get("outcome"):
            return
        # Calls after the last summary are new; the first summary has nothing to compare with.
        last_seen = stored.get("last_call_id") if stored and stored["summary"] else None
        new_ids = {c["id"] for c in calls if last_seen is not None and c["id"] > last_seen}
        # A long incident: the first calls (the dispatch) and the latest ones matter most.
        limit = self.settings.max_calls
        if len(calls) > limit:
            keep = calls[:3] + [{"call_time": None}] + calls[-(limit - 3):]
        else:
            keep = calls
        pages = self.db.pages(incident["first_time"] - 600, incident["first_time"] + 60, limit=5)
        values = dict(
            place=f" at {incident['label']}" if incident["label"] else "",
            what=f" (sorted as: {incident['nature']})" if incident["nature"] else "",
            pages="\n".join(f"Tone-out {_clock(p['page_time'])}: {p['label']}" for p in pages if p["label"]),
            words=self.settings.incident_words,
        )
        if new_ids:
            # Medevac landings near it (the ADS-B receiver), so "patient flown out" can be told.
            from .aircraft import incident_helicopters  # aircraft -> incidents -> worker -> here
            landings = incident_helicopters(self.db, [incident_id], self.config.aircraft.learn_landings)
            prompt = INCIDENT_UPDATE_PROMPT.format(
                **values,
                helicopters="".join(f"\n{h['text']} near the scene." for h in landings.get(incident_id, [])
                                    if h["kind"] == "medevac"),
                clock=_clock(stored["made_at"]), previous=stored["summary"], status=stored["status"] or "unknown",
                calls="\n".join(("NEW " if c.get("id") in new_ids else "") + _call_line(c) for c in keep),
            )
            schema = INCIDENT_UPDATE_SCHEMA
        else:
            prompt = INCIDENT_PROMPT.format(**values, calls="\n".join(_call_line(c) for c in keep))
            schema = INCIDENT_SCHEMA
        started = time.perf_counter()
        answer = self.client.ask(prompt, schema)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        status = answer.get("status") if answer.get("status") in STATUSES else "unknown"
        outcome = answer.get("outcome") if answer.get("outcome") in OUTCOMES else "unknown"
        self.db.store_summary({
            "kind": "incident", "ref_id": incident_id, "basis": basis,
            "summary": clip_words(answer.get("summary", ""), self.settings.incident_words),
            "tags": ",".join(clean_tags(answer.get("tags"))), "status": status, "outcome": outcome,
            "model": self.settings.model, "made_at": int(time.time()), "ms": elapsed_ms,
            "last_call_id": max(c["id"] for c in calls),
        })
        log.info("Summaries: incident %d in %d ms: %s", incident_id, elapsed_ms, answer.get("summary"))
        if new_ids:
            note = update_note(answer.get("update"), status, stored["status"],
                               self.db.incident_updates([incident_id]).get(incident_id, []))
            if note:
                newest = max(c["call_time"] for c in calls if c["id"] in new_ids)
                self.db.add_incident_update({"incident_id": incident_id, "time": newest, "note": note,
                                             "status": status, "made_at": int(time.time())})
                log.info("Summaries: incident %d update: %s", incident_id, note)

    def summarize_call(self, call_id: int):
        call = self.db.get_call(call_id)
        if call is None or call["status"] != "done" or word_count(call["transcript"]) < self.settings.call_min_words:
            return
        basis = call_basis(call)
        stored = self.db.get_summary("call", call_id)
        if stored and stored["basis"] == basis:
            return
        prompt = CALL_PROMPT.format(
            talkgroup=call["talkgroup_label"] or call["talkgroup"] or "unknown talkgroup",
            clock=_clock(call["call_time"]),
            who=f" from {_speaker(call)}" if _speaker(call) else "",
            transcript=call["transcript"],
        )
        started = time.perf_counter()
        answer = self.client.ask(prompt, CALL_SCHEMA)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        self.db.store_summary({
            "kind": "call", "ref_id": call_id, "basis": basis,
            "summary": clip_words(answer.get("summary", ""), 20),
            "tags": ",".join(clean_tags(answer.get("tags"))), "status": None,
            "model": self.settings.model, "made_at": int(time.time()), "ms": elapsed_ms,
        })
        log.info("Summaries: call %d in %d ms: %s", call_id, elapsed_ms, answer.get("summary"))


def update_note(text, status: str, previous_status: str | None, earlier: list[dict]) -> str | None:
    """The note to keep from the model's "update", or None: routine traffic and repeats are dropped. When it
    wrote nothing but the incident went under control, cleared or canceled, that is the note."""
    note = " ".join(str(text or "").split()).strip(" -")
    if NOTHING_NEW.match(note) or len(note) < 4:
        note = ""
    if not note and status != previous_status:
        note = STATUS_NOTES.get(status, "")
    if not note:
        return None
    note = clip_words(note, UPDATE_WORDS)
    note = note[0].upper() + note[1:]
    if not note.endswith((".", "!", "?", "…")):
        note += "."
    if any(_same(note, e["note"]) for e in earlier[-3:]):
        return None
    return note


def _same(a: str, b: str) -> bool:
    words = lambda t: re.sub(r"[^a-z0-9 ]", "", t.lower()).split()
    return words(a) == words(b)


def _clock(t) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M")


def _speaker(call: dict) -> str:
    """Who said a call, so the model reads calls as a conversation: "Dispatch", "unit 1781", "a unit"."""
    if call.get("talker_alias"):
        return call["talker_alias"]
    if call.get("speaker_kind") == "dispatch":
        return "Dispatch"
    if call.get("speaker_kind") == "unit":
        name = call.get("speaker") or "Unit"
        return "a unit" if name == "Unit" else name if not name[:1].isdigit() else f"unit {name}"
    return ""


def _call_line(call: dict) -> str:
    if call["call_time"] is None:
        return "(... earlier calls left out ...)"
    who = f" ({_speaker(call)})" if _speaker(call) else ""
    talkgroup = call["talkgroup_label"] or call["talkgroup"] or ""
    return f"{_clock(call['call_time'])} {talkgroup}{who}: {call['transcript']}"


def attach(summaries: dict, item: dict, basis: str | None = None):
    """Adds summary, summary_tags and summary_status to an incident or call for the API. A summary made
    from older calls is still shown, marked not current, while a newer one is on its way."""
    stored = summaries.get(item["id"])
    if stored is None:
        return
    item["summary"] = stored["summary"]
    item["summary_tags"] = [t for t in (stored["tags"] or "").split(",") if t]
    item["summary_status"] = stored["status"]
    if stored.get("outcome"):
        item["outcome"] = stored["outcome"]
    item["summary_current"] = basis is None or stored["basis"] == basis


def attach_updates(updates: dict, incident: dict):
    """Adds "updates", the incident's change notes oldest first, for the API."""
    incident["updates"] = [{"time": u["time"], "note": u["note"]} for u in updates.get(incident["id"], [])]
