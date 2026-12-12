from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Literal, Optional

Kind = Literal["file", "dir"]


@dataclass(frozen=True)
class Entry:
    path: str
    kind: Kind = "file"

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


@dataclass
class Differences:
    remote_only: List[Entry] = field(default_factory=list)
    local_only: List[Entry] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.remote_only and not self.local_only
