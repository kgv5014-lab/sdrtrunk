# E1: CPU and memory use of SDRTrunk Plus on this PC

> **Date:** 2026-12-14. **Read-only evaluation.** SDRTrunk and the transcriber were **not running** during it, so
> there are no live CPU, heap or VRAM figures for them. Nothing was changed on the live system: nothing edited,
> built, installed, stopped or started.
>
> **Method:** two investigators (Java side, Python side) read the code, the stored settings, SDRTrunk's daily logs
> and took a few process samples. A third reviewer re-checked every finding against the code and logs. This report
> uses the reviewer's corrections. "Measured" means a number someone read off this PC. "Estimate" means a number
> worked out from code or general knowledge, not measured here.
>
> "One core" means one of the four CPU cores. 100% of one core is 25% of the whole CPU.

## 1. Summary

**The real problem: SDRTrunk loses radio samples on busy days.** On 2026-12-07 the four dongles together lost about
36 minutes of samples (about 9 minutes each), mostly between 07:00 and midnight, often in bursts of several seconds
(measured from the log). In 4 of 5 cases three or four dongles lost samples in the same minute. Something stalls
the whole PC or the whole Java program, not one dongle or one USB port. What that is has not been measured yet.

**What uses the CPU and memory today:**

- SDRTrunk itself: 4 dongles at 2.4 MS/s, 96 channels each, and 35 or more channels being decoded. Its radio
  code is already well tuned (vector code measured 2.4 to 12.9 times faster than plain code on this CPU). Its live
  CPU and memory were not measured.
- Two measured wastes that run around the clock:
  - The watchdog starts a new PowerShell every 30 seconds to check SDRTrunk. Each start costs about 4.3 seconds of
    CPU, so about 14% of one core all the time.
  - Process Explorer, left open, uses about 40% of one core all the time.
- Development work on the same PC (builds, tests, agent sessions) took 1 to 4 cores' worth of CPU in the samples.
- Memory is already tight with the radio programs off: 3 GB of 16 GB free, and the page file in use (measured).
  SDRTrunk then adds 1 to 3 GB, and Ollama's model holds several GB more while loaded.

**What matters most, in order:**

1. **Measure first (P1, P2).** Turn on SDRTrunk's GC log and flight recorder, and log memory paging next to the
   drops for a few busy days. That tells whether the stalls come from memory running short (paging), Java pauses or
   other programs taking the CPU. Cheap, and every later decision depends on it.
2. **Stop the two measured CPU wastes (P3, P4).** Together about half a core back, around the clock (measured).
3. **Keep development builds and tests off the PC during busy radio hours, or run them at low priority (P5).**
   Likely large, not yet measured.
4. **If P2 shows paging: free memory (P6).** Close resident programs, size SDRTrunk's memory from data, or put the
   PC back to 32 GB of RAM as it had in April 2025. Possibly the biggest single fix; not measured.

The Whisper and Ollama setup is already sensible for these graphics cards. Most transcriber items are small
clean-ups. All Ollama items only matter if summaries are turned on in the live settings, which could not be checked
(they are off by default).

## 2. What we know (measured)

