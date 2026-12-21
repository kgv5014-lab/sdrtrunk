![Gradle Build](https://github.com/dsheirer/sdrtrunk/actions/workflows/gradle.yml/badge.svg)
![Nightly Release](https://github.com/dsheirer/sdrtrunk/actions/workflows/nightly.yml/badge.svg)
[![Latest Release](https://img.shields.io/github/v/release/DSheirer/sdrtrunk?label=release)](https://github.com/DSheirer/sdrtrunk/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/DSheirer/sdrtrunk/total)](https://github.com/DSheirer/sdrtrunk/releases)
[![License](https://img.shields.io/github/license/DSheirer/sdrtrunk)](LICENSE)
[![Plumber Score](https://score.getplumber.io/github.com/DSheirer/sdrtrunk.svg)](https://score.getplumber.io/github.com/DSheirer/sdrtrunk)
[![Discord](https://img.shields.io/badge/chat-on%20Discord-5865F2?logo=discord&logoColor=white)](https://discord.gg/HJQaKYE)
[![support-google_groups-blue](https://img.shields.io/badge/support-google_groups-blue)](https://groups.google.com/g/sdrtrunk)

# sdrtrunk
A cross-platform java application for decoding, monitoring, recording and streaming trunked mobile and related radio protocols using Software Defined Radios (SDR).

### Supported Decoders
[![Decoder: APCO25 Phase 1](https://img.shields.io/badge/Decoder-APCO25%20Phase%201-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#p25-phase-1)
[![Decoder: APCO25 Phase 2](https://img.shields.io/badge/Decoder-APCO25%20Phase%202-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#p25-phase-2)
[![Decoder: DMR](https://img.shields.io/badge/Decoder-DMR-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#dmr)
[![Decoder: dPMR](https://img.shields.io/badge/Decoder-dPMR-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#dpmr)
[![Decoder: NXDN](https://img.shields.io/badge/Decoder-NXDN-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#nxdn)
[![Decoder: TETRA](https://img.shields.io/badge/Decoder-TETRA-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#tetra)
[![Decoder: Yaesu System Fusion](https://img.shields.io/badge/Decoder-Yaesu%20System%20Fusion%20(YSF)-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#yaesu-system-fusion-ysf)
[![Decoder: EDACS Extended Addressing](https://img.shields.io/badge/Decoder-EDACS%20Extended%20Addressing-blue)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#edacs-extended-addressing)
[![Decoder: Motorola Type II](https://img.shields.io/badge/Decoder-Motorola%20Type%20II-orange)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#motorola-type-ii)
[![Decoder: MPT-1327](https://img.shields.io/badge/Decoder-MPT--1327-orange)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#mpt-1327)
[![Decoder: LTR](https://img.shields.io/badge/Decoder-LTR-orange)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#ltr-and-ltr-net)
[![Decoder: LTR-Net](https://img.shields.io/badge/Decoder-LTR--Net-orange)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#ltr-and-ltr-net)
[![Decoder: Passport](https://img.shields.io/badge/Decoder-Passport-orange)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#passport)
[![Decoder: NBFM](https://img.shields.io/badge/Decoder-NBFM-blueviolet)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#nbfm)
[![Decoder: AM](https://img.shields.io/badge/Decoder-AM-blueviolet)](https://github.com/DSheirer/sdrtrunk/wiki/Playlist-Editor#am)

Blue: digital voice. Orange: analog trunking. Violet: analog voice. Data decoders (CTCSS, DCS, Fleetsync II, LJ1200,
MDC-1200, Morse code ID, POCSAG/FLEX pager and Tait 1200) run alongside NBFM channels. See
[Supported Radio Protocols](https://github.com/DSheirer/sdrtrunk/wiki#supported-radio-protocols).

> ## 📖 [Read the sdrtrunk User Manual](https://github.com/DSheirer/sdrtrunk/wiki/User-Manual)
> New to sdrtrunk? Start with the **[Getting Started](https://github.com/DSheirer/sdrtrunk/wiki/Getting-Started)** guide,
> then use the **[User Manual](https://github.com/DSheirer/sdrtrunk/wiki/User-Manual)** and
> **[How-To Guides](https://github.com/DSheirer/sdrtrunk/wiki/How-To-Guides)** to set up tuners, playlists, aliases and streaming.

* [Help/Wiki Home Page](https://github.com/DSheirer/sdrtrunk/wiki)
* [Getting Started](https://github.com/DSheirer/sdrtrunk/wiki/Getting-Started)
* [User Manual](https://github.com/DSheirer/sdrtrunk/wiki/User-Manual)
* [How-To Guides](https://github.com/DSheirer/sdrtrunk/wiki/How-To-Guides)
* [FAQ](https://github.com/DSheirer/sdrtrunk/wiki/FAQ)
* [Download](https://github.com/DSheirer/sdrtrunk/releases)
* [Support](https://github.com/DSheirer/sdrtrunk/wiki/Support)
* SDRTrunk Plus: [Sample-drop report](tools/drop-report/README.md): when, how often and on which tuners SDRTrunk loses radio samples, shown next to the PC's CPU and memory load
* SDRTrunk Plus: version name. SDRTrunk Plus calls itself `1.1.0-plus` (the upstream release it is built on, plus
  `-plus`), so SDRTrunk is in `build\image\sdr-trunk-windows-x86_64-v1.1.0-plus`. The name is fixed in
  `gradle.properties` (`projectVersion`) because this copy has no upstream version tags (the version was `unknown`),
  and a name taken from those tags would change, and rename the folder, with every commit. The watchdog,
  edit-mode.bat and the updater find the folder by themselves when the name changes. When a new upstream release
  (for example `v1.2.0`) is merged in, change `projectVersion` to match (`1.2.0-plus`).
  Upstream's "Creating a Release" steps below do not apply to SDRTrunk Plus: the fixed name wins over a tag, so
  a tagged release build would stop at its version check.
* SDRTrunk Plus: one-click update. `update-sdrtrunk-plus.bat` builds SDRTrunk and installs the new transcriber
  files (see [Updating SDRTrunk and the transcriber](transcriber/README.md#updating-sdrtrunk-and-the-transcriber)).
  It ends with everything started again once (when boot-on.bat is in use) and the tray icon (the dot by the clock) running.
* SDRTrunk Plus: View > Mute Aviation Audio. Turns the transcriber's Mute aviation switch on or off from the SDRTrunk
  window (the same switch as the Listen page's button; see the transcriber manual). The check mark always shows what
  plays on this PC. If the transcriber doesn't take the click, a short message says why (for example "the
  transcriber is not running") and the check mark goes back. While the transcriber can't be reached, the menu item
  says so: "Mute Aviation Audio (transcriber not running)", "(transcriber not answering)", "(transcriber still
  starting)" (it is running but not ready yet: wait a few seconds) or "(transcriber answered with an error)". A
  failed mute changes nothing: start the transcriber and click again. A failed unmute plays aviation audio on this
  PC anyway, so it is never stuck muted while the transcriber is down; when the transcriber is back, its switch is
  used again (if it is still on there, aviation audio is muted again).
* SDRTrunk Plus: faster channelizer. The channelizer (the step that splits each tuner's signal into channels) now
  does its main sum with the CPU's wide vector instructions (the Java Vector API) instead of the plain Java loop, on
  any CPU with 256-bit vectors (AVX2) or wider. It gives exactly the same output, bit for bit, and uses less CPU. Measured on
  an i5-7600K at 2.4 MSPS (96 channels), with the PC quiet: the main sum takes about half the time (1.9 times
  faster), and the whole channelizer step about 30% less (1.4 times faster), from about 2.0% to 1.4% of one CPU core
  per tuner, or from 8.2% to 5.7% for four tuners. That leaves more room before samples are dropped. Nothing to set up, no calibration, and startup is unchanged. SDRTrunk's log
  (`sdrtrunk_app.log`) says which one each tuner uses, in a line starting `Polyphase channelizer filter:`.
  For the first few seconds after SDRTrunk starts (longer when the PC is busy), the tuners still use the old loop while Java prepares the
  vector version in the background at low priority (the vector version is slow until then); then they switch to it,
  with no change in the output. The log says when, in a line starting `Polyphase channelizer filter warm-up:`. If
  the vector version is not faster on a PC, SDRTrunk keeps the old loop there.
  To go back to the old Java loop without rebuilding: add a Windows environment variable for your account (Start,
  type "environment variables", "Edit environment variables for your account", New) named `SDR_TRUNK_OPTS` with the
  value `-Dsdrtrunk.channelizer.filter=java`, then restart the PC so that the watchdog and SDRTrunk start with it.
  Delete the variable (and restart) to use the vector version again. Turning off "Enable SIMD vector operations" on
  the Performance settings page also goes back to the Java loop (after SDRTrunk restarts), along with every other
  vector operation.
  The benchmark: `.\gradlew.bat channelizerFilterBenchmark` (report in `build\channelizer-filter-benchmark.txt`).
* SDRTrunk Plus: Rdio Scanner allows eight uploads at once and 30 seconds per attempt.
  For recognized connection drops before the server answers (the log said
  `API file upload fail IOException HTTP/1.1 header parser received no bytes`, 10 to 70 calls a day to the
  transcriber), SDRTrunk sends the call once more on a new connection. Only if that fails too is it an error (it
  counts in the stream's errors, and the Streaming tab shows the detail `Upload failed ..., also when sent again`).
  A call that got through on the second try shows **Sent** with the detail `Sent again on a new connection`, and the
  log has a line
  `API upload sent again on a new connection`. A real answer from the server (any HTTP error) is never sent again.
  Both attempts carry the same `X-Upload-Id`. The transcriber stores it with the call so either attempt can arrive
  first, even across restarts. The second attempt also carries `X-Upload-Retry` for older receivers.
* SDRTrunk Plus: diagnostics, to find out what causes sample drops and stops. SDRTrunk keeps a `diagnostics` folder
  next to its `logs` folder (in the folder that the `Application Root:` line at the start of `sdrtrunk_app.log`
  names) with: `gc.log`, Java's memory
  clean-up pauses (6 files of 20 MB at most); a flight recording to open in JDK Mission Control (500 MB at most,
  which on a busy 4-dongle PC is only the last 4 to 5 hours, about 13 MB every 7 minutes; it would keep up to 2 days
  if it grew more slowly; in the `jfr` folder while SDRTrunk runs, saved as `sdrtrunk-<date>-<time>.jfr` when it closes; the 2
  newest managed recordings from earlier runs are kept). Cleanup preserves unmarked repositories and active
  repositories. Java crash reports use the application prefix (`sdrtrunk-hs_err_pid*.log`,
  moved there when SDRTrunk starts again after a crash). The recording costs about 1% of the CPU. To turn the GC log
  and the recording off, set the `SDR_TRUNK_OPTS` variable (as described just above) to `-Dsdrtrunk.diagnostics=off`
  (several settings go in the same variable, separated by a space) and restart. `sdrtrunk_app.log` now leaves out
  debug lines, except the one-line vector calibration summary at each start; every other line stays as before.
* SDRTrunk Plus: less memory churn with RTL-SDR dongles. Each block of samples from an RTL-SDR (or network) tuner
  used to be turned into four new 64 KB arrays on its way into the channelizer, about 77 MB per second of throwaway
  memory for four dongles at 2.4 MSPS, which made Java clean up its memory more often. Now each processing thread
  reuses one array, so that step makes almost no throwaway memory (from about 262,000 bytes per block to under 200;
  the one 64 KB copy of each block out of the USB driver stays as it was).
  The audio and the decoded calls are exactly the same, bit for bit. Nothing to set up.

![sdrtrunk primary application window decoding a P25 trunked radio system](https://github.com/DSheirer/sdrtrunk/wiki/images/application_overview.png)
**Figure 1:** sdrtrunk decoding a P25 Phase 1 simulcast trunked radio system

## Download the Latest Release
All release versions of sdrtrunk are available from the [releases](https://github.com/DSheirer/sdrtrunk/releases) tab.

* **(alpha)** These versions are under development feature previews and likely to contain bugs and unexpected behavior.
* **(beta)** These versions are currently being tested for bugs and functionality prior to final release.
* **(final)** These versions have been tested and are the current release version.

## Download Nightly Software Build
The [nightly](https://github.com/DSheirer/sdrtrunk/releases/tag/nightly) release contains current builds of the software 
for all supported operating systems.  This version of the software may contain bugs and may not run correctly.  However, 
it let's you preview the most recent changes and fixes before the next software release.  **Always backup your 
playlist(s) before you use the nightly builds.**  Note: the nightly release is updated each time code changes are 
committed to the code base, so it's not really 'nightly' as much as it is 'current'.

## Minimum System Requirements
* **Operating System:** Windows (~~32 or~~ 64-bit), Linux (~~32 or~~ 64-bit) or Mac (64-bit, 12.x or higher)
* **CPU:** 4-core
* **RAM:** 8GB or more (preferred).  Depending on usage, 4GB may be sufficient.

## Creating a Release (Maintainers)
Releases are built and published automatically by the [Release](.github/workflows/release.yml) GitHub workflow
whenever a version tag is pushed to the repository.

The version is taken from the tag, so there is no version number to update in the code. Create and push a tag
with a leading `v`, following the naming convention described in `gradle.properties` (e.g. `v0.6.2-alpha-1`,
`v0.6.2-beta-1` or `v0.6.2`):
```
git tag v0.6.2-beta-1
git push origin v0.6.2-beta-1
```

Builds made from an untagged commit get a version like `0.6.2-beta-1-14-g4626d567` (14 commits after the
`v0.6.2-beta-1` tag, at commit `4626d567`), with `-dirty` appended when there are uncommitted changes.

The workflow then:
* Verifies that the version the build derives from git matches the tag and fails if it does not.
* Builds and tests the code, then creates the release zips for Linux, Mac and Windows (x86-64 and aarch64).
* Creates a GitHub release titled `Version <version>` with auto-generated release notes (a "What's Changed" list of
the PRs merged since the previous version tag), and attaches the six zip
files plus a `SHA256SUMS` checksum file.
* Marks tags containing a dash (alpha and beta versions) as pre-releases. Tags without a dash become full releases.

If the workflow fails part way through, fix the problem and re-run it from the Actions tab. It resumes from the
draft release left behind. It won't modify a release that has already been published. To rebuild a published
release, delete the release and the tag on GitHub, then push the tag again.

## Updating Workflow Actions (Maintainers)
`.github/workflows/actions.lock` records the commit of every action the workflows use (GitHub's
[workflow dependency lockfile](https://docs.github.com/en/actions/how-tos/secure-your-work/lock-workflow-dependencies)).
When a workflow gains, drops or changes a `uses:` line, refresh it with the `actions-lock` GitHub CLI extension
and commit it with the workflow change:
```
gh extension install github/gh-actions-lock
gh actions-lock
```

### RTL reception during short stalls

The RTL receiver requests 32 USB transfers of 64 KiB each. At 2.4 MSPS that holds about 437 ms of I/Q
per tuner. For a comparison with the older depth, add `-Dsdrtrunk.rtl.transfers=16` to `SDR_TRUNK_OPTS` and restart.
Values from 16 through 64 are supported. Out-of-range values use 32. Each extra transfer costs 64 KiB per tuner.
A sample loss warning includes the longest gap between buffers during that reporting period. Delayed delivery can
catch up, so the gap alone does not measure lost audio. See [the investigation notes](docs/plans/performance-reliability.md).
