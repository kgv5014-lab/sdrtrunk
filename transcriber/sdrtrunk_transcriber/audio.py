"""Decodes SDRTrunk's MP3 uploads into the 16 kHz mono audio Whisper expects, and cleans it up first."""

import io
import wave
from pathlib import Path

import av
import numpy as np

WHISPER_RATE = 16000

# Voice band kept by clean(). Below it is CTCSS/DCS hum and rumble; above it is hiss.
VOICE_LOW_HZ = (200.0, 300.0)
VOICE_HIGH_HZ = (3400.0, 3800.0)
# Average level of the speech after clean(), in dB below full scale.
TARGET_DB = -20.0
MAX_GAIN_DB = 30.0
# Frames quieter than this are pauses and don't count toward the level.
QUIET_DB = -50.0

# Tone finder: 32 ms frames, 16 ms apart.
FRAME = 512
HOP = 256
# A frame is a tone when this much of its energy sits in one narrow peak. Pure tones score ~0.99,
# speech well under 0.5, since voices spread energy over many harmonics.
TONE_PURITY = 0.75
# Shortest steady tone to cut. Paging tones last 0.5 s and more; vowels never stay this pure this long.
TONE_MIN_S = 0.25
# Silence left where a tone was, so the words either side don't run together.
TONE_GAP_S = 0.25

# Presence boost: a gentle bell around 2 kHz, where the consonants (s, t, k, p, f) sit. P25 vocoder
# and AM air audio fall off 10-18 dB above 2 kHz. On Ken's calls (2026-11-12 test, 122 calls) +4 dB
# here cut wrong words on hand-fixed P25 calls from 43% to 27%; a compressor and RNNoise didn't help.
PRESENCE_HZ = 2000.0
PRESENCE_Q = 2.0  # 1 kHz wide, about 1.5-2.5 kHz

# Morse-code station ID (an automatic repeater or base station ID, such as Nancy FD's every half
# hour): many short beeps on one pitch. Dits and dahs last 0.05-0.2 s, so far more beeps than any
# alert or paging tone (Countywide's alert is 5 beeps of 0.5 s), none of them long.
MORSE_MIN_BEEPS = 10
MORSE_MAX_BEEP_S = 0.4
# Beeps within this far of their usual pitch count as the same tone.
MORSE_PITCH_HZ = 60.0
# Share of the call's sound that must be the beeps; the rest is carrier hiss before and after.
MORSE_MIN_SHARE = 0.4

# Hiss reducer: 32 ms frames, 8 ms apart (square-root Hann windows in and out add back to flat).
HISS_FRAME = 512
HISS_HOP = 128
HISS_WINDOW = np.sqrt(np.hanning(HISS_FRAME + 1)[:-1]).astype(np.float32)
# Calls this far above their own background are left alone. Digital voice (P25, DMR) has true
# silence between words and measures well above it; weak FM has steady hiss and measures below.
HISS_SKIP_SNR_DB = 35.0
# Most a sound is turned down. Gentle, since harder cuts leave a "watery" sound Whisper mishears.
HISS_FLOOR_DB = -12.0
# Background hiss level: this percentile of each pitch's power over the call, scaled up to the mean
# (for noise, the 20th percentile of power sits at -ln(0.8) = 0.223 of its mean).
HISS_PERCENTILE = 20
HISS_BIAS = 1.0 / 0.223


def decode(path: Path) -> np.ndarray:
    """Returns float32 samples in [-1, 1] at 16 kHz mono."""
    chunks = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=WHISPER_RATE)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))

    if not chunks:
        return np.zeros(0, dtype=np.float32)

    return np.concatenate(chunks).astype(np.float32) / 32768.0


def duration_seconds(samples: np.ndarray) -> float:
    return len(samples) / WHISPER_RATE


def to_wav_bytes(samples: np.ndarray) -> bytes:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(WHISPER_RATE)
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _db(power: float) -> float:
    return 10.0 * np.log10(max(power, 1e-12))


def band_pass(samples: np.ndarray) -> np.ndarray:
    """Keeps the voice band with gentle (raised cosine) edges, using one FFT over the whole call."""
    if len(samples) == 0:
        return samples
    spectrum = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(len(samples), 1.0 / WHISPER_RATE)
    gain = np.ones_like(freqs)
    (lo0, lo1), (hi0, hi1) = VOICE_LOW_HZ, VOICE_HIGH_HZ
    gain[freqs <= lo0] = 0.0
    rising = (freqs > lo0) & (freqs < lo1)
    gain[rising] = 0.5 - 0.5 * np.cos(np.pi * (freqs[rising] - lo0) / (lo1 - lo0))
    falling = (freqs > hi0) & (freqs < hi1)
    gain[falling] = 0.5 + 0.5 * np.cos(np.pi * (freqs[falling] - hi0) / (hi1 - hi0))
    gain[freqs >= hi1] = 0.0
    return np.fft.irfft(spectrum * gain, n=len(samples)).astype(np.float32)


