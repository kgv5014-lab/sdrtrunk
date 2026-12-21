# Sample-drop report

SDRTrunk writes a warning to its log when a tuner delivers fewer radio samples than it should ("Tuner [...] is
dropping samples ... (331 ms ...) were lost"). Lost samples mean broken decoding and choppy audio. This folder has two
small tools to find out **when** that happens and **what the PC was doing at that moment**:

- `drop_report.py` reads SDRTrunk's log files and prints a table per hour.
- `record-load.bat` records the PC's CPU, memory and paging every 10 seconds, so the report can show the load next
  to the drops.

Both only read or record; they change nothing in SDRTrunk or the transcriber.

## 1. Report from the logs alone

Open a command window and run (any Python 3.8 or newer works, for example the transcriber's):

```
E:\SDR-Stuff\sdrtrunk-transcriber\.venv\Scripts\python.exe tools\drop-report\drop_report.py --days 7
```

Without a folder it finds SDRTrunk's log folder from SDRTrunk's own settings (here
`E:\SDR-Stuff\SDRTrunk\SDRTrunk\logs`). You can also name files or folders yourself:

```
python drop_report.py E:\SDR-Stuff\SDRTrunk\SDRTrunk\logs --since 2026-12-07 --until 2026-12-08
```

What the table shows per hour:

| Column | Meaning |
|---|---|
| one column per tuner (e.g. `R820T-11`) | drop warnings of that tuner (SDRTrunk writes at most one per tuner per minute) |
| `lost s`, `max s` | seconds of samples the warnings say were lost, all tuners together; the largest single warning |
| `min`, `2T`, `3T`, `4T` | minutes with a drop warning; minutes in which 2, 3, 4 or more tuners warned. Several tuners at once points to the whole PC stalling, not to one dongle or USB port |
| `QF buf ifft chan oth` | "queue is full" warnings: the polyphase buffer (1 second of samples waiting), the IFFT step, per-channel queues, others. These mean SDRTrunk itself fell behind |
| `unabl`, `retun` | "Unable to source channel" lines and tuner retune errors (channel rotation) |
| `heapMB` | highest Java memory use shown on the log lines that hour |

Below the table: totals per tuner and per day, how often tuners dropped together, the average for each hour of the
day, the worst hours, and the queue-full warnings by queue.

Options: `--days N` (last N days, today included), `--since` / `--until` (dates, YYYY-MM-DD), `--minutes 1` (per
minute instead of per hour; also 5, 10, 15, 30), `--csv report.csv` (also save the table for a spreadsheet),
`--top N` (how many worst hours).

Good to know: a warning is written up to about a minute after the loss, and it counts what was lost since that
tuner's previous warning. Hours are those of the log line.

## 2. Record the PC's load at the same time

Double-click `record-load.bat` (or start it minimized: `start "load" /min tools\drop-report\record-load.bat`). It
writes a CSV file every 15 minutes into `%USERPROFILE%\SDRTrunk-load` (about 10 MB a day). Leave the window open for a
few busy days. To stop, click in the window, press **Ctrl+C** and answer **Y**; what was recorded stays.

Another folder or interval: `record-load.bat D:\load 5` (every 5 seconds; 5 to 15 is sensible).

It records with Windows' own `typeperf`: total CPU, the processor queue, free memory, committed memory, paging (pages
read from disk per second, page faults), disk busy time, and the CPU, page faults and memory of `java` (SDRTrunk;
Gradle builds also run as `java`), `python` (transcriber, tests), `ollama` and `MsMpEng` (Windows Defender). The
counter list is in `counters.txt`.

## 3. Report with the load next to the drops

```
python drop_report.py --days 7 --load %USERPROFILE%\SDRTrunk-load
```

The table gets extra columns: `CPU%` (average) and `CPUmax`, `runq` (most programs waiting for a CPU), `freeMB` (least
free memory), `pgIn/s` (pages read back from disk per second: high values mean memory is short), the CPU of java,
python, ollama, Desktop Window Manager (dwm) and Defender (in % of **one** core; 400 = all four cores), and `late` (samples typeperf itself took
too long to take, a sign the whole PC was held up).

At the end, a small table compares the load in minutes without drops, with drops on 1-2 tuners and with drops on 3 or
more tuners, plus `r`, the correlation of each load figure with the milliseconds lost (near 0: no relation; near 1:
they rise together). Reading it:

- free memory low and pages read from disk high in drop minutes: memory is short (paging);
- CPU near 100% and a long processor queue in drop minutes, with python or ollama high: other programs take the CPU;
- drops and queue-full warnings while CPU and memory look normal: look at SDRTrunk itself (Java pauses; a GC log
  would show them).

## Tests

```
E:\SDR-Stuff\sdrtrunk-transcriber\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tools/drop-report/tests
```

The tests use made-up log lines and a made-up typeperf file in a temporary folder.
