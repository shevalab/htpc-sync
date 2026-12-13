import subprocess

import pytest

from htpc_sync.excludes import to_rsync_rules
from htpc_sync.model import Entry, HostSpec, PathEntry
from htpc_sync.operations import (
    copy_commands,
    delete_commands,
    delete_remote_commands,
    format_command,
    run_commands,
)
from htpc_sync.remote import CommandResult, SshOptions
from htpc_sync.validation import ValidationError


def test_delete_commands_are_chunked_and_quoted():
    spec = HostSpec("htpc", "vadim", "/srv/media")
    entries = [
        Entry("a b", "file"),
        Entry("dir", "dir"),
        Entry("c", "file"),
    ]
    commands = delete_commands(
        spec, SshOptions(), "/srv/media", entries, batch_size=2
    )
    assert len(commands) == 2
    assert commands[0][-2] == "vadim@htpc"
    assert commands[0][-1] == (
        "rm -rf -- '/srv/media/a b' /srv/media/dir"
    )
    assert commands[1][-1] == "rm -rf -- /srv/media/c"


def test_delete_refuses_slash_root():
    with pytest.raises(ValidationError):
        delete_remote_commands("/", [Entry("a", "file")])


def test_leading_dash_names_stay_operands():
    spec = HostSpec("htpc", None, "/srv")
    commands = delete_commands(
        spec, SshOptions(), "/srv", [Entry("-rf", "file")]
    )
    assert commands[0][-1] == "rm -rf -- /srv/-rf"

    copies = copy_commands(
        "htpc:/dst", SshOptions(), [Entry("-rf", "file")], []
    )
    assert copies[0][-2] == "./-rf"


def test_copy_commands_use_relative_sources_excludes_and_partial():
    entries = [Entry("dir", "dir"), Entry("a file", "file")]
    commands = copy_commands(
        "vadim@htpc:/srv/media",
        SshOptions(port=2222),
        entries,
        to_rsync_rules(["cache"]),
        batch_size=1,
    )
    assert len(commands) == 2
    assert commands[0][:8] == [
        "rsync",
        "-a",
        "--partial",
        "--progress",
        "--human-readable",
        "--relative",
        "--protect-args",
        "--exclude=/cache",
    ]
    assert commands[0][-2:] == ["./dir", "vadim@htpc:/srv/media"]
    assert commands[0][-3] == "--"
    assert commands[1][-2:] == ["./a file", "vadim@htpc:/srv/media"]
    for command in commands:
        assert command.count("--partial") == 1


def test_copy_commands_complete_a_partial_file(tmp_path):
    local = tmp_path / "local"
    destination = tmp_path / "dest"
    local.mkdir()
    destination.mkdir()
    content = "0123456789abcdef" * 4096
    (local / "big.bin").write_text(content, encoding="ascii")
    (destination / "big.bin").write_text(content[:10000], encoding="ascii")

    commands = copy_commands(
        str(destination),
        SshOptions(),
        [Entry("big.bin", "file", len(content))],
        [],
    )
    completed = subprocess.run(
        commands[0],
        cwd=str(local),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert completed.returncode == 0, completed.stderr
    assert (destination / "big.bin").read_text(encoding="ascii") == content


def test_copy_commands_accept_rsync_path():
    commands = copy_commands(
        "htpc:/dst",
        SshOptions(),
        [Entry("a", "file")],
        [],
        rsync_path="/opt/rsync",
    )
    assert commands[0][1] == "--rsync-path=/opt/rsync"


def test_copy_commands_validate_relative_paths():
    with pytest.raises(ValidationError):
        copy_commands(
            "htpc:/dst", SshOptions(), [Entry("../escape", "file")], []
        )



def test_run_commands_passes_cwd_and_capture():
    calls = []

    class Runner:
        def run(self, argv, cwd=None, capture=True, env=None):
            calls.append((argv, cwd, capture))
            return CommandResult(0)

    results = run_commands(
        Runner(), [["echo", "x"], ["echo", "y"]], cwd="/local", capture=False
    )
    assert results == [CommandResult(0), CommandResult(0)]
    assert calls == [
        (["echo", "x"], "/local", False),
        (["echo", "y"], "/local", False),
    ]


def test_format_command_quotes_spaces():
    assert format_command(
        ["rsync", "--exclude=/a b", "--", "./x y", "h:/d"]
    ) == "rsync '--exclude=/a b' -- './x y' h:/d"


def test_delete_remote_commands_remove_recursive_trees(tmp_path):
    root = tmp_path / "root"
    (root / "keep" / "sub").mkdir(parents=True)
    (root / "keep" / "sub" / "x").write_text("x", encoding="utf-8")
    (root / "other").write_text("x", encoding="utf-8")

    commands = delete_remote_commands(
        str(root), [Entry("keep", "dir"), Entry("other", "file")]
    )
    for command in commands:
        subprocess.run(["sh", "-c", command], check=True)

    assert not (root / "keep").exists()
    assert not (root / "other").exists()
    assert root.exists()


def test_copy_commands_copy_tree_and_skip_excluded_subfolder(tmp_path):
    local = tmp_path / "local"
    destination = tmp_path / "dest"
    destination.mkdir()
    (local / "dir" / "sub").mkdir(parents=True)
    (local / "dir" / "sub" / "f.txt").write_text("x", encoding="utf-8")
    (local / "dir" / "empty").mkdir()
    (local / "dir" / "cache").mkdir()
    (local / "dir" / "cache" / "junk").write_text("junk", encoding="utf-8")
    (local / "top file.txt").write_text("x", encoding="utf-8")

    commands = copy_commands(
        str(destination),
        SshOptions(),
        [Entry("dir", "dir"), Entry("top file.txt", "file")],
        to_rsync_rules(["dir/cache"]),
    )
    completed = subprocess.run(
        commands[0],
        cwd=str(local),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert completed.returncode == 0, completed.stderr

    assert (destination / "dir" / "sub" / "f.txt").is_file()
    assert (destination / "dir" / "empty").is_dir()
    assert not (destination / "dir" / "cache").exists()
    assert (destination / "top file.txt").is_file()


def test_file_only_selection_creates_parents(tmp_path):
    local = tmp_path / "local"
    destination = tmp_path / "dest"
    destination.mkdir()
    (local / "nested").mkdir(parents=True)
    (local / "nested" / "new file.txt").write_text("x", encoding="utf-8")

    commands = copy_commands(
        str(destination),
        SshOptions(),
        [Entry("nested/new file.txt", "file")],
        [],
    )
    completed = subprocess.run(
        commands[0],
        cwd=str(local),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert completed.returncode == 0, completed.stderr
    assert (destination / "nested" / "new file.txt").is_file()
