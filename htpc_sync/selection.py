# htpc_sync/selection.py
from __future__ import annotations

import re
from typing import List, Optional, Sequence

from .model import PathEntry

_TOKEN_SPLIT = re.compile(r"[,\s]+")


class SelectionError(ValueError):
    pass


class QuitRequested(Exception):
    pass


def parse_selection(text: str, count: int) -> Optional[List[int]]:
    stripped = text.strip()
    if not stripped:
        return None

    lowered = stripped.lower()
    if lowered in ("q", "quit"):
        raise QuitRequested()
    if lowered == "all":
        return list(range(1, count + 1))

    numbers: List[int] = []
    for token in _TOKEN_SPLIT.split(stripped):
        if not token:
            continue
        if not token.isdecimal():
            raise SelectionError(f"invalid token {token!r}")
        number = int(token)
        if not 1 <= number <= count:
            raise SelectionError(
                f"{number} is out of range (1-{count})"
            )
        if number not in numbers:
            numbers.append(number)
    if not numbers:
        raise SelectionError("no numbers selected")
    return numbers


def select_entries(
    entries: Sequence[PathEntry], numbers: Sequence[int]
) -> List[PathEntry]:
    return [entries[number - 1] for number in numbers]


def prune_nested(entries: Sequence[PathEntry]) -> List[PathEntry]:
    directory_paths = {
        entry.path for entry in entries if entry.kind == "dir"
    }
    kept: List[Entry] = []
    for entry in entries:
        if any(
            entry.path != directory
            and entry.path.startswith(directory + "/")
            for directory in directory_paths
        ):
            continue
        kept.append(entry)
    return kept
