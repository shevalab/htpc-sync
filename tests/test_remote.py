# tests/test_remote.py
import os
import shlex

from htpc_sync.remote import (
    CommandResult,
    SshOptions,
    SubprocessRunner,
    make_control_dir,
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
