"""Tests for drop_report.py. All log lines, tuner names and load values are invented; files go to pytest's tmp_path."""

import csv
import datetime as dt
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import drop_report as dr  # noqa: E402

TUNER_A = "RTL-2832/R820T 00000042"
TUNER_B = "RTL-2832/E4000 87654321"
TUNER_C = "RTL-2832/R828D 00000007"

TAIL = ("  The USB bus or the computer isn't keeping up with the tuner's sample rate.  Dropped samples cause decoders "
        "to lose sync and cause choppy audio.")


def drop_line(stamp, tuner, ms, period=60, heap="512MB/1GB 50%"):
    samples = ms * 2400
    return ("%s [rtlsdr-rx] WARN  i.g.d.s.t.SampleDropMonitor - Tuner [%s] is dropping samples - approximately [%d] "
            "samples (%d ms, 0.50%% of the sample stream) were lost over the last %d seconds.%s  [%s]\n"
            % (stamp, tuner, samples, ms, period, TAIL, heap))


def queue_line(stamp, name, count=1, heap="600MB/1GB 58%"):
    return ("%s [sdrtrunk polyphase ifft processor thread 1] WARN  i.g.dsheirer.util.Dispatcher - Dispatcher [%s] "
            "queue is full, consumer is not keeping up - dropped [%d] elements  [%s]\n" % (stamp, name, count, heap))


def info_line(stamp, text="Something ordinary happened", heap="400MB/1GB 39%"):
    return "%s [main] INFO  i.g.d.gui.SDRTrunk - %s  [%s]\n" % (stamp, text, heap)


def unable_line(stamp):
    return ("%s [sdrtrunk scheduled thread 1] INFO  i.g.d.s.t.manager.TunerManager - Unable to source channel "
            "[460000000] from preferred tuner [%s] - searching for another tuner  [300MB/1GB 29%%]\n" % (stamp, TUNER_A))


def retune_line(stamp):
    return ("%s [sdrtrunk scheduled thread 2] ERROR i.g.d.s.t.m.PolyphaseChannelSourceManager - Error while updating "
            "tuner controller with new center frequency [461000000] - unable to allocate new tuner channel  "
            "[300MB/1GB 29%%]\n" % stamp)


def sample_log():
    """Two hours: 10:xx with three tuners together and queue overflows, 11:xx with one small drop."""
    return [
        info_line("20300105 100000.001"),
        drop_line("20300105 101005.100", TUNER_A, 400),
        drop_line("20300105 101012.200", TUNER_B, 1500, heap="1GB/2GB 60%"),
        drop_line("20300105 101040.300", TUNER_C, 300),
        "java.lang.IllegalStateException: invented stack trace line\n",
        "\tat io.github.dsheirer.Example.method(Example.java:1)\n",
        queue_line("20300105 101010.000", "sdrtrunk polyphase buffer processor", 3),
        queue_line("20300105 101011.000", "sdrtrunk channel [24/P25-1] MULTI FREQ"),
        queue_line("20300105 101012.000", "sdrtrunk polyphase ifft processor"),
        queue_line("20300105 101013.000", "some other dispatcher"),
        drop_line("20300105 102000.000", TUNER_A, 100),
        unable_line("20300105 102100.000"),
        unable_line("20300105 102101.000"),
        retune_line("20300105 102102.000"),
        drop_line("20300105 111500.000", TUNER_B, 50),
        info_line("20300105 115959.999"),
    ]


def build_report(lines, minutes=60, **kwargs):
    report = dr.Report(bucket_minutes=minutes, **kwargs)
    report.add_log(dr.parse_log_lines(lines))
    return report


# ---------------------------------------------------------------------------------------------------------------------

def test_tuner_label():
    assert dr.tuner_label("RTL-2832/R820T 00000011") == "R820T-11"
    assert dr.tuner_label("RTL-2832/E4000 48321897") == "E4000-48321897"
    assert dr.tuner_label("RTL-2832/R828D 00000000") == "R828D-0"
    assert dr.tuner_label("Airspy Mini") == "Airspy_Mini"


def test_queue_group():
    assert dr.queue_group("sdrtrunk polyphase buffer processor") == "buffer"
    assert dr.queue_group("sdrtrunk polyphase ifft processor") == "ifft"
    assert dr.queue_group("sdrtrunk channel [3/AM] 119100000") == "channel"
    assert dr.queue_group("something else") == "other"


