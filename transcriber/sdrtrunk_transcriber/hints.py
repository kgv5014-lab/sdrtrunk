"""Whisper hints learned from the call log: the streets and units of what is going on right now, and
the ones each talkgroup names most.

- Live: places and units from calls placed on the incident map in the last hour ([hints]
  active_minutes). Follow-up calls ("2011 on location, Northampton Street") get them spelled right.
- Most heard: over the last month ([hints] history_days), the places found most often in each
  talkgroup's calls, and the unit call signs said most often. Talkgroups with few calls of their own
  get the county-wide favorites.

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
# weighed most by Whisper, so the user's own vocabulary comes last.
KINDS = ("places", "codes", "corrections", "learned", "vocabulary")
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
SHARES = {"places": 160, "codes": 60, "corrections": 80, "learned": 110, "vocabulary": 190}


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


# Short names for the log line (HintList.summary).
LOG_NAMES = {"places": "places", "codes": "codes", "corrections": "fixes", "learned": "learned",
             "vocabulary": "vocab"}


@dataclass
class HintList:
    """What one call's hint list holds: the terms in prompt order, and per kind how many of its terms
    reached the list out of how many it offered. A term in two lists counts for both."""
    terms: list[str]
    kept: dict[str, int]
    offered: dict[str, int]

    def summary(self) -> str:
        """Short, for the log: "hints 598: places 10/25 codes 8/15 fixes 10/21 learned 6 vocab 23/36"
        (characters, then per kind kept/offered). A kind with nothing cut shows one number; a kind that
        offered nothing is left out."""
        parts = [f"{LOG_NAMES[kind]} {self.kept[kind]}" + (f"/{self.offered[kind]}" if self.kept[kind] < self.offered[kind]
                 else "") for kind in KINDS if self.offered[kind]]
        return f"hints {len(', '.join(self.terms))}: " + " ".join(parts)

    def log(self, call_id) -> None:
        """One line per call; the terms themselves only at DEBUG."""
        log.info("Call %s %s", call_id, self.summary())
        log.debug("Call %s hints: %s", call_id, ", ".join(self.terms))


def share_out(places=(), codes=(), corrections=(), learned=(), vocabulary=(),
              limit: int = PROMPT_CHARS) -> HintList:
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
             "learned": list(learned), "vocabulary": list(vocabulary)}
    offered = {kind: {t.lower() for t in lists[kind]} for kind in KINDS}
    every = once_each([t for kind in KINDS for t in lists[kind]])
    if len(", ".join(every)) <= limit:
        return HintList(every, {kind: len(offered[kind]) for kind in KINDS},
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
    total = sum(SHARES.values())
    used = 0
    # The shares add up to at most limit, so the order of this first round changes only which list keeps a
    # term that is in two.
    for kind in reversed(KINDS):
        used += take(kind, min(SHARES[kind] * limit // total, room - used))
    for kind in reversed(KINDS):
        used += take(kind, room - used)
    terms = [t for kind in KINDS for t in reversed(picked[kind])]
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
