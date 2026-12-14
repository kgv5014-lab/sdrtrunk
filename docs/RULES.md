# Rules for every change

Written 2026-12-14 when the work moved from claude.ai Project threads (which pushed straight to GitHub) to this local
repository with one coordinating session. The purpose: one place where the code lives, nothing personal ever
published, the live radio system never disturbed, and no change taking back what an earlier one achieved.

## A. Where work happens

1. **This repository is the source of truth.** `E:\SDR-Stuff\FreshSDRTrunk\BUILD\sdrtrunk`, branch `master`. Every
   task runs in its own worktree and branch, started by the coordinator; the coordinator verifies and merges into
   `master`.
2. **GitHub is a backup, pushed on the user's word.** `origin` is `kgv5014-lab/sdrtrunk`, which is **public**. Only
   the coordinator pushes, only `master` (and branches the user names), only after the user says so. No pull requests
   are needed for own work.
3. **Upstream SDRTrunk comes in as its own task.** `git fetch upstream`, merge `upstream/master` into a worktree
   branch, build and test there, then merge. Remote `upstream` has no push address on purpose.
4. **No code is edited outside the repository.** Not in the running transcriber folder, not in `build\image`.
   Something found only there is first copied into the repository and committed.

## B. Personal files and privacy

5. **Never committed:** `config.toml`, `codes.csv`, `places*.csv/json`, `corrections.csv`, `paging_tones.csv`,
   `vocabulary*.txt` (except the example), `address-ranges.json`, anything in `data/`, recordings, call logs,
   transcripts, databases, backups (`*.bak*`), logs, flags, API keys or tokens. The rules are in
   `transcriber/.gitignore`. A new kind of personal file adds its rule there in the same change.
   Check: `git check-ignore --no-index <path>`; `tools/git-hooks/pre-push` refuses a push if any pushed commit ever
   touched such a path, or a file over 5 MB.
6. **Examples are made up.** Test data and `*.example.*` files hold invented calls, units and addresses, or ones the
   repository already has. Nothing copied from the user's real call log.
7. **Never** `git add -f` an ignored path, `git push --no-verify`, or change `core.hooksPath`.

## C. The live system

8. **SDRTrunk runs from `build\image` of this checkout** and the transcriber from `E:\SDR-Stuff\sdrtrunk-transcriber`
   (its own `.venv`, a watchdog, a tray icon and a boot task). Never stop, restart, edit or build into either, and run
   no Gradle task in this checkout; build and test in worktrees.
9. **Deploying is the user's step.** `update-sdrtrunk-plus.bat` closes the programs, builds `master`, copies the
   transcriber files (never the personal ones) and starts everything again. The coordinator tells the user when
   `master` has something worth deploying; it does not run the updater itself.
10. **The transcriber's `.venv` is used read-only** to run tests. Installing or upgrading a package, an Ollama model or
    a Whisper model needs the user's Yes. A new dependency also goes into `requirements*.txt` (the updater installs
    from them when they change).
11. **Tests start nothing real:** no radio, no Ollama or Whisper model load, no window, no network service, no write
    outside a temporary folder.

## D. Keeping what works

12. **Run the tests of what you touched before reporting.** Transcriber, from the worktree's `transcriber` folder:
    `E:\SDR-Stuff\sdrtrunk-transcriber\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests`.
    Java: `gradlew.bat test` (or the test classes of the area) in the worktree. Compare with the baseline in
    `docs/STATUS.md`; a test that was green and is now red blocks the merge. Report failures with their output.
13. **New behaviour comes with a test.** A bug fix adds the test that would have caught it.
14. **Decoder changes are checked against recordings,** not only unit tests, where recordings exist; a decoder change
    states what it was checked on.
15. **The manual follows the change.** What the user can see or set is described in `transcriber/README.md` or
    `README.md`, and `config.example.toml` gains every new setting with a comment.

## E. How sessions work together

16. **One writer per file set.** A worker stays inside the files its task row names; other problems it finds are
    listed in its report as follow-ups, not fixed.
17. **`docs/TASKS.md` is edited by the coordinator only.** Workers report; the coordinator re-runs the acceptance
    check, records the result and merges.
18. **Reports are plain:** what changed, test results with numbers, what is not done or not verified.
