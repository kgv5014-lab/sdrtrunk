# SDRTrunk Plus: read before changing anything

SDRTrunk Plus is the user's fork of SDRTrunk (Java, Gradle) plus the call transcriber in `transcriber/` (Python:
Whisper, Ollama, the call log web page, the tray and the watchdog). Personal use, running live on this PC.

- **Rules for every change: [docs/RULES.md](docs/RULES.md).** Read them before the first edit. A change that cannot
  keep one says so in its report.
- **Order of work: [docs/plans/MASTER-PLAN.md](docs/plans/MASTER-PLAN.md).** Task board: [docs/TASKS.md](docs/TASKS.md)
  (edited by the coordinating session only). State of the project: [docs/STATUS.md](docs/STATUS.md).
- **User manual: `transcriber/README.md`** (and `README.md` for SDRTrunk Plus features). Anything the user can see
  that you add or change is described there in the same change, in plain words.

The rules most often needed:

1. This local repository is where work happens. GitHub (`origin`, a **public** fork) is pushed only when the user
   says so, and only by the coordinator. `upstream` (DSheirer/sdrtrunk) is fetch-only.
2. Never commit a personal file: settings, lists, recordings, call logs, databases, backups, keys. `.gitignore` and
   `tools/git-hooks/pre-push` guard this; never use `git add -f` on an ignored path or `git push --no-verify`.
3. The live system runs from here: SDRTrunk from `build\image` of this checkout, the transcriber from
   `E:\SDR-Stuff\sdrtrunk-transcriber`. Never edit, build into, stop or restart either; never run Gradle in this
   checkout (work in a worktree). Changes reach the live system only through `update-sdrtrunk-plus.bat`, which the
   user starts.
4. Transcriber tests: from the worktree's `transcriber` folder run
   `E:\SDR-Stuff\sdrtrunk-transcriber\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests`.
   Java: `gradlew.bat test` in the worktree. Report failures with their output, never as passed.
5. No package install (pip, Gradle dependency, Ollama model, tool) without asking the user.
6. One writer per file set: stay inside the files your task names; list other problems as follow-ups.
