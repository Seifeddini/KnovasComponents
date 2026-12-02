"""The switch of agent documents and where their files are (plan 2026-12-02-agent-documents).

``agent_documents.enabled`` (``AGENT_DOCUMENTS_ENABLED``): off unless set to true, and never without personal
accounts (identity), like Experimente and Eigene Ansichten. While it is off the routes are not even registered.

``agent_documents.path`` (``AGENT_DOCUMENTS_PATH``): the documents folder, ``/app/data/agent-documents`` by
default: on the Platform's data volume (docker-compose ``docbridge_integration_data``), so a GitHub update or a new
image never touches it. It must be backed up with that volume.

Nothing here touches who may do what (I-3: no setting turns the pass check on or off).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = "/app/data/agent-documents"


@dataclass(frozen=True)
class AgentDocumentsSettings:
    enabled: bool
    path: Path


def load_settings(config: Any, *, identity_enabled: bool = True) -> AgentDocumentsSettings:
    raw = config.get("agent_documents.enabled", None)
    enabled = False if raw is None or (isinstance(raw, str) and not raw.strip()) else config.get_bool(
        "agent_documents.enabled", False)
    path = str(config.get("agent_documents.path", "") or "").strip() or DEFAULT_PATH
    return AgentDocumentsSettings(enabled=bool(enabled and identity_enabled), path=Path(path))