| What | Value | Source |
|---|---|---|
| CPU | i5-7600K, 4 cores, no hyper-threading, 3.8 GHz (stock) | WMI |
| RAM | 2 x 8 GB DDR4-2133 = 16 GB. An April 2025 crash log shows 32 GB at that time | WMI; `E:\SDR-Stuff\SDRTrunk\bin\hs_err_pid12196.log` |
| Free RAM, radio stack off | 3,044 MB of 16,299 MB; about 24.3 GB committed; page file 1,295 MB in use (2,188 MB peak). Earlier readings that day: 6,328 MB and 4,930 MB free | Win32_OperatingSystem, Win32_PageFileUsage |
| Largest memory users, radio stack off | Windows Defender 1,051 MB, an agent session 1,014 MB, testhost 499 MB, OneDrive 498 MB, Chrome | process list |
| Graphics cards | GTX 1070: desktop plus Whisper, 1,190 MiB used by the desktop. GTX 1070 Ti: Ollama only, 0 MiB used (idle) | nvidia-smi; `transcriber/use-whisper-gpu.bat:9,19`; `transcriber/start-ollama.bat:7,28` |
| SDRTrunk memory settings | `-Xms1g -Xmx3g`, G1 collector (default), compact object headers off. No GC log, no flight recorder, no crash-file location | `build.gradle:205-215` (Windows), `220-229` (Linux) |
| SDRTrunk heap as logged | Committed shown as "1GB" on 34,308 lines and "2GB" on 130 lines on 12-07. The live set after GC is unknown | MemoryUsageLogger lines in `20261207_sdrtrunk_app.log` |
| Sample drops, 12-07 | 3,123 drop warnings (E4000 893, R820T-11 818, R820T-12 518, R828D 894). Lost per report: median 331 ms, p90 1.8 s, p99 4.5 s, max 8.2 s. Total 2,168 s (about 36 tuner-minutes). 2,581 reports cover windows of 65 s or less, so losses repeat minute after minute | `E:\SDR-Stuff\SDRTrunk\SDRTrunk\logs\20261207_sdrtrunk_app.log`; monitor at `TunerController.java:753-758`, `SampleDropMonitor.java:53,139-200` |
| Drops by time of day | 3-7 per hour at 03-05h, 159 at 07h, up to 234 at 16h, 150-234 per hour 12-23h. 12-10: 1,330 warnings; 12-11: 1,011 | same logs |
| Drops on several dongles at once | 982 of 1,440 minutes had a drop; in 79% of them 3-4 dongles dropped together | same log |
| Queue overflows, 12-07 | 461 "queue is full": 295 polyphase buffer (holds 1 s of samples), 138 per channel, 28 IFFT. 91 of the 92 polyphase-overflow minutes also had drops | same log; `PolyphaseChannelManager.java:76,107` |
| Log volume | 1.5-11.7 MB a day. On 12-07, 28,786 of 68,847 lines were one TunerManager message ("Unable to source channel"), plus 1,157 retune errors | same logs; `TunerManager.java:773-774`; `PolyphaseChannelSourceManager.java:469,478` |
| Dongle USB layout | All four on USB bus 1, ports 7.1.2, 7.1.3, 7.2, 7.3 (nested hubs, one root port). Load 19.2 MB/s, well inside USB 2.0 | SDRTrunk log |
| Vector speed-ups chosen by calibration | Channel DFT 4.5x, FIR 5.6x, FM demodulator 12.9x, half-band 2.5-3.4x, P25P1 sync 3.0x. FFT V3 and YSF not yet calibrated (the live build of 12-04 predates them) | registry `HKCU\Software\JavaSoft\Prefs\io\github\dsheirer\vector\calibrate\result` |
| Spectrum display | Off, and fully torn down while off | stored setting; `MainSpectralDisplay.java:110-145` |
| Watchdog SDRTrunk check | 4.2-4.5 s of CPU per run (5 runs, two people); a bare PowerShell start 3.1-3.2 s; `tasklist` 16-62 ms. Runs every 30 s. CPU was at 100% from other programs while measuring | `transcriber/sdrtrunk_transcriber/watchdog.py:79-84,203-211,717-720`; `config.py:505` |
| Process Explorer | 31,142 CPU-seconds since 12-13 16:25 (about 39% of one core on average); 42-46% of one core in 3-5 s samples | Get-Process, twice |
| Development load in one sample | pwsh 31% and 22%, agent sessions 17%, 16%, 8%, testhost 15% of one core, plus VBCSCompiler and vbdecomp (vbdecomp 142% in another sample; three copies, 77 MB, likely short-lived build tooling) | process samples |
| Ollama idle | `ollama serve` at 54 MB, no model loaded | Get-Process |
| Crash files | The two `hs_err` files in the repo root are Gradle build crashes, not SDRTrunk. The last SDRTrunk crashes found are from JDK 23 (April 2025 and one in Nightly), before compact headers existed | `hs_err_pid29024.log:19`, `hs_err_pid30184.log:19`; `E:\SDR-Stuff\SDRTrunk\bin\hs_err_pid12196.log`; `E:\SDR-Stuff\SDRTrunk\Nightly\bin\hs_err_pid21792.log` |

What these numbers say together: the dongle drop counter runs before any queue, so it measures samples arriving over
USB. When the 1-second polyphase queue overflows in the same minutes, the whole Java program fell more than a second
behind. Possible causes: Java GC pauses, Windows paging the Java heap out, or other programs taking the CPU. None of
these can be told apart with today's logging. A slow USB bus would lower the input and could not overflow the queue,
so USB is an unlikely cause.

## 3. Recommendations, ranked

Gains are estimates unless the column says "measured". Effort: S = hours, M = a day or two, L = more. "User" means
the user has to decide, buy, install or do something by hand.