def test_parse_drop_line():
    events = list(dr.parse_log_lines([drop_line("20300105 101005.100", TUNER_A, 400, period=15)]))
    assert [kind for _, kind, _ in events] == ["line", "drop"]
    stamp, _, data = events[1]
    assert stamp == dt.datetime(2030, 1, 5, 10, 10, 5, 100000)
    assert data["tuner"] == TUNER_A
    assert data["ms"] == 400
    assert data["period"] == 15
    assert data["samples"] == 400 * 2400
    assert events[0][2] == 512  # heap MB


def test_parse_drop_line_with_decimal_comma():
    line = drop_line("20300105 101005.100", TUNER_A, 7).replace("0.50%", "0,50%")
    data = [d for _, kind, d in dr.parse_log_lines([line]) if kind == "drop"][0]
    assert data["percent"] == 0.5


def test_parse_queue_full_name_with_brackets():
    events = list(dr.parse_log_lines([queue_line("20300105 101011.000", "sdrtrunk channel [24/P25-1] MULTI FREQ", 5)]))
    data = [d for _, kind, d in events if kind == "queue"][0]
    assert data == {"name": "sdrtrunk channel [24/P25-1] MULTI FREQ", "count": 5}


def test_parse_skips_untimed_lines_and_reads_heap_units():
    lines = ["\tat some.Class(Class.java:1)\n", "garbage\n", info_line("20300105 100000.001", heap="2GB/3GB 66%")]
    events = list(dr.parse_log_lines(lines))
    assert len(events) == 1
    assert events[0][2] == 2048


def test_report_hourly_aggregation():
    report = build_report(sample_log())
    ten = report.buckets[dt.datetime(2030, 1, 5, 10)]
    eleven = report.buckets[dt.datetime(2030, 1, 5, 11)]

    assert ten.drop_warnings == {TUNER_A: 2, TUNER_B: 1, TUNER_C: 1}
    assert sum(ten.drop_ms.values()) == 2300
    assert ten.max_ms == 1500
    # 10:10 has three tuners, 10:20 one
    assert ten.together() == {3: 1, 1: 1}
    assert len(ten.drop_minutes) == 2
    assert ten.queue_warnings == {"buffer": 1, "channel": 1, "ifft": 1, "other": 1}
    assert ten.queue_elements["buffer"] == 3
    assert ten.unable == 2
    assert ten.retune == 1
    assert ten.heap_peak_mb == 1024

    assert eleven.drop_warnings == {TUNER_B: 1}
    assert sum(eleven.drop_ms.values()) == 50
    assert eleven.lines == 2
    assert report.first == dt.datetime(2030, 1, 5, 10, 0, 0, 1000)


def test_report_minute_buckets():
    report = build_report(sample_log(), minutes=1)
    assert sum(report.buckets[dt.datetime(2030, 1, 5, 10, 10)].drop_ms.values()) == 2200
    assert sum(report.buckets[dt.datetime(2030, 1, 5, 10, 20)].drop_ms.values()) == 100


def test_date_range_filter():
    report = build_report(sample_log(), since=dt.datetime(2030, 1, 5, 11), until=dt.datetime(2030, 1, 6))
    assert list(report.buckets) == [dt.datetime(2030, 1, 5, 11)]


def test_log_file_before():
    since = dt.datetime(2030, 1, 5)
    assert dr.log_file_before("x/20300104_sdrtrunk_app.log", since)
    assert not dr.log_file_before("x/20300105_sdrtrunk_app.log", since)
    assert not dr.log_file_before("x/sdrtrunk_app.log", since)
    assert not dr.log_file_before("x/20300104_sdrtrunk_app.log", None)


def test_decode_java_prefs():
    assert dr.decode_java_prefs("/E:///S/D/R-/Stuff///S/D/R/Trunk") == "E:/SDR-Stuff/SDRTrunk"


def test_expand_log_paths_folder(tmp_path):
    (tmp_path / "20300104_sdrtrunk_app.log").write_text("")
    (tmp_path / "sdrtrunk_app.log").write_text("")
    (tmp_path / "signal_quality.csv").write_text("")
    names = [os.path.basename(path) for path in dr.expand_log_paths([str(tmp_path), str(tmp_path / "sdrtrunk_app.log")])]
    assert names == ["20300104_sdrtrunk_app.log", "sdrtrunk_app.log"]
    with pytest.raises(SystemExit):
        dr.expand_log_paths([str(tmp_path / "missing.log")])


# ---------------------------------------------------------------------------------------------------------------------
# typeperf

