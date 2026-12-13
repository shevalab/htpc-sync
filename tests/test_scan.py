import os
import shutil
import subprocess
from pathlib import Path

import pytest

from htpc_sync.excludes import to_rsync_rules
from htpc_sync.model import Differences, Entry, HostSpec, SizeMismatch
from htpc_sync.remote import CommandResult, SshOptions
from htpc_sync.scan import (
    ScanError,
    build_scan_argv,
    detect_type_conflicts,
    fill_size_mismatches,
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
        "--out-format=%i %l %n",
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
            ">f+++++++++ 5 a file.txt",
            "cd+++++++++ 40 newdir/",
            "cL+++++++++ 11 link",
        ]
    )
    assert parsed.local_only == [
        Entry("a file.txt", "file", 5),
        Entry("link", "file"),
        Entry("newdir", "dir"),
    ]
    assert parsed.remote_only == []
    assert parsed.size_mismatches == []
    assert parsed.conflicts == []


def test_parse_deletions_and_ancestor_fallback():
    parsed = parse_itemized(
        [
            "*deleting   0 sub/y",
            "*deleting   0 sub/",
            "*deleting   0 old.txt",
        ]
    )
    assert parsed.remote_only == [
        Entry("old.txt", "file"),
        Entry("sub", "dir"),
        Entry("sub/y", "file"),
    ]
    assert parsed.local_only == []
    assert parsed.size_mismatches == []


def test_parse_ignores_time_and_permission_changes():
    parsed = parse_itemized(
        [
            ">f..t...... 7 changed.txt",
            ">f...p..... 7 chmod.txt",
            ".d..t...... 40 dir/",
            "sent 1 bytes  received 2 bytes",
            "cd+++++++++ 0 ./",
            ">f+++++++++ 0 .",
        ]
    )
    assert parsed == Differences()


def test_parse_type_conflict_drops_descendants_and_reports_once():
    parsed = parse_itemized(
        [
            ">f+++++++++ 1 x",
            ">f+++++++++ 1 x/child",
            "cd+++++++++ 40 x/child/deep/",
            "*deleting   0 x",
            "*deleting   0 x/child",
            "*deleting   0 x/child/deep/",
            ">f+++++++++ 1 y",
        ]
    )
    assert parsed.conflicts == ["x"]
    assert parsed.local_only == [Entry("y", "file", 1)]
    assert parsed.remote_only == []
    assert parsed.size_mismatches == []


def test_parse_rejects_unrecognized_output():
    with pytest.raises(ScanError, match="unexpected scan output"):
        parse_itemized([">f+++++++++ 1 ok", "this is not rsync output"])


def test_parse_size_mismatch_records_local_size():
    parsed = parse_itemized(
        [
            ">f.s....... 10 smaller.txt",
            ">f.st...... 7 both.txt",
        ]
    )
    assert parsed.size_mismatches == [
        SizeMismatch("both.txt", 7),
        SizeMismatch("smaller.txt", 10),
    ]
    assert parsed.local_only == []
    assert parsed.remote_only == []


def test_parse_zero_length_mismatch_and_deletion_zero():
    parsed = parse_itemized(
        [
            ">f.s....... 0 empty.bin",
            "*deleting   0 old.bin",
        ]
    )
    assert parsed.size_mismatches == [SizeMismatch("empty.bin", 0)]
    assert parsed.remote_only == [Entry("old.bin", "file")]


def test_parse_hardlink_itemized_line_is_local_only():
    parsed = parse_itemized(["hf+++++++++ 0 linked"])
    assert parsed.local_only == [Entry("linked", "file")]
    assert parsed.size_mismatches == []


def test_detect_type_conflicts_preserves_size_mismatches():
    differences = Differences(
        local_only=[Entry("x", "dir")],
        size_mismatches=[SizeMismatch("m.bin", 10)],
    )
    result = detect_type_conflicts(differences, lambda paths: {"x": "file"})
    assert result.conflicts == ["x"]
    assert result.local_only == []
    assert result.size_mismatches == [SizeMismatch("m.bin", 10)]


def test_fill_size_mismatches_sets_remote_sizes():
    differences = Differences(
        local_only=[Entry("keep", "file", 1)],
        size_mismatches=[SizeMismatch("a", 10), SizeMismatch("b", 20)],
    )
    calls = []

    def probe(paths):
        calls.append(list(paths))
        return {"a": 5}

    result = fill_size_mismatches(differences, probe)

    assert result is not differences
    assert result.local_only == [Entry("keep", "file", 1)]
    assert result.size_mismatches == [
        SizeMismatch("a", 10, 5),
        SizeMismatch("b", 20),
    ]
    assert calls == [["a", "b"]]


