from __future__ import annotations

import os
from typing import Dict, Iterable, List, Optional, Sequence

from .model import Differences, Entry, HostSpec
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
        "--out-format=%i %n",
        "--protect-args",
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


def parse_itemized(lines: Iterable[str]) -> Differences:
    remote: Dict[str, Entry] = {}
    local: Dict[str, Entry] = {}

    for raw in lines:
        line = raw.rstrip("\r\n")
        if len(line) < 13 or line[11] != " ":
            continue
        code = line[:11]
        raw_path = line[12:]
        is_deletion = code.startswith("*deleting")
        if not is_deletion and code[2:11] != "+++++++++":
            continue

        is_dir = raw_path.endswith("/")
        path = raw_path.rstrip("/")
        if path in ("", "."):
            continue

        if is_deletion:
            bucket = remote
        else:
            bucket = local

        if is_dir or (not is_deletion and code[1] == "d"):
            kind = "dir"
        else:
            kind = "file"
        bucket[path] = Entry(path=path, kind=kind)

    _mark_ancestors(remote)
    _mark_ancestors(local)

    conflict_paths = sorted(
        set(remote) & set(local), key=os.fsencode
    )
    all_paths = set(remote) | set(local)
    drop = set()
    for conflict in conflict_paths:
        drop.add(conflict)
        prefix = conflict + "/"
        drop.update(
            path for path in all_paths if path.startswith(prefix)
        )
    for path in drop:
        remote.pop(path, None)
        local.pop(path, None)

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
        conflicts=reported_conflicts,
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
        raise ScanError(message or "rsync scan failed")
    text = result.stdout.decode("utf-8", "surrogateescape")
    return parse_itemized(text.splitlines())
