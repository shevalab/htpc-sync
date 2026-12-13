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
