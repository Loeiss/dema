"""Integration-provider adapters used behind Fluxo's neutral automation IR."""

from .base import IntegrationProvider, ManagedAuthProvider
from .composio import (
    ComposioAPIError,
    ComposioConfigurationError,
    ComposioProvider,
    public_status as composio_public_status,
)
from .managed_auth import PILOT_APPS, PROVIDERS
from .oomol import (
    OOMOLAPIError,
    OOMOLConfigurationError,
    OOMOLProvider,
    public_status as oomol_public_status,
)
from .pipedream import (
    PipedreamAPIError,
    PipedreamConfigurationError,
    PipedreamProvider,
    public_status,
)

__all__ = [
    "IntegrationProvider",
    "ManagedAuthProvider",
    "ComposioAPIError",
    "ComposioConfigurationError",
    "ComposioProvider",
    "OOMOLAPIError",
    "OOMOLConfigurationError",
    "OOMOLProvider",
    "PILOT_APPS",
    "PROVIDERS",
    "PipedreamAPIError",
    "PipedreamConfigurationError",
    "PipedreamProvider",
    "public_status",
    "composio_public_status",
    "oomol_public_status",
]
