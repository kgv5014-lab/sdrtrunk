# E2: Transcription accuracy of SDRTrunk Plus

> Date: 2026-12-14. This is a read-only evaluation. Nothing was changed, built, stopped or restarted on the live
> system. Sources: two investigations (one read the code end to end, one compared it with outside best practice) and
> an adversarial review of both. Where the reviewer corrected a finding, the corrected version is used here. Every gain
> figure is an estimate unless it says "measured". No figure here was measured on this PC's calls.

## 1. Summary

**How a call becomes text today**

1. SDRTrunk evens out the volume of each call (Audio Leveling, on by default) and saves it as an MP3. The code
   default is 16 kbps, from 8 kHz audio stretched to 16 kHz. The real setting on this PC was not read.
2. The MP3 goes to the transcriber. It cuts the sound to the voice band, turns down hiss on weak FM channels, removes
   paging tones, lifts 2 kHz by 4 dB and sets a steady level.
3. Whisper (large-v3-turbo) turns the sound into text. It gets a list of hint words (places, 10-codes, corrections,
   learned names, your vocabulary file) of up to 600 characters.
4. Filters remove made-up text. Then places, 10-codes, your corrections and the address fixer tidy the text.
5. If a call looks wrong, Ollama is asked only "is this garbled, yes or no". A yes makes Whisper try again more
   carefully. Ollama never rewrites the text.

**What is already good.** The transcriber already follows nearly every published best practice for radio speech on
this hardware: the right model and number format for these graphics cards, each call handled on its own, limits on
runaway text, a strong junk filter, tone and Morse removal, place and address fixing, and an AI that only judges and
never rewrites. The /checker page, where you type a call from the audio without seeing Whisper's text, is the right
basis for a fair test. Outside studies show no ready-made model does much better on police radio. Only training a
model on local radio audio has made a large difference, and that is a big project.

**The changes most likely to help**

- **Measure first (A1 to A4).** Today's test tools give unreliable numbers. They run a slightly different process
  from the live one and count "10-4" against "ten four" as a mistake. Fix that, then judge every change on the same
  frozen set of your own typed calls.
- **Let place names reach Whisper (A5).** The hint list has no size limit for codes, corrections and vocabulary. They
  probably push street and town names out of the list entirely. A simple log will show it. A fix is a few lines.
- **Count whole lost calls (A6).** At one check SDRTrunk was not running, and there are two Java crash logs. Each
  hour SDRTrunk is down loses every call in it. No Whisper setting can get those back.
- **Stop one-off corrections spreading (A7).** One edit today changes that word on every talkgroup from then on.
- **Then try the cheap switches one at a time (A8 to A12):** hint style, a larger Whisper model, the hiss reducer,
  the voice detector and the 2 kHz lift.

## 2. How to measure accuracy before and after

Every accuracy change in section 3 is judged this way. Without it, a change of 1 or 2 points cannot be told apart
from chance.

**The reference set (your own calls, kept private)**

1. You type calls on the /checker page as you do now: listen, type what was said, without seeing Whisper's text.
   Aim for about 150 to 250 calls across your main talkgroups. At 1 to 2 minutes a call that is roughly 3 to 6 hours,
   spread over days (estimate).
2. The picker should also offer calls Whisper left blank, calls of 1 to 3 seconds and FM calls, and air calls if you
   want them. When nothing was said, you save it empty. That counts as "nothing said", not as skipped (A1).
3. An export command copies each typed call's audio, your text, talkgroup and time into
   `transcriber/data/reference/<set-name>/` with a list file. That folder is already ignored by git (`data/` and
   `*.mp3` in `transcriber/.gitignore`). It never leaves this PC and never changes when the call log is cleaned.
4. About 20% of the set is put aside and used only once, to confirm the final choice. That stops settings being tuned
   to the same calls they are judged on.

**The tool that computes the error rate**

The existing `whisper-check.bat` (`transcriber/sdrtrunk_transcriber/whisper_check.py`), extended by A2 and A3:

- It runs the exact live process (A3) on the frozen set, with one setting changed through a copied config
  (`--config` already works today).
