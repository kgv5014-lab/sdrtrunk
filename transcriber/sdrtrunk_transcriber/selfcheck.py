"""Self-check: spots transcripts that look garbled, so the worker can run Whisper again more carefully.

Quick checks run on every finished transcript and need nothing but the local lists: Whisper was unsure,
a street that isn't in places.csv, a fire or EMS unit whose station isn't in codes.csv, words going round
in a loop, or far too many or too few words for the call's length. When a call passes those but Whisper
was only middling sure, the Ollama model used for summaries is asked for a second opinion. It only says
yes or no; it never rewrites the text.

The careful retry only replaces the first try when it is really better: a retry that leaves out a street or
unit the first try had right never wins, and neither does one that just leaves out a misheard one.
"""

import logging
import re
import time

from .codes import UNIT_NUMBER
from .config import Config
from .places import GENERIC_WORDS, SUFFIX_WORD, SUFFIXES, _words_before
from .summaries import OllamaClient

log = logging.getLogger(__name__)

# How the call log shows the outcome.
OK = "ok"              # nothing looked wrong
FIXED = "rechecked"    # looked wrong, the careful retry came out clean
UNSURE = "unsure"      # still looks wrong after the retry (or no retry was possible)

WORDS = re.compile(r"[A-Za-z0-9']+")
# Seconds to leave Ollama alone after it could not be reached.
OLLAMA_RETRY_S = 300
# The careful retry's temperature steps stop here, like the first try's ([transcription] temperatures):
# higher ones mostly add made-up words on radio audio, and the retry was going up to 0.8.
RETRY_MAX_TEMPERATURE = 0.4
# How the street and unit checks name what they did not find in the lists.
UNKNOWN_NAME = re.compile(r'^unknown (?:street|unit) "(.*)"$')

