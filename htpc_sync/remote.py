# htpc_sync/remote.py
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, replace
from typing import (
    Dict,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    runtime_checkable,
)

from .model import HostSpec


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


@runtime_checkable
class CommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        cwd: Optional[str] = None,
        capture: bool = True,
        env: Optional[Mapping[str, str]] = None,
    ) -> CommandResult:
        ...


class SubprocessRunner:
    def run(
        self,
        argv: Sequence[str],
        cwd: Optional[str] = None,
        capture: bool = True,
        env: Optional[Mapping[str, str]] = None,
    ) -> CommandResult:
        if capture:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            return CommandResult(
                completed.returncode, completed.stdout, completed.stderr
            )
        completed = subprocess.run(argv, cwd=cwd, env=env)
        return CommandResult(completed.returncode)


@dataclass(frozen=True)
class SshOptions:
    port: Optional[int] = None
    identity: Optional[str] = None
    control_path: Optional[str] = None

    def connection_argv(self) -> List[str]:
        argv = ["ssh"]
        if self.port is not None:
            argv += ["-p", str(self.port)]
        if self.identity:
            argv += ["-i", self.identity]
        if self.control_path:
            argv += [
                "-o",
                "ControlMaster=auto",
                "-o",
                f"ControlPath={self.control_path}",
                "-o",
                "ControlPersist=300",
            ]
        return argv

    def ssh_argv(self, target: str, remote_command: str) -> List[str]:
        return [*self.connection_argv(), "--", target, remote_command]

    def rsync_ssh_arg(self) -> str:
        return shlex.join(self.connection_argv())

    def master_exit_argv(self, target: str) -> Optional[List[str]]:
        if not self.control_path:
            return None
        return [
            *self.connection_argv(),
            "-O",
            "exit",
            "--",
            target,
        ]


def make_control_dir() -> str:
    path = tempfile.mkdtemp(prefix="htpc-sync-")
    os.chmod(path, 0o700)
    return path


class RemoteError(RuntimeError):
    pass


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def rsync_target(spec: HostSpec) -> str:
    host = spec.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{spec.user}@{host}" if spec.user else host


def rsync_destination(spec: HostSpec) -> str:
    return f"{rsync_target(spec)}:{spec.remote_path}"


def expand_remote_root(
    spec: HostSpec, ssh: SshOptions, runner
) -> HostSpec:
    if spec.remote_path != "~" and not spec.remote_path.startswith("~/"):
        return spec

    result = runner.run(ssh.ssh_argv(spec.target, 'printf %s "$HOME"'))
    if result.returncode != 0:
        raise RemoteError(
            "could not resolve the remote home directory: "
            + _decode(result.stderr).strip()
        )
    home = _decode(result.stdout).strip()
    if not home.startswith("/"):
        raise RemoteError(
            f"remote home directory is not absolute: {home!r}"
        )
    suffix = spec.remote_path[1:]
    return replace(spec, remote_path=home + suffix)


def remote_root_exists(
    spec: HostSpec, ssh: SshOptions, runner
) -> bool:
    command = shlex.join(["test", "-d", spec.remote_path])
    result = runner.run(ssh.ssh_argv(spec.target, command))
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    raise RemoteError(
        f"could not check remote root {spec.remote_path!r}: "
        + _decode(result.stderr).strip()
    )


def create_remote_root_argv(
    spec: HostSpec, ssh: SshOptions
) -> List[str]:
    command = shlex.join(["mkdir", "-p", "--", spec.remote_path])
    return ssh.ssh_argv(spec.target, command)


def create_remote_root(
    spec: HostSpec, ssh: SshOptions, runner
) -> None:
    result = runner.run(create_remote_root_argv(spec, ssh))
    if result.returncode != 0:
        raise RemoteError(
            f"could not create remote root {spec.remote_path!r}: "
            + _decode(result.stderr).strip()
        )


def _type_probe_script(paths: Sequence[str]) -> str:
    quoted = " ".join(shlex.quote(path) for path in paths)
    return (
        f"for p in {quoted}; do "
        'if [ -d "$p" ]; then printf d; '
        'elif [ -e "$p" ] || [ -L "$p" ]; then printf f; '
        "else printf m; fi; done"
    )


def probe_remote_types(
    spec: HostSpec,
    relative_paths: Sequence[str],
    ssh: SshOptions,
    runner,
    batch_size: int = 200,
) -> Dict[str, Optional[str]]:
    """Report the remote kind of each path: 'dir', 'file', or None."""
    from . import validation

    found: Dict[str, Optional[str]] = {}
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
            ssh.ssh_argv(spec.target, _type_probe_script(absolute))
        )
        if result.returncode != 0:
            raise RemoteError(
                "could not inspect remote paths: "
                + _decode(result.stderr).strip()
            )
        kinds = _decode(result.stdout)
        if len(kinds) != len(chunk):
            raise RemoteError(
                "unexpected output while inspecting remote paths"
            )
        mapping = {"d": "dir", "f": "file", "m": None}
        for path, marker in zip(chunk, kinds):
            if marker not in mapping:
                raise RemoteError(
                    f"unexpected output while inspecting remote paths: "
                    f"{marker!r}"
                )
            found[path] = mapping[marker]
    return found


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
    A real empty file maps to ``0``.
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


def close_master(
    ssh: SshOptions, target: str, runner
) -> None:
    argv = ssh.master_exit_argv(target)
    if argv is None:
        return
    try:
        runner.run(argv)
    except Exception:
        pass
