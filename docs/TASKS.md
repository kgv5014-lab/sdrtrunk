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
| S3 | A transcriber test writes `address-ranges.json` into the current folder; tests must write only to a temporary folder (rule 11) | no file left in `transcriber/` after a test run | `transcriber/tests` | | todo | |
| S4 | Overnight "second look": parked on branch `parked/second-look` (local-only code from 2026-11-21, needs `BackgroundJob` the worker no longer has; off in the live config). Revive on current code or drop | user decides | `transcriber/sdrtrunk_transcriber/second_look.py`, `worker.py` | | parked | |
| S5 | About 80 old `claude/project-thread-*` and feature branches on GitHub, all merged or abandoned: list which are merged; deleting them on GitHub needs the user's Yes | list in the report | GitHub (read-only until Yes) | | todo | |

## User's tasks

(Added by the coordinator from the user's instructions and `docs/plans/MASTER-PLAN.md`.)

| Id | Goal | Acceptance | Files / area | Owner | Status | Result |
|---|---|---|---|---|---|---|
