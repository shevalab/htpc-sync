# tests/test_selection.py
import pytest

from htpc_sync.model import Entry
from htpc_sync.selection import (
    QuitRequested,
    SelectionError,
    parse_selection,
    prune_nested,
    select_entries,
)


def test_parse_selection_blank_skips():
    assert parse_selection("  ", 3) is None


def test_parse_selection_all():
    assert parse_selection("ALL", 3) == [1, 2, 3]


def test_parse_selection_commas_spaces_and_duplicates():
    assert parse_selection(" 3, 1  3 ", 3) == [3, 1]


def test_parse_selection_quit():
    with pytest.raises(QuitRequested):
        parse_selection("q", 2)
    with pytest.raises(QuitRequested):
        parse_selection("quit", 2)


@pytest.mark.parametrize(
    "text", ["0", "4", "x", "1 x", "-1", "1.5"]
)
def test_parse_selection_rejects_invalid_tokens(text):
    with pytest.raises(SelectionError):
        parse_selection(text, 3)


def test_select_entries_maps_one_based_numbers():
    entries = [Entry("a", "file"), Entry("b", "dir")]
    assert select_entries(entries, [2, 1]) == [entries[1], entries[0]]


def test_prune_nested_drops_children_of_selected_dirs():
    entries = [
        Entry("a", "dir"),
        Entry("a/b", "file"),
        Entry("a/b/c", "file"),
        Entry("z", "file"),
    ]
    assert prune_nested(entries) == [Entry("a", "dir"), Entry("z", "file")]


def test_prune_nested_keeps_file_with_similar_prefix():
    entries = [Entry("a", "dir"), Entry("ab", "file")]
    assert prune_nested(entries) == entries
