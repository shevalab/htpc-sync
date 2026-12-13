# Size Comparison and Resumable Copies Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend `htpc-sync` so same-named regular files with different sizes are reported as differences and an interrupted copy resumes with rsync's delta algorithm instead of restarting the file.

**Architecture:** The scan switches its itemize format to carry `%l` (sender size). The pure parser records local-only file sizes and size-mismatch candidates; a batched read-only ssh probe fills the remote size. The CLI merges local-only entries and size mismatches into one ordered copy-candidate list and keeps the delete list presence-only. Copy commands add `--partial` so the next run resumes the kept partial file.

**Tech Stack:** Python 3.9+ standard library, pytest, local OpenSSH client, `rsync` on both ends, POSIX `sh` on the remote.

**Spec:** `docs/superpowers/specs/2026-12-13-size-and-resume-design.md`

## Global Constraints

- Runtime: Python 3.9+; standard library only. Dev dependency: pytest.
- Transport: local `ssh` + `rsync` on both ends; POSIX `sh` on the remote. No paramiko, no sshpass.
- A password is never passed on the command line; ssh itself prompts when needed.
- Comparison is by relative path and, for **regular files only**, by size. Directories, symlinks and hardlinks are not size-compared.
- Same-size files with different content are still considered synced. No checksums.
- The scan command always contains `-n` and `--delete`; the scan and both probes never modify either tree.
- Copy commands add `--partial` to `-a --progress --human-readable --relative --protect-args`; they never use `--append` or `--append-verify`.
- Excluded folders are one shared list of literal relative folder paths, anchored to each root, applied to both sides. They are never scanned, compared, copied, or deleted.
- Remote root `/` is refused. Every shell-executed path is its own argv element or `shlex.quote`d; `--` precedes path operands.
- Deterministic ordering uses `os.fsencode`.
- Exit codes: `0` success, `1` fatal runtime error, `2` usage error, `130` Ctrl-C.
- This plan supersedes the presence-only and no-`--partial` constraints in `docs/superpowers/plans/2026-12-12-htpc-sync.md`.

## Review Focus

- **Zero-byte files and deletion sizes:** a real `0` size must format and compare as a size, and the `0` on a `*deleting` line must never become a file size. Pinned in Task 1 (formatter later, model), Task 2 (parser), and Task 3 (probe).
- **Spaces and Unicode in a size-mismatch path:** the new `%i %l %n` line must keep the path intact after the size field. Pinned in Task 2 (parser and real rsync).
- **A remote path that disappears or is unreadable during the size probe:** it must become `remote_size=None` ("remote size unknown"), not a fatal probe error, and the file must remain copyable. Pinned in Task 3 and Task 4.
- **A file-vs-directory type conflict:** rsync itemizes it as a new path, so it must stay a conflict and never enter the size-mismatch set. Pinned in Task 2.
- **A type conflict elsewhere in the tree:** `detect_type_conflicts` rebuilds `Differences`, so it must carry unrelated size mismatches forward. Pinned in Task 2.
- **An interrupted folder copy:** a partial file and missing siblings must both appear in one candidate list and be copied by one `all` selection. Pinned in Task 8.

## Starting State

The working tree currently has uncommitted "delivery review" changes (prompt names, version 0.3.0, README, a version test that still expects 0.1.0). The suite is red on that one assertion. Task 0 commits that work as its own change and makes the suite green before the feature work begins. Do not mix those changes into feature commits.

## File Structure

```
htpc_sync/
  model.py         # Entry(size), SizeMismatch, CopyCandidate, Differences.copy_candidates
  scan.py          # %i %l %n parsing, size mismatches, fill_size_mismatches()
  remote.py        # probe_remote_sizes(), size probe script
  operations.py    # copy argv gains --partial
  selection.py     # accepts Entry or CopyCandidate (PathEntry)
  cli.py           # Needs copy list, size formatting, session wiring
tests/
  test_model.py
  test_scan.py
  test_remote.py
  test_operations.py
  test_cli.py
README.md
pyproject.toml
htpc_sync/__init__.py
```

Each module keeps its current responsibility. `cli.py` remains the only module that prompts or prints session text.

---

### Task 0: Commit the delivery-review baseline

**Files:**
- Modify: `tests/test_cli.py:13`
- Commit the existing changes in: `README.md`, `htpc_sync/__init__.py`, `htpc_sync/cli.py`, `pyproject.toml`, `tests/test_cli.py`

**Interfaces:**
- Consumes: nothing.
- Produces: a clean, green baseline; `__version__ == "0.3.0"` and the version test agrees.

- [ ] **Step 1: Fix the stale version assertion**

`tests/test_cli.py` currently expects `0.1.0` while the package is `0.3.0`.

```python
# tests/test_cli.py
def test_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "htpc-sync 0.3.0" in capsys.readouterr().out
```

- [ ] **Step 2: Run the full suite and confirm it is green**

Run: `python -m pytest -q`
Expected: `155 passed`.