- Before scoring, it writes both sides the same way: lower case, no punctuation, spoken numbers as digits, times as
  HHMM, 10-codes as 10-N, "okay" as "ok", street types spelled out. A raw score is shown beside it.
- It reports the share of words wrong across all calls (word error rate), with a 95% range. For two settings it
  reports the difference on the same calls and its range. It splits words missed from words added. It also shows
  how often unit numbers, house numbers, street names, 10-codes and towns came out right, and the share of calls
  skipped per channel.
- Results go to a personal file under `transcriber/data/reference/`, so before and after can be compared later.

**Rule for keeping a change:** the difference range must favour the change, the key items (units, addresses, times)
must not get worse, and made-up text must not rise. Then confirm on the held-back 20%.

**Running it costs graphics card time.** Live Whisper runs on the GTX 1070. Running tests next to it slows live calls.
Use quiet hours, or the GTX 1070 Ti when Ollama is idle (your choice, see section 5).

**Until A1 to A3 exist:** `whisper-check.bat` with a copied config gives a rough first answer. Its model columns run a
different process from the live one, so treat small differences as noise.

Note: the checker test that fails on the task board (S2) is a date problem in the test, not a broken picker. The test
posts calls dated 2026-10-22, and the picker only takes calls from the last 14 days
(`tests/test_checker.py:26`, `tests/test_service.py:66`, `server.py:726`). The live /checker page is fine.

Second number to watch, beside word errors: **calls received per hour** against the usual rate, and SDRTrunk uptime
(A6). A setting that improves words by 2 points means little if whole hours of calls are missing.

## 3. Ranked recommendations

Effort: S = small (hours), M = medium (a day or two), L = large. "Est." = estimate, not measured. A1 to A6 are about
measuring and change no transcript.

