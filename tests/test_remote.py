# tests/test_remote.py
import os
import shlex
import subprocess

import pytest

from htpc_sync.model import HostSpec
from htpc_sync.remote import (
    CommandResult,
    CommandRunner,
    RemoteError,
    SshOptions,
    SubprocessRunner,
    close_master,
    create_remote_root,
    expand_remote_root,
    make_control_dir,
    probe_remote_sizes,
    probe_remote_types,
    remote_root_exists,
    rsync_destination,
)


def test_ssh_argv_with_all_options():
    ssh = SshOptions(port=2222, identity="/keys/id", control_path="/tmp/c")
    argv = ssh.ssh_argv("vadim@htpc", 'rm -rf -- "a b"')
    assert argv == [
        "ssh",
        "-p",
        "2222",
        "-i",
        "/keys/id",
        "-o",
        "ControlMaster=auto",
        "-o",
        "ControlPath=/tmp/c",
        "-o",
        "ControlPersist=300",
        "--",
        "vadim@htpc",
        'rm -rf -- "a b"',
    ]


def test_ssh_argv_without_multiplex():
    assert SshOptions().ssh_argv("htpc", "true") == [
        "ssh",
        "--",
        "htpc",
        "true",
    ]


def test_rsync_ssh_arg_is_shell_quoted():
    ssh = SshOptions(port=2222, identity="/keys/my key")
    assert ssh.rsync_ssh_arg() == shlex.join(
        ["ssh", "-p", "2222", "-i", "/keys/my key"]
    )


def test_master_exit_argv_none_without_control_path():
    assert SshOptions().master_exit_argv("htpc") is None


def test_master_exit_argv_uses_control_socket():
    ssh = SshOptions(control_path="/tmp/c")
    assert ssh.master_exit_argv("htpc") == [
        "ssh",
        "-o",
        "ControlMaster=auto",
        "-o",
        "ControlPath=/tmp/c",
        "-o",
        "ControlPersist=300",
        "-O",
        "exit",
        "--",
        "htpc",
    ]


def test_make_control_dir_is_private():
    path = make_control_dir()
    try:
        assert os.path.isdir(path)
        assert os.stat(path).st_mode & 0o777 == 0o700
    finally:
        os.rmdir(path)


def test_subprocess_runner_captures_output():
    result = SubprocessRunner().run(
        ["sh", "-c", "printf out; printf err >&2; exit 3"]
    )
    assert result == CommandResult(3, b"out", b"err")


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def run(self, argv, cwd=None, capture=True, env=None):
        self.calls.append((argv, cwd, capture, env))
        return self.results.pop(0)


def _spec(path="~/media", user="vadim"):
    return HostSpec("htpc", user, path)


def test_rsync_destination_includes_user_and_path():
    assert (
        rsync_destination(HostSpec("htpc", "vadim", "/srv/media"))
        == "vadim@htpc:/srv/media"
    )


def test_rsync_destination_brackets_ipv6_hosts():
    assert rsync_destination(HostSpec("::1", None, "/path")) == "[::1]:/path"
    assert (
        rsync_destination(HostSpec("::1", "user", "/path"))
        == "user@[::1]:/path"
    )


def test_probe_remote_types_reports_dir_file_and_missing():
    runner = FakeRunner([CommandResult(0, b"dfm")])
    types = probe_remote_types(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner
    )
    assert types == {"a": "dir", "b": "file", "c": None}
    command = runner.calls[0][0][-1]
    assert command.startswith("for p in ")
    assert "/srv/a" in command