OLLAMA_SYSTEM = (
    "You check speech recognition of public safety radio (fire, EMS, police) in Northampton and Lehigh "
    "County, Pennsylvania. Radio talk is short and full of unit numbers, 10-codes, street names and "
    "clipped phrases; that is normal. Say a transcript is garbled only when words clearly make no sense "
    "there: nonsense or invented words, a sentence that falls apart, names that can't be right. Answer in JSON."
)
OLLAMA_PROMPT = (
    "Talkgroup: {talkgroup}\nTranscript: {transcript}\n\n"
    "Set \"garbled\" to true only if the speech recognition clearly got words wrong. Give \"reason\" in at "
    "most 8 words, naming the words that look wrong."
)
OLLAMA_SCHEMA = {
    "type": "object",
    "properties": {"garbled": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["garbled", "reason"],
}


def loop_words(text: str) -> str | None:
    """A word said 4 times running, or 2-4 words said 3 times running, that the junk filter left."""
    words = [w.lower() for w in WORDS.findall(text)]
    for size in range(1, 5):
        times = 4 if size == 1 else 3
        for i in range(len(words) - size * times + 1):
            chunk = words[i:i + size]
            if all(words[i + k * size:i + (k + 1) * size] == chunk for k in range(1, times)):
                return " ".join(chunk)
    return None


class SelfCheck:
    def __init__(self, config: Config, placebook, codebook, session=None):
        self.config = config
        self.sc = config.self_check
        self.placebook = placebook
        self.codebook = codebook
        self.ollama = None
        if self.sc.ollama and config.summaries.enabled:
            s = config.summaries
            self.ollama = OllamaClient(s.url, s.model, self.sc.ollama_timeout_s, s.keep_alive, session, s.num_ctx)
        self._ollama_down_until = 0.0
        temperatures = capped_temperatures(self.sc.retry_temperatures)
        if temperatures != list(self.sc.retry_temperatures or []):
            log.info("Self-check: careful retry temperatures %s (steps above %.1f left out)",
                     temperatures, RETRY_MAX_TEMPERATURE)
            # The backend reads the same setting for the careful retry.
            self.sc.retry_temperatures = temperatures

    def problems(self, transcript: str | None, confidence: float | None, speech_s: float,
                 *context: str | None, county: bool = True) -> list[str]:
        """What looks wrong with a finished transcript, in plain words. Empty = looks fine. county=False
        (air band calls) skips the street and unit checks, which only know county names."""
        text = transcript or ""
        if not text.strip():
            return []
        sc = self.sc
        found = []
        if confidence is not None and confidence < sc.low_confidence:
            found.append("Whisper unsure")
        if sc.streets and county:
            found += [f"unknown street \"{name}\"" for name in self.placebook.unknown_streets(text)]
        if sc.units and county:
            found += [f"unknown unit \"{name}\"" for name in self.codebook.unknown_units(text, *context)]
        loop = loop_words(text)
        if loop:
            found.append(f"\"{loop}\" repeats")
        words = len(WORDS.findall(text))
        if speech_s > 0 and sc.max_words_per_second and words / speech_s > sc.max_words_per_second \
                and words >= 8:
            found.append("too many words for the call's length")
        if speech_s >= sc.min_words_speech_s and words / speech_s < sc.min_words_per_second:
            found.append("too few words for the call's length")
        return found

    def ask_ollama(self, transcript: str | None, confidence: float | None, talkgroup: str | None) -> str | None:
        """Ollama's reason when it thinks a transcript is garbled, else None. Only asked about calls with
        enough words that Whisper was not sure of."""
        if self.ollama is None or not transcript or time.monotonic() < self._ollama_down_until:
            return None
        if confidence is None or confidence >= self.sc.ollama_below_confidence:
            return None
        if len(WORDS.findall(transcript)) < self.sc.ollama_min_words:
            return None
        try:
            answer = self.ollama.ask(OLLAMA_PROMPT.format(talkgroup=talkgroup or "unknown", transcript=transcript),
                                     OLLAMA_SCHEMA, system=OLLAMA_SYSTEM)
        except Exception as e:  # not running, no model yet, a bad answer: never hold up transcription
            self._ollama_down_until = time.monotonic() + OLLAMA_RETRY_S
            log.warning("Self-check: Ollama did not answer (%s); quick checks only for %d minutes",
                        e, OLLAMA_RETRY_S // 60)
            return None
        if answer.get("garbled") is True:
            reason = " ".join(str(answer.get("reason") or "").split())[:80]
            return f"AI: {reason}" if reason else "AI: looks garbled"
        return None


def capped_temperatures(temperatures) -> list[float]:
    """The careful retry's temperature steps without those above RETRY_MAX_TEMPERATURE (at least 0.0)."""
    return [t for t in (temperatures or []) if t <= RETRY_MAX_TEMPERATURE] or [0.0]


def _street_key(words, suffix: str) -> tuple:
    return tuple(w.lower().rstrip(".") for w in words), SUFFIXES[suffix.lower().rstrip(".")]


def names(text: str | None) -> set[tuple]:
    """The street names and fire/EMS unit numbers in a transcript, found the way the street and unit
    checks find them (places.unknown_streets, codes.unknown_units), whether the lists know them or not.
    A street is (its words before the street word, the street word spelled out): "Walnut St." gives
    (("walnut",), "street"). A unit is (its words, None): (("engine", "2011"), None)."""
    text = text or ""
    found = set()
    for match in SUFFIX_WORD.finditer(text):
        if not match.group(1)[0].isupper():
            continue
        words = _words_before(text, match.start(), 0)
        while words and not words[0][1][0].isupper():
            words = words[1:]
        if not words or words[-1][1].lower() in GENERIC_WORDS:
            continue
        found.add(_street_key([w for _, w in words], match.group(1)))
    found.update((tuple(m.group(0).lower().split()), None) for m in UNIT_NUMBER.finditer(text))
    return found


def same_name(a: tuple, b: tuple) -> bool:
    """Whether two names from names() are the same street or unit. A street matches when one name's words
    end the other's: "Copy, Walnut Street" and "Copy Walnut Street" both name Walnut Street (the street
    check looks names up the same way). "North Walnut" and "South Walnut" don't match."""
    (words_a, suffix_a), (words_b, suffix_b) = a, b
    if suffix_a != suffix_b:
        return False
    if suffix_a is None:
        return words_a == words_b
    short, long = sorted((words_a, words_b), key=len)
    return long[len(long) - len(short):] == short


def _unknown(problems: list[str]) -> set[tuple]:
    """The names the street and unit checks did not find in the lists."""
    found = set()
    for m in map(UNKNOWN_NAME.match, problems):
        if m:
            found |= names(m.group(1))
    return found


def _count(found: set[tuple], street: bool) -> int:
    """How many of the names from names() are streets (street=True) or units (street=False)."""
    return sum((suffix is not None) == street for _, suffix in found)


def better(first: tuple[str, float | None, list[str]], retry: tuple[str, float | None, list[str]]) -> bool:
    """Whether the retry's (transcript, confidence, problems) beats the first try's: fewer problems, or
    as few and Whisper surer. A blank retry never wins over words.

    "Unknown street/unit" problems go away when the retry leaves the name out, so names count as content.
    A retry that loses a street or unit of the first try that the lists know never wins. Nor does one
    that loses a misheard name without hearing something in its place: a misheard name is fixed only by
    being heard as another name of its kind, not by being left out. A misheard street needs a new street,
    a misheard unit a new unit: a retry that drops the street and gains a unit elsewhere in the call
    has lost the street (T21 recheck R1)."""
    text1, conf1, problems1 = first
    text2, conf2, problems2 = retry
    if not (text2 or "").strip():
        return False
    if not (text1 or "").strip():
        return True
    names1, names2 = names(text1), names(text2)
    lost = {a for a in names1 if not any(same_name(a, b) for b in names2)}
    heard_instead = {b for b in names2 if not any(same_name(a, b) for a in names1)}
    if lost - _unknown(problems1) or any(_count(lost, street) > _count(heard_instead, street)
                                         for street in (True, False)):
        return False
    # The same street misheard twice is one problem.
    score1, score2 = len(set(problems1)), len(set(problems2))
    if score2 != score1:
        return score2 < score1
    return (conf2 if conf2 is not None else -9) > (conf1 if conf1 is not None else -9) + 0.05
