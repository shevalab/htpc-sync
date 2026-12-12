import shutil
import subprocess

import pytest

from htpc_sync.excludes import to_rsync_rules
from htpc_sync.model import Differences, Entry, HostSpec
from htpc_sync.remote import CommandResult, SshOptions
from htpc_sync.scan import (
    ScanError,
    build_scan_argv,
    parse_itemized,
    scan,
)

requires_rsync = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


class FakeRunner:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def run(self, argv, cwd=None, capture=True, env=None):
        self.calls.append((argv, cwd, capture, env))
        return self.result


def test_build_scan_argv_is_always_dry_run_with_delete():
    argv = build_scan_argv(
        "/mnt/media",
        "vadim@htpc:/srv/media/",
        SshOptions(port=2222),
        ["/cache", "/private/tmp"],
    )
    assert argv[:6] == [
        "rsync",
        "-a",
        "-n",
        "--delete",
        "--out-format=%i %n",
        "--protect-args",
    ]
    assert argv[6:8] == ["--exclude=/cache", "--exclude=/private/tmp"]
    assert argv[-3:] == [
        "--",
        "/mnt/media/",
        "vadim@htpc:/srv/media/",
    ]
    assert "-n" in argv
    assert "--delete" in argv


def test_build_scan_argv_accepts_rsync_path():
    argv = build_scan_argv(
        "/src",
        "htpc:/dst/",
        SshOptions(),
        [],
        rsync_path="/usr/local/bin/rsync",
    )
    assert argv[1] == "--rsync-path=/usr/local/bin/rsync"
    assert argv[2:4] == ["-a", "-n"]


def test_parse_new_file_directory_and_symlink():
    parsed = parse_itemized(
        [
            ">f+++++++++ a file.txt",
            "cd+++++++++ newdir/",
            "cL+++++++++ link",
        ]
    )
    assert parsed.local_only == [
        Entry("a file.txt", "file"),
        Entry("link", "file"),
        Entry("newdir", "dir"),
    ]
    assert parsed.remote_only == []
    assert parsed.conflicts == []


def test_parse_deletions_and_ancestor_fallback():
    parsed = parse_itemized(
        [
            "*deleting   sub/y",
            "*deleting   sub/",
            "*deleting   old.txt",
        ]
    )
    assert parsed.remote_only == [
        Entry("old.txt", "file"),
        Entry("sub", "dir"),
        Entry("sub/y", "file"),
    ]
    assert parsed.local_only == []


def test_parse_ignores_modified_totals_and_root_entries():
    parsed = parse_itemized(
        [
            ">f.st...... changed.txt",
            ".d..t...... dir/",
            "sent 1 bytes  received 2 bytes",
            "cd+++++++++ ./",
            ">f+++++++++ .",
        ]
    )
    assert parsed == Differences()


def test_parse_type_conflict_drops_descendants_and_reports_once():
    parsed = parse_itemized(
        [
            ">f+++++++++ x",
            ">f+++++++++ x/child",
            "cd+++++++++ x/child/deep/",
            "*deleting   x",
            "*deleting   x/child",
            "*deleting   x/child/deep/",
            ">f+++++++++ y",
        ]
    )
    assert parsed.conflicts == ["x"]
    assert parsed.local_only == [Entry("y", "file")]
    assert parsed.remote_only == []


def test_scan_decodes_output_and_sets_c_locale():
    runner = FakeRunner(
        CommandResult(0, "cd+++++++++ café/\n".encode("utf-8"))
    )
    parsed = scan(
        "/mnt",
        HostSpec("htpc", "vadim", "/srv"),
        SshOptions(),
        ["/cache"],
        runner,
    )
    assert parsed.local_only == [Entry("café", "dir")]
    argv, cwd, capture, env = runner.calls[0]
    assert cwd is None
    assert capture is True
    assert env["LC_ALL"] == "C"


def test_scan_raises_on_rsync_failure():
    runner = FakeRunner(
        CommandResult(255, b"", b"ssh: connect: refused")
    )
    with pytest.raises(ScanError, match="refused"):
        scan(
            "/mnt",
            HostSpec("htpc", "vadim", "/srv"),
            SshOptions(),
            [],
            runner,
        )


@requires_rsync
def test_real_rsync_output_round_trips_through_parser(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "café").mkdir(parents=True)
    (src / "café" / "日本.txt").write_text("x", encoding="utf-8")
    (src / "empty").mkdir()
    (src / "a file.txt").write_text("x", encoding="utf-8")
    dst.mkdir()
    (dst / "remote only.txt").write_text("x", encoding="utf-8")
    (dst / "old").mkdir()
    (dst / "old" / "y").write_text("x", encoding="utf-8")

    argv = build_scan_argv(str(src), str(dst) + "/", SshOptions(), [])
    completed = subprocess.run(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert completed.returncode == 0, completed.stderr
    text = completed.stdout.decode("utf-8", "surrogateescape")
    parsed = parse_itemized(text.splitlines())

    assert parsed.local_only == [
        Entry("a file.txt", "file"),
        Entry("café", "dir"),
        Entry("café/日本.txt", "file"),
        Entry("empty", "dir"),
    ]
    assert parsed.remote_only == [
        Entry("old", "dir"),
        Entry("old/y", "file"),
        Entry("remote only.txt", "file"),
    ]
    assert parsed.conflicts == []


@requires_rsync
def test_real_rsync_excludes_are_anchored_and_apply_to_both_sides(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "cache").mkdir(parents=True)
    (src / "cache" / "local.bin").write_text("x", encoding="utf-8")
    (dst / "cache").mkdir(parents=True)
    (dst / "cache" / "remote.bin").write_text("x", encoding="utf-8")
    (src / "sub" / "cache").mkdir(parents=True)
    (src / "sub" / "cache" / "keep.bin").write_text("x", encoding="utf-8")

    argv = build_scan_argv(
        str(src), str(dst) + "/", SshOptions(), to_rsync_rules(["cache"])
    )
    completed = subprocess.run(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert completed.returncode == 0, completed.stderr
    text = completed.stdout.decode("utf-8", "surrogateescape")
    parsed = parse_itemized(text.splitlines())

    paths = {entry.path for entry in parsed.local_only}
    paths |= {entry.path for entry in parsed.remote_only}
    assert "cache" not in paths
    assert "cache/local.bin" not in paths
    assert "cache/remote.bin" not in paths
    assert Entry("sub/cache", "dir") in parsed.local_only
    assert Entry("sub/cache/keep.bin", "file") in parsed.local_only