def test_probe_remote_types_runs_in_a_real_shell(tmp_path):
    (tmp_path / "a dir").mkdir()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    os.symlink(tmp_path / "file", tmp_path / "link")

    class ShellRunner:
        def run(self, argv, cwd=None, capture=True, env=None):
            completed = subprocess.run(
                ["sh", "-c", argv[-1]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            return CommandResult(
                completed.returncode, completed.stdout, completed.stderr
            )

    types = probe_remote_types(
        _spec(str(tmp_path)),
        ["a dir", "file", "link", "missing"],
        SshOptions(),
        ShellRunner(),
    )
    assert types == {
        "a dir": "dir",
        "file": "file",
        "link": "file",
        "missing": None,
    }


def test_probe_remote_types_batches_commands():
    runner = FakeRunner(
        [CommandResult(0, b"dm"), CommandResult(0, b"f")]
    )
    types = probe_remote_types(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner, batch_size=2
    )
    assert types == {"a": "dir", "b": None, "c": "file"}
    assert len(runner.calls) == 2


def test_probe_remote_types_rejects_short_output():
    runner = FakeRunner([CommandResult(0, b"d")])
    with pytest.raises(RemoteError, match="unexpected"):
        probe_remote_types(_spec("/srv"), ["a", "b"], SshOptions(), runner)


def test_probe_remote_types_failure_raises():
    runner = FakeRunner([CommandResult(255, b"", b"connection refused")])
    with pytest.raises(RemoteError, match="connection refused"):
        probe_remote_types(_spec("/srv"), ["a"], SshOptions(), runner)


def test_subprocess_runner_satisfies_command_runner_protocol():
    assert isinstance(SubprocessRunner(), CommandRunner)


def test_expand_remote_root_queries_home_once():
    runner = FakeRunner([CommandResult(0, b"/home/vadim\n")])
    result = expand_remote_root(_spec("~/media"), SshOptions(), runner)
    assert result.remote_path == "/home/vadim/media"
    assert len(runner.calls) == 1
    assert runner.calls[0][0][-1] == 'printf %s "$HOME"'


def test_expand_remote_root_accepts_bare_tilde():
    runner = FakeRunner([CommandResult(0, b"/home/vadim\n")])
    assert expand_remote_root(_spec("~"), SshOptions(), runner).remote_path == (
        "/home/vadim"
    )


def test_expand_remote_root_leaves_absolute_path_untouched():
    runner = FakeRunner([])
    result = expand_remote_root(_spec("/srv/media"), SshOptions(), runner)
    assert result.remote_path == "/srv/media"
    assert runner.calls == []


def test_expand_remote_root_rejects_non_absolute_home():
    runner = FakeRunner([CommandResult(0, b"relative")])
    with pytest.raises(RemoteError):
        expand_remote_root(_spec("~"), SshOptions(), runner)


def test_remote_root_exists_uses_test_d_and_quotes_path():
    runner = FakeRunner([CommandResult(0)])
    spec = _spec("/srv/my media")
    assert remote_root_exists(spec, SshOptions(), runner) is True
    assert runner.calls[0][0][-1] == "test -d '/srv/my media'"


def test_remote_root_exists_command_actually_runs(tmp_path):
    present = tmp_path / "present"
    present.mkdir()
    missing = tmp_path / "missing"

    runner = FakeRunner([CommandResult(0)])
    remote_root_exists(_spec(str(present)), SshOptions(), runner)
    command = runner.calls[0][0][-1]
    assert subprocess.run(["sh", "-c", command]).returncode == 0

    runner = FakeRunner([CommandResult(1)])
    remote_root_exists(_spec(str(missing)), SshOptions(), runner)
    command = runner.calls[0][0][-1]
    assert subprocess.run(["sh", "-c", command]).returncode == 1


def test_remote_root_missing_returns_false():
    runner = FakeRunner([CommandResult(1)])
    assert remote_root_exists(_spec("/srv/x"), SshOptions(), runner) is False


def test_remote_root_other_error_raises():
    runner = FakeRunner([CommandResult(255, b"", b"Permission denied")])
    with pytest.raises(RemoteError, match="Permission denied"):
        remote_root_exists(_spec("/srv/x"), SshOptions(), runner)


def test_create_remote_root_uses_mkdir_p():
    runner = FakeRunner([CommandResult(0)])
    create_remote_root(_spec("/srv/new"), SshOptions(), runner)
    assert runner.calls[0][0][-1] == "mkdir -p -- /srv/new"


def test_create_remote_root_failure_raises():
    runner = FakeRunner([CommandResult(1, b"", b"read-only fs")])
    with pytest.raises(RemoteError, match="read-only fs"):
        create_remote_root(_spec("/srv/new"), SshOptions(), runner)


def test_close_master_runs_exit_when_multiplexed():
    ssh = SshOptions(control_path="/tmp/control")
    runner = FakeRunner([CommandResult(0)])
    close_master(ssh, "vadim@htpc", runner)
    assert runner.calls[0][0] == ssh.master_exit_argv("vadim@htpc")


def test_close_master_is_noop_without_control_path():
    runner = FakeRunner([])
    close_master(SshOptions(), "htpc", runner)
    assert runner.calls == []


def test_close_master_ignores_runner_errors():
    ssh = SshOptions(control_path="/tmp/control")

    class FailingRunner:
        def run(self, argv, cwd=None, capture=True, env=None):
            raise RuntimeError("control socket already gone")

    close_master(ssh, "htpc", FailingRunner())


def test_probe_remote_sizes_reports_sizes_and_unknowns():
    runner = FakeRunner([CommandResult(0, b"12\n?\n0\n")])
    sizes = probe_remote_sizes(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner
    )
    assert sizes == {"a": 12, "b": None, "c": 0}
    command = runner.calls[0][0][-1]
    assert command.startswith("for p in ")
    assert "wc -c" in command
    assert "/srv/a" in command


def test_probe_remote_sizes_runs_in_a_real_shell(tmp_path):
    (tmp_path / "file").write_bytes(b"hello")
    (tmp_path / "dir").mkdir()
    os.symlink(tmp_path / "file", tmp_path / "link")

    class ShellRunner:
        def run(self, argv, cwd=None, capture=True, env=None):
            completed = subprocess.run(
                ["sh", "-c", argv[-1]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            return CommandResult(
                completed.returncode, completed.stdout, completed.stderr
            )

    sizes = probe_remote_sizes(
        _spec(str(tmp_path)),
        ["file", "dir", "link", "missing"],
        SshOptions(),
        ShellRunner(),
    )
    assert sizes == {
        "file": 5,
        "dir": None,
        "link": None,
        "missing": None,
    }


def test_probe_remote_sizes_batches_commands():
    runner = FakeRunner(
        [CommandResult(0, b"1\n2\n"), CommandResult(0, b"3\n")]
    )
    sizes = probe_remote_sizes(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner, batch_size=2
    )
    assert sizes == {"a": 1, "b": 2, "c": 3}
    assert len(runner.calls) == 2


def test_probe_remote_sizes_rejects_short_output():
    runner = FakeRunner([CommandResult(0, b"12\n")])
    with pytest.raises(RemoteError, match="unexpected"):
        probe_remote_sizes(_spec("/srv"), ["a", "b"], SshOptions(), runner)


def test_probe_remote_sizes_rejects_bad_output():
    runner = FakeRunner([CommandResult(0, b"abc\n")])
    with pytest.raises(RemoteError, match="unexpected"):
        probe_remote_sizes(_spec("/srv"), ["a"], SshOptions(), runner)


def test_probe_remote_sizes_failure_raises():
    runner = FakeRunner([CommandResult(255, b"", b"connection refused")])
    with pytest.raises(RemoteError, match="connection refused"):
        probe_remote_sizes(_spec("/srv"), ["a"], SshOptions(), runner)


def test_probe_remote_sizes_empty_paths_makes_no_call():
    runner = FakeRunner([])
    assert probe_remote_sizes(
        _spec("/srv"), [], SshOptions(), runner
    ) == {}
    assert runner.calls == []
