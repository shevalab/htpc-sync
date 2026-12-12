# htpc_sync/remote.py
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, replace
from typing import List, Mapping, Optional, Sequence

from .model import HostSpec


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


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


def rsync_destination(spec: HostSpec) -> str:
    return f"{spec.target}:{spec.remote_path}"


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
    command = shlex.join(["test", "-d", "--", spec.remote_path])
    result = runner.run(ssh.ssh_argv(spec.target, command))
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    raise RemoteError(
        f"could not check remote root {spec.remote_path!r}: "
        + _decode(result.stderr).strip()
    )


def create_remote_root(
    spec: HostSpec, ssh: SshOptions, runner
) -> None:
    command = shlex.join(["mkdir", "-p", "--", spec.remote_path])
    result = runner.run(ssh.ssh_argv(spec.target, command))
    if result.returncode != 0:
        raise RemoteError(
            f"could not create remote root {spec.remote_path!r}: "
            + _decode(result.stderr).strip()
        )


def close_master(
    ssh: SshOptions, target: str, runner
) -> None:
    argv = ssh.master_exit_argv(target)
    if argv is None:
        return
    try:
        runner.run(argv)
    except OSError:
        pass