def presence_gain(freqs: np.ndarray, gain_db: float) -> np.ndarray:
    """Magnitude of a peaking EQ (the usual audio "bell", as in ffmpeg's equalizer) at each frequency."""
    w0 = 2.0 * np.pi * PRESENCE_HZ / WHISPER_RATE
    alpha = np.sin(w0) / (2.0 * PRESENCE_Q)
    a = 10.0 ** (gain_db / 40.0)
    b = np.array([1.0 + alpha * a, -2.0 * np.cos(w0), 1.0 - alpha * a])
    d = np.array([1.0 + alpha / a, -2.0 * np.cos(w0), 1.0 - alpha / a])
    z = np.exp(-1j * 2.0 * np.pi * freqs / WHISPER_RATE)
    return np.abs((b[0] + b[1] * z + b[2] * z * z) / (d[0] + d[1] * z + d[2] * z * z))


def boost_presence(samples: np.ndarray, gain_db: float) -> np.ndarray:
    """Turns up the consonant range around 2 kHz by gain_db (one FFT over the whole call, no delay)."""
    if len(samples) == 0 or gain_db == 0:
        return samples
    spectrum = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(len(samples), 1.0 / WHISPER_RATE)
    return np.fft.irfft(spectrum * presence_gain(freqs, gain_db), n=len(samples)).astype(np.float32)


def _frames(samples: np.ndarray) -> np.ndarray:
    padded = np.concatenate([np.zeros(HISS_FRAME, np.float32), samples, np.zeros(HISS_FRAME, np.float32)])
    # View the overlapping frames directly without an int64 gather matrix or a copy of every frame.
    return np.lib.stride_tricks.sliding_window_view(padded, HISS_FRAME)[::HISS_HOP] * HISS_WINDOW



