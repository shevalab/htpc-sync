import os

from htpc_sync.model import (
    CopyCandidate,
    Differences,
    Entry,
    HostSpec,
    SizeMismatch,
)


def test_entry_display_appends_slash_for_dirs():
    assert Entry("media", "dir").display() == "media/"
    assert Entry("movie.mkv", "file").display() == "movie.mkv"


def test_host_spec_target_includes_user_when_present():
    assert HostSpec("htpc", "vadim", "/srv").target == "vadim@htpc"
    assert HostSpec("htpc", None, "/srv").target == "htpc"


def test_differences_empty_only_when_both_lists_are_empty():
    assert Differences().empty is True
    assert Differences(remote_only=[Entry("a", "file")]).empty is False
    assert Differences(local_only=[Entry("b", "dir")]).empty is False
    assert Differences(size_mismatches=[SizeMismatch("c", 1)]).empty is False


def test_copy_candidates_merge_missing_and_size_in_path_order():
    differences = Differences(
        local_only=[Entry("b.bin", "file", 10), Entry("a", "dir")],
        size_mismatches=[SizeMismatch("c.bin", 10, 3)],
    )

    assert differences.copy_candidates == [
        CopyCandidate("a", "dir", None, None, "missing"),
        CopyCandidate("b.bin", "file", 10, None, "missing"),
        CopyCandidate("c.bin", "file", 10, 3, "size"),
    ]


def test_copy_candidate_display_appends_slash_for_dirs():
    candidate = CopyCandidate("d", "dir", None, None, "missing")
    assert candidate.display() == "d/"
