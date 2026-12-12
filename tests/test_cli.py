import pytest

from htpc_sync.cli import main


def test_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "htpc-sync 0.1.0" in capsys.readouterr().out


from htpc_sync import cli, remote
from htpc_sync.model import Entry, HostSpec
from htpc_sync.remote import SshOptions


def test_parser_collects_all_options():
    args = cli.build_parser().parse_args(
        [
            "-p",
            "2222",
            "-i",
            "/keys/id",
            "-n",
            "-y",
            "--no-multiplex",
            "--rsync-path",
            "/opt/rsync",
            "--exclude",
            "cache",
            "--exclude",
            "private/tmp",
            "vadim@htpc:/srv/media",
            "/mnt/media",
        ]
    )
    assert args.port == 2222
    assert args.identity == "/keys/id"
    assert args.dry_run is True
    assert args.yes is True
    assert args.no_multiplex is True
    assert args.rsync_path == "/opt/rsync"
    assert args.exclude == ["cache", "private/tmp"]
    assert args.host_spec == "vadim@htpc:/srv/media"
    assert args.local_path == "/mnt/media"


def test_invalid_exclude_exits_two(tmp_path, capsys):
    local = tmp_path / "local"
    local.mkdir()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--exclude", "/absolute", "htpc:/srv", str(local)])
    assert excinfo.value.code == 2
    assert "relative" in capsys.readouterr().err


def test_missing_local_root_returns_one(tmp_path, capsys):
    returncode = cli.main(
        ["htpc:/srv", str(tmp_path / "missing")]
    )
    assert returncode == 1
    assert "not a directory" in capsys.readouterr().err


def test_keyboard_interrupt_cleans_up_control_dir(tmp_path, monkeypatch):
    control_dir = tmp_path / "control-dir"
    control_dir.mkdir()

    monkeypatch.setattr(
        cli.shutil, "which", lambda name: f"/usr/bin/{name}"
    )
    monkeypatch.setattr(
        remote, "make_control_dir", lambda: str(control_dir)
    )
    monkeypatch.setattr(
        remote,
        "expand_remote_root",
        lambda spec, ssh, runner: spec,
    )
    monkeypatch.setattr(
        remote,
        "remote_root_exists",
        lambda spec, ssh, runner: True,
    )
    monkeypatch.setattr(
        remote, "close_master", lambda ssh, target, runner: None
    )

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli, "run_session", interrupt)

    local = tmp_path / "local"
    local.mkdir()
    assert cli.main(["htpc:/srv", str(local)]) == 130
    assert not control_dir.exists()


def _config(excludes):
    return cli.Config(
        spec=HostSpec("htpc", None, "/srv"),
        local_root="/local",
        ssh=SshOptions(),
        excludes=excludes,
        dry_run=False,
        assume_yes=False,
    )


def test_delete_selection_refuses_parent_of_excluded_folder(
    monkeypatch, capsys
):
    entries = [Entry("parent", "dir"), Entry("parent/keep", "file")]
    answers = iter(["1", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    selected = cli.prompt_delete_selection(
        entries, _config(["parent/cache"])
    )

    assert selected is None
    assert "contains excluded folder" in capsys.readouterr().out


def test_delete_selection_allows_sibling_of_excluded_folder(monkeypatch):
    entries = [Entry("parent", "dir"), Entry("parent/keep", "file")]
    answers = iter(["2"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    selected = cli.prompt_delete_selection(
        entries, _config(["parent/cache"])
    )

    assert selected == [Entry("parent/keep", "file")]
