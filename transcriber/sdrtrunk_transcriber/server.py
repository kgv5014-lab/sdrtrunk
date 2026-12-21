"""HTTP side: an Rdio Scanner compatible call-upload endpoint plus the call log page and API.

SDRTrunk's Rdio Scanner streaming option posts one multipart form per call:
key, system, audio (MP3), dateTime (unix seconds), talkgroup, source, frequency,
talkerAlias, talkgroupLabel, talkgroupGroup, systemLabel, patches.
When it (re)connects it posts key, system and test=1, and treats a reply starting with
"Incomplete call data: no talkgroup" as a working server. An upload counts as delivered
when the reply is HTTP 200 and contains "Call imported successfully."

SDRTrunk's two-tone paging decoder posts each tone-out page as JSON to /api/page:
key, dateTime (unix seconds), toneA, toneB (null for a long tone), toneASeconds, label (station
name from SDRTrunk's paging_tones.csv, or null), system, site, channel, frequency.

At the top of each hour SDRTrunk posts each dongle's signal quality as JSON to /api/signal
(see signal_quality.py).
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import uuid
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.datastructures import UploadFile
from starlette.middleware.gzip import GZipMiddleware

from . import audio, incident_audio, live, second_look as second_looks, settings_page, share, webapp
from .alerts import Alerter
from .backends import create_backend
from .codes import CodeBook
from .corrections import CorrectionBook
from .hints import LiveHints
from .places import PlaceBook
from .address_fix import AddressBook, AddressFixer
from .addresses import Gazetteer
from .aircraft import KINDS, AircraftWatch, incident_helicopters
from .aviation import AviationLog, tar1090_url
from .workload import Workload
from .traffic import Traffic511
from .config import Config
from .db import Database
from .geocode import Geocoder
from .incidents import MapWorker, highlights, services_of
from .history import TYPES as HISTORY_TYPES, HistoryKeeper, to_csv as history_csv
from .zones import ZoneWatch, read_zones
from .speakers import SpeakerBook
from .recaps import RecapMaker, to_api as recap_to_api
from .summaries import OUTCOMES, Summarizer, attach as attach_summary, attach_updates, incident_basis
from .signal_quality import SignalWatch
from .recordings import RecordingCleanup
from .second_look import SecondLook
from .scan_focus import toned_out
from .tones import ToneFinder
from .units import UnitBoard
from .worker import TranscriptionWorker

log = logging.getLogger(__name__)

TEST_REPLY = "Incomplete call data: no talkgroup"
SUCCESS_REPLY = "Call imported successfully."
WEB_DIR = Path(__file__).parent / "web"


def _int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _text(form, name: str) -> str | None:
    value = form.get(name)
    if value is None or isinstance(value, UploadFile):
        return None
    value = str(value).strip()
    return value or None


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _clip(value, length: int = 200) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value[:length] or None


class _Json:
    """A JSON reply made once, with its ETag, to be sent again as long as nothing changed (_Answers)."""

    def __init__(self, data):
        self.body = json.dumps(jsonable_encoder(data), separators=(",", ":"), ensure_ascii=False).encode()
        self.etag = '"' + hashlib.sha1(self.body).hexdigest()[:20] + '"'

    def respond(self, request: Request) -> Response:
        """JSON with an ETag, or an empty 304 when the page already has this exact reply.

        The map and calls pages poll every few seconds; over a phone's data plan, sending the same
        hundreds of kilobytes again each time is what makes them slow.
        """
        headers = {"ETag": self.etag, "Cache-Control": "no-cache"}
        if request.headers.get("if-none-match") == self.etag:
            return Response(status_code=304, headers=headers)
        return Response(self.body, media_type="application/json", headers=headers)


def _json_unless_unchanged(request: Request, data) -> Response:
    return _Json(data).respond(request)


def _file_stamp(path: Path | None):
    try:
        found = path.stat() if path else None
    except OSError:
        return None
    return (found.st_mtime_ns, found.st_size) if found else None


class _Answers:
    """The pages' answers, kept until anything they are made from may have changed.

    Every open call log, map and aviation page asks every 5-10 seconds, and each answer was many queries
    (holding the call log the transcriber needs) plus code labels for every call. Now an unchanged answer
    costs one tiny query (Database.marker: rows written by this program, saves by another one) and a look at
    the files the labels come from (codes.csv, places.csv). Any change throws every kept answer away, so an
    answer is always the one the work would give now.
    """

    MAX_KEPT = 256   # a page whose question moves with the clock adds one each time; cleared well before a lot
    # Code labels and highlights of single calls, kept across changes to the call log (a busy hour changes it
    # between most refreshes): they depend only on the call's words, talkgroup and time, and the two files.
    # About 1 ms of work per call; the map shows thousands.
    MAX_LABELS = 10000

    def __init__(self, db: Database, files=()):
        self.db = db
        self.files = list(files)
        self._lock = threading.Lock()
        self._stamp = None
        self._kept: dict = {}
        self._labels: dict = {}

    def view(self) -> "_AnswersView":
        """Read once per request, before any work: a write during the work leaves a newer stamp, so what
        the work made is never kept as the answer for the newer state."""
        files = tuple(_file_stamp(p) for p in self.files)
        stamp = (self.db.marker(), files)
        with self._lock:
            if stamp != self._stamp:
                if self._stamp is None or self._stamp[1] != files:
                    self._labels = {}
                self._stamp, self._kept = stamp, {}
        return _AnswersView(self, stamp)


class _AnswersView:
    def __init__(self, answers: _Answers, stamp):
        self.answers, self.stamp = answers, stamp

    def _label(self, key, make):
        labels = self.answers._labels
        found = labels.get(key)
        if found is None:
            found = make()
            if len(labels) >= self.answers.MAX_LABELS:
                labels.clear()
            labels[key] = found
        return found

    def codes(self, codebook: CodeBook, call: dict) -> list[dict]:
        """codebook.annotate for a call. Keyed by the files' stamp too, so a label worked out while
        codes.csv was being changed is never used for the new list."""
        key = ("codes", self.stamp[1], call["transcript"], call["talkgroup_label"], call["talkgroup_group"],
               call.get("call_time"))
        return self._label(key, lambda: codebook.annotate(call["transcript"], call["talkgroup_label"],
                                                          call["talkgroup_group"], call_time=call.get("call_time")))

    def highlights(self, text: str | None):
        return self._label(("highlights", text), lambda: highlights(text))

    def get(self, key, make):
        answers = self.answers
        with answers._lock:
            if answers._stamp == self.stamp and key in answers._kept:
                return answers._kept[key]
        value = make()
        with answers._lock:
            if answers._stamp == self.stamp:
                if len(answers._kept) >= answers.MAX_KEPT:
                    answers._kept.clear()
                answers._kept[key] = value
        return value


class _CompressText:
    """Gzips the pages and JSON replies, but not call audio, the live stream or camera pictures.

    Those are already compressed, and Safari plays audio with range requests that gzip would break.
    """

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1000)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if scope["type"] == "http" and not path.endswith(("/audio", "/image", ".mp3")):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def _is_loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return host == "localhost"


def _safe(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", value or "")[:24] or "x"


def create_app(config: Config, backend_factory=create_backend) -> FastAPI:
    data_path = config.data_path
    (data_path / "calls").mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(data_path / "calls.db")
        placebook = PlaceBook(config.places_path, config.places.prompt_chars, config.places.areas)
        codebook = CodeBook(config.codes_path, config.codes.time_window_minutes, placebook.street_at)
        corrections = CorrectionBook(config.corrections_path)
        hints = LiveHints(data_path / "calls.db", config.hints) if config.hints.enabled else None
        gazetteer = Gazetteer(config.geo_path, config.places_path) \
            if config.map.enabled or config.places.fix_addresses else None
        address_book = AddressBook(config.ranges_path)
        fixer = None
        if gazetteer and config.places.fix_addresses:
            window = config.map.incident_window_minutes * 60

            def near_incidents(call_time):
                return [(i["lat"], i["lon"]) for i in db.nearby_incidents(call_time - window, call_time)]

            fixer = AddressFixer(gazetteer, address_book, near_incidents)
        worker = TranscriptionWorker(config, db, backend_factory, codebook, placebook, corrections, hints, fixer)
        # Catch-up jobs (calls that waited, map re-sort, summaries) for the window, /map and fetch-places.
        progress = worker.progress
        alerter = Alerter(config, db) if config.alerts.enabled else None
        speakers = None
        if config.speakers.enabled:
            speakers = SpeakerBook(db, config.speakers.dispatch_talkgroups, config.speakers.police_talkgroups)
            try:
                # Before the map starts, so incidents rebuilt from older calls know who was talking.
                labelled = speakers.backfill()
                if labelled:
                    log.info("Speakers: labelled %d older calls", labelled)
            except Exception:
                log.exception("Speakers: could not label older calls")
        summarizer = Summarizer(config, db) if config.summaries.enabled else None
        if summarizer:
            summarizer.progress = progress
        if config.tones.enabled:
            tone_finder = worker.on_audio = ToneFinder(config, db, alerter, audio.WHISPER_RATE, codebook)
        aviation = AviationLog(config, db, alerter=alerter) if config.aviation.enabled else None
        if aviation:
            worker.urgent = aviation.urgent
            try:
                # Before the map starts, so earlier airport calls aren't placed on it.
                marked = aviation.backfill()
                if marked:
                    log.info("Aviation: moved %d earlier calls to the aviation page", marked)
            except Exception:
                log.exception("Aviation: could not mark earlier calls")
        map_worker = None
        if config.map.enabled:
            geocoder = Geocoder(db, config.map.area, contact=config.map.contact_email) \
                if config.map.online_lookup else None
            map_worker = MapWorker(config, db, gazetteer, geocoder, address_book)
            map_worker.progress = progress

            def placed(call_id, incident_id, call):
                if alerter:
                    alerter.incident_call(call_id, incident_id, call["call_time"], call["transcript"])
                if summarizer:
                    summarizer.incident_changed(incident_id)

            map_worker.on_placed = placed
            zones = read_zones(config.alerts.zones) if alerter else []
            if zones:
                watch = app.state.zone_watch = ZoneWatch(zones, gazetteer, geocoder)

                def looked_at(call, incident_id):
                    found = watch.check(call, db.get_incident(incident_id) if incident_id else None)
                    if found:
                        zone, where, incident = found
                        alerter.zone_call(zone, where, call, incident)

                map_worker.on_done = looked_at
            if summarizer:
                # Calls moved between incidents by hand on the map.
                map_worker.on_changed = lambda ids: [summarizer.incident_changed(i) for i in ids]
            map_worker.start()
        # A lasting copy of every incident for the heat map (/history), kept when the map is rebuilt.
        history = HistoryKeeper(db) if map_worker else None
        if history:
            history.start()

        units = UnitBoard(db, codebook)
        try:
            units.rebuild()
        except Exception:
            log.exception("Unit board: could not read recent calls")

        def done(call_id):
            if aviation:
                try:
                    air = aviation.call_done(call_id)
                except Exception:
                    log.exception("Aviation: call %s failed", call_id)
                    air = (db.get_call(call_id) or {}).get("air")
                if air:
                    # Airport and helicopter radio: not for the unit board, the map or the summaries.
                    return
            if speakers:
                # First: the unit board, the map and the summaries read the label.
                try:
                    speakers.apply(call_id)
                except Exception:
                    log.exception("Speakers: call %s failed", call_id)
            if config.tones.enabled:
                tone_finder.learn_if_due()
            try:
                units.call_done(call_id)
            except Exception:
                log.exception("Unit board: call %s failed", call_id)
            if map_worker:
                map_worker.submit(call_id)
            if summarizer:
                summarizer.call_done(call_id)
            if aircraft and not aviation:
                # A pilot saying "Life Flight 2" on the air band marks that helicopter as medevac (with the
                # aviation page on, AviationLog.call_done does this with the plane it matched).
                try:
                    aircraft.heard_on_radio(db.get_call(call_id) or {})
                except Exception:
                    log.exception("Helicopters: call %s failed", call_id)

        worker.on_done = done
        aircraft = AircraftWatch(config, db, alerter) if config.aircraft.enabled else None
        if aircraft:
            aircraft.start()
        if aviation:
            aviation.aircraft = aircraft
        traffic = Traffic511(config) if config.traffic.enabled else None
        if traffic:
            traffic.start()
        workload = app.state.workload = Workload(config)
        workload.live_busy = worker.live_busy
        workload.start()
        if summarizer:
            summarizer.workload = workload
            summarizer.start()
        recaps = RecapMaker(config, db, alerter) if config.recaps.enabled and config.map.enabled else None
        if recaps:
            recaps.workload = workload
            recaps.start()
        recordings = RecordingCleanup(config, db)
        if recordings.enabled:
            recordings.start()
        worker.start()
        app.state.db = db
        # Code labels are worked out from codes.csv and places.csv (house numbers) on every answer.
        app.state.answers = _Answers(db, [codebook.path, placebook.path])
        app.state.worker = worker
        app.state.progress = progress
        app.state.codebook = codebook
        app.state.corrections = corrections
        app.state.map_worker = map_worker
        app.state.history = history
        app.state.alerter = alerter
        app.state.summarizer = summarizer
        app.state.recaps = recaps
        app.state.aircraft = aircraft
        app.state.aviation = aviation
        app.state.traffic = traffic
        app.state.units = units
        app.state.signal = SignalWatch(config.signal, db, alerter) if config.signal.enabled else None
        app.state.speakers = speakers
        # At night, calls still unsure get another careful try with hints from the calls around them
        # (second_look.py), on the Whisper model the worker loaded. It is there whenever the self-check is on,
        # so the tray and the call log can switch it on or off, run or pause it without a restart
        # ([second_look] enabled, or data/second-look.json once switched from there, says whether it runs).
        second_look = SecondLook(config, db, worker) if worker.selfcheck is not None else None
        if second_look:
            # A changed transcript gets what a hand fix gets (speakers, the map), without learning corrections.
            second_look.on_changed = lambda call_id: _after_fix(app, call_id, db.get_call(call_id))
            second_look.workload = workload
            second_look.start()
        app.state.second_look = second_look
        log.info("Listening for SDRTrunk uploads at http://%s:%d/api/call-upload",
                 config.server.host, config.server.port)
        yield
        # Each stops after the work in hand; what was still waiting is picked up from the call log at the
        # next start. The phone alerts go last, as the others may still send one. The second look goes first,
        # so it never holds Whisper while the transcriber finishes its call.
        stopped = [second_look.stop()] if second_look else []
        workload.stop()
        stopped += [worker.stop(), recordings.stop()]
        if hints:
            stopped.append(hints.stop())
        if aircraft:
            stopped.append(aircraft.stop())
        if traffic:
            traffic.stop()
        if history:
            stopped.append(history.stop())
        if map_worker:
            stopped.append(map_worker.stop())
        if summarizer:
            stopped.append(summarizer.stop())
        if recaps:
            stopped.append(recaps.stop())
        if alerter:
            stopped.append(alerter.stop())
        if all(stopped):
            db.close()
        else:
            # A worker still busy (an Ollama answer, say) would fail on a closed call log; the program
            # closes it on exit instead, and what that worker didn't save is done again at the next start.
            log.warning("Leaving the call log open for the work still in hand")

    def _after_fix(app: FastAPI, call_id: int, call: dict | None):
        """What follows a changed transcript (a hand fix, a second look or its Undo): the aviation match, who
        is talking, and the map for a call it couldn't place before."""
        if call is None:
            return
        if app.state.aviation and call.get("air"):
            # A fixed call sign may match a different plane.
            app.state.aviation.call_done(call_id, alert=False)
        if app.state.speakers:
            app.state.speakers.apply(call_id, learn=False)
        # A fixed street name may put a call on the map that wasn't placed before.
        map_worker = app.state.map_worker
        if map_worker and call["map_status"] in ("none", "follow-up"):
            app.state.db.set_map_status(call_id, None)
            map_worker.submit(call_id)

    def _dress_calls(app: FastAPI, calls: list[dict], answers) -> list[dict]:
        """Call log rows as the page gets them: aircraft, code labels, incident, summary, second look."""
        db = app.state.db
        _aircraft_of(calls)
        codebook = app.state.codebook
        # Labels follow codes.csv, so edits to it apply to old calls too (_Answers).
        for call in calls:
            call["codes"] = answers.codes(codebook, call)
            # What the page shows of the second look; the columns Undo puts back stay here.
            call["second_look"] = second_looks.page_view(call.get("second_look"))
        if app.state.map_worker:
            # Which incident on the map each call is in, for the dashboard's "Show on map".
            incidents = db.incidents_of_calls([call["id"] for call in calls])
            for call in calls:
                call["incident_id"] = incidents.get(call["id"])
        if app.state.summarizer:
            summaries = db.summaries("call", [call["id"] for call in calls])
            for call in calls:
                attach_summary(summaries, call)
        return calls

    app = FastAPI(title="SDRTrunk transcriber", lifespan=lifespan)
    app.add_middleware(_CompressText)
    app.state.live = live.LiveHub(live.AviationMute(config, data_path)) if config.listen.enabled else None
    app.state.zone_watch = None
    app.state.second_look = None

    async def call_upload(request: Request):
        form = await request.form()

        if config.server.api_key:
            key = _text(form, "key") or ""
            if not hmac.compare_digest(key.encode(), config.server.api_key.encode()):
                log.warning("Rejected an upload with the wrong API key from %s", request.client.host)
                return PlainTextResponse("Invalid API key", status_code=401)

        upload = form.get("audio")
        talkgroup = _text(form, "talkgroup")

        # The connection test and any malformed call get Rdio Scanner's "incomplete" reply.
        if _text(form, "test") or not talkgroup or not isinstance(upload, UploadFile):
            return PlainTextResponse(TEST_REPLY, status_code=417)

        audio_bytes = await upload.read()
        if not audio_bytes:
            return PlainTextResponse("Incomplete call data: no audio", status_code=417)

        # The database arbitrates concurrent attempts, including retries across a restart.
        upload_id = request.headers.get("x-upload-id")
        if upload_id is not None:
            try:
                upload_id = str(uuid.UUID(upload_id))
            except ValueError:
                return PlainTextResponse("Invalid upload ID", status_code=400)
        else:
            # Older senders have no ID. Pair one late original with a retry that got here first.
            seen = getattr(request.app.state, "recent_uploads", None)
            if seen is None:
                seen = request.app.state.recent_uploads = {}
            now = time.monotonic()
            while seen and next(iter(seen.values()))[0] < now - 600:
                del seen[next(iter(seen))]
            fingerprint = (upload.filename, _text(form, "dateTime"), talkgroup, _text(form, "source"),
                           _text(form, "system"), _text(form, "frequency"), len(audio_bytes), hash(audio_bytes))
            retry = bool(request.headers.get("x-upload-retry"))
            if fingerprint in seen:
                noted, previous, retry_first = seen[fingerprint]
                if retry or retry_first:
                    if not retry:
                        seen[fingerprint] = (noted, previous, False)
                    log.info("Call %s came again from SDRTrunk (TG %s); kept the first copy", previous, talkgroup)
                    return PlainTextResponse(SUCCESS_REPLY)

        call_time = _int(_text(form, "dateTime"), int(time.time()))
        source = _text(form, "source")
        local = datetime.fromtimestamp(call_time)
        suffix = Path(upload.filename or "").suffix.lower() or ".mp3"
        if suffix not in (".mp3", ".wav", ".m4a"):
            suffix = ".mp3"
        relative = Path("calls", local.strftime("%Y"), local.strftime("%m"), local.strftime("%d"),
                        f"{local.strftime('%H%M%S')}_TG{_safe(talkgroup)}_R{_safe(source)}_"
                        f"{secrets.token_hex(12)}{suffix}")
        target = data_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(audio_bytes)

        call = {
            "call_time": call_time,
            "received_at": int(time.time()),
            "system_id": _text(form, "system"),
            "system_label": _text(form, "systemLabel"),
            "talkgroup": talkgroup,
            "talkgroup_label": config.channels.name_for(_int(_text(form, "frequency")))
                               or _text(form, "talkgroupLabel"),
            "talkgroup_group": _text(form, "talkgroupGroup"),
            "source": source,
            "talker_alias": _text(form, "talkerAlias"),
            "frequency": _int(_text(form, "frequency")),
            "patches": _text(form, "patches"),
            "audio_path": relative.as_posix(),
        }
        if request.app.state.aviation:
            # Airport and helicopter channels go to the aviation page, not the main call log.
            call["air"] = request.app.state.aviation.air_of(call)
        try:
            call_id = request.app.state.db.insert_call({**call, "upload_id": upload_id})
        except Exception:
            target.unlink(missing_ok=True)
            raise
        if call_id is None:
            target.unlink(missing_ok=True)
            return PlainTextResponse(SUCCESS_REPLY)
        if upload_id is None:
            seen.pop(fingerprint, None)
            seen[fingerprint] = (now, call_id, retry)
        request.app.state.worker.submit(call_id)
        if request.app.state.live:
            await live.add_call(request.app.state.live, {**call, "id": call_id}, target)
        return PlainTextResponse(SUCCESS_REPLY)

    # Rdio Scanner's own path, plus the bare host SDRTrunk defaults to.
    app.post("/api/call-upload")(call_upload)
    app.post("/")(call_upload)

    def _key_ok(request: Request, body: dict, what: str) -> bool:
        # SDRTrunk on the same computer needs no key; anything else must send the upload key.
        if config.server.api_key and not _is_loopback(request.client.host if request.client else None):
            key = str(body.get("key") or "")
            if not hmac.compare_digest(key.encode(), config.server.api_key.encode()):
                log.warning("Rejected a %s with the wrong API key from %s", what, request.client.host)
                return False
        return True

    @app.post("/api/signal")
    async def signal_upload(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return PlainTextResponse("Expected a JSON body", status_code=400)
        if not isinstance(body, dict):
            return PlainTextResponse("Expected a JSON object", status_code=400)
        if not _key_ok(request, body, "signal report"):
            return PlainTextResponse("Invalid API key", status_code=401)
        watch = request.app.state.signal
        if watch is None:
            return {"stored": 0, "problems": [], "note": "[signal] enabled = false"}
        try:
            return watch.report(body)
        except ValueError as e:
            return PlainTextResponse(str(e), status_code=400)

    @app.get("/api/signal")
    def list_signal(request: Request, hours: float = 24):
        """The hourly rows SDRTrunk sent, newest hours last."""
        return request.app.state.db.signal_hours(int(time.time() - hours * 3600))

    @app.post("/api/page")
    async def page_upload(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return PlainTextResponse("Expected a JSON body", status_code=400)
        if not isinstance(body, dict):
            return PlainTextResponse("Expected a JSON object", status_code=400)

        if not _key_ok(request, body, "page"):
            return PlainTextResponse("Invalid API key", status_code=401)

        tone_a = _number(body.get("toneA"))
        if tone_a is None or tone_a <= 0:
            return PlainTextResponse("Page needs toneA", status_code=400)
        tone_b = _number(body.get("toneB"))
        frequency = _number(body.get("frequency"))
        page = {
            "page_time": _number(body.get("dateTime")) or time.time(),
            "received_at": int(time.time()),
            "tone_a": tone_a,
            "tone_b": tone_b if tone_b and tone_b > 0 else None,
            "tone_a_seconds": _number(body.get("toneASeconds")),
            "label": _clip(body.get("label")),
            "system_label": _clip(body.get("system")),
            "site": _clip(body.get("site")),
            "channel": _clip(body.get("channel")),
            "frequency": int(frequency) if frequency else None,
        }
        page["id"] = request.app.state.db.insert_page(page)
        if request.app.state.alerter:
            request.app.state.alerter.page(page)
        return {"id": page["id"]}

    @app.get("/api/pages")
    def list_pages(request: Request, since: float | None = None, until: float | None = None, q: str = "",
                   limit: int = 200):
        return request.app.state.answers.view().get(
            ("pages", since, until, q, limit), lambda: request.app.state.db.pages(since, until, q, limit))

    @app.get("/api/scan-focus")
    def scan_focus(request: Request):
        """Smart Fire Scan: the departments SDRTrunk's Fire Scan stays on, because they were toned out."""
        return toned_out(request.app.state.db, config.channels)

    # ---- the one app with tabs, its dark look and home-screen icon (webapp.py)

    @app.get("/app", response_class=HTMLResponse)
    def app_page():
        return webapp.page("app.html")

    @app.get("/api/health")
    def health_status(request: Request):
        state = request.app.state
        stats = state.summarizer.queue_stats() if state.summarizer else None
        return {**state.workload.status(), "queue": state.worker.queue_size(),
                "summaries_queue": stats["pending"] if stats else 0, "summary_stats": stats}

    @app.get("/accuracy", response_class=HTMLResponse)
    def accuracy_page():
        return webapp.page("accuracy.html")

    @app.get("/api/accuracy")
    def accuracy_report(request: Request):
        from .accuracy import report
        return report(request.app.state.db, config.faster_whisper.word_timestamps)

    @app.post("/api/accuracy/{call_id}/{verdict}")
    def accuracy_feedback(request: Request, call_id: int, verdict: str):
        if verdict not in ("better", "worse", "same", "clear"):
            raise HTTPException(400, "Unknown rating")
        if not request.app.state.db.rate_second_look(call_id, verdict):
            raise HTTPException(409, "Second Look change is no longer available")
        return {"ok": True}

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard_page():
        return webapp.page("dashboard.html")

    @app.get("/cameras", response_class=HTMLResponse)
    def cameras_page():
        return webapp.page("cameras.html")

    for asset_name in webapp.ASSETS:
        def serve_asset(name: str = asset_name):
            body, media = webapp.asset(name)
            return Response(body, media_type=media, headers={"Cache-Control": "no-cache"})
        app.add_api_route("/" + asset_name, serve_asset, methods=["GET"], include_in_schema=False)

    @app.get("/api/alive")
    async def alive():
        """For the watchdog: answered straight from the web server, without the call database or the worker
        threads, so a busy moment can't make the transcriber look dead."""
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index():
        return webapp.page("index.html")

    @app.get("/api/calls")
    def list_calls(request: Request, q: str = "", talkgroup: str = "", source: str = "",
                   before_id: int | None = None, limit: int = 100):
        def make():
            calls = request.app.state.db.search(q, talkgroup, source, before_id, limit)
            return _Json(_dress_calls(request.app, calls, answers))

        answers = request.app.state.answers.view()
        return answers.get(("calls", q, talkgroup, source, before_id, limit), make).respond(request)

    def _aircraft_of(calls: list[dict]):
        for call in calls:
            call["aircraft"] = json.loads(call["aircraft"]) if call.get("aircraft") else []

    @app.get("/aviation", response_class=HTMLResponse)
    def aviation_page():
        return webapp.page("aviation.html")

    @app.get("/api/aviation/calls")
    def list_aviation_calls(request: Request, q: str = "", talkgroup: str = "", before_id: int | None = None,
                            limit: int = 100):
        """Calls on the airport and helicopter channels, newest first, with the aircraft each was matched to."""
        def make():
            calls = request.app.state.db.search(q, talkgroup, "", before_id, limit, aviation=True)
            _aircraft_of(calls)
            for call in calls:
                call["second_look"] = second_looks.page_view(call.get("second_look"))
            emergency = request.app.state.aviation
            for call in calls:
                call["emergency"] = bool(emergency and emergency.urgent(call))
            return _Json({
                "enabled": request.app.state.aviation is not None, "adsb": request.app.state.aircraft is not None,
                "adsb_map_url": tar1090_url(config), "calls": calls})

        answers = request.app.state.answers.view()
        return answers.get(("aviation", q, talkgroup, before_id, limit), make).respond(request)

    @app.post("/api/calls/{call_id}/transcript")
    async def correct_transcript(request: Request, call_id: int):
        """Saves Ken's fix of a transcript and learns the replaced words for later calls."""
        db = request.app.state.db
        call = db.get_call(call_id)
        if call is None:
            raise HTTPException(404)
        if call["status"] not in ("done", "skipped", "failed"):
            raise HTTPException(409, "This call is still being transcribed")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Expected JSON")
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise HTTPException(400, "Expected {\"text\": ...}")
        text = re.sub(r"\s+", " ", text).strip()[:4000]
        original = call["transcript"] or ""
        learned = request.app.state.corrections.learn(original, text) if body.get("learn", True) else []
        db.update_call(call_id, transcript=text, corrected_at=int(time.time()), status="done", error=None)
        _after_fix(request.app, call_id, call)
        return {"id": call_id, "transcript": text, "learned": learned}

    @app.post("/api/calls/{call_id}/second-look/undo")
    def undo_second_look(request: Request, call_id: int):
        """Puts back the transcript the overnight second look replaced (the call log's Undo). Works with
        [second_look] off too, so a night's changes can still be undone."""
        db = request.app.state.db
        if db.get_call(call_id) is None:
            raise HTTPException(404)
        result = second_looks.undo(db, call_id)
        if result == "nothing":
            raise HTTPException(409, "Nothing to undo")
        if result == "changed since":
            raise HTTPException(409, "Fixed by hand since the second look; nothing was changed")
        call = db.get_call(call_id)
        _after_fix(request.app, call_id, call)
        answers = request.app.state.answers.view()
        return {"id": call_id, "call": jsonable_encoder(_dress_calls(request.app, [dict(call)], answers)[0])}

    # The second look's controls, for the tray icon and the call log (never for guests on the share link:
    # share.GUEST_API leaves them out, and the public listen port doesn't have them).

    NO_SECOND_LOOK = "The second look needs the self-check on ([self_check] enabled in config.toml)."

    @app.get("/api/second-look")
    def second_look_status(request: Request):
        """On or off and why, what it is doing, and the last pass's counts."""
        look = request.app.state.second_look
        if look is None:
            return {"available": False, "on": False, "state": "unavailable", "can_run": False,
                    "line": "Second look not available: it needs the self-check on"}
        return look.status()

    @app.post("/api/second-look/{action}")
    def second_look_control(request: Request, action: str):
        """on, off (kept in data/second-look.json, over [second_look] enabled), run (a pass now, also
        outside the night hours), pause (until the next night) or resume. Answers with the status, or 409
        and why it can't."""
        if action not in ("on", "off", "run", "pause", "resume"):
            raise HTTPException(404)
        look = request.app.state.second_look
        if look is None:
            raise HTTPException(409, NO_SECOND_LOOK)
        do = {"on": lambda: look.set_on(True), "off": lambda: look.set_on(False), "run": look.run_now,
              "pause": look.pause, "resume": look.resume}[action]
        try:
            return do()
        except second_looks.Refused as e:
            raise HTTPException(409, str(e))

    @app.get("/api/corrections")
    def list_corrections(request: Request):
        return [c.row() for c in request.app.state.corrections.items()]

    @app.post("/api/corrections/forget")
    async def forget_correction(request: Request):
        """Removes a learned correction (the page's Undo)."""
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Expected JSON")
        heard, correct = (body.get("heard"), body.get("correct")) if isinstance(body, dict) else (None, None)
        if not isinstance(heard, str) or not isinstance(correct, str):
            raise HTTPException(400, "Expected {\"heard\": ..., \"correct\": ...}")
        if not request.app.state.corrections.forget(heard, correct):
            raise HTTPException(404)
        return {"forgot": {"heard": heard, "correct": correct}}

    @app.get("/api/calls/{call_id}/audio")
    def call_audio(request: Request, call_id: int):
        call = request.app.state.db.get_call(call_id)
        if call is None:
            raise HTTPException(404)
        if call.get("audio_deleted_at"):
            raise HTTPException(410, "Audio deleted to save space")
        path = (data_path / call["audio_path"]).resolve()
        if not path.is_relative_to(data_path.resolve()) or not path.exists():
            raise HTTPException(404)
        return FileResponse(path)

    @app.get("/api/incidents/{incident_id}/play")
    async def incident_play(request: Request, incident_id: int):
        """Play all: where each call starts in the incident's joined audio (made here if needed)."""
        info = await asyncio.to_thread(incident_audio.build, request.app.state.db, data_path, incident_id)
        if info is None:
            raise HTTPException(404)
        url = f"api/incidents/{incident_id}/audio.mp3?v={info['version']}" if info["file"] else None
        return {"url": url, "seconds": info["seconds"], "calls": info["calls"], "missing": info["missing"]}

    @app.get("/api/incidents/{incident_id}/audio.mp3")
    async def incident_play_audio(request: Request, incident_id: int):
        info = await asyncio.to_thread(incident_audio.build, request.app.state.db, data_path, incident_id)
        if info is None or info["file"] is None:
            raise HTTPException(404)
        return FileResponse(info["file"], media_type="audio/mpeg")

    if config.listen.enabled:
        live.add_routes(app, app, data_path, public=False)

        @app.get("/api/listen/link")
        def listen_link():
            """The secret link for the public listen page (this route is never on the public port)."""
            key = live.read_key(data_path)
            base = config.listen.public_url.rstrip("/")
            # The friends' map link (share.py), once setup-share-link.bat has set a password.
            share_path = f"/g/{share.read_path(data_path)}/app" if share.is_on(data_path) else None
            return {"key": key, "port": config.listen.public_port,
                    "url": f"{base}/listen?key={key}" if base and config.listen.public_port else None,
                    "share_path": share_path,
                    "share_url": f"{base}{share_path}" if base and share_path else None}

        @app.post("/api/listen/new-link")
        def new_listen_link():
            """Makes a new secret, so an old link that got out stops working."""
            live.new_key(data_path)
            return listen_link()

    settings_page.add_routes(app, config)

    @app.get("/map", response_class=HTMLResponse)
    def map_page():
        return webapp.page("map.html")

    # ---- incident history: heat map page and CSV download (history.py)

    @app.get("/history", response_class=HTMLResponse)
    def history_page():
        return webapp.page("history.html")

    def _history_rows(request: Request, since: int | None, until: int | None, hidden: bool,
                      types: str | None = None, nature: str | None = None,
                      outcome: str | None = None) -> list[dict]:
        keeper = request.app.state.history
        if keeper:
            try:
                keeper.sync_if_stale()
            except Exception:
                log.exception("Incident history: could not save")
        rows = request.app.state.db.history(since, until, hidden)
        if types:
            wanted = set(types.split(","))
            rows = [r for r in rows if r["type"] in wanted]
        if nature:
            rows = [r for r in rows if (r["nature"] or "") == nature]
        if outcome:
            rows = [r for r in rows if (r.get("outcome") or "unknown") == outcome]
        return rows

    @app.get("/api/history")
    def incident_history(request: Request, since: int | None = None, until: int | None = None,
                         hidden: bool = False):
        rows = _history_rows(request, since, until, hidden)
        oldest = rows[0]["first_time"] if rows else None
        return {
            "types": HISTORY_TYPES,
            "oldest": oldest,
            "outcomes": OUTCOMES,
            # Short rows: years of incidents still load quickly.
            "fields": ["id", "time", "end", "lat", "lon", "type", "nature", "label", "services", "calls", "hidden",
                       "incident_id", "dismissed", "outcome"],
            "rows": [[r["first_call_id"], r["first_time"], r["last_time"], round(r["lat"], 5), round(r["lon"], 5),
                      r["type"], r["nature"], r["label"], r["services"] or "", r["calls"], r["hidden"],
                      r["incident_id"], r.get("dismissed"), r.get("outcome")] for r in rows],
        }

    @app.get("/api/history.csv")
    def incident_history_csv(request: Request, since: int | None = None, until: int | None = None,
                             hidden: bool = False, types: str | None = None, nature: str | None = None,
                             outcome: str | None = None):
        rows = _history_rows(request, since, until, hidden, types, nature, outcome)
        name = f"incident-history-{datetime.now():%Y-%m-%d}.csv"
        return Response(history_csv(rows), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/history/{first_call_id}")
    def incident_history_entry(request: Request, first_call_id: int):
        entry = request.app.state.db.history_entry(first_call_id)
        if entry is None:
            raise HTTPException(404)
        return entry

    def _map_worker(request: Request) -> MapWorker:
        if request.app.state.map_worker is None:
            raise HTTPException(404, "The incident map is turned off in config.toml ([map] enabled)")
        return request.app.state.map_worker

    @app.get("/checker", response_class=HTMLResponse)
    def checker_page():
        return webapp.page("checker.html")

    @app.get("/api/checker")
    def checker_calls(request: Request):
        """The calls Ken types out for the Whisper check. Whisper's text is only sent once he has saved
        his own, so it can't steer what he hears."""
        out = []
        for row in request.app.state.db.checks():
            done = row["typed_at"] is not None
            out.append({"id": row["id"], "call_time": row["call_time"], "duration_s": row["duration_s"],
                        "talkgroup": row["talkgroup_label"] or row["talkgroup"],
                        "audio": not row["audio_deleted_at"], "done": done, "skipped": bool(row["skipped"]),
                        "typed": row["typed"], "whisper": row["transcript"] if done else None})
        return out

    @app.post("/api/checker/pick")
    async def checker_pick(request: Request):
        """Adds calls from the last two weeks to the checker (30 unless the body says otherwise)."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        count = body.get("count", 30) if isinstance(body, dict) else 30
        if not isinstance(count, int) or not 1 <= count <= 200:
            raise HTTPException(400, "count must be 1-200")
        now = int(time.time())
        return {"added": request.app.state.db.pick_checks(count, now - 14 * 86400, now)}

    @app.post("/api/checker/{call_id}")
    async def checker_save(request: Request, call_id: int):
        """Saves what Ken heard on a checker call, or {"skip": true} when he couldn't make it out."""
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Expected JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected {\"text\": ...} or {\"skip\": true}")
        skipped = body.get("skip") is True
        text = body.get("text")
        if not skipped and not isinstance(text, str):
            raise HTTPException(400, "Expected {\"text\": ...} or {\"skip\": true}")
        typed = None if skipped else re.sub(r"\s+", " ", text).strip()[:4000]
        db = request.app.state.db
        if not db.save_check(call_id, typed, skipped, int(time.time())):
            raise HTTPException(404, "Not a checker call")
        call = db.get_call(call_id)
        return {"id": call_id, "typed": typed, "skipped": skipped, "whisper": call["transcript"]}

    @app.get("/units", response_class=HTMLResponse)
    def units_page():
        return webapp.page("units.html")

    @app.get("/api/units")
    def list_units(request: Request, hours: float = 12):
        return request.app.state.units.board(hours)

    @app.post("/api/units/rebuild")
    def rebuild_units(request: Request, hours: float = 12):
        return {"calls": request.app.state.units.rebuild(hours)}

    @app.get("/api/aircraft")
    def list_aircraft(request: Request):
        aircraft = request.app.state.aircraft
        if aircraft is None:
            return {"enabled": False, "aircraft": []}
        return {"enabled": True, "aircraft": aircraft.aircraft(), "error": aircraft.error,
                "updated": aircraft.updated}

    @app.post("/api/aircraft/{hex_id}/kind")
    async def set_aircraft_kind(request: Request, hex_id: str):
        """Mark a helicopter medevac, police or other by hand; "auto" goes back to learning."""
        aircraft = request.app.state.aircraft
        if aircraft is None:
            raise HTTPException(404, "[aircraft] is off")
        body = await request.json()
        kind = body.get("kind") if isinstance(body, dict) else None
        if kind not in (*KINDS, "auto"):
            raise HTTPException(400, "send {\"kind\": \"medevac\" | \"police\" | \"other\" | \"auto\"}")
        return aircraft.set_kind(hex_id, None if kind == "auto" else kind)

    def _traffic(request: Request) -> Traffic511:
        if request.app.state.traffic is None:
            raise HTTPException(404, "PennDOT traffic is turned off in config.toml ([traffic] enabled)")
        return request.app.state.traffic

    @app.get("/api/traffic")
    def list_traffic(request: Request, include_cameras: bool = True):
        traffic = request.app.state.traffic
        if traffic is None:
            return {"enabled": False, "events": [], "cameras": []}
        cameras = traffic.cameras() if include_cameras else []
        if request.scope.get("sdrtrunk.guest"):
            # Never pass account-backed events, provider metadata or error details to shared maps.
            return {"enabled": True, "events": traffic.public_events(), "cameras": cameras,
                    "match_miles": config.traffic.match_miles, "error": None, "updated": None}
        return {"enabled": True, "events": traffic.events(), "cameras": cameras,
                "match_miles": config.traffic.match_miles, "error": traffic.error, "updated": traffic.updated,
                **traffic.additional()}

    @app.get("/api/traffic/cameras")
    def camera_directory(request: Request):
        # The camera grid only needs the public directory, never the statewide feed metadata.
        traffic = request.app.state.traffic
        enabled = traffic is not None and config.traffic.cameras
        return {"enabled": enabled, "cameras": traffic.cameras() if enabled else []}

    @app.get("/api/traffic/cameras/{image_id}/image")
    def camera_image(request: Request, image_id: int):
        traffic = _traffic(request)
        if not traffic.known_image(image_id):
            raise HTTPException(404)
        try:
            content, kind = traffic.image(image_id)
        except Exception as e:
            raise HTTPException(502, f"511PA: {e}")
        return Response(content, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.get("/api/incidents")
    def list_incidents(request: Request, since: int | None = None, until: int | None = None,
                       hidden: bool = False, limit: int = 300):
        _map_worker(request)
        db = request.app.state.db
        answers = request.app.state.answers.view()

        def make(incidents):
            codebook = request.app.state.codebook
            ids = [incident["id"] for incident in incidents]
            calls = db.incident_calls(ids)
            # Tone-outs just before the first call (pages carry no address, so this is by time only).
            pages = db.pages_around([incident["first_time"] for incident in incidents], 600, 60, limit=10)
            for incident in incidents:
                incident["calls"] = calls.get(incident["id"], [])
                for call in incident["calls"]:
                    call["codes"] = answers.codes(codebook, call)
                    call["highlights"] = answers.highlights(call["transcript"])
                # What the map colors and filters by: MVA first, since crashes go to every agency.
                incident["type"] = "mva" if incident["nature"] == "MVA" else incident["category"] or "other"
                # Police, fire and EMS working it, from the talkgroups and words of its calls.
                incident["services"] = services_of(incident["calls"])
                incident["pages"] = pages.get(incident["first_time"], [])
            # Medevac (and police) helicopters that came down near it, from the ADS-B receiver.
            helicopters = incident_helicopters(db, ids, config.aircraft.learn_landings)
            for incident in incidents:
                incident["helicopters"] = helicopters.get(incident["id"], [])
            if request.app.state.summarizer:
                summaries = db.summaries("incident", ids)
                # What changed along the way ("Second alarm called"), written with each later summary.
                updates = db.incident_updates(ids)
                for incident in incidents:
                    attach_updates(updates, incident)
                    calls = sorted({c["id"]: c for c in incident["calls"] if c["transcript"]}.values(),
                                   key=lambda c: (c["call_time"], c["id"]))
                    attach_summary(summaries, incident, incident_basis(calls))
            return _Json(incidents)

        def which():
            # The "last hour" map asks with a start that moves every second; while nothing changed, the same
            # incidents mean the same answer, so only this one query runs.
            incidents = db.incident_rows(since, until, hidden, limit)
            return answers.get(("incidents", tuple(i["id"] for i in incidents)), lambda: make(incidents))

        return answers.get(("incidents-asked", since, until, hidden, limit), which).respond(request)

    @app.delete("/api/incidents/{incident_id}")
    def hide_incident(request: Request, incident_id: int):
        _map_worker(request)
        if not request.app.state.db.update_incident(incident_id, hidden=1):
            raise HTTPException(404)
        return {"hidden": incident_id}

    @app.post("/api/incidents/{incident_id}/restore")
    def restore_incident(request: Request, incident_id: int):
        _map_worker(request)
        if not request.app.state.db.update_incident(incident_id, hidden=0):
            raise HTTPException(404)
        return {"restored": incident_id}

    # Fixing which incident a call is in, from the map. Remembered when the map is rebuilt.

    def _edit(action, *args):
        try:
            return {"incidents": action(*args)}
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]) if e.args else "not found")

    @app.post("/api/calls/{call_id}/move")
    async def move_call(request: Request, call_id: int):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("incident_id"), int):
            raise HTTPException(400, "send {\"incident_id\": <id>}")
        return _edit(_map_worker(request).move_call, call_id, body["incident_id"])

    @app.post("/api/calls/{call_id}/split")
    def split_call(request: Request, call_id: int):
        return _edit(_map_worker(request).split_call, call_id)

    @app.delete("/api/calls/{call_id}/place")
    def remove_call_from_map(request: Request, call_id: int):
        return _edit(_map_worker(request).remove_call, call_id)

    @app.post("/api/incidents/{incident_id}/merge")
    async def merge_incident(request: Request, incident_id: int):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("into"), int):
            raise HTTPException(400, "send {\"into\": <incident id>}")
        return _edit(_map_worker(request).merge, incident_id, body["into"])

    # "Needs an address": dispatches the map couldn't place, placed by hand. Not on the friends' link
    # (share.py GUEST_API), so only Ken can see and change them.

    @app.get("/api/map/needs-address")
    def needs_address(request: Request, hours: float = 24):
        worker = _map_worker(request)
        since = int(time.time() - max(1.0, min(hours, 24 * 30)) * 3600)
        keep = ("id", "call_time", "talkgroup", "talkgroup_label", "talkgroup_group", "transcript", "duration_s",
                "audio_deleted_at", "map_status", "heard_place", "tones")
        return [{k: c.get(k) for k in keep} for c in worker.needs_address(since)]

    @app.get("/api/places/suggest")
    def suggest_places(request: Request, q: str = ""):
        return _map_worker(request).gazetteer.suggest(q[:120])

    @app.post("/api/calls/{call_id}/address")
    async def assign_address(request: Request, call_id: int):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("address"), str):
            raise HTTPException(400, "send {\"address\": \"123 Main St, Easton\"}")
        lat, lon = body.get("lat"), body.get("lon")
        point = (float(lat), float(lon)) if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) else (None, None)
        try:
            incident_id = _map_worker(request).assign_address(call_id, body["address"], *point)
        except KeyError:
            raise HTTPException(404, "no such call")
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"incident": incident_id}

    @app.post("/api/calls/{call_id}/not-incident")
    def not_an_incident(request: Request, call_id: int):
        try:
            _map_worker(request).not_an_incident(call_id)
        except KeyError:
            raise HTTPException(404, "no such call")
        return {"removed": call_id}

    @app.post("/api/map/rebuild")
    def rebuild_map(request: Request):
        """Places the calls of the last [map] rebuild_days again, e.g. after places.csv or places-geo.json
        changed. {"rebuild": "started"}, or "running" when one is still going with the same street list."""
        if not _is_loopback(request.client.host if request.client else None):
            raise HTTPException(403, "Only from this computer")
        worker = _map_worker(request)
        worker.gazetteer.reload_if_changed()
        state = worker.rebuild()
        return {"rebuild": state, "queued": worker.queue_size()}

    @app.get("/api/progress")
    def progress_now(request: Request):
        """Catch-up jobs still running, e.g. {"jobs": [{"title": "Placing calls on the map", "done": 4210,
        "total": 9800, "percent": 42, "eta": "about 6 min left", ...}]}. With job=map, that one job even
        when finished (fetch-places.bat waits on it)."""
        progress = getattr(request.app.state, "progress", None)
        job = request.query_params.get("job")
        if job:
            return {"job": progress.get(job) if progress else None}
        jobs = progress.jobs() if progress else []
        summarizer = request.app.state.summarizer
        for j in jobs:
            if j["key"] == "summaries" and summarizer and summarizer.reachable is False:
                j["waiting"] = summarizer.last_error
        return {"jobs": jobs}

    @app.get("/api/map/status")
    def map_status(request: Request):
        worker = request.app.state.map_worker
        if worker is None:
            return {"enabled": False}
        gazetteer = worker.gazetteer
        return {
            "enabled": True,
            "streets": len(gazetteer.streets),
            "towns": len(gazetteer.town_names),
            "has_shapes": gazetteer.has_shapes,
            "online_lookup": worker.geocoder is not None,
            "queue": worker.queue_size(),
            "area": config.map.area,
            "tiles_url": config.map.tiles_url,
        }

    @app.get("/api/map/mileposts")
    def map_mileposts(request: Request):
        """Every highway mile marker the map knows, for the map's mile marker layer."""
        worker = request.app.state.map_worker
        mileposts = worker.gazetteer.mileposts if worker else None
        return {"markers": mileposts.markers() if mileposts else []}

    # 12-hour summaries (recaps.py).

    def _recaps(request: Request) -> RecapMaker:
        if request.app.state.recaps is None:
            raise HTTPException(404, "12-hour summaries are off ([recaps] enabled, and [map] must be on)")
        return request.app.state.recaps

    @app.get("/api/recaps")
    def list_recaps(request: Request, limit: int = 30, before: int | None = None):
        _recaps(request)
        return _json_unless_unchanged(request, [recap_to_api(r) for r in request.app.state.db.recaps(limit, before)])

    @app.get("/api/recaps/{recap_id}")
    def get_recap(request: Request, recap_id: int):
        _recaps(request)
        row = request.app.state.db.get_recap(recap_id)
        if row is None:
            raise HTTPException(404)
        return recap_to_api(row)

    @app.post("/api/recaps")
    async def make_recap(request: Request):
        """Makes one now, for the last `hours` (12 when not given). No phone alert."""
        maker = _recaps(request)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        hours = body.get("hours", config.recaps.hours) if isinstance(body, dict) else config.recaps.hours
        if not isinstance(hours, (int, float)) or not 1 <= hours <= 24 * 31:
            raise HTTPException(400, "send {\"hours\": 1 to 744}")
        now = time.time()
        return await asyncio.to_thread(maker.make, now - hours * 3600, now)

    if config.alerts.enabled:
        # The two addresses the ntfy phone app asks, at this PC's address plus the topic name.
        topic = config.alerts.topic
        hosts_seen = set()

        def _alerter(request: Request) -> Alerter:
            alerter = request.app.state.alerter
            host = request.headers.get("host")
            # Through `tailscale serve` the host may read localhost; only a real name tells anything.
            if host and host.split(":")[0] in ("localhost", "127.0.0.1", "testserver"):
                host = None
            if config.alerts.base_url and host and host not in config.alerts.base_url and host not in hosts_seen:
                hosts_seen.add(host)
                log.warning("Phone alerts: the phone used %s but [alerts] base_url is %s; iPhone wake-ups "
                            "need them to match", request.headers["host"], config.alerts.base_url)
            return alerter

        @app.get(f"/{topic}/auth")
        def ntfy_auth(request: Request):
            _alerter(request)
            return {"success": True}

        @app.get(f"/{topic}/json")
        def ntfy_poll(request: Request, since: str | None = None, id: str | None = None):
            lines = [json.dumps(m) for m in _alerter(request).messages(since, id)]
            return PlainTextResponse("".join(line + "\n" for line in lines), media_type="application/x-ndjson")

        @app.post("/api/alerts/test")
        def test_alert(request: Request):
            """Sends a test alert to the phone. From this computer only."""
            if not _is_loopback(request.client.host if request.client else None):
                raise HTTPException(403, "Only from this computer")
            return request.app.state.alerter.send(
                "test", "Test alert", "Phone alerts from the SDRTrunk transcriber are working.",
                tags=["white_check_mark"], click=f"{config.alerts.base_url.rstrip('/')}/map"
                if config.alerts.base_url else None)

    @app.get("/api/status")
    def status(request: Request):
        worker = request.app.state.worker
        return {
            "backend": config.transcription.backend,
            "backend_ready": worker.ready.is_set(),
            "queue": worker.queue_size(),
            # Counting every call in the log is the costly part, and only a write changes it.
            "calls": request.app.state.answers.view().get(("status_counts",), request.app.state.db.status_counts),
            "summaries": _summary_status(request.app.state.summarizer),
        }

    def _summary_status(summarizer):
        if summarizer is None:
            return {"enabled": False}
        return {"enabled": True, "model": config.summaries.model, "reachable": summarizer.reachable,
                "queue": summarizer.queue_size(), "error": summarizer.last_error}

    return app