def typeperf_csv(rows, day_first=False):
    """Invented typeperf output: a computer name, two python instances, a blank first value."""
    header = ['"(PDH-CSV 4.0) (Eastern Standard Time)(300)"', '"\\\\TESTPC\\Processor(_Total)\\% Processor Time"',
              '"\\\\TESTPC\\Memory\\Available MBytes"', '"\\\\TESTPC\\Memory\\Pages Input/sec"',
              '"\\\\TESTPC\\Memory\\Committed Bytes"', '"\\\\TESTPC\\Process(java)\\% Processor Time"',
              '"\\\\TESTPC\\Process(python)\\% Processor Time"', '"\\\\TESTPC\\Process(python#1)\\% Processor Time"',
              '"\\\\TESTPC\\Process(java)\\Working Set"', '"\\\\TESTPC\\Process(_Total)\\% Processor Time"',
              '"\\\\TESTPC\\Network Interface(x)\\Bytes Total/sec"']
    lines = [",".join(header)]
    for stamp, cpu, free, pages_in, java, py1, py2 in rows:
        text = stamp.strftime("%d/%m/%Y %H:%M:%S.%f" if day_first else "%m/%d/%Y %H:%M:%S.%f")[:-3]
        values = [text, cpu, free, pages_in, str(8 * 2 ** 30), java, py1, py2, str(200 * 2 ** 20), "400", "5"]
        lines.append(",".join('"%s"' % value for value in values))
    return "\n".join(lines) + "\n"


def load_rows(start, count, step=10, busy=()):
    rows = []
    for index in range(count):
        stamp = start + dt.timedelta(seconds=step * index)
        hot = stamp.replace(second=0, microsecond=0) in busy
        rows.append((stamp, "95" if hot else "20", "300" if hot else "3000", "900" if hot else "5",
                     "80" if hot else "30", " " if index == 0 else "10", "5"))
    return rows


def test_counter_key():
    assert dr.counter_key("\\\\PC\\Memory\\Available MBytes") == ("free_mb", 1.0)
    assert dr.counter_key("\\\\PC\\Process(python#3)\\% Processor Time") == ("cpu_python", 1.0)
    assert dr.counter_key("\\\\PC\\Process(MsMpEng)\\% Processor Time") == ("cpu_msmpeng", 1.0)
    assert dr.counter_key("\\\\PC\\Process(dwm#1)\\% Processor Time") == ("cpu_dwm", 1.0)
    assert dr.counter_key("\\\\PC\\Process(_Total)\\% Processor Time") is None
    assert dr.counter_key("\\\\PC\\Network Interface(x)\\Bytes Total/sec") is None


def test_read_load_csv(tmp_path):
    start = dt.datetime(2030, 1, 5, 10, 9, 0)
    path = tmp_path / "load.csv"
    path.write_text(typeperf_csv(load_rows(start, 3)))
    samples = dr.read_load_csv(str(path))
    assert len(samples) == 3
    stamp, values = samples[0]
    assert stamp == start
    assert values["cpu"] == 20
    assert values["cpu_python"] == 5  # blank python value skipped, python#1 counted
    assert samples[1][1]["cpu_python"] == 15  # python + python#1
    assert values["commit_gb"] == pytest.approx(8.0)
    assert values["ws_mb_java"] == pytest.approx(200.0)
    assert "cpu__total" not in values


def test_read_load_day_first(tmp_path):
    start = dt.datetime(2030, 1, 5, 10, 9, 0)
    path = tmp_path / "load.csv"
    path.write_text(typeperf_csv(load_rows(start, 2), day_first=True))
    assert dr.read_load_csv(str(path), day_first=True)[0][0] == start


def test_late_samples(tmp_path):
    start = dt.datetime(2030, 1, 5, 10, 0, 0)
    rows = load_rows(start, 6)
    # the fifth sample comes 25 s after the fourth instead of 10 s
    rows[4] = (rows[3][0] + dt.timedelta(seconds=25),) + rows[4][1:]
    rows[5] = (rows[4][0] + dt.timedelta(seconds=10),) + rows[5][1:]
    path = tmp_path / "load.csv"
    path.write_text(typeperf_csv(rows))
    late = [values["late"] for _, values in dr.read_load([str(path)])]
    assert late == [0, 0, 0, 0, 1, 0]