| Id | Title | Gain | Effort | Risk | How to measure | Files an implementation task would touch | Needs the user |
|---|---|---|---|---|---|---|---|
| **P1** | **Measure first:** turn on GC log, flight recorder (JFR) and a fixed crash-file folder for SDRTrunk | No direct gain. Turns every later item into a measured decision. JFR costs about 1% CPU (outside source) | S | Low; a few hundred MB of disk in the log folder | After a busy day: `gc.log` pause times, any full GC; `.jfr` in JDK Mission Control (thread CPU, allocation, GC pauses), lined up with drop times | `build.gradle` | Choose the folder for `gc.log` and `.jfr` (for example the SDRTrunk logs folder). Deploy through `update-sdrtrunk-plus.bat` |
| **P2** | **Measure first:** log memory paging and CPU next to the drops for a few busy days; report "ms lost per hour" instead of counting warnings | No direct gain. Settles whether paging, other programs or Defender cause the drops | S | None | `typeperf "\Memory\Pages Input/sec" "\Memory\Available MBytes" "\Process(java)\Page Faults/sec" "\Process(*)\% Processor Time" -si 5 -o <file>.csv`; then line up with drop times in the SDRTrunk log. Include MsMpEng (Defender) CPU | none (a measuring step); optionally a small script under `tools/` | Run it (or let a task start it) during normal use |
| **P3** | Watchdog: check SDRTrunk with `tasklist` on the known process, use the PowerShell query only for discovery (start, process gone, about every 10 min) | **Measured:** about 14% of one core freed around the clock (about 3.5% of the CPU); maybe somewhat less when the PC is idle | S | Low. A second SDRTrunk copy could go unnoticed for up to the discovery interval; `tasklist` wording depends on Windows language | CPU time of `powershell.exe` children of the watchdog before and after; `watchdog.log` still shows the checks | `transcriber/sdrtrunk_transcriber/watchdog.py`, `transcriber/tests/test_watchdog.py` | No |
| **P4** | Close Process Explorer when not needed, or lower its refresh rate and hide its graphs | **Measured:** about 40% of one core freed (about 10% of the CPU) | S | None | Get-Process CPU time before and after; drops per day | none | Yes: the user's own habit |
| **P5** | Keep development builds, tests and agent sessions from competing with the radio: run them at below-normal priority with fewer Gradle workers, and avoid them in busy radio hours | Unknown until P1/P2 line drops up with build times. A build can take 1-4 cores for minutes | S | Low; builds take longer | Drop times against Gradle, pytest and agent activity | the user's own `gradle.properties` (`org.gradle.workers.max=2`, short daemon idle time); start commands with `start /BELOWNORMAL` | Yes: a build set-up decision for the coordinator and the user |
| **P6** | If P2 shows paging: free memory. Close resident programs (browser tabs, OneDrive, idle agent sessions); size SDRTrunk's `-Xms`/`-Xmx` from the measured live set; keep Ollama's model unloaded when idle; consider going back to 32 GB RAM | Possibly the largest single fix for the drops on all dongles at once; **not measured** | S (settings) to L (RAM) | Low. Too small an `-Xmx` would crash SDRTrunk (it exits on out-of-memory) | P2 log: hard page faults and free MB before and after; drops per hour; `gc.log` heap after GC | `build.gradle` (heap only, after P1 data) | Yes: which programs to close; buying RAM |
| **P7** | Check whether the polyphase filter loop is vectorized by Java's compiler; only if not, add a vector version under calibration | About 0 if it is vectorized (likely); up to about 2-4% of one core per dongle (about 10-15% for all four) if not | S to check, M to fix | Medium for a fix: output must stay bit-identical (existing golden test) | Existing channelizer benchmark with `-XX:+PrintCompilation` or JFR; JFR CPU share of `ComplexPolyphaseChannelizerM2.process` | `src/main/java/io/github/dsheirer/dsp/filter/channelizer/ComplexPolyphaseChannelizerM2.java` (and calibration classes if a fix is needed) | No |
| **P8** | Transcriber database: rewrite the search index only when the text changes, and set `synchronous=NORMAL` | Fewer disk writes and shorter database lock holds on every call; milliseconds to tens of ms per update | S | Low. Trigger must be dropped and recreated correctly. `NORMAL` can lose the last few saves on a power cut (no corruption) | On a copy of `calls.db`: time 1,000 updates before and after; search results unchanged; disk writes of `python.exe` | `transcriber/sdrtrunk_transcriber/db.py`, `transcriber/tests/test_history.py` | Yes: accept the small loss window on power cut |
| **P9** | Channel rotation churn: find the channel that never gets a tuner (it loses audio), stop retrying it every second, and quiet its log message | Small CPU (under 1-2% of one core); about 80% less log; fewer retunes that may disturb other channels | M | Medium: this is the fork's scanning logic; it can change which tuner gets a channel | Count of the TunerManager line and retune errors per day; drops right after retunes | `src/main/java/io/github/dsheirer/source/tuner/manager/TunerManager.java`, `.../source/tuner/channel/MultiFrequencyTunerChannelSource.java`, `.../source/tuner/manager/PolyphaseChannelSourceManager.java` | Possibly: which channel/frequency it is, and whether it should stay in the list |
| **P10** | SDRTrunk logging: root level INFO instead of ALL | Negligible to small CPU | S | Low; debug detail off unless turned on | JFR hot methods in `ch.qos.logback`; log bytes per day | `src/main/java/io/github/dsheirer/log/ApplicationLog.java`, `src/main/resources/logback.xml` | No |
| **P11** | Thread priority experiment: higher priority for the USB receive thread (cheap part first), then the polyphase and IFFT threads; transcriber and Ollama at below-normal priority | **Unknown until P1.** Helps only if other programs take the CPU from SDRTrunk; does nothing against GC or paging stalls or SDRTrunk's own overload | S | Low to medium: a runaway high-priority thread could starve the window | Drops and "queue is full" per day for a week before and after; JFR thread states | `.../controller/NamingThreadFactory.java`, `.../util/Dispatcher.java`, `.../dsp/filter/channelizer/PolyphaseChannelManager.java`, `.../ComplexPolyphaseChannelizerM2.java`, `.../output/ChannelOutputProcessor.java`, `.../source/tuner/rtl/RTL2832TunerController.java`; start scripts for the transcriber part | Yes for the transcriber/Ollama part (how they are started) |
| **P12** | Stop making new sample arrays for every RTL block on the way into the channelizer | About 0.5-1.5% of one core, and fewer young GCs by an unknown factor (about 77 MB/s less short-lived allocation) | M | Medium: shared interface with other tuner types; output must stay bit-identical | JFR allocation by class (`float[]`), GC count per hour, channelizer benchmark and golden test | `src/main/java/io/github/dsheirer/buffer/INativeBuffer.java`, `.../buffer/ByteNativeBuffer.java`, `.../dsp/filter/channelizer/PolyphaseChannelManager.java` | No |
| **P13** | Tone-name learner: load only the transcripts around each tone-out, not up to a month every 5 minutes | Removes a recurring burst of database lock time and temporary memory (size not measured) | S | Low; `test_tones.py` covers the result | Timer and row count around `learn()`; transcriber private bytes over a 5-minute cycle | `transcriber/sdrtrunk_transcriber/tones.py`, `.../db.py`, `transcriber/tests/test_tones.py` | No |
| **P14** | Incident history: sync only incidents that changed, full sync hourly | Cost now grows with all-time incident count; likely tens to hundreds of ms per minute (not measured) | M | Low to medium: a missed write path leaves history stale until the hourly sync | Time `HistoryKeeper.sync()` on a copy of `calls.db`; row counts | `transcriber/sdrtrunk_transcriber/history.py`, `.../db.py`, `transcriber/tests/test_history.py` | No |
| **P15** | Web pages: stop polling in hidden tabs; answer "nothing changed" before doing the work; batch the per-call queries | Unknown; depends on how many browser tabs and phones are open. Each open page now runs many queries every 5-10 s and holds the database lock the transcriber needs | M | Low: hidden pages show old data until shown again | Browser network tab requests per minute; response times of `/api/calls` and `/api/incidents` | `transcriber/sdrtrunk_transcriber/server.py`, `.../db.py`, `.../__main__.py`, `.../web/index.html`, `map.html`, `aviation.html`, `units.html`, `app-frame.js` | Tell how many tabs/phones stay open |
| **P16** | Whisper: measure how many calls get the careful retry before changing any setting | If 10-20% of calls are retried, the retry is about 10-30% of Whisper's GPU time; a smaller retry beam would save a few percent | S (measure) | Accuracy can drop; any change needs the whisper-check score | On a copy of `calls.db`: count and average `transcribe_ms` per `check_status` over 7 days; `whisper-check.bat`, `compare-transcripts.bat` | `transcriber/sdrtrunk_transcriber/backends.py`, `.../config.py`, `transcriber/config.example.toml` | Yes: accuracy against speed, after the numbers |
| **P17** | Ollama context: check the real context size and whether long incident prompts are cut; set an explicit size only if needed; add answer-length caps; fix the README wording | Correct summaries of long incidents; cheap safety cap. Depends on summaries being on (not checked) | S | Low. A larger context means more VRAM and may push the model partly onto the CPU | `prompt_eval_count` in one `/api/chat` answer; `ollama ps` (size, 100% GPU) | `transcriber/sdrtrunk_transcriber/summaries.py`, `.../selfcheck.py`, `.../config.py`, `transcriber/config.example.toml`, `transcriber/README.md` | Yes: the context value, if one is needed |
| **P18** | Incident summaries: at least 90-120 s between passes for the same incident; status words still go through fast | About 2-5x fewer LLM passes during long incidents. Depends on summaries being on (not checked) | S | Map summaries lag by up to the interval | Count and total time of "Summaries: incident N in M ms" lines per hour | `transcriber/sdrtrunk_transcriber/summaries.py`, `.../config.py`, `transcriber/config.example.toml`, `transcriber/tests/test_summaries.py`, `transcriber/README.md` | Yes: acceptable lag |
| **P19** | Ollama self-check: warm the model in the background only when a self-check is likely, so the first unsure call after a quiet spell does not wait for a reload | Removes a cold-load wait (seconds, up to the 30 s timeout) for the first unsure call after 10 quiet minutes; rare. Depends on summaries being on (not checked) | S | Low; must never block uploads. Warming often keeps the model in RAM, which conflicts with P6 | "Self-check: Ollama did not answer" count in `transcriber.log`; `ollama ps` after a pause | `transcriber/sdrtrunk_transcriber/selfcheck.py`, `.../worker.py`, `.../server.py` | No (but do not raise `keep_alive` until RAM is measured) |
| **P20** | Run the 24/7 SDRTrunk headless (the watchdog already can); or pause the window's animations while minimized | Headless: all window CPU and about 100-300 MB of memory. Pause while minimized: well under 1-2% of one core | S (headless: settings only), S (pause) | Headless: no Scanner and Transcripts tabs on the desktop; the web pages cover monitoring | JFR CPU of the JavaFX and AWT threads while minimized | headless: none (existing watchdog option, `watchdog.py:76,513-515,541`); pause: `.../gui/MainWindow.java`, `.../gui/audio/AudioView.java`, `.../gui/spectrum/MainSpectralDisplay.java` | Yes: whether to run headless |
| **P21** | Test a higher MP3 bitrate for the audio sent to the transcriber (the "LAME encoder setting") | Possibly better transcription (not measured); CPU cost negligible | S | Low; slightly larger uploads | A/B word error rate with the transcriber's comparison tool | none in code (a setting in SDRTrunk's recording settings page) | Yes: try it or not |
| **P22** | Defender: measure its CPU in a busy hour; only then consider scan exclusions for the stream temp and recording folders | Unknown; possibly a few percent of one core at busy times | S (measure) | Exclusions weaken a security protection | MsMpEng CPU delta during a busy hour (part of P2) | none | Yes: a security setting only the user decides |
| **P23** | Memory test and BIOS check (crash history) | Stability, not speed. Crashes in unrelated places point to hardware, but they happened with both the old and the new RAM, so CPU, board or old JDK are also possible | S | None (needs a reboot) | Memory test result; `hs_err` files over months (P1 puts them in a known folder) | none; keep `-XX:-UseCompactObjectHeaders` in `build.gradle` for now | Yes: run the test, check BIOS |
| **P24** | Spread the dongles over two USB root ports | Small; mainly rules USB out | S | Low; settings are keyed by serial number | Per-dongle drops after moving; if drops stay simultaneous, USB is not the cause | none | Yes: re-cabling |
| **P25** | More USB buffering per dongle (16 x 64 KiB is about 0.2 s) | Small: only absorbs single stalls of 0.2-0.6 s; most losses are longer and repeat | S | Low; whether the `jrtl` library caps the count is unchecked | Drops per day per dongle | `src/main/java/io/github/dsheirer/source/tuner/rtl/RTL2832TunerController.java` | No |
| **P26** | Decode and band-pass each call once in the transcriber, not two or three times | A few ms to tens of ms of CPU per call | S | Low; live-stream timing needs care | `timeit` on decode and band-pass with test fixtures | `transcriber/sdrtrunk_transcriber/worker.py`, `.../audio.py`, `.../live.py` | No |
| **P27** | Learned hints: update counts incrementally; one long-lived connection | Unknown until the "Learned hints ... in X s" log line is read | M | Low; `test_hints.py` covers ranking | Duration in that log line | `transcriber/sdrtrunk_transcriber/hints.py`, `transcriber/tests/test_hints.py` | No |
| **P28** | Live stream and PC speakers: reuse one encoded silence chunk while idle | Under 1% of one core | S | Low; silence frames must still play cleanly on phones | CPU of the `pc_speakers` and transcriber processes over an idle hour | `transcriber/sdrtrunk_transcriber/live.py`, `.../pc_speakers.py` | No |
| **P29** | Dispatcher: skip empty ticks without making a new list | About 0 (tidy-up only) | S | Very low | JFR allocation for `Dispatcher.process` | `src/main/java/io/github/dsheirer/util/Dispatcher.java` | No |
| **P30** | Optional: move Whisper to the 1070 Ti next to Ollama | About 10-20% faster Whisper at best; both slow down when they run together. Keeping today's split is recommended | S | VRAM overflow pushes Ollama onto the CPU (has happened before) | Average `transcribe_ms` per day on each card; nvidia-smi during a summary | `transcriber/use-whisper-gpu.bat`, `transcriber/start-ollama.bat`, `transcriber/README.md` | Yes: whether to try at all |

