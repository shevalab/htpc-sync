# tests/test_validation.py
import pytest

from htpc_sync.model import HostSpec
from htpc_sync.validation import (
    ValidationError,
    absolute_remote_path,
    normalize_remote_root,
    parse_host_spec,
    validate_relative_path,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("vadim@htpc:/srv/media", HostSpec("htpc", "vadim", "/srv/media")),
        ("htpc:/srv/media", HostSpec("htpc", None, "/srv/media")),
        ("[::1]:/path", HostSpec("::1", None, "/path")),
        ("user@[::1]:/path", HostSpec("::1", "user", "/path")),
        ("vadim@htpc:~/x", HostSpec("htpc", "vadim", "~/x")),
        ("vadim@htpc:~", HostSpec("htpc", "vadim", "~")),
    ],
)
def test_parse_host_spec(text, expected):
    assert parse_host_spec(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "htpc", ":/x", "htpc:", "user@:/x", "htpc:relative", "[::1:/x"],
)
def test_parse_host_spec_rejects_bad_input(text):
    with pytest.raises(ValidationError):
        parse_host_spec(text)


@pytest.mark.parametrize(
    "text",
    [
        "us er@host:/path",
        " user@host:/path",
        "user\tname@host:/path",
        "user\n@host:/path",
        "user@ho st:/path",
        "user@\thost:/path",
        "user@host\n:/path",
        "user:pass@host:/path",
    ],
)
def test_parse_host_spec_rejects_unsafe_characters(text):
    with pytest.raises(ValidationError):
        parse_host_spec(text)


@pytest.mark.parametrize(
    "path,expected",
    [
        ("a/b", "a/b"),
        ("a/", "a"),
        ("./a", "a"),
        ("a//b", "a/b"),
        ("café/日本.mkv", "café/日本.mkv"),
    ],
)
def test_validate_relative_path_normalizes(path, expected):
    assert validate_relative_path(path) == expected


@pytest.mark.parametrize(
    "path", ["", ".", "/abs", "../x", "a/../b", "a\x00b", "a\nb"]
)
def test_validate_relative_path_rejects(path):
    with pytest.raises(ValidationError):
        validate_relative_path(path)


def test_absolute_remote_path_joins():
    assert absolute_remote_path("/srv/media", "dir/a") == "/srv/media/dir/a"


def test_absolute_remote_path_rejects_slash_root():
    with pytest.raises(ValidationError):
        absolute_remote_path("/", "a")


@pytest.mark.parametrize(
    "path", ["/", "//", "///", "/.", "/..", "/srv/../..", "/srv/./.."]
)
def test_absolute_remote_path_rejects_roots_that_normalize_to_slash(path):
    with pytest.raises(ValidationError):
        absolute_remote_path(path, "a")


def test_normalize_remote_root_returns_canonical_path():
    assert normalize_remote_root("/srv/media") == "/srv/media"
    assert normalize_remote_root("/srv/./media") == "/srv/media"
    assert normalize_remote_root("/srv/music/../media") == "/srv/media"
    assert normalize_remote_root("//srv/media") == "/srv/media"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "relative",
        "~",
        "~/media",
        "/",
        "//",
        "///",
        "/.",
        "/..",
        "/srv/../..",
    ],
)
def test_normalize_remote_root_rejects_unsafe_roots(path):
    with pytest.raises(ValidationError):
        normalize_remote_root(path)
