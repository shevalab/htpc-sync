# tests/test_excludes.py
import pytest

from htpc_sync.excludes import (
    ExcludeError,
    blocking_exclude,
    contains_excluded,
    normalize_excludes,
    to_rsync_rules,
)


def test_normalize_strips_dot_slash_and_trailing_slash():
    assert normalize_excludes(["./cache/", "private//tmp/"]) == [
        "cache",
        "private/tmp",
    ]


def test_normalize_dedupes_and_drops_nested():
    assert normalize_excludes(["a", "a/b", "c", "c"]) == ["a", "c"]
    assert normalize_excludes(["a/b", "a"]) == ["a"]


@pytest.mark.parametrize(
    "value", ["", "/abs", "..", "a/../b", "a\x00", "a\nb"]
)
def test_normalize_rejects_invalid_values(value):
    with pytest.raises(ExcludeError):
        normalize_excludes([value])


def test_rsync_rules_are_anchored_and_escaped():
    assert to_rsync_rules(["cache", "a b", "star*", "q?"]) == [
        "/cache",
        "/a b",
        "/star\\*",
        "/q\\?",
    ]


def test_blocking_exclude_matches_path_or_ancestor_only():
    assert blocking_exclude("a", ["a/b"]) == "a/b"
    assert blocking_exclude("a/b", ["a/b"]) == "a/b"
    assert blocking_exclude("a", ["c"]) is None
    assert blocking_exclude("ab", ["a"]) is None


def test_contains_excluded_uses_blocking_check():
    assert contains_excluded("a", ["a/b"]) is True
    assert contains_excluded("a/b/c", ["a"]) is False
    assert contains_excluded("a", ["a/c"]) is True
