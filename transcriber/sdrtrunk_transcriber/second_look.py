"""Second look: at night, calls the self-check left "still unsure" get another try with hindsight.

When a call comes in, Whisper only knows what was said before it. By night the calls after it are in too,
so the streets and units of the calls around it on the same talkgroup (and of its incident) are known.
Each unsure call is run through Whisper again, carefully, in two ways:

- with hints from the calls around it, and
- with those hints plus the call just before it, given to Whisper as what was said last (Whisper reads
  its prompt as the preceding words, so "Uhler Road" said clearly a minute earlier helps it hear
  "Hewlett Road" right this time).

The self-check (selfcheck.py) scores every version. When versions remain that are no worse than the one
in the call log, the [summaries] Ollama model is shown them, numbered, with the calls around, and picks
the one most likely said. It only picks between Whisper's own versions; it never writes words of its own.
A new version is kept when the self-check's own rule for the careful retry says it is better (fewer
problems, or as few and Whisper clearly surer, and never by leaving out a street or unit), or when Ollama
picked it, it has as few problems, leaves out no street or unit, and Whisper was at least as sure.

It runs inside the transcriber, as a thread (SecondLook.start), sharing the Whisper model already loaded
through the worker's lock, so Whisper never runs twice at once. It starts a try only while the transcriber
is idle and no call has come in for quiet_seconds, and gives way between its tries: a live call waits at
most for the one try already running.

What was there before is kept in the call's second_look column, so the call log can Undo it; every version
Whisper made is kept in call_versions. Run it by hand, without changing anything, to see what it would do:

    python -m sdrtrunk_transcriber.second_look [--config config.toml] [--calls 20]
"""

import argparse
import html
import json
import logging
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import audio, selfcheck
from .config import Config
from .hints import place_names, unit_names
from .summaries import OllamaClient
from .worker import PROMPT_LIMIT, prompt_terms

log = logging.getLogger(__name__)

# How long the night loop waits between checks when there is nothing to do, and after a look.
POLL_S = 60
NEXT_S = 1
# How long to leave Ollama alone after it failed.
OLLAMA_RETRY_S = 300
# Columns put back by Undo. first_transcript is never changed by the second look (it is the live retry's).
SAVED = ("transcript", "transcript_raw", "confidence", "check_status", "check_notes", "address_fix")
# call_versions.pass of the second look's tries.
PASS = "second look"

