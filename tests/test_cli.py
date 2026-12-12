# tests/test_cli.py
import pytest

from htpc_sync.cli import main


def test_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "htpc-sync 0.1.0" in capsys.readouterr().out
