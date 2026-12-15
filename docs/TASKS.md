# SDRTrunk Plus task board

The single list of work. Edited by the coordinating session only (rule 17): workers report, the coordinator re-runs
the acceptance check, records the result here and merges.

Status: todo / proposed / running / review / done / blocked / parked. Owner: the worker session's name, then the
model chosen for it and why.

## Acceptance

Every task, on top of its own row:

- Transcriber tests (from the worktree's `transcriber` folder):
  `E:\SDR-Stuff\sdrtrunk-transcriber\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests`
  no test worse than the baseline in `docs/STATUS.md`.
- Java changes: `gradlew.bat test` in the worktree, no test worse than the baseline (S1 records it).
- No personal file in any commit (`tools/git-hooks/pre-push` passes for the branch).

## Setup follow-ups (2026-12-14)

| Id | Goal | Acceptance | Files / area | Owner | Status | Result |
|---|---|---|---|---|---|---|
| S1 | Java test baseline: run `gradlew.bat test` in a worktree and record passed / failed / skipped and the time it takes | numbers in `docs/STATUS.md` | read-only + `docs/STATUS.md` | | todo | |
| S2 | `test_checker.py::test_checker_hides_whisper_until_typed_and_scores_it` fails on master (`/api/checker/pick` adds 0, expects 2); also fails on GitHub's master before the move | test green, others unchanged | `transcriber/sdrtrunk_transcriber` (checker), `transcriber/tests/test_checker.py` | | todo | |
| S3 | A transcriber test writes `address-ranges.json` into the current folder; tests must write only to a temporary folder (rule 11) | no file left in `transcriber/` after a test run | `transcriber/tests` | | done (in T10) | |
| S4 | Overnight "second look": parked on branch `parked/second-look` (local-only code from 2026-11-21, needs `BackgroundJob` the worker no longer has; off in the live config). Revive on current code or drop | user decides | `transcriber/sdrtrunk_transcriber/second_look.py`, `worker.py` | | parked | |
| S5 | About 80 old `claude/project-thread-*` and feature branches on GitHub, all merged or abandoned: list which are merged; deleting them on GitHub needs the user's Yes | list in the report | GitHub (read-only until Yes) | | todo | |

## User's tasks

(Added by the coordinator from the user's instructions and `docs/plans/MASTER-PLAN.md`.)

| Id | Goal | Acceptance | Files / area | Owner | Status | Result |
|---|---|---|---|---|---|---|
| E1 | Evaluate CPU and memory use of SDRTrunk (Java) and the transcriber (Python, Whisper, Ollama) on this PC: where it goes, ranked fixes with expected gain, risk and how to measure | report `docs/plans/E1-performance.md`, every claim tied to a file:line, checked by a second reviewer | read-only; report only | coordinator workflow (2026-12-14) | done | 30 ranked items P1-P30; biggest measured wastes: watchdog PowerShell every 30 s (~14% of a core), Process Explorer (~40% of a core); SDRTrunk drops samples on all 4 dongles at once on busy days, likely PC-wide stall (paging or CPU), to be measured |
| E2 | Evaluate transcription accuracy: the path from SDRTrunk's audio to the final text, ranked improvements, and a way to measure accuracy before and after | report `docs/plans/E2-accuracy.md`, same check | read-only; report only | coordinator workflow | done | 22 items A1-A22; pipeline already follows best practice for Pascal (large-v3-turbo int8); first build a fair benchmark on calls the user types blind, then test one setting at a time |
| E3 | Feasibility (side project): would moving SDRTrunk from Java to Rust or C++ (or parts of it) save memory and CPU, how much, at what cost, and cheaper ways to get most of it | report `docs/plans/E3-port-feasibility.md`, same check | read-only; report only | coordinator workflow | done | Full port not worth it: 60-150 person-months for ~0.2-0.5 GB and 10-30% CPU. DSP already SIMD. Cheaper options X1-X11; smallest side experiment X9 (channelizer loop in Rust/C++ behind FFM) |
| T1 | Watchdog: check SDRTrunk with `tasklist` on the known process; PowerShell query only for discovery (E1 P3) | measured CPU per check drops from ~4.4 s to under 0.1 s; watchdog tests green | `transcriber/sdrtrunk_transcriber/watchdog.py`, its tests, `transcriber/README.md` if visible | t1-watchdog (Opus, own worktree; a duplicate t1-watchdog-2 was stopped) | done | a3d86dc5, merged 2026-12-14: routine check 12.5 ms CPU instead of 4.4-5.1 s, PowerShell only when java processes change; 731 tests, 730 passed, 1 known failure (S2), re-run by coordinator. Follow-ups: Ollama tray check still runs tasklist every 30 s; `transcriber_pids` still uses PowerShell (rare) |
| T2 | Measure SDRTrunk: GC log, JFR and jcmd in the image, fixed crash-file folder (E1 P1, E3 X6) | image builds in a worktree; flags documented in `README.md` | `build.gradle`, `README.md` | | proposed (needs folder choice) | |
| T3 | Measure drops against load: script that lines up SampleDropMonitor / queue-full per hour with CPU, paging and transcriber activity (E1 P2, E3 X1) | script runs read-only on logs and typeperf, prints ms lost per hour | new files under `tools/drop-report/`, one line in `README.md` | t3-drop-report-2 (Opus, own worktree; duplicate t3-drop-report's 0d85aab7 not used) | done | 446747ae, merged 2026-12-14; 23 tests pass (re-run). 7 days: 5,874 drop warnings, ~2,858 s lost; 66% of drop minutes on 3-4 tuners; worst 15-16h; lost time tracks retune errors (r 0.73). Next: user runs `tools/drop-report/record-load.bat` for a few busy days, then `drop_report.py --load` |
| T4 | Accuracy benchmark: blind reference set (git-ignored), one fair scorer, benchmark runs the live pipeline, keep losing retry text (E2 A1-A4) | scorer and benchmark tested on invented calls; user can run it on their set | `transcriber/sdrtrunk_transcriber` (whisper_check, compare, checker, worker), tests, README | | proposed (user types 150-250 calls) | |
| T5 | Hint list: log what it holds per call; size limits for codes, corrections, vocabulary (E2 A5) | tests show place names keep their share | `transcriber/sdrtrunk_transcriber/hints.py`, tests | | proposed | |
| T6 | Transcriber housekeeping: search index only on text change, tone learner and incident sync incremental, web pages idle when hidden (E1 P8, P13-P15) | tests green; fewer DB writes per call | `db.py`, `tones.py`, `incidents.py`, `webapp.py`/`web` | | proposed (P8 `synchronous=NORMAL` needs Yes) | |
| T8 | Clean shutdown: background workers (incident map first) stop before the call database closes; no 'Cannot operate on a closed database' at shutdown (seen 2026-12-15) | test: stop with a backlog queued leaves no worker touching the closed db; full suite no worse | `transcriber/sdrtrunk_transcriber/incidents.py`, `server.py`, other workers' `stop()` in the shutdown list, tests | t8-clean-shutdown (Opus, own worktree) | done | c2bcfe5d, merged 2026-12-15: map, Whisper, recordings, aircraft, history, summaries, recaps and alerts stop after the work in hand; waiting calls are left for the next start; db closes only when all stopped. New `test_shutdown.py`. Coordinator re-run without `test_places.py` (T10): 678 tests, 677 passed, 1 known failure (S2) |
| T9 | Single copy: a second transcriber started by hand (e.g. `start-transcriber.bat` while the watchdog's copy runs) says "already running" and exits before loading models or touching the database (seen 2026-12-15 15:53) | test: with the port or a lock held, start exits early with a clear message; full suite no worse | `transcriber/sdrtrunk_transcriber/__main__.py` (and `server.py` startup), `start-transcriber.bat`, tests, `transcriber/README.md` | t9-second-transcriber-co (Opus, own worktree) | running | |
| T10 | URGENT: tests must never reach the live transcriber. `tests/test_places.py` runs `fetch_places.main` unmocked, which POSTs `/api/map/rebuild` to 127.0.0.1:3000 and restarts a full rebuild of ~470,000 calls on the live map (Dec 14 and 2026-12-15 16:06). Add a conftest guard that blocks all real network/localhost access in tests; fix the test; includes S3 | full suite passes with the guard; no new 'Placing calls on the map: N to go' in the live log after a full run | `transcriber/tests/conftest.py`, `tests/test_places.py`, `tests/test_address_fix.py`, other tests the guard exposes; `fetch_places.py` only if needed | t10-tests-never-reach-th (Opus, own worktree) | done | 657415a0, merged 2026-12-15: conftest guard blocks sockets, urlopen and non-local DNS (`NetworkBlocked`); opt-out marker `allow_local_server` for a test's own server only (3000/3001/8080/8443/11434 always blocked); fixed leaks in test_places (live map rebuild, Census download, S3), test_aircraft, test_grouping, test_scan_focus, test_service. Coordinator full run on master+T10: 747 tests, 746 passed, 1 known failure (S2); no stray files; live log showed no new rebuild |
| T11 | Map rebuilds cheap and rare: re-place only recent calls (`[map] rebuild_days`), a second request keeps progress, the placer yields while the radio is busy, clearing the map does not rewrite the search index | tests for each; full suite no worse | `incidents.py`, `db.py` (map functions), `server.py` (rebuild endpoint), `config.py`, `config.example.toml`, tests, `transcriber/README.md` | t11-make-map-rebuilds-ch (Opus, own worktree) | running | |
| T7 | Side experiment: channelizer loop in Rust or C++ behind FFM, added to calibration; stop unless >= 1.3x the Vector API version (E3 X9) | benchmark numbers | new native module, `dsp` channelizer | | parked (needs toolchain install, user's Yes) | |
