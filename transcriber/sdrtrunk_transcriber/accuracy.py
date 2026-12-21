"""Private, on-demand review of recent calls. No model calls or changes to vocabulary."""
from collections import Counter
import json
import re

from .audio import WHISPER_RATE, TONE_GAP_S


def timed_words(words, cuts, duration):
    """Map word boundaries from cleaned audio back to the recording, including replaced tone gaps."""
    def original(t):
        sample = round(float(t) * WHISPER_RATE)
        for start, end in cuts:
            if sample < start:
                break
            gap = int(TONE_GAP_S * WHISPER_RATE)
            if sample < start + gap:
                return round(start / WHISPER_RATE, 3)
            sample += end - start - gap
        return round(min(duration, max(0, sample / WHISPER_RATE)), 3)

    return [{"word": text.strip(), "start": original(start), "end": original(end),
             "probability": round(float(prob), 3)} for text, start, end, prob in words
            if text.strip() and 0 <= prob <= 1]


def tokens(text):
    return re.findall(r"[\w'-]+", (text or "").casefold())


def report(db, enabled):
    rows = db.accuracy_rows()
    openings, terms, votes = Counter(), Counter(), Counter()
    reviews, timed, unsure = [], [], []
    checked = changed = undone = 0
    for row in rows:
        text = row["transcript"] or ""
        label = row["talkgroup_label"] or row["talkgroup"] or "Unknown"
        common = dict(id=row["id"], label=label, time=row["call_time"], text=text,
                      audio=row["audio_deleted_at"] is None)
        words = tokens(text)
        if len(words) >= 4:
            openings[label, " ".join(words[:3])] += 1
        if row["corrected_at"]:
            before = row["original"] if row["original"] is not None else row["transcript_raw"]
            if before:
                terms.update({t for t in set(words) - set(tokens(before)) if len(t) >= 4 and t.isalpha()})
        if row["second_look"]:
            note = json.loads(row["second_look"])
            checked += 1
            if note.get("undone"):
                undone += 1
            elif note.get("changed"):
                changed += 1
                if not row["corrected_at"]:
                    if row["verdict"]:
                        votes[row["verdict"]] += 1
                    if len(reviews) < 50:
                        reviews.append(dict(common, before=note.get("before", {}).get("transcript"),
                                            verdict=row["verdict"]))
        if row["words"] and len(timed) < 50:
            timed.append(dict(common, words=json.loads(row["words"])))
        if row["check_status"] == "unsure" and not row["corrected_at"] and len(unsure) < 50:
            unsure.append(dict(common, confidence=row["confidence"]))
    return dict(sample=len(rows), checked=checked, changed=changed, undone=undone, votes=votes,
                reviews=reviews, timed=timed, unsure=unsure, enabled=enabled,
                suggestions=[{"term": k, "count": n} for k, n in terms.most_common(24) if n >= 2],
                patterns=[{"group": group, "phrase": phrase, "count": n}
                          for (group, phrase), n in openings.most_common(20) if n >= 3])
