# htpc_sync/remote.py
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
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
