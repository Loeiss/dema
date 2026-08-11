"""Stable provider contract kept independent from n8n and vendor SDK objects."""
from __future__ import annotations

from typing import Any, Mapping, Protocol


class IntegrationProvider(Protocol):
    """Execute one version-pinned integration action for a Fluxo workspace."""

    def execute_action(
        self,
        workspace_id: str,
        component_key: str,
        component_version: str,
        account_ref: str | None,
        inputs: Mapping[str, Any],
    ) -> Any:
        """Execute an action after enforcing ownership of its account reference."""
