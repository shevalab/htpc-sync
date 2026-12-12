from htpc_sync.model import Differences, Entry, HostSpec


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