### Notes and evidence per recommendation

- **P1** (java-perf J1, confirmed): flags to add: `-Xlog:gc*,safepoint:file=<logs>/gc.log:time,uptime,level,tags:filecount=5,filesize=20m`,
  `-XX:StartFlightRecording=disk=true,maxage=6h,maxsize=250m,settings=default,dumponexit=true,filename=<logs>/sdrtrunk.jfr`,
  `-XX:ErrorFile=<logs>/hs_err_pid%p.log`. The launcher needs a fixed or `{{BIN_DIR}}`-relative path, as
  `build.gradle:326` does for the splash image.
- **P2** (reviewer, missed item "memory pressure"; also "sustained overload"): one drop warning can stand for 40 ms
  or 8 s, so count lost milliseconds per hour. G1 walking a partly paged-out heap stalls every thread at once, which
  fits drops on 3-4 dongles together plus queue overflows over 1 s. `config.py:461-462` records that the transcriber
  once froze when a loaded Ollama model left memory short.
- **P3** (py-perf WD-1, confirmed): check loop `watchdog.py:480-502,626-655`. Treat a status of "Unknown" or "N/A"
  (headless, no window) as responding. A ctypes route (`OpenProcess`, `IsHungAppWindow`) needs no package. The rarely
  run `transcriber_pids` query (`watchdog.py:194-200`) can use the same method.
