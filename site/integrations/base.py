"""Stable provider contract kept independent from n8n and vendor SDK objects."""
from __future__ import annotations

from typing import Any, Mapping, Protocol


class ManagedAuthProvider(Protocol):
    """Connect and manage customer accounts without exposing OAuth secrets."""

    def public_status(self) -> dict[str, Any]:
        """Return a browser-safe capability summary."""

    def create_connect_link(self, workspace_id: str, app: str) -> str:
        """Return a short-lived hosted authorization URL for one workspace/app."""

    def list_accounts(self, workspace_id: str, app: str | None = None) -> list[dict[str, Any]]:
        """Return only secret-free accounts owned by the workspace."""

    def delete_account(self, workspace_id: str, account_id: str) -> None:
        """Revoke/delete an account after proving workspace ownership."""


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
