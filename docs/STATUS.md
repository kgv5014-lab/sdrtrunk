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

T7 (Rust channelizer kernel through FFM) stopped 2026-12-17: on a quiet PC it was 1.09x the Java Vector API
version at the live size, below the 1.3x bar; branch `worktree-wf_919cf47b-2f5-1` kept for reference, not merged.

## Deployed 2026-12-16 20:33 (master 7a9857da)

The user ran `update-sdrtrunk-plus.bat` with everything stopped; `update-installed-commit.txt` now records
7a9857da, and no package update is pending. Live since then: T1 (watchdog without PowerShell), T8 (clean
shutdown), T9 (single transcriber copy), T11 (cheap, rare map rebuilds), T12 round 1 (rebuild edge cases after a
restart), T13 (updater remembers what it installed), and the test-only T3, T10, S2. Checked at 20:38 from the logs: the
watchdog started Ollama, the transcriber and SDRTrunk; calls are recorded and transcribed; the web page answers;
the map is re-placing 1,524 recent calls (about 25 minutes). One harmless asyncio `ConnectionResetError` (a web
client hung up).

SDRTrunk's folder is now `build\image\sdr-trunk-windows-x86_64-vunknown`: upstream's `build.gradle` takes the
version from a `v*` git tag and this checkout has none, so the version is `unknown`. The watchdog found the new
folder by itself. Follow-up T15.

## Deployed 2026-12-17 21:32 (master 1fcde9b5)

The user ran `update-sdrtrunk-plus.bat` at 21:31; `update-installed-commit.txt` records 1fcde9b5. Live since then:

- T15 (2026-12-16): SDRTrunk's version is `1.1.0-plus` instead of `unknown`; the next update renames its folder to
  `sdr-trunk-windows-x86_64-v1.1.0-plus` (the watchdog, the tray and edit-mode.bat follow it).
- T5 (2026-12-17): Whisper's 600-character hint list gives place names, codes, corrections, learned hints and
  vocabulary each a share (today no place names reach Whisper); one `Call N hints ...` line per call in
  transcriber.log, which now rotates at 2.6 MB. vocabulary.txt gets about 190 characters when the list is full,
  last lines first.
- T6 (2026-12-17): incident history and the tone-name learner read only what changed; the ~90 history rows rewritten
  every minute stop; the search index skips same-text saves; web pages stop refreshing while hidden.
- T16 (2026-12-17): the channelizer's main sum uses the Java Vector API by default (256-bit vectors, SIMD setting on),
  bit-identical output; whole channelizer 1.43x faster on a quiet PC, 2.05% -> 1.43% of a core per tuner (8.2% -> 5.7%
  for 4 tuners). A few seconds on the old loop after start while a background warm-up prepares it. Way back:
  `SDR_TRUNK_OPTS=-Dsdrtrunk.channelizer.filter=java`.

Checked at 21:40: the watchdog (no windows, boot task) reports Ollama, the transcriber and SDRTrunk ok; SDRTrunk runs
from `sdr-trunk-windows-x86_64-v1.1.0-plus`; each channelizer logged the vector filter, and the warm-up switched to it
within a second of start.

Before the update, on 2026-12-17 SDRTrunk was killed at about 15:11 (its log stops mid-run, no shutdown, no crash
report) and the watchdog about a minute later (its log stops between checks 3 and 4): nothing ran from 15:12 to
21:32. Same silent watchdog stop on 2026-12-16 at 16:41. Cause unknown (no crash, no Windows event).