def _overlap_add(frames: np.ndarray, length: int) -> np.ndarray:
    total = HISS_HOP * (len(frames) - 1) + HISS_FRAME
    out = np.zeros(total, np.float32)
    weight = np.zeros(total, np.float32)
    frames = frames * HISS_WINDOW
    for j in range(HISS_FRAME // HISS_HOP):
        part = frames[:, j * HISS_HOP:(j + 1) * HISS_HOP].reshape(-1)
        out[j * HISS_HOP:j * HISS_HOP + len(part)] += part
        weight[j * HISS_HOP:j * HISS_HOP + len(part)] += np.tile(
            HISS_WINDOW[j * HISS_HOP:(j + 1) * HISS_HOP] ** 2, len(frames))
    out /= np.maximum(weight, 1e-6)
    return out[HISS_FRAME:HISS_FRAME + length]


def hiss_snr_db(power: np.ndarray, noise: np.ndarray) -> float:
    """How far the loud parts of the call sit above the background, in dB."""
    return _db(float(np.percentile(power.sum(axis=1), 90))) - _db(float(noise.sum()))


def reduce_hiss(samples: np.ndarray) -> tuple[np.ndarray, bool]:
    """Turns down the steady hiss of weak FM signals, pitch by pitch, while leaving speech alone.
    Clean calls (all digital voice, strong FM) come back unchanged. Returns the samples and whether
    anything was done."""
    if len(samples) < WHISPER_RATE // 2:
        return samples, False
    samples = np.nan_to_num(samples.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    spectrum = np.fft.rfft(_frames(samples), axis=1)
    power = np.abs(spectrum) ** 2
    noise = np.percentile(power, HISS_PERCENTILE, axis=0) * HISS_BIAS + 1e-12
    if hiss_snr_db(power, noise) >= HISS_SKIP_SNR_DB:
        return samples, False
    # Power averaged over 5 frames (40 ms) and 3 neighbouring pitches, so what's left of the hiss
    # stays smooth instead of twittering.
    smooth = np.zeros_like(power)
    for shift in range(-2, 3):
        smooth += np.roll(power, shift, axis=0)
    smooth = (np.roll(smooth, 1, axis=1) + smooth + np.roll(smooth, -1, axis=1)) / 15.0
    floor = 10.0 ** (HISS_FLOOR_DB / 10.0)
    gain = np.sqrt(np.maximum(1.0 - noise / np.maximum(smooth, 1e-20), floor))
    cleaned = np.fft.irfft(spectrum * gain, n=HISS_FRAME, axis=1)
    return _overlap_add(cleaned, len(samples)), True


def _tone_frames(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per frame: whether it is a pure tone, whether it is loud enough to count, and its strongest pitch."""
    count = 1 + (len(samples) - FRAME) // HOP
    frames = np.lib.stride_tricks.sliding_window_view(samples, FRAME)[::HOP]
    power = np.abs(np.fft.rfft(frames * np.hanning(FRAME), axis=1)) ** 2
    freqs = np.fft.rfftfreq(FRAME, 1.0 / WHISPER_RATE)
    band = (freqs >= VOICE_LOW_HZ[1]) & (freqs <= VOICE_HIGH_HZ[0])
    power = power[:, band]
    total = power.sum(axis=1)
    peak = power.argmax(axis=1)
    # Energy within 3 bins (~90 Hz) of the strongest bin
    cumulative = np.concatenate([np.zeros((count, 1)), power.cumsum(axis=1)], axis=1)
    rows = np.arange(count)
    lo = np.clip(peak - 3, 0, power.shape[1])
    hi = np.clip(peak + 4, 0, power.shape[1])
    purity = (cumulative[rows, hi] - cumulative[rows, lo]) / np.maximum(total, 1e-20)
    loud = 10.0 * np.log10(np.maximum(total / (FRAME * FRAME * 3.0 / 16.0), 1e-12)) > QUIET_DB
    return (purity >= TONE_PURITY) & loud, loud, freqs[band][peak]


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """(start, end) frame indexes of each run of True."""
    runs, start = [], None
    for i, flag in enumerate(np.append(flags, False)):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            runs.append((start, i))
            start = None
    return runs


def find_tones(samples: np.ndarray) -> list[tuple[int, int]]:
    """Sample ranges (start, end) holding a steady single tone, such as two-tone paging or alert beeps."""
    if len(samples) < FRAME:
        return []
    tonal, _loud, _pitch = _tone_frames(samples)
    min_frames = int(np.ceil(TONE_MIN_S * WHISPER_RATE / HOP))
    return [(start * HOP, min(len(samples), (end - 1) * HOP + FRAME))
            for start, end in _runs(tonal) if end - start >= min_frames]


def is_morse_id(samples: np.ndarray) -> bool:
    """Whether a call is only a Morse-code station ID: ten or more short beeps on one pitch and no
    speech. Takes band-passed samples, as find_tones does."""
    if len(samples) < FRAME:
        return False
    tonal, loud, pitch = _tone_frames(samples)
    beeps = _runs(tonal)
    if len(beeps) < MORSE_MIN_BEEPS:
        return False
    longest = max(end - start for start, end in beeps) * HOP / WHISPER_RATE
    if longest > MORSE_MAX_BEEP_S:
        return False
    usual = float(np.median(pitch[tonal]))
    if np.mean(np.abs(pitch[tonal] - usual) <= MORSE_PITCH_HZ) < 0.9:
        return False
    return tonal.sum() >= MORSE_MIN_SHARE * max(loud.sum(), 1)


def remove_ranges(samples: np.ndarray, ranges: list[tuple[int, int]]) -> np.ndarray:
    """Cuts the ranges out, leaving a short silence in each place, with quick fades so cuts don't click."""
    if not ranges:
        return samples
    fade = int(0.01 * WHISPER_RATE)
    gap = np.zeros(int(TONE_GAP_S * WHISPER_RATE), dtype=np.float32)
    pieces, position = [], 0
    for start, end in ranges:
        piece = samples[position:start].copy()
        if len(piece) > fade:
            piece[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        if position > 0 and len(piece) > fade:
            piece[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        pieces += [piece, gap]
        position = end
    tail = samples[position:].copy()
    if len(tail) > fade:
        tail[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
    pieces.append(tail)
    return np.concatenate(pieces)


def normalize(samples: np.ndarray) -> np.ndarray:
    """Sets the average level of the speech (pauses left out) to TARGET_DB, with a soft limiter on peaks."""
    if len(samples) < HOP:
        return samples
    frames = samples[: len(samples) // HOP * HOP].reshape(-1, HOP)
    power = (frames.astype(np.float64) ** 2).mean(axis=1)
    active = power[10.0 * np.log10(np.maximum(power, 1e-12)) > QUIET_DB]
    if len(active) == 0:
        return samples
    gain_db = min(MAX_GAIN_DB, TARGET_DB - _db(float(active.mean())))
    out = samples * np.float32(10.0 ** (gain_db / 20.0))
    knee = 0.8
    over = np.abs(out) > knee
    out[over] = np.sign(out[over]) * (knee + (1.0 - knee) * np.tanh((np.abs(out[over]) - knee) / (1.0 - knee)))
    return out.astype(np.float32)


# Speaker leveler (air band): a pause this long between loud parts starts a new speaker.
SPEAKER_GAP_S = 0.25
# Loud parts shorter than this are clicks, not a speaker.
SPEAKER_MIN_S = 0.3
# Background level: this percentile of the call's 16 ms frames; speech sits this far above it.
SPEAKER_NOISE_PERCENTILE = 10
SPEAKER_GATE_DB = 10.0
# Most one speaker is turned up or down against the others, and the fade between them.
SPEAKER_MAX_DB = 24.0
SPEAKER_FADE_S = 0.03


def speaker_runs(samples: np.ndarray) -> list[tuple[int, int, float]]:
    """(start, end, level in dB) of each stretch of speech between pauses, in samples."""
    if len(samples) < HOP * 8:
        return []
    frames = samples[: len(samples) // HOP * HOP].reshape(-1, HOP).astype(np.float64)
    db = 10.0 * np.log10(np.maximum((frames ** 2).mean(axis=1), 1e-12))
    gate = max(float(np.percentile(db, SPEAKER_NOISE_PERCENTILE)) + SPEAKER_GATE_DB, QUIET_DB)
    loud = db > gate
    gap = int(np.ceil(SPEAKER_GAP_S * WHISPER_RATE / HOP))
    # Bridge pauses shorter than a gap, so words of one speaker stay together.
    quiet = _runs(~loud)
    for start, end in quiet:
        if end - start < gap and start > 0 and end < len(loud):
            loud[start:end] = True
    runs = []
    for start, end in _runs(loud):
        if (end - start) * HOP >= SPEAKER_MIN_S * WHISPER_RATE:
            active = db[start:end][db[start:end] > gate]
            level = _db(float(np.mean(10.0 ** (active / 10.0))))
            runs.append((start * HOP, end * HOP, level))
    return runs


def level_speakers(samples: np.ndarray) -> np.ndarray:
    """Brings each speaker in a call to the same level as the loudest one, so the tower after a pilot
    overhead isn't 15 dB quieter. Pauses keep the quieter neighbour's gain, so hiss isn't turned up."""
    runs = speaker_runs(samples)
    if len(runs) < 2:
        return samples
    top = max(level for _start, _end, level in runs)
    gains_db = np.zeros(len(samples), np.float32)
    marks = [(start, end, min(SPEAKER_MAX_DB, top - level)) for start, end, level in runs]
    for i, (start, end, gain) in enumerate(marks):
        gains_db[start:end] = gain
        if i + 1 < len(marks):
            gains_db[end:marks[i + 1][0]] = min(gain, marks[i + 1][2])
    gains_db[marks[-1][1]:] = marks[-1][2]
    gains_db[:marks[0][0]] = marks[0][2]
    fade = max(1, int(SPEAKER_FADE_S * WHISPER_RATE))
    gains_db = np.convolve(np.pad(gains_db, (fade // 2, fade - fade // 2 - 1), mode="edge"),
                           np.ones(fade, np.float32) / fade, mode="valid")
    return normalize(samples * (10.0 ** (gains_db / 20.0)).astype(np.float32))


def clean(samples: np.ndarray, remove_tones: bool = True,
          reduce_noise: bool = True, presence_db: float = 0.0) -> tuple[np.ndarray, float]:
    """Prepares a call for Whisper: voice band only, FM hiss turned down, steady tones cut out, the
    consonant range turned up by presence_db, speech at a standard level. Returns the cleaned samples and
    how many seconds of tone were cut."""
    return clean_filtered(band_pass(np.asarray(samples, dtype=np.float32)), remove_tones, reduce_noise, presence_db)


def clean_filtered(filtered: np.ndarray, remove_tones: bool, reduce_noise: bool,
                   presence_db: float, *, cuts=None) -> tuple[np.ndarray, float]:
    """Finish clean() on the voice band already computed for station ID detection."""
    if reduce_noise:
        filtered, _ = reduce_hiss(filtered)
    tone_s = 0.0
    if remove_tones:
        ranges = find_tones(filtered)
        tone_s = sum(end - start for start, end in ranges) / WHISPER_RATE
        if cuts is not None:
            cuts.extend(ranges)
        filtered = remove_ranges(filtered, ranges)
    cleaned = normalize(boost_presence(filtered, presence_db))
    # A call that was all tone leaves only silence; give Whisper a full second of it rather than nothing.
    if len(cleaned) < WHISPER_RATE:
        cleaned = np.concatenate([cleaned, np.zeros(WHISPER_RATE - len(cleaned), dtype=np.float32)])
    return cleaned, round(tone_s, 2)
