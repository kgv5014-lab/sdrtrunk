"""Whisper backends. Each one turns 16 kHz mono samples into a Transcript."""

import logging
import math
import re
from dataclasses import dataclass

import numpy as np
import requests

from . import audio
from .config import Config
from .junk import drop_trailing_stock, is_english

log = logging.getLogger(__name__)

# Phrases Whisper invents on silence or noise because it was trained on subtitled video.
# Plain "thank you" is left alone because dispatchers really say it.
HALLUCINATIONS = {
    "thanks for watching",
    "thanks for watching!",
    "thank you for watching",
    "thank you for watching.",
    "please subscribe",
    "please subscribe.",
    "subscribe to my channel",
    "subtitles by the amara.org community",
    "you",
    ".",
}


# A "Thank you."-style last segment after real speech is dropped when Whisper's confidence in it is under
# this (junk.drop_trailing_stock). The backends pass [transcription] stock_phrase_logprob, the whole-call rule's
# setting, whose default this is.
STOCK_PHRASE_LOGPROB = -0.7


@dataclass
class Segment:
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    words: tuple = ()


@dataclass
class Transcript:
    text: str
    confidence: float | None
    words: tuple = ()


# Whisper reads audio in 30 s windows and holds 448 tokens per window, up to 224 of them prompt.
WINDOW_S = 30.0
MAX_WINDOW_TOKENS = 216


def token_limit(duration_s: float, tokens_per_second: float) -> int | None:
    """The most tokens Whisper may write per 30 s window of a call this long, or None for no limit.
    Real speech is about 5 tokens a second; a loop runs on to the window's limit."""
    if tokens_per_second <= 0:
        return None
    seconds = min(max(duration_s, 1.0), WINDOW_S)
    return min(MAX_WINDOW_TOKENS, math.ceil(seconds * tokens_per_second) + 16)


class Backend:
    name = "none"
    model = ""
    # Takes careful=True for the self-check's slower second try.
    careful_retry = False

    def transcribe(self, samples: np.ndarray, prompt: str) -> Transcript:
        raise NotImplementedError


def clean_segments(segments: list[Segment], no_speech_threshold: float,
                   log_prob_threshold: float, stock_phrase_logprob: float = STOCK_PHRASE_LOGPROB) -> Transcript:
    """Drops segments Whisper flags as probably-not-speech and known hallucinated phrases, and a
    "Thank you."-style last segment after real speech that Whisper marked unlikely (its confidence under
    stock_phrase_logprob or its no-speech chance over no_speech_threshold; junk.drop_trailing_stock)."""
    kept = []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        # Whisper's own rule: high no-speech probability AND low confidence means silence.
        if (seg.no_speech_prob is not None and seg.avg_logprob is not None
                and seg.no_speech_prob > no_speech_threshold
                and seg.avg_logprob < log_prob_threshold):
            continue
        if re.sub(r"\s+", " ", text.lower()) in HALLUCINATIONS:
            continue
        kept.append(Segment(text, seg.avg_logprob, seg.no_speech_prob, seg.words))
    kept, _ = drop_trailing_stock(kept, stock_phrase_logprob, no_speech_threshold)

    text = " ".join(seg.text for seg in kept).strip()
    probs = [seg.avg_logprob for seg in kept if seg.avg_logprob is not None]
    confidence = round(sum(probs) / len(probs), 3) if probs else None
    return Transcript(text, confidence, tuple(w for seg in kept for w in seg.words))


def non_english_tokens(tokenizer) -> list[int] | None:
    """Token ids that write another script, so Whisper can't pick them. Returns None (suppress only
    Whisper's usual tokens) if the tokenizer can't be read.

    Whisper's tokens are pieces of UTF-8: Chinese and Korean characters are often split over two or
    three tokens that each decode to a broken character, so those are blocked too. Accented Latin
    letters are whole tokens and stay allowed."""
    try:
        end_of_text = tokenizer.token_to_id("<|endoftext|>")
        ids = []
        for token_id in range(end_of_text):
            text = tokenizer.decode([token_id])
            if "\ufffd" in text or not is_english(text):
                ids.append(token_id)
        log.info("English only: blocked %d of %d text tokens that write other scripts", len(ids), end_of_text)
        # -1 keeps Whisper's own default list of suppressed symbols
        return [-1] + ids
    except Exception as e:
        log.warning("English only: could not read the tokenizer (%s); only cleaning transcripts afterwards", e)
        return None


