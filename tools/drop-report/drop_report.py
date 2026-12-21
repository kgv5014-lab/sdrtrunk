#!/usr/bin/env python3
"""Sample-drop report for SDRTrunk.

Reads SDRTrunk's application logs (read-only) and prints, per hour (or per minute):

- the "is dropping samples" warnings of each tuner (from SampleDropMonitor) and the milliseconds of samples they say
  were lost;
- in how many minutes the tuners dropped, and how many tuners dropped in the same minute;
- the Dispatcher "queue is full" warnings, grouped by dispatcher (polyphase buffer, IFFT, per-channel, other);
- the TunerManager "Unable to source channel" lines, tuner retune errors and the peak Java heap shown on log lines.

With --load it also reads CSV files written by Windows typeperf (see record-load.bat) and shows CPU, memory and paging
next to the drops, plus a comparison of the load in minutes with and without drops.

Standard library only. Nothing is written except the optional --csv file.
"""

import argparse
import csv
import datetime as dt
import glob
import math
import os
import re
import sys
from collections import Counter, defaultdict

# ---------------------------------------------------------------------------------------------------------------------
# SDRTrunk log lines
# ---------------------------------------------------------------------------------------------------------------------

# ApplicationLog pattern: "%d{yyyyMMdd HHmmss.SSS} [%thread] %-5level %logger{30} - %msg  %memory_usage"
LINE_RE = re.compile(r"^(\d{8}) (\d{6})(?:\.(\d{1,3}))? ")

# SampleDropMonitor.java
DROP_RE = re.compile(
    r"Tuner \[(?P<tuner>[^\]]+)\] is dropping samples - approximately \[(?P<samples>\d+)\] samples "
    r"\((?P<ms>\d+) ms, (?P<pct>[\d.,]+)% of the sample stream\) were lost over the last (?P<period>\d+) seconds")

# Dispatcher.java. The dispatcher name can contain brackets ("sdrtrunk channel [24/P25-1] MULTI FREQ").
QUEUE_FULL_RE = re.compile(
    r"Dispatcher \[(?P<name>.+?)\] queue is full, consumer is not keeping up - dropped \[(?P<count>\d+)\] elements")

# TunerManager.java
UNABLE_RE = re.compile(r"Unable to source channel \[")

# PolyphaseChannelSourceManager.java
RETUNE_RE = re.compile(r"Error while updating tuner controller with new center frequency")

# MemoryUsageLogger.java, at the end of every line: "[839MB/1GB 81%]"
HEAP_RE = re.compile(r"\[(\d+)(bytes|KB|MB|GB)/(\d+)(bytes|KB|MB|GB) \d+%\]\s*$")
UNIT_MB = {"bytes": 1.0 / (1024 * 1024), "KB": 1.0 / 1024, "MB": 1.0, "GB": 1024.0}

QUEUE_GROUPS = ("buffer", "ifft", "channel", "other")


def tuner_label(name):
    """'RTL-2832/R820T 00000011' -> 'R820T-11'. Other names are kept, without spaces."""
    match = re.match(r"^[^/]*/(\S+) (\S+)$", name)
    if match:
        serial = match.group(2).lstrip("0") or "0"
        return match.group(1) + "-" + serial
    return name.replace(" ", "_")


def queue_group(name):
    lower = name.lower()
    if "polyphase buffer processor" in lower:
        return "buffer"
    if "ifft processor" in lower:
        return "ifft"
    if lower.startswith("sdrtrunk channel ["):
        return "channel"
    return "other"


def parse_line_time(line):
    match = LINE_RE.match(line)
    if not match:
        return None
    try:
        stamp = dt.datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    if match.group(3):
        stamp += dt.timedelta(milliseconds=int(match.group(3).ljust(3, "0")))
    return stamp


