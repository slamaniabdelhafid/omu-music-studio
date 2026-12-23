"""Providers that are built on first use (D-061).

The API never analyses audio or searches the style memory; only the worker does. Building
those providers eagerly made both processes import scipy, pedalboard and qdrant-client at
startup. A `Lazy` stands in for the provider and builds it (and imports its libraries) the
first time any attribute is used, once, in the process that needs it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class Lazy:
    def __init__(self, label: str, factory: Callable[[], Any]) -> None:
        self._label = label
        self._factory = factory
        self._instance: Any = None
        self._lock = threading.Lock()

    @property
    def built(self) -> bool:
        return self._instance is not None

    def _get(self) -> Any:
        if self._instance is None:
            with self._lock:
                if self._instance is None:
                    self._instance = self._factory()
        return self._instance

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._get(), name)

    def __repr__(self) -> str:
        state = "built" if self.built else "not built yet"
        return f"<Lazy {self._label} ({state})>"
