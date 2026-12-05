"""Centralized JSON serialization helpers for Flow code-health tooling.

Uses ``msgspec.json`` when installed in the active interpreter and falls back to
standard-library ``json`` so ``tools.health`` operates with zero required runtime
dependencies.
"""

import importlib
import json
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any

__all__ = ("decode_json", "encode_json", "to_plain_data")

try:
    _MSGSPEC_JSON: Any = importlib.import_module("msgspec.json")
except ImportError:
    _MSGSPEC_JSON = None


def to_plain_data(value: Any) -> Any:
    """Recursively convert dataclasses, enums, sets, and paths to JSON primitives."""
    if is_dataclass(value) and not isinstance(value, type):
        return to_plain_data(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {str(key): to_plain_data(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain_data(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(to_plain_data(item) for item in value)
    return value


def encode_json(data: Any, *, indent: int | None = None) -> str:
    """Encode ``data`` as a UTF-8 JSON string using the active serializer."""
    plain = to_plain_data(data)
    if _MSGSPEC_JSON is not None and indent is None:
        raw: bytes = _MSGSPEC_JSON.encode(plain)
        return raw.decode("utf-8")
    if _MSGSPEC_JSON is not None and indent is not None:
        raw_bytes: bytes = _MSGSPEC_JSON.encode(plain)
        formatted: bytes = _MSGSPEC_JSON.format(raw_bytes, indent=indent)
        return formatted.decode("utf-8")
    return json.dumps(plain, indent=indent, ensure_ascii=False)


def decode_json(raw: str | bytes) -> Any:
    """Decode a JSON string or bytes buffer into Python primitives."""
    if _MSGSPEC_JSON is not None:
        return _MSGSPEC_JSON.decode(raw)
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return json.loads(text)
