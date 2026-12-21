# Adaptive workload monitor handoff

The Windows service samples counters in sdrtrunk_transcriber/workload.py on a single daemon thread. All requests and background schedulers read the last published snapshot in memory. The dashboard does not start another sampler. The worker's live_busy callback is read at decision time. It must remain a cheap queue/state check.

## Timing and policy

- A sampling iteration runs every ten seconds plus probe time. The first CPU value is unknown until GetSystemTimes can be differenced. GlobalMemoryStatusEx supplies available physical RAM. Non-Windows hosts can run without either.
- Optional NVIDIA sampling launches one hidden nvidia-smi command per iteration with a three-second timeout. Each device has its own index, model, utilization and VRAM counters. Unsupported values stay unknown. This is a conservative system-wide gate. It cannot infer model ownership or move models. No model, driver, clock, process priority or GPU binding changes.
- Two consecutive samples at or above the configured CPU or same-card GPU threshold defer new background calls. Low available system memory or GPU memory, logged sample loss, queue rejection and current live traffic apply immediately when observed. One busy GPU can pause work even if the other is idle. Persistent unrelated graphics workloads may justify disabling GPU sampling or adjusting thresholds.
- Sensor pressure clears after two calm readings. Stale snapshots older than 40 seconds do not gate work. Current live traffic still can. An idle GPU with models resident can remain low on VRAM indefinitely. Inspect the reasons and device usage before tuning.
- Setting workload.enabled to false bypasses scheduling deferrals and keeps monitoring. Set workload.gpu to false to avoid NVIDIA probes. A blank workload.log_path selects Java directory preferences and then the home SDRTrunk logs directory. A custom path names the application log file, relative to the configuration folder or absolute.

## Interpreting the radio counters

The sampler reads only the last 128 KiB of the current application log. It adds estimated milliseconds over all tuner warnings and rejected dispatcher elements **logged** in the last 60 seconds. A warning can summarize a much longer period. Large bursts, rotation, a stale file, the wrong user's Java settings or suppressed warnings can undercount. A readable file with no recent warnings shows zero. An inaccessible file shows unavailable. Never sum consecutive dashboard readings since their windows overlap.

## Verification

Run the existing virtual environment's Python with -B -m pytest -q -p no:cacheprovider tests/test_workload.py from transcriber. Three tests passed using synthetic counters, log files and subprocess output. An independent read-only workstation sample detected both GTX cards, the application log and system memory, and correctly deferred work under memory pressure and recent loss. This is not a before/after reception benchmark. After deployment verify recovery under normal load, missing-driver behavior, and sustained high load with normal foreground radio traffic. Keep raw logs local.
