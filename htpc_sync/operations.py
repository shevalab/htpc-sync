from __future__ import annotations

import shlex
from typing import Iterable, Iterator, List, Optional, Sequence

from . import validation
from .model import Entry, HostSpec, PathEntry
from .remote import CommandResult, SshOptions


def _chunks(
    items: Sequence[str], size: int
) -> Iterator[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def delete_remote_commands(
    remote_root: str,
    entries: Sequence[Entry],
    batch_size: int = 200,
) -> List[str]:
    paths = [
        validation.absolute_remote_path(remote_root, entry.path)
        for entry in entries
    ]
    return [
        shlex.join(["rm", "-rf", "--", *batch])
        for batch in _chunks(paths, batch_size)
    ]


def delete_commands(
    spec: HostSpec,
    ssh: SshOptions,
    remote_root: str,
    entries: Sequence[Entry],
    batch_size: int = 200,
) -> List[List[str]]:
    return [
        ssh.ssh_argv(spec.target, command)
        for command in delete_remote_commands(
            remote_root, entries, batch_size
        )
    ]


def copy_commands(
    destination: str,
    ssh: SshOptions,
    entries: Sequence[PathEntry],
    exclude_rules: Sequence[str],
    batch_size: int = 100,
    rsync_path: Optional[str] = None,
) -> List[List[str]]:
    sources = [
        "./" + validation.validate_relative_path(entry.path)
        for entry in entries
    ]
    commands: List[List[str]] = []
    for batch in _chunks(sources, batch_size):
        argv = ["rsync"]
        if rsync_path:
            argv.append(f"--rsync-path={rsync_path}")
        argv += [
            "-a",
            "--partial",
            "--progress",
            "--human-readable",
            "--relative",
            "--protect-args",
        ]
        argv += [f"--exclude={rule}" for rule in exclude_rules]
        argv += [
            "-e",
            ssh.rsync_ssh_arg(),
            "--",
            *batch,
            destination,
        ]
        commands.append(argv)
    return commands


def format_command(argv: Sequence[str]) -> str:
    return shlex.join(argv)


def run_commands(
    runner,
    commands: Iterable[Sequence[str]],
    cwd: Optional[str] = None,
    capture: bool = True,
) -> List[CommandResult]:
    return [
        runner.run(argv, cwd=cwd, capture=capture)
        for argv in commands
    ]