| Id | Title | Expected effect | Effort | Risk | How to measure | Files an implementation task would touch | Needs the user |
|---|---|---|---|---|---|---|---|
| A1 | Freeze a private reference set that also covers blank, short, skipped and FM calls | Measurement only. Lets fixes that recover blanked or short calls get credit | M | Typing time. Copied audio must stay under `data/` | List file counts calls per group. A second run with the same config gives the same score | `transcriber/sdrtrunk_transcriber/db.py`, `server.py`, `web/checker.html`, `whisper_check.py`, `transcriber/README.md`; test fix in `transcriber/tests/test_checker.py` | Decision: how many calls to type, and whether air calls are included. You do the typing |
| A2 | One fair scorer: same writing rules on both sides, one error count, ranges, key-item accuracy, same call set in every column | Measurement only. Stops format differences counting as mistakes and shows whether a 1-2 point change is real | M | A too-eager normaliser can hide real errors; keep the raw score beside it | Unit tests on pairs like "ten four" / "10-4". Rescoring today's typed calls: normalised score must not exceed raw | `whisper_check.py`, `compare.py` (or a new `score.py`), `tests/test_checker.py`, `tests/test_compare.py` | Decision: which matters most, all words or units/addresses/times |
| A3 | Make the test run exactly the live process, with one switch per setting | None directly. Without it, test numbers do not match what the live system does | M | Touches the live code path in `worker.py`; needs careful tests. Reaches the live system only through the updater | Same audio and a fake Whisper through the live path and the test give identical text | `worker.py`, `compare.py`, `whisper_check.py`, `whisper-check.bat`, `tests/test_compare.py`, `tests/test_checker.py`, `README.md` | No |
| A4 | Keep both versions of every careful retry | Measurement only. Today the losing version is thrown away, so nobody can tell if retries help | S | Low. One more database column | Count of retries where the kept version beat the other, against typed calls | `worker.py`, `db.py`, `whisper_check.py`, `tests/test_service.py` | No |
| A5 | Log what the hint list holds per call; give codes, corrections and vocabulary their own size limits | Unknown until logged. If place names are cut today, restoring them could help street names, the error most of the fixing machinery exists for (est.) | S (log) / S-M (limits) | Low. Some rarely used corrections leave the hint list | Log: characters and terms per section, places kept, calls with zero places. Then street-name accuracy on the frozen set | `worker.py`, `codes.py`, `corrections.py`, `config.py`, `config.example.toml`, `README.md` | No |
| A6 | Count lost calls: calls per hour against the usual rate, and SDRTrunk uptime | No word change. Each hour down loses all of its calls, likely more than any Whisper tweak (est.; crash rate unknown) | S | None (report only) | Calls per hour and gaps in the call log; SDRTrunk run time | `whisper_check.py` or a small report in `server.py`, `README.md` | Decision: check whether the CPU or memory is overclocked and whether a newer Java build exists (separate from this task) |
| A7 | Apply a learned correction only after it repeats, or only on its own talkgroup | Removes a source of wrong word swaps. Size depends on your corrections file (not read) | S | Some real fixes take effect one edit later | Corrections on / off / gated on the frozen set; count right-to-wrong and wrong-to-right changes | `corrections.py`, `tests/test_corrections.py`, `README.md` | Decision: wait for a second edit, or keep to own talkgroup |
| A8 | Test the hint style: none, current list, a short call-specific list, a short example sentence | Est. a few points better on street and unit spelling and fewer echoed hint lists; overall could go either way | S | A shorter list may lose rare street spellings. An example sentence can be echoed and is not caught by today's echo filter | Street and unit accuracy per talkgroup; count of "hint echo" removals; count of calls containing the example sentence | `worker.py`, `hints.py`, `places.py`, `junk.py`, `config.example.toml` | No |
| A9 | Compare Whisper models on your calls: turbo (now), large-v3, distil-large-v3.5 | Est. 0-3 points either way. Outside tests show near-ties. distil may be about 1.5x faster | S | Offline test only. large-v3 is several times slower (est.); could be used only for retries | `whisper-check.bat all` on the frozen set: score per channel, seconds per call, memory | `whisper_check.py`, `compare_models.py`, `backends.py`, `config.example.toml` | **Download about 6 GB of models** from Hugging Face (counts as a model install). Do after A3 |
| A10 | Hiss reducer on or off, FM channels only | Est. 0-4 points on FM, direction unknown. Outside studies find noise removal often hurts Whisper. No effect on P25 | S | Low. One config switch | Score on FM talkgroups with `reduce_hiss` on and off | `config.example.toml`, `audio.py` | Enough typed FM calls |
| A11 | Voice detector: off, as now, and with more padding | Est. 0-1 points (corrected). Main value is confirming it does not clip the first word, often the unit number | S | Without it, more made-up text on silent or tone-only calls | Words missed among the first three of each call; words added; whole calls missed (needs A1's blank calls) | `backends.py`, `config.py`, `config.example.toml` | No |
| A12 | Recheck the 2 kHz lift (0, 4, 6 dB) on the blind set | Unknown. The earlier test (43% to 27% wrong words) used biased references; direction is probably right, size uncertain | S | Low | Score per talkgroup type (P25 / FM) | `config.example.toml` (setting `presence_db`) | No |
| A13 | Fix how the careful retry picks its winner; lower its top temperatures | Small (corrected). Stops a retry winning by leaving out a street or unit | S | Low. A few lines | After A4: score of both versions on typed calls, before and after the rule change | `selfcheck.py`, `config.py`, `tests/test_service.py` | No |
| A14 | Check whether Whisper's confidence actually predicts errors | Indirect: fewer wasted retries, fewer missed bad calls. Shows whether the Ollama check earns its graphics card time | S | Very low (report only) | Score by confidence band; hit rate of each self-check reason against typed calls | `whisper_check.py`, later `config.example.toml` thresholds | No |
| A15 | Higher MP3 quality, or lossless audio, for the transcriber | Est. 0-5% fewer errors, low confidence. Test offline first | S (setting) / M (lossless upload) | 32 kbps doubles file size. The MP3 setting is global and also changes other streams | Same calls as WAV, MP3 16 kbps and 32 kbps through the same process | `MP3Setting.java`, `AudioSegmentRecorder.java`, `RdioScannerBroadcaster.java`, `README.md` | You read and, if chosen, change the MP3 setting in SDRTrunk. Decision: is a global change acceptable |
| A16 | Drop made-up "thank you"-style phrases trailing real speech | Small. A few added words per hundred FM calls; cleaner text | S | A real low-confidence "thank you" at the end could be dropped | "Added" word count for stock phrases, before and after | `backends.py`, `junk.py` | No |
| A17 | Check whether the volume leveler leaves call starts too quiet | Est. small. Could help the opening words after a loud call | S (measure) | A Java change in the audio path; pumping if too fast | Level of the first 1.5 s against the rest, over about 1000 stored calls; errors in the first 3 words | `AudioLeveler.java`, `AbstractAudioModule.java` | No |
| A18 | Check that the word cap never cuts off real speech | Rare. When it happens, the end of a dispatch (often the address or time) is lost | S | A higher cap lets runaway loops run longer | Calls that hit the cap and their missed words at the end | `backends.py` | No |
| A19 | Voice band edges: leave the top edge; test the low edge on P25 only | About 0 (corrected) | S | Lowering the low edge on FM lets in squelch tone hum | Score per talkgroup type | `audio.py`, `config.py`, `tests/test_audio.py` | No |
| A20 | Pick among Whisper's alternative guesses using your street and unit lists | Unknown, likely small (corrected). Only after A4 and A13 show retries are worth it | M-L | Medium. Bypasses part of faster-whisper. Could prefer a known street that was not said | Score on flagged calls with and without; swaps that matched your typed text | `backends.py`, `worker.py`, `selfcheck.py` | No |
| A21 | Long term: try a P25-trained model offline, or train Whisper on your own calls (unverifiable) | Largest ceiling. Studies suggest 10-20+ points from local training; no published score for the P25 model | L (very large) | High: new software stack, card memory shared with Ollama, hint words would not carry over | `whisper-check` score per channel against turbo on the same calls | `backends.py`, `whisper_check.py`, `requirements.txt` | **Package installs** (PyTorch 2.14 or older for CUDA 12.6, plus qwen-asr or transformers/peft) in a separate test environment, and a **model download** of about 1.6-3 GB |
| A22 | Pin the exact Whisper library versions that work on these cards (not accuracy) | No accuracy change. Prevents a future update breaking Whisper on GTX 10-series cards | S | Very low. Review pins when upgrading | `pip show ctranslate2 faster-whisper` in the live environment, then a fresh install in a worktree | `transcriber/requirements.txt` | You read the installed versions in the live environment |

### Notes per item (evidence and reviewer corrections)

All transcriber paths are under `transcriber/sdrtrunk_transcriber/` unless shown otherwise.

- **A1** (ACC-3, corrected; plus two reviewer additions). The picker only takes finished calls with text, 3-30 s, not
  air, not station IDs, from the last 14 days (`db.py:446-452`, `server.py:726`). Skipped calls and calls saved empty
  are dropped from scoring (`whisper_check.py:87`; `server.py:741` saves ""). Reviewer correction: a setting that
  blanks a call already counts as a full miss on a fixed set. The real gap is that calls live Whisper already blanked,
  and calls you skip, never enter the set, so fixes that recover them get no credit and the set leans to easy calls.
  `whisper_check.py:87` must accept "" for this.
- **A2** (ACC-2 plus reviewer additions). Words are split raw (`compare.py:37-49`), so "13:46" is 2 words, "1346" 1,
  "1:46 PM" 3. Twelve-hour output is on by default (`config.py:139`) and the checker asks you to type numbers "the way
  the call log does" (`web/checker.html:40-42`). `compare.py` averages per call; `whisper_check.py:67-83` pools.
  `whisper_check.edits` (`:52-64`) counts difflib blocks, which is not a true edit distance, so the two tools disagree;
  use one Levenshtein count. "As logged" is scored only on calls without a hand fix (`whisper_check.py:150-152`),
  model columns on all typed calls (`:166-168`); score all columns on the same calls, tagged with the model that made
  them. Entity extraction can reuse `numbers.read_numbers`, `hints.unit_names`, `places.unknown_streets`.
- **A3** (ACC-1 with ACC-4 folded in). The test runner (`compare.py:79-100`) lacks the min-duration and Morse skip,
  speaker leveling for air, the air prompt and air normaliser, the self-check retry, the address fixer and twelve-hour
  times (`worker.py:258-299, 359-377`). `whisper_check.py:123` passes no learned hints although live hints are on
  (`config.py:168`); without them the test's hint list has room for more place names than the live one
  (`worker.py:73-74`). A sweep mode (several settings in one model load) is a convenience; single switches already
  work through `--config` (`whisper_check.py:271, 279`).
- **A4** (reviewer "missed"). The retry text is kept only when it wins (`worker.py:339-351`); `db.py:335-340` has only
  `first_transcript` and `check_status`. Select retried calls by `first_transcript IS NOT NULL`, not by
  `check_status='rechecked'`: a kept retry still marked unsure also has it (`worker.py:354`).
- **A5** (reviewer "missed", strengthens ACC-5). Terms are dropped from the front past 600 characters
  (`worker.py:73-74`), order places, codes, corrections, learned, vocabulary (`worker.py:135-136`). Only places (400,
  `places.py:221-236`) and learned hints (160, `hints.py:104`) have limits. `codes.prompt_terms`
  (`codes.py:292-294`) and `corrections.prompt_terms` (`corrections.py:170-179`, grows with every edit) have none.
  Once those pass about 440 characters no place names reach Whisper (inference; personal files not read).
- **A6** (reviewer "missed"). Measured 2026-12-14: no `java.exe` running at the snapshot. Two crash logs fault inside
  `jvm.dll` in unrelated JVM parts (C2 compiler thread, G1 garbage collector; `hs_err_pid29024.log`,
  `hs_err_pid30184.log`, JRE 27.0.1+11). Neither is in the audio path. Crashes in two unrelated JVM parts can mean a
  JVM bug or unstable hardware (inference, not shown). Crash frequency unknown.
- **A7** (ACC-8). One edit learns up to 4-word replacements (`corrections.py:59-79`), saved with no talkgroup, so
  global (`:41`, `:196-215`). Every row is applied in sequence, so one row's output can feed the next (`:158-168`),
  and each row also becomes a hint with no limit (`:170-179`). The only guard is a common-word list (`:30-34`).
- **A8** (ACC-5 and ASR-7 merged). Prompt is a comma list (`worker.py:78-80`). The echo filter only catches whole
  hint terms in list order (`junk.py:116-135`), so a sentence echo would pass. An example sentence costs about 20 of
  the 224 tokens, pushing out more place names (see A5). Use an invented line such as "Engine 12 responding to 100
  Main Street. 10-4." Outside source: OpenAI Whisper prompting guide
  (https://developers.openai.com/cookbook/examples/whisper_prompting_guide). With carry-over off, the prompt only
  affects the first 30 s of speech (outside source; matters only for long calls).
- **A9** (ACC-6 and ASR-1 merged). Live model large-v3-turbo int8 (`config.py:105, 113`). Candidates are already
  listed (`whisper_check.py:37-41`, `compare_models.py:25-30`); about 6 GB download (`README.md:635-637`). Memory
  1.4-4.3 GB across all four models (`whisper_check.py:35-36`), so turbo plus large-v3 for retries likely fits the
  1070's 8 GB (est.). No model result is recorded in `docs/STATUS.md` or `docs/TASKS.md`. Outside sources (not
  verified by the reviewer): https://huggingface.co/distil-whisper/distil-large-v3.5,
  https://arxiv.org/html/2502.12414. Optional fifth candidate: `medium.en`.
- **A10** (ASR-3). Spectral hiss reduction, floor -12 dB, skipped above 35 dB signal-to-noise, so P25 is skipped
  per the code comment, not measured (`audio.py:52-56, 163-184`; `config.example.toml:59`). If it is a tie, turn it
  off. Outside sources (not verified): https://arxiv.org/pdf/2512.17562, https://arxiv.org/abs/2603.04710.
- **A11** (ACC-10 and ASR-8 merged, gain corrected). Threshold 0.2, min silence 300 ms (`config.py:114-119`,
  `backends.py:153-155`); padding not passed, so faster-whisper's default 400 ms applies (outside source), which
  already makes clipped starts less likely. Tones are cut before Whisper (`audio.py:351-354`).
- **A12** (from ACC-4's grid). The +4 dB result is a code comment (`audio.py:32-34`), scored against hand-fixed text,
  which the tools themselves call biased (`whisper_check.py:5-6`). The reviewer thinks such bias tends to understate
  gains, so the direction is likely right.
- **A13** (ACC-7, corrected). `selfcheck.better()` prefers fewer problems, and "unknown street/unit" count as problems
  (`selfcheck.py:81-84, 119-130`), so a retry that drops a street wins. Retry temperatures go to 0.8
  (`config.py:206`) though the config says high temperatures add made-up text (`config.py:47-49`); they only fire on
  fallback, so few calls change (est.). Depends on A4.
- **A14** (ASR-4). Confidence drives the stock-phrase drop (`junk.py:150`), the unsure flag (`selfcheck.py:79`), the
  Ollama gate (`selfcheck.py:101`) and the retry tie-break (`selfcheck.py:128-130`); values in `config.py:187, 200`,
  `config.example.toml:150, 156`. `whisper_check.py:118-127` discards confidence. (The investigator's selfcheck line
  numbers were wrong; these are the reviewer's.) Outside source (not verified): https://arxiv.org/abs/2609.30469v2.
- **A15** (ACC-9 and ASR-2 merged). Default CBR 16 kbps (`MP3Setting.java:36, 62-65`), global
  (`BroadcastFactory.java:63-64`), upload is MP3 only (`RdioScannerBroadcaster.java:71`). CBR_32 accepts 16 kHz
  (`MP3Setting.java:92-100`). The transcriber already accepts `.wav` uploads (`server.py:353-355`), so lossless needs
  only a Java uploader change. Offline test: WAV copies at 8 kHz (`AudioSegmentRecorder.java:151-173`), encoded both
  ways. Unverified: LAME at 16 kbps may filter near 3.7 kHz and resample to 8 kHz internally.
- **A16** (ASR-6). Stock phrases are dropped only as the whole call (`junk.py:150, 168`) or an exact segment match
  (`backends.py:19-30, 83`). Limit the new rule to the last segment and low confidence; dispatchers do say "thank
  you" (`backends.py:18`). Outside source (not verified): https://arxiv.org/abs/2501.11378.
- **A17** (ACC-11; reviewer's citations). Gain carries over between calls on the same audio module
  (`AudioLeveler.java:34-35`), rises at most 12 dB/s (`:53`); `resetDetector` keeps the gain (`:105-112`), called at
  call start (`AbstractAudioModule.java:136-139`). The transcriber applies one gain per call (`audio.py:269-283`), so
  a ramp inside a call stays. Measure first; no Java change unless starts are often 6 dB or more quieter.
- **A18** (ACC-13). Cap is `min(216, ceil(min(dur,30)*8)+16)` tokens per 30 s window (`backends.py:46-57`). For calls
  of 25 s or more it is already 216, so raising the rate only helps shorter calls.
- **A19** (ACC-12, corrected). Source audio is 8 kHz, so nothing real exists above 4 kHz; top-edge gain about 0. The
  low cut exists to remove squelch tones of 67-254 Hz (`audio.py:12`).
- **A20** (ASR-5, corrected effort). Getting alternative guesses means calling CTranslate2 directly instead of
  faster-whisper's `transcribe()`, re-doing voice detection, windowing and fallback. Lower guesses often differ only
  in punctuation. The investigator's 10-30% estimate has no support.
- **A21** (ASR-10, unverifiable: all evidence is outside sources the reviewer could not check). Police-radio study:
  stock large-v3 about 51% wrong words, locally trained about 27%, human typists about 26%
  (https://arxiv.org/html/2409.10858v1). P25 model: https://huggingface.co/trunk-reporter/qwen3-asr-p25-0.6B (no
  published score; would need float32 on these cards). PyTorch for these cards stops at 2.14 with CUDA 12.6
  (https://dev-discuss.pytorch.org/t/notice-cuda-12-6-wheels-will-no-longer-be-published-from-pytorch-2-15-drops-maxwell-pascal-volta/3432).
  The 1070 Ti also holds the Ollama model (`config.example.toml:300`). Current backends: faster-whisper, whisper.cpp,
  none (`backends.py:223-231`).
- **A22** (ASR-9, corrected). `faster-whisper>=1.1` at `requirements.txt:8`. faster-whisper already limits
  ctranslate2 below 5 (outside source, recalled), so pin the exact working versions instead.

## 4. Checked and dropped

The reviewer refuted no finding outright. These parts were dropped or changed:

- **"A setting that drops whole calls looks better today"** (ACC-3): wrong. On a fixed typed set a blanked call
  already counts as fully wrong. The real gap is the opposite (see A1).
- **Lowering the voice band's low edge to 100-200 Hz on all channels** (ACC-12): dropped for FM. It would let squelch
  tone hum back in. Only a P25-only test remains (A19).
- **Widening the top band edge for a gain**: about 0, because the source audio has nothing above 4 kHz.
- **"N-best fixes 10-30% of flagged calls", effort M** (ASR-5): the figure has no support and the effort is M-L. Kept
  only as a later idea (A20).
- **Adding `ctranslate2<5`** (ASR-9): adds little, faster-whisper already sets that limit. Replaced by exact pins
  (A22).
- **Parakeet or Canary models, and recognising speech straight from P25 voice-codec data** (ASR-11, unverifiable): not
  recommended now. On police radio Parakeet beat Whisper by only about 3 points, it needs a heavier software stack on
  these cards, and SDRTrunk does not send the codec data the P25 approach needs (`RdioScannerBroadcaster.java:71`
  sends MP3 only). Look again if a P25 model publishes real dispatch scores.
- **Wrong line numbers in the investigations** (substance correct, fixed above): `junk.py:189-343` (file has 170
  lines; content at 116-170), `selfcheck.py:240-300` (file has 130 lines), `AudioLeveler.java:15-16` (licence
  header), `requirements.txt` off by one.
- **The two Java crashes as a cause of bad transcripts**: not in the audio path, so not an accuracy cause. They matter
  only as lost calls (A6).

## 5. Open questions for you

1. Which MP3 setting and sample rate does SDRTrunk use now (Preferences, audio/streaming)? Are Audio Leveling and
   "normalize before encode" on? Is a change to the global MP3 setting acceptable, given it also affects other streams?
2. How many calls have you typed on the /checker page so far? Have `whisper-check.bat all` or the model comparison
   ever been run?
3. Which matters most to you: all words, or mainly unit numbers, addresses and times? This decides which score wins
   when they disagree.
4. How many reference calls are you willing to type (150-250 suggested), and should air calls be included?
5. Which graphics card may tests use, and when?
6. May the extra Whisper models (about 6 GB) be downloaded for the comparison (A9)?
7. Should a learned correction wait for a second edit, or apply only on the talkgroup where it was learned (A7)?
8. Does your `config.toml` change any Whisper or audio defaults (model, voice detector, beam, 2 kHz lift, hint
   limits)? Is the `[summaries]` section on? Without it the Ollama self-check is off.
9. Which faster-whisper and ctranslate2 versions are installed in the live environment (`pip show ctranslate2
   faster-whisper`, run by you)?
10. Are your P25 talkgroups Phase 1 or Phase 2? (Only matters for the long-term A21 and the watch list above.)
11. Would you allow a separate test environment with PyTorch to try a P25-trained model (A21)? It needs package
    installs and a 1.6-3 GB model download.
12. Is the CPU or memory overclocked, and is a newer Java build available? Two unrelated Java crashes suggest checking
    both (A6).
