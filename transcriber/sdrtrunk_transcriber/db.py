"""SQLite call log with full-text search over transcripts."""

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    call_time INTEGER NOT NULL,          -- unix seconds, from SDRTrunk
    received_at INTEGER NOT NULL,        -- unix seconds, when the upload arrived
    system_id TEXT,
    system_label TEXT,
    talkgroup TEXT,
    talkgroup_label TEXT,
    talkgroup_group TEXT,
    source TEXT,                         -- radio ID
    talker_alias TEXT,
    frequency INTEGER,
    patches TEXT,
    audio_path TEXT NOT NULL,            -- relative to the data directory
    duration_s REAL,
    transcript TEXT,                     -- with spoken codes rewritten ("ten four" -> "10-4")
    transcript_raw TEXT,                 -- exactly what Whisper returned
    confidence REAL,                     -- mean Whisper avg_logprob, closer to 0 is better
    status TEXT NOT NULL DEFAULT 'queued',  -- queued, processing, done, skipped, failed
    error TEXT,
    backend TEXT,
    model TEXT,
    transcribe_ms INTEGER
);
CREATE INDEX IF NOT EXISTS calls_time ON calls(call_time);
CREATE INDEX IF NOT EXISTS calls_talkgroup ON calls(talkgroup);
CREATE INDEX IF NOT EXISTS calls_source ON calls(source);
CREATE INDEX IF NOT EXISTS calls_status ON calls(status);

CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY,
    page_time REAL NOT NULL,             -- unix seconds, from SDRTrunk
    received_at INTEGER NOT NULL,
    tone_a REAL NOT NULL,                -- Hz
    tone_b REAL,                         -- Hz, NULL for a single long tone
    tone_a_seconds REAL,
    label TEXT,                          -- station or group from SDRTrunk's paging_tones.csv, NULL if not listed
    system_label TEXT,
    site TEXT,
    channel TEXT,
    frequency INTEGER
);
CREATE INDEX IF NOT EXISTS pages_time ON pages(page_time);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    first_time INTEGER NOT NULL,         -- unix seconds of the first and latest call placed here
    last_time INTEGER NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    label TEXT,                          -- "1234 Northampton St, Easton"
    category TEXT,                       -- fire, ems, police or NULL
    nature TEXT,                         -- "Structure fire", from words in the calls
    hidden INTEGER NOT NULL DEFAULT 0,   -- removed from the map by the user
    channel TEXT,                        -- the channel it was moved to, "Tac 2"
    channel_time INTEGER,                -- when that was heard
    dismissed TEXT                       -- "Accidental dial" or "No emergency": taken off the map by itself
);
CREATE INDEX IF NOT EXISTS incidents_time ON incidents(last_time);

