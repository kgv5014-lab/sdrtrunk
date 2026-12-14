"""One-off test: which Whisper model gets Ken's hand-fixed calls most right, and how fast.

Run from the transcriber folder (after use-whisper-gpu.bat):
    .venv\\Scripts\\python.exe compare_models.py --calls 60

Every model goes through the service's own pipeline (cleanup, junk filter, places/codes fixes) with
the same prompt. Corrections learned from hand fixes are left out, since they were learned from the
current model's mistakes on these same calls and would tilt the score toward it.
Writes data/compare-models-<time>.html and prints a summary.
"""

import argparse
import gc
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from sdrtrunk_transcriber import audio
from sdrtrunk_transcriber.compare import Runner, pick_calls, word_error_rate
from sdrtrunk_transcriber.config import load_config

MODELS = [
    ("large-v3-turbo", "int8"),                           # what runs today
    ("Systran/faster-whisper-large-v3", "int8"),          # full large-v3: 32 decoder layers, not 4
    ("Systran/faster-whisper-large-v2", "int8"),          # older, some find it hallucinates less
    ("distil-whisper/distil-large-v3.5-ct2", "int8"),     # newest distilled English model, fast
]


def gpu_mb() -> int | None:
    gpu = os.environ.get("CUDA_VISIBLE_DEVICES", "")
    args = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
    if gpu.startswith("GPU-"):
        args += ["-i", gpu]
    try:
        return int(subprocess.run(args, capture_output=True, text=True, timeout=10).stdout.split()[0])
    except Exception:
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, default=Path("config.toml"))
    p.add_argument("--calls", type=int, default=60)
    p.add_argument("--models", nargs="*", help="model names (default: the four built in)")
    args = p.parse_args()

    from sdrtrunk_transcriber.__main__ import add_nvidia_dll_dirs
    from sdrtrunk_transcriber.backends import FasterWhisperBackend
    add_nvidia_dll_dirs()
    config = load_config(args.config)
    calls = [c for c in pick_calls(config.data_path / "calls.db", args.calls)
             if (config.data_path / c["audio_path"]).exists()]
    audio_cache = {c["id"]: audio.decode(config.data_path / c["audio_path"]) for c in calls}
    fixed_n = sum(c.get("corrected_at") is not None for c in calls)
    print(f"{len(calls)} calls, {fixed_n} fixed by hand", flush=True)

    models = [(m, "int8") for m in args.models] if args.models else MODELS
    results = []
    for name, compute in models:
        print(f"\n== {name} ({compute})", flush=True)
        config.faster_whisper.model = name
        config.faster_whisper.compute_type = compute
        before_mb = gpu_mb()
        try:
            t = time.time()
            backend = FasterWhisperBackend(config)
            load_s = time.time() - t
        except Exception as e:
            print(f"  could not load: {e}", flush=True)
            results.append({"model": name, "error": str(e)})
            continue
        runner = Runner(config, backend)
        runner.corrections.prompt_terms = lambda: []
        runner.corrections.normalize = lambda text, *_: text
        first = calls[0]
        runner.run(first, audio_cache[first["id"]], after=True)  # warm-up, not timed
        peak_mb, texts, times, wers, fixed_s, fixed_t = 0, {}, [], [], 0.0, 0.0
        for c in calls:
            t = time.time()
            text, _conf = runner.run(c, audio_cache[c["id"]], after=True)
            took = time.time() - t
            texts[c["id"]] = text
            times.append(took)
            if c.get("corrected_at") is not None:
                wers.append(word_error_rate(c["transcript"], text))
            mb = gpu_mb()
            if mb and before_mb:
                peak_mb = max(peak_mb, mb - before_mb)
        audio_s = sum(c["duration_s"] or 0 for c in calls)
        r = {"model": name, "compute": compute, "load_s": load_s, "texts": texts,
             "wer": sum(wers) / len(wers) if wers else None,
             "avg_s": sum(times) / len(times), "max_s": max(times),
             "speed": audio_s / sum(times), "vram_mb": peak_mb or None}
        results.append(r)
        wer_txt = "-" if r["wer"] is None else f"{r['wer'] * 100:.1f}%"
        print(f"  words wrong {wer_txt}, {r['avg_s']:.2f} s/call avg, {r['max_s']:.1f} s max, "
              f"{r['speed']:.0f}x real time, ~{r['vram_mb']} MB on the card", flush=True)
        del runner, backend
        gc.collect()

    print("\nSUMMARY (lower words-wrong is better)")
    for r in results:
        if "error" in r:
            print(f"  {r['model']}: failed ({r['error'][:120]})")
        else:
            wer_txt = "-" if r["wer"] is None else f"{r['wer'] * 100:.1f}%"
            print(f"  {r['model']:45s} wrong {wer_txt:>6}  {r['avg_s']:.2f} s/call  "
                  f"max {r['max_s']:.1f} s  vram ~{r['vram_mb']} MB")

    import html
    e = html.escape
    ok = [r for r in results if "error" not in r]
    out = ["<!doctype html><meta charset='utf-8'><title>Whisper model test</title><style>"
           "body{font:14px/1.45 system-ui,sans-serif;margin:16px}td,th{border-bottom:1px solid #ddd;"
           "padding:6px;vertical-align:top;text-align:left}table{border-collapse:collapse}</style>",
           f"<h1>Whisper model test</h1><p>{len(calls)} calls, {fixed_n} fixed by hand. "
           f"{datetime.now():%Y-%m-%d %H:%M}</p><table><tr><th>Model</th><th>Words wrong</th>"
           "<th>Avg s/call</th><th>Max s</th><th>Card memory</th></tr>"]
    for r in results:
        if "error" in r:
            out.append(f"<tr><td>{e(r['model'])}</td><td colspan=4>failed: {e(r['error'])}</td></tr>")
        else:
            w = "-" if r["wer"] is None else f"{r['wer'] * 100:.1f}%"
            out.append(f"<tr><td>{e(r['model'])}</td><td>{w}</td><td>{r['avg_s']:.2f}</td>"
                       f"<td>{r['max_s']:.1f}</td><td>{r['vram_mb']} MB</td></tr>")
    out.append("</table><h2>Calls</h2><table><tr><th>Call</th>"
               + "".join(f"<th>{e(r['model'].split('/')[-1])}</th>" for r in ok) + "<th>Your fix</th></tr>")
    for c in calls:
        fixed = c.get("corrected_at") is not None
        out.append(f"<tr><td>{c['id']}<br>{e(str(c['talkgroup_label'] or ''))}</td>"
                   + "".join(f"<td>{e(r['texts'].get(c['id'], ''))}</td>" for r in ok)
                   + f"<td><b>{e(c['transcript'] or '') if fixed else ''}</b></td></tr>")
    out.append("</table>")
    path = config.data_path / f"compare-models-{datetime.now():%Y%m%d-%H%M}.html"
    path.write_text("\n".join(out), encoding="utf-8")
    print(f"Report: {path.resolve()}")


if __name__ == "__main__":
    main()
