"""Turns transcribed calls into possible incidents on a map.

For each transcribed call: find an address, intersection or landmark in the transcript (places.py),
put it on the map (offline from the downloaded road shapes, or with the online lookup for house
numbers), then join it to an incident already on the map nearby in the last while, or start a new one.
Runs on its own thread so slow lookups never hold up Whisper.
"""

import bisect
import collections
import logging
import math
import queue
import re
import threading
import time

from .codes import AGENCY_WORDS, CodeBook
from .config import Config
from .db import Database
from .geocode import Geocoder
from .numbers import not_unit, read_numbers
from .progress import MIN_ITEMS as MIN_JOB_ITEMS, Progress
from .worker import load_vocabulary
from .addresses import Found, Gazetteer, town_key, words

log = logging.getLogger(__name__)

# Names of the catch-up jobs in progress.py (/api/progress): the calls of the last [map] rebuild_days (a rebuild,
# or calls left by the last run; fetch-places.bat waits for this one), then older calls never placed.
BACKLOG_JOB = "map"
OLDER_JOB = "map-older"

# Calls placed again share the PC with SDRTrunk and Whisper. After each one the worker rests as long as that
# call took (so it uses at most half of one core), and at least BUSY_PAUSE_S while Whisper has calls waiting.
# New calls never wait behind them, and are placed during a rest.
BACKLOG_REST = 1.0
BUSY_PAUSE_S = 0.5
# How many calls' _said the map worker keeps (a few hours of calls; MapWorker._hear_log).
SAID_CACHE = 5000
# Put in the queue to wake the worker when calls to place again were added.
_WAKE = -1
# Each stream of calls further back in time hears what the next one heard (_record, _catch_up): the backlog hears
# the new calls, the older calls hear the backlog.
_HEARS = {"backlog": "live", "older": "backlog"}

# What the call is about, from words in the transcript. First match wins.
NATURES = [
    (r"(structure|working|house|building|facility|apartment|dwelling|commercial|residential|kitchen|chimney) fire|"
     r"fully involved|heavy smoke|smoke showing|flames showing|fire in the", "Structure fire", "fire"),
    (r"vehicle fire|car fire|truck fire", "Vehicle fire", "fire"),
    (r"brush fire|grass fire|field fire|mulch fire|outside fire|dumpster fire", "Outside fire", "fire"),
    (r"odor of gas|gas leak|smell of gas|natural gas", "Gas leak", "fire"),
    (r"carbon monoxide|\bco alarm|co detector", "CO alarm", "fire"),
    (r"fire alarm|automatic alarm|alarm activation|general alarm|smoke detector|alarm sounding",
     "Fire alarm", "fire"),
    (r"wires? down|tree down|pole down|transformer", "Wires or tree down", "fire"),
    (r"\bodor\b|smells? (really |very )?bad|burning smell|smell of (burning|smoke|plastic)|melted",
     "Odor investigation", "fire"),
    (r"water rescue|swift water", "Water rescue", "fire"),
    # MVA: motor vehicle accident. Whisper writes it "MVA", "M.V.A.", "M V A" or "MBI".
    (r"\bm\.?\s?v\.?\s?[ac]\b\.?|\bmbi\b|motor vehicle|vehicle accident|car accident|auto accident|traffic accident|"
     r"\bcrash\b|accident|rollover|roll over|vehicle versus|car versus|pedestrian struck|hit and run|"
     r"vehicle into", "MVA", None),
    (r"dia[bp]etic|blood sugar", "Diabetic emergency", "ems"),
    (r"cardiac arrest|\bcpr\b|not breathing|code blue", "Cardiac arrest", "ems"),
    (r"unresponsive|unconscious", "Unresponsive", "ems"),
    (r"chest pains?", "Chest pain", "ems"),
    (r"difficulty breathing|trouble breathing|short(ness)? of breath|respiratory", "Breathing problem", "ems"),
    (r"overdose|\bod\b|narcan", "Overdose", "ems"),
    (r"stroke|seizure|syncope|passed out|fainted", "Medical", "ems"),
    (r"li[fs]t assist", "Lift assist", "ems"),
    (r"\bfalls?\b|fallen", "Fall", "ems"),
    (r"(leg|back|abdominal|stomach|head|hip|arm|neck|chest wall) pains?|pain in (his|her|the)", "Pain", "ems"),
    (r"\bsick\b|medical emergency|bleeding|injur", "Medical", "ems"),
    (r"shots fired|gunshot|shooting|stabbing|armed", "Weapons", "police"),
    (r"domestic|disturbance|fight|assault", "Disturbance", "police"),
    (r"burglary|robbery|theft|shoplift", "Theft", "police"),
]
NATURES = [(re.compile(pattern, re.IGNORECASE), label, category) for pattern, label, category in NATURES]
# ALS (paramedics) and BLS (EMTs). Whisper often hears BLS as "PLS" or "DLS".
LIFE_SUPPORT = re.compile(r"\b(?:(a)|[bpd])\.?\s?l\.?\s?s\b|\b(advanced|basic) life support", re.IGNORECASE)
# An EMS unit: "Medic 5", "EMS 27", or as Whisper writes them, "MS-5", "AMS-5", "PMS 5", "Mb. 14", "E-M-S-14".
EMS_UNIT = re.compile(r"\b(?:medic|ems|e-m-s|a?ms|pms|mb\.?|ambulance|qrs)[\s#-]*\d", re.IGNORECASE)
# Towns to try one by one when an address's street runs through several (see MapWorker.queries).
TOWN_QUERIES = 6
PRECISION_RANK = {"address": 0, "intersection": 1, "milepost": 2, "landmark": 3, "street": 4}
# A channel named in a call, as Whisper writes it: "Tac 2", "TAC-2A", "Tag 3", "Pac-1", "Op 2", "Fire Ground 1",
# often with the time run into it ("OPS 1-1509", "TAC 3-634"). Channels here are numbered 1 to 9.
CHANNEL = re.compile(r"\b(tac|tack|tact|tach|tag|pac|ops|op|fire ?ground)[\s.-]*(\d)([a-d])?(?![\d:]|[a-z])",
                     re.IGNORECASE)
TALKGROUP_CHANNEL = re.compile(r"\b(tac|ops|fire ?ground|fg)[\s.-]*(\d)([a-d])?\b", re.IGNORECASE)
CHANNEL_NAMES = {"ops": "Ops", "op": "Ops", "fireground": "Fireground", "fg": "Fireground"}
# A call naming an incident's street joins it only this soon after the incident's latest call.
STREET_JOIN_S = 15 * 60
# A new dispatch joins an incident only at the same place (this close) and while it is still busy.
SAME_PLACE_M = 100
REDISPATCH_S = 20 * 60
# Police, fire and EMS are often each sent to one scene, and each dispatcher words the place a little
# differently. A dispatch bringing a service an incident doesn't have yet joins it this soon after its
# latest call: within incident_radius_m, or this far along the same street.
OTHER_SERVICE_S = 15 * 60
OTHER_SERVICE_STREET_M = 2000
# Fire and police call types that EMS is also sent to; MVA goes with anything.
FIRE_WITH_EMS = {"Structure fire", "Vehicle fire", "Outside fire", "Water rescue"}
FIRE_WITH_SICK = {"Gas leak", "CO alarm"}       # someone ill from it
SICK = {"Unresponsive", "Medical", "Breathing problem", "Cardiac arrest"}
POLICE_WITH_EMS = {"Weapons", "Disturbance"}
POLICE_WITH_FIRE = {"Structure fire", "Vehicle fire", "Wires or tree down", "Gas leak"}
SERVICES = ("police", "fire", "ems")
# The sample hint list vocabulary.example.txt used to have. Whisper read it back into many calls.
OLD_SAMPLE_HINTS = ["Dispatch", "Engine 12", "Medic 4", "Battalion 1", "10-4", "Main Street"]
# Tone-outs read out on Countywide end with the channel: "...Lower Saucon Communications, on TAC 2, 16:32".
DISPATCH = re.compile(r"\brespond (to|for)\b|\byou('re| are) (responding|en route|going)\b|\bcommunications?\b.{0,25}\b(tac|tag|pac|ops?)\b|"
                      r"\b(second|2nd|third) (alarm|alert)", re.IGNORECASE)
# A unit, or every unit on a Tac channel, saying it is done: later calls naming it are about something else.
CLEARED = re.compile(r"\b(available|in service|in quarters|clear(ed)?|10-8|close (it|this) out|"
                     r"back in (service|quarters)|returning)\b", re.IGNORECASE)
# Town clues, for a street name in several towns (MapWorker.clues_for): tone-outs this long before (and after)
# a call, calls just before it on its talkgroup (the rest of the dispatch), and a mile marker this close to
# one of the towns' streets.
TONE_CLUE_BEFORE_S = 120
TONE_CLUE_AFTER_S = 60
CLUE_LOOKBACK_S = 120
MILEPOST_CLUE_M = 3000
# A regional service covers several towns, so its name says nothing about which.
REGIONAL = re.compile(r"\bregional\b", re.IGNORECASE)
# Unit words that are fire or EMS whatever the talkgroup; any other unit on a police talkgroup is a police car.
FIRE_EMS_UNIT_WORDS = {"engine", "medic", "ems", "e-m-s", "ms", "ams", "pms", "mb", "ladder", "truck", "tanker",
                       "rescue", "squad", "ambulance", "chief", "brush", "utility", "qrs", "tower", "battalion"}