class FasterWhisperBackend(Backend):
    name = "faster-whisper"
    careful_retry = True

    def __init__(self, config: Config):
        from faster_whisper import WhisperModel

        fw = config.faster_whisper
        self.config = config
        self.model = fw.model
        log.info("Loading faster-whisper model %s on %s:%d (%s), first run downloads it",
                 fw.model, fw.device, fw.device_index, fw.compute_type)
        self._model = WhisperModel(
            fw.model,
            device=fw.device,
            device_index=fw.device_index,
            compute_type=fw.compute_type,
            download_root=fw.download_root or None,
        )
        log.info("faster-whisper model loaded")
        self._suppress = None
        tc = config.transcription
        if tc.english_only and tc.block_other_scripts and (tc.language or "").lower().startswith("en"):
            self._suppress = non_english_tokens(getattr(self._model, "hf_tokenizer", None))

    def transcribe(self, samples: np.ndarray, prompt: str, careful: bool = False) -> Transcript:
        tc = self.config.transcription
        fw = self.config.faster_whisper
        sc = self.config.self_check
        segments, _info = self._model.transcribe(
            samples,
            language=tc.language or None,
            beam_size=sc.retry_beam_size if careful else tc.beam_size,
            # A careful try also keeps searching longer before settling on the best beam.
            patience=2.0 if careful else 1.0,
            initial_prompt=prompt or None,
            # Each radio call stands alone; carrying text over spreads one bad guess.
            condition_on_previous_text=False,
            word_timestamps=fw.word_timestamps,
            vad_filter=fw.vad_filter,
            vad_parameters={"threshold": fw.vad_threshold,
                            "min_silence_duration_ms": fw.vad_min_silence_ms} if fw.vad_filter else None,
            no_speech_threshold=tc.no_speech_threshold,
            log_prob_threshold=tc.log_prob_threshold,
            suppress_tokens=self._suppress or [-1],
            temperature=(sc.retry_temperatures if careful else tc.temperatures) or [0.0],
            max_new_tokens=token_limit(audio.duration_seconds(samples), tc.max_tokens_per_second),
        )
        return clean_segments(
            [Segment(s.text, s.avg_logprob, s.no_speech_prob,
                     tuple((w.word, w.start, w.end, w.probability) for w in (getattr(s, "words", None) or ())))
             for s in segments],
            tc.no_speech_threshold, tc.log_prob_threshold,
            tc.stock_phrase_logprob,
        )


class WhisperCppBackend(Backend):
    """Talks to whisper.cpp's bundled HTTP server (whisper-server)."""

    name = "whisper-cpp"
    careful_retry = True

    def __init__(self, config: Config):
        self.config = config
        self.url = config.whisper_cpp.url
        self.model = "whisper.cpp server"
        self._session = requests.Session()

    def transcribe(self, samples: np.ndarray, prompt: str, careful: bool = False) -> Transcript:
        tc = self.config.transcription
        data = {
            "response_format": "verbose_json",
            "temperature": "0.0",
            "beam_size": str(self.config.self_check.retry_beam_size if careful else tc.beam_size),
            "no_speech_thold": str(tc.no_speech_threshold),
            # verbose_json otherwise runs an extra language-detection pass on every call.
            "no_language_probabilities": "true",
            "token_timestamps": "false",
        }
        if tc.language:
            data["language"] = tc.language
        if prompt:
            data["prompt"] = prompt

        response = self._session.post(
            self.url,
            files={"file": ("call.wav", audio.to_wav_bytes(samples), "audio/wav")},
            data=data,
            timeout=self.config.whisper_cpp.timeout_s,
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            raise RuntimeError(f"whisper.cpp server error: {body['error']}")

        segments = body.get("segments")
        if segments is None:
            segments = [{"text": body.get("text", "")}]
        return clean_segments(
            [Segment(s.get("text", ""), s.get("avg_logprob"), s.get("no_speech_prob")) for s in segments],
            tc.no_speech_threshold, tc.log_prob_threshold,
            tc.stock_phrase_logprob,
        )


class NoBackend(Backend):
    """Logs calls without transcribing them."""

    def transcribe(self, samples: np.ndarray, prompt: str) -> Transcript:
        return Transcript("", None)


def create_backend(config: Config) -> Backend:
    name = config.transcription.backend
    if name == "faster-whisper":
        return FasterWhisperBackend(config)
    if name == "whisper-cpp":
        return WhisperCppBackend(config)
    if name == "none":
        return NoBackend()
    raise ValueError(f"Unknown transcription backend '{name}' (use faster-whisper, whisper-cpp or none)")
