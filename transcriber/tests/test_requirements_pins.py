"""The Whisper libraries are pinned to the exact versions that work on the GTX 10-series cards (E2 A22)."""

import re
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PINNED = ("faster-whisper", "ctranslate2", "nvidia-cublas-cu12", "nvidia-cudnn-cu12")


def pins() -> dict[str, str]:
    found = {}
    for name in ("requirements.txt", "requirements-gpu.txt"):
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*==\s*([^\s#;]+)", line.split("#")[0].strip())
            if match:
                found[match.group(1).lower()] = match.group(2)
    return found


def test_whisper_libraries_are_pinned_exactly():
    assert set(PINNED) <= set(pins())


@pytest.mark.parametrize("package", PINNED)
def test_pins_match_what_is_installed(package):
    """Run with the transcriber's own .venv, this reads the installed versions (only reads them): an
    update with these files then finds nothing to change."""
    try:
        installed = metadata.version(package)
    except metadata.PackageNotFoundError:
        pytest.skip(f"{package} is not installed here")
    assert pins()[package] == installed
