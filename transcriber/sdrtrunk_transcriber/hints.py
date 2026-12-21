"""Whisper hints learned from the call log: the streets and units of what is going on right now, and
the ones each talkgroup names most.

- Live: places and units from calls placed on the incident map in the last hour ([hints]
  active_minutes). Follow-up calls ("2011 on location, Northampton Street") get them spelled right.
- Most heard: over the last month ([hints] history_days), the places found most often in each
  talkgroup's calls, and the unit call signs said most often. Talkgroups with few calls of their own
  get the county-wide favorites.
- Talkers (talkers()): the call sign of the unit talking in this call, from SDRTrunk's talker alias or
  the sign speakers.py learned for its radio ID, and the units heard on the same talkgroup in the last
  few minutes. A unit with radio ID 1117083 and alias 1783 that says "83 to 46" gets "1783" in its hint
  list, and so does the call that answers it.

Nothing here is written to a file. The log is read on its own read-only connection, so it works the
same in the service and in compare.py, which asks for the hints a call would have had at its time.

share_out() puts the whole hint list together (places, codes, corrections, these learned hints and the
user's vocabulary), giving each kind its own share of the room Whisper reads, and says per call what
the list held.
"""

import logging
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .config import HintsConfig

log = logging.getLogger(__name__)

# "1234 block of Northampton Street", "1234 Northampton Street": the street without the house number.
HOUSE_NUMBER = re.compile(r"^\d+[a-z]?\s+(block of\s+)?", re.IGNORECASE)
# Unit words worth hinting. "Car" and "Unit" numbers are too often something else.
UNIT_WORDS = {"engine", "medic", "ladder", "truck", "tanker", "rescue", "squad", "ambulance", "chief", "brush",
              "utility", "qrs", "tower", "battalion", "deputy"}
SPELLED = {"qrs": "QRS"}
# Live hints come from at most this many incidents, the newest first.
MAX_INCIDENTS = 4

# The kinds of hint, in prompt order. Each list is least important first, and the prompt's end is
# weighed most by Whisper, so the user's own vocabulary comes last, right after the units of this call.
KINDS = ("places", "codes", "corrections", "learned", "talkers", "vocabulary")
# Characters of the hint list Whisper reads (worker.PROMPT_LIMIT: about 224 tokens).
PROMPT_CHARS = 600
# Each kind's share of those 600 characters, counting the ", " after each term. A kind keeps its share
# whatever the others hold; room a kind leaves unused goes to the others, so lists that fit together are
# never cut. Before the shares the list was only cut from the front, so a long list near the end pushed
# every place name out.
# Chosen from the live lists of 2026-12-17 (sizes only): places offered 21-25 terms, about 385 characters
# ([places] prompt_chars 400); codes marked prompt 15 terms, 104; corrections 21 terms, 160, growing with
# every edit on the call log page; learned hints up to 160 ([hints] prompt_chars); vocabulary 36 terms,
# 439. About 1,250 characters in all, so the front-cut list held no place name, 0-2 codes and, with 8
# learned hints in it, 7 of 21 corrections: the vocabulary alone filled three quarters of it. On the same
# lists these shares give 7-12 street names, 8 codes, 8-10 corrections, the learned hints and 23-29 of the
# 36 vocabulary terms (some vocabulary terms are also codes or corrections, and its last ones are short).
# Vocabulary gets the largest share because the user wrote it; places come next, as street names are the
# error most of the fixing work is for. Starting values, to be checked on the frozen reference set
# (docs/plans/E2-accuracy.md, A5).
# Talkers (T27, 2026-12-19): the call sign of the unit talking and of the units heard on the talkgroup in
# the last minutes, about 6 characters each with the ", ": 50 is the talker and 5-7 others. Its share is
# taken from learned (30: the units in that list are the talkgroup's most heard of the month, and the
# talkers list now names the ones on the air right now) and from vocabulary (20, its largest share: one or
# two of its first lines when the list is full). A call with no talker hints (radio ID 0 and no alias, on
# a talkgroup with no unit heard lately) gives the share back, so its list is the one it had before.
SHARES = {"places": 160, "codes": 60, "corrections": 80, "learned": 80, "talkers": 50, "vocabulary": 170}
TALKERS_FROM = {"learned": 30, "vocabulary": 20}
# Units heard on the call's talkgroup this recently are talkers' hints, at most this many, newest first.
RECENT_TALKER_MINUTES = 10
MAX_TALKERS = 8
# A call sign of two numbers ("17-81", "1781", "27 4"): the codes list's form when it knows the unit.
TWO_NUMBERS = re.compile(r"(\d{2})[- ]?(\d{1,2})")


