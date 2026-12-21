# Accuracy review and workload handoff

Base cf94cd46. Read docs/RULES.md first. Related handoffs in this folder:
[monitor](workload-monitor.md), [scheduler](adaptive-scheduling.md), [dashboard](health-ui.md).
Changes are confined to the isolated workload-health worktree. No installed settings or device assignments edited.

## Data and inference

The review route and both APIs are private to the main transcriber server. No additions to the guest
allowlist. The dashboard links to /accuracy. GET /api/accuracy reads the latest 1,500 completed calls.
POST /api/accuracy/{call_id}/{better|same|worse|clear} records one local rating per change, with a
server check for hand edits and undo. No generated rating is a reference transcript. Check accuracy on
a sample with audio, include calls where the original won, and report how many were rated before
interpreting trends. Fields are local to this installation, not per reviewer.

db.py adds three tables on open. look_rating stores a vote, correction_review stores the first original
text on hand edit, and word_review stores raw text plus JSON word timing. There is no change to the
columns of calls. At each timing write, rows more than 2,000 IDs back are pruned. The review join selects
the last 50 timed IDs with matching raw text. Re-transcribed text from Second Look does not inherit
timing from unrelated words. Rating and correction metadata persist with the call log. Back up the DB
before deployment using the normal backup process. Older code ignores these additional tables.

For configured faster-whisper, backends.py retains word data only on accepted segments. The live worker
uses the winning self-check version, carries removed tone spans from audio.py and maps time back to the
recording including synthetic tone gaps. Confidence is an uncalibrated model probability. Synthetic tests
check mapping and persistence. Whisper.cpp and old recordings have no invented word timings. Compare
latency and replay alignment on actual audio before choosing to enable timing permanently.

Terms are case-folded alphabetic additions of at least four characters from two distinct corrected calls.
Older rows fall back to raw text. Patterns count the first three tokens of calls with at least four tokens,
at least three times under the same channel label. Repeated false positives can occur. No automatic prompt
changes, new external AI service, training or new dependency. Lists are computed on demand, not per poll.

## Hardware checks after user deployment

The launcher already selects the GTX 1070 for Whisper by UUID and reserves the GTX 1070 Ti for Ollama.
The monitor measures the actual NVIDIA devices without assuming CUDA indices correspond to display order.
One development snapshot had high CPU, low free memory and recent drops. It verified the gate decision
but cannot establish steady-state improvement. During matched idle and busy windows record time to live
transcript, lost ms per tuner-hour, queue rejections, GPU utilization and free VRAM, and background progress.
If either card remains full of idle model weights, inspect deferral reasons before adjusting VRAM thresholds.
Do not change GPU assignment or terminate DWM just to clear a reading.

Tests use simulated data, no model downloads, and no GUI launches. Run Gradle test from the isolated tree
and pytest -q -p no:cacheprovider tests in transcriber. Use the existing environment and -B. Then run
tools/drop-report/tests and both PowerShell updater checks. Confirm the private dashboard controls with
a browser after deployment. Check a call with leading tones, confirm audio seeking and verify guest denial.

Verification on 2026-12-21: Java 1,877 passed, 20 skipped, no failures. Python 1,001 passed.
Drop report 23 passed. Updater restart 124 and decision 95 checks passed. Worktree only.
The hardware probe observed two NVIDIA cards and found the active radio log. No production deployment.
