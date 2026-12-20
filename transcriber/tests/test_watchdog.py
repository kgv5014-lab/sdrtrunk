"""The watchdog: what it starts, when it restarts a program, and when it gives up for a while."""

from sdrtrunk_transcriber import watchdog
from sdrtrunk_transcriber.config import Config

BAT = r"E:\SDR\image\bin\sdr-trunk.bat"
JAVA = r"E:\SDR\image\bin\java.exe"


class FakeSystem:
    def __init__(self):
        self.time = 1_000_000.0
        self.up = {"ollama": True, "transcriber": True}
        self.sdrtrunk = [(500, True, JAVA)]
        self.launched = []
        self.killed = []
        self.port = set()
        self.next_pid = 100
        self.envs = []
        self.edit = False
        self.update = False
        self.restart = False
        self.stop = False
        self.status = None
        self.killed_names = []
        self.heartbeat_ago = None

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += seconds

    def modified_ago(self, path):
        return self.heartbeat_ago

    def answers(self, url, timeout=20):
        return self.up["ollama" if "11434" in url else "transcriber"]

    def launch(self, bat, cwd, extra_env=None):
        name = bat.replace("\\", "/").rsplit("/", 1)[-1]
        self.launched.append(name)
        self.envs.append(extra_env)
        self.next_pid += 1
        if name == "start-transcriber.bat":
            self.up["transcriber"] = True
        elif name == "start-ollama.bat":
            self.up["ollama"] = True
        else:
            self.sdrtrunk = [(self.next_pid + 1000, True, JAVA)]
        return self.next_pid

    def kill_tree(self, pid):
        self.killed.append(pid)

    def port_pids(self, port):
        return set(self.port)

    def port_listening(self, port):
        self.port_asked = getattr(self, "port_asked", 0) + 1
        if not getattr(self, "netstat_works", True):
            return None
        return bool(self.port)

    def sdrtrunk_processes(self):
        return list(self.sdrtrunk)

    def exists(self, path):
        return path == BAT or path in getattr(self, "files", ())

    def listdir(self, path):
        return getattr(self, "dirs", {}).get(path, [])

    def editing(self):
        return self.edit

    def updating(self):
        return self.update

    def take_restart_request(self):
        asked, self.restart = self.restart, False
        return asked

    def take_stop_request(self):
        asked, self.stop = self.stop, False
        return asked

    def kill_name(self, image):
        self.killed_names.append(image)

    def ollama_app_allowed(self):
        return getattr(self, "app_allowed", False)

    def running(self, image):
        return image in getattr(self, "processes", ())

    def get_json(self, url, timeout=10):
        return {"models": getattr(self, "loaded", [])}

    def post_json(self, url, body, timeout=30):
        self.posted = getattr(self, "posted", []) + [(url, body)]

    def clear_status(self):
        self.status = None

    def write_status(self, status):
        self.status = status


def make(sdrtrunk_bat="", summaries=True, background=False):
    config = Config()
    config.summaries.enabled = summaries
    config.watchdog.sdrtrunk = sdrtrunk_bat
    system = FakeSystem()
    alerts = []
    dog = watchdog.Watchdog(config, system, notify=lambda title, message: alerts.append((title, message)),
                            background=background)
    return dog, system, alerts


def run_checks(dog, system, n):
    for _ in range(n):
        system.sleep(dog.settings.check_s)
        dog.tick()


def test_running_programs_are_left_alone_and_sdrtrunk_path_is_learned():
    dog, system, alerts = make()
    dog.start_all()
    assert system.launched == []
    run_checks(dog, system, 10)
    assert dog.programs[-1].bat == BAT
    assert system.launched == [] and alerts == []


def test_starts_what_is_not_running_in_order():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.up = {"ollama": False, "transcriber": False}
    system.sdrtrunk = []
    dog.start_all()
    assert system.launched == ["start-ollama.bat", "start-transcriber.bat", "sdr-trunk.bat"]


