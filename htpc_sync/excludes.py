# htpc_sync/excludes.py
from __future__ import annotations

from typing import Iterable, List, Optional, Sequence

_PATTERN_CHARS = frozenset("\\*?[")


class ExcludeError(ValueError):
    pass


def _normalize_one(raw: str) -> str:
    if not isinstance(raw, str) or raw == "":
        raise ExcludeError("exclude value is empty")
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ExcludeError(
            f"exclude value contains a forbidden control character: {raw!r}"
        )
    if raw.startswith("/"):
        raise ExcludeError(f"exclude path must be relative: {raw!r}")

    parts: List[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ExcludeError(
                f"exclude path must not contain '..': {raw!r}"
            )
        parts.append(part)
    if not parts:
        raise ExcludeError(f"exclude path is empty: {raw!r}")
    return "/".join(parts)


def normalize_excludes(values: Iterable[str]) -> List[str]:
    result: List[str] = []
    for raw in values:
        path = _normalize_one(raw)
        if any(path == kept or path.startswith(kept + "/") for kept in result):
            continue
        result = [
            kept for kept in result if not kept.startswith(path + "/")
        ]
        result.append(path)
    return result


def _escape_pattern(path: str) -> str:
    return "".join(
        "\\" + char if char in _PATTERN_CHARS else char for char in path
    )


def to_rsync_rules(excludes: Sequence[str]) -> List[str]:
    return ["/" + _escape_pattern(path) for path in excludes]


def blocking_exclude(
    path: str, excludes: Sequence[str]
) -> Optional[str]:
    for excluded in excludes:
        if path == excluded or excluded.startswith(path + "/"):
            return excluded
    return None


def contains_excluded(path: str, excludes: Sequence[str]) -> bool:
    return blocking_exclude(path, excludes) is not None
