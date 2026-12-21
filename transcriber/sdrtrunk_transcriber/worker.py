"""Background thread that transcribes queued calls one at a time."""

import collections
import itertools
import logging
import queue
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from . import airtalk, audio, hints, selfcheck
from .address_fix import heard_note
from .backends import Backend
from .codes import CodeBook, to_twelve_hour
from .config import Config
from .corrections import CorrectionBook
from .db import Database
from .junk import remove_junk
from .places import PlaceBook
from .progress import Progress
from .stalls import StallWatch

log = logging.getLogger(__name__)

# Name of the catch-up job in progress.py (/api/progress).
BACKLOG_JOB = "transcribe"


# Whisper keeps only the last ~224 tokens of a prompt; Ken's 800-character prompts were 291 tokens, so
# the first place names were silently dropped. About 2.75 characters a token.
PROMPT_LIMIT = 600
# A call with no words and at least this much tone (paging tones, alert beeps) is labelled tones only.
TONES_ONLY_MIN_S = 1.0
TONES_ONLY = "tones only"
# Calls that are only a Morse-code station ID are skipped with this label and left out of the call log.
STATION_ID = "station ID"
LAST_RANK = 1_000_000
# Calls left waiting by the last run are done one after every this many new calls (or whenever nothing new
# is waiting), so after a restart new calls still come first but the old ones can't be stuck behind them.
BACKLOG_EVERY = 2
# Touched after every call, so the watchdog can tell a transcriber that is slow to answer but still
# working through calls from one that is stuck (watchdog.py).
HEARTBEAT_FILE = "transcriber-heartbeat"
# The sample terms that vocabulary.example.txt used to ship with. Left in place, Whisper echoes them
# back on unclear audio ("10-4, Main Street, Battalion 1"), so they are ignored.
SAMPLE_VOCABULARY = ["Dispatch", "Engine 12", "Medic 4", "Battalion 1", "10-4", "Main Street"]


# call_versions.pass of the self-check's careful retry on a live call (the second look writes "second look").
LIVE_PASS = "live"


def version(how: str, text: str | None, result, problems: list[str], kept: bool) -> dict:
    """One version of a call for the call_versions table: the finished text, what Whisper returned, its
    confidence, what the self-check found, and whether the call log kept it."""
    return {"how": how, "transcript": text, "transcript_raw": result.text, "confidence": result.confidence,
            "problems": "; ".join(problems) or None, "kept": bool(kept)}


def load_vocabulary(path: Path) -> list[str]:
    """One-term-per-line vocabulary, ignoring blanks and # comments."""
    if not path.exists():
        return []
    terms = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append(line)
    if terms == SAMPLE_VOCABULARY:
        log.warning("%s still holds only the sample terms; ignoring them. Put your own unit and street "
                    "names there, or leave it empty.", path)
        return []
    return terms


def prompt_terms(*term_lists: list[str]) -> list[str]:
    """The hint terms that fit in a Whisper prompt. Whisper only reads the last ~224 tokens of a
    prompt, so when there are too many the earliest terms are dropped."""
    terms = hints.once_each([t for terms in term_lists for t in terms])
    while terms and len(", ".join(terms)) > PROMPT_LIMIT:
        terms.pop(0)
    return terms


def build_prompt(*term_lists: list[str]) -> str:
    """Joins hint terms into a Whisper prompt (see prompt_terms)."""
    return ", ".join(prompt_terms(*term_lists))