- **P4** (java-perf J5, confirmed): `vbdecomp` looked like short-lived build tooling (inference, not checked).
- **P5** (reviewer, missed item "development work"): the drop curve rises from 07:00, which matches waking hours as
  well as radio traffic. CLAUDE.md rule 4 has Gradle and pytest run on this same PC.
- **P6** (reviewer missed item; java-perf J10, corrected): `build.gradle:208` notes a busy set-up uses about 0.5 GB of
  heap. Set `-Xms` to about twice the live set from `gc.log`, not before.
- **P7** (java-perf J14, corrected upward): loop at `ComplexPolyphaseChannelizerM2.java:426-435`, about 86 M
  multiply-adds per second per dongle, not among the calibrations (`CalibrationManager.java:257-277`). The comment at
  lines 405-411 avoids FMA on purpose to keep output bit-identical. Checking needs a Gradle run in a worktree.
- **P8** (py-perf DB-1, confirmed): trigger `calls_au` at `db.py:266-271` fires on every update (status, map status,
  speakers, aviation, audio deletion). Replace with `DROP TRIGGER IF EXISTS calls_au` and recreate as
  `AFTER UPDATE OF transcript, talkgroup_label, talker_alias`; `CREATE ... IF NOT EXISTS` would not replace it.
  WAL is set at `db.py:300`, no synchronous setting anywhere; commits per update at `db.py:402-408`.
