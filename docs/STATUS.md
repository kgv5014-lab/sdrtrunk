# Status of SDRTrunk Plus

Kept current by the coordinator after each merge.

## Where things are (2026-12-14)

- **Repository:** `E:\SDR-Stuff\FreshSDRTrunk\BUILD\sdrtrunk`, branch `master`. Remotes: `origin` =
  `kgv5014-lab/sdrtrunk` (public fork, pushed on the user's word), `upstream` = `DSheirer/sdrtrunk` (fetch only).
  Hooks: `core.hooksPath = tools/git-hooks` (pre-push guard for personal files).
- **Live SDRTrunk:** `build\image` of this checkout, built by `update-sdrtrunk-plus.bat`.
- **Live transcriber:** `E:\SDR-Stuff\sdrtrunk-transcriber` (not a git folder; personal files live there). Updated
  from `transcriber/` by the same updater.
- **Upstream:** merged up to DSheirer/sdrtrunk `9fbbbbe2` (2026-12-13, PR #116).

## Move to local-first (2026-12-14)

Until now changes were made in claude.ai Project threads that pushed to GitHub (PRs up to #116). On 2026-12-14:

- the local clone was fast-forwarded from 2026-12-04 to GitHub's `759c3acd`;
- code that lived only in the running transcriber folder was brought in: `compare_models.py` /
  `compare-models.bat` on `master`; the overnight second look (`second_look.py`, `second-look.bat`, two tests) on
  branch `parked/second-look` because it no longer imports on current code (task S4);
- `transcriber/.gitignore` now lists every personal file, `tools/git-hooks/pre-push` refuses pushes containing one;
- the updater builds this PC's commits and takes GitHub's only by fast-forward.

The live transcriber still runs the code from before these commits; the user deploys with
`update-sdrtrunk-plus.bat` when convenient.

## Evaluations (2026-12-14)

Read-only reports, each checked by a second reviewer: `docs/plans/E1-performance.md` (CPU and memory),
`docs/plans/E2-accuracy.md` (transcription accuracy), `docs/plans/E3-port-feasibility.md` (Java to Rust/C++). Main
points: the watchdog's PowerShell check costs about 14% of a core around the clock; SDRTrunk drops samples on all
dongles at once on busy days (cause to be measured: paging, CPU contention); Whisper is already set up right for
the Pascal cards; a full Rust/C++ port is not worth it. Proposed tasks T1-T7 are on the board.

## Merged, not yet deployed

Note for the next update: with T13 the updater has no record yet of what is installed, so it says so and builds
without asking. The 9 new Java libraries are already downloaded (S1), so the build needs nothing new from the internet
beyond what Gradle checks.


- T1 (2026-12-14): watchdog checks SDRTrunk without PowerShell; reaches the live transcriber with the next
  `update-sdrtrunk-plus.bat`.
- T11 (2026-12-15): map rebuilds cheap and rare. The first start after the update builds a new index (about 1-2 s) and places the last 30 days first, then the ~360,000 older calls left by the test bug slowly in the background.
- T9 (2026-12-15): a second transcriber copy refuses to start; reaches the live transcriber with the next update.
- T10 (2026-12-15): test network guard (tests only; nothing to deploy).
- T8 (2026-12-15): clean transcriber shutdown; reaches the live transcriber with the next update.
- T12 (2026-12-16): map rebuild edge cases after a restart (round 1); reaches the live transcriber with the next update.
- T13 (2026-12-16): the updater remembers what it last installed (takes effect with the next update itself).
- S2 (2026-12-16): test fix only (nothing to deploy).
- T3 (2026-12-14): `tools/drop-report` (runs from the repository; nothing to deploy).

## Fixed 2026-12-15 (T10)

Until T10, `tests/test_places.py` asked the LIVE transcriber for a full map rebuild on every full test run (Dec 14,
Dec 15 16:06). The live map is still re-placing ~470,000 calls from the 16:06 request; tests can no longer do this.

## Test baseline

- **Transcriber** (master + T12 round 1, 28470365, 2026-12-16, SDRTrunk and the transcriber stopped): 780 tests,
  780 passed, 0 failed, 96 s. With the live system running expect about 5 minutes (40-50 minutes when the PC is
  out of memory). Timing tests that wait for the worker (`wait_idle`, 30 s) can fail when the PC is starved;
  re-run them alone before calling them real.
- **Java** (S1, master's Java at b7e81957, 2026-12-16, SDRTrunk and the transcriber stopped): `gradlew.bat test
  --no-daemon --max-workers=3`: 1845 tests in 351 classes, 0 failed, 20 skipped, 21.5 minutes including compiling.
