from __future__ import annotations
from collections.abc import Callable
from typing import Any
from .models import Metric

SourceReader = Callable[[dict[str, Any], dict[str, Any], tuple[dict[str, Any], ...]], dict[str, Metric]]
_READERS: dict[str, SourceReader] = {}


def register_source(name: str):
    def decorator(function: SourceReader):
        if name in _READERS:
            raise RuntimeError(f"duplicate source reader registration: {name}")
        _READERS[name] = function
        return function
    return decorator


def get_source_reader(name: str) -> SourceReader:
    try:
        return _READERS[name]
    except KeyError as exc:
        raise KeyError(f"unknown source reader: {name}") from exc


def registered_source_readers() -> tuple[str, ...]:
    return tuple(sorted(_READERS))
