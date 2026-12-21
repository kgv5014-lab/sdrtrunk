"""Local PennDOT service account setup. Windows protects this file for the current user."""
from __future__ import annotations

import argparse
import ctypes
import getpass
import json
import logging
import os
from pathlib import Path
import tempfile

FILE = "rcrs-account.dpapi"
log = logging.getLogger(__name__)


def _protect(payload: bytes, *, decrypt=False) -> bytes:
    if os.name != "nt":
        raise OSError("Use SDRTRUNK_RCRS_USER and SDRTRUNK_RCRS_PASSWORD on non-Windows hosts")

    class Blob(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    operation.restype = ctypes.c_int
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(payload)
    source = Blob(len(payload), ctypes.addressof(buffer))
    result = Blob()
    # CRYPTPROTECT_UI_FORBIDDEN, no machine-wide access.
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.length)
    finally:
        kernel.LocalFree(result.data)


def read_account(data: Path) -> tuple[str, str]:
    try:
        raw = (data / FILE).read_bytes()
        account = json.loads(_protect(raw, decrypt=True))
        if isinstance(account, list) and len(account) == 2 and all(isinstance(x, str) and x for x in account):
            return tuple(account)
    except FileNotFoundError:
        return "", ""
    except (OSError, ValueError):
        pass
    log.warning("Cannot read PennDOT account. Run setup-penndot.bat as the transcriber user.")
    return "", ""


def save_account(data: Path, user: str, password: str):
    if not user.strip() or not password:
        raise ValueError("Both the service ID and password are required")
    protected = _protect(json.dumps([user.strip(), password]).encode())
    data.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=data, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_bytes(protected)
        temp.replace(data / FILE)
    finally:
        temp.unlink(missing_ok=True)


def main():
    from .config import load_config
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    args = parser.parse_args()
    data = load_config(args.config).data_path
    user = input("PennDOT service ID: ").strip()
    password = getpass.getpass("PennDOT password (hidden): ")
    save_account(data, user, password)
    print("Saved for this Windows user. Set enabled = true and rcrs = true in [traffic], then restart.")


if __name__ == "__main__":
    main()