- **P9** (java-perf J6, confirmed; reviewer: mainly a lost-audio problem): rotation 1,000 ms
  (`ChannelRotationMonitor.java:46`), retry 500 ms (`MultiFrequencyTunerChannelSource.java:224-228`), a new executor
  thread per source (`Dispatcher.java:276`, `MultiFrequencyTunerChannelSource.java:168-181`). Use the existing
  `LoggingSuppressor` or DEBUG for `TunerManager.java:773-774`.
- **P10** (java-perf J13, confirmed): `ApplicationLog.java:129` sets ALL, file filter DEBUG (`:108-115`),
  `%memory_usage` on every line (`:99`), `logback.xml:30`.
- **P11** (java-perf J2, corrected): `NamingThreadFactory.java:60-63` forces normal priority on every thread. The
  receive callback runs at `RTL2832TunerController.java:484-502`. Raising only the front end could move the overload
  to the channel threads, which already logged 138 "queue is full". Treat as an experiment after P1.
- **P12** (java-perf J4, corrected down): `ByteNativeBufferFactory.java:34` (new `byte[65536]` per transfer),
  `ByteNativeBuffer.java:137` (new `float[16384]` per fragment), only copied at `ComplexPolyphaseChannelizerM2.java:238`.
  The DC table idea is already partly in place (`ByteNativeBuffer.java:143`). Add a default method so other tuner
  types keep working.
