# System health and Second Look dashboard

Open the private /app#dashboard or /dashboard. Customize dashboard can show or hide System health and
Second Look, and move either to the top. Saved settings are per browser. At least one panel stays
visible. Existing layouts receive both new panels. Accuracy review links open /accuracy.

The browser asks for /api/health and /api/second-look alongside existing requests every 30 seconds,
or every two minutes in Low power. Refresh checks immediately. Hidden pages and disabled panels skip
requests. The monitor samples independently. Sample time, missing GPU readings, stale telemetry and
unavailable radio logs are shown explicitly. Radio losses and queue drops refer to warnings reported
in the last 60 seconds. Logs can aggregate longer periods. GPU utilization and VRAM in MiB are separate.
The display shows the scheduler's reasons for deferring background work.

Second Look displays the server's local hours, next pass or current state, reviewed and changed
counts and the fraction of the nightly call limit used. Changed counts are not accuracy scores.
Run now appears only when the server allows it. Pause tonight and Resume use the existing tray API.
Turn on and Turn off persist across restarts and override the TOML default. Each POST disables the
buttons until completion. The newest action supersedes any older status poll. A rejected or timed-out
command shows an error and requests the current state without resending the command.

Validation: tests/test_dashboard.py includes an optional Node DOM fixture covering two GPU cards,
unknown and zero readings, missing Second Look, nightly limits, control requests including duplicate
click suppression, rejected requests and hidden polling. Manual acceptance still needs phone layout,
visible state transitions under actual heavy reception and checking GPU readings against Task Manager.
