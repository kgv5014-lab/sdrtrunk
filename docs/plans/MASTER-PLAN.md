# Master plan

The order of work for SDRTrunk Plus. Written by the coordinator from the user's instructions; the task board
(`docs/TASKS.md`) holds the rows.

## Goals

From the user, 2026-12-14:

1. **Use less CPU and memory** (SDRTrunk and the transcriber) on this PC: i5-7600K (4 cores, 4 threads), 16 GB
   RAM, GTX 1070 and GTX 1070 Ti (Pascal: no tensor cores, slow FP16).
2. **More accurate transcriptions** while running live.
3. **Evaluate, as a possible side project,** whether moving from Java to Rust, C++ or another more efficient
   language would save memory and CPU. Feasibility first; no port is started without the user's Yes.

Evaluations E1-E3 come first (read-only reports); their findings become implementation tasks, which the user
picks and orders.

## Order

1. Done 2026-12-14: evaluations E1-E3 (reports in this folder).
2. Measure first: T3 (drops against load) and T2 (GC log, JFR). E1 and E3 agree that the live problem is sample
   drops on all dongles at once, not RAM; no SDRTrunk tuning before the numbers.
3. Quick, measured win: T1 (watchdog). Can run alongside T3 (different files).
4. Accuracy: T4 (benchmark) before any accuracy setting changes; T5 (hint list) can run alongside.
5. Transcriber housekeeping T6; then SDRTrunk changes chosen from E1 by what T2/T3 show.
6. Setup follow-ups S1 (Java baseline) before the first Java change; S3 before the first transcriber change.
7. Side project T7 only on the user's Yes.
8. 2026-12-19, user's list: wave 1 runs together (no shared files): T19 (lost uploads), T20 (database and pages),
   T21 (accuracy small fixes), T23 (SDRTrunk diagnostics and log level), T24 (mute feedback), T25 (less memory).
   Wave 2: T22 (second look and retry versions) once T20 and T21 are merged. Full Java suite in quiet hours
   before merging any Java task.

## How work is run on this PC

The PC (4 cores, 4 threads) also runs the radio. E1 P5: builds, tests and agent sessions compete with SDRTrunk and
may cause drops. Workers run Gradle and pytest at below-normal priority where possible, with fewer Gradle workers,
and heavy builds avoid the busy hours (12-23h) when the user agrees.
