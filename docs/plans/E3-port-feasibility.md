# E3: Would moving SDRTrunk to Rust, C++ or another language save memory and CPU?

> Date: 2026-12-14. This is a read-only evaluation. Nothing was changed, built, installed or restarted.
> It is based on one investigation and one adversarial review of that investigation. Where the review corrected
> a number, this report uses the corrected number. "Measured" means someone counted or read it on this PC.
> "Estimate" means a judgement that nobody has measured yet.

## 1. Short answer

A full move to Rust or C++ is possible, but it is not worth it. It would take an estimated 60 to 150
person-months, and against a tuned Java setup it would save only about 0.2 to 0.5 GB of RAM and 10 to 30% of
SDRTrunk's CPU (estimates). The real problem on this PC is not RAM: SDRTrunk drops radio samples thousands of
times a day because the 4-thread CPU cannot keep up at busy moments. Do the cheap things first: measure the drops,
lower tuner sample rates where possible, give SDRTrunk CPU priority over Whisper and Ollama, and profile before
writing any native code.

## 2. What the Java code is made of, and where CPU and memory go

### Size of the code (measured with `git ls-files` and `wc`)

The main code is 558,205 lines in 3,432 Java files, plus 70,339 lines of tests. The fork's own commits add about
15,300 of those lines. The rest is upstream SDRTrunk.

| Package | Lines | Share | What it is |
|---|---:|---:|---|
| module/decode | 253,190 | 45% | Protocol decoders: P25 80,698; DMR 40,697; TETRA 32,123; NXDN 25,567; IP 10,518; dPMR 9,570; Motorola 7,340; EDACS 6,621; YSF 6,208; MPT1327 4,438; NBFM 3,797; LTR-Net 3,653; pager 3,530; others under 3k each |
| gui | 87,681 | 16% | JavaFX/Swing screens (playlist editors alone 41,025) |
| source | 47,493 | 9% | Tuner support (tuner 42,978; the low-level drivers are already separate native libraries behind Java FFM wrappers) |
| dsp | 39,294 | 7% | Signal processing (filters 19,590, of which channelizer 6,339; FFT 6,513; C4FM 2,643) |
| audio | 23,477 | 4% | Audio, streaming (broadcast 14,336) |
| web | 13,580 | 2% | Web server (not in the deployed image yet) |
| database | 10,634 | 2% | Database (not in the deployed image yet) |
| edac, alias, settings, identifier, record, channel, controller, vector, playlist, health, scanner, transcription, jmbe, spectrum, rest of module | about 58,000 | 10% | Error correction, aliases, settings, recording, the rest of the plumbing |
| other small packages | about 20,000 | 4% | |

Other measured facts that matter for a port:

- 73 files already use Java's Vector API (SIMD, the same CPU vector instructions a C++ or Rust program would use).
- 312 files use JavaFX, Swing or AWT. 51 files outside the GUI use JavaFX observable lists and properties, so the
  data model itself depends on JavaFX.
- 114 files use Jackson XML/JAXB for the playlist and settings files.
- The voice codec (JMBE) is loaded at run time from a separate jar (`JmbeAudioModule.java:247`).

### Where the CPU goes