The tray icon has not been running since 2026-12-16 (only tray start in Windows' PowerShell log: 2026-12-16 16:40).
The no-windows start (boot task) runs in session 0 and cannot show it; the updater only replaces a tray that is
running; so only signing in, `start-tray.bat` or `start-everything.bat` bring it back.

## Deployed 2026-12-19 19:56 (master 6167b2db)

The user ran `update-sdrtrunk-plus.bat` at 19:55 (the first run of the T17 updater). Checked at 19:57 from
watchdog.log and the process list: `[tray] Tray icon started`; everything started once, with windows; T18 started
the stopped transcriber at once ('nothing listens on port 3000, though it finished a call 71 s ago'); the tray,
watchdog, transcriber and SDRTrunk all run unelevated (their command lines are readable from a normal window).
Live since then:

- T26 (2026-12-19): the watchdog no longer takes Gradle or test runs of SDRTrunk's code for a second SDRTrunk
  (it closed the live one three times on 2026-12-19). Needed before any Java work resumes.
- T18 (2026-12-17): the watchdog starts a stopped transcriber at once even if it finished a call just before
  (on 2026-12-17 21:41 it waited, and SDRTrunk's aviation mute clicks failed meanwhile).
- T17 (2026-12-17): every update ends with the tray icon running, and everything starts once, with windows or not
  as the tray's 'Open the windows when I'm signed in' says. After the first update with T17, check in Task Manager
  (Details, Elevated column) that the tray, watchdog, SDRTrunk and transcriber are not elevated.

Left over: Gradle's daemon from the updater's build, elevated, about 450 MB, until its idle timeout (T28).

## Deployed 2026-12-19 22:30 (master 762d3eb6)

The user ran `update-sdrtrunk-plus.bat` at 22:29. Checked 22:31-22:47 from the logs and the process list: tray
icon started; transcriber started at once (T18); SDRTrunk started; all unelevated; no Gradle helper left (T28).
SDRTrunk logged its diagnostics folder (T23): gc.log growing, flight recording pieces of about 12.8 MB every 7
minutes, so the 500 MB cap keeps about the last 4.5 hours, not 2 days (README overstates; follow-up). Hint lines
show `talkers 3` (T27). No upload failure in the first 17 minutes (33 earlier that day). Map version 8: re-placing
282,369 calls from 2026-11-19, 41,144 done at 22:47, about 1 h 41 m left. 'Couldn't obtain MASTER GAIN' in SDRTrunk's
log is old (1-5 a day since 2026-12-09), not from this update. Live since then:

- T19 (2026-12-19): no call lost between SDRTrunk and the transcriber when an idle connection closes (10 to 70
  calls a day were lost).
- T23 (2026-12-19): SDRTrunk keeps a diagnostics folder next to its logs (GC log, flight recording, crash reports);
  its log leaves out debug lines.
- T24 (2026-12-19): SDRTrunk's Mute Aviation Audio says so when the transcriber can't take the click.
- T25 (2026-12-19): about 77 MB/s less throwaway memory on the RTL path into the channelizer.
- T22 (2026-12-19): the overnight second look is back (off until `[second_look] enabled = true`): unsure calls get
  another careful try at night with hints from the calls around them; Undo on the call log. Every live careful retry
  now keeps both versions.
- T29 (2026-12-19): a made-up trailing 'Thank you.' is dropped; recent units read out are never cut as a hint echo.
- T22b (2026-12-19): town clues. A street name in several towns gets its town from a cross street, the units
  sent, a tone-out, the dispatch before or a recent incident; the map popup says how. Map version 8: the next
  start re-places the last [map] rebuild_days of calls.
- T20 (2026-12-19): the call log saves with synchronous=NORMAL (a Windows crash or power cut can lose the last
  seconds of saves); pages that refresh get 'nothing changed' with one tiny query (6 instead of 129 per refresh).
- T21 (2026-12-19): the careful retry can't win by leaving out a street or unit; a learned fix applies from the
  second time it is made; Whisper's libraries are pinned to the versions on this PC (the update runs pip once and
  installs nothing).
- T27 (2026-12-19): Whisper's hint list now names the unit talking (from its SDRTrunk alias, or the call sign
  learned for its radio ID) and the units heard on the same talkgroup in the last 10 minutes.
- T28 (2026-12-19): the updater's build leaves no admin Gradle helper (about 450 MB) running afterwards.

## Bark alerts stopped 2026-12-16 to 2026-12-20 (fixed by opening the Bark app)

Bark's message history had no real alert after 2026-12-16 02:00, though the transcriber sent every alert and Bark's
server answered success. Direct test pushes, then a replay of a real alert through bark_push with the live settings,
arrived after the user opened Bark; the next real alert (13:32 Structure fire) arrived too. Likeliest cause: Bark's
Apple registration had gone stale until the app was opened. README now says to open Bark if this happens again;
T31 logs Bark's answer for every alert.

## Deployed 2026-12-20 ~23:20 (master 7d62839c)

The user ran the updater after Codex's two commits (24fc8e4d, 7d62839c; see C1 on the board). Live since then: T31
(Bark and ntfy answers logged per alert) and Codex's changes (upload retry and duplicate handling rework, diagnostics
retention, aviation mute ordering, alert logging, 32 RTL USB transfers per tuner, retune recovery, dispatcher reuse,
background learned-hint refresh, faster audio cleanup).

Found 2026-12-20 in the T23 GC log: 46 safepoint stops over 0.5 s (up to 5.3 s, nearly all time-to-safepoint) on
2026-12-20, almost all while builds or test suites ran (17:05-18:31, 22:42-23:15); one overnight. Builds and tests on
this PC starve SDRTrunk's threads and are a likely cause of sample drops. The user chose not to act on it for now.

## Merged, not yet deployed

- T32 (2026-12-20): second look controls from the tray and the call log, without a restart.

## Fixed 2026-12-15 (T10)

Until T10, `tests/test_places.py` asked the LIVE transcriber for a full map rebuild on every full test run (Dec 14,
Dec 15 16:06). The live map is still re-placing ~470,000 calls from the 16:06 request; tests can no longer do this.

## Test baseline

- **Transcriber** (master 7d62839c + T32, 2026-12-20, BelowNormal, PC loaded by another test run): 976 tests, 975
  passed; test_map_rebuild's second-request test timed out (passes alone 3 of 3). Before: a63c1ce5: 936 passed in 60 s. Before: cbeeb000 (+ T22, T29): 929; + T22b: 877; master + T18 (2026-12-17): 810 in 1011 s (PC busy);
  master + T5 + T6 (9c5bb8c2): 803 passed in 176 s. Before: 780 passed in 96 s on 28470365 with the live system stopped. With the live system running expect about 5 minutes (40-50 minutes when the PC is
  out of memory). Timing tests that wait for the worker (`wait_idle`, 30 s) can fail when the PC is starved;
  re-run them alone before calling them real.
- **Java** (master 7d62839c + T32, 2026-12-20, live system running, BelowNormal): 1897 tests, 0 failed, 20 skipped,
  10.4 minutes. Before: a63c1ce5 (+ T19, T23, T24, T25): 1892 tests in 6.8 minutes. Before: master + T16 (2026-12-17): 1862 tests, 0 failed, 20 skipped.
