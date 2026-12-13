import os
import shutil
import subprocess
from pathlib import Path

import pytest

from htpc_sync.excludes import to_rsync_rules
from htpc_sync.model import Differences, Entry, HostSpec
from htpc_sync.remote import CommandResult, SshOptions
from htpc_sync.scan import (
    ScanError,
    build_scan_argv,
    detect_type_conflicts,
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
    assert argv[:7] == [
        "rsync",
        "-a",
        "-n",
        "--delete",
        "--out-format=%i %n",
        "--protect-args",
        "--8-bit-output",
    ]
    assert argv[7:9] == ["--exclude=/cache", "--exclude=/private/tmp"]
    assert argv[-3:] == [
        "--",
        "/mnt/media/",
        "vadim@htpc:/srv/media/",
    ]
    assert "-n" in argv
    assert "--delete" in argv
    assert "--8-bit-output" in argv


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


def test_parse_rejects_unrecognized_output():
    with pytest.raises(ScanError, match="unexpected scan output"):
        parse_itemized([">f+++++++++ ok", "this is not rsync output"])


def _local_probe(root):
    def probe(paths):
        found = {}
        for path in paths:
            target = Path(root) / path
            if target.is_dir():
                found[path] = "dir"
            elif target.exists() or target.is_symlink():
                found[path] = "file"
            else:
                found[path] = None
        return found

    return probe


def test_detect_type_conflicts_drops_conflict_and_descendants():
    differences = Differences(
        local_only=[
            Entry("x", "dir"),
            Entry("x/a", "file"),
            Entry("y", "file"),
        ]
    )
    probed = []

    def probe(paths):
        probed.append(list(paths))
        return {"x": "file", "y": None}

    result = detect_type_conflicts(differences, probe)
    assert result.conflicts == ["x"]
    assert result.local_only == [Entry("y", "file")]
    assert probed == [["x", "y"]]


def test_detect_type_conflicts_keeps_missing_and_same_type():
    differences = Differences(
        local_only=[Entry("a", "dir"), Entry("b", "file")]
    )
    result = detect_type_conflicts(
        differences, lambda paths: {"a": None, "b": "file"}
    )
    assert result.conflicts == []
    assert result.local_only == [Entry("a", "dir"), Entry("b", "file")]


def test_detect_type_conflicts_probes_only_creation_roots():
    differences = Differences(
        local_only=[Entry("x", "dir"), Entry("x/a", "file")]
    )
    probed = []

    def probe(paths):
        probed.append(list(paths))
        return {path: None for path in paths}

    result = detect_type_conflicts(differences, probe)
    assert result.conflicts == []
    assert probed == [["x"]]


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


def test_scan_explains_missing_remote_rsync():
    runner = FakeRunner(
        CommandResult(127, b"", b"bash: rsync: command not found")
    )
    with pytest.raises(ScanError, match="rsync is required on both"):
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


def _scan_local(src, dst, rules=()):
    argv = build_scan_argv(str(src), str(dst) + "/", SshOptions(), list(rules))
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    completed = subprocess.run(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
    )
    assert completed.returncode == 0, completed.stderr
    text = completed.stdout.decode("utf-8", "surrogateescape")
    return parse_itemized(text.splitlines())


@requires_rsync
def test_real_rsync_unicode_names_survive_c_locale(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "café").mkdir(parents=True)
    (src / "café" / "日本.txt").write_text("x", encoding="utf-8")
    dst.mkdir()

    parsed = _scan_local(src, dst)

    assert Entry("café", "dir") in parsed.local_only
    assert Entry("café/日本.txt", "file") in parsed.local_only


@requires_rsync
def test_real_rsync_unicode_names_can_be_copied(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "café").mkdir(parents=True)
    (src / "café" / "日本.txt").write_text("x", encoding="utf-8")
    dst.mkdir()

    parsed = _scan_local(src, dst)
    from htpc_sync.operations import copy_commands

    command = copy_commands(str(dst), SshOptions(), parsed.local_only, [])[0]
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    completed = subprocess.run(
        command, cwd=str(src), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    assert (dst / "café" / "日本.txt").is_file()


@requires_rsync
def test_real_rsync_type_conflict_local_dir_remote_file(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "x").mkdir(parents=True)
    (src / "x" / "a").write_text("x", encoding="utf-8")
    dst.mkdir()
    (dst / "x").write_text("remote file", encoding="utf-8")

    parsed = _scan_local(src, dst)
    result = detect_type_conflicts(parsed, _local_probe(dst))

    assert result.conflicts == ["x"]
    assert result.local_only == []
    assert result.remote_only == []


@requires_rsync
def test_real_rsync_type_conflict_local_file_remote_dir(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / "x").write_text("local file", encoding="utf-8")
    (dst / "x").mkdir(parents=True)
    (dst / "x" / "a").write_text("x", encoding="utf-8")

    parsed = _scan_local(src, dst)
    result = detect_type_conflicts(parsed, _local_probe(dst))

    assert result.conflicts == ["x"]
    assert result.local_only == []
    assert result.remote_only == []


@requires_rsync
def test_real_rsync_same_named_content_difference_is_ignored(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "same.txt").write_text("one", encoding="utf-8")
    (dst / "same.txt").write_text("much longer content", encoding="utf-8")

    parsed = _scan_local(src, dst)

    assert parsed == Differences()


def test_parse_hardlink_itemized_line_is_local_only():
    parsed = parse_itemized(["hf+++++++++ linked"])
    assert parsed.local_only == [Entry("linked", "file")]


@requires_rsync
def test_real_rsync_type_conflict_local_file_remote_empty_dir(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / "x").write_text("local file", encoding="utf-8")
    (dst / "x").mkdir(parents=True)

    parsed = _scan_local(src, dst)
    result = detect_type_conflicts(parsed, _local_probe(dst))

    assert result.conflicts == ["x"]
    assert result.local_only == []
    assert result.remote_only == []