- [ ] **Step 3: Commit the existing delivery-review work**

```bash
git add README.md htpc_sync/__init__.py htpc_sync/cli.py pyproject.toml tests/test_cli.py
git commit -m "fix: name selection prompts and bump version to 0.3.0"
```

---

### Task 1: Model types and the unified copy-candidate view

**Files:**
- Modify: `htpc_sync/model.py`
- Test: `tests/test_model.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `Entry(path: str, kind: Kind = "file", size: Optional[int] = None)`
  - `SizeMismatch(path: str, local_size: int, remote_size: Optional[int] = None)`
  - `CopyCandidate(path: str, kind: Kind, local_size: Optional[int], remote_size: Optional[int], reason: Literal["missing", "size"])`
  - `PathEntry = Union[Entry, CopyCandidate]`
  - `Differences.size_mismatches: List[SizeMismatch]`
  - `Differences.copy_candidates -> List[CopyCandidate]`
  - `Differences.empty` is true only when `remote_only` and `copy_candidates` are both empty.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_model.py`:

```python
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
    assert (
        Differences(size_mismatches=[SizeMismatch("c", 1)]).empty is False
    )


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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_model.py -q`
Expected: FAIL with `ImportError: cannot import name 'CopyCandidate'` or `TypeError` for the new fields.

- [ ] **Step 3: Implement the model**

Replace `htpc_sync/model.py` with:

```python
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Literal, Optional, Union

Kind = Literal["file", "dir"]
Reason = Literal["missing", "size"]


@dataclass(frozen=True)
class Entry:
    path: str
    kind: Kind = "file"
    size: Optional[int] = None

    @property
    def is_dir(self) -> bool:
        return self.kind == "dir"

    def display(self) -> str:
        return self.path + "/" if self.is_dir else self.path


@dataclass(frozen=True)
class SizeMismatch:
    path: str
    local_size: int
    remote_size: Optional[int] = None


@dataclass(frozen=True)
class CopyCandidate:
    path: str
    kind: Kind
    local_size: Optional[int]
    remote_size: Optional[int]
    reason: Reason

    @property
    def is_dir(self) -> bool:
        return self.kind == "dir"

    def display(self) -> str:
        return self.path + "/" if self.is_dir else self.path


@dataclass(frozen=True)
class HostSpec:
    host: str
    user: Optional[str]
    remote_path: str

    @property
    def target(self) -> str:
        return f"{self.user}@{self.host}" if self.user else self.host


PathEntry = Union[Entry, CopyCandidate]


@dataclass
class Differences:
    remote_only: List[Entry] = field(default_factory=list)
    local_only: List[Entry] = field(default_factory=list)
    size_mismatches: List[SizeMismatch] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)

    @property
    def copy_candidates(self) -> List[CopyCandidate]:
        candidates = [
            CopyCandidate(
                path=entry.path,
                kind=entry.kind,
                local_size=entry.size,
                remote_size=None,
                reason="missing",
            )
            for entry in self.local_only
        ]
        candidates.extend(
            CopyCandidate(
                path=mismatch.path,
                kind="file",
                local_size=mismatch.local_size,
                remote_size=mismatch.remote_size,
                reason="size",
            )
            for mismatch in self.size_mismatches
        )
        return sorted(candidates, key=lambda item: os.fsencode(item.path))

    @property
    def empty(self) -> bool:
        return not self.remote_only and not self.copy_candidates
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_model.py -q`
Expected: `5 passed`.

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/model.py tests/test_model.py
git commit -m "feat: model size mismatches and unified copy candidates"
```

---

### Task 2: Scan format and size-mismatch parsing

**Files:**
- Modify: `htpc_sync/scan.py`
- Test: `tests/test_scan.py`

**Interfaces:**
- Consumes: `Entry(size=...)`, `SizeMismatch`, `Differences.size_mismatches` from Task 1.
- Produces: `build_scan_argv(...)` emits `--out-format=%i %l %n`; `parse_itemized(lines) -> Differences` records local file sizes and size mismatches.

- [ ] **Step 1: Update the failing tests to the new line format**

Replace these functions in `tests/test_scan.py` with the versions below. The line format is now `<11-char code> <size> <path>`.

Functions being replaced (delete the old body; delete the whole old function when its name changed):

- `test_build_scan_argv_is_always_dry_run_with_delete`
- `test_parse_new_file_directory_and_symlink`
- `test_parse_deletions_and_ancestor_fallback`
- `test_parse_type_conflict_drops_descendants_and_reports_once`
- `test_parse_rejects_unrecognized_output`
- `test_parse_ignores_modified_totals_and_root_entries` — renamed to `test_parse_ignores_time_and_permission_changes`
- the old bottom-of-file `test_parse_hardlink_itemized_line_is_local_only`
- the old bottom-of-file `test_real_rsync_same_named_content_difference_is_ignored`

```python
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


