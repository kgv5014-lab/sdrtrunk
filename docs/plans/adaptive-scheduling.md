# Adaptive background scheduling

Scope: the transcriber process. The server assigns one Workload to its summary worker, scheduled recaps
and Second Look. See transcriber/sdrtrunk_transcriber/scheduling.py and the three consumers in that folder.
With [workload] enabled, background_slot checks current pressure and attempts a shared nonblocking lock.
Only one admitted background job uses the models at a time. A live transcription never acquires this lock.
Disable workload management in configuration and restart to restore the earlier admission behavior.

## What happens when the PC is busy

- A pending summary keeps its original due time, does not advance backlog progress and retries after one
  second. Notifications for the same incident coalesce. Due incidents still precede individual call summaries.
- Scheduled recap generation retries the latest eligible slot at least once a minute while the loop is free.
  The existing six-hour catch-up limit still applies. A manually requested recap bypasses this scheduling policy.
- A Second Look pass, including Run now, keeps its waiting state and only counts completed calls. The worker
  rechecks before each Whisper retry and before moving on to Ollama. It still honors quiet time, pause and
  shutdown. The existing status endpoint reports looked, changed and most for tonight, and last_pass counts.
  Changed means a replacement was accepted. It cannot establish correctness without a reference transcript.

## Limits and verification

Admission is cooperative. A running inference is allowed to finish, so a live call arriving after admission
can still contend for resources. The lock does not change device placement, unload models or preempt an active
kernel. It does not cover other processes, explicit manual recaps or live self-check. Under sustained pressure
background work can remain queued and scheduled jobs retain their normal age and catch-up limits.

From transcriber in an isolated worktree with the installed virtual environment run
python -B -m pytest -q -p no:cacheprovider tests/test_adaptive_scheduling.py tests/test_recaps.py tests/test_summaries.py tests/test_second_look.py.
The four admission tests cover failure cleanup, serialization, disable, shutdown, priority, duplicate
prevention and preservation of a manual Second Look pass. Tests use synthetic calls and model stand-ins.
For live validation compare similar radio-load windows with management enabled and disabled. Record queue
ages, Second Look progress, per-card load and free VRAM, model latency, and SDRTrunk loss warnings.
No live hardware or production configuration was changed for these tests.