# How the town of a place was chosen travels in call_places.heard after this mark (split_heard).
NOTE_MARK = "\n"
ALL_CLEAR = re.compile(r"\ball (the |of the )?(units|apparatus)\b.{0,40}\b(available|clear|cancel)|\bcommand (is )?"
                       r"terminated|\bclose (it|this) out\b|\bterminating command", re.IGNORECASE)


# Radio traffic saying the call was nothing: a 911 call dialed by accident, or no emergency found there.
# Whisper writes 911 several ways ("9-1-1", "nine one one") and "misdial" as one or two words.
_911 = r"(?:9-?1-?1|nine[- ]one[- ]one)"
ACCIDENTAL_DIAL = re.compile(
    r"(?<!not )(?<!n't )(?<!not an )(?<!n't an )\baccidental(?:ly)?\b[\s,]*(?:an? )?"
    r"(?:dial(?:ed|ing|s)?|call(?:ed|ing)?|" + _911 + r"(?: call| hang[- ]?up)?|hang[- ]?up)\b|"
    r"\b(?:pocket|butt|mis)[- ]?dial(?:ed|ing|s)?\b|\bdialed (?:it |" + _911 + r" )?by (?:accident|mistake)\b|"
    r"\b(?:kids?|child|children|juveniles?|toddler)\b.{0,15}\bplaying (?:with|on) (?:the |a |her |his |their )?phone\b",
    re.IGNORECASE)
ACCIDENTAL_ALARM = re.compile(r"(?<!not )\baccidental(?:ly)? (?:alarm |activation|set off|tripped)", re.IGNORECASE)
NO_EMERGENCY = re.compile(
    r"\bnegative (?:on (?:the |an |any )?)?emergenc(?:y|ies)\b|"
    r"\bno (?:emergency|emergencies)\b(?! (?:lights|mode|response|traffic|run|status|operation))|"
    r"\bunfounded\b|\bnothing (?:found|showing) (?:on|at) (?:scene|location)\b",
    re.IGNORECASE)
# "Respond no emergency" is how to drive there, not what was found.
HOW_TO_GO = re.compile(r"\b(?:respond|responding|proceed|proceeding|go|going|run|running|continue|continuing|"
                       r"downgrade|downgraded|en route|enroute|come in)\W+(?:\w+\W+)?$", re.IGNORECASE)


def no_emergency(text: str) -> bool:
    return any(not HOW_TO_GO.search(text[max(0, m.start() - 30):m.start()]) for m in NO_EMERGENCY.finditer(text))


def dismissal(calls: list[dict]) -> str | None:
    """Why an incident is nothing, from what was said about it: "Accidental dial", "Accidental alarm",
    "No emergency" or None. Units say so once they get there ("accidental dial, we'll be clearing"),
    or dispatch does after calling back ("caller states it was a pocket dial")."""
    for c in reversed(calls):
        text = c.get("transcript") or ""
        if ACCIDENTAL_DIAL.search(text):
            return "Accidental dial"
        if ACCIDENTAL_ALARM.search(text):
            return "Accidental alarm"
        if no_emergency(text):
            return "No emergency"
    return None


UNIT = re.compile(r"\b(engine|medic|ems|e-m-s|a?ms|pms|mb\.?|ladder|truck|tanker|rescue|squad|ambulance|chief|"
                  r"brush|utility|qrs|tower|battalion|deputy|car|unit)[\s-]*#?\s*(\d{1,4}(?:[- ]\d{1,2}(?![\d-]))?)\b", re.IGNORECASE)
# A fire unit, as opposed to an EMS one (EMS_UNIT) on a shared Fire / EMS talkgroup.
FIRE_UNIT = re.compile(r"\b(engine|ladder|truck|tanker|tower|brush|squad|battalion|fire)[\s#-]*\d", re.IGNORECASE)
BARE_CALL_SIGN = re.compile(r"(?<![\d:.-])\b(\d{4})\b(?![:.-]\d)")


def units_in(text: str | None) -> set[str]:
    """Units named in a transcript or talker alias: "Engine 4-1" -> {"engine 41"}; four-digit call
    signs also count on their own, so "Medic 2081" and a later "2081 on location" match."""
    units = set()
    for m in UNIT.finditer(text or ""):
        number = re.sub(r"[- ]", "", m.group(2))
        word = m.group(1).lower().rstrip(".")
        # "EMS 27", "MS-27" and "Medic 27" are the same unit.
        word = "medic" if word in ("ems", "e-m-s", "ms", "ams", "pms", "mb") else word
        units.add(f"{word} {number}")
        if len(number) == 4:
            units.add(number)
    # Spoken times were already rewritten as "13:46", which this skips.
    units |= set(BARE_CALL_SIGN.findall(text or ""))
    return units


def highlights(text: str | None) -> list[tuple[int, int]]:
    """Where the words that set an incident's type are in a transcript, for highlighting."""
    spans = sorted(m.span() for pattern, _, _ in NATURES for m in pattern.finditer(text or ""))
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def life_support(text: str | None) -> str | None:
    """"ALS" or "BLS" when the call asks for an ambulance crew of that level."""
    found = [m for m in LIFE_SUPPORT.finditer(text or "")]
    if not found:
        return None
    return "ALS" if any(m.group(1) or (m.group(2) or "").lower() == "advanced" for m in found) else "BLS"


def talkgroup_agency(*names: str | None) -> str | None:
    """fire, ems, police or None from the talkgroup name and group. A "Fire / EMS" talkgroup says
    nothing about which, so it counts as fire only when the calls don't say."""
    text = f" {' '.join(n for n in names if n).lower()} "
    agencies = {agency for agency, words in AGENCY_WORDS.items() if any(word in text for word in words)}
    if agencies == {"fire", "ems"}:
        return "fire-ems"
    return next((a for a in ("police", "fire", "ems") if a in agencies), None)


def classify(calls: list[dict]) -> tuple[str | None, str | None]:
    """(category, nature) of an incident from all its calls, oldest first. Words in the calls beat
    the talkgroup name: a fire nature makes it fire, then anything medical (a medical nature, ALS/BLS,
    an EMS unit) makes it EMS, then a police nature makes it police, then the talkgroups decide."""
    natures, dispatched, categories, levels, ems_units, talkgroups = [], [], set(), [], False, []
    for call in calls:
        nature, category = nature_of(call.get("transcript"))
        if nature:
            natures.append(nature)
            if dispatch_call(call):
                dispatched.append((nature, category))
        if category:
            categories.add(category)
        level = life_support(call.get("transcript"))
        if level:
            levels.append(level)
        ems_units = ems_units or bool(EMS_UNIT.search(call.get("transcript") or ""))
        agency = talkgroup_agency(call.get("talkgroup_label"), call.get("talkgroup_group"))
        if agency:
            talkgroups.append("fire" if agency == "fire-ems" else agency)

    if dispatched:
        # What the dispatcher sent units for beats words in later calls.
        natures = [n for n, _ in dispatched]
        categories = {c for _, c in dispatched if c} or categories
    if "fire" in categories:
        category = "fire"
    elif "ems" in categories or levels or ems_units:
        category = "ems"
    elif "police" in categories:
        category = "police"
    elif talkgroups:
        category = max(dict.fromkeys(talkgroups), key=talkgroups.count)
    else:
        category = None

    if "MVA" in natures:
        nature = "MVA"
    elif natures:
        nature = natures[0]
    elif levels:
        nature = "ALS" if "ALS" in levels else "BLS"
    else:
        nature = None
    return category, nature


def nature_of(text: str | None) -> tuple[str | None, str | None]:
    for pattern, label, category in NATURES:
        if text and pattern.search(text):
            return label, category
    return None, None


def call_services(call: dict) -> set[str]:
    """Which of police, fire and EMS a call is from: the talkgroup says, or on a shared "Fire / EMS"
    talkgroup the call does (an ambulance or ALS/BLS is EMS, an engine or a fire call type is fire)."""
    agency = talkgroup_agency(call.get("talkgroup_label"), call.get("talkgroup_group"))
    if agency in SERVICES:
        return {agency}
    text = call.get("transcript") or ""
    _, category = nature_of(text)
    found = set()
    if category == "ems" or life_support(text) or EMS_UNIT.search(text):
        found.add("ems")
    if category == "fire" or FIRE_UNIT.search(text):
        found.add("fire")
    if agency is None and category == "police":
        found.add("police")
    return found


def services_of(calls: list[dict]) -> list[str]:
    """The services working an incident, in the order police, fire, EMS."""
    found = set().union(*(call_services(c) for c in calls)) if calls else set()
    return [s for s in SERVICES if s in found]


