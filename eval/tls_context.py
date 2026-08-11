"""Shared, verified TLS policy for evaluation network clients.

Evaluation tools contact model providers, public datasets and the n8n test
instance.  They must use the same production-safe policy: validate the server
certificate and hostname, preferring certifi's CA bundle when it is installed
and otherwise relying on the operating-system trust store.
"""
from __future__ import annotations

import ssl


def _certifi_ca_file() -> str | None:
    """Return certifi's CA bundle when available, otherwise the system fallback."""
    try:
        import certifi
    except ImportError:
        return None

    try:
        return certifi.where()
    except (AttributeError, OSError):
        return None


def verified_tls_context() -> ssl.SSLContext:
    """Build a client context that always verifies certificates and hostnames."""
    cafile = _certifi_ca_file()
    try:
        context = ssl.create_default_context(
            purpose=ssl.Purpose.SERVER_AUTH,
            **({"cafile": cafile} if cafile else {}),
        )
    except (OSError, ssl.SSLError):
        # A broken optional certifi installation must not disable verification;
        # the platform trust store remains the secure fallback.
        context = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)

    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context