def place_names(label: str | None) -> list[str]:
    """Names in a map label: "1234 Northampton Street, Easton" -> ["Northampton Street"],
    "Main Street & 3rd Street, Wilson" -> ["Main Street", "3rd Street"], "Wawa, Palmer" -> ["Wawa"]."""
    names = []
    for part in (label or "").split(",")[0].split(" & "):
        name = HOUSE_NUMBER.sub("", part.strip()).strip()
        if name and not name.isdigit():
            names.append(name)
    return names


def unit_names(text: str | None) -> list[str]:
    """Unit call signs in a transcript, as hints: "medic 2081" -> "Medic 2081"."""
    # Imported here: incidents.py imports worker.py, so a worker.py that imports this module (for
    # share_out) would otherwise be a circular import.
    from .incidents import units_in
    found = []
    for unit in sorted(units_in(text)):
        word, _, number = unit.partition(" ")
        if number and word in UNIT_WORDS:
            found.append(f"{SPELLED.get(word, word.title())} {number}")
    return found


def fit(terms: list[str], chars: int) -> list[str]:
    """The first terms (most important first) that fit in chars once joined with ", "."""
    picked, used, seen = [], 0, set()
    for term in terms:
        if term.lower() in seen:
            continue
        if used + len(term) + 2 > chars:
            break
        seen.add(term.lower())
        picked.append(term)
        used += len(term) + 2
    return picked


def once_each(terms: list[str]) -> list[str]:
    """Each term once (case ignored), at its last place in the list and as spelled there: a term in two
    lists (a learned street that is also a big road) is kept where Whisper weighs it most."""
    last = {t.lower(): i for i, t in enumerate(terms)}
    return [t for i, t in enumerate(terms) if last[t.lower()] == i]


# A sign speakers.py learned for a radio ID is hinted only once heard this often, so one mishearing fed back
# to Whisper can't make itself stick (T27 review F2).
LEARNED_SIGN_TIMES = 2


def call_sign(alias: str | None, source: str | None = None) -> bool:
    """Whether a talker alias is a call sign, as speakers.py reads them ("1783", "17-81", "Medic 27"):
    not a name ("County", "Dispatch"), not "0" (no radio ID) and not the radio ID itself."""
    from .speakers import _SIGN, NOT_A_SIGN
    alias = (alias or "").strip()
    return bool(alias.strip("0")) and alias != (source or "").strip() and not NOT_A_SIGN.match(alias) \
        and re.fullmatch(_SIGN, alias, re.IGNORECASE) is not None


def written(sign: str, codebook=None, context=()) -> str:
    """A call sign as the hint list writes it: one codes.csv knows as a unit on this talkgroup as the
    codes list writes it, its numbers together ("17-81" -> "1781", as the unit board and the call log
    labels have it); a unit word as Whisper writes it ("medic 27", "MEDIC 27" -> "Medic 27", "ems 15" ->
    "EMS 15"); else as it was."""
    sign = " ".join(sign.split())
    match = TWO_NUMBERS.fullmatch(sign)
    if match and codebook is not None:
        joined = match.group(1) + match.group(2)
        if any(item.get("kind") == "unit" and item.get("code") == joined
               for item in codebook.annotate(joined, *context)):
            return joined
    word, _, rest = sign.partition(" ")
    if rest and word.isalpha():
        word = word.lower()
        return f"{SPELLED.get(word, word.upper() if word == 'ems' else word.title())} {rest}"
    return sign


# Short names for the log line (HintList.summary).
LOG_NAMES = {"places": "places", "codes": "codes", "corrections": "fixes", "learned": "learned",
             "talkers": "talkers", "vocabulary": "vocab"}


class Terms(list):
    """A hint list's terms in prompt order (a plain list of strings) that also knows which of them came from
    the talkers list (talkers: lower case). The junk filter's hint-echo rule leaves those alone: a
    dispatcher reading out the units heard lately says them in the order they talked, the list's order.
    A talker that another list offered too (a vocabulary or learned unit) is among them all the same: on
    fire and EMS talkgroups the units on the air are often learned units as well, and cutting a real list
    of units is worse than leaving an occasional echoed hint in the text (T29 recheck N1)."""

    def __init__(self, terms=(), talkers=()):
        super().__init__(terms)
        self.talkers = frozenset(t.lower() for t in talkers)