def test_load_comparison_finds_busy_minutes(tmp_path):
    busy = {dt.datetime(2030, 1, 5, 10, 10), dt.datetime(2030, 1, 5, 10, 9)}
    path = tmp_path / "load.csv"
    path.write_text(typeperf_csv(load_rows(dt.datetime(2030, 1, 5, 10, 0), 6 * 40, busy=busy)))
    report = build_report(sample_log())
    report.add_load(dr.read_load([str(path)]))
    comparison = dr.load_comparison(report)
    quiet, some, many, r, minutes = comparison["cpu"]
    assert minutes >= 30
    assert many == pytest.approx(95)
    assert quiet < 30
    assert r > 0.5
    assert comparison["free_mb"][2] < comparison["free_mb"][0]

    ten = report.buckets[dt.datetime(2030, 1, 5, 10)]
    assert max(ten.load["cpu"]) == 95
    assert min(ten.load["free_mb"]) == 300


# ---------------------------------------------------------------------------------------------------------------------
# Command line

def write_logs(folder):
    folder.mkdir()
    lines = sample_log()
    (folder / "20300105_sdrtrunk_app.log").write_text("".join(lines), encoding="utf-8")
    (folder / "sdrtrunk_app.log").write_text(
        info_line("20300106 080000.000") + drop_line("20300106 081500.000", TUNER_C, 250), encoding="utf-8")
    (folder / "signal_quality.csv").write_text("not,a,log\n", encoding="utf-8")


def test_main_text_and_csv(tmp_path, capsys):
    logs = tmp_path / "logs"
    write_logs(logs)
    load = tmp_path / "load"
    load.mkdir()
    (load / "load_a.csv").write_text(typeperf_csv(load_rows(dt.datetime(2030, 1, 5, 10, 0), 60)))
    out_csv = tmp_path / "report.csv"

    assert dr.main([str(logs), "--load", str(load), "--csv", str(out_csv)]) == 0
    text = capsys.readouterr().out
    assert "Log files read: 2, typeperf files: 1" in text
    assert "2030-01-05 10:00" in text
    assert "2030-01-06 08:00" in text
    assert "R820T-42" in text and "E4000-87654321" in text and "R828D-7" in text
    assert "3 tuners in the same minute:" in text
    assert "Load in minutes without and with drop warnings" in text
    assert "Worst" in text

    with open(out_csv, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["start"] for row in rows] == ["2030-01-05 10:00", "2030-01-05 11:00", "2030-01-06 08:00"]
    assert rows[0]["lost_ms_total"] == "2300"
    assert rows[0]["warnings_R820T-42"] == "2"
    assert rows[0]["minutes_3_tuners"] == "1"
    assert rows[0]["queue_full_buffer"] == "1"
    assert rows[0]["queue_dropped_buffer"] == "3"
    assert rows[0]["unable_to_source"] == "2"
    assert float(rows[0]["cpu_mean"]) == pytest.approx(20)
    assert rows[2]["cpu_mean"] == ""


def test_main_since_until(tmp_path, capsys):
    logs = tmp_path / "logs"
    write_logs(logs)
    assert dr.main([str(logs), "--since", "2030-01-06", "--until", "2030-01-06"]) == 0
    text = capsys.readouterr().out
    assert "Log files read: 1" in text  # the 2030-01-05 file is skipped
    assert "2030-01-05" not in text.split("Summary")[0]
    assert "2030-01-06 08:00" in text


def test_main_csv_to_screen(tmp_path, capsys):
    logs = tmp_path / "logs"
    write_logs(logs)
    assert dr.main([str(logs), "--minutes", "15", "--csv", "-"]) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert rows[0]["start"] == "2030-01-05 10:00"
    assert rows[0]["lost_ms_total"] == "2200"  # 10:00-10:14
    assert rows[1]["start"] == "2030-01-05 10:15"
    assert rows[1]["lost_ms_total"] == "100"


def test_main_rejects_bad_bucket(tmp_path):
    logs = tmp_path / "logs"
    write_logs(logs)
    with pytest.raises(SystemExit):
        dr.main([str(logs), "--minutes", "7"])


def test_main_empty_range(tmp_path, capsys):
    logs = tmp_path / "logs"
    write_logs(logs)
    assert dr.main([str(logs), "--since", "2031-01-01"]) == 0
    assert "No SDRTrunk log lines found" in capsys.readouterr().out


def test_logs_are_only_read(tmp_path):
    logs = tmp_path / "logs"
    write_logs(logs)
    before = {name: (logs / name).read_bytes() for name in os.listdir(logs)}
    dr.main([str(logs)])
    assert {name: (logs / name).read_bytes() for name in os.listdir(logs)} == before
