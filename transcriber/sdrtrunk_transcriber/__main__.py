"""Entry point.

    python -m sdrtrunk_transcriber                      run the service (reads config.toml)
    python -m sdrtrunk_transcriber --test-file call.mp3 transcribe one file and exit
    python -m sdrtrunk_transcriber --share setup        set the friends' map password and show the link
    python -m sdrtrunk_transcriber --share stop         turn the friends' map link off
"""

import argparse
import errno
import logging
import logging.handlers
import os
import socket
import sys
import time
from pathlib import Path

# Make CUDA number GPUs the same way nvidia-smi does, so device_index matches `nvidia-smi -L`.
os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")

LOG_FILE = "transcriber.log"
# Exit codes: another copy already has the port (as the watchdog's own), and the web server didn't start
# (uvicorn's own code for that).
ALREADY_RUNNING_EXIT = 2
STARTUP_FAILURE_EXIT = 3
# What binding a port in use fails with (Windows: WSAEADDRINUSE).
PORT_TAKEN_ERRORS = {errno.EADDRINUSE, 10048}
# Connections that may wait for the web server while it starts (uvicorn's own default).
BACKLOG = 2048
# How long an idle connection stays open. SDRTrunk's uploader (Java's HttpClient) keeps an idle connection for 30 s
# and reuses it for the next call; with uvicorn's default of 5 s the server closed it first, and a call sent just
# as it closed was lost ("header parser received no bytes" in SDRTrunk's log, 30 to 70 a day). Longer than the
# client's 30 s, the client always closes first, so that can't happen.
KEEP_ALIVE_SECONDS = 75


def add_nvidia_dll_dirs():
    """On Windows, lets CTranslate2 find the cuBLAS/cuDNN DLLs installed by requirements-gpu.txt.

    The pip wheels put them in site-packages/nvidia/<library>/bin, which is not on the DLL search path.
    """
    if sys.platform != "win32":
        return
    import site
    roots = [Path(p) / "nvidia" for p in site.getsitepackages() + [site.getusersitepackages()]]
    for root in roots:
        for bin_dir in sorted(root.glob("*/bin")) if root.is_dir() else []:
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def main():
    parser = argparse.ArgumentParser(prog="sdrtrunk_transcriber")
    parser.add_argument("--config", type=Path, default=Path("config.toml"),
                        help="settings file (default: config.toml)")
    parser.add_argument("--test-file", type=Path,
                        help="transcribe one audio file with the configured backend, print it, and exit")
    parser.add_argument("--share", choices=["setup", "stop"],
                        help="set the password for the friends' map link, or turn that link off")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    add_nvidia_dll_dirs()

    from .config import load_config

    config_path = args.config if args.config.exists() else None
    if config_path is None:
        logging.warning("%s not found, using built-in defaults", args.config)
    config = load_config(config_path)

    if args.share:
        from . import share
        if args.share == "setup":
            sys.exit(share.setup(config.data_path, config.listen.public_url))
        sys.exit(share.stop(config.data_path))

    if args.test_file:
        sys.exit(test_file(config, args.test_file))

    log_to_file()

    # Before Whisper, the call log or any worker: a second copy (started by hand while the watchdog's copy
    # runs) would otherwise do the same work twice on the same call log, then fail to get the port.
    try:
        sockets = claim_port(config.server.host, config.server.port)
    except OSError as e:
        logging.error("Can't use port %d for the web server (%s). The transcriber did not start.",
                      config.server.port, e)
        sys.exit(STARTUP_FAILURE_EXIT)
    if sockets is None:
        logging.warning("The transcriber is already running (port %d). This window can be closed.",
                        config.server.port)
        sys.exit(ALREADY_RUNNING_EXIT)

    import uvicorn
    from .server import create_app

    app = create_app(config)
    if config.listen.enabled and config.listen.public_port:
        from .live import start_public
        start_public(app, config.data_path, config.listen.public_port)
    # No access log: a line per request (every call upload and every web page poll) that went to the window only.
    server = uvicorn.Server(uvicorn.Config(app, host=config.server.host, port=config.server.port,
                                           log_level="info", access_log=False,
                                           timeout_keep_alive=KEEP_ALIVE_SECONDS))
    try:
        server.run(sockets=sockets)
    except KeyboardInterrupt:
        pass
    if not server.started:
        sys.exit(STARTUP_FAILURE_EXIT)


def claim_port(host: str, port: int) -> list[socket.socket] | None:
    """Takes the web server's port, bound the way uvicorn binds it on its own (no SO_REUSEADDR on Windows,
    IPv6 sockets IPv6-only), and keeps it until uvicorn serves on these same sockets, so there is no moment
    in which another copy could take it. None when the port is already taken: another copy of the
    transcriber is running, or still starting (it holds the port from its first second).

    The sockets listen at once, so even a copy that hangs while starting shows in netstat as LISTENING under
    its own process id, and the watchdog's port-holder lookup can find and stop it. Connections meanwhile
    wait unanswered until uvicorn serves them, which the watchdog's check (with its timeout) reads as not
    answering, as before."""
    infos = socket.getaddrinfo(host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    sockets = []
    try:
        for family, kind, proto, _, address in dict.fromkeys(infos):
            sock = socket.socket(family, kind, proto)
            sockets.append(sock)
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6 and hasattr(socket, "IPPROTO_IPV6"):
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(address)
        for sock in sockets:
            sock.listen(BACKLOG)
    except OSError as e:
        for sock in sockets:
            sock.close()
        if e.errno in PORT_TAKEN_ERRORS or getattr(e, "winerror", None) in PORT_TAKEN_ERRORS:
            return None
        raise
    return sockets


def log_to_file():
    """Also writes the log to transcriber.log in the program folder (beside watchdog.log), so what
    happened is still there when it ran with no window. Kept to a few MB."""
    try:
        path = Path(__file__).resolve().parent.parent / LOG_FILE
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_600_000, backupCount=2, encoding="utf-8")
    except OSError as e:
        logging.warning("Can't write %s (%s); the log is only in this window", LOG_FILE, e)
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)


def test_file(config, path: Path) -> int:
    from . import audio
    from .backends import create_backend
    from .codes import CodeBook
    from .hints import share_out
    from .places import PlaceBook
    from .worker import PROMPT_LIMIT, load_vocabulary

    placebook = PlaceBook(config.places_path, config.places.prompt_chars, config.places.areas)
    codebook = CodeBook(config.codes_path, config.codes.time_window_minutes, placebook.street_at)
    backend = create_backend(config)
    samples = audio.decode(path)
    started = time.perf_counter()
    # The hint list shared out as the service does (worker.prompt_terms), with no talkgroup or call.
    terms = share_out(placebook.prompt_terms(), codebook.prompt_terms(),
                      vocabulary=load_vocabulary(config.vocabulary_path), limit=PROMPT_LIMIT).terms
    result = backend.transcribe(samples, ", ".join(terms))
    elapsed = time.perf_counter() - started
    text = codebook.normalize(placebook.normalize(result.text))
    print(f"{path.name}: {audio.duration_seconds(samples):.1f}s of audio in {elapsed:.2f}s "
          f"with {backend.name} ({backend.model}), confidence {result.confidence}")
    print(text or "(no speech found)")
    for label in codebook.annotate(text):
        print(f"  {label['code']}: {label['meaning']}")
    return 0


if __name__ == "__main__":
    main()