-- The lasting record of incidents (history.py): copied from incidents as they change, and never
-- cleared when the map is rebuilt, so the heat map and the CSV cover all history. Keyed by the
-- incident's first call, which stays the same when the map is rebuilt.
CREATE TABLE IF NOT EXISTS incident_history (
    first_call_id INTEGER PRIMARY KEY,
    incident_id INTEGER,                 -- the incident on the map now, NULL once it is gone from there
    first_time INTEGER NOT NULL,
    last_time INTEGER NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    label TEXT,
    type TEXT NOT NULL,                  -- fire, ems, police, mva or other, as the map colors it
    category TEXT,
    nature TEXT,
    services TEXT,                       -- "police,fire,ems"
    calls INTEGER NOT NULL,
    call_ids TEXT,                       -- "12,15,19"
    hidden INTEGER NOT NULL DEFAULT 0,   -- removed from the map, by hand or as nothing (dismissed)
    dismissed TEXT,                      -- "Accidental dial" or "No emergency"
    outcome TEXT,                        -- how it ended (summaries.OUTCOMES), kept through map rebuilds
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS incident_history_time ON incident_history(first_time);
-- The rows of incidents that changed (HistoryKeeper.sync looks only at those).
CREATE INDEX IF NOT EXISTS incident_history_incident ON incident_history(incident_id);

CREATE TABLE IF NOT EXISTS call_places (
    id INTEGER PRIMARY KEY,
    call_id INTEGER NOT NULL,
    incident_id INTEGER,
    kind TEXT NOT NULL,                  -- address, intersection, landmark
    heard TEXT,                          -- the transcript words it came from
    label TEXT,
    lat REAL,
    lon REAL,
    precision TEXT                       -- address, intersection, landmark, street (approximate)
);
CREATE INDEX IF NOT EXISTS call_places_call ON call_places(call_id);
CREATE INDEX IF NOT EXISTS call_places_incident ON call_places(incident_id);

-- Calls the user moved by hand on the map. Kept when the map is rebuilt, so their fixes stay.
CREATE TABLE IF NOT EXISTS map_edits (
    call_id INTEGER PRIMARY KEY,
    anchor_call_id INTEGER,              -- goes with this call (the group's first); itself: starts its own; NULL: off the map
    lat REAL,                            -- where the group was, for calls that name no place
    lon REAL,
    label TEXT,
    edited_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,                 -- random, as the ntfy phone app expects
    time INTEGER NOT NULL,               -- unix seconds, when it was sent
    kind TEXT NOT NULL,                  -- incident, page or test
    title TEXT,
    message TEXT,
    tags TEXT,                           -- comma separated ntfy tags (emoji names)
    priority INTEGER,
    click TEXT,                          -- link opened by tapping the alert
    incident_id INTEGER,
    call_id INTEGER,
    page_id INTEGER,
    page_label TEXT                      -- the tone-out's station, or the watch zone's name
);
CREATE INDEX IF NOT EXISTS alerts_time ON alerts(time);

CREATE TABLE IF NOT EXISTS summaries (
    kind TEXT NOT NULL,                  -- incident or call
    ref_id INTEGER NOT NULL,             -- the incident or call id
    basis TEXT NOT NULL,                 -- fingerprint of the calls it was made from; changes mean redo
    summary TEXT,
    tags TEXT,                           -- comma separated, from summaries.TAGS
    status TEXT,                         -- incidents: active, under control, cleared, canceled, unknown
    model TEXT,
    made_at INTEGER NOT NULL,
    ms INTEGER,                          -- how long the model took
    last_call_id INTEGER,                -- incidents: newest call it read, so later calls count as new
    outcome TEXT,                        -- incidents: how it ended, from summaries.OUTCOMES
    PRIMARY KEY (kind, ref_id)
);

-- Short notes the model writes when an incident changes ("Second alarm called", "Patient transported").
CREATE TABLE IF NOT EXISTS incident_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL,
    time INTEGER NOT NULL,               -- the newest call it is about
    note TEXT NOT NULL,
    status TEXT,
    made_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS incident_updates_incident ON incident_updates(incident_id);

CREATE TABLE IF NOT EXISTS signal_hours (
    hour_start INTEGER NOT NULL,         -- unix seconds, start of the hour SDRTrunk counted
    tuner TEXT NOT NULL,                 -- dongle, like "R820T 00000011"
    status TEXT,                         -- Enabled, Error, Disabled, Removed
    channel TEXT NOT NULL,               -- '' for a dongle with no channels that hour
    decoder TEXT,
    frequency INTEGER,
    minutes INTEGER,                     -- how much of the hour the channel ran
    messages_good INTEGER,
    messages_bad INTEGER,
    good_percent REAL,                   -- NULL with too few messages to judge
    sync_lost_s REAL,                    -- control channels only
    signal_db REAL,                      -- median channel power with a signal present
    noise_db REAL,                       -- median channel power with only noise (analog channels)
    ppm REAL,                            -- dongle frequency correction at the end of the hour
    ppm_change REAL,
    channel_error_hz INTEGER,
    usb_errors INTEGER,
    PRIMARY KEY (hour_start, tuner, channel)
);

CREATE TABLE IF NOT EXISTS signal_problems (
    tuner TEXT NOT NULL,
    channel TEXT NOT NULL,
    problem TEXT NOT NULL,               -- decode, sync, signal, noise, drift, usb, error, missing
    since INTEGER NOT NULL,              -- hour_start of the report that found it
    PRIMARY KEY (tuner, channel, problem)
);

CREATE TABLE IF NOT EXISTS geocode_cache (
    query TEXT PRIMARY KEY,
    lat REAL,                            -- NULL when nothing was found
    lon REAL,
    kind TEXT,
    display TEXT,
    fetched_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS helicopters (
    hex TEXT PRIMARY KEY,                -- ICAO hex code from ADS-B, the same for the aircraft's whole life
    reg TEXT,
    flight TEXT,
    operator TEXT,
    type TEXT,
    kind TEXT,                           -- medevac, police or other, picked by hand on the map; NULL = learned
    hospital_landings INTEGER NOT NULL DEFAULT 0,
    incident_landings INTEGER NOT NULL DEFAULT 0,
    first_seen INTEGER,
    last_seen INTEGER,
    radio_name TEXT,                     -- the medevac call sign a pilot used on the air band, "Life Flight 2"
    radio_calls INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS helicopter_landings (
    id INTEGER PRIMARY KEY,
    hex TEXT NOT NULL,
    landing_time INTEGER NOT NULL,
    name TEXT,                           -- what the aircraft was called then
    place TEXT,                          -- the hospital it set down at, else NULL
    incident_id INTEGER,                 -- the incident it came down near, else NULL
    miles REAL
);
CREATE INDEX IF NOT EXISTS helicopter_landings_incident ON helicopter_landings(incident_id);

-- 12-hour summaries (recaps.py). What they show is copied in, so they outlive a map rebuild.
CREATE TABLE IF NOT EXISTS recaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,                  -- scheduled, or manual (made with the button)
    start INTEGER NOT NULL,              -- unix seconds, the hours it covers
    "end" INTEGER NOT NULL,
    made_at INTEGER NOT NULL,
    text TEXT,                           -- the model's few sentences, "" without Ollama
    model TEXT,
    ms INTEGER,
    problem TEXT,
    counts TEXT,                         -- JSON
    highlights TEXT,                     -- JSON list of incidents
    alerted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS recaps_end ON recaps("end");

-- Whisper checker: calls Ken types out straight from the audio, kept apart from the call log's own
-- transcripts so they score Whisper without being steered by its text.
CREATE TABLE IF NOT EXISTS checks (
    call_id INTEGER PRIMARY KEY,
    picked_at INTEGER NOT NULL,
    typed TEXT,                          -- what Ken heard, NULL until saved
    typed_at INTEGER,
    skipped INTEGER NOT NULL DEFAULT 0   -- couldn't make it out
);

-- Every version a careful retry made, live (the self-check's retry) or at night (second_look.py), so retries
-- can be judged later (E2 A4). One row per version. Older code opening the file never looks at it.
CREATE TABLE IF NOT EXISTS word_review (
    call_id INTEGER PRIMARY KEY,
    raw TEXT NOT NULL,
    words TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS look_rating (
    call_id INTEGER PRIMARY KEY,
    verdict TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS correction_review (
    call_id INTEGER PRIMARY KEY,
    original TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS call_versions (
    id INTEGER PRIMARY KEY,
    call_id INTEGER NOT NULL,
    made_at INTEGER NOT NULL,            -- unix seconds
    pass TEXT NOT NULL,                  -- live or second look
    how TEXT NOT NULL,                   -- first try, careful retry, hints from the calls around, with the call before
    transcript TEXT,                     -- finished text (junk removed, places, codes, fixes), before the address check
    transcript_raw TEXT,                 -- exactly what Whisper returned
    confidence REAL,
    problems TEXT,                       -- what the self-check found, '; '-joined; NULL = looked fine
    kept INTEGER NOT NULL DEFAULT 0      -- 1 = the version the call log kept after this pass
);
CREATE INDEX IF NOT EXISTS call_versions_call ON call_versions(call_id);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS calls_fts USING fts5(
    transcript, talkgroup_label, talker_alias, content='calls', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS calls_ai AFTER INSERT ON calls BEGIN
    INSERT INTO calls_fts(rowid, transcript, talkgroup_label, talker_alias)
    VALUES (new.id, new.transcript, new.talkgroup_label, new.talker_alias);
END;
CREATE TRIGGER IF NOT EXISTS calls_ad AFTER DELETE ON calls BEGIN
    INSERT INTO calls_fts(calls_fts, rowid, transcript, talkgroup_label, talker_alias)
    VALUES ('delete', old.id, old.transcript, old.talkgroup_label, old.talker_alias);
END;
-- Only when the indexed text changes: the map marks every call it looks at (map_status), and a map
-- rebuild resets thousands of them at once, which must not re-index each one's transcript. The WHEN
-- also skips an update that writes the same text again (a fix saved unchanged, a call transcribed again
-- to the same words).
CREATE TRIGGER IF NOT EXISTS calls_au AFTER UPDATE OF transcript, talkgroup_label, talker_alias ON calls
WHEN old.transcript IS NOT new.transcript OR old.talkgroup_label IS NOT new.talkgroup_label
    OR old.talker_alias IS NOT new.talker_alias BEGIN
    INSERT INTO calls_fts(calls_fts, rowid, transcript, talkgroup_label, talker_alias)
    VALUES ('delete', old.id, old.transcript, old.talkgroup_label, old.talker_alias);
    INSERT INTO calls_fts(rowid, transcript, talkgroup_label, talker_alias)
    VALUES (new.id, new.transcript, new.talkgroup_label, new.talker_alias);
END;
"""

# Bumped when a change to the incident map means existing incidents should be rebuilt.
# 2: EMS type, ALS/BLS, ten-codes no longer read as house numbers.
# 3: incidents followed onto Tac channels, calls joined by channel and cross street.
# 4: police, fire and EMS dispatches to the same scene joined.
# 5: who is talking (speakers.py): a unit's own words aren't a dispatch, and join by the unit talking.
# 6: highway mile markers ("337.5 Route 22 East") placed (mileposts.py).
# 7: the map's area grew north to Blue Mountain (Bangor, Pen Argyl, Wind Gap); "not found" lookups made
#    with the old, smaller area are asked again.
# 8: town clues (T22b): a street in several towns gets its town from a cross street, the units sent, a
#    tone-out, the rest of the dispatch or a recent incident; the map notes how.
# A bump is carried out by the map worker when it starts (MapWorker.start), for the last [map] rebuild_days
# only, like any rebuild; older incidents stay as they were placed.
MAP_VERSION = 8

# How hard each save waits for the disk (Database.__init__). NORMAL with WAL: safe against a crash of this
# program; a Windows crash or power cut can lose the last moments of saves, without corrupting the file.
SYNCHRONOUS = "NORMAL"

CALL_FIELDS = (
    "call_time", "received_at", "system_id", "system_label", "talkgroup", "talkgroup_label",
    "talkgroup_group", "source", "talker_alias", "frequency", "patches", "audio_path", "air",
)


PAGE_FIELDS = (
    "page_time", "received_at", "tone_a", "tone_b", "tone_a_seconds", "label", "system_label", "site",
    "channel", "frequency",
)


class Changes:
    """The ids written since a reader last looked (Database.follow), so it can redo only those. Starts
    with "everything", so a reader's first look is a full one."""

    def __init__(self):
        self._lock = threading.Lock()
        self._ids: set[int] = set()
        self._everything = True

    def add(self, ids):
        with self._lock:
            self._ids.update(i for i in ids if i is not None)

    def add_everything(self):
        with self._lock:
            self._everything = True

    def take(self) -> tuple[set[int], bool]:
        """The ids written since the last take, and whether everything may have changed."""
        with self._lock:
            ids, everything = self._ids, self._everything
            self._ids, self._everything = set(), False
        return ids, everything


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        # Readers that redo only what changed (tone names, incident history): kind -> their Changes.
        self._followers: dict[str, list[Changes]] = {}
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # A setting of each connection, not of the file (SYNCHRONOUS). With WAL, NORMAL waits for the disk only
        # at checkpoints instead of at every save.
        self._conn.execute(f"PRAGMA synchronous={SYNCHRONOUS}")
        # A new call log has nothing on the map to rebuild.
        fresh = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'calls'").fetchone() is None
        self._conn.executescript(SCHEMA)
        self._migrate(fresh)
        try:
            had_fts = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'calls_fts'").fetchone() is not None
            update_trigger = self._conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'calls_au'").fetchone()
            if update_trigger and not ("UPDATE OF" in update_trigger[0].upper()
                                       and "WHEN" in update_trigger[0].upper()):
                # Older call logs re-indexed a call on any change, even of its map status, or when the
                # same text was written again (FTS_SCHEMA). CREATE ... IF NOT EXISTS would keep the old one.
                self._conn.execute("DROP TRIGGER calls_au")
            self._conn.executescript(FTS_SCHEMA)
            if not had_fts:
                # Index calls that were logged before the search index existed.
                self._conn.execute("INSERT INTO calls_fts(calls_fts) VALUES ('rebuild')")
            self.has_fts = True
        except sqlite3.OperationalError:
            log.warning("SQLite has no FTS5 support; transcript search falls back to plain matching")
            self.has_fts = False
        self._conn.commit()

    def _migrate(self, fresh: bool = False):
        """Adds columns introduced after a call log was first created."""
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(calls)")}
        if "upload_id" not in columns:
            self._conn.execute("ALTER TABLE calls ADD COLUMN upload_id TEXT")
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS calls_upload_id ON calls(upload_id) "
                           "WHERE upload_id IS NOT NULL")
        if "transcript_raw" not in columns:
            self._conn.execute("ALTER TABLE calls ADD COLUMN transcript_raw TEXT")
        if "corrected_at" not in columns:
            # When the transcript was fixed by hand on the call log page (unix seconds), else NULL.
            self._conn.execute("ALTER TABLE calls ADD COLUMN corrected_at INTEGER")
        if "address_fix" not in columns:
            # What an address fixed by address_fix.py was heard as, else NULL.
            self._conn.execute("ALTER TABLE calls ADD COLUMN address_fix TEXT")
        if "audio_deleted_at" not in columns:
            # When old audio was deleted to save space (unix seconds), else NULL. The call stays logged.
            self._conn.execute("ALTER TABLE calls ADD COLUMN audio_deleted_at INTEGER")
        if "map_status" not in columns:
            # NULL: not looked at yet; none: no place heard; placed; unplaced: heard but not found.
            self._conn.execute("ALTER TABLE calls ADD COLUMN map_status TEXT")
        # Calls the map hasn't looked at, by time (calls_to_map at every start; small once they are placed).
        # Built once on an older call log (a second or two on ~500,000 calls).
        self._conn.execute("CREATE INDEX IF NOT EXISTS calls_unmapped ON calls(status, call_time) "
                           "WHERE map_status IS NULL")
        if "check_status" not in columns:
            # The self-check (selfcheck.py): ok, rechecked (a careful retry fixed it) or unsure, with
            # what looked wrong, and the first try's transcript when the retry replaced it.
            self._conn.execute("ALTER TABLE calls ADD COLUMN check_status TEXT")
            self._conn.execute("ALTER TABLE calls ADD COLUMN check_notes TEXT")
            self._conn.execute("ALTER TABLE calls ADD COLUMN first_transcript TEXT")
        if "second_look" not in columns:
            # The overnight second look (second_look.py), as JSON: when, changed or not, how, picked by whom,
            # and for a change the text it wrote ("after") and the columns Undo puts back ("before").
            self._conn.execute("ALTER TABLE calls ADD COLUMN second_look TEXT")
        if "speaker_kind" not in columns:
            # Who is talking (speakers.py): dispatch, unit or NULL; the name shown; what decided it.
            self._conn.execute("ALTER TABLE calls ADD COLUMN speaker_kind TEXT")
            self._conn.execute("ALTER TABLE calls ADD COLUMN speaker TEXT")
            self._conn.execute("ALTER TABLE calls ADD COLUMN speaker_how TEXT")
        helicopter_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(helicopters)")}
        if "radio_name" not in helicopter_columns:
            self._conn.execute("ALTER TABLE helicopters ADD COLUMN radio_name TEXT")
            self._conn.execute("ALTER TABLE helicopters ADD COLUMN radio_calls INTEGER NOT NULL DEFAULT 0")
        summary_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(summaries)")}
        if "last_call_id" not in summary_columns:
            self._conn.execute("ALTER TABLE summaries ADD COLUMN last_call_id INTEGER")
        if "outcome" not in summary_columns:
            self._conn.execute("ALTER TABLE summaries ADD COLUMN outcome TEXT")
        if "air" not in columns:
            # Aviation channels (aviation.py): aviation or medevac, else NULL for a county call; and the
            # aircraft the call was matched to on ADS-B, as JSON.
            self._conn.execute("ALTER TABLE calls ADD COLUMN air TEXT")
            self._conn.execute("ALTER TABLE calls ADD COLUMN aircraft TEXT")
        self._conn.execute("CREATE INDEX IF NOT EXISTS calls_air ON calls(air)")
        incident_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(incidents)")}
        if "channel" not in incident_columns:
            self._conn.execute("ALTER TABLE incidents ADD COLUMN channel TEXT")
            self._conn.execute("ALTER TABLE incidents ADD COLUMN channel_time INTEGER")
        if "dismissed" not in incident_columns:
            # Accidental dials and no-emergency calls come off the map by themselves (incidents.dismissal).
            self._conn.execute("ALTER TABLE incidents ADD COLUMN dismissed TEXT")
        history_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(incident_history)")}
        if "dismissed" not in history_columns:
            self._conn.execute("ALTER TABLE incident_history ADD COLUMN dismissed TEXT")
        if "outcome" not in history_columns:
            self._conn.execute("ALTER TABLE incident_history ADD COLUMN outcome TEXT")
        # Crashes were called "Vehicle crash" before they became MVA.
        self._conn.execute("UPDATE incidents SET nature = 'MVA' WHERE nature = 'Vehicle crash'")
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version < MAP_VERSION:
            if fresh:
                self._conn.execute(f"PRAGMA user_version = {MAP_VERSION}")
            elif version < 7:
                # Asked again until the map worker rebuilds the map and records the version (clear_map).
                self._conn.execute("DELETE FROM geocode_cache WHERE lat IS NULL")

    def close(self):
        with self._lock:
            self._conn.close()

    def follow(self, kind: str) -> Changes:
        """Starts noting the ids written of one kind, for a reader that redoes only what changed:
        "calls" (a call's row: logged, transcribed, fixed), "incidents" (an incident, which calls are in it,
        or its summary) and "map_calls" (a call's places or map status). Only writes through this object
        are noted; a reader still looks at everything now and then."""
        changes = Changes()
        with self._lock:
            self._followers.setdefault(kind, []).append(changes)
        return changes

    def marker(self) -> tuple[int, int]:
        """Changes when anything in the call log may have changed, so a page's answer can be kept until then
        (server.py): rows written through this program's connection (any module, triggers too) and saves by
        another program (PRAGMA data_version). One tiny query, no table is read."""
        with self._lock:
            return self._conn.total_changes, self._conn.execute("PRAGMA data_version").fetchone()[0]

    def _changed(self, kind: str, ids=None):
        """Called with the lock held, after a write. ids None: anything of this kind may have changed."""
        for changes in self._followers.get(kind, ()):
            if ids is None:
                changes.add_everything()
            else:
                changes.add(ids)

    def _incidents_of(self, call_id: int) -> list[int]:
        """With the lock held: the incidents a call is in now."""
        return [row[0] for row in self._conn.execute(
            "SELECT DISTINCT incident_id FROM call_places WHERE call_id = ? AND incident_id IS NOT NULL",
            (call_id,))]

    def insert_call(self, call: dict) -> int | None:
        """Return None only when another attempt already stored this upload."""
        columns = ", ".join(CALL_FIELDS)
        marks = ", ".join("?" for _ in CALL_FIELDS)
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"INSERT INTO calls ({columns}, upload_id) VALUES ({marks}, ?) "
                "ON CONFLICT(upload_id) WHERE upload_id IS NOT NULL DO NOTHING",
                [call.get(name) for name in CALL_FIELDS] + [call.get("upload_id")],
            )
            if not cur.rowcount:
                return None
            self._conn.commit()
            self._changed("calls", (cur.lastrowid,))
            return cur.lastrowid

    def update_call(self, call_id: int, **values):
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._conn:
            if values.get("corrected_at") and "transcript" in values:
                self._conn.execute("INSERT OR IGNORE INTO correction_review "
                                   "SELECT id, transcript FROM calls WHERE id=? AND transcript IS NOT NULL", (call_id,))
            self._conn.execute(
                f"UPDATE calls SET {assignments} WHERE id = ?", [*values.values(), call_id]
            )
            self._conn.commit()
            self._changed("calls", (call_id,))

    def update_call_if(self, call_id: int, transcript_was: str | None, **values) -> bool:
        """update_call, but only while the call still has this transcript and was not fixed by hand. False
        when it changed meanwhile (the second look and its Undo never overwrite a hand fix)."""
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE calls SET {assignments} WHERE id = ? AND transcript IS ? AND corrected_at IS NULL",
                [*values.values(), call_id, transcript_was])
            self._conn.commit()
            if cur.rowcount == 1:
                self._changed("calls", (call_id,))
        return cur.rowcount == 1

    def add_versions(self, call_id: int, pass_: str, versions: list[dict], when: int | None = None):
        """Keeps the versions a careful retry made (call_versions): each a dict with how, transcript,
        transcript_raw, confidence, problems ('; '-joined or None) and kept."""
        when = int(time.time()) if when is None else int(when)
        rows = [(call_id, when, pass_, v["how"], v.get("transcript"), v.get("transcript_raw"), v.get("confidence"),
                 v.get("problems"), int(bool(v.get("kept")))) for v in versions]
        with self._lock:
            self._conn.executemany(
                "INSERT INTO call_versions (call_id, made_at, pass, how, transcript, transcript_raw, confidence, "
                "problems, kept) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            self._conn.commit()

    def versions(self, call_id: int) -> list[dict]:
        """The kept versions of a call, oldest first."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM call_versions WHERE call_id = ? ORDER BY id",
                                      (call_id,)).fetchall()
        return [dict(row) for row in rows]

    def save_word_review(self, call_id, raw, words):
        payload = json.dumps(words, allow_nan=False)
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO word_review VALUES (?, ?, ?)", (call_id, raw, payload))
            self._conn.execute("DELETE FROM word_review WHERE call_id < ?", (call_id - 2000,))

    def accuracy_rows(self):
        # Keep this request bounded even on a multi-year call log.
        with self._lock:
            return [dict(row) for row in self._conn.execute("""
                SELECT c.id, c.talkgroup, c.talkgroup_label, c.call_time, c.transcript, c.transcript_raw,
                       c.corrected_at, c.second_look, c.confidence, c.check_status, c.audio_deleted_at,
                       w.words, r.verdict, f.original
                FROM calls c LEFT JOIN word_review w ON w.call_id=c.id AND w.raw=c.transcript_raw
                     AND c.id IN (SELECT call_id FROM word_review ORDER BY call_id DESC LIMIT 50)
                LEFT JOIN look_rating r ON r.call_id=c.id
                LEFT JOIN correction_review f ON f.call_id=c.id
                WHERE c.status='done' ORDER BY c.id DESC LIMIT 1500""")]

    def rate_second_look(self, call_id, verdict):
        with self._lock, self._conn:
            row = self._conn.execute("SELECT second_look, corrected_at FROM calls WHERE id=?", (call_id,)).fetchone()
            if not row or row[1] is not None or not json.loads(row[0] or "{}").get("changed"):
                return False
            if verdict == "clear":
                self._conn.execute("DELETE FROM look_rating WHERE call_id=?", (call_id,))
            else:
                self._conn.execute("INSERT OR REPLACE INTO look_rating VALUES (?,?)", (call_id, verdict))
            return True

    def second_look_candidates(self, since: int, until: int, limit: int) -> list[int]:
        """Calls the self-check left unsure, between those times, oldest first, that the second look may take:
        transcribed with words, not fixed by hand, audio kept, not air band, not looked at before."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM calls WHERE call_time >= ? AND call_time <= ? AND status = 'done' "
                "AND check_status = 'unsure' AND second_look IS NULL AND corrected_at IS NULL "
                "AND audio_deleted_at IS NULL AND air IS NULL AND transcript IS NOT NULL AND transcript != '' "
                "ORDER BY call_time, id LIMIT ?", (since, until, limit)).fetchall()
        return [row["id"] for row in rows]

    def calls_around(self, talkgroup: str, call_time: int, before_s: float, after_s: float,
                     call_id: int) -> list[dict]:
        """The transcribed calls on a talkgroup this long before and after a call, oldest first, each with the
        labels of the places found in it, '|'-joined (the second look's hints)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.id, c.call_time, c.transcript, c.talker_alias, "
                "(SELECT group_concat(p.label, '|') FROM call_places p WHERE p.call_id = c.id) AS places "
                "FROM calls c WHERE c.talkgroup = ? AND c.call_time >= ? AND c.call_time <= ? AND c.id != ? "
                "AND c.status = 'done' AND c.transcript IS NOT NULL AND c.transcript != '' "
                "ORDER BY c.call_time, c.id",
                (talkgroup, call_time - before_s, call_time + after_s, call_id)).fetchall()
        return [dict(row) for row in rows]

    def get_call(self, call_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        return dict(row) if row else None

    def audio_to_delete(self, before: int | None = None, keep_unplaced: bool = False) -> list[dict]:
        """Calls whose audio may be deleted, oldest first: transcribed, not on an incident, not alerted.
        With keep_unplaced, calls the map hasn't looked at yet are kept too, as they may join one."""
        where = ["audio_deleted_at IS NULL", "status NOT IN ('queued', 'processing')",
                 "id NOT IN (SELECT call_id FROM call_places WHERE incident_id IS NOT NULL)",
                 "id NOT IN (SELECT call_id FROM alerts WHERE call_id IS NOT NULL)",
                 "id NOT IN (SELECT call_id FROM checks)"]
        params = []
        if keep_unplaced:
            where.append("map_status IS NOT NULL")
        if before is not None:
            where.append("call_time < ?")
            params.append(before)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, call_time, audio_path FROM calls WHERE {' AND '.join(where)} ORDER BY call_time, id",
                params).fetchall()
        return [dict(row) for row in rows]

    def mark_audio_deleted(self, call_ids: list[int], when: int):
        with self._lock:
            self._conn.executemany("UPDATE calls SET audio_deleted_at = ? WHERE id = ?",
                                   [(when, call_id) for call_id in call_ids])
            self._conn.commit()

    # ---- Whisper checker

    def pick_checks(self, count: int, since: int, now: int) -> int:
        """Adds up to count calls to the checker, spread over talkgroups: one random call from each in
        turn. Only finished calls of 3-30 s with words and audio, not aviation or station IDs."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, COALESCE(talkgroup_label, talkgroup, '') AS tg FROM calls "
                "WHERE status = 'done' AND COALESCE(transcript, '') != '' AND duration_s BETWEEN 3 AND 30 "
                "AND audio_deleted_at IS NULL AND air IS NULL AND (error IS NULL OR error != 'station ID') "
                "AND call_time >= ? AND id NOT IN (SELECT call_id FROM checks) ORDER BY RANDOM()",
                (since,)).fetchall()
            by_tg: dict[str, list[int]] = {}
            for row in rows:
                by_tg.setdefault(row["tg"], []).append(row["id"])
            # Busiest talkgroups first, so a short list still covers the main channels.
            queues = sorted(by_tg.values(), key=len, reverse=True)
            picked = []
            while len(picked) < count and any(queues):
                for q in queues:
                    if q and len(picked) < count:
                        picked.append(q.pop())
            self._conn.executemany("INSERT INTO checks (call_id, picked_at) VALUES (?, ?)",
                                   [(call_id, now) for call_id in picked])
            self._conn.commit()
        return len(picked)

    def checks(self) -> list[dict]:
        """Every checker call, oldest picked first, with the call it is for."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT k.typed, k.typed_at, k.skipped, k.picked_at, c.* FROM checks k "
                "JOIN calls c ON c.id = k.call_id ORDER BY k.picked_at, k.call_id").fetchall()
        return [dict(row) for row in rows]

    def save_check(self, call_id: int, typed: str | None, skipped: bool, when: int) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE checks SET typed = ?, skipped = ?, typed_at = ? WHERE call_id = ?",
                                     (typed, int(skipped), when, call_id))
            self._conn.commit()
        return cur.rowcount > 0

    def pending_ids(self) -> list[int]:
        """Calls left unfinished by a previous run, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM calls WHERE status IN ('queued', 'processing') ORDER BY id"
            ).fetchall()
        return [row["id"] for row in rows]

    def search(self, q: str = "", talkgroup: str = "", source: str = "",
               before_id: int | None = None, limit: int = 100, aviation: bool = False) -> list[dict]:
        """The call log, newest first. Aviation channel calls are only in the aviation list (aviation=True),
        except medevac calls, which are in both."""
        # Morse-code station IDs are hidden (worker.STATION_ID).
        where, params = ["(error IS NULL OR error != 'station ID')"], []
        where.append("air IS NOT NULL" if aviation else "(air IS NULL OR air = 'medevac')")

        if q:
            if self.has_fts:
                where.append("id IN (SELECT rowid FROM calls_fts WHERE calls_fts MATCH ?)")
                params.append(_fts_query(q))
            else:
                where.append("(transcript LIKE ? OR talkgroup_label LIKE ? OR talker_alias LIKE ?)")
                params.extend([f"%{q}%"] * 3)
        if talkgroup:
            where.append("(talkgroup = ? OR talkgroup_label LIKE ?)")
            params.extend([talkgroup, f"%{talkgroup}%"])
        if source:
            where.append("(source = ? OR talker_alias LIKE ? OR speaker LIKE ?)")
            params.extend([source, f"%{source}%", source])
        if before_id:
            where.append("id < ?")
            params.append(before_id)

        sql = "SELECT * FROM calls WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))

        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def mark_air(self, names: list[str], emergency_hz: int) -> int:
        """Marks unmarked calls on these talkgroups (numbers or names, lower case) or on 121.5 as aviation."""
        marks = ", ".join("?" for _ in names)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE calls SET air = 'aviation' WHERE air IS NULL AND (LOWER(talkgroup) IN ({marks}) "
                f"OR LOWER(talkgroup_label) IN ({marks}) OR LOWER(talkgroup_group) IN ({marks}) "
                f"OR ABS(COALESCE(frequency, 0) - ?) < 5000)", [*names, *names, *names, emergency_hz])
            self._conn.commit()
            return cur.rowcount

    def insert_page(self, page: dict) -> int:
        columns = ", ".join(PAGE_FIELDS)
        marks = ", ".join("?" for _ in PAGE_FIELDS)
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO pages ({columns}) VALUES ({marks})",
                [page.get(name) for name in PAGE_FIELDS],
            )
            self._conn.commit()
            return cur.lastrowid

    def pages(self, since: float | None = None, until: float | None = None, q: str = "",
              limit: int = 200) -> list[dict]:
        """Tone-out pages, newest first, optionally within [since, until) and matching q."""
        where, params = [], []
        if since is not None:
            where.append("page_time >= ?")
            params.append(since)
        if until is not None:
            where.append("page_time < ?")
            params.append(until)
        if q:
            where.append("(label LIKE ? OR channel LIKE ?)")
            params.extend([f"%{q}%"] * 2)
        sql = "SELECT * FROM pages"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY page_time DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def pages_around(self, times, before: float, after: float, limit: int) -> dict[float, list[dict]]:
        """pages(t - before, t + after, limit=limit) for many times t at once, by t: one query per 500 times
        (it was one per time). Same rows in the same order."""
        found: dict[float, list[dict]] = {}
        wanted = sorted(set(times))
        limit = max(1, min(limit, 1000))
        with self._lock:
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                rows = self._conn.execute(
                    f"WITH w(t) AS (VALUES {', '.join('(?)' for _ in chunk)}) "
                    "SELECT w.t AS _t, p.* FROM w JOIN pages p ON p.page_time >= w.t - ? AND p.page_time < w.t + ? "
                    # pages() reads the time index backwards: newest first, the later one first at the same time.
                    "ORDER BY w.t, p.page_time DESC, p.id DESC", [*chunk, before, after]).fetchall()
                for row in rows:
                    page = dict(row)
                    kept = found.setdefault(page.pop("_t"), [])
                    if len(kept) < limit:
                        kept.append(page)
        return found

    def pages_between(self, since: float, until: float) -> list[dict]:
        """All tone-outs in [since, until), oldest first."""
        with self._lock:
            return [dict(row) for row in self._conn.execute(
                "SELECT * FROM pages WHERE page_time >= ? AND page_time < ? ORDER BY page_time",
                (since, until)).fetchall()]

    def rename_pages(self, page_ids: list[int], old: str, new: str):
        """A learned name that turned out wrong: only the tone-outs that carry it."""
        with self._lock:
            self._conn.executemany("UPDATE pages SET label = ? WHERE id = ? AND label = ?",
                                   [(new, i, old) for i in page_ids])
            self._conn.commit()

    def name_pages(self, page_ids: list[int], label: str):
        with self._lock:
            self._conn.executemany("UPDATE pages SET label = ? WHERE id = ? AND label IS NULL",
                                   [(label, i) for i in page_ids])
            self._conn.commit()

    def transcripts_between(self, start: float, end: float) -> list[dict]:
        """Transcribed calls starting in [start, end), oldest first: what was said around a tone-out."""
        with self._lock:
            return [dict(row) for row in self._conn.execute(
                "SELECT id, call_time, duration_s, talkgroup, talkgroup_label, transcript FROM calls "
                "WHERE call_time >= ? AND call_time < ? AND status = 'done' AND transcript IS NOT NULL "
                "ORDER BY call_time", (start, end)).fetchall()]

    def transcripts_of(self, call_ids) -> list[dict]:
        """transcripts_between's rows for these calls, those that are transcribed."""
        ids = sorted(call_ids)
        found = []
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                found += [dict(row) for row in self._conn.execute(
                    "SELECT id, call_time, duration_s, talkgroup, talkgroup_label, transcript FROM calls "
                    f"WHERE id IN ({', '.join('?' for _ in chunk)}) AND status = 'done' AND transcript IS NOT NULL",
                    chunk).fetchall()]
        return found

    def transcripts_since(self, since: float) -> list[dict]:
        """Transcribed calls from `since` on, for the Settings page's list of codes not in codes.csv."""
        with self._lock:
            return [dict(row) for row in self._conn.execute(
                "SELECT id, call_time, talkgroup, talkgroup_label, transcript, air FROM calls "
                "WHERE call_time >= ? AND status = 'done' AND transcript IS NOT NULL "
                "ORDER BY call_time", (since,)).fetchall()]

    # ---- incident map

    def calls_to_map(self, since: int | None = None, before: int | None = None) -> list[int]:
        """Transcribed calls the map hasn't looked at yet, oldest first; heard from `since` and before `before`
        (unix seconds), if given."""
        where, params = ["status = 'done'", "map_status IS NULL"], []
        if since is not None:
            where.append("call_time >= ?")
            params.append(since)
        if before is not None:
            where.append("call_time < ?")
            params.append(before)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id FROM calls WHERE {' AND '.join(where)} ORDER BY id", params).fetchall()
        return [row["id"] for row in rows]

    def set_map_status(self, call_id: int, status: str | None):
        with self._lock:
            # Not an indexed column, so the search index is left alone (FTS_SCHEMA).
            self._conn.execute("UPDATE calls SET map_status = ? WHERE id = ?", (status, call_id))
            self._conn.commit()
            self._changed("map_calls", (call_id,))

    def add_call_place(self, place: dict) -> int:
        names = ("call_id", "incident_id", "kind", "heard", "label", "lat", "lon", "precision")
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO call_places ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                [place.get(n) for n in names])
            self._conn.commit()
            self._changed("incidents", (place.get("incident_id"),))
            self._changed("map_calls", (place.get("call_id"),))
            return cur.lastrowid

    def nearby_incidents(self, since: int, until: int) -> list[dict]:
        """Incidents (hidden ones too) active in [since, until]."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM incidents WHERE last_time >= ? AND first_time <= ? ORDER BY last_time DESC",
                (since, until)).fetchall()
        return [dict(row) for row in rows]

    def create_incident(self, incident: dict) -> int:
        names = ("first_time", "last_time", "lat", "lon", "label", "category", "nature", "channel", "channel_time")
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO incidents ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                [incident.get(n) for n in names])
            self._conn.commit()
            self._changed("incidents", (cur.lastrowid,))
            return cur.lastrowid

    def update_incident(self, incident_id: int, **values):
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock:
            cur = self._conn.execute(f"UPDATE incidents SET {assignments} WHERE id = ?",
                                     [*values.values(), incident_id])
            self._conn.commit()
            self._changed("incidents", (incident_id,))
            return cur.rowcount

    def incidents(self, since: int | None = None, until: int | None = None, hidden: bool = False,
                  limit: int = 300) -> list[dict]:
        """Incidents newest first, each with its placed calls (two queries, read together)."""
        with self._lock:
            incidents = self._incident_rows(since, until, hidden, limit)
            calls = self._incident_calls([incident["id"] for incident in incidents])
        for incident in incidents:
            incident["calls"] = calls.get(incident["id"], [])
        return incidents

    def incident_rows(self, since: int | None = None, until: int | None = None, hidden: bool = False,
                      limit: int = 300) -> list[dict]:
        """incidents() without their calls: one query."""
        with self._lock:
            return self._incident_rows(since, until, hidden, limit)

    def incident_calls(self, incident_ids) -> dict[int, list[dict]]:
        """incidents()' calls of these incidents, by incident id."""
        with self._lock:
            return self._incident_calls(incident_ids)

    def _incident_rows(self, since, until, hidden, limit) -> list[dict]:
        where, params = [], []
        if since is not None:
            where.append("last_time >= ?")
            params.append(since)
        if until is not None:
            where.append("first_time < ?")
            params.append(until)
        if not hidden:
            where.append("hidden = 0")
        sql = "SELECT * FROM incidents"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY last_time DESC LIMIT ?"
        params.append(max(1, min(limit, 2000)))
        return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def _incident_calls(self, incident_ids) -> dict[int, list[dict]]:
        """With the lock held: each incident's placed calls, oldest first, in one query per 500 incidents (it
        was one per incident). A call placed twice (an address and a cross street) is in it twice, in the
        order it was placed, as before."""
        found: dict[int, list[dict]] = {}
        ids = sorted(set(incident_ids))
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            rows = self._conn.execute(
                "SELECT p.incident_id AS _incident, p.kind, p.heard, p.label, p.lat, p.lon, p.precision, c.id, "
                "c.call_time, c.talkgroup, c.talkgroup_label, c.talkgroup_group, c.talker_alias, c.source, "
                "c.speaker, c.speaker_kind, c.speaker_how, c.transcript, c.duration_s "
                "FROM call_places p JOIN calls c ON c.id = p.call_id "
                f"WHERE p.incident_id IN ({', '.join('?' for _ in chunk)}) "
                "ORDER BY p.incident_id, c.call_time, p.id", chunk).fetchall()
            for row in rows:
                call = dict(row)
                found.setdefault(call.pop("_incident"), []).append(call)
        return found

    def incidents_of_calls(self, call_ids) -> dict[int, int]:
        """incident_of_call for many calls at once: call id -> its incident, for the calls on one."""
        found: dict[int, int] = {}
        ids = sorted(set(call_ids))
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                for row in self._conn.execute(
                        "SELECT call_id, incident_id FROM call_places WHERE incident_id IS NOT NULL "
                        f"AND call_id IN ({', '.join('?' for _ in chunk)}) ORDER BY id", chunk):
                    found.setdefault(row[0], row[1])
        return found

    def get_incident(self, incident_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return dict(row) if row else None

    def incident_calls_brief(self, incident_id: int) -> list[dict]:
        """Transcript, talker alias, speaker, talkgroup and time of each call in an incident, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.id, c.call_time, c.transcript, c.talker_alias, c.speaker, c.speaker_kind, c.speaker_how, "
                "c.talkgroup, c.talkgroup_label, c.talkgroup_group, p.precision, p.lat, p.lon, p.label "
                "FROM call_places p JOIN calls c ON c.id = p.call_id WHERE p.incident_id = ? "
                "ORDER BY c.call_time, c.id", (incident_id,)).fetchall()
        return [dict(row) for row in rows]

    def incident_audio_calls(self, incident_id: int) -> list[dict]:
        """Each call of an incident once, oldest first, with where its audio is (Play all)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT c.id, c.call_time, c.audio_path, c.audio_deleted_at, c.talkgroup, c.talkgroup_label "
                "FROM call_places p JOIN calls c ON c.id = p.call_id WHERE p.incident_id = ? "
                "ORDER BY c.call_time, c.id", (incident_id,)).fetchall()
        return [dict(row) for row in rows]

    def incident_of_call(self, call_id: int) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT incident_id FROM call_places WHERE call_id = ? AND incident_id IS NOT NULL "
                                     "ORDER BY id LIMIT 1", (call_id,)).fetchone()
        return row["incident_id"] if row else None

    def recent_talkgroups(self, since: int) -> list[dict]:
        """Talkgroups heard since then, busiest first, for the listen page's picker."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT talkgroup, MAX(talkgroup_label) AS label, MAX(talkgroup_group) AS grp, COUNT(*) AS calls, "
                "MAX(call_time) AS last_call FROM calls WHERE call_time >= ? GROUP BY talkgroup "
                "ORDER BY calls DESC", (since,)).fetchall()
        return [dict(r) for r in rows]

    def last_call_on(self, talkgroup: str, before: int, call_id: int) -> dict | None:
        """The call on a talkgroup just before this one, with the incident it is in, if any."""
        with self._lock:
            row = self._conn.execute(
                "SELECT c.id, c.call_time, (SELECT p.incident_id FROM call_places p WHERE p.call_id = c.id "
                "AND p.incident_id IS NOT NULL LIMIT 1) AS incident_id FROM calls c "
                "WHERE c.talkgroup = ? AND c.id != ? AND c.call_time <= ? AND c.status = 'done' "
                "ORDER BY c.call_time DESC, c.id DESC LIMIT 1", (talkgroup, call_id, before)).fetchone()
        return dict(row) if row else None

    def move_call_places(self, call_id: int, incident_id: int | None, place: dict | None = None):
        """Puts a call in another incident (None: off the map). Adds place for a call that had none."""
        with self._lock:
            before = self._incidents_of(call_id) if self._followers.get("incidents") else []
            if incident_id is None:
                self._conn.execute("DELETE FROM call_places WHERE call_id = ?", (call_id,))
            else:
                cur = self._conn.execute("UPDATE call_places SET incident_id = ? WHERE call_id = ?",
                                         (incident_id, call_id))
                if cur.rowcount == 0 and place is not None:
                    names = ("call_id", "incident_id", "kind", "heard", "label", "lat", "lon", "precision")
                    values = {**place, "call_id": call_id, "incident_id": incident_id}
                    self._conn.execute(f"INSERT INTO call_places ({', '.join(names)}) VALUES "
                                       f"({', '.join('?' for _ in names)})", [values.get(n) for n in names])
            self._conn.commit()
            self._changed("incidents", [*before, incident_id])
            self._changed("map_calls", (call_id,))

    def delete_incident(self, incident_id: int):
        with self._lock:
            self._conn.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))
            self._conn.commit()
            self._changed("incidents", (incident_id,))

    def map_edit(self, call_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM map_edits WHERE call_id = ?", (call_id,)).fetchone()
        return dict(row) if row else None

    def set_map_edits(self, call_ids: list[int], anchor_call_id: int | None, lat: float | None = None,
                      lon: float | None = None, label: str | None = None):
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO map_edits (call_id, anchor_call_id, lat, lon, label, edited_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(c, anchor_call_id, lat, lon, label, int(time.time())) for c in call_ids])
            self._conn.commit()

    def calls_without_place(self, since: int, until: int | None = None, limit: int = 500) -> list[dict]:
        """Calls the map looked at but could not put on it ("none"/"unplaced"), not fixed by hand, newest
        first, with the place heard in them, if any (for "Needs an address")."""
        where = ["c.status = 'done'", "c.map_status IN ('none', 'unplaced')", "c.call_time >= ?",
                 "c.id NOT IN (SELECT call_id FROM map_edits)"]
        params: list = [since]
        if until is not None:
            where.append("c.call_time <= ?")
            params.append(until)
        params.append(max(1, min(limit, 2000)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.*, (SELECT p.label FROM call_places p WHERE p.call_id = c.id ORDER BY p.id LIMIT 1) "
                f"AS heard_place FROM calls c WHERE {' AND '.join(where)} ORDER BY c.call_time DESC, c.id DESC LIMIT ?",
                params).fetchall()
        return [dict(row) for row in rows]

    def placed_calls_between(self, start: int, end: int) -> list[dict]:
        """Transcribed calls heard in [start, end] that the map already looked at (aviation calls aside), oldest
        first, with the incident each is on and how it joined (MapWorker._hear_log)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.id, c.call_time, c.transcript, c.talker_alias, c.speaker, c.speaker_kind, c.speaker_how, "
                "c.talkgroup_label, (SELECT p.incident_id FROM call_places p WHERE p.call_id = c.id "
                "AND p.incident_id IS NOT NULL ORDER BY p.id LIMIT 1) AS incident_id, "
                "(SELECT p.kind FROM call_places p WHERE p.call_id = c.id ORDER BY p.id LIMIT 1) AS joined_by "
                "FROM calls c INDEXED BY calls_time WHERE c.call_time >= ? AND c.call_time <= ? "
                "AND c.status = 'done' AND c.map_status IS NOT NULL AND c.map_status != 'aviation' "
                "ORDER BY c.call_time, c.id", (start, end)).fetchall()
        return [dict(row) for row in rows]

    def forget_call_places(self, call_id: int):
        """Drops what the map noted for a call, before it is placed again by hand."""
        with self._lock:
            before = self._incidents_of(call_id) if self._followers.get("incidents") else []
            self._conn.execute("DELETE FROM call_places WHERE call_id = ?", (call_id,))
            self._conn.commit()
            self._changed("incidents", before)
            self._changed("map_calls", (call_id,))

    def incident_precisions(self, incident_id: int) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT precision FROM call_places WHERE incident_id = ?",
                                      (incident_id,)).fetchall()
        return [row["precision"] for row in rows]

    def transcriptions_waiting(self) -> bool:
        """Whether Whisper has calls waiting; the map's catch-up rests then (MapWorker)."""
        with self._lock:
            return self._conn.execute("SELECT 1 FROM calls WHERE status = 'queued' LIMIT 1").fetchone() is not None

    def map_outdated(self) -> bool:
        """Whether how calls are placed changed (MAP_VERSION) since the map was last rebuilt."""
        with self._lock:
            return self._conn.execute("PRAGMA user_version").fetchone()[0] < MAP_VERSION

    def clear_map(self, since: int | None = None) -> int | None:
        """Forgets incidents so their calls are placed again (after editing the street list): those still
        going at `since` (unix seconds) or later, and the map status of every call from then on. Older
        incidents and their calls stay as they are. None: every incident. Returns the time it cleared from,
        moved back to the start of an incident that was going at `since`, so none is cut in two."""
        with self._lock:
            if since is None:
                gone, calls = "1", "map_status IS NOT NULL"
            else:
                while True:
                    row = self._conn.execute("SELECT MIN(first_time) FROM incidents WHERE last_time >= ?",
                                             (since,)).fetchone()
                    if row[0] is None or row[0] >= since:
                        break
                    since = row[0]
                gone = f"last_time >= {int(since)}"
                calls = f"call_time >= {int(since)} AND map_status IS NOT NULL"
            gone_ids = f"SELECT id FROM incidents WHERE {gone}"
            # Calls in those incidents are placed again too (they all fall after `since` anyway).
            self._conn.execute("UPDATE calls SET map_status = NULL WHERE map_status IS NOT NULL AND id IN "
                               f"(SELECT call_id FROM call_places WHERE incident_id IN ({gone_ids}))")
            self._conn.execute(f"UPDATE calls SET map_status = NULL WHERE {calls}")
            self._conn.execute(f"DELETE FROM call_places WHERE incident_id IN ({gone_ids})")
            # What the map noted for calls not on an incident ("unplaced"), from then on.
            self._conn.execute("DELETE FROM call_places WHERE id IN (SELECT p.id FROM call_places p "
                               "JOIN calls c ON c.id = p.call_id WHERE c.map_status IS NULL)")
            self._conn.execute(f"DELETE FROM incidents WHERE {gone}")
            # Incident ids are handed out again: summaries and notes of any incident no longer on the map go,
            # and are written afresh.
            self._conn.execute("DELETE FROM summaries WHERE kind = 'incident' AND ref_id NOT IN (SELECT id FROM incidents)")
            self._conn.execute("DELETE FROM incident_updates WHERE incident_id NOT IN (SELECT id FROM incidents)")
            self._conn.execute(f"PRAGMA user_version = {MAP_VERSION}")
            self._conn.commit()
            self._changed("incidents")
            self._changed("map_calls")
        return since

    # ---- incident history (history.py)

    def incident_snapshots(self, incident_ids=None, holding=None) -> list[dict]:
        """Every incident on the map with its call ids, first call first, for copying into the history.
        With incident_ids or holding (call ids): only those incidents, and the ones holding those calls."""
        sql = ("SELECT i.*, GROUP_CONCAT(p.call_id) AS call_ids FROM incidents i "
               "JOIN call_places p ON p.incident_id = i.id")
        with self._lock:
            if incident_ids is None and holding is None:
                rows = self._conn.execute(sql + " GROUP BY i.id").fetchall()
            else:
                wanted = set(incident_ids or ())
                calls = sorted(holding or ())
                for start in range(0, len(calls), 500):
                    chunk = calls[start:start + 500]
                    wanted.update(row[0] for row in self._conn.execute(
                        f"SELECT DISTINCT incident_id FROM call_places WHERE incident_id IS NOT NULL "
                        f"AND call_id IN ({', '.join('?' for _ in chunk)})", chunk))
                wanted.discard(None)
                ids = sorted(wanted)
                rows = []
                for start in range(0, len(ids), 500):
                    chunk = ids[start:start + 500]
                    rows += self._conn.execute(
                        f"{sql} WHERE i.id IN ({', '.join('?' for _ in chunk)}) GROUP BY i.id", chunk).fetchall()
        snapshots = []
        for row in rows:
            snapshot = dict(row)
            snapshot["call_ids"] = sorted({int(c) for c in snapshot["call_ids"].split(",")})
            snapshots.append(snapshot)
        return snapshots

    def calls_for_services(self, call_ids: list[int]) -> list[dict]:
        found = []
        with self._lock:
            for start in range(0, len(call_ids), 500):
                chunk = call_ids[start:start + 500]
                found += [dict(r) for r in self._conn.execute(
                    f"SELECT id, talkgroup_label, talkgroup_group, transcript FROM calls "
                    f"WHERE id IN ({', '.join('?' for _ in chunk)})", chunk).fetchall()]
        return found

    def history_index(self, first_call_ids=None, incident_ids=None) -> dict[int, dict]:
        """History rows by first call: all, or only those of these first calls and these incidents."""
        with self._lock:
            if first_call_ids is None and incident_ids is None:
                rows = self._conn.execute("SELECT * FROM incident_history").fetchall()
            else:
                rows = []
                for column, ids in (("first_call_id", first_call_ids), ("incident_id", incident_ids)):
                    ids = sorted(i for i in (ids or ()) if i is not None)
                    for start in range(0, len(ids), 500):
                        chunk = ids[start:start + 500]
                        rows += self._conn.execute(
                            f"SELECT * FROM incident_history WHERE {column} IN ({', '.join('?' for _ in chunk)})",
                            chunk).fetchall()
        return {row["first_call_id"]: dict(row) for row in rows}

    HISTORY_FIELDS = ("first_call_id", "incident_id", "first_time", "last_time", "lat", "lon", "label", "type",
                      "category", "nature", "services", "calls", "call_ids", "hidden", "dismissed", "outcome",
                      "updated_at")

    def save_history(self, rows: list[dict], gone: list[int], detached: list[int]):
        """Writes changed history rows, deletes ones now part of another incident (or removed by hand),
        and marks ones whose incident left the map."""
        with self._lock:
            self._conn.executemany(
                f"INSERT OR REPLACE INTO incident_history ({', '.join(self.HISTORY_FIELDS)}) "
                f"VALUES ({', '.join('?' for _ in self.HISTORY_FIELDS)})",
                [[row.get(n) for n in self.HISTORY_FIELDS] for row in rows])
            self._conn.executemany("DELETE FROM incident_history WHERE first_call_id = ?", [(i,) for i in gone])
            self._conn.executemany("UPDATE incident_history SET incident_id = NULL WHERE first_call_id = ?",
                                   [(i,) for i in detached])
            self._conn.commit()

    def map_statuses(self, call_ids: list[int]) -> dict[int, str | None]:
        found = {}
        with self._lock:
            for start in range(0, len(call_ids), 500):
                chunk = call_ids[start:start + 500]
                found.update({r["id"]: r["map_status"] for r in self._conn.execute(
                    f"SELECT id, map_status FROM calls WHERE id IN ({', '.join('?' for _ in chunk)})",
                    chunk).fetchall()})
        return found

    def history(self, since: int | None = None, until: int | None = None, hidden: bool = False) -> list[dict]:
        """History rows oldest first."""
        where, params = [], []
        if since is not None:
            where.append("first_time >= ?")
            params.append(since)
        if until is not None:
            where.append("first_time < ?")
            params.append(until)
        if not hidden:
            where.append("hidden = 0")
        sql = "SELECT * FROM incident_history"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY first_time, first_call_id", params).fetchall()
        return [dict(row) for row in rows]

    def history_entry(self, first_call_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM incident_history WHERE first_call_id = ?",
                                     (first_call_id,)).fetchone()
            if row is None:
                return None
            entry = dict(row)
            ids = [int(c) for c in (entry["call_ids"] or "").split(",") if c][:200]
            calls = self._conn.execute(
                f"SELECT id, call_time, talkgroup_label, transcript, speaker FROM calls "
                f"WHERE id IN ({', '.join('?' for _ in ids)}) ORDER BY call_time, id", ids).fetchall() if ids else []
            entry["call_list"] = [dict(c) for c in calls]
        return entry

    def geocode_cached(self, query: str) -> dict | None:
        """The saved answer: a dict, {} for "not found", None when never asked."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM geocode_cache WHERE query = ?", (query,)).fetchone()
        if row is None:
            return None
        if row["lat"] is None:
            return {}
        return {"lat": row["lat"], "lon": row["lon"], "kind": row["kind"], "display": row["display"]}

    def geocode_store(self, query: str, result: dict):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO geocode_cache (query, lat, lon, kind, display, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (query, result.get("lat"), result.get("lon"), result.get("kind"), result.get("display"),
                 int(time.time())))
            self._conn.commit()

    # ---- summaries

    SUMMARY_FIELDS = ("kind", "ref_id", "basis", "summary", "tags", "status", "model", "made_at", "ms",
                      "last_call_id", "outcome")

    def store_summary(self, summary: dict):
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO summaries ({', '.join(self.SUMMARY_FIELDS)}) "
                f"VALUES ({', '.join('?' for _ in self.SUMMARY_FIELDS)})",
                [summary.get(n) for n in self.SUMMARY_FIELDS])
            self._conn.commit()
            if summary.get("kind") == "incident":
                self._changed("incidents", (summary.get("ref_id"),))

    def get_summary(self, kind: str, ref_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM summaries WHERE kind = ? AND ref_id = ?",
                                     (kind, ref_id)).fetchone()
        return dict(row) if row else None

    def summaries(self, kind: str, ref_ids: list[int]) -> dict[int, dict]:
        """Summaries of these incidents or calls, by id."""
        found = {}
        ids = list(ref_ids)
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                rows = self._conn.execute(
                    f"SELECT * FROM summaries WHERE kind = ? AND ref_id IN ({', '.join('?' for _ in chunk)})",
                    [kind, *chunk]).fetchall()
                found.update({row["ref_id"]: dict(row) for row in rows})
        return found

    def delete_summary(self, kind: str, ref_id: int):
        with self._lock:
            self._conn.execute("DELETE FROM summaries WHERE kind = ? AND ref_id = ?", (kind, ref_id))
            if kind == "incident":
                self._conn.execute("DELETE FROM incident_updates WHERE incident_id = ?", (ref_id,))
            self._conn.commit()
            if kind == "incident":
                self._changed("incidents", (ref_id,))

    def add_incident_update(self, update: dict):
        with self._lock:
            self._conn.execute(
                "INSERT INTO incident_updates (incident_id, time, note, status, made_at) VALUES (?, ?, ?, ?, ?)",
                [update.get(n) for n in ("incident_id", "time", "note", "status", "made_at")])
            self._conn.commit()

    def incident_updates(self, incident_ids: list[int]) -> dict[int, list[dict]]:
        """Update notes of these incidents, oldest first, by incident id."""
        found: dict[int, list[dict]] = {}
        ids = list(incident_ids)
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                rows = self._conn.execute(
                    f"SELECT incident_id, time, note, status FROM incident_updates "
                    f"WHERE incident_id IN ({', '.join('?' for _ in chunk)}) ORDER BY time, id", chunk).fetchall()
                for row in rows:
                    found.setdefault(row["incident_id"], []).append(dict(row))
        return found

    def incident_calls_for_summary(self, incident_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT c.id, c.call_time, c.transcript, c.talker_alias, c.speaker, c.speaker_kind, c.speaker_how, "
                "c.talkgroup, c.talkgroup_label "
                "FROM call_places p JOIN calls c ON c.id = p.call_id WHERE p.incident_id = ? "
                "ORDER BY c.call_time, c.id", (incident_id,)).fetchall()
        return [dict(row) for row in rows]

    def incidents_needing_summary(self, since: int) -> list[int]:
        """Recent incidents with no summary yet, or one older than their latest call."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT i.id FROM incidents i LEFT JOIN summaries s ON s.kind = 'incident' AND s.ref_id = i.id "
                "WHERE i.last_time >= ? AND (s.ref_id IS NULL OR s.made_at < i.last_time OR s.outcome IS NULL) "
                "ORDER BY i.last_time", (since,)).fetchall()
        return [row["id"] for row in rows]

    def calls_needing_summary(self, since: int, min_words: int) -> list[int]:
        """Recent transcribed calls long enough for their own summary that don't have one."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.id, c.transcript FROM calls c LEFT JOIN summaries s ON s.kind = 'call' AND s.ref_id = c.id "
                "WHERE c.status = 'done' AND c.call_time >= ? AND s.ref_id IS NULL ORDER BY c.id",
                (since,)).fetchall()
        return [row["id"] for row in rows if len((row["transcript"] or "").split()) >= min_words]

    # ---- 12-hour summaries

    RECAP_FIELDS = ("kind", "start", "end", "made_at", "text", "model", "ms", "problem", "counts", "highlights",
                    "alerted")

    def add_recap(self, recap: dict) -> int:
        # "end" is an SQL word, so every name is quoted.
        columns = ['"' + n + '"' for n in self.RECAP_FIELDS]
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO recaps ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in self.RECAP_FIELDS)})", [recap.get(n) for n in self.RECAP_FIELDS])
            self._conn.commit()
            return cur.lastrowid

    def recap_for_slot(self, end: float) -> dict | None:
        """The scheduled recap ending at this time, if made."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM recaps WHERE kind = 'scheduled' AND \"end\" = ?",
                                     (int(end),)).fetchone()
        return dict(row) if row else None

    def recaps(self, limit: int = 30, before: int | None = None) -> list[dict]:
        """Newest first."""
        sql, params = "SELECT * FROM recaps", []
        if before is not None:
            sql += " WHERE id < ?"
            params.append(before)
        sql += " ORDER BY \"end\" DESC, id DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def get_recap(self, recap_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM recaps WHERE id = ?", (recap_id,)).fetchone()
        return dict(row) if row else None

    def mark_recap_alerted(self, recap_id: int):
        with self._lock:
            self._conn.execute("UPDATE recaps SET alerted = 1 WHERE id = ?", (recap_id,))
            self._conn.commit()

    def landings_between(self, start: float, end: float) -> list[dict]:
        """Every helicopter landing in [start, end), oldest first, with what the helicopter is known as now."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT l.*, h.kind AS hand_kind, h.operator, h.hospital_landings, h.incident_landings, "
                "h.radio_name, h.radio_calls FROM helicopter_landings l LEFT JOIN helicopters h ON h.hex = l.hex "
                "WHERE l.landing_time >= ? AND l.landing_time < ? ORDER BY l.landing_time", (start, end)).fetchall()
        return [dict(row) for row in rows]

    def count_calls(self, start: float, end: float) -> int:
        """County calls in [start, end) (not airport or helicopter radio)."""
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM calls WHERE call_time >= ? AND call_time < ? "
                                      "AND air IS NULL", (start, end)).fetchone()[0]

    # ---- phone alerts

    ALERT_FIELDS = ("id", "time", "kind", "title", "message", "tags", "priority", "click", "incident_id",
                    "call_id", "page_id", "page_label")

    def add_alert(self, alert: dict):
        with self._lock:
            self._conn.execute(
                f"INSERT INTO alerts ({', '.join(self.ALERT_FIELDS)}) "
                f"VALUES ({', '.join('?' for _ in self.ALERT_FIELDS)})",
                [alert.get(n) for n in self.ALERT_FIELDS])
            self._conn.commit()

    def alerted(self, incident_id: int | None = None, call_id: int | None = None,
                page_label: str | None = None, since: float | None = None, kind: str | None = None) -> bool:
        """Whether an alert (of this kind) already went out for this incident or call, or for this station
        or zone since then."""
        of_kind, args = ("kind = ? AND ", [kind]) if kind else ("", [])
        with self._lock:
            if page_label is not None:
                row = self._conn.execute(f"SELECT 1 FROM alerts WHERE {of_kind}page_label = ? AND time >= ?",
                                         (*args, page_label, since or 0)).fetchone()
            else:
                row = self._conn.execute(f"SELECT 1 FROM alerts WHERE {of_kind}(incident_id = ? OR call_id = ?)",
                                         (*args, incident_id, call_id)).fetchone()
        return row is not None

    def alerts(self, since: float, after_id: str | None = None, alert_id: str | None = None,
               limit: int = 100) -> list[dict]:
        """Alerts oldest first: one by id, or those sent after another one, or since a time."""
        with self._lock:
            if alert_id is not None:
                rows = self._conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchall()
            else:
                after = self._conn.execute("SELECT rowid FROM alerts WHERE id = ?", (after_id,)).fetchone() \
                    if after_id else None
                rows = self._conn.execute(
                    "SELECT * FROM alerts WHERE time >= ? AND rowid > ? ORDER BY rowid DESC LIMIT ?",
                    (since, after[0] if after else 0, limit)).fetchall()[::-1]
        return [dict(row) for row in rows]

    # ---- helicopters from ADS-B (aircraft.py)

    HELICOPTER_FIELDS = ("hex", "reg", "flight", "operator", "type", "kind", "hospital_landings",
                         "incident_landings", "first_seen", "last_seen", "radio_name", "radio_calls")

    def helicopters(self) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM helicopters").fetchall()
        return {row["hex"]: dict(row) for row in rows}

    def save_helicopter(self, heli: dict):
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO helicopters ({', '.join(self.HELICOPTER_FIELDS)}) "
                f"VALUES ({', '.join('?' for _ in self.HELICOPTER_FIELDS)})",
                [heli.get(n) or (0 if n.endswith(("_landings", "_calls")) else None)
                 for n in self.HELICOPTER_FIELDS])
            self._conn.commit()

    def add_helicopter_landing(self, landing: dict):
        with self._lock:
            self._conn.execute(
                "INSERT INTO helicopter_landings (hex, landing_time, name, place, incident_id, miles) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [landing.get(n) for n in ("hex", "landing_time", "name", "place", "incident_id", "miles")])
            self._conn.commit()

    def helicopter_landings(self, incident_ids: list[int]) -> dict[int, list[dict]]:
        """Landings near these incidents, oldest first, with what the helicopter is known as now."""
        if not incident_ids:
            return {}
        found: dict[int, list[dict]] = {}
        with self._lock:
            rows = self._conn.execute(
                f"SELECT l.*, h.kind AS hand_kind, h.operator, h.hospital_landings, h.incident_landings, "
                f"h.radio_name, h.radio_calls "
                f"FROM helicopter_landings l LEFT JOIN helicopters h ON h.hex = l.hex "
                f"WHERE l.incident_id IN ({', '.join('?' for _ in incident_ids)}) ORDER BY l.landing_time",
                list(incident_ids)).fetchall()
        for row in rows:
            found.setdefault(row["incident_id"], []).append(dict(row))
        return found

    # ---- signal quality per dongle

    SIGNAL_FIELDS = ("hour_start", "tuner", "status", "channel", "decoder", "frequency", "minutes", "messages_good",
                     "messages_bad", "good_percent", "sync_lost_s", "signal_db", "noise_db", "ppm", "ppm_change",
                     "channel_error_hz", "usb_errors")

    def store_signal_hours(self, rows: list[dict], keep_before: int):
        with self._lock:
            self._conn.executemany(
                f"INSERT OR REPLACE INTO signal_hours ({', '.join(self.SIGNAL_FIELDS)}) "
                f"VALUES ({', '.join('?' for _ in self.SIGNAL_FIELDS)})",
                [[row.get(n) for n in self.SIGNAL_FIELDS] for row in rows])
            self._conn.execute("DELETE FROM signal_hours WHERE hour_start < ?", (keep_before,))
            self._conn.commit()

    def signal_hours(self, since: int, until: int | None = None) -> list[dict]:
        """Hourly rows from since up to (not including) until, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM signal_hours WHERE hour_start >= ? AND hour_start < ? ORDER BY hour_start, tuner, "
                "channel", (since, until if until is not None else 2 ** 62)).fetchall()
        return [dict(row) for row in rows]

    def previous_signal_hour(self, before: int) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT MAX(hour_start) FROM signal_hours WHERE hour_start < ?",
                                     (before,)).fetchone()
        return row[0] if row else None

    def signal_problems(self) -> set[tuple[str, str, str]]:
        with self._lock:
            rows = self._conn.execute("SELECT tuner, channel, problem FROM signal_problems").fetchall()
        return {(row[0], row[1], row[2]) for row in rows}

    def set_signal_problems(self, found: set[tuple[str, str, str]], tuners: set[str], since: int):
        """Keeps the problems found for these dongles and forgets their others, so a cleared problem alerts again
        if it comes back. Problems of dongles not in the report are left alone."""
        with self._lock:
            for tuner, channel, problem in self._conn.execute(
                    "SELECT tuner, channel, problem FROM signal_problems").fetchall():
                if tuner in tuners and (tuner, channel, problem) not in found:
                    self._conn.execute("DELETE FROM signal_problems WHERE tuner = ? AND channel = ? AND problem = ?",
                                       (tuner, channel, problem))
            self._conn.executemany(
                "INSERT OR IGNORE INTO signal_problems (tuner, channel, problem, since) VALUES (?, ?, ?, ?)",
                [(*key, since) for key in found])
            self._conn.commit()

    def status_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT status, COUNT(*) AS n FROM calls GROUP BY status").fetchall()
        return {row["status"]: row["n"] for row in rows}


def _fts_query(q: str) -> str:
    """Treats each word as a literal prefix search so punctuation can't break FTS syntax."""
    words = [w.replace('"', '""') for w in q.split()]
    return " ".join(f'"{w}"*' for w in words)
