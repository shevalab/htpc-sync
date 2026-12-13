# htpc_sync/validation.py
from __future__ import annotations

import posixpath
from typing import Optional

from .model import HostSpec


class ValidationError(ValueError):
    pass


def _reject_unsafe_hostspec_value(name: str, value: str) -> None:
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValidationError(
            f"{name} contains whitespace or control characters: {value!r}"
        )


def parse_host_spec(text: str) -> HostSpec:
    if not text:
        raise ValidationError("host spec is empty")

    rest = text
    user: Optional[str] = None
    if "@" in rest:
        user, rest = rest.rsplit("@", 1)
        if not user:
            raise ValidationError("user before '@' is empty")
        _reject_unsafe_hostspec_value("user", user)
        if ":" in user:
            raise ValidationError(f"user contains ':': {user!r}")

    if rest.startswith("["):
        end = rest.find("]:")
        if end == -1:
            raise ValidationError("bracketed host must be followed by ']:'")
        host = rest[1:end]
        path = rest[end + 2 :]
    else:
        sep = rest.find(":")
        if sep == -1:
            raise ValidationError("expected HOST:PATH")
        host = rest[:sep]
        path = rest[sep + 1 :]

    if not host:
        raise ValidationError("host is empty")
    _reject_unsafe_hostspec_value("host", host)
    if not path:
        raise ValidationError("remote path is empty")
    if not (path.startswith("/") or path == "~" or path.startswith("~/")):
        raise ValidationError("remote path must be absolute or start with '~/'")
    return HostSpec(host=host, user=user, remote_path=path)


def validate_relative_path(path: str, *, allow_root: bool = False) -> str:
    if not isinstance(path, str):
        raise ValidationError("path must be a string")
    if path == "":
        if allow_root:
            return ""
        raise ValidationError("path is empty")
    if "\x00" in path or "\n" in path or "\r" in path:
        raise ValidationError("path contains a forbidden control character")
    if path.startswith("/"):
        raise ValidationError(f"path is absolute: {path!r}")

    parts = path.split("/")
    if ".." in parts:
        raise ValidationError(f"path contains '..': {path!r}")
    cleaned = "/".join(part for part in parts if part not in ("", "."))
    if not cleaned:
        if allow_root:
            return ""
        raise ValidationError("path is empty or '.'")
    return cleaned


def absolute_remote_path(remote_root: str, rel: str) -> str:
    root = normalize_remote_root(remote_root)
    validated = validate_relative_path(rel)
    return root + "/" + validated


def normalize_remote_root(path: str) -> str:
    """Return a canonical remote root, refusing the filesystem root."""
    if not isinstance(path, str) or not path:
        raise ValidationError("remote root is empty")
    if not path.startswith("/"):
        raise ValidationError(f"remote root must be absolute: {path!r}")
    normalized = posixpath.normpath("/" + path.lstrip("/"))
    if normalized == "/":
        raise ValidationError("remote root '/' is not allowed")
    return normalized