| Part | What we know | Source |
|---|---|---|
| Channelizer (splits each tuner's band into channels) | 4 RTL tuners, each at 2.4 MSPS split into 96 channels. Runs on one thread per tuner, with a queue of only 10 buffers. | Measured in the live logs; `PolyphaseChannelManager.java:107` |
| Per-channel filters and demodulators | Already SIMD. On this CPU the vector versions run 2.6 to 11.6 times faster than plain Java (FIR 5.9x, FM demod 11.6x, half-band 3.3x, DQPSK 2.9x). | Calibration logs of stock SDRTrunk 0.6.1-beta-3 (2024) on this PC, not the fork; still a fair guide for this CPU |
| Decoders, voice codec, events | Not measured. | No profiler in the image |
| GUI | Spectrum FFT at 20 fps is well under 1% of a core (estimate from operation counts). The JavaFX drawing cost is not measured. | `ComplexDftProcessor.java:56-68` |

The CPU is an i5-7600K: 4 threads, AVX2, no AVX-512. It is shared with Whisper, Ollama, the transcriber and
Windows Defender. Nobody has yet measured how the CPU time splits between them.

**The live symptom is sample drops (measured from the fork's logs, Dec 4 to 13):**

- Sample-drop warnings per day: 425, 1,109, 1,801, 3,123 (Dec 7), 2,438, 990, 1,330, 1,011.
- On Dec 11 the median drop was 0.71% of the stream, 1 in 10 was over 2.78%, and the worst was 16.78%.
- "Polyphase buffer processor queue is full" 846 times, "ifft processor" 73 times.
- On Dec 7 at 20:32:52 all tuners dropped 23 to 28% at the same moment.

Drops that hit all tuners at once point to the whole PC stalling (CPU busy, GC or paging), not to slow DSP code
or one bad USB port.

### Where the memory goes

| Part | Value | Source |
|---|---|---|
| Heap limits | `-Xms1g -Xmx3g`, G1 collector | `build.gradle:207-208` |
| Heap used, normal days | median about 600 MB, 99th percentile about 940 MB, inside 1 GB committed | Measured, fork's live logs (Dec 4/7/10/11) |
| Heap used, worst case | about 2.2 to 2.3 GB (2 GB committed) during the Dec 7 backlog | Measured, `20261207_sdrtrunk_app.log` |
| Metaspace, code cache, JavaFX, threads | Not measured; estimate 0.4 to 0.8 GB together | Estimate |
| Total process RAM | Not measured: SDRTrunk was not running during the check | |
| Whole PC | 16.3 GB total, about 2.5 GB free at the time of the check; Defender alone 1.3 GB | Measured |

The comment in `build.gradle:208` ("a busy setup uses ~0.5 GB") is wrong at peak. The heap must not be cut below
about 2.5 to 3 GB. The heap growing during a backlog is likely queued buffers piling up, which is a stability
question, not a language question.

The deployed image (built Dec 4) has no database and no web server yet. The next update adds H2 and Jetty, which
will use more memory, so every memory number should be re-measured after that update.

## 3. What a full Rust or C++ port would save and cost

| | Estimate | Why |
|---|---|---|
| Memory vs today's setup | 0.6 to 1.0 GB less | No JVM headroom, metaspace (100-150 MB), JIT code cache (40-100 MB), JavaFX |
| Memory vs a tuned Java setup | 0.2 to 0.5 GB less | Most of the JVM overhead can be cut with settings and headless mode |
| CPU | 10 to 30% less of SDRTrunk's share | About 1.0 to 1.5x on the DSP that is already SIMD; 1.2 to 2x on decoder and message code; no JIT warm-up |
| Effect on sample drops | Unclear | If drops come from Whisper/Ollama hogging the CPU, a faster SDRTrunk still competes for the same 4 threads |
| Effort | 60 to 150 person-months | 558k lines; 25 protocol families; GUI must be rebuilt in Qt, egui or a web page (no JavaFX in Rust/C++); JMBE must be replaced (mbelib, which has a quality and patent history) |
| Risk | Very high | Loses 10+ years of decoder field fixes; needs a recorded-IQ test set for about 25 protocols; upstream SDRTrunk updates can no longer be merged |

None of these port savings were measured. They come from reading the code and general Java-vs-native experience.

### Outside comparisons (forum anecdotes, not like-for-like)

| Program | Language | Reported load | Source |
|---|---|---|---|
| SDRTrunk | Java | 1 control + 3 traffic channels at 10 MSPS, Linux i7: about 26% CPU, 500 MB heap. Windows i7 quad at about 40 calls/min: 2 GB, 38% CPU. Older versions grew to 3-4 GB. | https://groups.google.com/g/sdrtrunk/c/6zzUdzivOJs, https://groups.google.com/g/sdrtrunk/c/EAkZjZvxbAM |
| trunk-recorder | C++ (GNU Radio) | i5-4570T, 2 SDRs over about 7.5 MHz, 22 recorders: 50-60% CPU, under 1 GB RAM. Pi 3: at most 2 MHz with 6 recorders. Linux and macOS only; P25 and SmartNet trunking, conventional P25/DMR/analog; no NXDN, DMR trunking or TETRA. | https://forums.radioreference.com/threads/biggest-baddest-trunk-recorder-setup.405785, https://github.com/robotastic/trunk-recorder/wiki/Embedded-SBC-(Single-Board-Computers), https://github.com/robotastic/trunk-recorder |
| OP25 | C++/Python (GNU Radio) | Airspy at 10 MSPS on a Pi 4: each core 25-90%; under 20% at 2.5 MSPS | https://forums.radioreference.com/threads/raspberry-pi4-airspy-r2-op25-trunk-recorder.399952 |
| DSD-FME | C | Stable on a Pi 4; mbelib's single thread maxes out a Pi 3 | https://forums.radioreference.com/threads/dsd-fme.438137 |
| rtl_433 | C | 55-80% CPU on a Pi 4 | https://groups.google.com/g/rtl_433/c/WbO6tY-GvLg |
| SDR#, SDR++, GQRX | C#, C++ | Only anecdotes; screen drawing dominates. SDR# dropped from 12% to 7% CPU with an Airspy after a drawing fix. | rtl-sdr.com post on SDR# performance (exact URL not recorded) |

What these show: native programs are leaner, but not dramatically. trunk-recorder uses under 1 GB, but still about
half a quad-core CPU for a load similar to this one. Sample rate drives CPU in every one of them.

## 4. Options, cheapest first

"Memory" and "CPU" are the expected saving for SDRTrunk. All are estimates unless marked measured.

| Id | Option | Memory saving | CPU saving | Effort | Risk | Needs the user |
|---|---|---|---|---|---|---|
| X1 | Measure first: count dropped-sample % and "queue is full" per hour, and line them up with Whisper/Ollama activity. Use this as the main score for every other option. | none | none (shows where the problem is) | hours | none | no |
| X2 | Lower tuner sample rates where the channels fit in a narrower band (for example 2.4 to 1.44 or 1.92 MSPS). The aviation tuner needs about 2.0 MSPS or more. | small | about 40% less channelizer work on each tuner that is lowered | hours | low; a channel outside the band is lost | yes, it is a setting in the playlist |
| X3 | Give SDRTrunk AboveNormal priority, and cap CPU threads for Ollama and Whisper so one core stays free for SDRTrunk | none | none for SDRTrunk itself, but could remove most drop bursts (unmeasured) | hours | slower transcription | yes |
| X4 | Run headless all the time (already built: the watchdog's no-window mode, `README.md:807-855`), open the GUI only to edit | 100 to 300 MB | unmeasured, likely a few % of a core | none to hours | loses the Plus Swing panels and local audio while headless | yes, whether the GUI is needed 24/7 |
| X5 | JVM tuning: lower `-Xms1g` to about 512 MB only. Keep `-Xmx3g`. Keep G1. | 0 to 400 MB | 0, possibly a little more GC work | hours | low; heap limit unchanged | yes, rebuild and deploy |
| X6 | Add JFR and jcmd to the runtime image (`build.gradle:338-341`) and profile the live load | none (image +2 to 5 MB) | none (decides whether X9 is worth it) | hours | very low; about 1-2% overhead while recording | yes, rebuild and deploy |
| X7 | CDS class archive (jlink `--generate-cds-archive`, or a JDK AOT cache), dumped with the same flags SDRTrunk runs with | up to about 20 MB | none in steady state; a few seconds faster start | hours | silently does nothing if the archive's compact-header setting differs from SDRTrunk's (`-XX:-UseCompactObjectHeaders`) | yes, rebuild and deploy |
| X8 | Compact object headers back on, after a JDK fix and a 48 h soak test | tens of MB (0 to 15% of live heap) | 0 to 5% | hours plus soak | the Gradle-daemon crashes on JDK 27.0.1 had them on | yes, JDK update |
| X9 | Native DSP kernels through Java FFM: the channelizer (and maybe FIR/half-band/IFFT) in C++ or Rust with AVX2, Java version kept as fallback | about 0 | kernels 1.0 to 1.5x faster; 5 to 20% less process CPU if kernels are most of the load (unmeasured) | weeks | a native bug crashes the whole JVM; per-OS builds | yes, C/C++ or Rust toolchain install |
| X10 | GraalVM native-image | 30 to 50% less RAM | 0 to 20% worse in steady state | months | high: JMBE's run-time loading, JavaFX, reflection; Windows gets only the Serial GC | yes, GraalVM and toolchain installs |
| X11 | trunk-recorder hybrid: trunk-recorder on a separate Linux box or Pi feeds the transcriber's Rdio Scanner upload; SDRTrunk stays for what it cannot do | frees SDRTrunk's share on this PC only if capture moves to another machine; on this PC under WSL2 likely a net loss | same as memory | weeks | the live mix (P25 simulcast plus AM aviation) and fork features (AviationMute, SignalQualityMonitor) mean both programs would run; WSL2 USB passthrough is fragile | yes, a second machine and installs |
| X12 | Full port to Rust or C++ | 0.2 to 0.5 GB vs tuned Java | 10 to 30% | 60 to 150 person-months | very high | yes |

Notes:

- X2, X3 and X4 need no code change. X5 to X7 are one-line build changes. All of them reach the live system only
  through `update-sdrtrunk-plus.bat`, started by the user.
- X5: a smaller `-Xms` lets G1 trade heap for more GC work, and CPU is the scarce resource here. Measure drops
  (X1) before and after.
- X9 is worth trying only if X6 shows the channelizer taking most of the CPU after X2 and X3 have removed the
  contention.

## 5. Recommendation

Do not port SDRTrunk. Work on the sample drops instead, in this order:

1. X1: measure drops and queue-full counts per hour, next to transcriber activity.
2. X6: add JFR/jcmd at the next rebuild, and profile a busy hour.
3. X2 and X3: lower tuner sample rates where possible; give SDRTrunk priority and cap Ollama/Whisper threads.
4. X4 and X5: run headless for 24/7 use; lower only `-Xms`.
5. Re-measure after the next update, which adds the database and web server.
6. Only then, and only if the profile shows the channelizer dominating: X9.

### If the user still wants a side project

The smallest sensible first experiment: rewrite one kernel, the channelizer's multiply-accumulate loop
(`ComplexPolyphaseChannelizerM2`), in Rust or C++ with AVX2. Call it from Java through FFM on off-heap memory,
keep the Java Vector API version as the fallback, and add it as one more choice in the existing calibration
framework (`vector/calibrate`). Success test: the same IQ input gives the same output, and the native version
is at least 1.3x faster than the Vector API version on this i5-7600K. If it is not, stop there. It needs a
toolchain install (Visual Studio Build Tools or LLVM, or Rust), which needs the user's OK. It does not touch the
live system.

A bigger learning project, a narrow headless Rust receiver (one tuner, channelizer, P25 and NBFM, Rdio Scanner
upload to the transcriber), would use about 100 to 120k Java lines as reference. It should run beside SDRTrunk on
recorded IQ, never instead of it.

## 6. Checked and dropped

These came up in the investigation but did not survive the review.

| Claim | Why dropped |
|---|---|
| Cut `-Xmx` to 1.5 to 2 GB | The fork's own logs show about 2.3 GB used during the Dec 7 backlog. With `-XX:+ExitOnOutOfMemoryError` this would cause restart loops. |
| A busy setup uses about 0.5 GB of heap (209 MB of 772 MB sample) | That sample came from stock SDRTrunk 0.6.1-beta-3 (2024), not this fork. The fork's median is about 600 MB and its peak about 2.3 GB. |
| `-XX:G1PeriodicGCInterval` returns idle heap to Windows | It only fires when no GC ran in the interval. SDRTrunk allocates all the time, so it would almost never fire. |
| A/B test the Serial GC | Single-threaded pauses in front of a 10-buffer channelizer queue would make the drops worse. |
| Lowering the spectrum frame rate saves 2 to 10% of a core | The FFT at 20 fps is well under 1% of a core. Any saving would be in JavaFX drawing, which is unmeasured. |
| Headless mode as a future step | It already exists and the watchdog uses it (`watchdog.py:76, 513-516`); the logs show headless runs on Dec 9 and 13. |
| SDRTrunk's footprint is 1.3 to 1.6 GB | Not measured. Only the committed heap (1 GB normal, 2 GB peak) is measured. |
| trunk-recorder under WSL2 on this PC saves 0.5 to 1 GB | With about 2.5 GB free, the WSL VM costs more RAM than it saves. |
| CDS saves 10 to 40 MB and 20 to 40% startup | Revised to up to about 20 MB and a few seconds, and zero if the header layout does not match. |
| Vector speedups measured on "2026 builds" of the fork | They come from stock SDRTrunk 0.6.1-beta-3 (built 2024-11-01) on this CPU. Still a fair guide, but not the fork. |
| The crash logs show SDRTrunk is unstable with compact headers | Both crash logs are from the Gradle daemon, not SDRTrunk. No SDRTrunk crash log was found. |

## 7. Open questions

1. What do SDRTrunk's real RAM (working set, private bytes) and CPU look like under normal load? It was not
   running during the check. A 24 h log would replace most estimates here.
2. How much of the CPU do Whisper, Ollama and Defender take at the moments the drops happen? (Task E1 covers the
   split between SDRTrunk and the transcriber.)
3. Which tuners can run at a lower sample rate without losing a channel? Only the user's playlist can tell.
4. Is the GUI needed 24/7, or is headless plus the web page enough once the next build deploys the web server?
5. Why does the heap grow to 2+ GB in a backlog? Queued buffers or events piling up would be a stability bug
   worth its own task.
6. Were the two Gradle-daemon crashes a JDK 27.0.1 compact-header bug or unstable RAM (the i5-7600K may be
   overclocked)? A memory test would tell.
7. Would the user accept a toolchain install (C/C++ or Rust) for the side project?

Follow-ups for other owners (outside this report): `gradle.properties` should set `org.gradle.jvmargs` with
`-XX:-UseCompactObjectHeaders` plus Gradle's own defaults (`-XX:MaxMetaspaceSize=384m -Xms256m -Xmx512m`) to stop
the build crashes; the `build.gradle:208` comment about 0.5 GB is wrong; the untracked `hs_err` files in the main
checkout root suggest Gradle was once run there, which `CLAUDE.md` rule 3 now forbids.