- **P13** (py-perf TONE-1, confirmed): `tones.py:57,336-346,360-384`; `db.py:585-591`. Runs on its own thread, but
  holds the database lock during the fetch. An earlier version took over a minute (`tones.py:377-378`).
- **P14** (py-perf HIST-1, confirmed): `history.py:24,56-62`; `db.py:804-815,827-830`; also `server.py:641-650`.
- **P15** (py-perf WEB-1, corrected): pollers at `index.html:285`, `map.html:1077,1080`, `aviation.html:271`,
  `units.html:145`; hidden tabs kept alive at `app.html:30-31,74-95`; ETag computed after the work
  (`server.py:102-113`); N+1 queries at `server.py:489-507,811-821`, `db.py:665-676`. Corrections: the status count
  uses an index, and browsers already revalidate the map feed with the ETag on their own. Also pass
  `access_log=False` (`__main__.py:76`).
- **P16** (py-perf WH-1, corrected down): retry is beam 10, patience 2.0, 5 temperatures
  (`config.py:204-206`, `backends.py:147-159`, `worker.py:336-339`), about 1.1-2 times a first pass, not 2-4.
  Leave int8 and large-v3-turbo; they suit these Pascal cards.
- **P17** (py-perf OL-2, corrected; reviewer missed item "context default"): with `num_ctx = 0` no context is sent
  (`summaries.py:179-181`), so Ollama uses its server default (4,096 on cards under 24 GB, version-dependent; outside
  source), not the model's own. `config.py:448-450` and `README.md:703-704` say otherwise. Answer caps: about 64
  tokens for the self-check, 96 per call, 256 per incident.
- **P18** (py-perf SUM-1, confirmed): `summaries.py:240-247,265-270`, delay 20 s (`config.py:454`), up to 30 calls
  per prompt (`summaries.py:351-355`).
- **P19** (py-perf OL-1, corrected): synchronous call at `worker.py:330-333,343-345`; 30 s timeout (`config.py:202`);
  5-minute switch-off after a failure (`selfcheck.py:26,105-111`). The self-check only exists when summaries are on
  (`selfcheck.py:65-67`) and only for low-confidence calls of 8 or more words (`selfcheck.py:100-103`).
- **P20** (java-perf J9, corrected): headless mode exists (`SDRTrunk.java:161,235-243`) and the watchdog already uses
  it in background mode. Always-running 25 Hz timeline at `AudioView.java:78,197-204`; no minimize handling anywhere.
- **P21** (java-perf J11 corrected, plus reviewer missed item): the transcriber is fed by the Rdio Scanner upload
  (`server.py:1,304,330`), which uses the broadcaster's MP3 file (`RdioScannerBroadcaster.java:307`,
  `AudioStreamingManager.java:97,515`, `BroadcastFactory.java:63-64`), default CBR 16 kbps (`MP3Setting.java:36,64`).
  The knob is `RecordingSettingsPage.java:101`. If local recording is also on, each call is encoded twice.
- **P22** (reviewer missed item): a bare PowerShell start costing 3.2 s of CPU is high; script scanning is a likely
  reason (inference, not measured). P3 removes most of those starts anyway.