def parse_log_lines(lines):
    """Yields (time, kind, data) for the lines this report uses. kind is one of 'line' (any timestamped line; data is
    the heap MB or None), 'drop', 'queue', 'unable', 'retune'."""
    for line in lines:
        stamp = parse_line_time(line)
        if stamp is None:
            continue  # stack trace or continuation line
        heap = None
        heap_match = HEAP_RE.search(line)
        if heap_match:
            heap = int(heap_match.group(1)) * UNIT_MB[heap_match.group(2)]
        yield stamp, "line", heap

        if "is dropping samples" in line:
            match = DROP_RE.search(line)
            if match:
                yield stamp, "drop", {
                    "tuner": match.group("tuner"),
                    "samples": int(match.group("samples")),
                    "ms": int(match.group("ms")),
                    "percent": float(match.group("pct").replace(",", ".")),
                    "period": int(match.group("period")),
                }
        elif "queue is full" in line:
            match = QUEUE_FULL_RE.search(line)
            if match:
                yield stamp, "queue", {"name": match.group("name"), "count": int(match.group("count"))}
        elif "Unable to source channel" in line:
            if UNABLE_RE.search(line):
                yield stamp, "unable", None
        elif "Error while updating tuner controller" in line:
            if RETUNE_RE.search(line):
                yield stamp, "retune", None


def expand_log_paths(paths):
    """Files are taken as they are; folders give their *sdrtrunk_app.log files. Sorted, without duplicates."""
    found = []
    for path in paths:
        if os.path.isdir(path):
            found.extend(glob.glob(os.path.join(path, "*sdrtrunk_app.log")))
        elif os.path.isfile(path):
            found.append(path)
        else:
            raise SystemExit("Not found: " + path)
    seen = set()
    result = []
    for path in sorted(found):
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def log_file_before(path, since):
    """True for a dated daily log (20261207_sdrtrunk_app.log, one day per file) from before the first wanted day."""
    match = re.match(r"^(\d{8})_", os.path.basename(path))
    if since is None or not match:
        return False
    try:
        return dt.datetime.strptime(match.group(1), "%Y%m%d").date() < since.date()
    except ValueError:
        return False


def decode_java_prefs(value):
    """Java stores preference strings in the registry with '/X' for capital X and '//' for '/'."""
    out = []
    i = 0
    while i < len(value):
        char = value[i]
        if char == "/" and i + 1 < len(value):
            out.append(value[i + 1])
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def default_log_dir():
    """SDRTrunk's application log folder: the stored setting, else <user home>/SDRTrunk/logs (DirectorySettings)."""
    try:
        import winreg  # Windows only

        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\JavaSoft\Prefs\io\github\dsheirer\preference\directory")
        values = {}
        for name in ("directory.application.logs", "directory.application.root"):
            try:
                values[name] = decode_java_prefs(winreg.QueryValueEx(key, name)[0])
            except OSError:
                pass
        if "directory.application.logs" in values:
            return os.path.normpath(values["directory.application.logs"])
        if "directory.application.root" in values:
            return os.path.normpath(os.path.join(values["directory.application.root"], "logs"))
    except (ImportError, OSError):
        pass
    return os.path.join(os.path.expanduser("~"), "SDRTrunk", "logs")


# ---------------------------------------------------------------------------------------------------------------------
# typeperf CSV
# ---------------------------------------------------------------------------------------------------------------------

LOAD_TIME_FORMATS_MONTH_FIRST = ("%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f",
                                 "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S")
LOAD_TIME_FORMATS_DAY_FIRST = ("%d/%m/%Y %H:%M:%S.%f", "%d/%m/%Y %H:%M:%S") + LOAD_TIME_FORMATS_MONTH_FIRST[2:]

# (pattern on the counter path without the computer name, metric key, scale). Process counters are summed over all
# instances of the program (java, java#1, ...).
COUNTER_MAP = (
    (re.compile(r"^\\Processor(?:Information)?\(_Total\)\\% Processor Time$", re.I), "cpu", 1.0),
    (re.compile(r"^\\System\\Processor Queue Length$", re.I), "runq", 1.0),
    (re.compile(r"^\\Memory\\Available MBytes$", re.I), "free_mb", 1.0),
    (re.compile(r"^\\Memory\\Committed Bytes$", re.I), "commit_gb", 1.0 / 2 ** 30),
    (re.compile(r"^\\Memory\\% Committed Bytes In Use$", re.I), "commit_pct", 1.0),
    (re.compile(r"^\\Memory\\Pages/sec$", re.I), "pages_s", 1.0),
    (re.compile(r"^\\Memory\\Pages Input/sec$", re.I), "pages_in_s", 1.0),
    (re.compile(r"^\\Memory\\Page Faults/sec$", re.I), "faults_s", 1.0),
    (re.compile(r"^\\PhysicalDisk\(_Total\)\\% Disk Time$", re.I), "disk_pct", 1.0),
)
PROCESS_RE = re.compile(r"^\\Process\((?P<name>[^)#]+)(?:#\d+)?\)\\(?P<counter>.+)$", re.I)
PROCESS_COUNTERS = {"% processor time": ("cpu_", 1.0), "page faults/sec": ("faults_", 1.0),
                    "working set": ("ws_mb_", 1.0 / 2 ** 20)}