@dataclass
class HintList:
    """What one call's hint list holds: the terms in prompt order (Terms: which are talkers' call signs),
    and per kind how many of its terms reached the list out of how many it offered. A term in two lists
    counts for both."""
    terms: list[str]
    kept: dict[str, int]
    offered: dict[str, int]

    def summary(self) -> str:
        """Short, for the log: "hints 598: places 10/25 codes 8/15 fixes 10/21 learned 6 talkers 3 vocab 23/36"
        (characters, then per kind kept/offered). A kind with nothing cut shows one number; a kind that
        offered nothing is left out."""
        parts = [f"{LOG_NAMES[kind]} {self.kept[kind]}" + (f"/{self.offered[kind]}" if self.kept[kind] < self.offered[kind]
                 else "") for kind in KINDS if self.offered[kind]]
        return f"hints {len(', '.join(self.terms))}: " + " ".join(parts)

    def log(self, call_id) -> None:
        """One line per call; the terms themselves only at DEBUG."""
        log.info("Call %s %s", call_id, self.summary())
        log.debug("Call %s hints: %s", call_id, ", ".join(self.terms))


def shares(talkers: bool) -> dict[str, int]:
    """Each kind's share (SHARES). Without talker hints their share goes back where it was taken from."""
    if talkers:
        return dict(SHARES)
    given_back = {kind: SHARES[kind] + TALKERS_FROM.get(kind, 0) for kind in KINDS}
    given_back["talkers"] = 0
    return given_back