def test_parse_ignores_time_and_permission_changes():
    parsed = parse_itemized(
        [
            ">f..t...... 7 changed.txt",
            ">f...p..... 7 chmod.txt",
            ".d..t...... 40 dir/",
            "sent 1 bytes  received 2 bytes",
            "cd+++++++++ 40 ./",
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
```

The hardlink test above replaces the existing
`test_parse_hardlink_itemized_line_is_local_only` near the bottom of
`tests/test_scan.py` (its line still uses the old no-size format); do not keep
both.

Also update `test_scan_decodes_output_and_sets_c_locale`:

```python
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
```

Add the imports at the top of `tests/test_scan.py`:

```python
from htpc_sync.model import Differences, Entry, HostSpec, SizeMismatch
```

Add these real-rsync tests and update the two existing expectations described below:

```python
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
```

In `test_real_rsync_output_round_trips_through_parser`, replace the two
expected lists with:

```python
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
```

In `test_real_rsync_excludes_are_anchored_and_apply_to_both_sides`, change the
last two membership assertions to:

```python
    assert Entry("sub/cache", "dir") in parsed.local_only
    assert Entry("sub/cache/keep.bin", "file", 1) in parsed.local_only
```

In `test_real_rsync_unicode_names_survive_c_locale`, change the two
assertions to:

```python
    assert Entry("café", "dir") in parsed.local_only
    assert Entry("café/日本.txt", "file", 1) in parsed.local_only
```

Delete the old `test_real_rsync_same_named_content_difference_is_ignored`;
it is replaced by the two tests above.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_scan.py -q`
Expected: FAIL because the scan still emits `%i %n` and the parser has no size field.

- [ ] **Step 3: Implement the scan format and parser**

In `htpc_sync/scan.py`, change the argv block in `build_scan_argv` to:

```python
    argv += [
        "-a",
        "-n",
        "--delete",
        "--out-format=%i %l %n",
        "--protect-args",
        "--8-bit-output",
    ]
```

Replace `parse_itemized` with:

```python
def parse_itemized(lines: Iterable[str]) -> Differences:
    remote: Dict[str, Entry] = {}
    local: Dict[str, Entry] = {}
    mismatches: Dict[str, SizeMismatch] = {}
    unexpected: List[str] = []

    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        if len(line) < 12 or line[11] != " ":
            if line.startswith(_IGNORED_OUTPUT_PREFIXES):
                continue
            unexpected.append(line)
            continue
        code = line[:11]
        if not _looks_itemized(code):
            if line.startswith(_IGNORED_OUTPUT_PREFIXES):
                continue
            unexpected.append(line)
            continue
        size_text, separator, raw_path = line[12:].partition(" ")
        if not separator or not size_text.isdecimal():
            unexpected.append(line)
            continue
        size = int(size_text)
        is_deletion = code.startswith("*deleting")
        is_new = not is_deletion and code[2:11] == "+++++++++"
        is_hardlink = code[0] == "h"
        if not is_deletion and not is_new:
            if code[1] == "f" and code[3] == "s" and not is_hardlink:
                path = raw_path.rstrip("/")
                if path not in ("", "."):
                    mismatches[path] = SizeMismatch(
                        path=path, local_size=size
                    )
            continue

        is_dir = raw_path.endswith("/") or (
            not is_deletion and code[1] == "d"
        )
        path = raw_path.rstrip("/")
        if path in ("", "."):
            continue

        if is_deletion:
            bucket = remote
            entry_size = None
        else:
            bucket = local
            entry_size = (
                size
                if code[1] == "f" and not is_dir and not is_hardlink
                else None
            )
        bucket[path] = Entry(
            path=path,
            kind="dir" if is_dir else "file",
            size=entry_size,
        )

    if unexpected:
        shown = "; ".join(repr(line) for line in unexpected[:5])
        raise ScanError(f"unexpected scan output: {shown}")

    _mark_ancestors(remote)
    _mark_ancestors(local)

    conflict_paths = sorted(set(remote) & set(local), key=os.fsencode)
    all_paths = set(remote) | set(local) | set(mismatches)
    drop = set()
    for conflict in conflict_paths:
        drop.add(conflict)
        prefix = conflict + "/"
        drop.update(path for path in all_paths if path.startswith(prefix))
    for path in drop:
        remote.pop(path, None)
        local.pop(path, None)
        mismatches.pop(path, None)

    reported_conflicts = [
        conflict
        for conflict in conflict_paths
        if not any(
            conflict != other and conflict.startswith(other + "/")
            for other in conflict_paths
        )
    ]

    return Differences(
        remote_only=sorted(
            remote.values(), key=lambda entry: os.fsencode(entry.path)
        ),
        local_only=sorted(
            local.values(), key=lambda entry: os.fsencode(entry.path)
        ),
        size_mismatches=sorted(
            mismatches.values(), key=lambda item: os.fsencode(item.path)
        ),
        conflicts=reported_conflicts,
    )
```

Update the model import at the top of `htpc_sync/scan.py`:

```python
from .model import Differences, Entry, HostSpec, SizeMismatch
```

`detect_type_conflicts` rebuilds a `Differences` when it finds a conflict, so it
must carry the size mismatches through (filtered by the same `keep` rule) or a
single file/directory conflict would silently discard every size difference:

```python
    return Differences(
        remote_only=[
            entry for entry in differences.remote_only if keep(entry.path)
        ],
        local_only=[
            entry for entry in differences.local_only if keep(entry.path)
        ],
        size_mismatches=[
            mismatch
            for mismatch in differences.size_mismatches
            if keep(mismatch.path)
        ],
        conflicts=sorted(conflicts, key=os.fsencode),
    )
```

The `not conflicts` early return already preserves the original object, so no
change is needed on that path.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_scan.py -q`
Expected: all scan tests pass (real-rsync tests run because rsync is installed; otherwise they are skipped).

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/scan.py tests/test_scan.py
git commit -m "feat: parse file sizes and size mismatches from the scan"
```

---

### Task 3: Remote size probe

**Files:**
- Modify: `htpc_sync/remote.py`
- Test: `tests/test_remote.py`

**Interfaces:**
- Consumes: `HostSpec`, `SshOptions`, a `CommandRunner`.
- Produces: `probe_remote_sizes(spec: HostSpec, relative_paths: Sequence[str], ssh: SshOptions, runner, batch_size: int = 200) -> Dict[str, Optional[int]]`. A missing, unreadable, directory, or symlink path maps to `None`; a regular file maps to its byte size (including `0`).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_remote.py` (and add `probe_remote_sizes` to the import from `htpc_sync.remote`):

```python
def test_probe_remote_sizes_reports_sizes_and_unknowns():
    runner = FakeRunner([CommandResult(0, b"12\n?\n0\n")])
    sizes = probe_remote_sizes(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner
    )
    assert sizes == {"a": 12, "b": None, "c": 0}
    command = runner.calls[0][0][-1]
    assert command.startswith("for p in ")
    assert "wc -c" in command
    assert "/srv/a" in command


def test_probe_remote_sizes_runs_in_a_real_shell(tmp_path):
    (tmp_path / "file").write_bytes(b"hello")
    (tmp_path / "dir").mkdir()
    os.symlink(tmp_path / "file", tmp_path / "link")

    class ShellRunner:
        def run(self, argv, cwd=None, capture=True, env=None):
            completed = subprocess.run(
                ["sh", "-c", argv[-1]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            return CommandResult(
                completed.returncode, completed.stdout, completed.stderr
            )

    sizes = probe_remote_sizes(
        _spec(str(tmp_path)),
        ["file", "dir", "link", "missing"],
        SshOptions(),
        ShellRunner(),
    )
    assert sizes == {
        "file": 5,
        "dir": None,
        "link": None,
        "missing": None,
    }


def test_probe_remote_sizes_batches_commands():
    runner = FakeRunner(
        [CommandResult(0, b"1\n2\n"), CommandResult(0, b"3\n")]
    )
    sizes = probe_remote_sizes(
        _spec("/srv"), ["a", "b", "c"], SshOptions(), runner, batch_size=2
    )
    assert sizes == {"a": 1, "b": 2, "c": 3}
    assert len(runner.calls) == 2


def test_probe_remote_sizes_rejects_short_output():
    runner = FakeRunner([CommandResult(0, b"12\n")])
    with pytest.raises(RemoteError, match="unexpected"):
        probe_remote_sizes(_spec("/srv"), ["a", "b"], SshOptions(), runner)


def test_probe_remote_sizes_rejects_bad_output():
    runner = FakeRunner([CommandResult(0, b"abc\n")])
    with pytest.raises(RemoteError, match="unexpected"):
        probe_remote_sizes(_spec("/srv"), ["a"], SshOptions(), runner)


def test_probe_remote_sizes_failure_raises():
    runner = FakeRunner([CommandResult(255, b"", b"connection refused")])
    with pytest.raises(RemoteError, match="connection refused"):
        probe_remote_sizes(_spec("/srv"), ["a"], SshOptions(), runner)


def test_probe_remote_sizes_empty_paths_makes_no_call():
    runner = FakeRunner([])
    assert probe_remote_sizes(
        _spec("/srv"), [], SshOptions(), runner
    ) == {}
    assert runner.calls == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_remote.py -q`
Expected: FAIL with `ImportError: cannot import name 'probe_remote_sizes'`.

- [ ] **Step 3: Implement the probe**

Add to `htpc_sync/remote.py`, next to the type probe:

```python
def _size_probe_script(paths: Sequence[str]) -> str:
    quoted = " ".join(shlex.quote(path) for path in paths)
    return (
        f"for p in {quoted}; do "
        'if [ -f "$p" ] && [ ! -L "$p" ]; then '
        's=$(wc -c < "$p" 2>/dev/null) || s="?"; '
        'printf "%s\\n" "$s"; '
        'else printf "?\\n"; fi; done'
    )


def probe_remote_sizes(
    spec: HostSpec,
    relative_paths: Sequence[str],
    ssh: SshOptions,
    runner,
    batch_size: int = 200,
) -> Dict[str, Optional[int]]:
    """Report the remote byte size of each regular-file path.

    A missing, unreadable, directory, or symlink path maps to ``None``.
    """
    from . import validation

    found: Dict[str, Optional[int]] = {}
    paths = list(relative_paths)
    if not paths:
        return found
    for start in range(0, len(paths), batch_size):
        chunk = paths[start : start + batch_size]
        absolute = [
            validation.absolute_remote_path(spec.remote_path, path)
            for path in chunk
        ]
        result = runner.run(
            ssh.ssh_argv(spec.target, _size_probe_script(absolute))
        )
        if result.returncode != 0:
            raise RemoteError(
                "could not inspect remote file sizes: "
                + _decode(result.stderr).strip()
            )
        lines = _decode(result.stdout).splitlines()
        if len(lines) != len(chunk):
            raise RemoteError(
                "unexpected output while inspecting remote file sizes"
            )
        for path, line in zip(chunk, lines):
            text = line.strip()
            if text == "?":
                found[path] = None
            elif text.isdecimal():
                found[path] = int(text)
            else:
                raise RemoteError(
                    "unexpected output while inspecting remote file sizes: "
                    f"{text!r}"
                )
    return found
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_remote.py -q`
Expected: all remote tests pass.

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/remote.py tests/test_remote.py
git commit -m "feat: probe remote file sizes over ssh"
```

---

### Task 4: Fill remote sizes into the differences

**Files:**
- Modify: `htpc_sync/scan.py`
- Test: `tests/test_scan.py`

**Interfaces:**
- Consumes: `Differences.size_mismatches`, `SizeMismatch` from Task 1; `probe_remote_sizes` from Task 3 is passed in by the caller.
- Produces: `fill_size_mismatches(differences: Differences, probe: Callable[[Sequence[str]], Mapping[str, Optional[int]]]) -> Differences`. It probes only when mismatches exist; a path absent from the probe result gets `remote_size=None`; other lists are preserved; the same object is returned when there is nothing to fill.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_scan.py` (add `fill_size_mismatches` to the scan import):

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_scan.py::test_fill_size_mismatches_sets_remote_sizes -q`
Expected: FAIL with `ImportError` or `NameError`.

- [ ] **Step 3: Implement the helper**

Add to `htpc_sync/scan.py` after `parse_itemized`:

```python
def fill_size_mismatches(
    differences: Differences,
    probe: Callable[[Sequence[str]], Mapping[str, Optional[int]]],
) -> Differences:
    """Fill remote sizes for size mismatches, probing only when needed."""
    if not differences.size_mismatches:
        return differences
    paths = [mismatch.path for mismatch in differences.size_mismatches]
    sizes = probe(paths)
    return Differences(
        remote_only=differences.remote_only,
        local_only=differences.local_only,
        size_mismatches=[
            SizeMismatch(
                path=mismatch.path,
                local_size=mismatch.local_size,
                remote_size=sizes.get(mismatch.path),
            )
            for mismatch in differences.size_mismatches
        ],
        conflicts=differences.conflicts,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_scan.py -q`
Expected: all scan tests pass.

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/scan.py tests/test_scan.py
git commit -m "feat: fill remote sizes for size mismatches"
```

---

### Task 5: Resume copies with `--partial`

**Files:**
- Modify: `htpc_sync/operations.py`
- Modify: `htpc_sync/selection.py`
- Test: `tests/test_operations.py`

**Interfaces:**
- Consumes: `PathEntry = Union[Entry, CopyCandidate]` from Task 1.
- Produces: `copy_commands(entries: Sequence[PathEntry], ...)` with `--partial` in every batch; `selection.select_entries` and `selection.prune_nested` accept `Sequence[PathEntry]`.

- [ ] **Step 1: Update the failing test and add a resume test**

In `tests/test_operations.py`, rename
`test_copy_commands_use_relative_sources_excludes_and_no_partial` to
`test_copy_commands_use_relative_sources_excludes_and_partial` and replace
its argv prefix assertion and the no-partial assertion:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_operations.py -q`
Expected: FAIL because `--partial` is missing from the copy argv.

- [ ] **Step 3: Implement `--partial` and the `PathEntry` types**

In `htpc_sync/operations.py`, update the model import:

```python
from .model import Entry, HostSpec, PathEntry
```

Change the `copy_commands` signature to:

```python
def copy_commands(
    destination: str,
    ssh: SshOptions,
    entries: Sequence[PathEntry],
    exclude_rules: Sequence[str],
    batch_size: int = 100,
    rsync_path: Optional[str] = None,
) -> List[List[str]]:
```

Add `--partial` in the argv block:

```python
        argv += [
            "-a",
            "--partial",
            "--progress",
            "--human-readable",
            "--relative",
            "--protect-args",
        ]
```

In `htpc_sync/selection.py`, replace the model import:

```python
from .model import PathEntry
```

Then update the two signatures:

```python
def select_entries(
    entries: Sequence[PathEntry], numbers: Sequence[int]
) -> List[PathEntry]:
    return [entries[number - 1] for number in numbers]


def prune_nested(entries: Sequence[PathEntry]) -> List[PathEntry]:
    directory_paths = {
        entry.path for entry in entries if entry.kind == "dir"
    }
    kept: List[PathEntry] = []
    for entry in entries:
        if any(
            entry.path != directory
            and entry.path.startswith(directory + "/")
            for directory in directory_paths
        ):
            continue
        kept.append(entry)
    return kept
```

`selection.py` no longer needs `Entry`; `QuitRequested` and `SelectionError` stay as they are.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_operations.py tests/test_selection.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/operations.py htpc_sync/selection.py tests/test_operations.py
git commit -m "feat: keep partial files so copies can resume"
```

---

### Task 6: CLI unified Needs copy list and wiring

**Files:**
- Modify: `htpc_sync/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `Differences.copy_candidates`, `CopyCandidate`, `PathEntry`; `fill_size_mismatches`; `probe_remote_sizes`.
- Produces:
  - `format_size(size: Optional[int]) -> str`
  - `describe_candidate(candidate: CopyCandidate) -> str`
  - `show_copy_list(candidates: Sequence[CopyCandidate]) -> None`
  - `run_session` fills remote sizes, shows the unified list, and prompts once over all candidates.
  - `execute_copy` accepts `Sequence[PathEntry]`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_cli.py` (update the model import to include `CopyCandidate`, `SizeMismatch`, and import the new helpers):

```python
from htpc_sync.cli import (
    describe_candidate,
    format_size,
    main,
)
from htpc_sync.model import (
    CopyCandidate,
    Differences,
    Entry,
    HostSpec,
    SizeMismatch,
)


def test_format_size_boundaries():
    assert format_size(None) == "unknown"
    assert format_size(0) == "0 B"
    assert format_size(1023) == "1023 B"
    assert format_size(1024) == "1.0 KiB"
    assert format_size(1536) == "1.5 KiB"
    assert format_size(1024 ** 3) == "1.0 GiB"


def test_describe_candidate_labels():
    assert describe_candidate(
        CopyCandidate("dir", "dir", None, None, "missing")
    ) == "dir/ — missing"
    assert describe_candidate(
        CopyCandidate("new.bin", "file", 1024, None, "missing")
    ) == "new.bin — missing, 1.0 KiB"
    assert describe_candidate(
        CopyCandidate("part.bin", "file", 1024, 512, "size")
    ) == "part.bin — local 1.0 KiB, remote 512 B (resumable)"
    assert describe_candidate(
        CopyCandidate("big.bin", "file", 1024, 2048, "size")
    ) == (
        "big.bin — local 1.0 KiB, remote 2.0 KiB "
        "(remote larger; copy replaces it)"
    )
    assert describe_candidate(
        CopyCandidate("lost.bin", "file", 1024, None, "size")
    ) == "lost.bin — local 1.0 KiB, remote size unknown"


def test_session_prints_unified_copy_list(monkeypatch, capsys):
    differences = Differences(
        local_only=[Entry("new.bin", "file", 10)],
        size_mismatches=[SizeMismatch("part.bin", 10)],
    )
    monkeypatch.setattr(cli.scan, "scan", lambda *args, **kwargs: differences)
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        cli.remote,
        "probe_remote_sizes",
        lambda *args, **kwargs: {"part.bin": 3},
    )
    answers = iter(["", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert cli.run_session(_config([]), runner=None) == 0

    out = capsys.readouterr().out
    assert "Needs copy (missing on remote or size differs):" in out
    assert "new.bin — missing, 10 B" in out
    assert "part.bin — local 10 B, remote 3 B (resumable)" in out


def test_copy_dry_run_prints_partial(capsys):
    config = _config([])
    config.dry_run = True

    cli.execute_copy(
        [CopyCandidate("a", "file", 1, None, "missing")],
        config,
        runner=None,
        rsync_path=None,
    )

    assert "--partial" in capsys.readouterr().out
```

Update `test_session_copy_prompt_names_operation_and_target`:

```python
def test_session_copy_prompt_names_operation_and_target(monkeypatch):
    differences = Differences(
        remote_only=[],
        local_only=[Entry("local", "file", 1)],
        conflicts=[],
    )
    monkeypatch.setattr(cli.scan, "scan", lambda *args, **kwargs: differences)
    monkeypatch.setattr(
        cli.remote, "probe_remote_types", lambda *args, **kwargs: {}
    )
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", answer)

    assert cli.run_session(_config([]), runner=None) == 0
    assert "items to copy" in prompts[0]
    assert "htpc:/srv" in prompts[0]
```

Update `test_copy_dry_run_prints_destination_with_trailing_slash` to pass a
candidate instead of an entry:

```python
def test_copy_dry_run_prints_destination_with_trailing_slash(capsys):
    config = _config([])
    config.dry_run = True

    cli.execute_copy(
        [CopyCandidate("a", "file", 1, None, "missing")],
        config,
        runner=None,
        rsync_path=None,
    )

    assert "htpc:/srv/" in capsys.readouterr().out
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_cli.py -q`
Expected: FAIL with `ImportError: cannot import name 'describe_candidate'` and the old prompt asserting `local-only`.

- [ ] **Step 3: Implement the CLI changes**

Update the imports in `htpc_sync/cli.py`:

```python
from .model import (
    CopyCandidate,
    Differences,
    Entry,
    HostSpec,
    PathEntry,
    SizeMismatch,
)
```

`SizeMismatch` is not used directly in `cli.py`; leave it out if you prefer.
`HostSpec` and `Entry` are already used. Add `CopyCandidate` and `PathEntry`.

Add these helpers before `show_entries`:

```python
_SIZE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def format_size(size: Optional[int]) -> str:
    if size is None or size < 0:
        return "unknown"
    value = float(size)
    unit = _SIZE_UNITS[0]
    for unit in _SIZE_UNITS:
        if value < 1024 or unit == _SIZE_UNITS[-1]:
            break
        value /= 1024
    if unit == "B":
        return f"{int(value)} B"
    return f"{value:.1f} {unit}"


def describe_candidate(candidate: CopyCandidate) -> str:
    if candidate.kind == "dir":
        return f"{candidate.display()} — missing"
    local = format_size(candidate.local_size)
    if candidate.reason == "missing":
        return f"{candidate.display()} — missing, {local}"
    if candidate.remote_size is None:
        return f"{candidate.display()} — local {local}, remote size unknown"
    remote = format_size(candidate.remote_size)
    if candidate.remote_size < (candidate.local_size or 0):
        return (
            f"{candidate.display()} — local {local}, remote {remote} "
            "(resumable)"
        )
    if candidate.remote_size > (candidate.local_size or 0):
        return (
            f"{candidate.display()} — local {local}, remote {remote} "
            "(remote larger; copy replaces it)"
        )
    return f"{candidate.display()} — local {local}, remote {remote}"


def show_copy_list(candidates: Sequence[CopyCandidate]) -> None:
    print()
    print("Needs copy (missing on remote or size differs):")
    if not candidates:
        print("  (none)")
        return
    for index, candidate in enumerate(candidates, 1):
        print(f"  {index:>3}. {describe_candidate(candidate)}")
```

Replace `show_differences` with:

```python
def show_differences(
    differences: Differences, config: Config
) -> None:
    show_list(
        f"Remote-only ({config.spec.target}:{config.spec.remote_path})",
        differences.remote_only,
    )
    show_copy_list(differences.copy_candidates)
```

In `run_session`, after `detect_type_conflicts`, add:

```python
        differences = scan.fill_size_mismatches(
            differences,
            lambda paths: remote.probe_remote_sizes(
                config.spec, paths, config.ssh, runner
            ),
        )
```

Replace the local-only prompt block with:

```python
        candidates = differences.copy_candidates
        if candidates:
            if attempted:
                show_copy_list(candidates)
            selected = prompt_selection(
                candidates,
                "items to copy to "
                f"{config.spec.target}:{config.spec.remote_path}",
            )
            if selected is not None:
                attempted = True
                selected = selection.prune_nested(selected)
                execute_copy(selected, config, runner, rsync_path)
```

Change the `prompt_selection` signature to:

```python
def prompt_selection(
    entries: Sequence[PathEntry], action: str
) -> Optional[List[PathEntry]]:
```

Change the `execute_copy` signature to:

```python
def execute_copy(
    selected: Sequence[PathEntry],
    config: Config,
    runner,
    rsync_path: Optional[str],
) -> None:
```

The body of `execute_copy` is unchanged: it prints `entry.display()` and
calls `operations.copy_commands(...)`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_cli.py -q`
Expected: all CLI tests pass.

- [ ] **Step 5: Commit**

```bash
git add htpc_sync/cli.py tests/test_cli.py
git commit -m "feat: show one Needs copy list with sizes"
```

---

### Task 7: Documentation and version 0.4.0

**Files:**
- Modify: `README.md`
- Modify: `pyproject.toml`
- Modify: `htpc_sync/__init__.py`
- Modify: `tests/test_cli.py` (version assertion)

**Interfaces:**
- Consumes: the behavior implemented in Tasks 1-6.
- Produces: user documentation and `__version__ == "0.4.0"`.

- [ ] **Step 1: Update the README**

In the intro, replace the presence-only wording with:

```markdown
`htpc-sync` mirrors one local folder to a remote folder over SSH by presence
and, for regular files, by size. It scans both sides, prints a **remote-only**
list and a **Needs copy** list, then lets you delete selected remote-only items
and copy selected missing or size-different items with `rsync` progress.
Nothing changes without an explicit selection.

Same-named files count as synced when their sizes match, even when their
content differs. Folders are first-class entries: selecting one operates on its
whole tree. Paths with spaces or non-ASCII names are supported on both sides.
```

In the "A session" numbered list, replace step 3 with:

```markdown
3. For **Needs copy**, the prompt `Select items to copy to <target>:<path>`
   takes numbers or `all`, or a blank line to skip. Each line shows why it is
   there: `missing, 4.2 GiB` or `local 4.2 GiB, remote 1.2 GiB (resumable)`.
   Folders and files are copied with progress; empty directories are created and
   a file inside a missing folder creates its parents.
```

Add a new section after "A session":

```markdown
## Sizes and interrupted copies

A same-named regular file whose local and remote sizes differ appears in the
Needs copy list with both sizes. A remote file that is shorter is almost always
an aborted copy and is marked `(resumable)`. A remote file that is larger is
marked `(remote larger; copy replaces it)` and is only replaced when you select
it.

Copies run with `--partial`, so an interrupted transfer keeps the partial file
at the destination path. The next scan sees it as a size mismatch, and the next
copy resumes from it using rsync's delta algorithm. Directories, symlinks, and
hardlinks are not size-compared. Same-size files with different content are
still treated as synced; use rsync directly if you need checksum comparison.
```

In "Safety notes", replace the no-partial bullet with:

```markdown
- Copy runs with `--partial`, so an interrupted transfer keeps a partial file at
  the destination path. The size comparison reports it as a mismatch, so it
  cannot be mistaken for synced, and the next copy resumes it.
```

Change "The scan and the type probe are read-only" to "The scan, the type
probe, and the size probe are read-only".

Add a size-mismatch step to the manual smoke test after the existing step 3:

```bash
# 3b. Size mismatch and resume: make the remote copy shorter, then copy it.
printf 'abcdefghij' > ~/htpc-sync-smoke/local/resume.bin
ssh me@htpc 'printf abc > ~/htpc-sync-smoke/remote/resume.bin'
htpc-sync -n me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local
# Select resume.bin when prompted; a rerun should report it in sync.
```

- [ ] **Step 2: Bump the version**

In `pyproject.toml`:

```toml
version = "0.4.0"
description = "Manual folder mirroring over SSH with presence and size checks"
```

In `htpc_sync/__init__.py`:

```python
"""Manual folder mirroring over SSH with presence and size checks."""

__version__ = "0.4.0"
```

In `tests/test_cli.py::test_version_exits_zero`, change the assertion to:

```python
    assert "htpc-sync 0.4.0" in capsys.readouterr().out
```

- [ ] **Step 3: Run the full suite**

Run: `python -m pytest -q`
Expected: all tests pass.

- [ ] **Step 4: Commit**

```bash
git add README.md pyproject.toml htpc_sync/__init__.py tests/test_cli.py
git commit -m "docs: document size comparison and resumable copies"
```

---

### Task 8: End-to-end integration and final verification

**Files:**
- Test: `tests/test_scan.py`

**Interfaces:**
- Consumes: `parse_itemized`, `fill_size_mismatches`, `copy_commands`, `Differences`.
- Produces: one real-`rsync` test proving missing, size-mismatch, and remote-larger candidates are detected, copied together, and disappear on rescan.

- [ ] **Step 1: Write the failing end-to-end test**

Add to `tests/test_scan.py`:

```python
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
```

- [ ] **Step 2: Run the test to verify it fails for the right reason**

Run: `python -m pytest tests/test_scan.py::test_real_rsync_size_mismatch_and_partial_copy_end_to_end -q`
Expected before the implementation: FAIL because the scan does not report sizes. After Tasks 1-6 it should already pass; if it fails, fix the wiring before proceeding.

- [ ] **Step 3: Run the full suite**

Run: `python -m pytest -q`
Expected: all tests pass (real-rsync tests may skip on a machine without rsync).

- [ ] **Step 4: Check for accidental artifacts**

Run: `git status --short`
Expected: only the files you intend to commit. No `build/`, `__pycache__/`, `.pytest_cache/`, or `*.egg-info` entries (they are ignored).

- [ ] **Step 5: Commit**

```bash
git add tests/test_scan.py
git commit -m "test: cover size mismatches and resumed copies end to end"
```

---

## Final Review Checklist

- [ ] `build_scan_argv` contains `--out-format=%i %l %n`, `-n`, and `--delete`.
- [ ] A same-named regular file with a different size is in `copy_candidates` with `reason="size"`; a same-size file is not.
- [ ] Directories, symlinks, and hardlinks never produce a size mismatch.
- [ ] `detect_type_conflicts` keeps unrelated size mismatches when it removes a conflict.
- [ ] `probe_remote_sizes` returns `None` for missing/unreadable/non-regular paths and a real `0` for an empty file.
- [ ] `copy_commands` contains `--partial` exactly once and no `--append`/`--append-verify`.
- [ ] The CLI shows one `Needs copy` list and one prompt; the remote-only delete list is unchanged.
- [ ] `README.md` no longer claims presence-only comparison or no partial transfers.
- [ ] `python -m pytest -q` passes.
