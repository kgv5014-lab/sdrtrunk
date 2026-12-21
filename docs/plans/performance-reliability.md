# Performance and reliability handoff — 2026-12-20

Base commit `24fc8e4d`. These are source changes. The running system still uses the base release.
Read `docs/RULES.md` before continuing. Use a separate worktree for builds. Keep raw logs, recordings,
personal configuration and databases out of Git. The user runs the updater.

## Reception

* The baseline app log recorded eight loss warnings, five dispatcher warnings and five pairs of allocation
  errors in the first few minutes after startup. Loss warnings existed before that release too.
  One 60-second window estimated 3.826 seconds missing. The detector estimates deficits against host time.
  Warnings are throttled and cannot establish the cause or count missed calls.
* The JVM log recorded pauses of 385 ms, 275 ms and 635 ms. At 2.4 million samples/s and two bytes/sample,
  16 transfers of 65,536 bytes cover at most 218 ms. The new RTL2832TunerController default of 32 gives
  about 437 ms and costs another MiB per tuner. This is nominal capacity. Native USB behavior, shared bus
  pressure and scheduling determine actual protection. More buffers can increase latency during recovery.
  The largest recorded pause exceeds both depths. No changes to sample rate, DSP math or JVM flags.
* SampleDropMonitor tracks the maximum buffer arrival gap since restart or last warning. Gaps over two
  seconds still reset detection. A gap may be recoverable jitter. Compare the reported interval with
  safepoint and GC timestamps rather than attributing every warning to GC. Formatting is no longer shared
  across tuner threads.
* Dispatcher reuses a list per scheduled task and releases oversized batches. Capacity rejections are counted
  on the producer, reported on the consumer and rate limited. Queue bounds are unchanged. A blocked consumer
  may delay warnings. Compare dropped element totals, not just log line counts.
* A failed RTL center frequency command (-9) left FrequencyController publishing a center the hardware had
  rejected. It now updates requested and corrected centers only after the hardware accepts the tune. A later
  request can retry. This does not fix the USB error itself. If errors continue, correlate with tuner model,
  USB controller and concurrent tuning operations before changing channel assignment policy.

## Transcriber

A 30.6 s cleanup label covered a 30.5 s learned-hints history scan. Worker now times prompt preparation
separately. LiveHints uses one background reader with a separate read-only connection. The first prompt can
lack historical terms. Live incident context and configured vocabulary remain available. Refreshes reuse
older counts until replacement, exclude future history, and back off 60 seconds on errors. Shutdown signals
the SQLite progress handler and joins the reader. Offline comparisons retain synchronous history.

Audio cleanup reuses the band-pass result from station ID detection and uses sliding NumPy views for
overlapping frames. Synthetic 2.09 s and 10 s samples gave bit-identical results in the development check.
Do not extrapolate those CPU savings to the 30 s stall. Verify longer calls and voice quality separately.

## Repeatable comparison

1. In a separate worktree run `gradlew.bat --offline --max-workers=2 test --rerun-tasks`.
   From transcriber run `python -B -m pytest -q -p no:cacheprovider tests` with the existing virtual environment.
   From repository root run `python -B -m pytest -q -p no:cacheprovider tools/drop-report/tests`.
2. After user deployment, hold tuner assignments, sample rates and background tasks constant.
   Run matched 30-minute windows with `-Dsdrtrunk.rtl.transfers=16` and the default 32, alternating order.
   Restart between settings. Compare the first five minutes separately from steady state.
3. Use tools/drop-report/record-load.bat and the report README. New captures include DWM CPU in percent
   of one core. Divide by logical processor count to compare with whole-machine percentages. Older captures
   lack this counter. Avoid repeated GUI launches. Compare idle desktop and ordinary workload intervals
   separately. DWM CPU alone cannot rule out GPU contention.
4. Compare lost ms per tuner-hour, maximum delivery gap, dropped elements by stage, retune failures,
   GC pause duration, call latency and hint rebuild time. Watch for increased live delay or catch-up bursts.
   If loss or latency worsens, restore 16 via SDR_TRUNK_OPTS. If -9 persists, investigate hardware before
   increasing queue capacity. Inspect flight recordings for thread scheduling and allocation pressure.
5. No live comparison of the modified receiver has run. Raw diagnostic files remain local.

## Verification on 2026-12-20

* Java Gradle test completed in 10m08s. 1,897 discovered, 1,877 passed, 20 skipped, zero failures.
  This run started in the main checkout before the worktree guidance was checked. It ran the test task only.
  No runtime image build or updater was run. Use a separate worktree for subsequent runs.
* Full transcriber tests passed 952/952 in 147.91s in the verification worktree. Changed Python files were
  hash-checked against the source checkout. Drop-report tests passed 23/23. Mock updater checks passed
  124/124 for restart and 95/95 for decisions. Git diff whitespace check passed.
* During tests, ten DWM CPU samples spaced about five seconds apart averaged 3.575% of the four logical
  processors combined, maximum 10.5%. No GUI churn stress test or GPU measurement. No DWM settings changed.
  Gradle used at most two workers and the Python suite ran with below-normal priority.
* Pending user deployment and physical tuner acceptance testing. No production performance claims yet.