class TranscriptionWorker:
    def __init__(self, config: Config, db: Database, backend_factory, codebook: CodeBook,
                 placebook: PlaceBook | None = None, corrections: CorrectionBook | None = None,
                 hints=None, address_fixer=None):
        self.config = config
        self.db = db
        self._backend_factory = backend_factory
        self._backend: Backend | None = None
        # (rank, arrival order, call id): lower ranks first, oldest first within a rank.
        self._queue: "queue.PriorityQueue[tuple[int, int, int | None]]" = queue.PriorityQueue()
        self._order = itertools.count()
        # Calls left unfinished by the last run, oldest first (BACKLOG_EVERY).
        self._backlog: collections.deque[int] = collections.deque()
        self._new_in_a_row = 0
        self._doing_backlog = False
        self._thread = threading.Thread(target=self._run, name="transcriber", daemon=True)
        self._stopping = threading.Event()
        self.ready = threading.Event()
        # One Whisper run at a time: the live calls and the overnight second look (second_look.py) share the
        # loaded model. Without the second look nobody waits on it.
        self._whisper_lock = threading.Lock()
        # A call is being worked on (_run), and when the last call came in (time.monotonic()), so the second
        # look only starts a try while the transcriber is idle and the radio has been quiet a while.
        self._busy = False
        self.last_call_at = 0.0
        # The latest start time (call_time) of the calls come in or transcribed live, or None: the second look
        # asks LearnedHints about it (see _learned).
        self._newest_call_time: float | None = None
        # Calls that waited while the transcriber was closed (progress.py; the server shares one).
        self.progress = Progress()
        # Logs what the program is doing when one call takes over a minute (stalls.py).
        self.stalls = StallWatch()
        self.codebook = codebook
        self.placebook = placebook or PlaceBook(None)
        self.corrections = corrections or CorrectionBook(None)
        self.vocabulary = load_vocabulary(config.vocabulary_path)
        self.air_vocabulary = airtalk.load_terms(config.air_vocabulary_path)
        # LearnedHints (hints.py), or None.
        self.hints = hints
        # AddressFixer (address_fix.py), or None.
        self.address_fixer = address_fixer
        # Spots garbled transcripts for a careful second try (selfcheck.py), or None.
        self.selfcheck = selfcheck.SelfCheck(config, self.placebook, self.codebook) \
            if config.self_check.enabled else None
        # Called with the call id after each transcript is saved (the incident map listens here).
        self.on_done = None
        # Called with (call, samples) with the audio as uploaded, before cleaning (the tone finder).
        self.on_audio = None
        # Called with a call; True puts it ahead of everything else (121.5 emergency calls, aviation.py).
        self.urgent = None

    def is_air(self, call: dict | None) -> bool:
        """Whether a call is on an airport or helicopter talkgroup ([air_transcripts])."""
        return airtalk.is_air(self.config.air_transcripts.talkgroups, call)

    def prompt_terms(self, *context: str | None, call: dict | None = None, later: bool = False) -> list[str]:
        """later: the call is an old one looked at again (the second look); see _learned."""
        if self.is_air(call):
            # Air calls hear none of the county hints, which Whisper wrote into pilot talk.
            return prompt_terms(airtalk.PROMPT_TERMS, self.air_vocabulary)
        # Places first (dropped first when it's too long), then codes, then words fixed on the call log
        # page, then streets and units learned from the call log, then the unit talking and the units heard
        # lately on the talkgroup, then the user's own vocabulary, which Whisper weighs most as it comes last.
        # Each kind keeps its own share of the room (hints.SHARES), so a long list can't push the others out.
        learned = self._learned(call, later) if self.hints and call else []
        talkers = self.hints.talkers(call, self.codebook) if self.hints and call else []
        held = hints.share_out(self.placebook.prompt_terms(*context), self.codebook.prompt_terms(),
                               self.corrections.prompt_terms(), learned, self.vocabulary, limit=PROMPT_LIMIT,
                               talkers=talkers)
        if call and call.get("id") is not None:
            held.log(call["id"])
        return held.terms

    def _learned(self, call: dict, later: bool) -> list[str]:
        """The learned hints (hints.py) for a call. A live call asks for its own time. An old call looked at
        again (later) takes the most heard places and units as counted for now, which LearnedHints keeps
        between calls: asked about the old call's time, it would count the call log again (seconds each
        time), and once more for the next live call. The incidents of the hour come from the old call's time,
        as it had them live.
        "Now" is the start of the newest call seen, not the clock: a count made for the clock's time would look
        newer than the next live call (its call_time is when it started, in whole seconds), which would then
        count again and wait seconds for it. Before any call is seen, the clock's time."""
        if not later:
            self._saw(call)
            return self.hints.terms(call.get("talkgroup"), call.get("call_time"))
        learned = self.hints
        if not learned.config.enabled or learned.config.prompt_chars <= 0:
            return []
        # terms() gives them least important first; most important first here, as fit() takes them.
        heard = list(reversed(learned.terms(call.get("talkgroup"), self._newest_call_time, live=False)))
        try:
            active = learned.active(call["call_time"]) if call.get("call_time") else []
        except sqlite3.Error as e:
            log.warning("Could not read learned hints from the call log: %s", e)
            active = []
        return list(reversed(hints.fit(active + heard, learned.config.prompt_chars)))

    def prompt(self, *context: str | None, call: dict | None = None) -> str:
        return ", ".join(self.prompt_terms(*context, call=call))

    def start(self):
        pending = list(self.db.pending_ids())
        if self.config.transcription.air_last and self.config.air_transcripts.talkgroups:
            # Calls that waited: police, fire and EMS first here too, then the air calls, each oldest first.
            air = {i for i in pending if self.rank(self.db.get_call(i)) > len(self.config.transcription.first_talkgroups)}
            pending = [i for i in pending if i not in air] + [i for i in pending if i in air]
        self.progress.start(BACKLOG_JOB, "Transcribing calls that waited", pending)
        self._backlog.extend(pending)
        self.stalls.start()
        self._thread.start()

    def stop(self, timeout: float = 30) -> bool:
        """Finishes the call in hand and stops. Calls still waiting stay queued in the call log, and the next
        start transcribes them first (pending_ids). True once the thread has ended."""
        self._stopping.set()
        left = len(self._backlog)
        self._backlog.clear()
        while True:
            try:
                _, _, call_id = self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
            left += call_id is not None
        job = self.progress.get(BACKLOG_JOB)
        if job and not job["finished"]:
            # Ends the job: the calls left are no longer being worked on.
            self.progress.start(BACKLOG_JOB, "Transcribing calls that waited", [])
        if left:
            log.info("Stopping: %d calls left for the next start", left)
        # Ranked after every call, so it wakes the thread once nothing else is waiting.
        self._queue.put((LAST_RANK, next(self._order), None))
        self.stalls.stop()
        if self._thread.ident is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Transcriber: still busy %g s after being asked to stop", timeout)
            return False
        return True

    def rank(self, call: dict | None) -> int:
        """Where a call goes in line: its place in first_talkgroups, or after all of them. Airport and
        helicopter calls go after every police, fire and EMS call (air_last), except 121.5 (urgent)."""
        first = self.config.transcription.first_talkgroups
        if call and self.urgent and self.urgent(call):
            return -1
        if call and self.config.transcription.air_last and self.is_air(call):
            return len(first) + 1
        if call:
            names = " ".join(str(call.get(k) or "") for k in ("talkgroup_label", "talkgroup_group", "talkgroup"))
            names = names.lower()
            for i, word in enumerate(first):
                if str(word).lower() in names:
                    return i
        return len(first)

    def _saw(self, call: dict | None):
        """Keeps the newest call_time seen (see _learned)."""
        when = call.get("call_time") if call else None
        if when and (self._newest_call_time is None or when > self._newest_call_time):
            self._newest_call_time = when

    def submit(self, call_id: int):
        self.last_call_at = time.monotonic()
        call = self.db.get_call(call_id)
        self._saw(call)
        self._queue.put((self.rank(call), next(self._order), call_id))

    @property
    def backend(self) -> Backend | None:
        """The loaded Whisper backend, or None before it loaded (or when it could not start)."""
        return self._backend

    def live_busy(self) -> bool:
        return self._busy or self._queue.unfinished_tasks > 0

    def idle(self) -> bool:
        """Whether the transcriber has nothing to do: the model is loaded, no call is in hand or waiting
        (a call taken from the queue counts until it is done), and it isn't stopping."""
        return (self.ready.is_set() and self._backend is not None and not self._busy
                and self._queue.unfinished_tasks == 0 and not self._backlog and not self._doing_backlog
                and not self._stopping.is_set())

    def transcribe(self, samples, prompt: str, careful: bool = False):
        """Whisper, one run at a time (the second look shares the loaded model). careful: the self-check's
        slower retry."""
        if not self._whisper_lock.acquire(blocking=False):
            live = threading.current_thread() is self._thread
            if live:
                # A live call waits for the one second-look try already running.
                self.stalls.step("waiting for the second look's Whisper try")
            self._whisper_lock.acquire()
            if live:
                self.stalls.step("Whisper")
        try:
            if careful:
                return self._backend.transcribe(samples, prompt, careful=True)
            return self._backend.transcribe(samples, prompt)
        finally:
            self._whisper_lock.release()

    def clean_audio(self, call: dict, samples, *, filtered=None, cuts=None):
        """The audio as Whisper hears it ([audio] clean), and the seconds of tones cut."""
        tone_s = 0.0
        if self.config.audio.clean:
            if filtered is None:
                filtered = audio.band_pass(samples)
            samples, tone_s = audio.clean_filtered(filtered, self.config.audio.remove_tones,
                                                   self.config.audio.reduce_hiss, self.config.audio.presence_db,
                                                   cuts=cuts)
            if self.is_air(call) and self.config.air_transcripts.level_speakers:
                samples = audio.level_speakers(samples)
        return samples, tone_s

    def finish(self, result, terms: list[str], call: dict, context: tuple) -> tuple[str, list[str]]:
        """Whisper's text tidied the way a live call's is (_finish), for the second look."""
        return self._finish(result, terms, call, context)

    def queue_size(self) -> int:
        return self._queue.qsize() + len(self._backlog)

    def wait_idle(self, timeout: float = 30) -> bool:
        """Test helper: waits until the queue is drained."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0 and not self._backlog and not self._doing_backlog:
                return True
            time.sleep(0.05)
        return False

    def _run(self):
        try:
            self._backend = self._backend_factory(self.config)
        except Exception:
            log.exception("Could not start the transcription backend; calls will be logged but not transcribed")
            self._backend = None
        self.ready.set()

        heartbeat = self.config.data_path / HEARTBEAT_FILE
        while True:
            # Once stopping, the thread waits for stop()'s marker in the queue and ends there.
            from_backlog = (bool(self._backlog) and not self._stopping.is_set()
                            and (self._queue.empty() or self._new_in_a_row >= BACKLOG_EVERY))
            if from_backlog:
                try:
                    call_id = self._backlog.popleft()
                except IndexError:      # emptied by stop() just now
                    continue
                if self._stopping.is_set():
                    continue            # stays queued in the call log for the next start
                self._doing_backlog = True
                self._new_in_a_row = 0
            else:
                rank, order, call_id = self._queue.get()
                if call_id is None and self._backlog and not self._stopping.is_set():
                    # The end marker without stop() (tests): the calls that waited are done first.
                    self._queue.task_done()
                    self._queue.put((rank, order, None))
                    self._new_in_a_row = BACKLOG_EVERY
                    continue
                if call_id is None or self._stopping.is_set():
                    # Stopping: no new call is started (one left here stays queued for the next start).
                    self._queue.task_done()
                    return
                self._new_in_a_row += 1
            try:
                self._busy = True
                self.stalls.begin(call_id)
                self._process(call_id)
            except Exception as e:
                log.exception("Call %s failed", call_id)
                self.db.update_call(call_id, status="failed", error=str(e)[:500])
            finally:
                self._busy = False
                self.stalls.end()
                self.progress.step(BACKLOG_JOB, call_id)
                if from_backlog:
                    self._doing_backlog = False
                else:
                    self._queue.task_done()
                try:
                    heartbeat.touch()
                except OSError:
                    pass

    def _process(self, call_id: int):
        step = self.stalls.step
        step("reading the call log")
        call = self.db.get_call(call_id)
        if call is None:
            return

        self.db.update_call(call_id, status="processing")
        step("reading the audio file")
        samples = audio.decode(self.config.data_path / call["audio_path"])
        duration = round(audio.duration_seconds(samples), 2)

        if self.on_audio:
            step("tone finder")
            try:
                self.on_audio(call, samples)
            except Exception:
                log.exception("Tone finder failed on call %d", call_id)

        step("cleaning the audio")
        if self._backend is None:
            self.db.update_call(call_id, status="failed", duration_s=duration,
                                error="transcription backend did not start, see the log")
            return

        if duration < self.config.transcription.min_duration_s:
            self.db.update_call(call_id, status="skipped", duration_s=duration, error="too short")
            return

        filtered = audio.band_pass(samples) if self.config.audio.hide_station_ids else None
        if filtered is not None and audio.is_morse_id(filtered):
            self.db.update_call(call_id, status="skipped", duration_s=duration, error=STATION_ID)
            log.info("Call %d TG %s (%.1fs): Morse station ID, hidden", call_id, call["talkgroup"], duration)
            return

        air = self.is_air(call)
        cuts = []
        samples, tone_s = self.clean_audio(call, samples, filtered=filtered, cuts=cuts)
        del filtered
        step("preparing Whisper hints")

        started = time.perf_counter()
        context = (call["talkgroup_label"], call["talkgroup_group"])
        terms = self.prompt_terms(*context, call=call)
        prompt = ", ".join(terms)
        step("Whisper")
        result = self.transcribe(samples, prompt)
        step("tidying the words")
        transcript, junk = self._finish(result, terms, call, context)
        check = {}
        if self.selfcheck:
            step("self-check (Ollama, second try)")
            result, transcript, junk, check = self._self_check(
                call, samples, max(duration - tone_s, 0.0), prompt, terms, context, result, transcript, junk)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        address_fix = None
        if self.address_fixer and not air:
            step("address check")
            # On the finished text, after any second try, so a real address is checked once.
            try:
                transcript, heard = self.address_fixer.fix(transcript, " ".join(filter(None, context)),
                                                           call["call_time"])
                address_fix = heard_note(heard)
            except Exception:
                log.exception("Address check failed on call %d", call_id)

        step("saving to the call log")
        self.db.update_call(
            call_id,
            status="done",
            duration_s=duration,
            transcript=transcript,
            transcript_raw=result.text,
            address_fix=address_fix,
            confidence=result.confidence,
            backend=self._backend.name,
            model=self._backend.model,
            transcribe_ms=elapsed_ms,
            # Shown in place of "no speech found", so a tone-out doesn't look like a missed call.
            error=TONES_ONLY if not transcript and tone_s >= TONES_ONLY_MIN_S else None,
            **check,
        )
        if getattr(result, "words", ()):
            from .accuracy import timed_words
            try:
                self.db.save_word_review(call_id, result.text, timed_words(result.words, cuts, duration))
            except Exception:
                log.exception("Could not save optional word timing for call %d", call_id)
        notes = ([f"{tone_s:.1f}s of tones cut"] if tone_s else []) + [f"{name} removed" for name in junk] \
            + ([f"address heard as {address_fix}"] if address_fix else [])
        log.info("Call %d TG %s (%.1fs%s) in %d ms: %s", call_id, call["talkgroup"], duration,
                 "".join(", " + note for note in notes), elapsed_ms, transcript or "(no speech)")
        if self.on_done:
            step("after the call (speakers, unit board, map, summaries)")
            self.on_done(call_id)

    def _self_check(self, call, samples, speech_s, prompt, terms, context, result, transcript, junk):
        """Checks a transcript for signs it is garbled (selfcheck.py). When it looks wrong, Whisper runs
        again more carefully and the better of the two is kept. Returns the kept result, transcript and
        junk, and the check's columns for the call log."""
        county = not self.is_air(call)
        problems = self.selfcheck.problems(transcript, result.confidence, speech_s, *context, county=county)
        if not problems:
            reason = self.selfcheck.ask_ollama(transcript, result.confidence, call["talkgroup_label"])
            problems = [reason] if reason else []
        if not problems:
            return result, transcript, junk, {"check_status": selfcheck.OK, "check_notes": None,
                                              "first_transcript": None}
        notes, first_transcript = "; ".join(problems), None
        if self.config.self_check.retry and self._backend.careful_retry:
            retry = self.transcribe(samples, prompt, careful=True)
            retry_text, retry_junk = self._finish(retry, terms, call, context)
            retry_problems = self.selfcheck.problems(retry_text, retry.confidence, speech_s, *context,
                                                     county=county)
            if problems[0].startswith("AI:") and not retry_problems and retry_text != transcript:
                reason = self.selfcheck.ask_ollama(retry_text, retry.confidence, call["talkgroup_label"])
                retry_problems = [reason] if reason else []
            log.info("Call %d self-check: %s; careful retry: %s", call["id"], notes,
                     "; ".join(retry_problems) or "looks fine")
            retry_won = selfcheck.better((transcript, result.confidence, problems),
                                         (retry_text, retry.confidence, retry_problems))
            # Both versions are kept, so retries can be judged later (E2 A4): the texts the rule compared.
            self._keep_versions(call["id"], [
                version("first try", transcript, result, problems, kept=not retry_won),
                version("careful retry", retry_text, retry, retry_problems, kept=retry_won)])
            if retry_won:
                first_transcript = transcript
                result, transcript, junk, problems = retry, retry_text, retry_junk, retry_problems
            notes = "; ".join(problems) or None
        return result, transcript, junk, {
            "check_status": selfcheck.UNSURE if problems else selfcheck.FIXED,
            "check_notes": notes,
            "first_transcript": first_transcript,
        }

    def _keep_versions(self, call_id: int, versions: list[dict]):
        """Saves the careful retry's versions (call_versions). A failure is logged: the call itself still
        gets saved."""
        try:
            self.db.add_versions(call_id, LIVE_PASS, versions)
        except Exception:
            log.exception("Call %d: could not keep both versions of the careful retry", call_id)

    def _finish(self, result, terms: list[str], call: dict, context: tuple) -> tuple[str, list[str]]:
        """Whisper's text cleaned up: junk removed, then places, codes and Ken's own fixes."""
        transcript, junk = result.text, []
        if self.config.transcription.junk_filter:
            # The talkers' call signs (hints.Terms) are no echo: units read out in the order they talked.
            # Unless the whole call is nothing but them and Whisper was known to be unsure (junk.is_talker_echo).
            transcript, junk = remove_junk(transcript, result.confidence, terms,
                                           self.config.transcription.stock_phrase_logprob,
                                           self.config.transcription.english_only,
                                           not_echo=getattr(terms, "talkers", ()))
        if self.is_air(call):
            # No county streets, 10-codes or dispatch times on the air band.
            transcript = airtalk.normalize(transcript)
            return self.corrections.normalize(transcript, call["talkgroup_label"]), junk
        # Places first, so "route ten" becomes Route 10 before the codes see "ten".
        transcript = self.placebook.normalize(transcript, *context)
        transcript = self.codebook.normalize(transcript, datetime.fromtimestamp(call["call_time"]))
        # Ken's own fixes last: they were learned from the finished transcript.
        transcript = self.corrections.normalize(transcript, call["talkgroup_label"])
        if self.config.codes.twelve_hour:
            transcript = to_twelve_hour(transcript)
        return transcript, junk