def share_out(places=(), codes=(), corrections=(), learned=(), vocabulary=(),
              limit: int = PROMPT_CHARS, talkers=()) -> HintList:
    """The hint list for one call, at most limit characters once joined with ", ". Each list is least
    important first. Each kind gets its share (SHARES, scaled to limit), taken from the end of its list;
    room left over then goes to the kinds still waiting, from the prompt's end backwards (vocabulary
    first, places last), as the list was filled before the shares.
    A term in two lists is in the list once. The kinds are filled from the prompt's end backwards, so it
    sits in the later list when it is kept there, where Whisper weighs it most; when that list cut it, the
    earlier list can still keep it. Duplicates are skipped against what is kept, not against what is
    offered, so a term is never lost from both lists.
    When every term fits, the list is the one the service sent before the shares: each term once, at its
    last place and as spelled there (worker.prompt_terms)."""
    lists = {"places": list(places), "codes": list(codes), "corrections": list(corrections),
             "learned": list(learned), "talkers": list(talkers), "vocabulary": list(vocabulary)}
    offered = {kind: {t.lower() for t in lists[kind]} for kind in KINDS}
    every = once_each([t for kind in KINDS for t in lists[kind]])
    if len(", ".join(every)) <= limit:
        return HintList(Terms(every, offered["talkers"]), {kind: len(offered[kind]) for kind in KINDS},
                        {kind: len(offered[kind]) for kind in KINDS})
    picked = {kind: [] for kind in KINDS}  # Per kind, the terms kept, from the end of its list backwards.
    looked = dict.fromkeys(KINDS, 0)  # Per kind, how many terms from the end of its list were looked at.
    in_list = set()  # The kept terms, in lower case.

    def take(kind: str, chars: int) -> int:
        """Takes terms from the end of a kind's list while they fit in chars, skipping (at no cost) any
        already in the list; the characters used."""
        terms, spent = lists[kind], 0
        while looked[kind] < len(terms):
            term = terms[-1 - looked[kind]]
            if term.lower() not in in_list:
                cost = len(term) + 2
                if spent + cost > chars:
                    break
                spent += cost
                in_list.add(term.lower())
                picked[kind].append(term)
            looked[kind] += 1
        return spent

    # The last term has no ", " after it.
    room = limit + 2
    share = shares(bool(lists["talkers"]))
    total = sum(share.values())
    used = 0
    # The shares add up to at most limit, so the order of this first round changes only which list keeps a
    # term that is in two.
    for kind in reversed(KINDS):
        used += take(kind, min(share[kind] * limit // total, room - used))
    for kind in reversed(KINDS):
        used += take(kind, room - used)
    terms = Terms([t for kind in KINDS for t in reversed(picked[kind])], offered["talkers"] & in_list)
    return HintList(terms, {kind: len(offered[kind] & in_list) for kind in KINDS},
                    {kind: len(offered[kind]) for kind in KINDS})


class LearnedHints:
    def __init__(self, db_path: Path, config: HintsConfig):
        self.db_path = db_path
        self.config = config
        self._lock = threading.Lock()
        self._history: dict | None = None
        self._history_until = 0

    def _connect(self) -> sqlite3.Connection | None:
        if not self.db_path.exists():
            return None
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def terms(self, talkgroup: str | None, when: float | None = None, live: bool = True) -> list[str]:
        """Learned hints for a call on this talkgroup, least important first (like the other hint
        lists, so the prompt's end, which Whisper weighs most, gets the live incidents).
        when: the call's time; hints come only from calls before it. live=False skips the hour's
        incidents (for comparing)."""
        if not self.config.enabled or self.config.prompt_chars <= 0:
            return []
        when = when if when is not None else time.time()
        try:
            active = self.active(when) if live else []
            history = self.history(when)
        except sqlite3.Error as e:
            log.warning("Could not read learned hints from the call log: %s", e)
            return []
        talkgroup = str(talkgroup or "")
        heard = history["places"].get(talkgroup, []) + history["units"].get(talkgroup, [])
        everywhere = history["places"].get("", []) + history["units"].get("", [])
        return list(reversed(fit(active + heard + everywhere, self.config.prompt_chars)))

    def talkers(self, call: dict | None, codebook=None) -> list[str]:
        """The units of this call, least important first like the other lists: the units heard on its
        talkgroup in the last RECENT_TALKER_MINUTES (newest last), then the unit talking.
        A unit's call sign is its SDRTrunk talker alias when that looks like a call sign ("1783", not
        "County" or a radio ID), else the sign speakers.py learned for its radio ID. Signs codes.csv knows
        (codebook) are written its way ("17-81" -> "1781"). Empty with nothing to go on."""
        if not self.config.enabled or not call:
            return []
        when = call.get("call_time") or time.time()
        talker = (str(call.get("source") or "").strip(), str(call.get("talker_alias") or "").strip())
        context = (call.get("talkgroup_label"), call.get("talkgroup_group"))
        heard = [talker]
        learned = {}
        conn = self._connect()
        try:
            if conn is not None and call.get("talkgroup"):
                # "+talkgroup": through the call_time index, so only the last minutes' calls are read
                # (by the talkgroup index it would be all of a busy talkgroup's calls).
                heard += [(str(row["source"] or "").strip(), str(row["talker_alias"] or "").strip())
                          for row in conn.execute(
                              "SELECT source, talker_alias, MAX(call_time) AS heard FROM calls "
                              "WHERE call_time >= ? AND call_time <= ? AND +talkgroup = ? AND id != ? "
                              "AND (COALESCE(source, '') NOT IN ('', '0') OR COALESCE(talker_alias, '') != '') "
                              "GROUP BY source, talker_alias ORDER BY heard DESC LIMIT ?",
                              (when - RECENT_TALKER_MINUTES * 60, when, str(call["talkgroup"]),
                               call.get("id") if call.get("id") is not None else -1, MAX_TALKERS * 2))]
            if conn is not None:
                from .speakers import learned_signs
                learned = learned_signs(conn, [source for source, alias in heard if not call_sign(alias, source)],
                                        min_times=LEARNED_SIGN_TIMES)
        except sqlite3.Error as e:
            log.warning("Could not read the talkers' call signs from the call log: %s", e)
        finally:
            if conn is not None:
                conn.close()
        from .speakers import sign_key
        found, keys = [], set()
        for source, alias in heard:
            sign = alias if call_sign(alias, source) else learned.get(source)
            if not sign:
                continue
            sign = written(sign, codebook, context)
            if sign_key(sign) not in keys and len(found) < MAX_TALKERS:
                keys.add(sign_key(sign))
                found.append(sign)
        return list(reversed(found))

    def active(self, when: float) -> list[str]:
        """Places and units of incidents with a placed call in the last active_minutes, the newest
        incident first."""
        since = when - self.config.active_minutes * 60
        conn = self._connect()
        if conn is None:
            return []
        try:
            rows = conn.execute(
                "SELECT p.incident_id, p.label, c.transcript, c.talker_alias, c.call_time FROM call_places p "
                "JOIN calls c ON c.id = p.call_id JOIN incidents i ON i.id = p.incident_id "
                "WHERE c.call_time >= ? AND c.call_time < ? AND i.hidden = 0 ORDER BY c.call_time DESC",
                (since, when)).fetchall()
        finally:
            conn.close()
        incidents: dict[int, list[str]] = {}
        for row in rows:
            if row["incident_id"] not in incidents and len(incidents) == MAX_INCIDENTS:
                continue
            terms = incidents.setdefault(row["incident_id"], [])
            terms += place_names(row["label"])
            terms += unit_names(" ".join(t for t in (row["transcript"], row["talker_alias"]) if t))
        return [t for terms in incidents.values() for t in terms]

    def history(self, when: float) -> dict:
        """Most heard places and units per talkgroup ("" = all of them), most heard first. Rebuilt
        every refresh_minutes, or when asked about another time (compare.py)."""
        with self._lock:
            fresh = self._history is not None and 0 <= when - self._history_until < self.config.refresh_minutes * 60
            if not fresh:
                started = time.perf_counter()
                self._history = self._build_history(when)
                self._history_until = when
                log.info("Learned hints: %d places and %d units from the last %d days, in %.1f s",
                         len(self._history["places"].get("", [])), len(self._history["units"].get("", [])),
                         self.config.history_days, time.perf_counter() - started)
            return self._history

    def _build_history(self, when: float) -> dict:
        since = when - self.config.history_days * 86400
        places: dict[str, Counter] = defaultdict(Counter)
        units: dict[str, Counter] = defaultdict(Counter)
        conn = self._connect()
        if conn is None:
            return {"places": {}, "units": {}}
        try:
            for row in conn.execute(
                    "SELECT c.talkgroup, p.label FROM call_places p JOIN calls c ON c.id = p.call_id "
                    "WHERE c.call_time >= ? AND c.call_time < ?", (since, when)):
                for name in place_names(row["label"]):
                    places[str(row["talkgroup"] or "")][name] += 1
            for row in conn.execute(
                    "SELECT talkgroup, transcript FROM calls WHERE call_time >= ? AND call_time < ? "
                    "AND transcript IS NOT NULL AND transcript != ''", (since, when)):
                for name in unit_names(row["transcript"]):
                    units[str(row["talkgroup"] or "")][name] += 1
        finally:
            conn.close()
        return {"places": self._ranked(places), "units": self._ranked(units)}

    def _ranked(self, counts: dict[str, Counter]) -> dict[str, list[str]]:
        everywhere = Counter()
        for counter in counts.values():
            everywhere.update(counter)
        ranked = {"": [name for name, n in everywhere.most_common() if n >= self.config.min_count]}
        for talkgroup, counter in counts.items():
            ranked[talkgroup] = [name for name, n in counter.most_common() if n >= self.config.min_count]
        return ranked


class LiveHints(LearnedHints):
    """Keep the 30-day scan off the live transcription path. Offline comparisons still wait for exact history."""

    def __init__(self, db_path: Path, config: HintsConfig):
        super().__init__(db_path, config)
        self._refresh: threading.Thread | None = None
        self._closing = threading.Event()
        self._retry_after = 0.0

    def history(self, when: float) -> dict:
        with self._lock:
            # Never use future calls as context for an older call. A cold cache still gets
            # the live incidents and the other vocabulary sources in terms() and prompt_terms().
            if self._history is not None and when < self._history_until:
                return {"places": {}, "units": {}}
            due = self._history is None or when - self._history_until >= self.config.refresh_minutes * 60
            if (due and not self._closing.is_set() and time.monotonic() >= self._retry_after
                    and not (self._refresh and self._refresh.is_alive())):
                self._refresh = threading.Thread(target=self._rebuild, args=(when,), name="hint-history", daemon=True)
                self._refresh.start()
            return self._history or {"places": {}, "units": {}}

    def _rebuild(self, when: float):
        started = time.perf_counter()
        try:
            history = self._build_history(when)
        except Exception:
            if not self._closing.is_set():
                with self._lock:
                    self._retry_after = time.monotonic() + 60
                log.exception("Learned hints: history refresh failed, keeping previous counts")
            return
        with self._lock:
            self._history = history
            self._history_until = when
        log.info("Learned hints: %d places and %d units from the last %d days, in %.1f s",
                 len(history["places"].get("", [])), len(history["units"].get("", [])),
                 self.config.history_days, time.perf_counter() - started)

    def _connect(self):
        conn = super()._connect()
        if conn is not None and threading.current_thread() is self._refresh:
            # The scan owns a separate read-only connection, closed in _build_history's finally.
            conn.set_progress_handler(self._closing.is_set, 1000)
        return conn

    def stop(self, timeout: float = 10) -> bool:
        with self._lock:
            self._closing.set()
            thread = self._refresh
        if thread:
            thread.join(timeout)
        return not (thread and thread.is_alive())