PICK_SYSTEM = (
    "You compare speech recognition versions of one public safety radio call (fire, EMS, police) in "
    "Northampton and Lehigh County, Pennsylvania. Radio talk is short and full of unit numbers, 10-codes, "
    "street names and clipped phrases; that is normal. Pick the version most likely to be what was really "
    "said. A street name or unit spelled the way the calls around it spell it is good evidence. But the "
    "speech recognizer sometimes copies sentences from the calls around into a version, so never pick a "
    "version for repeating what another call said, for being longer or more polished, or for adding "
    "details. When no version is clearly better, pick 1. "
    "Answer in JSON."
)
PICK_SCHEMA = {
    "type": "object",
    "properties": {"pick": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["pick", "reason"],
}


def hindsight_terms(call: dict, around: list[dict], chars: int) -> list[str]:
    """Streets and units from the calls around a call, least useful first (Whisper weighs the end of its
    prompt most): the calls furthest away in time first, the nearest last."""
    by_distance = sorted(around, key=lambda c: -abs(c["call_time"] - call["call_time"]))
    terms = []
    for other in by_distance:
        for label in (other.get("places") or "").split("|"):
            terms += place_names(label)
        terms += unit_names(" ".join(t for t in (other.get("transcript"), other.get("talker_alias")) if t))
    # Keep each term at its last (nearest) place, then drop from the front until it fits.
    last = {t.lower(): i for i, t in enumerate(terms)}
    terms = [t for i, t in enumerate(terms) if last[t.lower()] == i]
    while terms and len(", ".join(terms)) > chars:
        terms.pop(0)
    return terms


def with_incident(around: list[dict], incident: list[dict], call_id: int) -> list[dict]:
    """The calls around on the talkgroup plus the incident's calls on any talkgroup (incident_calls_brief
    rows, one per place), each call once, oldest first."""
    by_id = {c["id"]: dict(c) for c in around}
    for row in incident:
        if row["id"] == call_id or not row.get("transcript"):
            continue
        entry = by_id.setdefault(row["id"], {"id": row["id"], "call_time": row["call_time"],
                                             "transcript": row["transcript"], "talker_alias": row.get("talker_alias"),
                                             "places": None})
        label = row.get("label")
        if label and label not in (entry.get("places") or "").split("|"):
            entry["places"] = "|".join(filter(None, (entry.get("places"), label)))
    return sorted(by_id.values(), key=lambda c: (c["call_time"], c["id"]))


def with_previous(terms: list[str], previous: str) -> str:
    """A Whisper prompt of hint terms followed by the call just before, as the words said last. Terms are
    dropped from the front to keep it within PROMPT_LIMIT."""
    previous = " ".join(previous.split())[-250:]
    terms = list(terms)
    while terms and len(", ".join(terms)) + 2 + len(previous) > PROMPT_LIMIT:
        terms.pop(0)
    return (", ".join(terms) + ". " if terms else "") + previous


def pick_prompt(call: dict, versions: list[str], before: list[dict], after: list[dict]) -> str:
    def lines(calls):
        return "\n".join(f"- {c['transcript']}" for c in calls) or "- (none)"
    numbered = "\n".join(f"{i}. {text}" for i, text in enumerate(versions, 1))
    return (f"Talkgroup: {call.get('talkgroup_label') or call.get('talkgroup')}\n"
            f"Calls just before on this talkgroup:\n{lines(before)}\n"
            f"Calls just after:\n{lines(after)}\n\n"
            f"Versions of the call in between:\n{numbered}\n\n"
            f"Set \"pick\" to the number of the version most likely said. Give \"reason\" in at most 10 words.")


ECHO_WORDS = 4


def _grams(text: str | None, n: int) -> set[tuple[str, ...]]:
    words = [w.lower() for w in selfcheck.WORDS.findall(text or "")]
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def echoes(text: str, current: str, others: list[str], n: int = ECHO_WORDS) -> bool:
    """Whether a try repeats a run of n words from the calls around that the call log's version doesn't
    have. Whisper reads its prompt as the words said before and, on unclear audio, writes them out again:
    a garbled "County, Southampton County" came back as the whole dispatch from the call before."""
    new = _grams(text, n) - _grams(current, n)
    return bool(new) and any(new & _grams(other, n) for other in others)


def _confidence(version: dict) -> float:
    return version["confidence"] if version["confidence"] is not None else -9


def _rule(version: dict) -> tuple:
    return version["text"], version["confidence"], version["problems"]


def keeps_names(current: dict, version: dict) -> bool:
    """Whether a version passes the careful retry's guard (selfcheck.better): it leaves out no street or unit
    the call log's version has right, and doesn't just leave out a misheard one, and it has words. Asked as
    "would it win if it had no problems and Whisper were sure", so the guard stays the one selfcheck has."""
    return selfcheck.better(_rule(current), (version["text"], 1e9, []))


def decide(current: dict, tries: list[dict], picked: int | None) -> dict | None:
    """Which try replaces the call log's version, or None to keep it. current and each try have "text",
    "confidence" and "problems". picked: the 1-based number Ollama chose among [current] + tries (None: no
    Ollama). Without Ollama the careful retry's own rule decides (selfcheck.better). Ollama's pick also wins
    with as many problems when it keeps every street and unit and Whisper was at least as sure."""
    if picked is not None:
        if picked < 2 or picked > len(tries) + 1:
            return None
        chosen = tries[picked - 2]
        if selfcheck.better(_rule(current), _rule(chosen)):
            return chosen
        if keeps_names(current, chosen) and len(set(chosen["problems"])) == len(set(current["problems"])) \
                and _confidence(chosen) >= _confidence(current):
            return chosen
        return None
    wins = [t for t in tries if selfcheck.better(_rule(current), _rule(t))]
    if not wins:
        return None
    return min(wins, key=lambda t: (len(set(t["problems"])), -_confidence(t)))


def page_view(raw: str | None) -> dict | None:
    """What the call log page is shown of a call's second_look note (without the columns Undo puts back)."""
    if not raw:
        return None
    try:
        note = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(note, dict):
        return None
    changed = bool(note.get("changed"))
    before = note.get("before") if changed and isinstance(note.get("before"), dict) else {}
    return {"changed": changed, "how": note.get("how"), "picked_by": note.get("picked_by"),
            "reason": note.get("reason"), "before_text": before.get("transcript"), "undone": note.get("undone")}


def _versions(tries: list[dict], chosen: dict | None) -> list[dict]:
    """The tries as call_versions rows."""
    return [{"how": t["how"], "transcript": t["text"], "transcript_raw": t["raw"], "confidence": t["confidence"],
             "problems": "; ".join(t["problems"]) or None, "kept": t is chosen} for t in tries]


class SecondLook:
    def __init__(self, config: Config, db, worker, session=None, clock=time.time):
        self.config = config
        self.settings = config.second_look
        self.db = db
        self.worker = worker
        self.clock = clock
        self.ollama = None
        if self.settings.ollama and config.summaries.enabled:
            s = config.summaries
            self.ollama = OllamaClient(s.url, s.model, self.settings.ollama_timeout_s, s.keep_alive, session, s.num_ctx)
        self._ollama_down_until = 0.0
        # Called with the call id after a transcript was changed (speakers, map: what a hand fix gets).
        self.on_changed = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="second-look", daemon=True)
        self._night = None
        self._done_tonight = 0
        self._changed_tonight = 0
        self._said_unusable = False

    # The night loop.

    def start(self):
        self._thread.start()

    def stop(self, timeout: float = 20) -> bool:
        """Stops after the try in hand. True once the thread has ended."""
        self._stop.set()
        if self._thread.ident is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Second look: still busy %g s after being asked to stop", timeout)
            return False
        return True

    def in_window(self, now: datetime) -> bool:
        start, end = self.settings.start_hour % 24, self.settings.end_hour % 24
        if start == end:
            return False
        if start < end:
            return start <= now.hour < end
        return now.hour >= start or now.hour < end

    def _run(self):
        log.info("Second look: calls still unsure get another try between %d:00 and %d:00 (at most %d a night)",
                 self.settings.start_hour, self.settings.end_hour, self.settings.max_calls)
        wait = POLL_S
        while not self._stop.wait(wait):
            wait = POLL_S
            try:
                if self.run_once():
                    wait = NEXT_S
            except Exception:
                log.exception("Second look failed")

    def _end_night(self):
        if self._night is not None and self._done_tonight:
            log.info("Second look tonight: %d calls looked at, %d changed", self._done_tonight, self._changed_tonight)
        self._night, self._done_tonight, self._changed_tonight = None, 0, 0

    def usable(self) -> bool:
        """The second look needs the self-check and a backend with careful retries (faster-whisper)."""
        backend = self.worker.backend
        if backend is None:
            return False
        if self.worker.selfcheck is None or not getattr(backend, "careful_retry", False):
            if not self._said_unusable:
                self._said_unusable = True
                log.warning("Second look needs [self_check] on and a backend with careful retries (faster-whisper); "
                            "it stays idle")
            return False
        return True

    def may_go(self) -> bool:
        """Whether a Whisper try may start now: not stopping, the transcriber idle, the radio quiet."""
        return (not self._stop.is_set() and self.worker.idle()
                and time.monotonic() - self.worker.last_call_at >= self.settings.quiet_seconds)

    def run_once(self) -> bool:
        """Gives one call a second look when it's time and the transcriber is free. True when it did."""
        now = self.clock()
        local = datetime.fromtimestamp(now)
        if not self.in_window(local):
            self._end_night()
            return False
        # Hours after midnight belong to the night that started the evening before.
        night = datetime.fromtimestamp(now - (12 * 3600 if local.hour < 12 else 0)).date()
        if night != self._night:
            self._end_night()
            self._night = night
        if self._done_tonight >= self.settings.max_calls:
            return False
        if not self.usable() or not self.may_go():
            return False
        since = int(now - self.settings.max_age_hours * 3600)
        until = int(now - self.settings.min_age_minutes * 60)
        ids = self.db.second_look_candidates(since, until, 1)
        if not ids:
            return False
        try:
            outcome = self.look(ids[0])
        except Exception:
            # Marked, so one bad call can't be tried again every minute all night.
            call = self.db.get_call(ids[0])
            if call:
                self._mark(call, True, {"skipped": "failed"})
            raise
        if outcome.get("paused"):
            return False
        self._done_tonight += 1
        if outcome.get("changed"):
            self._changed_tonight += 1
            log.info("Call %d second look (%s): %s -> %s", ids[0], outcome["how"], outcome["before"], outcome["after"])
        return True

    # One call.

    def look(self, call_id: int, save: bool = True) -> dict:
        """Gives a call its second look. Returns what happened (for the log and the report). "paused": a live
        call came in before a try; nothing was written and the call is looked at again later."""
        call = self.db.get_call(call_id)
        if call is None:
            return {"call_id": call_id, "skipped": "gone", "changed": False}
        if call.get("air") or self.worker.is_air(call):
            return self._mark(call, save, {"skipped": "air band"})
        if not call.get("audio_path") or not (self.config.data_path / call["audio_path"]).exists():
            return self._mark(call, save, {"skipped": "audio missing"})
        s = self.settings
        around = self.db.calls_around(call["talkgroup"], call["call_time"], s.neighbor_minutes * 60,
                                      s.neighbor_minutes * 60, call_id)
        # Only the same talkgroup's call just before is given to Whisper as the words said last.
        previous = [c for c in around if c["call_time"] <= call["call_time"]
                    and call["call_time"] - c["call_time"] <= s.previous_minutes * 60]
        around = with_incident(around, self.incident_calls(call), call_id)
        try:
            found = self._whisper(call, around, previous)
        except Exception as e:
            log.exception("Second look: Whisper failed on call %d", call_id)
            return self._mark(call, save, {"skipped": f"failed: {e}"[:200]})
        if found is None:
            return {"call_id": call_id, "paused": True, "changed": False}
        speech_s, tries = found
        context = (call["talkgroup_label"], call["talkgroup_group"])
        current = {"text": call["transcript"] or "", "confidence": call["confidence"],
                   "problems": self.worker.selfcheck.problems(call["transcript"], call["confidence"], speech_s,
                                                              *context) if self.worker.selfcheck else []}
        # Only versions that say something different, are no worse than the call log's, keep its streets and
        # units, and didn't copy words from the calls around (those are never used, however clean they look).
        others = [c["transcript"] for c in around]
        for t in tries:
            t["echo"] = echoes(t["text"], current["text"], others)
            if t["echo"]:
                t["problems"] = t["problems"] + ["repeats words from the calls around"]
        seen = {current["text"].strip().lower()}
        options = []
        for t in tries:
            key = t["text"].strip().lower()
            if key and key not in seen and not t["echo"] and len(set(t["problems"])) <= len(set(current["problems"])) \
                    and keeps_names(current, t):
                seen.add(key)
                options.append(t)
        picked, reason = None, None
        if options:
            before = [c for c in around if c["call_time"] <= call["call_time"]][-s.context_calls:]
            after = [c for c in around if c["call_time"] > call["call_time"]][:s.context_calls]
            picked, reason = self._ask(call, [current["text"]] + [t["text"] for t in options], before, after)
        chosen = decide(current, options, picked) if options else None
        outcome = {"call_id": call_id, "before": current["text"], "before_problems": current["problems"],
                   "tries": tries, "picked": picked, "reason": reason, "changed": chosen is not None,
                   "how": chosen["how"] if chosen else None, "after": chosen["text"] if chosen else None,
                   "after_problems": chosen["problems"] if chosen else None}
        if chosen is None:
            return self._mark(call, save, outcome, tries)
        if save:
            written = self._save(call, chosen, picked is not None, reason, tries)
            if written is None:
                outcome.update(changed=False, skipped="fixed by hand meanwhile")
            else:
                outcome["after"] = written
        return outcome

    def incident_calls(self, call: dict) -> list[dict]:
        """The other calls of the incident this call is in, or of the one the call before it on its
        talkgroup is in (an unsure call often names no place, so it was never put in one), any talkgroup."""
        incident_id = self.db.incident_of_call(call["id"])
        if incident_id is None:
            last = self.db.last_call_on(call["talkgroup"], call["call_time"], call["id"])
            if last and last.get("incident_id") and call["call_time"] - last["call_time"] <= \
                    self.settings.neighbor_minutes * 60:
                incident_id = last["incident_id"]
        if incident_id is None:
            return []
        return self.db.incident_calls_brief(incident_id)

    def _whisper(self, call: dict, around: list[dict], previous: list[dict]) -> tuple[float, list[dict]] | None:
        """Whisper's careful tries with hindsight, through the worker (one Whisper run at a time). Returns the
        seconds of speech and each try's text, confidence and problems, or None when a live call came in."""
        samples = audio.decode(self.config.data_path / call["audio_path"])
        duration = audio.duration_seconds(samples)
        samples, tone_s = self.worker.clean_audio(call, samples)
        speech_s = max(duration - tone_s, 0.0)
        context = (call["talkgroup_label"], call["talkgroup_group"])
        # No id: the hints line in the log is for live calls. later: the learned hints as counted for now, so
        # the call log is not counted again for this old call's time (worker._learned).
        terms = prompt_terms(self.worker.prompt_terms(*context, call={**call, "id": None}, later=True),
                             hindsight_terms(call, around, self.settings.hint_chars))
        prompts = [("hints from the calls around", ", ".join(terms))]
        if previous and previous[-1].get("transcript"):
            prompts.append(("with the call before", with_previous(terms, previous[-1]["transcript"])))
        tries = []
        for how, prompt in prompts:
            if not self.may_go():
                return None
            result = self.worker.transcribe(samples, prompt, careful=True)
            text, _ = self.worker.finish(result, terms, call, context)
            problems = self.worker.selfcheck.problems(text, result.confidence, speech_s, *context) \
                if self.worker.selfcheck else []
            tries.append({"how": how, "text": text, "raw": result.text, "confidence": result.confidence,
                          "problems": problems})
        return speech_s, tries

    def _ask(self, call: dict, versions: list[str], before: list[dict], after: list[dict]):
        """Ollama's pick (1-based) among the versions and its reason, or (None, None)."""
        if self.ollama is None or time.monotonic() < self._ollama_down_until:
            return None, None
        try:
            answer = self.ollama.ask(pick_prompt(call, versions, before, after), PICK_SCHEMA, system=PICK_SYSTEM)
        except Exception as e:
            self._ollama_down_until = time.monotonic() + OLLAMA_RETRY_S
            log.warning("Second look: Ollama did not answer (%s); only the self-check decides for %d minutes",
                        e, OLLAMA_RETRY_S // 60)
            return None, None
        pick = answer.get("pick")
        if not isinstance(pick, int) or not 1 <= pick <= len(versions):
            return None, None
        return pick, " ".join(str(answer.get("reason") or "").split())[:100] or None

    def _mark(self, call: dict, save: bool, outcome: dict, tries: list[dict] | None = None) -> dict:
        """Notes that a call had its look and kept its transcript, so it isn't looked at again."""
        outcome.setdefault("call_id", call["id"])
        outcome.setdefault("changed", False)
        if save:
            note = {"at": int(self.clock()), "changed": False}
            if outcome.get("skipped"):
                note["skipped"] = outcome["skipped"]
            self.db.update_call(call["id"], second_look=json.dumps(note))
            if tries:
                self._keep_versions(call["id"], tries, None)
        return outcome

    def _keep_versions(self, call_id: int, tries: list[dict], chosen: dict | None):
        try:
            self.db.add_versions(call_id, PASS, _versions(tries, chosen), when=int(self.clock()))
        except Exception:
            log.exception("Second look: could not keep the versions of call %d", call_id)

    def _save(self, call: dict, chosen: dict, by_ollama: bool, reason: str | None, tries: list[dict]) -> str | None:
        """Writes the chosen version, unless the call was fixed by hand or changed meanwhile. Returns the text
        written, or None."""
        text, address_fix = chosen["text"], None
        fixer = getattr(self.worker, "address_fixer", None)
        if fixer:
            try:
                from .address_fix import heard_note
                text, heard = fixer.fix(text, " ".join(filter(None, (call["talkgroup_label"], call["talkgroup_group"]))),
                                        call["call_time"])
                address_fix = heard_note(heard)
            except Exception:
                log.exception("Address check failed on call %d", call["id"])
        note = {"at": int(self.clock()), "changed": True, "how": chosen["how"],
                "picked_by": "ollama" if by_ollama else "checks", "reason": reason, "after": text,
                "before": {k: call[k] for k in SAVED}}
        # Only while the call still has the text this look started from and wasn't fixed by hand.
        written = self.db.update_call_if(
            call["id"], call["transcript"], transcript=text, transcript_raw=chosen["raw"],
            confidence=chosen["confidence"], check_status=selfcheck.UNSURE if chosen["problems"] else selfcheck.FIXED,
            check_notes="; ".join(chosen["problems"]) or None, address_fix=address_fix,
            second_look=json.dumps(note))
        self._keep_versions(call["id"], tries, chosen if written else None)
        if not written:
            log.info("Call %d second look: changed meanwhile (fixed by hand?), left alone", call["id"])
            return None
        if self.on_changed:
            try:
                self.on_changed(call["id"])
            except Exception:
                log.exception("Second look: updating after call %d failed", call["id"])
        return text


def undo(db, call_id: int, clock=time.time) -> str:
    """Puts back the transcript a second look replaced. Returns "undone", "nothing" (no change to undo) or
    "changed since" (the text was fixed by hand or changed after the second look; it is left as it is)."""
    call = db.get_call(call_id)
    if call is None or not call.get("second_look"):
        return "nothing"
    try:
        note = json.loads(call["second_look"])
    except ValueError:
        return "nothing"
    before = note.get("before") if isinstance(note, dict) and note.get("changed") else None
    if not isinstance(before, dict):
        return "nothing"
    after = note.get("after", call["transcript"])
    note.update(changed=False, undone=int(clock()))
    note.pop("before", None)
    if not db.update_call_if(call_id, after, **{k: before.get(k) for k in SAVED}, second_look=json.dumps(note)):
        return "changed since"
    return "undone"


# By hand: what the second look would do to recent unsure calls, without changing them.

def _report(outcomes: list[dict], path: Path, audio_url: str = ""):
    def problems(p):
        return html.escape("; ".join(p or []) or "looks fine")
    rows = []
    for o in outcomes:
        if o.get("skipped") or o.get("paused"):
            why = o.get("skipped") or "transcriber busy"
            rows.append(f"<tr><td>{o['call_id']}</td><td colspan=3>skipped: {html.escape(why)}</td></tr>")
            continue
        tries = "".join(f"<div><b>{html.escape(t['how'])}</b> ({problems(t['problems'])}): {html.escape(t['text'])}</div>"
                        for t in o["tries"])
        if o["changed"]:
            verdict = f"<b class=new>changed</b> ({html.escape(o['how'])})" + \
                (f", Ollama picked #{o['picked']}" if o["picked"] else ", the self-check's rule")
        else:
            verdict = "kept the call log's" + (f" (Ollama picked #{o['picked']})" if o["picked"] else "")
        play = f"<div><a href=\"{audio_url}/api/calls/{o['call_id']}/audio\">Play</a></div>" if audio_url else ""
        rows.append(f"<tr><td>{o['call_id']}{play}</td><td>{html.escape(o['before'])}<div class=p>{problems(o['before_problems'])}</div></td>"
                    f"<td>{tries}</td><td>{verdict}<div class=p>{html.escape(o.get('reason') or '')}</div></td></tr>")
    changed = sum(1 for o in outcomes if o.get("changed"))
    path.write_text(
        "<!doctype html><meta charset=utf-8><title>Second look</title><style>body{font:14px/1.45 system-ui,"
        "sans-serif;margin:16px}td{border-bottom:1px solid #ddd;padding:6px;vertical-align:top}table{border-"
        "collapse:collapse}.p{color:#777;font-size:12px}.new{color:#0a7}</style>"
        f"<h1>Second look (nothing was changed)</h1><p>{len(outcomes)} unsure calls, {changed} would change.</p>"
        "<table><tr><th>Call</th><th>Call log now</th><th>Whisper's new tries</th><th>Result</th></tr>"
        + "".join(rows) + "</table>", encoding="utf-8")


def main(argv=None):
    from .__main__ import add_nvidia_dll_dirs
    from .backends import create_backend
    from .codes import CodeBook
    from .config import load_config
    from .corrections import CorrectionBook
    from .db import Database
    from .hints import LearnedHints
    from .places import PlaceBook
    from .worker import TranscriptionWorker

    parser = argparse.ArgumentParser(description="Show what the overnight second look would do (changes nothing).")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--calls", type=int, default=20)
    parser.add_argument("--ids", help="comma-separated call ids to look at instead of the newest")
    args = parser.parse_args(argv)
    add_nvidia_dll_dirs()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config(Path(args.config) if Path(args.config).exists() else None)
    db = Database(config.data_path / "calls.db")
    placebook = PlaceBook(config.places_path, config.places.prompt_chars, config.places.areas)
    codebook = CodeBook(config.codes_path, config.codes.time_window_minutes, placebook.street_at)
    hints = LearnedHints(config.data_path / "calls.db", config.hints) if config.hints.enabled else None
    worker = TranscriptionWorker(config, db, create_backend, codebook, placebook,
                                 CorrectionBook(config.corrections_path), hints)
    # Not started: Whisper runs right here, on this program's own copy of the model.
    worker._backend = create_backend(config)
    worker.ready.set()

    now = time.time()
    s = config.second_look
    ids = db.second_look_candidates(int(now - s.max_age_hours * 3600), int(now - s.min_age_minutes * 60), 10_000)
    ids = [int(i) for i in args.ids.split(",")] if args.ids else ids[-args.calls:]
    look = SecondLook(config, db, worker)
    if worker.selfcheck is None:
        print("The self-check is off ([self_check] enabled = false); the second look needs it.")
        return 1
    outcomes = []
    for n, call_id in enumerate(ids, 1):
        started = time.perf_counter()
        outcomes.append(look.look(call_id, save=False))
        o = outcomes[-1]
        print(f"[{n}/{len(ids)}] call {call_id} in {time.perf_counter() - started:.1f}s: "
              + ("CHANGED -> " + o["after"] if o.get("changed") else "kept"), flush=True)
    path = config.data_path / f"second-look-{datetime.now():%Y%m%d-%H%M}.html"
    host = config.server.host if config.server.host not in ("0.0.0.0", "") else "127.0.0.1"
    _report(outcomes, path, f"http://{host}:{config.server.port}")
    print(f"Report: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