def natures_fit(a: str | None, b: str | None) -> bool:
    """Whether two call types can be one incident worked by different services: a theft and a
    cardiac arrest a block apart are two calls, a house fire and a breathing problem may be one."""
    if not a or not b or a == b or "MVA" in (a, b):
        return True
    categories = {label: category for _, label, category in NATURES}
    ca, cb = categories.get(a), categories.get(b)
    if ca == cb:
        return True     # "Fire alarm" became "Structure fire"; Whisper heard "Medical" as "Unresponsive"
    kinds = {ca: a, cb: b}
    if kinds.keys() == {"fire", "ems"}:
        return kinds["fire"] in FIRE_WITH_EMS or (kinds["fire"] in FIRE_WITH_SICK and kinds["ems"] in SICK)
    if kinds.keys() == {"police", "ems"}:
        return kinds["police"] in POLICE_WITH_EMS
    if kinds.keys() == {"police", "fire"}:
        return kinds["fire"] in POLICE_WITH_FIRE
    return False


def town_of(label: str | None) -> str | None:
    """The town of a place label: "125 Main St, Easton" -> "easton"."""
    parts = (label or "").split(",")
    return parts[-1].strip().lower() if len(parts) > 1 else None


def same_street(a: str | None, b: str | None) -> str | None:
    """A street two place labels share, in the same town, else None."""
    if town_of(a) and town_of(b) and town_of(a) != town_of(b):
        return None
    return next((st for st in street_words(a) if st in street_words(b)), None)


