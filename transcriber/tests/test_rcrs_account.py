import os
import pytest
from sdrtrunk_transcriber import rcrs_account as account


def test_no_account_or_unreadable_file(tmp_path, caplog):
    assert account.read_account(tmp_path) == ("", "")
    (tmp_path / account.FILE).write_bytes(b"fake-invalid-content")
    assert account.read_account(tmp_path) == ("", "")
    assert "fake-invalid-content" not in caplog.text
    with pytest.raises(ValueError):
        account.save_account(tmp_path, " ", "fake")


@pytest.mark.skipif(os.name != "nt", reason="Windows user encryption")
def test_local_account_roundtrip_and_rotation(tmp_path):
    for password in ("Demo-test123", "Changed password!"):
        account.save_account(tmp_path, "demo-user", password)
        assert password.encode() not in (tmp_path / account.FILE).read_bytes()
        assert account.read_account(tmp_path) == ("demo-user", password)
    assert list(tmp_path.iterdir()) == [tmp_path / account.FILE]