def test_no_ollama_when_summaries_are_off():
    dog, system, _ = make(summaries=False)
    assert [p.name for p in dog.programs] == ["Transcriber", "SDRTrunk"]


def test_crashed_transcriber_is_restarted_after_enough_failed_checks():
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    system.up["transcriber"] = False
    system.port = {4242}   # the frozen old copy still holds port 3000
    run_checks(dog, system, dog.settings.fail_checks - 1)
    assert system.launched == []
    run_checks(dog, system, 1)
    assert system.launched == ["start-transcriber.bat"]
    assert 4242 in system.killed
    assert alerts[0][0] == "Transcriber restarted"
    assert "stopped answering" in alerts[0][1]


def test_slow_transcriber_still_finishing_calls_is_not_restarted():
    # Low memory or a pile of waiting calls: no answers, but a call was finished a minute ago.
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    system.up["transcriber"] = False
    system.heartbeat_ago = 60
    system.port = {4242}   # the slow copy still holds its port
    run_checks(dog, system, dog.settings.fail_checks * 3)
    assert system.launched == [] and alerts == []
    assert states(system)["Transcriber"] == "unknown"
    # Nothing finished for a long while: it's stuck after all.
    system.heartbeat_ago = watchdog.TRANSCRIBER_BUSY_S + 1
    run_checks(dog, system, dog.settings.fail_checks)
    assert system.launched == ["start-transcriber.bat"]
    assert 4242 in system.killed


def test_stopped_transcriber_with_a_fresh_heartbeat_is_started_at_once():
    # Stop all just after a call, then Start: the heartbeat is seconds old, but nothing holds the port.
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.up["transcriber"] = False
    system.heartbeat_ago = 20
    dog.start_all()
    assert system.launched == ["start-transcriber.bat"]
    assert states(system)["Transcriber"] == "starting"


def test_slow_transcriber_holding_its_port_is_not_started_twice():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.up["transcriber"] = False
    system.heartbeat_ago = 20
    system.port = {4242}
    dog.start_all()
    assert system.launched == [] and system.killed == []


def test_transcriber_that_stops_just_after_a_call_is_restarted_like_any_stopped_program():
    # A crash or a closed window right after a call: the heartbeat is fresh, but nothing listens on its port.
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    system.up["transcriber"] = False
    system.heartbeat_ago = 30
    run_checks(dog, system, dog.settings.fail_checks - 1)
    assert system.launched == []
    assert states(system)["Transcriber"] == "down"
    run_checks(dog, system, 1)
    assert system.launched == ["start-transcriber.bat"]
    assert alerts[0][0] == "Transcriber restarted"


def test_transcriber_is_taken_as_busy_when_netstat_cannot_be_asked():
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    system.up["transcriber"] = False
    system.heartbeat_ago = 30
    system.netstat_works = False
    run_checks(dog, system, dog.settings.fail_checks * 3)
    assert system.launched == [] and alerts == []


def test_port_is_only_looked_at_with_a_fresh_heartbeat():
    # The netstat look costs a little, so a normal check (it answers) and a stale or missing heartbeat skip it.
    dog, system, _ = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    run_checks(dog, system, 3)
    assert getattr(system, "port_asked", 0) == 0
    system.up["transcriber"] = False
    for ago in (None, watchdog.TRANSCRIBER_BUSY_S + 1):
        system.heartbeat_ago = ago
        run_checks(dog, system, 1)
        assert states(system)["Transcriber"] == "down"
    assert getattr(system, "port_asked", 0) == 0


def test_transcriber_is_checked_without_the_database():
    dog, _, _ = make()
    transcriber = next(p for p in dog.programs if p.name == "Transcriber")
    assert transcriber.url.endswith("/api/alive")
    assert transcriber.heartbeat.name == watchdog.HEARTBEAT_FILE