def counter_key(header):
    """Maps a typeperf column header ('\\\\PC\\Memory\\Available MBytes') to (metric key, scale), or None."""
    path = header
    if path.startswith("\\\\"):
        rest = path[2:]
        slash = rest.find("\\")
        path = rest[slash:] if slash >= 0 else rest
    for pattern, key, scale in COUNTER_MAP:
        if pattern.match(path):
            return key, scale
    match = PROCESS_RE.match(path)
    if match:
        name = match.group("name").strip().lower()
        counter = match.group("counter").strip().lower()
        if name in ("_total", "idle"):
            return None
        if counter in PROCESS_COUNTERS:
            prefix, scale = PROCESS_COUNTERS[counter]
            return prefix + name, scale
    return None


def parse_load_time(text, day_first=False):
    text = text.strip()
    for fmt in (LOAD_TIME_FORMATS_DAY_FIRST if day_first else LOAD_TIME_FORMATS_MONTH_FIRST):
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def parse_number(text):
    text = text.strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        try:
            value = float(text.replace(",", "."))
        except ValueError:
            return None
    return value if math.isfinite(value) else None


def read_load_csv(path, day_first=False):
    """Returns a list of (time, {metric: value}) from one typeperf CSV, in file order."""
    samples = []
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if not header:
            return samples
        columns = [(index, counter_key(name)) for index, name in enumerate(header) if index > 0]
        columns = [(index, key) for index, key in columns if key]
        for row in reader:
            if not row:
                continue
            stamp = parse_load_time(row[0], day_first)
            if stamp is None:
                continue  # typeperf status lines or a cut-off last line
            values = {}
            for index, (key, scale) in columns:
                if index >= len(row):
                    continue
                value = parse_number(row[index])
                if value is None:
                    continue
                values[key] = values.get(key, 0.0) + value * scale
            if values:
                samples.append((stamp, values))
    return samples


def expand_load_paths(paths):
    found = []
    for path in paths:
        if os.path.isdir(path):
            found.extend(glob.glob(os.path.join(path, "*.csv")))
        elif os.path.isfile(path):
            found.append(path)
        else:
            raise SystemExit("Not found: " + path)
    return sorted(set(found))