def made_up(text: str | None, vocabulary=()) -> bool:
    """A transcript Whisper probably invented: mostly its prompt words read back ("Dispatch, Engine 12,
    10-8"), one of them over and over ("Main Street, Main Street, Main Street"), or the same few words
    over and over ("Battalion 2, Battalion 2, ...")."""
    if not text:
        return False
    low = text.lower()
    terms = [t.lower() for t in vocabulary if t.strip()]
    pattern = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    if pattern:
        echoed = len(re.findall(rf"(?<!\w)(?:{pattern})(?!\w)", low))
        rest = [w for w in re.findall(r"[a-z']+", re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", " ", low))]
        if echoed >= 3 and len(rest) < 2 * echoed:
            return True
        for a, b in zip(terms, terms[1:]):
            if re.search(rf"(?<!\w){re.escape(a)}\W{{1,3}}{re.escape(b)}(?!\w)", low) and len(rest) < 6:
                return True
    phrases = [re.sub(r"\d+", "#", p).strip() for p in re.split(r"[,.;!?]", low) if p.strip()]
    if len(phrases) >= 4:
        top = max(set(phrases), key=phrases.count)
        if phrases.count(top) >= 3 and phrases.count(top) * 5 >= len(phrases) * 2:
            return True
    return False


def is_dispatch(text: str | None) -> bool:
    """A call sending units to a new call: "respond", ALS/BLS, or a tone-out read out."""
    return bool(text and (DISPATCH.search(text) or life_support(text)))


def by_unit(call: dict) -> bool:
    """A call surely said by a unit (speakers.py): by its radio ID, or by the call sign it gave."""
    return call.get("speaker_kind") == "unit" and (
        call.get("speaker_how") == "radio id" or (call.get("speaker") or "Unit") != "Unit")


def dispatch_call(call: dict) -> bool:
    """is_dispatch, but not for a unit reading back where it was sent ("we'll respond to ...")."""
    return not by_unit(call) and is_dispatch(call.get("transcript"))


SENDING = re.compile(r"\b(respond|responding|dispatch|dispatched|en route to)\b", re.I)


def needs_address_call(call: dict) -> bool:
    """A dispatch for "Needs an address": dispatch_call, or a call sending units ("respond") that names
    what it is for ("fire alarm"), not said by a unit."""
    if dispatch_call(call):
        return True
    text = call.get("transcript") or ""
    return not by_unit(call) and bool(SENDING.search(text)) and nature_of(text)[0] is not None


def talker(call: dict) -> str:
    """Who said a call, for units_in: the talker alias, and the unit speakers.py found ("17-81" -> "1781")."""
    unit = re.sub(r"(?<=\d)-(?=\d)", "", call.get("speaker") or "") if call.get("speaker_kind") == "unit" else ""
    return f"{call.get('talker_alias') or ''} {unit}".strip()


def _channel(m: re.Match) -> str:
    word = m.group(1).lower().replace(" ", "")
    return f"{CHANNEL_NAMES.get(word, 'Tac')} {m.group(2)}{(m.group(3) or '').upper()}"


def channels_in(text: str | None) -> list[str]:
    """The channels a transcript names, in order: "Response on TAC-2A, Fireground, TAC-2" -> ["Tac 2A",
    "Tac 2"]. A Fireground channel named next to a Tac channel is dropped: here those are the Tac channels."""
    found = list(dict.fromkeys(_channel(m) for m in CHANNEL.finditer(text or "")))
    if any(not ch.startswith("Fireground") for ch in found):
        found = [ch for ch in found if not ch.startswith("Fireground")]
    return found


def channel_in(text: str | None) -> str | None:
    """The last channel a transcript names: "switch to Tac 2" -> "Tac 2"."""
    found = channels_in(text)
    return found[-1] if found else None


def talkgroup_channel(label: str | None) -> str | None:
    """The channel a talkgroup is: "Norco Tac 2A" -> "Tac 2A"."""
    m = TALKGROUP_CHANNEL.search(label or "")
    return _channel(m) if m else None


def channel_of(calls: list[dict], followed=lambda channel: True) -> tuple[str | None, int | None]:
    """(channels, when) an incident is worked on: the channels its latest dispatch names ("Tac 2A, Tac 2"),
    else the latest call naming any, else the first followed channel (a Tac channel) one of its calls is on."""
    named = [(", ".join(chs), c["call_time"], dispatch_call(c))
             for c in calls if (chs := channels_in(c.get("transcript")))]
    dispatched = [n for n in named if n[2]]
    if dispatched or named:
        return (dispatched or named)[-1][:2]
    on = [(ch, c["call_time"]) for c in calls if (ch := talkgroup_channel(c.get("talkgroup_label"))) and followed(ch)]
    return on[0] if on else (None, None)


def talkgroup_context(call: dict) -> str:
    """The talkgroup's name and group, for Gazetteer.find's context ("Bethlehem PD Police")."""
    return " ".join(filter(None, (call.get("talkgroup_label"), call.get("talkgroup_group"))))


def street_words(label: str | None) -> list[str]:
    """The street names of an incident's place, as words(): "N 3rd St & Main St, Easton" ->
    ["n 3rd st", "main st"]. Only names of two words or more, so "Main" alone never matches."""
    streets = []
    for part in re.split(r"\s*&\s*|\s+and\s+", (label or "").split(",")[0]):
        ws = [w for w in words(part) if not w.isdigit()]
        if len(ws) >= 2:
            streets.append(" ".join(ws))
    return streets


def split_heard(heard: str | None) -> tuple[str | None, str | None]:
    """call_places.heard -> (the words heard, how the town was chosen or None)."""
    if not heard or NOTE_MARK not in heard:
        return heard, None
    words_heard, note = heard.split(NOTE_MARK, 1)
    return words_heard, note or None


def with_note(heard: str | None, note: str | None) -> str | None:
    return f"{heard or ''}{NOTE_MARK}{note}" if note else heard


def distance_m(lat1, lon1, lat2, lon2) -> float:
    dx = (lon2 - lon1) * 111_320 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 110_574
    return math.hypot(dx, dy)


class MapWorker:
    def __init__(self, config: Config, db: Database, gazetteer: Gazetteer, geocoder: Geocoder | None,
                 addresses=None):
        self.config = config
        self.db = db
        self.gazetteer = gazetteer
        self.geocoder = geocoder
        # House-number ranges (address_fix.AddressBook), or None.
        self.addresses = addresses
        self._queue: "queue.Queue[int | None]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="incident-map", daemon=True)
        self._stopping = threading.Event()
        self._backlog_loaded = False
        # Calls to place again, oldest first, taken only when no new call is waiting (BACKLOG_REST): those of the
        # last [map] rebuild_days, then older ones that were never placed.
        self._backlog: collections.deque[int] = collections.deque()
        self._older: collections.deque[int] = collections.deque()
        # Which of the two the call in hand came from ("backlog" or "older"), or None.
        self._doing: str | None = None
        # Counts rebuilds: a call taken before one is left to the new backlog.
        self._generation = 0
        # New calls placed ahead of the backlog that found nothing to join, and how new a call may be to count
        # (the newest backlog call, plus the join windows): looked at again once the backlog is done, as the
        # incident they belong to may only have been placed then.
        self._revisit: set[int] = set()
        self._revisit_until: int | None = None
        # Never-placed calls just before the window are placed after the calls just after it: calls of the
        # backlog in this span (from, to) that found nothing (_edge_none) are looked at again once the older ones
        # are done. None when no older call waits that close to the window.
        self._edge: tuple[int, int] | None = None
        self._edge_none: set[int] = set()
        # Units and channels a stream heard that a stream further back in time must hear when it gets that far,
        # oldest first: (time, call id, 0 for _claims or 1 for _released, key, entry).
        self._heard: dict[str, list] = {"live": [], "backlog": []}
        # What each call of the call log did to units and channels (_said), by call id, with what it was worked
        # out from: each backlog call looks back over the calls just before it, so most are seen many times.
        self._said_cache: dict[int, tuple[tuple, list]] = {}
        # Per stream, the time from which _hear_log has not yet heard the call log: up to there, its state has
        # every call looked at before (and the calls it placed since). None: nothing heard yet.
        self._log_upto: dict[str, int | None] = {"backlog": None, "older": None}
        self._rest_until = 0.0
        self.backlog_rest = BACKLOG_REST
        self.busy_pause_s = BUSY_PAUSE_S
        # Whether the radio is busy, so the catch-up rests longer.
        self.busy = db.transcriptions_waiting
        # A rebuild in progress, and the street lists it started with (rebuild()).
        self._rebuilding = False
        self._rebuild_stamp = None
        # Where the last rebuild cleared the map from, for loading its backlog (None: the last rebuild_days).
        self._load_since: int | None = None
        # Calls placed again after a restart or a rebuild (progress.py; the server shares one).
        self.progress = Progress()
        # Called with (call id, incident id, call) after a call is placed (phone alerts listen here).
        self.on_placed = None
        # Called with (call, incident id or None) once each call has been looked at.
        self.on_done = None
        # Called with the ids of incidents whose calls the user changed by hand.
        self.on_changed = None
        # Whisper's prompt: on unclear audio it repeats these words back ("Dispatch, Engine 12, Main Street").
        # The old sample hint list too, since calls already in the log were transcribed with it.
        self.vocabulary = load_vocabulary(config.vocabulary_path)
        self.echo_lists = [self.vocabulary, OLD_SAMPLE_HINTS]
        # codes.csv's station and police department lists, for town clues; read the first time one is needed.
        self._codebook: CodeBook | None = None
        self._codebook_read = False
        # Channel -> (time, incident id or None) of the latest call sending an incident there, placed or not.
        # Unit -> (when it last said it was available or was sent to a call, the incident it was sent to).
        # One pair for each stream of calls, each heard in time order: new calls, the backlog and the older
        # calls; process() reads the pair of the call in hand (_claims, _released).
        self._states: dict[str, tuple[dict, dict]] = {"live": ({}, {}), "backlog": ({}, {}), "older": ({}, {})}
        self._claims, self._released = self._states["live"]
        # Hand edits from the map page and the worker thread take turns.
        self.lock = threading.RLock()

    def start(self):
        if self.db.map_outdated():
            # An update changed how calls are placed (db.MAP_VERSION).
            log.info("Incident map: placing calls again, as an update changed how they are placed")
            self.rebuild()
        self._load_backlog()
        self._thread.start()

    def stop(self, timeout: float = 10) -> bool:
        """Finishes the call in hand and stops. Calls still waiting are left: they keep no map status in the
        call log, so the next start places them (calls_to_map). True once the thread has ended."""
        self._stopping.set()
        left = len(self._backlog) + len(self._older)
        self._backlog.clear()
        self._older.clear()
        while True:
            try:
                call_id = self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
            left += call_id is not None and call_id != _WAKE
        for key, title in ((BACKLOG_JOB, "Placing calls on the map"), (OLDER_JOB, "Placing older calls on the map")):
            job = self.progress.get(key)
            if job and not job["finished"]:
                if job["total"] >= MIN_JOB_ITEMS:
                    log.info("%s: stopped at %s / %s; the rest are placed at the next start",
                             title, f"{job['done']:,}", f"{job['total']:,}")
                # Ends the job: the calls left are no longer being worked on.
                self.progress.start(key, title, [])
        if left:
            log.info("Incident map: %d calls left for the next start", left)
        self._queue.put(None)
        if self._thread.ident is None:
            self._leave_pending()
            return True
        # The thread leaves the calls waiting to be looked at again itself, after the call in hand (_run).
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Incident map: still busy %g s after being asked to stop; the calls waiting to be looked "
                        "at again are left for the next start once the call in hand is done", timeout)
            return False
        return True

    def submit(self, call_id: int):
        self._queue.put(call_id)

    def queue_size(self) -> int:
        return self._queue.qsize() + len(self._backlog) + len(self._older)

    def wait_idle(self, timeout: float = 30) -> bool:
        """Test helper: waits until the queue is drained."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (self._queue.unfinished_tasks == 0 and not self._backlog and not self._older
                    and self._doing is None):
                return True
            time.sleep(0.05)
        return False

    def rebuild(self) -> str:
        """Places the calls of the last [map] rebuild_days again (0: all of them), e.g. after the street list
        changed. Older incidents stay as they are, and fixes made by hand are kept. Asked again while a
        rebuild is still going with the same street list, that one goes on where it is ("running"); with a
        changed list it starts over ("started")."""
        stamp = self._street_stamp()
        with self.lock:
            if self._rebuilding and (self._backlog or self._doing == "backlog") and stamp == self._rebuild_stamp:
                log.info("Incident map: already placing calls again with this street list; it goes on")
                return "running"
            since = self.db.clear_map(self._window_start())
            # One step under the lock, so the worker never sees the backlog empty half way (_finish).
            self._generation += 1
            self._backlog.clear()
            self._older.clear()
            self._revisit.clear()
            self._edge = None
            self._edge_none.clear()
            for events in self._heard.values():
                events.clear()
            # Units and channels heard before belong to the old incidents; the calls are heard again in order.
            for claims, released in self._states.values():
                claims.clear()
                released.clear()
            self._log_upto = dict.fromkeys(self._log_upto)
            self._rebuilding, self._rebuild_stamp = True, stamp
            self._backlog_loaded = False
            self._load_since = since
            log.info("Incident map: placing calls again %s", "from " + time.strftime(
                "%Y-%m-%d %H:%M", time.localtime(since)) if since is not None else "(all of them)")
            self._load_backlog()
        return "started"

    def _span(self) -> int:
        # How far apart in time calls may be and still be joined.
        return max(self.config.map.incident_window_minutes, self.config.map.channel_window_minutes) * 60

    def _window_start(self) -> int | None:
        days = self.config.map.rebuild_days
        return int(time.time() - days * 86400) if days > 0 else None

    def _street_stamp(self):
        # The street list files as last loaded (addresses.Gazetteer).
        return getattr(self.gazetteer, "_stamp", None)

    def _load_backlog(self):
        """Queues the calls the map hasn't looked at: those from where the last rebuild cleared the map (else the
        last [map] rebuild_days) first, then older ones, which only wait for the newer ones (never lost)."""
        # Calls from before the street list existed wait until it does.
        if self._backlog_loaded or not self.gazetteer.loaded:
            return
        with self.lock:
            if self._backlog_loaded:
                return
            self._backlog_loaded = True
            since = self._load_since if self._load_since is not None else self._window_start()
            self._load_since = None
            recent = self.db.calls_to_map(since=since)
            older = self.db.calls_to_map(before=since) if since is not None else []
            self.progress.start(BACKLOG_JOB, "Placing calls on the map", recent)
            self.progress.start(OLDER_JOB, "Placing older calls on the map", older)
            self._backlog.extend(recent)
            self._older.extend(older)
            span = self._span()
            self._revisit_until = int(time.time()) + span
            # Only older calls this close to the window can change what the recent calls just after it join.
            near = bool(older) and bool(self.db.calls_to_map(since=since - span, before=since))
            self._edge = (since, since + span) if near else None
            self._edge_none.clear()
            if recent or older:
                self._queue.put(_WAKE)

    def _next(self) -> tuple[int | None, str | None, int]:
        """The next call: a new one if any is waiting, else one to place again once the rest is over.
        Returns (call id, the backlog it came from or None, the rebuild it was queued by)."""
        while True:
            if not (self._backlog or self._older) or self._stopping.is_set():
                return self._queue.get(), None, self._generation
            try:
                wait = self._rest_until - time.monotonic()
                return (self._queue.get(timeout=wait) if wait > 0 else self._queue.get_nowait()), None, 0
            except queue.Empty:
                pass
            generation = self._generation
            for stream, calls in (("backlog", self._backlog), ("older", self._older)):
                self._doing = stream
                try:
                    return calls.popleft(), stream, generation
                except IndexError:      # emptied by stop() or rebuild() just now
                    self._doing = None

    def _rest(self, spent: float):
        pause = spent * self.backlog_rest
        try:
            if self.busy_pause_s and self.busy():
                pause = max(pause, self.busy_pause_s)
        except Exception:
            log.debug("Incident map: could not tell whether Whisper is busy", exc_info=True)
        self._rest_until = time.monotonic() + pause

    def _place(self, call_id: int, stream: str | None = None, generation: int | None = None):
        """Places one call: a new one (stream None), or one from the backlog ("backlog", "older")."""
        with self.lock:
            if stream:
                if generation is not None and generation != self._generation:
                    return      # a rebuild since queued it again, in order
                call = self.db.get_call(call_id)
                if call is None or call["map_status"] is not None:
                    return      # placed as a new call meanwhile (it came in just before a rebuild)
                self._catch_up(stream, call_id, call["call_time"])
                self._hear_log(stream, call)
            name = stream or "live"
            claims, released = self._claims, self._released = self._states[name]
            record = (self._backlog or self._doing == "backlog") if name == "live" else (
                name == "backlog" and self._edge is not None)
            before = (dict(claims), dict(released)) if record else None
            try:
                self.process(call_id)
            finally:
                self._claims, self._released = self._states["live"]
            if before is not None:
                self._record(name, call_id, before)
            if (stream == "backlog" and self._edge is not None
                    and self._edge[0] <= call["call_time"] <= self._edge[1]
                    and self.db.map_statuses([call_id]).get(call_id) == "none"):
                self._edge_none.add(call_id)
            if stream is None and (self._backlog or self._doing == "backlog"):
                call = self.db.get_call(call_id) or {}
                if (self._revisit_until is not None and (call.get("call_time") or 0) <= self._revisit_until
                        and call.get("map_status") == "none"):
                    self._revisit.add(call_id)

    def _record(self, stream: str, call_id: int, before: tuple[dict, dict]):
        """Notes what placing a call changed in its stream's units and channels, for the stream behind it."""
        until = self._edge[1] if stream == "backlog" and self._edge else None
        for kind, (now, was) in enumerate(zip(self._states[stream], before)):
            for key, entry in now.items():
                if was.get(key) != entry and (until is None or entry[0] <= until):
                    bisect.insort(self._heard[stream], (entry[0], call_id, kind, key, entry),
                                  key=lambda e: (e[0], e[1]))

    def _hear_log(self, stream: str, call: dict):
        """Before a call taken from the call log: what the calls already looked at in the join span before it
        did to units and channels (process()), as placing in time order would have heard. Those were placed by
        an earlier run (before a restart), by another stream, or by this one (heard again, the same)."""
        t, own = call["call_time"], (call["call_time"], call["id"])
        start = t - self._span()
        upto = self._log_upto.get(stream)
        if upto is not None and start <= upto <= t:
            start = upto        # the calls before were heard for the stream's last call (the hour overlaps)
        self._log_upto[stream] = t
        states = self._states[stream]
        cache = self._said_cache
        if len(cache) > SAID_CACHE:
            cache.clear()
        for other in self.db.placed_calls_between(start, t):
            if (other["call_time"], other["id"]) >= own:
                continue
            basis = tuple(other.values())
            known = cache.get(other["id"])
            if known is None or known[0] != basis:
                known = cache[other["id"]] = (basis, self._said(other))
            for kind, key, entry in known[1]:
                seen = states[kind].get(key)
                if seen is None or entry[0] >= seen[0]:
                    states[kind][key] = entry

    @staticmethod
    def _said(call: dict) -> list[tuple[int, str, tuple]]:
        """What placing a call did to units and channels, as (0 for _claims or 1 for _released, key, entry):
        process() and follow_channel(), from the call log. incident_id is the incident the call is on, joined_by
        how it joined one."""
        text = call["transcript"] or ""
        t = call["call_time"]
        found = []
        dispatch = dispatch_call(call)
        if dispatch or CLEARED.search(text):
            keep = call["incident_id"] if dispatch else None
            found += [(1, unit, (t, keep)) for unit in units_in(text) | units_in(talker(call))]
        if dispatch:
            found += [(0, channel, (t, call["incident_id"])) for channel in channels_in(text)]
        elif call["joined_by"] == "channel" and ALL_CLEAR.search(text):
            channel = talkgroup_channel(call["talkgroup_label"])
            if channel:
                found.append((0, channel, (t, None)))
        return found

    def _catch_up(self, stream: str, call_id: int, t: int):
        """Before a call of a stream further back in time: what the stream ahead of it heard up to then."""
        events = self._heard.get(_HEARS.get(stream, ""))
        if not events:
            return
        states = self._states[stream]
        while events and events[0][0] <= t:
            _, owner, kind, key, entry = events.pop(0)
            if owner == call_id:
                continue        # the call itself is heard again now
            seen = states[kind].get(key)
            if seen is None or entry[0] >= seen[0]:
                states[kind][key] = entry

    def _finish(self, stream: str, generation: int | None):
        """After a backlog call: once the backlog is done, new calls placed ahead of it that found nothing are
        looked at again (in order, after it), then what it heard is handed on to the new calls."""
        with self.lock:
            if generation is not None and generation != self._generation:
                return
            if stream == "older":
                if not self._older:
                    self._finish_older()
                return
            if stream != "backlog" or self._backlog:
                return
            statuses = self.db.map_statuses(sorted(self._revisit))
            self._revisit.clear()
            again = sorted(c for c, status in statuses.items() if status == "none")
            if again:
                for call_id in again:
                    self.db.set_map_status(call_id, None)
                self._backlog.extend(again)
                return
            for mine, theirs in zip(self._states["live"], self._states["backlog"]):
                for key, seen in theirs.items():
                    if key not in mine or seen[0] > mine[key][0]:
                        mine[key] = seen
                theirs.clear()
            self._log_upto["backlog"] = None
            self._heard["live"].clear()
            self._rebuilding = False
            self._revisit_until = None

    def _finish_older(self):
        """Once the older calls are done: the backlog's calls just after them that found nothing are looked at
        again, after them, as what they belong to may only have been placed now."""
        again = self._edge_calls()
        self._edge = None
        self._edge_none.clear()
        if again:
            for call_id in again:
                self.db.set_map_status(call_id, None)
            self._older.extend(again)
            return
        self._heard["backlog"].clear()

    def _edge_calls(self) -> list[int]:
        """Calls this run's backlog placed just after the window line that found nothing, while the older calls
        before the line are not all placed yet. Calls an earlier run placed there are left as they are."""
        if self._edge is None or not self._edge_none:
            return []
        statuses = self.db.map_statuses(sorted(self._edge_none))
        return sorted(c for c, status in statuses.items() if status == "none")

    def _forget_pending(self):
        """On stop: calls waiting to be looked at again go back to not looked at, so the next start does it
        (with older calls still left, those of the backlog just after them too)."""
        with self.lock:
            pending = set(self._revisit) | set(self._edge_calls())
            statuses = self.db.map_statuses(sorted(pending)) if pending else {}
            for call_id, status in sorted(statuses.items()):
                if status == "none":
                    self.db.set_map_status(call_id, None)
            self._revisit.clear()
            self._edge_none.clear()

    def _leave_pending(self):
        try:
            self._forget_pending()
        except Exception:
            log.exception("Incident map: could not leave the calls to look at again for the next start")

    def _run(self):
        while True:
            call_id, stream, generation = self._next()
            if call_id is None or self._stopping.is_set():
                # Stopping: no new call is started (one left here is placed at the next start).
                if stream:
                    self._doing = None
                else:
                    self._queue.task_done()
                if call_id is None:
                    # Asked to stop (stop() put None last). Done here, after the call in hand, so the calls
                    # waiting to be looked at again are kept even when stop() gave up waiting; the call log
                    # stays open while this thread runs (server.py closes it only once every worker ended).
                    self._leave_pending()
                    return
                continue
            if call_id == _WAKE:
                self._queue.task_done()
                continue
            started = time.monotonic()
            try:
                self.gazetteer.reload_if_changed()
                self._load_backlog()
                self._place(call_id, stream, generation)
            except Exception:
                log.exception("Incident map: call %s failed", call_id)
            finally:
                self.progress.step(BACKLOG_JOB, call_id)
                self.progress.step(OLDER_JOB, call_id)
                if stream:
                    self._rest(time.monotonic() - started)
                    try:
                        self._finish(stream, generation)
                    except Exception:
                        log.exception("Incident map: could not finish the backlog")
                    self._doing = None
                else:
                    self._queue.task_done()

    def process(self, call_id: int):
        if not self.gazetteer.loaded:
            return
        call = self.db.get_call(call_id)
        if call is None or call["status"] != "done":
            return
        if call.get("air"):
            self.db.set_map_status(call_id, "aviation")     # airport and helicopter radio (aviation.py)
            return
        try:
            self._process(call)
            if self.on_done:
                self.on_done(call, self.db.incident_of_call(call_id))
        finally:
            text = call["transcript"] or ""
            if dispatch_call(call) or CLEARED.search(text):
                # Sent to a new call, or done: units named here are free of their earlier incidents.
                keep = self.db.incident_of_call(call_id) if dispatch_call(call) else None
                for unit in units_in(text) | units_in(talker(call)):
                    self._released[unit] = (call["call_time"], keep)
            if dispatch_call(call):
                incident_id = self.db.incident_of_call(call_id)
                for channel in channels_in(call["transcript"]):
                    self._claims[channel] = (call["call_time"], incident_id)

    def _process(self, call: dict):
        call_id = call["id"]
        edit = self.db.map_edit(call_id)
        if edit and edit["anchor_call_id"] is None:
            self.db.set_map_status(call_id, "removed")      # taken off the map by hand
            return
        if not edit and any(made_up(call["transcript"], terms) for terms in self.echo_lists):
            self.db.set_map_status(call_id, "noise")
            return
        context = talkgroup_context(call)
        # Clues are gathered only for a street name in several towns that nothing in the call settled.
        found = self.gazetteer.find(call["transcript"], context, lambda f: self.clues_for(call, f))
        point, precision = self.place(found, call["call_time"]) if found else (None, None)
        place = None
        if found:
            place = {"call_id": call_id, "kind": found.kind, "label": found.label, "precision": precision,
                     "heard": with_note(found.heard, self.town_note(found, point))}
        if edit:
            self.apply_edit(call, edit, place, point)
            return
        if point is None:
            if self.join_without_place(call):
                self.db.set_map_status(call_id, "follow-up")
                return
            if place is None:
                self.db.set_map_status(call_id, "none")
                return
            self.db.add_call_place(place)
            self.db.set_map_status(call_id, "unplaced")
            log.info("Incident map: call %d mentions %s but it could not be placed", call_id, found.label)
            return
        place["lat"], place["lon"] = point
        place["incident_id"] = self.assign(call, found, point, precision)
        self.db.add_call_place(place)
        self.reclassify(place["incident_id"])
        self.db.set_map_status(call_id, "placed")
        log.info("Incident map: call %d at %s (%s)", call_id, found.label, precision)
        if self.on_placed:
            self.on_placed(call_id, place["incident_id"], call)

    # ---- town clues: which town a street name in several towns is in

    @property
    def codebook(self) -> CodeBook | None:
        if not self._codebook_read:
            self._codebook_read = True
            path = self.config.codes_path
            self._codebook = CodeBook(path) if path else None
        return self._codebook

    @codebook.setter
    def codebook(self, codebook: CodeBook | None):
        self._codebook, self._codebook_read = codebook, True

    def town_clues(self, call: dict, tones: bool = True) -> dict[str, str]:
        """Towns a call points to, {town key: evidence}: the stations of the fire and EMS units it names
        ("Engine 5011" -> station 50 -> "Nazareth Fire/EMS" -> nazareth; a bare "5011" too, unless it is a
        house number), police cars by their department on a police talkgroup, and with `tones` the tone-outs
        just before a fire or EMS call ("tone-out Fire 10"). A station named for no town on the map, or a
        regional one, gives nothing."""
        text = call.get("transcript") or ""
        agency = talkgroup_agency(call.get("talkgroup_label"), call.get("talkgroup_group"))
        police = agency == "police"
        clues: dict[str, str] = {}

        def add(key, evidence):
            if key and key not in clues:
                clues[key] = evidence

        named = []
        for source in (text, talker(call)):
            for m in UNIT.finditer(source):
                if source is text:
                    named.append(m.span())
                number = re.sub(r"[- ]", "", m.group(2))
                word = m.group(1).lower().rstrip(".")
                if len(number) == 4:
                    add(self._home_town(number, police and word not in FIRE_EMS_UNIT_WORDS), m.group(0))
        bare = [m for m in BARE_CALL_SIGN.finditer(text)
                if not any(start <= m.start() < end for start, end in named)]
        if bare:
            numbers = read_numbers(text, self._street_at)
            for m in bare:
                if not not_unit(numbers, m.start(1), m.end(1)):
                    add(self._home_town(m.group(1), police), f"unit {m.group(1)}")
        if tones and not police and (agency in ("fire", "ems", "fire-ems")
                                     or call_services(call) & {"fire", "ems"}):
            t = call["call_time"]
            pages = self.db.pages(since=t - TONE_CLUE_BEFORE_S, until=t + TONE_CLUE_AFTER_S, limit=10)
            for page in reversed(pages):        # oldest first
                if page.get("label"):
                    add(self._page_town(page["label"]), f"tone-out {page['label']}")
        return clues

    def clues_for(self, call: dict, found: Found) -> dict[str, str]:
        """Town clues for a call whose street is in several towns (found.candidates): its own (town_clues),
        and only when none of those is for one of the street's towns, those of the calls just before it on
        its talkgroup (the rest of the dispatch, and a mile marker named there), and only when none of those
        is either, a recent incident on the map on that street in one of them.

        The rest of the dispatch ends at the nearest earlier call that names another place (a dispatch before
        this one, whose units went there); an earlier call already on an incident elsewhere is skipped."""
        keys = {town_key(t) for t in found.candidates}
        clues = self.town_clues(call)
        if keys & clues.keys():
            return clues        # the call's own units: what was said before can't cancel them
        streets = set(street_words(found.label))
        t = call["call_time"]
        earlier = [c for c in self.db.transcripts_between(t - CLUE_LOOKBACK_S, t + 1)
                   if c["id"] != call["id"] and c["talkgroup"] == call.get("talkgroup")
                   and (c["call_time"], c["id"]) < (t, call["id"])]
        for brief in reversed(earlier):     # nearest first
            # The whole row: its talkgroup group (a police talkgroup named only by its group), talker alias.
            other = self.db.get_call(brief["id"]) or {**brief, "talkgroup_group": call.get("talkgroup_group")}
            named = self.gazetteer.find(other["transcript"], talkgroup_context(other))
            if named and named.kind != "milepost" and not streets & set(street_words(named.label)):
                break       # an earlier dispatch to another place
            if self._on_incident_elsewhere(other["id"], streets):
                continue
            for key, evidence in self.town_clues(other, tones=False).items():
                clues.setdefault(key, evidence)
            milepost = self.gazetteer.milepost_in(other["transcript"])
            if milepost and milepost.points:
                town = self.gazetteer.nearest_town(found, *milepost.points[0], within_m=MILEPOST_CLUE_M)
                if town:
                    clues.setdefault(town_key(town), f"mile marker {milepost.label}")
        if keys & clues.keys():
            return clues
        if streets:
            window = self.config.map.incident_window_minutes * 60
            for incident in self.db.nearby_incidents(t - window, t + 60):
                label = incident["label"] or ""
                town = label.rsplit(",", 1)[1].strip() if "," in label else ""
                if not town or "/" in town:
                    continue
                key = town_key(town)
                if key in keys and streets & set(street_words(label)):
                    clues.setdefault(key, f"incident at {label}")
        return clues

    def town_note(self, found: Found, point: tuple[float, float] | None) -> str | None:
        """How the town of a found place was chosen, for the map: "town from Engine 5011", "guessed
        Nazareth; Main Street is also in Bethlehem", "Main Street is in Bethlehem, Nazareth; town not known",
        or None when the call named the town (or the street is in one town)."""
        if found.town_how:
            return f"town from {found.town_how}"
        if not found.candidates:
            return None
        if found.kind == "address" and found.streets:
            name = found.streets[0].name
        else:
            name = found.label.rsplit(", ", 1)[0] if found.kind == "landmark" else found.label.split(",")[0]
        guess = self.gazetteer.nearest_town(found, *point) if point else None
        if guess:
            return f"guessed {guess}; {name} is also in {_towns_text([t for t in found.candidates if t != guess])}"
        return f"{name} is in {_towns_text(found.candidates)}; town not known"

    def _on_incident_elsewhere(self, call_id: int, streets: set[str]) -> bool:
        """The call is on an incident on the map that is on none of these streets ("Engine 5011 on scene"
        joined to an earlier fire): its units are there, not here."""
        incident_id = self.db.incident_of_call(call_id)
        if incident_id is None:
            return False
        incident = self.db.get_incident(incident_id)
        return bool(incident) and not streets & set(street_words(incident.get("label")))

    def _home_town(self, call_sign: str, police: bool) -> str | None:
        codebook = self.codebook
        name = codebook.home_of(call_sign, police) if codebook else None
        if not name or REGIONAL.search(name):
            return None
        return self.gazetteer.town_named(name)

    def _page_town(self, label: str) -> str | None:
        """The town a tone-out's name points to: its station ("Fire 10"), or a town it names."""
        m = re.search(r"\b(\d{1,2})\b", label)
        codebook = self.codebook
        name = codebook.station_name(m.group(1)) if m and codebook else None
        name = name or label
        return None if REGIONAL.search(name) else self.gazetteer.town_named(name)

    def _street_at(self, text: str, position: int) -> bool:
        """A street on the map starts there (with or without "Street"): the number before it is a house number."""
        if position >= len(text) or not (text[position].isupper() or text[position].isdigit()):
            return False
        mentions = self.gazetteer.mentions(words(text[position:position + 60]))
        return bool(mentions) and mentions[0].start == 0

    def join_without_place(self, call: dict) -> bool:
        """Joins a call that names no place to an incident: by a unit it names, then by the Tac
        channel it is on, then by a street of an incident it names. A new dispatch is a new call, even
        when its place can't be found, unless it sends another service to an incident on a street it names.
        Returns True when it joined one."""
        if dispatch_call(call):
            return self.follow_dispatch(call)
        return self.follow_up(call) or self.follow_channel(call) or self.follow_street(call)

    def follow_up(self, call: dict) -> bool:
        """Joins a call that names no place ("Engine 2011 on scene") to the recent incident a unit
        it names, or the unit that said it, already appears in. Returns True when it joined one."""
        if not (call["transcript"] or "").strip():
            return False    # a radio keyed up with no words says nothing about where it is
        units = units_in(call["transcript"]) | units_in(talker(call))
        if not units:
            return False
        t = call["call_time"]
        window = self.config.map.incident_window_minutes * 60
        for incident in self.db.nearby_incidents(t - window, t + 60):   # most recent first
            if incident["id"] == call.get("incident_id"):
                continue
            seen: dict[str, int] = {}     # unit -> its latest call in this incident
            for other in self.db.incident_calls_brief(incident["id"]):
                for unit in units_in(other["transcript"]) | units_in(talker(other)):
                    seen[unit] = other["call_time"]
            # A unit that went available, or was sent elsewhere, since is no longer at this incident.
            shared = {u for u in units & seen.keys() if not self._moved_on(u, seen[u], incident["id"])}
            if not shared:
                continue
            # Name the unit the call said out loud rather than its radio's alias.
            spoken = shared & units_in(call["transcript"])
            unit = max(spoken or shared, key=lambda u: (len(u), u))
            self._join(call, incident, "follow-up", unit, unit.title())
            return True
        return False

    def _moved_on(self, unit: str, last_seen: int, incident_id: int) -> bool:
        """Whether a unit was sent to another call, or went available, since its latest call here."""
        released = self._released.get(unit)
        return bool(released and released[0] >= last_seen and released[1] != incident_id)

    def follow_channel(self, call: dict) -> bool:
        """Joins a call on a Tac channel to the incident that was last moved to that channel."""
        channel = talkgroup_channel(call["talkgroup_label"])
        if channel is None or not self._followed(channel):
            return False
        t = call["call_time"]
        window = self.config.map.channel_window_minutes * 60
        moved = [i for i in self.db.nearby_incidents(t - window, t + 60)
                 if channel in (i["channel"] or "").split(", ") and (i["channel_time"] or 0) <= t + 60]
        if not moved:
            return False
        incident = max(moved, key=lambda i: i["channel_time"] or 0)
        claim = self._claims.get(channel)
        if claim and claim[0] > (incident["channel_time"] or 0) and claim[1] != incident["id"]:
            return False    # since then a call the map couldn't place was sent to that channel
        self._join(call, incident, "channel", channel.lower(), channel)
        if ALL_CLEAR.search(call["transcript"] or ""):
            self._claims[channel] = (t, None)     # everyone is done: later calls here are something else
        return True

    def follow_street(self, call: dict) -> bool:
        """Joins a call that names a street of exactly one incident from the last few minutes
        ("on scene, staging on Center Street")."""
        text = f" {' '.join(words(call['transcript'] or ''))} "
        t = call["call_time"]
        matches = []
        for incident in self.db.nearby_incidents(t - STREET_JOIN_S, t + 60):
            streets = street_words(incident["label"])
            if streets and any(f" {street} " in text for street in streets):
                matches.append(incident)
        if len(matches) != 1:
            return False
        street = next(st for st in street_words(matches[0]["label"]) if f" {st} " in text)
        self._join(call, matches[0], "same-street", street, matches[0]["label"])
        return True

    def another_service(self, call: dict, incident: dict) -> bool:
        """Whether a dispatch sends a service an incident doesn't have yet to it, soon after its latest
        call, for a call type that goes with the incident's ("Medic 2081 respond for a burn" to a house fire)."""
        t = call["call_time"]
        if not -60 <= t - incident["last_time"] <= OTHER_SERVICE_S:
            return False
        if not natures_fit(nature_of(call["transcript"])[0], incident["nature"]):
            return False
        mine = call_services(call)
        return bool(mine - set(services_of(self.db.incident_calls_brief(incident["id"]))))

    def follow_dispatch(self, call: dict) -> bool:
        """Joins a dispatch the map couldn't place to the one recent incident on a street it names that
        it sends another service to."""
        text = f" {' '.join(words(call['transcript'] or ''))} "
        t = call["call_time"]
        matches = []
        for incident in self.db.nearby_incidents(t - OTHER_SERVICE_S, t + 60):
            street = next((st for st in street_words(incident["label"]) if f" {st} " in text), None)
            if street and self.another_service(call, incident):
                matches.append((incident, street))
        if len(matches) != 1:
            return False
        incident, street = matches[0]
        self._join(call, incident, "other-service", street, incident["label"])
        return True

    def _followed(self, channel: str) -> bool:
        kinds = [k.strip().lower() for k in self.config.map.follow_channels]
        return channel.split()[0].lower() in kinds

    def _join(self, call: dict, incident: dict, kind: str, heard: str | None, label: str):
        """Adds a call that names no place to an incident."""
        t = call["call_time"]
        self.db.add_call_place({"call_id": call["id"], "incident_id": incident["id"], "kind": kind,
                                "heard": heard, "label": label, "precision": kind})
        self.db.update_incident(incident["id"], first_time=min(incident["first_time"], t),
                                last_time=max(incident["last_time"], t))
        self.reclassify(incident["id"])
        log.info("Incident map: call %d joins incident %d (%s: %s)", call["id"], incident["id"], kind, label)
        if self.on_placed:
            self.on_placed(call["id"], incident["id"], call)

    def reclassify(self, incident_id: int):
        """Works out an incident's category, nature and channel again from all of its calls."""
        calls = self.db.incident_calls_brief(incident_id)
        category, nature = classify(calls)
        if category is None and calls and self.db.pages(since=calls[0]["call_time"] - 600,
                                                        until=calls[0]["call_time"] + 60, limit=1):
            category = "fire"      # a tone-out just before, and nothing else to go on
        channel, channel_time = channel_of(calls, self._followed)
        changes = {"category": category, "nature": nature, "channel": channel, "channel_time": channel_time}
        # An accidental dial or no emergency found comes off the map by itself, once. If it is put back
        # by hand it stays (dismissed is kept, so this doesn't hide it again).
        reason = dismissal(calls)
        incident = self.db.get_incident(incident_id)
        if incident is not None and reason != incident.get("dismissed"):
            if reason and not incident.get("dismissed"):
                changes.update(dismissed=reason, hidden=1)
                log.info("Incident map: incident %d taken off the map (%s)", incident_id, reason.lower())
            elif reason:
                changes["dismissed"] = reason       # the wording changed; hidden stays as the user left it
            else:
                changes.update(dismissed=None, hidden=0)    # that call was moved out by hand
        self.db.update_incident(incident_id, **changes)

    # ---- fixes by hand from the map page. Each is remembered in map_edits so a rebuild keeps it.

    def apply_edit(self, call: dict, edit: dict, place: dict | None, point):
        """Places a call the user moved by hand where they put it, when the map is rebuilt."""
        incident_id = None
        if edit["anchor_call_id"] != call["id"]:
            incident_id = self.db.incident_of_call(edit["anchor_call_id"])
        if place and point:
            place = {**place, "lat": point[0], "lon": point[1]}
        else:
            place = {"call_id": call["id"], "kind": "manual", "heard": None, "label": edit["label"],
                     "lat": edit["lat"], "lon": edit["lon"], "precision": "manual"}
        if incident_id is None:
            if place["lat"] is None:
                self.db.set_map_status(call["id"], "none")
                return
            t = call["call_time"]
            incident_id = self.db.create_incident({"first_time": t, "last_time": t, "lat": place["lat"],
                                                   "lon": place["lon"], "label": place["label"] or edit["label"]})
        place["incident_id"] = incident_id
        self.db.add_call_place(place)
        self.refresh(incident_id)
        self.db.set_map_status(call["id"], "placed")

    # ---- "Needs an address": dispatches the map couldn't place, for the user to listen to and place.

    def needs_address(self, since: int) -> list[dict]:
        """Dispatch calls since then that are on no incident, newest first, each with the tone-outs
        just before it."""
        calls = [c for c in self.db.calls_without_place(since) if not c.get("air") and needs_address_call(c)]
        for call in calls:
            pages = self.db.pages(call["call_time"] - 600, call["call_time"] + 60, limit=5)
            call["tones"] = list(dict.fromkeys(p["label"] for p in pages if p.get("label")))
        return calls

    def assign_address(self, call_id: int, typed: str, lat: float | None = None,
                       lon: float | None = None) -> int:
        """Puts a dispatch on the map where the user said it was, as an incident of its own. `typed` is
        looked up like a transcript; lat/lon (from a picked suggestion) is used when that finds nothing.
        Later calls the map couldn't place are looked at again, so units on it join. Returns the incident."""
        typed = " ".join((typed or "").split())[:200]
        if not typed:
            raise ValueError("Type an address")
        with self.lock:
            call = self.db.get_call(call_id)
            if call is None or call["status"] != "done":
                raise KeyError("no such call")
            found = self.gazetteer.find(typed)
            point, _ = self.place(found, call["call_time"]) if found else (None, None)
            label = found.label if found and point else typed
            if point is None and lat is not None and lon is not None:
                point = (lat, lon)
            if point is None:
                raise ValueError("Could not find that address. Pick one of the suggestions.")
            self.db.forget_call_places(call_id)
            self.db.set_map_edits([call_id], call_id, point[0], point[1], label)
            self.process(call_id)
            incident_id = self.db.incident_of_call(call_id)
            window = self.config.map.incident_window_minutes * 60
            for later in sorted(self.db.calls_without_place(call["call_time"], call["call_time"] + window),
                                key=lambda c: (c["call_time"], c["id"])):
                if later["id"] != call_id:
                    self.db.forget_call_places(later["id"])
                    self.process(later["id"])
            if incident_id is not None:
                self.refresh(incident_id)
        if self.on_changed and incident_id is not None:
            self.on_changed([incident_id])
        return incident_id

    def not_an_incident(self, call_id: int):
        """Takes a dispatch off the "Needs an address" list for good."""
        with self.lock:
            if self.db.get_call(call_id) is None:
                raise KeyError("no such call")
            self.db.forget_call_places(call_id)
            self.db.set_map_edits([call_id], None)
            self.db.set_map_status(call_id, "removed")

    def move_call(self, call_id: int, incident_id: int) -> list[int]:
        """Moves a call into another incident. Returns the incidents changed."""
        with self.lock:
            target = self.db.get_incident(incident_id)
            if target is None or self.db.get_call(call_id) is None:
                raise KeyError("no such call or incident")
            source = self.db.incident_of_call(call_id)
            self.db.move_call_places(call_id, incident_id, {
                "kind": "manual", "label": target["label"], "lat": target["lat"], "lon": target["lon"],
                "precision": "manual"})
            self.db.set_map_status(call_id, "placed")
            return self._edited([incident_id, source])

    def split_call(self, call_id: int) -> list[int]:
        """Takes a call out of its incident into an incident of its own."""
        with self.lock:
            source_id = self.db.incident_of_call(call_id)
            if source_id is None:
                raise KeyError("that call is not on the map")
            source = self.db.get_incident(source_id)
            own = next(c for c in self.db.incident_calls_brief(source_id) if c["id"] == call_id)
            lat, lon = (own["lat"], own["lon"]) if own["lat"] is not None else (source["lat"], source["lon"])
            new_id = self.db.create_incident({"first_time": own["call_time"], "last_time": own["call_time"],
                                              "lat": lat, "lon": lon, "label": own["label"] if own["lat"] is not None
                                              else source["label"]})
            self.db.move_call_places(call_id, new_id)
            return self._edited([new_id, source_id])

    def merge(self, source_id: int, target_id: int) -> list[int]:
        """Puts every call of one incident into another."""
        with self.lock:
            if source_id == target_id or not self.db.get_incident(source_id) or not self.db.get_incident(target_id):
                raise KeyError("no such incidents")
            for other in self.db.incident_calls_brief(source_id):
                self.db.move_call_places(other["id"], target_id)
            return self._edited([target_id, source_id])

    def remove_call(self, call_id: int) -> list[int]:
        """Takes one call off the map."""
        with self.lock:
            source = self.db.incident_of_call(call_id)
            if source is None:
                raise KeyError("that call is not on the map")
            self.db.move_call_places(call_id, None)
            self.db.set_map_status(call_id, "removed")
            self.db.set_map_edits([call_id], None)
            return self._edited([source])

    def _edited(self, incident_ids: list[int | None]) -> list[int]:
        """Brings changed incidents up to date and remembers their calls as a group."""
        kept = []
        for incident_id in dict.fromkeys(i for i in incident_ids if i is not None):
            if not self.refresh(incident_id):
                continue
            kept.append(incident_id)
            incident = self.db.get_incident(incident_id)
            call_ids = [c["id"] for c in self.db.incident_calls_brief(incident_id)]
            self.db.set_map_edits(call_ids, min(call_ids), incident["lat"], incident["lon"], incident["label"])
        if self.on_changed:
            self.on_changed(kept)
        return kept

    def refresh(self, incident_id: int) -> bool:
        """Times, place and type of an incident from the calls now in it; deletes it if it has none."""
        calls = self.db.incident_calls_brief(incident_id)
        if not calls:
            self.db.delete_incident(incident_id)
            return False
        changes = {"first_time": min(c["call_time"] for c in calls), "last_time": max(c["call_time"] for c in calls)}
        placed = [c for c in calls if c["lat"] is not None and c["precision"] in PRECISION_RANK]
        if placed:
            best = min(placed, key=lambda c: (PRECISION_RANK[c["precision"]], c["call_time"]))
            changes.update(lat=best["lat"], lon=best["lon"], label=best["label"])
        self.db.update_incident(incident_id, **changes)
        self.reclassify(incident_id)
        return True

    def place(self, found: Found, call_time: int) -> tuple[tuple[float, float] | None, str]:
        """Where a found place is, and how exactly: address, intersection, landmark or street."""
        if len(found.points) == 1:
            return found.points[0], found.kind
        if len(found.points) > 1:
            # Main St & 3rd St exist in several towns and nothing said which: take the one an
            # incident is already at, if any.
            window = self.config.map.incident_window_minutes * 60
            active = [i for i in self.db.nearby_incidents(call_time - window, call_time + window)]
            for point in found.points:
                if any(distance_m(*point, i["lat"], i["lon"]) <= self.config.map.incident_radius_m for i in active):
                    return point, found.kind
            return None, found.kind

        if found.kind == "address" and found.number and found.number.isdigit() and self.addresses:
            # Offline from the Census house-number ranges: where the number falls along its street.
            for street in found.streets:
                point = self.addresses.locate(street.name, int(found.number), found.towns, found.block)
                if point is None:
                    continue
                with_shapes = [s for s in found.streets if s.lines]
                distance = self.gazetteer.distance_to(with_shapes, *point) if with_shapes else None
                if distance is None or distance <= 250:
                    return point, "address"

        if found.query and self.geocoder:
            result = self.geocoder.lookup(found.query)
            if result:
                point = (result["lat"], result["lon"])
                with_shapes = [s for s in found.streets if s.lines]
                distance = self.gazetteer.distance_to(with_shapes, *point) if with_shapes else None
                # The online search sometimes answers with the right number on the wrong street.
                if distance is None or distance <= 250:
                    precision = result["kind"] if found.kind == "address" else found.kind
                    return point, precision
            point = self.in_one_town(found)
            if point:
                return point, "address"

        if found.kind == "address":
            # Offline: a short street in one town is close enough to be useful.
            with_shapes = [s for s in found.streets if s.lines]
            if with_shapes and len({s.town_key for s in with_shapes}) == 1:
                longest = max(with_shapes, key=self.gazetteer.length_m)
                if self.gazetteer.length_m(longest) <= 2000:
                    return self.gazetteer.middle(longest), "street"
        return None, found.kind

    def in_one_town(self, found: Found) -> tuple[float, float] | None:
        """An address on a street that runs through several towns, when the plain search missed: asks the
        online search in each town, and uses the answer when exactly one town has that house. Without a
        town, "2601 William Penn Highway" finds the one in Allentown, which is thrown out as off the street."""
        if found.kind != "address" or not found.number or found.query.count(",") != 1:
            return None
        by_town: dict[str, list] = {}
        for street in found.streets:
            if street.town and street.lines:
                by_town.setdefault(street.town, []).append(street)
        if not 1 < len(by_town) <= TOWN_QUERIES:
            return None
        head = found.query[:-len(", Pennsylvania")] if found.query.endswith(", Pennsylvania") else found.query
        houses = []
        for town, streets in by_town.items():
            result = self.geocoder.lookup(f"{head}, {town}, Pennsylvania")
            if not result or result["kind"] != "address":
                continue
            point = (result["lat"], result["lon"])
            distance = self.gazetteer.distance_to(streets, *point)
            if distance is not None and distance <= 250:
                houses.append(point)
        if houses and all(distance_m(*houses[0], *p) <= SAME_PLACE_M * 3 for p in houses[1:]):
            return houses[0]
        return None

    def assign(self, call: dict, found: Found, point: tuple[float, float], precision: str) -> int:
        """Joins the call to a nearby recent incident, or starts one. Returns the incident id."""
        settings = self.config.map
        t = call["call_time"]
        window = settings.incident_window_minutes * 60
        nearest, best = None, None
        dispatch = dispatch_call(call)
        for incident in self.db.nearby_incidents(t - window, t + window):
            d = distance_m(*point, incident["lat"], incident["lon"])
            limit = settings.incident_radius_m
            if dispatch and (d > SAME_PLACE_M or t - incident["last_time"] > REDISPATCH_S):
                # A new dispatch to the next block, or to the same place much later, is a new call,
                # unless it sends another service to this one.
                if not self.another_service(call, incident):
                    continue
                if same_street(found.label, incident["label"]):
                    limit = max(limit, OTHER_SERVICE_STREET_M)
            if d <= limit and (best is None or d < best):
                nearest, best = incident, d

        if nearest is None:
            # Category and nature are filled in by reclassify() once the call is attached.
            return self.db.create_incident({
                "first_time": t, "last_time": t, "lat": point[0], "lon": point[1], "label": found.label})

        changes = {"first_time": min(nearest["first_time"], t), "last_time": max(nearest["last_time"], t)}
        # A house number heard later beats the intersection heard first.
        current = min((PRECISION_RANK.get(p, 9) for p in self.db.incident_precisions(nearest["id"])), default=9)
        if PRECISION_RANK.get(precision, 9) < current:
            changes.update(lat=point[0], lon=point[1], label=found.label)
        self.db.update_incident(nearest["id"], **changes)
        return nearest["id"]


def _towns_text(towns: list[str], most: int = 5) -> str:
    """"Bethlehem, Nazareth"; past `most` towns, "and 3 more"."""
    shown = ", ".join(towns[:most])
    return shown + (f" and {len(towns) - most} more" if len(towns) > most else "")