- **P23** (java-perf J8, confirmed with nuance): commit `24935306` blames compact headers for channelizer crashes,
  but the only such crash (`hs_err_pid12196.log`) was on JDK 23, before compact headers. Keeping the flag off costs
  little here (heap is mostly large arrays).
- **P24** (java-perf J7, corrected down): USB contention lowers input; it cannot overflow the polyphase queue.
- **P25** (java-perf J3, corrected down): `RTL2832TunerController.java:66-67,511`. The investigator's 53-212 ms
  example came from quiet early-morning lines and was not typical.
- **P26** (py-perf AUD-1, confirmed): `worker.py:262` and `audio.py:347` (band-pass twice); `live.py:208-214,258-267`
  (second decode, only when a listener wants that talkgroup).
- **P27** (py-perf HINT-1, confirmed): `hints.py:80-85,110,128-164`; has its own connection, so no main-lock wait.
  The duration line is in the live `transcriber.log`, which was off limits.
- **P28** (py-perf LIVE-1, confirmed): `live.py:171-197`; `pc_speakers.py:57-67,80-96`.
- **P29** (java-perf J12, confirmed, gain about 0): `Dispatcher.java:364-369`; about 1,260 wake-ups a second in
  total (estimate), about 24 bytes each.
- **P30** (py-perf GPU-1, confirmed): both cards have the same 256 GB/s memory bandwidth, so expect the low end.

The reviewer marked no finding "unverifiable". Items whose gain could not be checked here are marked "not measured"
or "depends on summaries being on" in the table.

## 4. Checked and dropped

The reviewer refuted no finding outright. These parts were dropped or changed after checking:

- **Record calls as WAV for Whisper (J11).** Dropped: local recordings are not what the transcriber hears; it gets
  the Rdio Scanner upload. Replaced by P21.
- **Set G1 region size to 2 MB (J10).** Dropped: the gain is negligible and could be slightly negative (the pooled
  arrays would then be copied by GC). The original count was also wrong: 52 large regions per dongle, not 208. Do not
  change without GC-log evidence. Heap sizing moved to P6.
- **`num_ctx = 8192` for Ollama (OL-2).** Dropped: today's effective context is likely 4,096, so this would double
  the KV cache and could cause the CPU spill it meant to prevent. Replaced by "check first" in P17.
- **`OLLAMA_NUM_PARALLEL=1` (OL-2).** Dropped: likely already the default in recent Ollama (version-dependent).
- **Raise Ollama `keep_alive` (OL-1).** Held back: with 3 GB free and the radio stack off, a resident model works
  against P6. Revisit after the RAM is measured.
- **Build headless mode (J9b).** Not new work: the watchdog already starts SDRTrunk headless in background mode.
- **"Thread priority removes most daytime overflows" (J2).** Claim dropped; kept only as an experiment (P11).
- **"Young GCs 3-5 times less often" (J4)** and **"retry costs 2-4 times a pass" (WH-1).** Overstated; corrected
  gains are in P12 and P16.
- **Compact object headers as the crash cause** (commit `24935306`). Not supported by the crash files; the flag stays
  as a cheap precaution (P23).
- **The `hs_err` files in the repo root** are Gradle build crashes, not SDRTrunk crashes.

## 5. Open questions for the user

1. **Are incident summaries and the Ollama self-check turned on in your live settings?** If not, P17-P19 do not
   matter. (The default is off; the live config was not read.)
2. **Why does the PC have 16 GB now when it had 32 GB in April 2025, and has a memory test been run since the
   crashes?** Bears on P6 and P23.
3. **Do you keep Process Explorer open on purpose?** (P4)
4. **How many browser tabs and phones keep the call log pages open all day, and on which tabs?** (P15)
5. **Would running SDRTrunk without its window (headless) all the time be acceptable**, using the web pages instead?
   (P20)
6. **Is it fine to run builds and tests at low priority, or only outside busy radio hours?** (P5)
7. **Does a channel lose audio because it never finds a tuner?** The log tries about once every 3 seconds all day.
   (P9)
8. **Are any channels using two-tone paging detection,** or is the NBFM Discovery window often open? Both cost CPU
   per channel (`TwoToneDetector.java:38-40,63`; `NBFMDiscoveryFrame.java:238,269`).
9. **Do the about 1,150 daily retune errors cause short audio gaps on other channels of the same dongle?** (P9)
10. **Which faster-whisper and CTranslate2 versions are in the live transcriber's environment?** It was off limits;
    it decides which compute types the cards support (P16).
