"""Connectors to open method databases, and the registry that lists the enabled ones."""

from __future__ import annotations

import importlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

CONNECTOR_TIMEOUT = 30.0  # seconds; Europe PMC full text takes 3-25 s
REGISTRY_PATH = Path(__file__).with_name("registry.json")


@dataclass(frozen=True)
class Candidate:
    connector: str
    candidate_id: str
    title: str
    url: str
    snippet: str
    licence: str | None
    venue: str | None
    year: int | None
    full_text: bool


@dataclass(frozen=True)
class SourceText:
    connector: str
    title: str
    url: str
    licence: str | None
    kind: str
    text: str
    retrieved_at: str  # ISO-8601 UTC


def enabled() -> list[ModuleType]:
    """Connector modules from registry.json whose `env` variable (if any) is set."""
    entries = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    return [
        importlib.import_module(f"{__name__}.{entry['name']}")
        for entry in entries
        if not entry.get("env") or os.environ.get(entry["env"])
    ]
