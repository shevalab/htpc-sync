from __future__ import annotations

import argparse
import os
import shutil
import sys
from dataclasses import dataclass, replace
from typing import List, Optional, Sequence

from . import (
    __version__,
    excludes as excludes_mod,
    operations,
    remote,
    scan,
    selection,
    validation,
)
from .model import Differences, Entry, HostSpec
from .remote import SshOptions


class AppError(RuntimeError):
    pass


@dataclass
class Config:
    spec: HostSpec
    local_root: str
    ssh: SshOptions
    excludes: List[str]
    dry_run: bool
    assume_yes: bool


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="htpc-sync",
        description="List and resolve presence differences between a local "
        "folder and a remote folder over SSH.",
    )
    parser.add_argument("-p", "--port", type=int, help="remote SSH port")
    parser.add_argument(
        "-i", "--identity", help="SSH identity file"
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="show selections and planned commands, execute nothing",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="skip the delete confirmation"
    )
    parser.add_argument(
        "--rsync-path", help="remote rsync binary"
    )
    parser.add_argument(
        "--no-multiplex",
        action="store_true",
        help="do not use the SSH control socket",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="exclude a folder (repeatable; relative to each root)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument("host_spec", metavar="USER@HOST:/REMOTE/PATH")
    parser.add_argument("local_path", metavar="LOCAL_PATH")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (validation.ValidationError, excludes_mod.ExcludeError) as exc:
        parser.error(str(exc))
    except AppError as exc:
        print(f"htpc-sync: {exc}", file=sys.stderr)
        return 1
    except (remote.RemoteError, scan.ScanError) as exc:
        print(f"htpc-sync: {exc}", file=sys.stderr)
        return 1
    except selection.QuitRequested:
        return 0
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0


def _run(args: argparse.Namespace) -> int:
    exclude_values = excludes_mod.normalize_excludes(args.exclude)
    spec = validation.parse_host_spec(args.host_spec)
    local_root = os.path.abspath(os.path.expanduser(args.local_path))
    if not os.path.isdir(local_root):
        raise AppError(f"local path is not a directory: {args.local_path}")
    for binary in ("ssh", "rsync"):
        if shutil.which(binary) is None:
            raise AppError(f"{binary} was not found on PATH")

    control_dir: Optional[str] = None
    ssh = SshOptions(port=args.port, identity=args.identity)
    if not args.no_multiplex:
        control_dir = remote.make_control_dir()
        ssh = SshOptions(
            port=args.port,
            identity=args.identity,
            control_path=os.path.join(control_dir, "control"),
        )

    runner = remote.SubprocessRunner()
    try:
        spec = remote.expand_remote_root(spec, ssh, runner)
        try:
            normalized = validation.normalize_remote_root(spec.remote_path)
        except validation.ValidationError as exc:
            raise AppError(str(exc))
        if normalized != spec.remote_path:
            spec = replace(spec, remote_path=normalized)
        if not remote.remote_root_exists(spec, ssh, runner):
            answer = input(
                f"Remote root {spec.remote_path} does not exist. "
                "Create it? [y/N] "
            )
            response = answer.strip().lower()
            if response in ("q", "quit"):
                raise selection.QuitRequested
            if response not in ("y", "yes"):
                raise AppError("remote root does not exist")
            if args.dry_run:
                print(
                    operations.format_command(
                        remote.create_remote_root_argv(spec, ssh)
                    )
                )
                return 0
            remote.create_remote_root(spec, ssh, runner)

        config = Config(
            spec=spec,
            local_root=local_root,
            ssh=ssh,
            excludes=exclude_values,
            dry_run=args.dry_run,
            assume_yes=args.yes,
        )
        return run_session(
            config, runner, rsync_path=args.rsync_path
        )
    finally:
        try:
            remote.close_master(ssh, spec.target, runner)
        finally:
            if control_dir is not None:
                shutil.rmtree(control_dir, ignore_errors=True)


def run_session(
    config: Config, runner, rsync_path: Optional[str] = None
) -> int:
    rules = excludes_mod.to_rsync_rules(config.excludes)
    while True:
        differences = scan.scan(
            config.local_root,
            config.spec,
            config.ssh,
            rules,
            runner,
            rsync_path=rsync_path,
        )
        differences = scan.detect_type_conflicts(
            differences,
            lambda paths: remote.probe_remote_types(
                config.spec, paths, config.ssh, runner
            ),
        )
        if config.excludes:
            print("Excluding: " + ", ".join(config.excludes))
        show_differences(differences, config)
        for conflict in differences.conflicts:
            print(
                f"Warning: skipping type conflict at {conflict!r} "
                "(file vs directory); resolve it manually."
            )
        if differences.empty:
            print("In sync.")
            return 0

        attempted = False
        if differences.remote_only:
            selected = prompt_delete_selection(
                differences.remote_only, config
            )
            if selected is not None:
                attempted = True
                execute_delete(selected, config, runner)

        if differences.local_only:
            if attempted:
                show_list(
                    "Local-only (not on remote)",
                    differences.local_only,
                )
            selected = prompt_selection(
                differences.local_only,
                "local-only numbers to copy to "
                f"{config.spec.target}:{config.spec.remote_path}",
            )
            if selected is not None:
                attempted = True
                selected = selection.prune_nested(selected)
                execute_copy(selected, config, runner, rsync_path)

        if not attempted or config.dry_run:
            return 0


def show_entries(entries: Sequence[Entry]) -> None:
    if not entries:
        print("  (none)")
        return
    for index, entry in enumerate(entries, 1):
        print(f"  {index:>3}. {entry.display()}")


def show_list(title: str, entries: Sequence[Entry]) -> None:
    print()
    print(f"{title}:")
    show_entries(entries)


def show_differences(
    differences: Differences, config: Config
) -> None:
    show_list(
        f"Remote-only ({config.spec.target}:{config.spec.remote_path})",
        differences.remote_only,
    )
    show_list("Local-only (not on remote)", differences.local_only)


def prompt_selection(
    entries: Sequence[Entry], action: str
) -> Optional[List[Entry]]:
    while True:
        raw = input(
            f"Select {action} "
            "(comma/space separated), 'all', blank to skip, q to quit: "
        )
        try:
            numbers = selection.parse_selection(raw, len(entries))
        except selection.SelectionError as exc:
            print(f"Invalid selection: {exc}")
            continue
        if numbers is None:
            return None
        return selection.select_entries(entries, numbers)


def prompt_delete_selection(
    entries: Sequence[Entry], config: Config
) -> Optional[List[Entry]]:
    while True:
        selected = prompt_selection(
            entries,
            "remote-only numbers to delete from "
            f"{config.spec.target}:{config.spec.remote_path}",
        )
        if selected is None:
            return None
        selected = selection.prune_nested(selected)

        blocked = None
        for entry in selected:
            if entry.kind != "dir":
                continue
            found = excludes_mod.blocking_exclude(
                entry.path, config.excludes
            )
            if found is not None:
                blocked = (entry.path, found)
                break
        if blocked is None:
            return selected

        print(
            f"Cannot delete {blocked[0]!r}: it contains excluded folder "
            f"{blocked[1]!r}. Select its other children individually, "
            "or skip."
        )


def execute_delete(
    selected: Sequence[Entry], config: Config, runner
) -> None:
    paths = [
        validation.absolute_remote_path(
            config.spec.remote_path, entry.path
        )
        for entry in selected
    ]
    print(
        f"\nWill delete {len(paths)} item(s) from {config.spec.target}:"
    )
    for entry, path in zip(selected, paths):
        suffix = " (recursive)" if entry.kind == "dir" else ""
        print(f"  {path}{suffix}")

    if not config.assume_yes and not config.dry_run:
        answer = input("Type 'yes' to delete: ")
        response = answer.strip().lower()
        if response in ("q", "quit"):
            raise selection.QuitRequested
        if response != "yes":
            print("Deletion cancelled.")
            return

    commands = operations.delete_commands(
        config.spec, config.ssh, config.spec.remote_path, selected
    )
    if config.dry_run:
        for argv in commands:
            print(operations.format_command(argv))
        return

    results = operations.run_commands(runner, commands, capture=True)
    for result in results:
        if result.returncode != 0:
            print(
                result.stderr.decode("utf-8", "surrogateescape"),
                file=sys.stderr,
                end="",
            )
            print(
                "htpc-sync: deletion reported an error; the remote may "
                "be partially changed.",
                file=sys.stderr,
            )


def execute_copy(
    selected: Sequence[Entry],
    config: Config,
    runner,
    rsync_path: Optional[str],
) -> None:
    print(
        f"\nWill copy {len(selected)} item(s) to "
        f"{config.spec.target}:{config.spec.remote_path}:"
    )
    for entry in selected:
        print("  " + entry.display())

    commands = operations.copy_commands(
        remote.rsync_destination(config.spec).rstrip("/") + "/",
        config.ssh,
        selected,
        excludes_mod.to_rsync_rules(config.excludes),
        rsync_path=rsync_path,
    )
    if config.dry_run:
        for argv in commands:
            print(operations.format_command(argv))
        return

    results = operations.run_commands(
        runner, commands, cwd=config.local_root, capture=False
    )
    for result in results:
        if result.returncode != 0:
            print(
                "htpc-sync: copy failed; the item remains absent remotely "
                "and will reappear on the next scan.",
                file=sys.stderr,
            )