def test_fill_size_mismatches_does_not_probe_without_mismatches():
    differences = Differences(local_only=[Entry("x", "file", 1)])

    def probe(paths):
        raise AssertionError("probe must not run")

    assert fill_size_mismatches(differences, probe) is differences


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
        CommandResult(0, "cd+++++++++ 40 café/\n".encode("utf-8"))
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
        Entry("a file.txt", "file", 1),
        Entry("café", "dir"),
        Entry("café/日本.txt", "file", 1),
        Entry("empty", "dir"),
    ]
    assert parsed.remote_only == [
        Entry("old", "dir"),
        Entry("old/y", "file"),
        Entry("remote only.txt", "file"),
    ]
    assert parsed.size_mismatches == []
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
    assert Entry("sub/cache/keep.bin", "file", 1) in parsed.local_only


@requires_rsync
def test_real_rsync_different_size_is_a_size_mismatch(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "same.txt").write_text("one", encoding="utf-8")
    (dst / "same.txt").write_text("much longer content", encoding="utf-8")

    parsed = _scan_local(src, dst)

    assert parsed.local_only == []
    assert parsed.remote_only == []
    assert parsed.size_mismatches == [SizeMismatch("same.txt", 3)]


@requires_rsync
def test_real_rsync_remote_larger_file_is_a_size_mismatch(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "f.bin").write_bytes(b"abc")
    (dst / "f.bin").write_bytes(b"abcdefghij")

    parsed = _scan_local(src, dst)

    assert parsed.size_mismatches == [SizeMismatch("f.bin", 3)]


@requires_rsync
def test_real_rsync_same_size_content_difference_is_ignored(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "same.txt").write_text("one", encoding="utf-8")
    (dst / "same.txt").write_text("two", encoding="utf-8")

    parsed = _scan_local(src, dst)

    assert parsed == Differences()


@requires_rsync
def test_real_rsync_zero_length_mismatch(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "empty.bin").write_bytes(b"")
    (dst / "empty.bin").write_bytes(b"x")

    parsed = _scan_local(src, dst)

    assert parsed.size_mismatches == [SizeMismatch("empty.bin", 0)]


@requires_rsync
def test_real_rsync_size_mismatch_with_spaces_and_unicode(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "café file.bin").write_bytes(b"x" * 10)
    (dst / "café file.bin").write_bytes(b"x" * 3)

    parsed = _scan_local(src, dst)

    assert parsed.size_mismatches == [SizeMismatch("café file.bin", 10)]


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
    assert Entry("café/日本.txt", "file", 1) in parsed.local_only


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


@requires_rsync
def test_real_rsync_size_mismatch_and_partial_copy_end_to_end(tmp_path):
    from htpc_sync.operations import copy_commands
    from htpc_sync.scan import fill_size_mismatches

    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()

    content = b"0123456789abcdef" * 1024
    (src / "complete.bin").write_bytes(b"done")
    (src / "missing.bin").write_bytes(b"new")
    (src / "part.bin").write_bytes(content)
    (src / "larger.bin").write_bytes(b"abc")
    (dst / "complete.bin").write_bytes(b"done")
    (dst / "part.bin").write_bytes(content[:5000])
    (dst / "larger.bin").write_bytes(b"abcdefghij")

    parsed = _scan_local(src, dst)
    assert [entry.path for entry in parsed.local_only] == ["missing.bin"]
    assert {m.path for m in parsed.size_mismatches} == {
        "larger.bin",
        "part.bin",
    }

    def local_sizes(paths):
        found = {}
        for path in paths:
            target = dst / path
            found[path] = target.stat().st_size if target.is_file() else None
        return found

    filled = fill_size_mismatches(parsed, local_sizes)
    by_path = {candidate.path: candidate for candidate in filled.copy_candidates}
    assert set(by_path) == {"larger.bin", "missing.bin", "part.bin"}
    assert by_path["part.bin"].remote_size == 5000
    assert by_path["larger.bin"].remote_size == 10
    assert by_path["missing.bin"].reason == "missing"
    assert by_path["part.bin"].reason == "size"

    commands = copy_commands(
        str(dst), SshOptions(), filled.copy_candidates, []
    )
    for command in commands:
        completed = subprocess.run(
            command,
            cwd=str(src),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert completed.returncode == 0, completed.stderr

    assert (dst / "missing.bin").read_bytes() == b"new"
    assert (dst / "part.bin").read_bytes() == content
    assert (dst / "larger.bin").read_bytes() == b"abc"
    assert _scan_local(src, dst) == Differences()
