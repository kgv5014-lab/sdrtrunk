# Summary scheduling and sample loss handoff

## Investigating a growing queue

Use the private /api/health response. summaries_queue remains the pending count. summary_stats.ready
excludes future jobs. Compare oldest_s, paused_s and jobs_per_min over several samples. A rising
paused_s with ready work means admission or slot contention. A flat pause counter and no progress
warrant checking Ollama errors and retry delays. The five-minute rate counts successful job checks
including skips and excludes failed attempts. catchup_s ignores arrivals and delayed jobs.
All times in the queue use the monotonic clock. The dictionary of second buckets is bounded.

In workload.py the generic deferred flag still gates recaps and Second Look. Only defer("summaries")
can admit a lone sub-100 ms report. The 100 ms cutoff is an initial conservative heuristic. Keep
the 60-second log horizon distinct from the tuner's accumulation period. Preserve the two-sample
recovery for serious pressure, live_busy and the shared nonblocking lock. No prompt or model changes.

## Tracing sample loss

SampleDropMonitor reads the controller's cumulative USB transfer error count on stream restart
and reporting boundaries. Counter regression clamps the delta to zero. No new per-buffer probe.
Workload._correlate retains 12 warnings and 62 monitor samples. It reads up to 128 KiB of
diagnostics/gc.log next to the logs directory only for fresh warnings. Custom log locations,
rotation, startup and long windows can leave partial coverage. A missing GC value means no matching
completed pause in that tail. Monitor wake delay is a scheduling proxy for the Python process.
It cannot measure the receiver thread's actual wait. Check a JVM flight recording before concluding
that GC or thread scheduling is responsible. Multiple tuners reporting gaps with low RAM suggest
checking host pressure. Repeated USB errors on one tuner warrant inspecting its USB path.

## Verification after deployment

Open System health on the private dashboard. Confirm a normal incident first waits, then clears.
Compare checks with live calls and with the background slot occupied. Check warnings against the
application log by tuner and timestamp. Compare similar traffic periods without builds running.
Avoid summing overlapping warning windows as elapsed audio loss. Older Java builds omit USB deltas.
No database migration or configuration edit is needed. Reverting the feature restores the earlier gate.