def read_load(paths, day_first=False):
    """All samples of all files, sorted by time, each marked 'late' when it came more than 1.5 times the usual
    sample interval after the previous one (typeperf itself was held up, a sign the PC stalled)."""
    samples = []
    for path in paths:
        file_samples = read_load_csv(path, day_first)
        gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(file_samples, file_samples[1:])]
        gaps = [gap for gap in gaps if gap > 0]
        usual = sorted(gaps)[len(gaps) // 2] if gaps else None
        previous = None
        for stamp, values in file_samples:
            late = bool(previous and usual and (stamp - previous).total_seconds() > 1.5 * usual
                        and (stamp - previous).total_seconds() < 10 * usual)
            values = dict(values)
            values["late"] = 1.0 if late else 0.0
            samples.append((stamp, values))
            previous = stamp
    samples.sort(key=lambda item: item[0])
    return samples


# ---------------------------------------------------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------------------------------------------------

def floor_time(stamp, minutes):
    if minutes >= 60:
        return stamp.replace(minute=0, second=0, microsecond=0)
    return stamp.replace(minute=stamp.minute - stamp.minute % minutes, second=0, microsecond=0)


class Bucket(object):
    def __init__(self):
        self.lines = 0
        self.heap_peak_mb = None
        self.drop_warnings = Counter()      # tuner -> warnings
        self.drop_ms = Counter()            # tuner -> ms lost
        self.max_ms = 0                     # largest single report
        self.drop_minutes = defaultdict(set)  # minute -> tuners
        self.queue_warnings = Counter()     # group -> warnings
        self.queue_elements = Counter()     # group -> dropped elements
        self.unable = 0
        self.retune = 0
        self.load = defaultdict(list)       # metric -> values

    def together(self):
        """Counter: number of tuners that dropped in the same minute -> minutes."""
        return Counter(len(tuners) for tuners in self.drop_minutes.values())


class Report(object):
    def __init__(self, bucket_minutes=60, since=None, until=None):
        self.bucket_minutes = bucket_minutes
        self.since = since
        self.until = until
        self.buckets = defaultdict(Bucket)
        self.tuners = set()
        self.queue_names = Counter()         # raw dispatcher name -> warnings
        self.minute_drops = defaultdict(lambda: Counter())  # minute -> tuner -> ms
        self.minute_queue = Counter()        # minute -> queue-full warnings
        self.load_minutes = defaultdict(lambda: defaultdict(list))  # minute -> metric -> values
        self.log_minutes = set()             # minutes with any SDRTrunk log line
        self.log_hours = set()               # hours with any SDRTrunk log line (SDRTrunk was running)
        self.first = None
        self.last = None

    def in_range(self, stamp):
        return (self.since is None or stamp >= self.since) and (self.until is None or stamp < self.until)

    def add_log(self, events):
        for stamp, kind, data in events:
            if not self.in_range(stamp):
                continue
            bucket = self.buckets[floor_time(stamp, self.bucket_minutes)]
            minute = floor_time(stamp, 1)
            if kind == "line":
                bucket.lines += 1
                self.log_minutes.add(minute)
                self.log_hours.add(floor_time(stamp, 60))
                self.first = stamp if self.first is None or stamp < self.first else self.first
                self.last = stamp if self.last is None or stamp > self.last else self.last
                if data is not None and (bucket.heap_peak_mb is None or data > bucket.heap_peak_mb):
                    bucket.heap_peak_mb = data
            elif kind == "drop":
                tuner = data["tuner"]
                self.tuners.add(tuner)
                bucket.drop_warnings[tuner] += 1
                bucket.drop_ms[tuner] += data["ms"]
                bucket.max_ms = max(bucket.max_ms, data["ms"])
                bucket.drop_minutes[minute].add(tuner)
                self.minute_drops[minute][tuner] += data["ms"]
            elif kind == "queue":
                group = queue_group(data["name"])
                bucket.queue_warnings[group] += 1
                bucket.queue_elements[group] += data["count"]
                self.queue_names[data["name"]] += 1
                self.minute_queue[minute] += 1
            elif kind == "unable":
                bucket.unable += 1
            elif kind == "retune":
                bucket.retune += 1

    def add_load(self, samples):
        for stamp, values in samples:
            if not self.in_range(stamp):
                continue
            bucket = self.buckets[floor_time(stamp, self.bucket_minutes)]
            minute = floor_time(stamp, 1)
            for key, value in values.items():
                bucket.load[key].append(value)
                self.load_minutes[minute][key].append(value)

    def tuner_order(self):
        return sorted(self.tuners, key=lambda name: (tuner_label(name), name))

    def load_keys(self):
        keys = set()
        for bucket in self.buckets.values():
            keys.update(bucket.load.keys())
        return keys


# ---------------------------------------------------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------------------------------------------------

def mean(values):
    return sum(values) / len(values) if values else None


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


# Load columns shown in the text table: (header, metric, how, format)
LOAD_COLUMNS = (
    ("CPU%", "cpu", "mean", "{:4.0f}"),
    ("CPUmax", "cpu", "max", "{:6.0f}"),
    ("runq", "runq", "max", "{:4.0f}"),
    ("freeMB", "free_mb", "min", "{:6.0f}"),
    ("pgIn/s", "pages_in_s", "mean", "{:6.0f}"),
    ("pgInMax", "pages_in_s", "max", "{:7.0f}"),
    ("java", "cpu_java", "mean", "{:4.0f}"),
    ("python", "cpu_python", "mean", "{:6.0f}"),
    ("ollama", "cpu_ollama", "mean", "{:6.0f}"),
    ("dwm", "cpu_dwm", "mean", "{:3.0f}"),
    ("defndr", "cpu_msmpeng", "mean", "{:6.0f}"),
    ("late", "late", "sum", "{:4.0f}"),
)


def summarize(values, how):
    if not values:
        return None
    if how == "mean":
        return mean(values)
    if how == "max":
        return max(values)
    if how == "min":
        return min(values)
    return sum(values)


def fmt(value, pattern):
    if value is None:
        width = len(pattern.format(0))
        return "-".rjust(width)
    return pattern.format(value)


def bucket_title(stamp, minutes):
    return stamp.strftime("%Y-%m-%d %H:%M")


def print_report(report, out=None, top=10):
    out = out or sys.stdout
    tuners = report.tuner_order()
    labels = [tuner_label(name) for name in tuners]
    has_load = bool(report.load_keys())
    unit = "hour" if report.bucket_minutes >= 60 else "%d min" % report.bucket_minutes

    if report.first is None and not has_load:
        print("No SDRTrunk log lines found in the chosen files and dates.", file=out)
        return

    print("SDRTrunk sample-drop report", file=out)
    if report.first is not None:
        print("Log lines from %s to %s" % (report.first.strftime("%Y-%m-%d %H:%M"),
                                           report.last.strftime("%Y-%m-%d %H:%M")), file=out)
    print("", file=out)
    print("Columns (per %s): drop warnings per tuner; 'lost s' = seconds of samples the warnings say were lost (all "
          "tuners); 'max s' = largest single report; 'min' = minutes with a drop warning; '2T/3T/4T' = minutes in "
          "which 2, 3, 4+ tuners warned; 'QF buf/ifft/chan/oth' = Dispatcher 'queue is full' warnings (polyphase "
          "buffer, IFFT, per-channel, other); 'unabl' = TunerManager 'Unable to source channel'; 'retun' = retune "
          "errors; 'heapMB' = peak Java heap on log lines." % unit, file=out)
    if has_load:
        print("Load (typeperf): CPU% = whole CPU; java/python/ollama/dwm/defndr = % of ONE core (summed over all their "
              "processes); runq = longest processor queue; freeMB = lowest free memory; pgIn/s = pages read from disk "
              "per second (hard page faults); late = typeperf samples that came late (the PC was held up).", file=out)
    print("", file=out)

    widths = [max(len(label), 5) for label in labels]
    head = "%-16s " % unit.capitalize()
    head += " ".join(label.rjust(width) for label, width in zip(labels, widths))
    head += " | lost s  max s |  min  2T  3T  4T | QF buf ifft chan  oth | unabl retun | heapMB"
    if has_load:
        head += " | " + " ".join(name.rjust(len(pattern.format(0))) for name, _, _, pattern in LOAD_COLUMNS)
    print(head, file=out)
    print("-" * len(head), file=out)

    for stamp in sorted(report.buckets):
        bucket = report.buckets[stamp]
        if bucket.lines == 0 and not bucket.load:
            continue
        together = bucket.together()
        row = "%-16s " % bucket_title(stamp, report.bucket_minutes)
        row += " ".join(str(bucket.drop_warnings.get(name, 0)).rjust(width) for name, width in zip(tuners, widths))
        row += " | %6.1f %6.1f | %4d %3d %3d %3d" % (
            sum(bucket.drop_ms.values()) / 1000.0, bucket.max_ms / 1000.0, len(bucket.drop_minutes),
            together.get(2, 0), together.get(3, 0), sum(v for k, v in together.items() if k >= 4))
        row += " | %6d %4d %4d %4d" % tuple(bucket.queue_warnings.get(group, 0) for group in QUEUE_GROUPS)
        row += " | %5d %5d | %6s" % (bucket.unable, bucket.retune,
                                     "-" if bucket.heap_peak_mb is None else "%.0f" % bucket.heap_peak_mb)
        if has_load:
            row += " | " + " ".join(fmt(summarize(bucket.load.get(metric), how), pattern)
                                    for _, metric, how, pattern in LOAD_COLUMNS)
        print(row, file=out)

    print_summary(report, tuners, labels, out, top)
    if has_load:
        print_load_comparison(report, out)


def print_summary(report, tuners, labels, out, top):
    buckets = report.buckets
    print("", file=out)
    print("Summary", file=out)
    print("-------", file=out)

    total_warnings = Counter()
    total_ms = Counter()
    for bucket in buckets.values():
        total_warnings.update(bucket.drop_warnings)
        total_ms.update(bucket.drop_ms)
    print("Drop warnings: %d, samples lost: %.1f s in all" % (sum(total_warnings.values()),
                                                                sum(total_ms.values()) / 1000.0), file=out)
    for name, label in zip(tuners, labels):
        print("  %-16s %6d warnings %9.1f s lost   (%s)" % (label, total_warnings[name], total_ms[name] / 1000.0, name),
              file=out)

    # Per day
    days = defaultdict(lambda: [0, 0.0, 0, 0])
    for stamp, bucket in buckets.items():
        day = days[stamp.date()]
        day[0] += sum(bucket.drop_warnings.values())
        day[1] += sum(bucket.drop_ms.values()) / 1000.0
        day[2] += sum(bucket.queue_warnings.values())
        day[3] += bucket.lines
    if days:
        print("", file=out)
        print("Per day:       warnings  lost s  queue-full", file=out)
        for day in sorted(days):
            warnings, lost, queue, lines = days[day]
            if lines or warnings:
                print("  %s %9d %7.1f %11d" % (day.isoformat(), warnings, lost, queue), file=out)

    # Same-minute drops on several tuners
    together = Counter()
    for minute, tuner_ms in report.minute_drops.items():
        together[len(tuner_ms)] += 1
    drop_minutes = sum(together.values())
    if drop_minutes:
        print("", file=out)
        print("Minutes with a drop warning: %d (in %d hours with SDRTrunk log lines)" % (
            drop_minutes, len(report.log_hours)), file=out)
        for count in sorted(together):
            print("  %d tuner%s in the same minute: %5d minutes (%3.0f%%)" % (
                count, "" if count == 1 else "s", together[count], 100.0 * together[count] / drop_minutes), file=out)

    # Hour of day profile (only for hourly buckets)
    if report.bucket_minutes >= 60 and buckets:
        profile = defaultdict(lambda: [0, 0.0, 0, 0])  # hour -> warnings, lost s, queue, hours seen
        for stamp, bucket in buckets.items():
            if bucket.lines == 0:
                continue
            entry = profile[stamp.hour]
            entry[0] += sum(bucket.drop_warnings.values())
            entry[1] += sum(bucket.drop_ms.values()) / 1000.0
            entry[2] += sum(bucket.queue_warnings.values())
            entry[3] += 1
        print("", file=out)
        print("By hour of day (average over the days with log lines in that hour):", file=out)
        print("  hour  days  warnings  lost s  queue-full", file=out)
        for hour in range(24):
            if hour in profile:
                warnings, lost, queue, seen = profile[hour]
                print("  %02d:00 %4d %9.1f %7.1f %11.1f" % (hour, seen, warnings / seen, lost / seen, queue / seen),
                      file=out)

    # Worst buckets
    ranked = sorted(((sum(b.drop_ms.values()), stamp) for stamp, b in buckets.items() if b.drop_ms), reverse=True)
    if ranked:
        print("", file=out)
        print("Worst %d by samples lost:" % min(top, len(ranked)), file=out)
        for lost, stamp in ranked[:top]:
            bucket = buckets[stamp]
            tog = bucket.together()
            print("  %s  %7.1f s lost, %4d warnings, %3d drop minutes (%d with 3+ tuners), %d queue-full" % (
                bucket_title(stamp, report.bucket_minutes), lost / 1000.0, sum(bucket.drop_warnings.values()),
                len(bucket.drop_minutes), sum(v for k, v in tog.items() if k >= 3),
                sum(bucket.queue_warnings.values())), file=out)

    # Queue-full by dispatcher
    if report.queue_names:
        groups = Counter()
        for name, count in report.queue_names.items():
            groups[queue_group(name)] += count
        print("", file=out)
        print("Queue-full warnings by dispatcher:", file=out)
        for group in QUEUE_GROUPS:
            if groups[group]:
                print("  %-8s %6d" % (group, groups[group]), file=out)
        names = [(count, name) for name, count in report.queue_names.items() if queue_group(name) != "channel"]
        for count, name in sorted(names, reverse=True)[:5]:
            print("    %6d  %s" % (count, name), file=out)
        queue_minutes = set(report.minute_queue)
        with_drops = sum(1 for minute in queue_minutes
                         if minute in report.minute_drops or minute - dt.timedelta(minutes=1) in report.minute_drops
                         or minute + dt.timedelta(minutes=1) in report.minute_drops)
        print("  Minutes with queue-full: %d; of these %d had a drop warning within a minute" % (
            len(queue_minutes), with_drops), file=out)


# Load metrics compared in drop and quiet minutes: (label, metric)
COMPARE_METRICS = (
    ("CPU % (whole CPU)", "cpu"),
    ("Processor queue length", "runq"),
    ("Free memory MB", "free_mb"),
    ("Committed GB", "commit_gb"),
    ("Pages read from disk /s", "pages_in_s"),
    ("Pages /s", "pages_s"),
    ("Page faults /s", "faults_s"),
    ("Disk busy %", "disk_pct"),
    ("java % of one core", "cpu_java"),
    ("java page faults /s", "faults_java"),
    ("python % of one core", "cpu_python"),
    ("ollama % of one core", "cpu_ollama"),
    ("Desktop Window Manager % of one core", "cpu_dwm"),
    ("Defender % of one core", "cpu_msmpeng"),
    ("Late typeperf samples", "late"),
)


def minute_load(report, minute, metric):
    """Load in the two minutes up to the warning's minute: a warning reports a loss up to about a minute earlier."""
    values = []
    for offset in (1, 0):
        values.extend(report.load_minutes.get(minute - dt.timedelta(minutes=offset), {}).get(metric, []))
    return mean(values)


def load_comparison(report):
    """Returns {metric: (quiet mean, 1-2 tuner mean, 3+ tuner mean, r with lost ms, minutes)} over the minutes that
    have typeperf samples, in hours with SDRTrunk log lines."""
    minutes = sorted(minute for minute in report.load_minutes if floor_time(minute, 60) in report.log_hours)
    result = {}
    for _, metric in COMPARE_METRICS:
        quiet, some, many, xs, ys = [], [], [], [], []
        for minute in minutes:
            value = minute_load(report, minute, metric)
            if value is None:
                continue
            tuner_ms = report.minute_drops.get(minute, {})
            lost = sum(tuner_ms.values())
            (many if len(tuner_ms) >= 3 else some if tuner_ms else quiet).append(value)
            xs.append(value)
            ys.append(float(lost))
        if xs:
            result[metric] = (mean(quiet), mean(some), mean(many), pearson(xs, ys), len(xs))
    return result


def print_load_comparison(report, out):
    comparison = load_comparison(report)
    if not comparison:
        print("", file=out)
        print("The typeperf samples do not overlap the SDRTrunk log lines in time; nothing to compare.", file=out)
        return
    minutes = max(entry[4] for entry in comparison.values())
    print("", file=out)
    print("Load in minutes without and with drop warnings (%d minutes with typeperf data while SDRTrunk was "
          "logging; load taken over the warning's minute and the minute before). r = correlation with the ms lost "
          "in that minute (-1..1; near 0 = no relation)." % minutes, file=out)
    print("  %-26s %9s %9s %9s %6s" % ("", "no drop", "1-2 tnr", "3+ tnr", "r"), file=out)
    for label, metric in COMPARE_METRICS:
        if metric not in comparison:
            continue
        quiet, some, many, r, _ = comparison[metric]
        print("  %-26s %9s %9s %9s %6s" % (label, fmt(quiet, "{:9.1f}").strip(), fmt(some, "{:9.1f}").strip(),
                                            fmt(many, "{:9.1f}").strip(), "-" if r is None else "%.2f" % r), file=out)


def write_csv(report, path):
    tuners = report.tuner_order()
    labels = [tuner_label(name) for name in tuners]
    load_keys = sorted(report.load_keys())
    header = ["start", "log_lines"]
    header += ["warnings_" + label for label in labels] + ["lost_ms_" + label for label in labels]
    header += ["warnings_total", "lost_ms_total", "max_report_ms", "drop_minutes", "minutes_1_tuner",
               "minutes_2_tuners", "minutes_3_tuners", "minutes_4plus_tuners"]
    header += ["queue_full_" + group for group in QUEUE_GROUPS]
    header += ["queue_dropped_" + group for group in QUEUE_GROUPS]
    header += ["unable_to_source", "retune_errors", "heap_peak_mb"]
    for key in load_keys:
        header += [key + "_mean", key + "_min", key + "_max"]

    handle = sys.stdout if path == "-" else open(path, "w", newline="", encoding="utf-8")
    try:
        writer = csv.writer(handle)
        writer.writerow(header)
        for stamp in sorted(report.buckets):
            bucket = report.buckets[stamp]
            if bucket.lines == 0 and not bucket.load:
                continue
            together = bucket.together()
            row = [stamp.strftime("%Y-%m-%d %H:%M"), bucket.lines]
            row += [bucket.drop_warnings.get(name, 0) for name in tuners]
            row += [bucket.drop_ms.get(name, 0) for name in tuners]
            row += [sum(bucket.drop_warnings.values()), sum(bucket.drop_ms.values()), bucket.max_ms,
                    len(bucket.drop_minutes), together.get(1, 0), together.get(2, 0), together.get(3, 0),
                    sum(v for k, v in together.items() if k >= 4)]
            row += [bucket.queue_warnings.get(group, 0) for group in QUEUE_GROUPS]
            row += [bucket.queue_elements.get(group, 0) for group in QUEUE_GROUPS]
            row += [bucket.unable, bucket.retune,
                    "" if bucket.heap_peak_mb is None else "%.0f" % bucket.heap_peak_mb]
            for key in load_keys:
                values = bucket.load.get(key)
                if values:
                    row += ["%.2f" % mean(values), "%.2f" % min(values), "%.2f" % max(values)]
                else:
                    row += ["", "", ""]
            writer.writerow(row)
    finally:
        if handle is not sys.stdout:
            handle.close()


# ---------------------------------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------------------------------

def parse_date(text):
    try:
        return dt.datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD: " + text)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Per-hour report of SDRTrunk sample drops and queue overflows, optionally next to CPU, memory "
                    "and paging recorded with typeperf. Reads files only.")
    parser.add_argument("logs", nargs="*",
                        help="SDRTrunk log files or folders (folders: every *sdrtrunk_app.log in them). Default: "
                             "SDRTrunk's log folder from its settings.")
    parser.add_argument("--load", action="append", default=[], metavar="CSV",
                        help="typeperf CSV file or folder of them (from record-load.bat). Can be given more than once.")
    parser.add_argument("--days", type=int, help="only the last N days (today counts as one)")
    parser.add_argument("--since", type=parse_date, help="first day, YYYY-MM-DD")
    parser.add_argument("--until", type=parse_date, help="last day, YYYY-MM-DD (included)")
    parser.add_argument("--minutes", type=int, default=60, metavar="N",
                        help="bucket size in minutes (default 60 = per hour; 1 = per minute)")
    parser.add_argument("--csv", metavar="FILE", help="also write the table as CSV ('-' = to the screen only)")
    parser.add_argument("--top", type=int, default=10, help="how many worst hours to list (default 10)")
    parser.add_argument("--day-first", action="store_true",
                        help="typeperf dates are day/month/year (default month/day/year, as on US Windows)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.minutes < 1 or args.minutes > 60 or (args.minutes < 60 and 60 % args.minutes):
        raise SystemExit("--minutes must divide 60 (1, 2, 5, 10, 15, 30 or 60)")

    since = args.since
    if args.days:
        today = dt.datetime.combine(dt.date.today(), dt.time())
        since = today - dt.timedelta(days=args.days - 1)
    until = args.until + dt.timedelta(days=1) if args.until else None

    log_paths = [path for path in expand_log_paths(args.logs or [default_log_dir()])
                 if not log_file_before(path, since)]
    load_paths = expand_load_paths(args.load) if args.load else []

    report = Report(bucket_minutes=args.minutes, since=since, until=until)
    for path in log_paths:
        with open(path, encoding="utf-8", errors="replace") as handle:
            report.add_log(parse_log_lines(handle))
    if load_paths:
        report.add_load(read_load(load_paths, args.day_first))

    if args.csv == "-":
        write_csv(report, "-")
        return 0
    print("Log files read: %d%s" % (len(log_paths), ", typeperf files: %d" % len(load_paths) if load_paths else ""))
    print_report(report, top=args.top)
    if args.csv:
        write_csv(report, args.csv)
        print("")
        print("CSV written: " + args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
