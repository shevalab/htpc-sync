import pytest

from htpc_sync import cli, remote, selection
from htpc_sync.cli import (
    describe_candidate,
    format_size,
    main,
)
from htpc_sync.model import (
    CopyCandidate,
    Differences,
    Entry,
    HostSpec,
    SizeMismatch,
)
from htpc_sync.remote import SshOptions


def test_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "htpc-sync 0.4.2" in capsys.readouterr().out


def test_format_size_boundaries():
    assert format_size(None) == "unknown"
    assert format_size(0) == "0 B"
    assert format_size(1023) == "1023 B"
    assert format_size(1024) == "1.0 KiB"
    assert format_size(1536) == "1.5 KiB"
    assert format_size(1024 ** 3) == "1.0 GiB"


def test_describe_candidate_labels():
    assert describe_candidate(
        CopyCandidate("dir", "dir", None, None, "missing")
    ) == "dir/ — missing"
    assert describe_candidate(
        CopyCandidate("new.bin", "file", 1024, None, "missing")
    ) == "new.bin — missing, 1.0 KiB"
    assert describe_candidate(
        CopyCandidate("part.bin", "file", 1024, 512, "size")
    ) == "part.bin — local 1.0 KiB, remote 512 B (resumable)"
    assert describe_candidate(
        CopyCandidate("big.bin", "file", 1024, 2048, "size")
    ) == (
        "big.bin — local 1.0 KiB, remote 2.0 KiB "
        "(remote larger; copy replaces it)"
    )
    assert describe_candidate(
        CopyCandidate("lost.bin", "file", 1024, None, "size")
    ) == "lost.bin — local 1.0 KiB, remote size unknown"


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


def test_dry_run_does_not_create_missing_remote_root(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        remote, "expand_remote_root", lambda spec, ssh, runner: spec
    )
    monkeypatch.setattr(
        remote, "remote_root_exists", lambda spec, ssh, runner: False
    )
    created = []
    monkeypatch.setattr(
        remote,
        "create_remote_root",
        lambda spec, ssh, runner: created.append(spec),
    )
    monkeypatch.setattr(
        remote, "close_master", lambda ssh, target, runner: None
    )
    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    local = tmp_path / "local"
    local.mkdir()

    assert (
        cli.main(["--no-multiplex", "-n", "htpc:/srv", str(local)]) == 0
    )
    assert created == []
    assert "mkdir -p -- /srv" in capsys.readouterr().out


def test_remote_root_that_normalizes_to_slash_is_refused(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        remote, "expand_remote_root", lambda spec, ssh, runner: spec
    )
    monkeypatch.setattr(
        remote, "close_master", lambda ssh, target, runner: None
    )

    local = tmp_path / "local"
    local.mkdir()

    assert cli.main(["--no-multiplex", "htpc://", str(local)]) == 1
    assert "not allowed" in capsys.readouterr().err


def test_delete_confirmation_quit_exits(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "q")
    with pytest.raises(selection.QuitRequested):
        cli.execute_delete([Entry("x", "file")], _config([]), runner=None)


def test_session_prints_conflict_warnings_before_lists(
    monkeypatch, capsys
):
    differences = Differences(
        remote_only=[Entry("remote", "file")],
        local_only=[Entry("local", "file")],
        conflicts=["conflict"],
    )
    monkeypatch.setattr(
        cli.scan, "scan", lambda *args, **kwargs: differences
    )
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        cli.remote,
        "probe_remote_sizes",
        lambda *args, **kwargs: {},
    )
    answers = iter(["", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert cli.run_session(_config(["cache"]), runner=None) == 0

    out = capsys.readouterr().out
    assert (
        out.index("Excluding")
        < out.index("Warning: skipping type conflict")
        < out.index("Needs copy")
        < out.index("Remote-only")
    )


def test_session_delete_prompt_names_operation_and_target(
    monkeypatch,
):
    differences = Differences(
        remote_only=[Entry("remote", "file")],
        local_only=[],
        conflicts=[],
    )
    monkeypatch.setattr(
        cli.scan, "scan", lambda *args, **kwargs: differences
    )
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", answer)

    assert cli.run_session(_config([]), runner=None) == 0
    assert "remote-only" in prompts[0]
    assert "delete" in prompts[0]
    assert "htpc:/srv" in prompts[0]


def test_session_prints_unified_copy_list(monkeypatch, capsys):
    differences = Differences(
        local_only=[Entry("new.bin", "file", 10)],
        size_mismatches=[SizeMismatch("part.bin", 10)],
    )
    monkeypatch.setattr(
        cli.scan, "scan", lambda *args, **kwargs: differences
    )
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        cli.remote,
        "probe_remote_sizes",
        lambda *args, **kwargs: {"part.bin": 3},
    )
    answers = iter(["", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert cli.run_session(_config([]), runner=None) == 0

    out = capsys.readouterr().out
    assert "Needs copy (missing on remote or size differs):" in out
    assert "new.bin — missing, 10 B" in out
    assert "part.bin — local 10 B, remote 3 B (resumable)" in out


def test_session_copy_prompt_names_operation_and_target(
    monkeypatch,
):
    differences = Differences(
        remote_only=[],
        local_only=[Entry("local", "file")],
        conflicts=[],
    )
    monkeypatch.setattr(
        cli.scan, "scan", lambda *args, **kwargs: differences
    )
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        cli.remote,
        "probe_remote_sizes",
        lambda *args, **kwargs: {},
    )
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", answer)

    assert cli.run_session(_config([]), runner=None) == 0
    assert "items to copy" in prompts[0]
    assert "copy" in prompts[0]
    assert "htpc:/srv" in prompts[0]


def test_copy_dry_run_prints_partial(capsys):
    config = _config([])
    config.dry_run = True

    cli.execute_copy(
        [CopyCandidate("a", "file", 1, None, "missing")],
        config,
        runner=None,
        rsync_path=None,
    )

    assert "--partial" in capsys.readouterr().out


def test_copy_dry_run_prints_destination_with_trailing_slash(capsys):
    config = _config([])
    config.dry_run = True

    cli.execute_copy(
        [CopyCandidate("a", "file", 1, None, "missing")],
        config,
        runner=None,
        rsync_path=None,
    )

    assert "htpc:/srv/" in capsys.readouterr().out
