from __future__ import annotations

import os
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from .model import Differences, Entry, HostSpec, SizeMismatch
from .remote import SshOptions, rsync_destination


class ScanError(RuntimeError):
    pass


def _with_trailing_slash(path: str) -> str:
    return path.rstrip("/") + "/"


def build_scan_argv(
    local_root: str,
    destination: str,
    ssh: SshOptions,
    exclude_rules: Sequence[str],
    rsync_path: Optional[str] = None,
) -> List[str]:
    argv = ["rsync"]
    if rsync_path:
        argv.append(f"--rsync-path={rsync_path}")
    argv += [
        "-a",
        "-n",
        "--delete",
        "--out-format=%i %l %n",
        "--protect-args",
        "--8-bit-output",
    ]
    argv += [f"--exclude={rule}" for rule in exclude_rules]
    argv += [
        "-e",
        ssh.rsync_ssh_arg(),
        "--",
        _with_trailing_slash(local_root),
        _with_trailing_slash(destination),
    ]
    return argv


def _mark_ancestors(entries: Dict[str, Entry]) -> None:
    for path in list(entries):
        prefix = path + "/"
        if any(
            other != path and other.startswith(prefix) for other in entries
        ):
            entries[path] = Entry(path=path, kind="dir")


_IGNORED_OUTPUT_PREFIXES = (
    "sent ",
    "total size is ",
    "total: ",
    "Number of ",
    "Literal data",
    "Matched data",
    "File list ",
    "Total bytes ",
    "skipping ",
)


def _looks_itemized(code: str) -> bool:
    if code.startswith("*deleting"):
        return True
    return (
        len(code) == 11
        and code[0] in "<>ch."
        and code[1] in "fdLDS"
    )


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

    conflict_paths = sorted(
        set(remote) & set(local), key=os.fsencode
    )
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


def detect_type_conflicts(
    differences: Differences,
    probe: Callable[[Sequence[str]], Mapping[str, Optional[str]]],
) -> Differences:
    """Remove same-named file/directory conflicts, asking ``probe`` for
    the remote kind of each untested local-only path."""
    existing = set(differences.conflicts)
    local_paths = {entry.path for entry in differences.local_only}
    candidates = []
    for entry in differences.local_only:
        if any(
            entry.path == conflict or entry.path.startswith(conflict + "/")
            for conflict in existing
        ):
            continue
        parent = entry.path.rpartition("/")[0]
        if parent and parent in local_paths:
            continue
        candidates.append(entry)

    conflicts = set(existing)
    if candidates:
        found = probe([entry.path for entry in candidates])
        for entry in candidates:
            remote_kind = found.get(entry.path)
            if remote_kind is not None and remote_kind != entry.kind:
                conflicts.add(entry.path)

    if not conflicts:
        return differences

    conflicts = {
        conflict
        for conflict in conflicts
        if not any(
            conflict != other and conflict.startswith(other + "/")
            for other in conflicts
        )
    }

    def keep(path: str) -> bool:
        return not any(
            path == conflict or path.startswith(conflict + "/")
            for conflict in conflicts
        )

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


def scan(
    local_root: str,
    spec: HostSpec,
    ssh: SshOptions,
    exclude_rules: Sequence[str],
    runner,
    rsync_path: Optional[str] = None,
) -> Differences:
    argv = build_scan_argv(
        local_root,
        _with_trailing_slash(rsync_destination(spec)),
        ssh,
        exclude_rules,
        rsync_path=rsync_path,
    )
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    result = runner.run(argv, env=env)
    if result.returncode != 0:
        message = result.stderr.decode(
            "utf-8", "surrogateescape"
        ).strip()
        lowered = message.lower()
        if result.returncode == 127 or (
            "rsync: command not found" in lowered
            or "rsync: not found" in lowered
        ):
            raise ScanError(
                "rsync is required on both ends: the remote machine could "
                "not run rsync (" + (message or "exit 127") + ")"
            )
        raise ScanError(message or "rsync scan failed")
    text = result.stdout.decode("utf-8", "surrogateescape")
    return parse_itemized(text.splitlines())