def test_a_single_slow_answer_does_not_restart():
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    for _ in range(5):
        system.up["transcriber"] = False
        run_checks(dog, system, dog.settings.fail_checks - 1)
        system.up["transcriber"] = True
        run_checks(dog, system, 1)
    assert system.launched == [] and alerts == []


def test_frozen_sdrtrunk_is_killed_and_restarted():
    dog, system, alerts = make()
    dog.start_all()
    system.time += dog.settings.startup_s
    run_checks(dog, system, 1)       # learns where sdr-trunk.bat is
    system.sdrtrunk = [(500, False, JAVA)]
    run_checks(dog, system, dog.settings.fail_checks)
    assert 500 in system.killed
    assert system.launched == ["sdr-trunk.bat"]
    assert alerts == [("SDRTrunk restarted", alerts[0][1])] and "froze" in alerts[0][1]


def test_restarted_program_gets_time_to_start_before_checks():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    system.time += dog.settings.startup_s
    system.sdrtrunk = []
    run_checks(dog, system, dog.settings.fail_checks)
    assert system.launched == ["sdr-trunk.bat"]
    system.sdrtrunk = []     # still starting up
    run_checks(dog, system, dog.settings.startup_s // dog.settings.check_s - 1)
    assert system.launched == ["sdr-trunk.bat"]


def test_sdrtrunk_is_not_started_without_knowing_where_it_is():
    dog, system, alerts = make()
    system.sdrtrunk = []
    dog.start_all()
    run_checks(dog, system, 20)
    assert system.launched == [] and alerts == []


def test_gives_up_for_an_hour_after_too_many_restarts():
    dog, system, alerts = make()
    dog.start_all()
    limit = dog.settings.max_restarts_per_hour
    for _ in range(limit + 1):
        system.time += dog.settings.startup_s
        system.up["ollama"] = False
        run_checks(dog, system, dog.settings.fail_checks)
        system.up["ollama"] = False
    assert system.launched.count("start-ollama.bat") == limit
    assert alerts[-1][0] == "Ollama keeps failing"
    run_checks(dog, system, 30)
    assert system.launched.count("start-ollama.bat") == limit
    system.time += watchdog.PAUSE_S
    run_checks(dog, system, dog.settings.fail_checks)
    assert system.launched.count("start-ollama.bat") == limit + 1


def test_unknown_sdrtrunk_state_is_not_a_failure():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    system.time += dog.settings.startup_s
    system.sdrtrunk_processes = lambda: None
    run_checks(dog, system, 20)
    assert system.launched == []


def test_listening_pids():
    netstat = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1100
  TCP    127.0.0.1:3000         0.0.0.0:0              LISTENING       8812
  TCP    127.0.0.1:3000         127.0.0.1:51000        ESTABLISHED     8812
  TCP    127.0.0.1:51000        127.0.0.1:3000         ESTABLISHED     9900
  TCP    0.0.0.0:30000          0.0.0.0:0              LISTENING       7777
  TCP    [::]:3000              [::]:0                 LISTENING       8813
"""
    assert watchdog.listening_pids(netstat, 3000) == {8812, 8813}


def test_port_held_by_process_zero_finds_the_transcriber(monkeypatch):
    netstat = """
  Proto  Local Address          Foreign Address        State           PID
  TCP    127.0.0.1:3000         0.0.0.0:0              LISTENING       0
  TCP    127.0.0.1:3000         127.0.0.1:51000        ESTABLISHED     0
"""
    assert watchdog.listening_pids(netstat, 3000) == set()
    assert watchdog.port_listened(netstat, 3000) and not watchdog.port_listened(netstat, 3001)

    class Done:
        def __init__(self, stdout):
            self.stdout, self.returncode = stdout, 0

    def run(args, **_kwargs):
        if args[0] == "netstat":
            return Done(netstat)
        assert "sdrtrunk_transcriber" in args[-1]
        return Done("4120\r\n4188\r\n")

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    system = watchdog.System()
    assert system.port_pids(3000) == {4120, 4188}
    assert system.port_pids(3001) == set()  # nothing listening there: nobody to stop
    assert system.port_listening(3000) is True  # process 0 counts: something listens there
    assert system.port_listening(3001) is False


def test_port_listening_is_none_when_netstat_cannot_be_asked(monkeypatch):
    def run(args, **_kwargs):
        raise OSError("no netstat")

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    assert watchdog.System().port_listening(3000) is None


def test_transcriber_query_skips_the_other_parts():
    import re
    pattern = re.search(r"-match '(.+?)'", watchdog.TRANSCRIBER_QUERY).group(1).replace("\\\\", "\\")
    assert re.search(pattern, r".venv\Scripts\python.exe -m sdrtrunk_transcriber --config config.toml")
    assert not re.search(pattern, r"pythonw.exe -m sdrtrunk_transcriber.watchdog --config config.toml")
    assert not re.search(pattern, r"pythonw.exe -m sdrtrunk_transcriber.control start transcriber")


def test_parse_sdrtrunk():
    text = "12345|True|E:\\SDR\\bin\\java.exe\r\n678|False|E:\\SDR\\bin\\java.exe\r\n\r\n"
    assert watchdog.parse_sdrtrunk(text) == [(12345, True, JAVA.replace("image\\", "")),
                                             (678, False, JAVA.replace("image\\", ""))]


def test_background_mode_starts_sdrtrunk_with_no_window():
    dog, system, _ = make(sdrtrunk_bat=BAT, background=True)
    system.sdrtrunk = []
    dog.start_all()
    assert system.launched[-1] == "sdr-trunk.bat"
    assert "-Djava.awt.headless=true" in system.envs[-1]["JAVA_OPTS"]


def test_normal_mode_starts_sdrtrunk_with_its_window():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.sdrtrunk = []
    dog.start_all()
    assert system.launched[-1] == "sdr-trunk.bat" and system.envs[-1] is None


def test_edit_mode_leaves_sdrtrunk_alone_then_starts_it_right_away():
    dog, system, alerts = make(sdrtrunk_bat=BAT, background=True)
    dog.start_all()
    run_checks(dog, system, 7)
    system.edit = True
    system.sdrtrunk = []          # edit-mode.bat stopped the no-window copy
    run_checks(dog, system, 20)
    assert system.launched == [] and alerts == []
    system.edit = False           # the window was closed
    run_checks(dog, system, 1)
    assert system.launched == ["sdr-trunk.bat"] and alerts == []
    assert "-Djava.awt.headless=true" in system.envs[-1]["JAVA_OPTS"]


def states(system):
    return {p["name"]: p["state"] for p in system.status["programs"]}


def test_status_for_the_tray_icon():
    dog, system, _ = make(sdrtrunk_bat=BAT, background=True)
    dog.start_all()
    assert set(states(system).values()) == {"starting"}
    assert system.status["background"] and system.status["port"] == 3000 and system.status["sdrtrunk_bat"] == BAT
    run_checks(dog, system, 7)
    assert states(system) == {"Ollama": "ok", "Transcriber": "ok", "SDRTrunk": "ok"}
    system.up["transcriber"] = False
    run_checks(dog, system, 1)
    assert states(system)["Transcriber"] == "down"


def test_nothing_is_restarted_while_updating():
    dog, system, alerts = make(sdrtrunk_bat=BAT, background=True)
    dog.start_all()
    run_checks(dog, system, 7)
    system.update = True
    system.up["transcriber"] = False
    system.sdrtrunk = []
    run_checks(dog, system, 20)
    assert system.launched == [] and alerts == []
    assert set(states(system).values()) == {"updating"}
    system.update = False
    run_checks(dog, system, 4)
    assert "start-transcriber.bat" in system.launched and "sdr-trunk.bat" in system.launched


def test_restart_everything_from_the_tray_sends_no_alerts():
    dog, system, alerts = make(sdrtrunk_bat=BAT, background=True)
    dog.start_all()
    run_checks(dog, system, 7)
    system.restart = True
    run_checks(dog, system, 1)
    assert system.launched == ["start-ollama.bat", "start-transcriber.bat", "sdr-trunk.bat"]
    assert 500 in system.killed and alerts == []


def test_new_version_folder_is_found_when_the_saved_path_is_gone():
    old = r"E:\B\sdrtrunk\build\image\sdr-trunk-windows-x86_64-v0.6.2-beta-1\bin\sdr-trunk.bat"
    new = r"E:\B\sdrtrunk\build\image\sdr-trunk-windows-x86_64-v1.0.0-beta-1\bin\sdr-trunk.bat"
    dog, system, _ = make(sdrtrunk_bat=old)
    system.dirs = {r"E:\B\sdrtrunk\build\image": ["sdr-trunk-windows-x86_64-v1.0.0-beta-1"]}
    system.files = {new}
    system.sdrtrunk = []
    dog.start_all()
    sdrtrunk = dog.programs[-1]
    assert sdrtrunk.bat == new
    assert system.launched[-1] == "sdr-trunk.bat"


def test_stop_all_from_the_tray_stops_everything_and_the_watchdog():
    dog, system, alerts = make(sdrtrunk_bat=BAT, background=True)
    dog.start_all()
    run_checks(dog, system, 7)
    system.port = {777}
    system.stop = True
    run_checks(dog, system, 1)
    assert dog.stopped and system.status is None
    assert 500 in system.killed and 777 in system.killed
    assert system.killed_names == list(watchdog.OLLAMA_IMAGES)
    # Nothing is started again afterwards, and no alerts.
    system.up = {"ollama": False, "transcriber": False}
    system.sdrtrunk = []
    assert system.launched == [] and alerts == []


def test_run_returns_after_stop_all():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.stop = True
    dog.run()  # would loop forever without the stop
    assert dog.stopped


def test_stop_all_leaves_ollama_alone_when_summaries_are_off():
    dog, system, _ = make(sdrtrunk_bat=BAT, summaries=False)
    dog.start_all()
    system.stop = True
    dog.tick()
    assert system.killed_names == []


def test_two_sdrtrunk_copies_are_closed_and_one_started_again():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    assert system.launched == []
    # A second copy turns up (started by hand, or by another watchdog): each would get "access denied".
    system.sdrtrunk = [(500, True, JAVA), (501, True, JAVA)]
    system.sleep(dog.settings.startup_s)
    run_checks(dog, system, 1)
    assert set(system.killed) == {500, 501}
    assert system.launched == ["sdr-trunk.bat"]
    assert len(system.sdrtrunk) == 1


def test_two_copies_at_start_are_replaced_by_one():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    system.sdrtrunk = [(500, True, JAVA), (501, True, JAVA)]
    dog.start_all()
    assert set(system.killed) == {500, 501}
    assert system.launched == ["sdr-trunk.bat"]


class LockSystem:
    def __init__(self, free_after=None, status=None):
        self.time = 0.0
        self.free_after = free_after  # seconds until the other watchdog lets go; None = never
        self.status = status
        self.asked_stop = False

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += seconds

    def take_lock(self):
        return self.free_after is not None and self.time >= self.free_after

    def read_status(self):
        return self.status

    def ask_stop(self):
        self.asked_stop = True


def test_first_watchdog_takes_the_lock():
    system = LockSystem(free_after=0)
    assert watchdog.claim(system, background=False)
    assert not system.asked_stop


def test_boot_watchdog_gives_way_to_a_running_one():
    system = LockSystem(status={"time": 0, "background": False})
    assert not watchdog.claim(system, background=True)
    assert not system.asked_stop


def test_second_windowed_watchdog_does_not_start_a_second_copy():
    system = LockSystem(status={"time": 0, "background": False})
    assert not watchdog.claim(system, background=False)
    assert not system.asked_stop


def test_windowed_watchdog_takes_over_from_a_hidden_one():
    system = LockSystem(free_after=20, status={"time": 0, "background": True})
    assert watchdog.claim(system, background=False)
    assert system.asked_stop


def test_windowed_watchdog_gives_up_if_the_hidden_one_never_stops():
    system = LockSystem(free_after=None, status={"time": 0, "background": True})
    assert not watchdog.claim(system, background=False)
    assert system.asked_stop


def test_real_lock_keeps_a_second_watchdog_out(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOCK_FILE", tmp_path / "watchdog.lock")
    first, second = watchdog.System(), watchdog.System()
    assert first.take_lock()
    assert not second.take_lock()
    first._lock.close()
    assert second.take_lock()


def test_ollama_tray_app_is_closed_whenever_it_comes_back():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    run_checks(dog, system, 7)
    assert system.killed_names == []
    system.processes = {"ollama app.exe"}
    run_checks(dog, system, 1)
    assert system.killed_names == ["ollama app.exe"]


def test_ollama_tray_app_is_left_alone_when_unticked_in_the_tray():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    system.app_allowed = True
    system.processes = {"ollama app.exe"}
    run_checks(dog, system, 8)
    assert system.killed_names == []


def test_model_partly_on_the_cpu_is_unloaded_once_in_a_while():
    dog, system, _ = make(sdrtrunk_bat=BAT)
    dog.start_all()
    run_checks(dog, system, 7)
    system.loaded = [{"name": "qwen-re:latest", "size": 6_400_000_000, "size_vram": 6_400_000_000}]
    run_checks(dog, system, 2)
    assert not getattr(system, "posted", [])
    system.loaded = [{"name": "qwen-re:latest", "size": 6_400_000_000, "size_vram": 5_300_000_000}]
    run_checks(dog, system, 3)
    assert system.posted == [("http://127.0.0.1:11434/api/generate", {"model": "qwen-re:latest", "keep_alive": 0})]
    system.time += watchdog.OLLAMA_RELOAD_S
    run_checks(dog, system, 1)
    assert len(system.posted) == 2


class QuickSystem(watchdog.System):
    """The real System with Windows and PowerShell stood in for: counts the PowerShell queries."""

    def __init__(self, java, answer, responding=None):
        super().__init__()
        self.java = java              # what the quick Windows list says: {pid: start time}, or None
        self.answer = answer          # what PowerShell would say
        self.windows = responding or {}
        self.queries = 0

    def java_processes(self):
        return None if self.java is None else dict(self.java)

    def responding(self, pid):
        return self.windows.get(pid, True)

    def query_sdrtrunk(self):
        self.queries += 1
        return None if self.answer is None else list(self.answer)


def test_sdrtrunk_check_asks_powershell_only_when_the_java_programs_change():
    system = QuickSystem({500: 1, 777: 2}, [(500, True, JAVA)])
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.queries == 1  # first look: only PowerShell can tell which java is SDRTrunk
    for _ in range(5):
        assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.queries == 1  # same java programs: PowerShell isn't asked again

    system.windows[500] = False  # SDRTrunk's window stops responding: seen without PowerShell
    assert system.sdrtrunk_processes() == [(500, False, JAVA)]
    assert system.queries == 1
    system.windows[500] = True

    system.java[901] = 3  # a second SDRTrunk (or any java program) starts: PowerShell is asked
    system.answer = [(500, True, JAVA), (901, True, JAVA)]
    assert len(system.sdrtrunk_processes()) == 2
    assert system.queries == 2

    del system.java[500], system.java[901]  # SDRTrunk closed, the other java program still runs
    system.answer = []
    assert system.sdrtrunk_processes() == []
    assert system.sdrtrunk_processes() == []
    assert system.queries == 3


def test_a_new_program_with_an_old_pid_is_looked_at_again():
    system = QuickSystem({500: 1}, [(500, True, JAVA)])
    system.sdrtrunk_processes()
    system.java = {500: 99}  # SDRTrunk ended and another java program got the same pid
    system.answer = []
    assert system.sdrtrunk_processes() == []
    assert system.queries == 2


def test_no_java_running_means_no_sdrtrunk_without_asking_powershell():
    system = QuickSystem({}, [(500, True, JAVA)])
    assert system.sdrtrunk_processes() == []
    assert system.queries == 0
    system.java = {500: 1}  # SDRTrunk started again
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.queries == 1


def test_powershell_is_asked_every_time_when_the_quick_way_does_not_work():
    system = QuickSystem(None, [(500, True, JAVA)])  # e.g. not Windows, or the calls didn't load
    for n in range(1, 4):
        assert system.sdrtrunk_processes() == [(500, True, JAVA)]
        assert system.queries == n


def test_powershell_failure_is_unknown_and_not_remembered():
    system = QuickSystem({500: 1}, None)
    assert system.sdrtrunk_processes() is None  # "unknown": not a failed check
    system.answer = [(500, True, JAVA)]
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.queries == 2


def test_quick_check_falls_back_when_a_window_cannot_be_asked():
    system = QuickSystem({500: 1}, [(500, True, JAVA)])
    system.sdrtrunk_processes()
    system.windows[500] = None
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.queries == 2


def test_powershell_query_runs_the_sdrtrunk_query(monkeypatch):
    calls = []

    class Done:
        returncode, stdout = 0, f"500|True|{JAVA}\r\n"

    def run(args, **_kwargs):
        calls.append(args)
        return Done()

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    system = watchdog.System()
    monkeypatch.setattr(system, "java_processes", lambda: {500: 1})
    monkeypatch.setattr(system, "responding", lambda pid: True)
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert system.sdrtrunk_processes() == [(500, True, JAVA)]
    assert len(calls) == 1 and calls[0][0] == "powershell" and calls[0][-1] == watchdog.SDRTRUNK_QUERY


def test_sdrtrunk_states_through_the_quick_check():
    system = QuickSystem({500: 1}, [(500, True, JAVA)])
    program = watchdog.SDRTrunk(system, BAT)
    assert program.check() == "ok"
    system.windows[500] = False
    assert program.check() == "frozen"
    system.java[600] = 2
    system.answer = [(500, True, JAVA), (600, True, JAVA)]
    assert program.check() == "doubled"
    assert program.java_pids == [500, 600]
    assert system.queries == 2


def test_windows_process_list_and_window_check_on_this_pc():
    """Reads only: lists this PC's python programs and asks about this test's own process."""
    import os
    import pytest
    if os.name != "nt":
        pytest.skip("Windows only")
    found = watchdog.win32_processes(("python.exe", "pythonw.exe"))
    assert found is not None and os.getpid() in found and found[os.getpid()]
    assert watchdog.win32_responding(os.getpid()) is True  # no window of its own: responding
    assert isinstance(watchdog.win32_processes(("no-such-program.exe",)), dict)


def test_port_listening_is_none_when_netstat_output_cannot_be_decoded(monkeypatch):
    """T18 review N1: undecodable netstat output must not stop the watchdog; it counts as 'couldn't ask'."""
    def bad_run(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    monkeypatch.setattr(watchdog.subprocess, "run", bad_run)
    assert watchdog.System().port_listening(3000) is None


LIVE_SDRTRUNK = ('"E:\\SDR\\sdrtrunk\\build\\image\\sdr-trunk-windows-x86_64-v1.1.0-plus\\bin\\../bin/java.exe"  '
                 '"--add-exports=javafx.base/com.sun.javafx.event=ALL-UNNAMED" --add-modules=jdk.incubator.vector '
                 '-classpath "E:\\SDR\\sdrtrunk\\build\\image\\sdr-trunk-windows-x86_64-v1.1.0-plus\\bin\\../lib/*" '
                 'io.github.dsheirer.gui.SDRTrunk ')
IMAGE_JAVA = "E:\\SDR\\sdrtrunk\\build\\image\\sdr-trunk-windows-x86_64-v1.1.0-plus\\bin\\java.exe"
JDK_JAVA = "C:\\Program Files\\BellSoft\\LibericaJDK-27-Full\\bin\\java.exe"


def test_sdrtrunk_itself_is_recognised():
    assert watchdog.is_sdrtrunk(LIVE_SDRTRUNK, IMAGE_JAVA)
    # Started some other way, e.g. upstream's launcher with the system java: the main class tells.
    assert watchdog.is_sdrtrunk('javaw -cp "C:\\sdrtrunk\\lib\\*" io.github.dsheirer.gui.SDRTrunk', JDK_JAVA)
    # Command line unreadable (another user's or an elevated process): the image's java.exe still tells.
    assert watchdog.is_sdrtrunk(None, IMAGE_JAVA)
    assert watchdog.is_sdrtrunk("", IMAGE_JAVA)


def test_short_tools_run_with_an_image_java_are_not_sdrtrunk():
    """T26 review: a newly built image's java.exe running "java -version" is not a second SDRTrunk."""
    assert not watchdog.is_sdrtrunk('"' + IMAGE_JAVA + '" -version', IMAGE_JAVA)
    assert not watchdog.is_sdrtrunk("E:\\sdr-trunk-jdk\\bin\\java.exe --list-modules", "E:\\sdr-trunk-jdk\\bin\\java.exe")


def test_java_programs_that_only_mention_sdrtrunk_are_not_copies_of_it():
    """2026-12-19: Gradle test runs and probe programs were taken for SDRTrunk copies, and the watchdog
    closed the live SDRTrunk three times."""
    gradle_tests = ('"' + JDK_JAVA + '" -Djava.util.prefs.PreferencesFactory=io.github.dsheirer.settings.'
                    'MemoryPreferencesFactory -Dorg.gradle.internal.worker.tmpdir=C:\\tmp\\work -cp '
                    'C:\\gradle\\worker.jar worker.org.gradle.process.internal.worker.GradleWorkerMain '
                    "'Gradle Test Executor 1'")
    gradle_wrapper = ('"' + JDK_JAVA + '" "-Xmx64m" "-Dorg.gradle.appname=gradlew" -jar '
                      '"E:\\wt\\gradle\\wrapper\\gradle-wrapper.jar" test --tests io.github.dsheirer.gui.SDRTrunk')
    probe = ('"' + JDK_JAVA + '" -Djava.util.prefs.PreferencesFactory=io.github.dsheirer.settings.'
             'MemoryPreferencesFactory -cp E:\\wt\\build\\classes io.github.dsheirer.audio.Probe')
    worktree_path = '"' + JDK_JAVA + '" -cp E:\\wt\\sdr-trunk-test\\classes some.other.Main'
    other_class = '"' + JDK_JAVA + '" -cp x io.github.dsheirer.gui.SDRTrunkLauncherTest'
    for line in (gradle_tests, gradle_wrapper, probe, worktree_path, other_class):
        assert not watchdog.is_sdrtrunk(line, JDK_JAVA), line
    # Even the image's own java.exe, when a Gradle run uses it.
    assert not watchdog.is_sdrtrunk(gradle_tests, IMAGE_JAVA)


def test_the_powershell_query_uses_the_same_patterns():
    for pattern in (watchdog.SDRTRUNK_MAIN_CLASS, watchdog.SDRTRUNK_IMAGE_JAVA, watchdog.NOT_SDRTRUNK):
        assert "'" + pattern + "'" in watchdog.SDRTRUNK_QUERY
    assert "dsheirer*" not in watchdog.SDRTRUNK_QUERY and "*sdr-trunk*" not in watchdog.SDRTRUNK_QUERY
